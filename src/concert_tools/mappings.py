"""Enumeration and transactional editing of screen-control parameter mappings."""

from __future__ import annotations

import plistlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .enumeration import enumerate_plugins
from .errors import ConcertFormatError
from .keyed_archive import KeyedArchive
from .manifest import PatchManifest, inspect_patch_manifest
from .mapping_host import synchronize_mapping_host
from .ocua import rewrite_bplist_integer_objects, rewrite_keyed_archive_integer_object
from .transactions import edit_bundle

IDENTITY_PREFIX = "\x01IDENTITY:"


@dataclass(frozen=True)
class ScreenControlMapping:
    """One mapping owned by one screen control in a patch."""

    control: str
    mapping_index: int
    mapping_class: str | None
    target_instance_id: int | None
    target_channel: str | None
    plugin_slot: int | None
    parameter_index: int | None
    saved_value: float | None
    range_low: float | None
    range_high: float | None
    discrete_steps: bool
    momentary: bool

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _resolved(archive: KeyedArchive, value: Any) -> Any:
    return archive.dereference(value)


def _optional_int(archive: KeyedArchive, value: Any) -> int | None:
    value = _resolved(archive, value)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _optional_float(archive: KeyedArchive, value: Any) -> float | None:
    value = _resolved(archive, value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _class_name(archive: KeyedArchive, value: Any) -> str | None:
    value = _resolved(archive, value)
    name = value.get("$classname") if isinstance(value, dict) else None
    return name if isinstance(name, str) and name else None


def _root_mapping_references(archive: KeyedArchive) -> list[plistlib.UID]:
    root = archive.top_reference("root")
    try:
        return archive.array_items(root)
    except ConcertFormatError:
        value = archive.dereference(root)
        if isinstance(value, dict) and "kGInstIDKey" in value:
            return [root]
        raise ConcertFormatError("Screen-control mapping root is not an array.") from None


def _mapping_store(data: dict[str, Any], patch_path: Path) -> dict[str, bytes]:
    try:
        store = data["patch"]["engineNode"]["parameterMappingMap"]["storeDict"]
    except (KeyError, TypeError) as error:
        raise ConcertFormatError(
            f"Patch has no readable screen-control mapping store: {patch_path}"
        ) from error
    if not isinstance(store, dict):
        raise ConcertFormatError(f"Patch screen-control mapping store is not a dictionary: {patch_path}")
    if any(not isinstance(key, str) or not isinstance(blob, bytes) for key, blob in store.items()):
        raise ConcertFormatError("Screen-control mapping entries must contain string keys and archive data.")
    return store


def _reference_count(value: Any, reference: plistlib.UID) -> int:
    if isinstance(value, dict):
        return sum(_reference_count(child, reference) for child in value.values())
    if isinstance(value, list):
        return sum(_reference_count(child, reference) for child in value)
    return int(value == reference)


def _retarget_mapping_blob(
    blob: bytes,
    target_instance_id: int | None,
    plugin_slot: int | None,
    parameter_index: int | None,
) -> tuple[bytes, int]:
    archive = KeyedArchive.loads(blob)
    entries = [archive.dereference(ref) for ref in _root_mapping_references(archive)]
    if not entries or any(not isinstance(entry, dict) for entry in entries):
        raise ConcertFormatError("Mapping template must contain mapping dictionaries.")
    if target_instance_id is not None:
        targets = [entry.get("kGInstIDKey") for entry in entries]
        if any(type(value) is not int for value in targets) or len(set(targets)) != 1:
            raise ConcertFormatError("Mapping template must target exactly one direct source channel.")
        if targets[0] != target_instance_id:
            blob = rewrite_bplist_integer_objects(blob, {targets[0]: target_instance_id})

    changed = 0
    for key, value in (("slot", plugin_slot), ("parameterIndex_1", parameter_index)):
        if value is None:
            continue
        refs = [entry[key] for entry in entries if key in entry]
        if not refs:
            raise ConcertFormatError(f"Source control has no plug-in {key} mappings to retarget.")
        if any(
            not isinstance(ref, plistlib.UID) or type(archive.dereference(ref)) is not int for ref in refs
        ):
            raise ConcertFormatError(f"Plug-in {key} must reference an integer.")
        if len({archive.dereference(ref) for ref in refs}) != 1:
            raise ConcertFormatError(f"Source control mappings do not share one plug-in {key}.")
        for ref in set(refs):
            old = archive.dereference(ref)
            if old == value:
                continue
            if _reference_count(archive.value, ref) != refs.count(ref):
                raise ConcertFormatError(f"Plug-in {key} reference is shared with another setting.")
            blob = rewrite_keyed_archive_integer_object(blob, ref.data, old, value)
        if key == "parameterIndex_1":
            changed = len(refs)
    return blob, changed


def _verify_destinations(manifest: PatchManifest, control: str, blob: bytes) -> None:
    channels = {channel.instance_id: channel for channel in manifest.channels}
    if len(channels) != len(manifest.channels):
        raise ConcertFormatError("Patch has duplicate channel instance IDs.")
    inventories: dict[int, set[int]] = {}
    for entry in _mapping_blob_entries(control, blob, {}):
        target = entry.target_instance_id
        if target is None and entry.plugin_slot is None:
            continue
        if target is None or target not in channels:
            raise ConcertFormatError(f"Patch has no channel instance ID {target}.")
        if entry.plugin_slot is None:
            continue
        if target not in inventories:
            setting = manifest.path / channels[target].filename
            inventories[target] = {plugin.slot for plugin in enumerate_plugins(setting)}
        if inventories[target] and entry.plugin_slot not in inventories[target]:
            raise ConcertFormatError(f"Channel {target} has no recognized plug-in slot {entry.plugin_slot}.")


def _edit_mapping(
    patch_path: Path,
    target_control: str,
    *,
    source_control: str | None = None,
    template: bytes | None = None,
    remove: bool = False,
    target_instance_id: int | None = None,
    plugin_slot: int | None = None,
    parameter_index: int | None = None,
    replace: bool = False,
    dry_run: bool,
    backup: Path | None,
) -> int:
    from .validation import validate_patch

    if not target_control or source_control == "":
        raise ValueError("Control names must not be empty.")
    for value in (target_instance_id, plugin_slot, parameter_index):
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError("Destination values must be non-negative integers.")
    changed = 0
    with edit_bundle(Path(patch_path), dry_run=dry_run, backup=backup) as staged:
        manifest = inspect_patch_manifest(staged)
        path = staged / "data.plist"
        data = plistlib.loads(path.read_bytes())
        store = _mapping_store(data, staged)
        original = store.copy()
        key = IDENTITY_PREFIX + target_control
        if remove:
            if key not in store:
                raise ConcertFormatError(f"Control has no mapping: {target_control!r}")
            del store[key]
        else:
            if source_control is not None:
                template = store.get(IDENTITY_PREFIX + source_control)
            if template is None:
                raise ConcertFormatError(f"Source control has no mapping: {source_control!r}")
            if key in store and target_control != source_control and not replace:
                raise FileExistsError(f"Target control already has a mapping: {target_control!r}")
            revised, changed = _retarget_mapping_blob(
                template, target_instance_id, plugin_slot, parameter_index
            )
            _verify_destinations(manifest, target_control, revised)
            store[key] = revised
        synchronize_mapping_host(manifest, original, store, source_control, target_control)
        path.write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_BINARY, sort_keys=False))
        if _mapping_store(plistlib.loads(path.read_bytes()), staged) != store:
            raise ConcertFormatError("Mapping store failed read-back verification.")
        for issue in validate_patch(staged):
            if issue.severity == "error":
                raise ConcertFormatError(f"{issue.location}: {issue.message}")
    return changed


