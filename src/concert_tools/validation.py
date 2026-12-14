"""Read-only checks for concert identities, mapping copies and display text."""

from __future__ import annotations

import math
import plistlib
import uuid
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from xml.parsers.expat import ExpatError

from .archives import instance_id_values, read_attributed_plain_text
from .bundle import confined_child
from .composition import _mapping_arrays, _metadata_parts
from .concert import load_concert_data
from .enumeration import enumerate_plugins
from .errors import ConcertFormatError
from .keyed_archive import KeyedArchive
from .mappings import IDENTITY_PREFIX, _root_mapping_references
from .ocua import channel_uuid_occurrences, iter_embedded_plists, read_sized_layout_text
from .patch import load_patch_data

_READ_ERRORS = (
    ConcertFormatError,
    OSError,
    EOFError,
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    OverflowError,
    RecursionError,
    ExpatError,
    plistlib.InvalidFileException,
)


@dataclass(frozen=True)
class ValidationIssue:
    severity: str
    location: str
    message: str


@dataclass(frozen=True)
class _Destination:
    channel: int | None
    slot: int | None
    parameter: int | None

    def __str__(self) -> str:
        return f"channel {self.channel}, slot {self.slot}, parameter {self.parameter}"


def _destination(archive: KeyedArchive, ref: plistlib.UID) -> _Destination:
    entry = archive.dereference(ref)
    if not isinstance(entry, dict):
        raise ConcertFormatError("Mapping is not a dictionary.")

    def coordinate(key: str) -> int | None:
        if key not in entry:
            return None
        value = archive.dereference(entry[key])
        if type(value) is not int:
            raise ConcertFormatError(f"Invalid mapping coordinate {key!r}.")
        return value

    return _Destination(coordinate("kGInstIDKey"), coordinate("slot"), coordinate("parameterIndex_1"))


def _outer(store: dict) -> dict[str, list[_Destination]]:
    controls = {}
    for key, blob in store.items():
        if not isinstance(key, str) or not isinstance(blob, bytes):
            raise ConcertFormatError("Invalid mapping control or archive data.")
        name = key.removeprefix(IDENTITY_PREFIX)
        if not name or name in controls:
            raise ConcertFormatError(f"Invalid or duplicate mapping identity {name!r}.")
        archive = KeyedArchive.loads(blob)
        if archive.value.get("$top") == {}:
            # Flat archives have no array root or per-control metadata.
            if any(not isinstance(item, dict) or "kGInstIDKey" not in item for item in archive.objects[1:]):
                raise ConcertFormatError(f"Unrecognized flat mapping archive for {name!r}.")
            refs = [plistlib.UID(i) for i in range(1, len(archive.objects))]
        else:
            refs = _root_mapping_references(archive)
        controls[name] = [_destination(archive, ref) for ref in refs]
    return controls


def check_embedded_mappings(
    store: dict, mapping_archive: KeyedArchive, metadata_archive: KeyedArchive
) -> None:
    """Require an exact ordered destination list per identity, independent of archive UID numbering."""
    outer = _outer(store)
    arrays = _mapping_arrays(mapping_archive)
    _, _, indexes, _ = _metadata_parts(metadata_archive)
    if len(indexes) != len(arrays) or set(indexes.values()) != set(arrays):
        raise ConcertFormatError("Identity lookup and embedded mapping indexes disagree.")
    if outer.keys() != indexes.keys():
        raise ConcertFormatError(
            f"Outer and embedded mapping controls disagree: {sorted(outer.keys() ^ indexes.keys())}."
        )
    for name, index in indexes.items():
        refs = mapping_archive.array_items(arrays[index])
        actual = [_destination(mapping_archive, ref) for ref in refs]
        if len(outer[name]) != len(actual):
            raise ConcertFormatError(
                f"Mapping count differs for {name!r}: outer {len(outer[name])}, embedded {len(actual)}."
            )
        for number, (left, right) in enumerate(zip(outer[name], actual, strict=True), 1):
            if left != right:
                raise ConcertFormatError(
                    f"Mapping {number} for {name!r} disagrees: outer {left}, embedded {right}."
                )


