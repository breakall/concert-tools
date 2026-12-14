"""Reconcile screen control edits with the channel strip's embedded mapping host."""

from __future__ import annotations

import copy
import plistlib
from pathlib import Path
from typing import Any

from .archives import instance_id_values
from .composition import (
    _mapping_arrays,
    _metadata_parts,
    _replace_embedded,
)
from .errors import ConcertFormatError
from .keyed_archive import ArchiveBuilder, KeyedArchive
from .manifest import PatchManifest
from .ocua import iter_embedded_plists

_PREFIX = "\x01IDENTITY:"


def _binary(value: Any) -> bytes:
    return plistlib.dumps(value, fmt=plistlib.FMT_BINARY, sort_keys=False)


def _append(archive: KeyedArchive, value: Any) -> plistlib.UID:
    archive.objects.append(value)
    return plistlib.UID(len(archive.objects) - 1)


def _edited_array(
    builder: ArchiveBuilder,
    outer: KeyedArchive,
    original: KeyedArchive,
    source: plistlib.UID | None,
) -> plistlib.UID:
    root = outer.top_reference("root")
    items = outer.array_items(root)
    if source is None:
        return builder.import_reference(outer, root)
    # Keep embedded-only attributes and reference types. Never modify a UID shared
    # with the source mapping, another control, or unrelated range metadata.
    detached = copy.deepcopy(original)
    refs = detached.array_items(source)
    if len(refs) != len(items):
        raise ConcertFormatError("Source and embedded mapping counts disagree.")
    for ref, item in zip(refs, items, strict=True):
        mapping = detached.dereference(ref)
        updated = outer.dereference(item)
        for key in ("kGInstIDKey", "slot", "parameterIndex_1"):
            value = outer.dereference(updated.get(key))
            if value == detached.dereference(mapping.get(key)):
                continue
            if key not in mapping or type(value) is not int:
                raise ConcertFormatError(f"Cannot update embedded mapping field {key!r}.")
            mapping[key] = _append(detached, value) if isinstance(mapping[key], plistlib.UID) else value
    return builder.import_reference(detached, source)


def _indexed_edit(
    mapping: KeyedArchive,
    metadata: KeyedArchive,
    store: dict[str, bytes],
    source: str | None,
    target: str,
) -> tuple[bytes, bytes]:
    _, identities, indexes, fields = _metadata_parts(metadata)
    arrays = _mapping_arrays(mapping)
    order = sorted(indexes, key=indexes.get)
    edited = store.get(_PREFIX + target)
    if edited is None:
        order.remove(target)
    elif target not in order:
        # Copy a proven identity representation rather than guessing its class.
        if identities:
            template = metadata.dereference(identities[source] if source else next(iter(identities.values())))
        else:
            template = next(
                (item for item in metadata.objects if isinstance(item, dict) and "uuidString" in item),
                None,
            )
        if template is None:
            raise ConcertFormatError("No identity template in the embedded mapping host.")
        identity = dict(template)
        identity["uuidString"] = _append(metadata, target)
        identities[target] = _append(metadata, identity)
        order.append(target)

    root = mapping.top_reference("dictionary")
    if (
        set(mapping.dereference(root)) != {"NS.objects", "NS.keys", "$class"}
        or set(mapping.value["$top"]) != {"dictionary"}
        or set(mapping.value) != {"$archiver", "$objects", "$top", "$version"}
    ):
        raise ConcertFormatError("Embedded mapping dictionary has unsupported additional fields.")
    builder = ArchiveBuilder()
    entries = []
    for index, name in enumerate(order):
        if name == target:
            source_ref = arrays[indexes[source]] if source is not None else None
            array = _edited_array(builder, KeyedArchive.loads(edited), mapping, source_ref)
        else:
            array = builder.import_reference(mapping, arrays[indexes[name]])
        entries.append((builder.add(index), array))
    new_root = builder.foundation_dictionary(entries, (mapping, root))
    lookup_ref = fields["IdentityIndexLookup"][1]
    index_refs = {metadata.dereference(ref): ref for _, ref in metadata.dictionary_entries(lookup_ref)}
    lookup = metadata.dereference(lookup_ref)
    lookup["NS.keys"] = [identities[name] for name in order]
    lookup["NS.objects"] = [
        index_refs[i] if i in index_refs else _append(metadata, i) for i in range(len(order))
    ]
    return builder.dumps(top_key="dictionary", top_reference=new_root), _binary(metadata.value)