def copy_screen_control_mapping(
    patch_path: Path,
    source_control: str,
    target_control: str,
    *,
    target_instance_id: int | None = None,
    plugin_slot: int | None = None,
    parameter_index: int | None = None,
    replace: bool = False,
    dry_run: bool = False,
    backup: Path | None = None,
) -> int:
    """Copy all mappings for one control. Return the number of parameter indexes retargeted."""
    return _edit_mapping(
        patch_path,
        target_control,
        source_control=source_control,
        target_instance_id=target_instance_id,
        plugin_slot=plugin_slot,
        parameter_index=parameter_index,
        replace=replace,
        dry_run=dry_run,
        backup=backup,
    )


def install_screen_control_mapping(
    patch_path: Path,
    mapping_blob: bytes,
    target_control: str,
    *,
    target_instance_id: int,
    plugin_slot: int,
    parameter_index: int | None = None,
    replace: bool = False,
    dry_run: bool = False,
    backup: Path | None = None,
) -> None:
    """Install one exact mapping template with byte-preserving destination rewrites."""
    if target_instance_id is None or plugin_slot is None:
        raise ValueError("Target instance ID and plug-in slot are required.")
    _edit_mapping(
        patch_path,
        target_control,
        template=mapping_blob,
        target_instance_id=target_instance_id,
        plugin_slot=plugin_slot,
        parameter_index=parameter_index,
        replace=replace,
        dry_run=dry_run,
        backup=backup,
    )