def _check_mappings(
    engine: dict,
    settings: dict[Path, bytes],
    channels: dict[int, Path],
    node: str,
    issues: list[ValidationIssue],
) -> None:
    store = {}
    if "parameterMappingMap" in engine:
        container = engine["parameterMappingMap"]
        if not isinstance(container, dict) or not isinstance(container.get("storeDict"), dict):
            raise ConcertFormatError("Patch mapping store is malformed.")
        store = container["storeDict"]
    outer = _outer(store)
    slots: dict[int, set[int]] = {}
    targets = []
    for name, entries in outer.items():
        for number, entry in enumerate(entries, 1):
            if entry.channel is None:
                continue
            targets.append(entry.channel)
            location = f"{node}/{name} [{number}]"
            if entry.channel not in channels:
                issues.append(ValidationIssue("error", location, f"Unknown target channel {entry.channel}."))
                continue
            if entry.slot is not None:
                if entry.channel not in slots:
                    slots[entry.channel] = {
                        plugin.slot for plugin in enumerate_plugins(channels[entry.channel])
                    }
                if entry.slot not in slots[entry.channel]:
                    issues.append(
                        ValidationIssue(
                            "warning",
                            location,
                            f"Could not resolve plugin slot {entry.slot} on channel {entry.channel}.",
                        )
                    )

    hosts = []
    for path, setting in settings.items():
        plists = list(iter_embedded_plists(setting))
        for item in plists:
            ids = instance_id_values(item.value)
            if ids:
                hosts.append((path, item, ids, plists))
    if not hosts and not targets:
        return
    if len(hosts) != 1:
        raise ConcertFormatError(f"Expected one embedded mapping host; found {len(hosts)}.")
    path, item, ids, plists = hosts[0]
    if not store:
        raise ConcertFormatError("Embedded mappings exist without an outer mapping store.")
    data = settings[path]
    mapping = KeyedArchive.loads(data[item.start : item.end])
    if mapping.value.get("$top") == {}:
        if any(
            not isinstance(item, dict) or type(item.get("kGInstIDKey")) is not int
            for item in mapping.objects[1:]
        ):
            raise ConcertFormatError("Malformed flat mapping host.")
        if Counter(ids) != Counter(targets):
            raise ConcertFormatError("Outer and embedded mapping target counts disagree.")
        return
    metadata = [
        p
        for p in plists
        if isinstance(p.value, dict)
        and isinstance(p.value.get("$objects"), list)
        and "IdentityIndexLookup" in p.value["$objects"]
    ]
    if len(metadata) != 1:
        raise ConcertFormatError(f"Expected one embedded mapping identity lookup; found {len(metadata)}.")
    lookup = KeyedArchive.loads(data[metadata[0].start : metadata[0].end])
    check_embedded_mappings(store, mapping, lookup)


def _check_text(
    engine: dict,
    settings: dict[Path, bytes],
    controls: dict[str, float] | None,
    node: str,
    issues: list[ValidationIssue],
) -> None:
    ui = engine.get("uiPluginDataDict", {})
    if not isinstance(ui, dict):
        raise ConcertFormatError("Invalid screen-control dictionary.")
    texts = {}
    for key, control in ui.items():
        store = control.get("storeDict") if isinstance(control, dict) else None
        if isinstance(store, dict) and "text" in store:
            try:
                texts[key] = read_attributed_plain_text(store["text"])
            except _READ_ERRORS as error:
                issues.append(ValidationIssue("error", f"{node}/{key}", f"Invalid control text: {error}"))
    if controls:
        for name, size in controls.items():
            try:
                if not math.isfinite(size) or size <= 0:
                    raise ConcertFormatError("Font size must be finite and positive.")
                key = name if name in texts else IDENTITY_PREFIX + name
                if key not in texts:
                    raise ConcertFormatError("Missing attributed text control.")
                copies = [
                    value[size]
                    for data in settings.values()
                    if (value := read_sized_layout_text(data, (size,)))
                ]
                if len(copies) != 1:
                    raise ConcertFormatError(
                        f"Expected one embedded text copy at {size:g} pt; found {len(copies)}."
                    )
                if copies[0] != texts[key]:
                    raise ConcertFormatError("Outer and embedded display text disagree.")
            except _READ_ERRORS as error:
                issues.append(ValidationIssue("error", f"{node}/{name}", str(error)))
    elif texts:
        # Without a control-to-size association, mismatching sets are only a hint.
        strings = []
        for data in settings.values():
            for item in iter_embedded_plists(data):
                objects = item.value.get("$objects") if isinstance(item.value, dict) else None
                if not isinstance(objects, list):
                    continue
                for obj in objects:
                    if not isinstance(obj, dict) or "NSAttributes" not in obj:
                        continue
                    ref = obj.get("NSString")
                    if isinstance(ref, plistlib.UID) and isinstance(objects[ref.data], str):
                        strings.append(objects[ref.data])
        if len(strings) == len(texts) and Counter(strings) != Counter(texts.values()):
            issues.append(
                ValidationIssue(
                    "warning",
                    node,
                    "Possible display text mismatch. Specify text controls and font sizes to verify.",
                )
            )