def _host(manifest: PatchManifest) -> tuple[Path, bytes, int, int | None] | None:
    matches = []
    for channel in manifest.channels:
        path = manifest.path / channel.filename
        setting = path.read_bytes()
        if not setting.startswith(b"OCuA"):
            raise ConcertFormatError("Expected an OCuA channel strip for mapping edits.")
        items = list(iter_embedded_plists(setting))
        metadata = []
        candidates = []
        empty = []
        for index, item in enumerate(items):
            value = item.value
            if instance_id_values(value):
                candidates.append(index)
                continue
            if not isinstance(value, dict) or not isinstance(value.get("$objects"), list):
                continue
            objects = value["$objects"]
            if "IdentityIndexLookup" in objects:
                metadata.append(index)
            elif value.get("$top") == {} and objects == ["$null"]:
                candidates.append(index)
            elif isinstance(value.get("$top"), dict) and "dictionary" in value["$top"]:
                archive = KeyedArchive(value, objects)
                if not archive.dictionary_entries(archive.top_reference("dictionary")):
                    empty.append(index)
        if metadata and not candidates:
            candidates = empty
        if len(metadata) > 1 or (metadata and not candidates):
            raise ConcertFormatError("Ambiguous or missing embedded mapping/metadata pair.")
        for index in candidates:
            matches.append((path, setting, index, metadata[0] if metadata else None))
    if len(matches) > 1:
        raise ConcertFormatError("Multiple embedded mapping hosts found.")
    return matches[0] if matches else None


def _flat_targets(store: dict[str, bytes]) -> list[int]:
    from .validation import _outer

    return [
        entry.channel for entries in _outer(store).values() for entry in entries if entry.channel is not None
    ]


def synchronize_mapping_host(
    manifest: PatchManifest,
    original: dict[str, bytes],
    store: dict[str, bytes],
    source: str | None,
    target: str,
) -> None:
    """Replace the sole identified host and verify the exact staged archives."""
    host = _host(manifest)
    if host is None:
        raise ConcertFormatError("Missing embedded mapping host.")
    path, setting, index, meta_index = host
    items = list(iter_embedded_plists(setting))
    mapping = KeyedArchive.loads(setting[items[index].start : items[index].end])
    if meta_index is None:
        # Flat archives can represent only target multiplicity, never control names.
        if mapping.value.get("$top") != {} or any(
            not isinstance(item, dict) or set(item) != {"kGInstIDKey"} or type(item["kGInstIDKey"]) is not int
            for item in mapping.objects[1:]
        ):
            raise ConcertFormatError("Unsupported embedded mapping host without identity metadata.")
        if original and sorted(_flat_targets(original)) != sorted(instance_id_values(mapping.value)):
            raise ConcertFormatError("Outer and embedded mapping targets disagree.")
        mapping.objects[1:] = [{"kGInstIDKey": value} for value in _flat_targets(store)]
        replacements = {index: _binary(mapping.value)}
    else:
        from .validation import check_embedded_mappings

        meta = items[meta_index]
        metadata = KeyedArchive.loads(setting[meta.start : meta.end])
        check_embedded_mappings(original, mapping, metadata)
        revised, revised_meta = _indexed_edit(mapping, metadata, store, source, target)
        check_embedded_mappings(store, KeyedArchive.loads(revised), KeyedArchive.loads(revised_meta))
        replacements = {index: revised, meta_index: revised_meta}

    path.write_bytes(_replace_embedded(setting, replacements))
    result = path.read_bytes()
    updated = list(iter_embedded_plists(result))
    if len(updated) != len(items) or any(
        result[updated[i].start : updated[i].end] != blob for i, blob in replacements.items()
    ):
        raise ConcertFormatError("Embedded mapping archive failed read-back verification.")