def retarget_screen_control_mapping(
    patch_path: Path,
    control: str,
    *,
    target_instance_id: int | None = None,
    plugin_slot: int | None = None,
    parameter_index: int | None = None,
    dry_run: bool = False,
    backup: Path | None = None,
) -> None:
    """Update destination coordinates without changing control ownership."""
    if target_instance_id is None and plugin_slot is None and parameter_index is None:
        raise ValueError("Specify at least one destination coordinate.")
    _edit_mapping(
        patch_path,
        control,
        source_control=control,
        target_instance_id=target_instance_id,
        plugin_slot=plugin_slot,
        parameter_index=parameter_index,
        dry_run=dry_run,
        backup=backup,
    )


def remove_screen_control_mapping(
    patch_path: Path, control: str, *, dry_run: bool = False, backup: Path | None = None
) -> None:
    """Remove all mappings owned by one control, leaving the layout control intact."""
    _edit_mapping(patch_path, control, remove=True, dry_run=dry_run, backup=backup)


def _mapping_blob_entries(
    control: str,
    blob: bytes,
    channels_by_id: dict[int, str],
) -> list[ScreenControlMapping]:
    archive = KeyedArchive.loads(blob)
    entries: list[ScreenControlMapping] = []
    for mapping_index, reference in enumerate(_root_mapping_references(archive), start=1):
        mapping = archive.dereference(reference)
        if not isinstance(mapping, dict):
            raise ConcertFormatError(f"Mapping {mapping_index} for {control!r} is not a dictionary.")

        target_instance_id = _optional_int(archive, mapping.get("kGInstIDKey"))
        saved_value = None
        if mapping.get("kHasSavedValueKey") is not False:
            saved_value = _optional_float(archive, mapping.get("kSavedValueDoubleKey"))
            if saved_value is None:
                saved_value = _optional_float(archive, mapping.get("kSavedValueFloatKey"))

        entries.append(
            ScreenControlMapping(
                control=control,
                mapping_index=mapping_index,
                mapping_class=_class_name(archive, mapping.get("$class")),
                target_instance_id=target_instance_id,
                target_channel=channels_by_id.get(target_instance_id),
                plugin_slot=_optional_int(archive, mapping.get("slot")),
                parameter_index=_optional_int(archive, mapping.get("parameterIndex_1")),
                saved_value=saved_value,
                range_low=_optional_float(archive, mapping.get("rangeLow")),
                range_high=_optional_float(archive, mapping.get("rangeHigh")),
                discrete_steps=mapping.get("kDiscreteStepsKey") is True,
                momentary=mapping.get("momentaryType") is True,
            )
        )
    return entries


def enumerate_screen_control_mappings(patch_path: Path) -> tuple[ScreenControlMapping, ...]:
    """Return each mapping directly owned by the patch's screen controls."""
    manifest = inspect_patch_manifest(Path(patch_path))
    data_path = manifest.path / "data.plist"
    try:
        with data_path.open("rb") as handle:
            data = plistlib.load(handle)
        store = _mapping_store(data, manifest.path)
    except (EOFError, KeyError, TypeError, ValueError, OverflowError, plistlib.InvalidFileException) as error:
        raise ConcertFormatError(
            f"Patch has no readable screen-control mapping store: {manifest.path}"
        ) from error
    channels_by_id = {channel.instance_id: channel.name for channel in manifest.channels}
    entries: list[ScreenControlMapping] = []
    for raw_control, blob in store.items():
        if not isinstance(raw_control, str) or not isinstance(blob, bytes):
            raise ConcertFormatError(
                "Screen-control mapping entries must contain string keys and archive data."
            )
        control = raw_control.removeprefix(IDENTITY_PREFIX)
        try:
            entries.extend(_mapping_blob_entries(control, blob, channels_by_id))
        except ConcertFormatError as error:
            raise ConcertFormatError(f"Could not enumerate mappings for {control!r}: {error}") from error
    return tuple(entries)