def _validate_patch(
    path: Path, seen_uuids: dict[str, str], seen_ids: dict[int, str], text_controls: dict[str, float] | None
) -> list[ValidationIssue]:
    node = path.name
    issues = []
    try:
        if path.is_symlink() or (path / "data.plist").is_symlink():
            raise ConcertFormatError("Symlinked patch structure is not supported.")
        if not (path / "data.plist").is_file():
            raise ConcertFormatError("Patch is missing a regular data.plist file.")
        data = load_patch_data(path)
        engine = data["patch"]["engineNode"]
        channels = data["channels"]
        if not isinstance(engine, dict):
            raise ConcertFormatError("Patch engine node is not a dictionary.")
        if not isinstance(channels, list):
            raise ConcertFormatError("Patch channels value is not an array.")
    except _READ_ERRORS as error:
        return [ValidationIssue("error", node, f"Unreadable patch structure: {error}")]

    paths = {}
    settings = {}
    for index, channel in enumerate(channels, 1):
        if not isinstance(channel, dict):
            issues.append(ValidationIssue("error", node, f"Channel {index} is not a dictionary object."))
            continue
        location = f"{node}/{channel.get('Filename', '?')}"
        instance_id = channel.get("Channel_instID")
        if type(instance_id) is not int:
            issues.append(
                ValidationIssue("error", location, "Channel instance ID is missing or is not an integer.")
            )
        elif instance_id in seen_ids:
            issues.append(
                ValidationIssue("error", location, f"Instance ID is also used by {seen_ids[instance_id]}.")
            )
        else:
            seen_ids[instance_id] = location
        channel_uuid = channel.get("UUID")
        try:
            if not isinstance(channel_uuid, str):
                raise TypeError
            channel_uuid = str(uuid.UUID(channel_uuid))
        except (TypeError, ValueError):
            issues.append(ValidationIssue("error", location, "Channel UUID is missing or malformed."))
            channel_uuid = None
        else:
            if channel_uuid in seen_uuids:
                issues.append(
                    ValidationIssue("error", location, f"UUID is also used by {seen_uuids[channel_uuid]}.")
                )
            else:
                seen_uuids[channel_uuid] = location
        try:
            setting = confined_child(
                path, channel.get("Filename"), suffix=".cst", kind="channel-strip setting"
            )
            if not setting.is_file():
                raise ConcertFormatError("Channel-strip setting is missing.")
            if setting in settings:
                raise ConcertFormatError("Repeated channel-strip setting.")
            settings[setting] = setting.read_bytes()
            if type(instance_id) is int:
                paths[instance_id] = setting
            if channel_uuid is not None:
                count = channel_uuid_occurrences(settings[setting], channel_uuid)
                if count != 1:
                    raise ConcertFormatError(f"Structurally identified channel UUID occurs {count} times.")
        except _READ_ERRORS as error:
            issues.append(ValidationIssue("error", location, str(error)))

    try:
        _check_mappings(engine, settings, paths, node, issues)
    except _READ_ERRORS as error:
        issues.append(
            ValidationIssue(
                "error",
                node,
                f"Mapping validation: {error}" if not isinstance(error, ConcertFormatError) else str(error),
            )
        )
    try:
        _check_text(engine, settings, text_controls, node, issues)
    except _READ_ERRORS as error:
        issues.append(ValidationIssue("error", node, f"Display text validation: {error}"))
    return issues


def validate_patch(path: Path, *, text_controls: dict[str, float] | None = None) -> list[ValidationIssue]:
    """Check a standalone patch, optionally pairing text controls with embedded font sizes."""
    return _validate_patch(Path(path), {}, {}, text_controls)


def validate_concert(path: Path, *, text_controls: dict[str, float] | None = None) -> list[ValidationIssue]:
    """Validate each patch, tracking duplicate identities across the entire concert."""
    issues = []
    try:
        root, root_data = load_concert_data(Path(path))
    except _READ_ERRORS as error:
        return [ValidationIssue("error", str(path), str(error))]
    seen_uuids: dict[str, str] = {}
    seen_ids: dict[int, str] = {}
    for node in root_data["nodes"]:
        try:
            patch_path = confined_child(root, node, suffix=".patch", kind="patch node")
        except _READ_ERRORS as error:
            issues.append(ValidationIssue("error", str(node), str(error)))
            continue
        issues.extend(_validate_patch(patch_path, seen_uuids, seen_ids, text_controls))
    return issues
