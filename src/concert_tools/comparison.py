"""Read-only comparison of MainStage patches and concert contents."""

from __future__ import annotations

import hashlib
import math
import plistlib
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .archives import read_attributed_plain_text
from .bundle import confined_child
from .concert import load_concert_data
from .enumeration import enumerate_plugins
from .errors import ConcertFormatError
from .layout import enumerate_layout_controls
from .manifest import inspect_patch_manifest
from .mappings import IDENTITY_PREFIX, enumerate_screen_control_mappings
from .ocua import iter_embedded_plists
from .patch import load_patch_data
from .validation import _READ_ERRORS, _outer


@dataclass(frozen=True)
class Change:
    kind: str
    path: tuple[str, ...]
    before: Any
    after: Any

    def as_dict(self) -> dict:
        return {"kind": self.kind, "path": list(self.path), "before": self.before, "after": self.after}


def _digest(blob: bytes) -> str:
    return "sha256:" + hashlib.sha256(blob).hexdigest()


def _fields(value: Any, ids: dict[int, str]) -> Any:
    """Keep binary payloads out of reports. Normalize only known identity fields."""
    if isinstance(value, dict):
        return {
            k: ids.get(v, v) if k == "kGInstIDKey" and type(v) is int else _fields(v, ids)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_fields(v, ids) for v in value]
    if isinstance(value, bytes):
        return _digest(value)
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


def _setting_digest(raw: bytes, channel_uuid: str, ids: dict[int, str]) -> str:
    if not ids:
        return _digest(raw)
    # Normalize recognized archive fields in memory, never arbitrary offsets in plugin data.
    normalized = bytearray()
    cursor = 0
    for item in iter_embedded_plists(raw):
        normalized.extend(raw[cursor : item.start])
        archive = _fields(item.value, ids)
        if isinstance(archive, dict) and isinstance(archive.get("$objects"), list):
            for obj in archive["$objects"]:
                if isinstance(obj, dict) and obj.get("UUIDBytes") == _digest(uuid.UUID(channel_uuid).bytes):
                    obj["UUIDBytes"] = "channel UUID"
        normalized.extend(plistlib.dumps(archive, fmt=plistlib.FMT_BINARY))
        cursor = item.end
    normalized.extend(raw[cursor:])
    return _digest(normalized)


def _patch_snapshot(path: Path, ignore_ids: bool) -> dict:
    manifest = inspect_patch_manifest(path)
    data = load_patch_data(path)
    engine = data["patch"]["engineNode"]
    ids = {c.instance_id: c.filename for c in manifest.channels} if ignore_ids else {}
    if ignore_ids and len(ids) != len(manifest.channels):
        raise ConcertFormatError(f"Ambiguous channel instance IDs in {path}")
    channels = {}
    for index, channel in enumerate(manifest.channels):
        if channel.filename in channels:
            raise ConcertFormatError(f"Duplicate channel filename in {path}: {channel.filename}")
        setting = path / channel.filename
        fields = data["channels"][index].copy()
        if ignore_ids:
            fields.pop("UUID")
            fields.pop("Channel_instID")
        channels[channel.filename] = {
            "position": index + 1,
            "fields": _fields(fields, ids),
            "plugins": {str(p.index): p.as_dict() for p in enumerate_plugins(setting)},
            "setting": _setting_digest(setting.read_bytes(), channel.uuid, ids),
        }
    controls = {}
    ui = engine.get("uiPluginDataDict", {})
    for name, entry in ui.items() if isinstance(ui, dict) else ():
        store = entry.get("storeDict") if isinstance(entry, dict) else None
        if isinstance(store, dict) and isinstance(store.get("text"), bytes):
            try:
                controls[name] = read_attributed_plain_text(store["text"])
            except ConcertFormatError:
                controls[name] = _digest(store["text"])
    mappings = {}
    mapping_map = engine.pop("parameterMappingMap", {})
    if not isinstance(mapping_map, dict) or not isinstance(mapping_map.get("storeDict", {}), dict):
        raise ConcertFormatError(f"Unreadable mapping store in {path}")
    blobs = mapping_map.pop("storeDict", {})
    if blobs:
        try:
            for mapping in enumerate_screen_control_mappings(path):
                fields = mapping.as_dict()
                target = fields["target_instance_id"]
                fields["target_instance_id"] = ids.get(target, target)
                mappings.setdefault(mapping.control, {})[str(mapping.mapping_index)] = _fields(fields, ids)
        except ConcertFormatError:
            # Older stores have a flat object table without an array root.
            mappings.clear()
            for control, entries in _outer(blobs).items():
                mappings[control] = {
                    str(i): {
                        "target_instance_id": ids.get(entry.channel, entry.channel),
                        "plugin_slot": entry.slot,
                        "parameter_index": entry.parameter,
                    }
                    for i, entry in enumerate(entries, 1)
                }
        for name, blob in blobs.items():
            if not isinstance(blob, bytes):
                raise ConcertFormatError(f"Invalid mapping data for {name!r}")
            content = _fields(plistlib.loads(blob), ids)
            key = name.removeprefix(IDENTITY_PREFIX)
            mappings.setdefault(key, {})["archive"] = _digest(
                plistlib.dumps(content, fmt=plistlib.FMT_BINARY)
            )
    data.pop("channels")
    return {
        "channels": channels,
        "text": controls,
        "mappings": mappings,
        "mapping metadata": _fields(mapping_map, ids),
        "patch data": _fields(data, ids),
    }


def _snapshot(path: Path, ignore_ids: bool) -> dict:
    if path.suffix.casefold() == ".patch":
        return _patch_snapshot(path, ignore_ids)
    root, data = load_concert_data(path)
    patches = {}
    nodes = data.pop("nodes")
    for node in nodes:
        child = confined_child(root, node, suffix=".patch", kind="patch")
        patches[node] = _patch_snapshot(child, ignore_ids)
    layout = {}
    if (path / "workspace.layout").exists():
        layout = {c.identity: c.as_dict() for c in enumerate_layout_controls(path)}
    return {"patches": patches, "patch order": nodes, "layout": layout, "concert data": _fields(data, {})}


def _changes(left: Any, right: Any, path: tuple[str, ...]):
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(left.keys() | right.keys()):
            child = (*path, key)
            if key not in left:
                yield Change("added", child, None, right[key])
            elif key not in right:
                yield Change("removed", child, left[key], None)
            else:
                yield from _changes(left[key], right[key], child)
    elif left != right or type(left) is not type(right):
        yield Change("modified", path, left, right)


def diff_bundles(before: Path, after: Path, *, ignore_ids: bool = False) -> list[Change]:
    """Match concert patches by node filename and channels by setting filename."""
    before, after = Path(before), Path(after)
    if before.suffix.casefold() not in {".patch", ".concert"} or (
        before.suffix.casefold() != after.suffix.casefold()
    ):
        raise ValueError("Compare two .concert bundles or two .patch bundles.")
    try:
        return list(_changes(_snapshot(before, ignore_ids), _snapshot(after, ignore_ids), ()))
    except (ConcertFormatError, OSError):
        raise
    except _READ_ERRORS as error:
        raise ConcertFormatError("Malformed archive during comparison.") from error
