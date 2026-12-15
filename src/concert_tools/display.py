"""Read and synchronize patch text by screen-control identity."""

from __future__ import annotations

import plistlib
from pathlib import Path

from .composition import _replace_embedded
from .enumeration import enumerate_channel_strips
from .errors import ConcertFormatError
from .keyed_archive import KeyedArchive
from .ocua import iter_embedded_plists, read_sized_layout_text, rewrite_sized_layout_text
from .patch import _rewrite_patch_text, load_patch_data, read_patch_text
from .transactions import edit_bundle


def _uses(value, ref: plistlib.UID) -> int:
    if isinstance(value, dict):
        return sum(_uses(v, ref) for v in value.values())
    if isinstance(value, list):
        return sum(_uses(v, ref) for v in value)
    return int(value == ref)


def _label(setting: bytes, identity: str):
    for index, item in enumerate(iter_embedded_plists(setting)):
        value = item.value
        if not isinstance(value, dict) or "kLgControlLabelLookupKey" not in value.get("$objects", []):
            continue
        archive = KeyedArchive.loads(setting[item.start : item.end])
        for field, labels in archive.dictionary_entries(archive.top_reference("dictionary")):
            if archive.dereference(field) != "kLgControlLabelLookupKey":
                continue
            for key, record in archive.dictionary_entries(labels):
                if archive.identity_name(key) != identity:
                    continue
                texts = [v for k, v in archive.dictionary_entries(record) if archive.dereference(k) == "text"]
                if len(texts) != 1:
                    raise ConcertFormatError(f"Expected one text value for {identity!r}.")
                text = archive.dereference(texts[0])
                if not isinstance(text, dict) or not isinstance(text.get("NSString"), plistlib.UID):
                    raise ConcertFormatError(f"Unsupported attributed string for {identity!r}.")
                plain = archive.dereference(text["NSString"])
                if not isinstance(plain, str):
                    raise ConcertFormatError(f"Invalid string for {identity!r}.")
                yield index, archive, text, plain


def _locate(path: Path, control: str, fallback_size: float | None):
    identity = control.removeprefix("\x01IDENTITY:")
    settings = [(c.path, c.path.read_bytes()) for c in enumerate_channel_strips(path)]
    matches = []
    indexed = False
    for file, raw in settings:
        if b"kLgControlLabelLookupKey" in raw:
            indexed = True
        for index, archive, text, plain in _label(raw, identity):
            matches.append((file, raw, index, archive, text, plain))
    # Legacy anonymous snapshots have no label dictionary. Never guess by size in a named layout.
    if not indexed and fallback_size is not None:
        for file, raw in settings:
            values = read_sized_layout_text(raw, (fallback_size,))
            if values:
                matches.append((file, raw, None, None, None, values[fallback_size]))
    if len(matches) != 1:
        raise ConcertFormatError(f"Expected one embedded text control {identity!r}, found {len(matches)}.")
    return matches[0]


def read_embedded_text(path: Path, control: str, *, fallback_size: float | None = None) -> str:
    """Read one uniquely identified label across the patch's channel strips."""
    return _locate(path, control, fallback_size)[-1]


def synchronize_patch_text(
    path: Path,
    control: str,
    value: str,
    *,
    fallback_size: float | None = None,
    dry_run: bool = False,
    backup: Path | None = None,
) -> None:
    """Set both copies to a known value even if the previous copies disagree."""
    with edit_bundle(path, dry_run=dry_run, backup=backup) as staged:
        set_staged_text(staged, control, value, fallback_size=fallback_size)


def _set_outer_text(staged: Path, control: str, value: str) -> None:
    """Preserve a single style verbatim. Let AppKit handle richer representations."""
    data = load_patch_data(staged)
    store = data["patch"]["engineNode"]["uiPluginDataDict"][control]["storeDict"]
    archive = KeyedArchive.loads(store["text"])
    root = archive.value.get("$top", {}).get("root")
    text = archive.dereference(root)
    if (
        isinstance(text, dict)
        and set(text) <= {"NSString", "NSAttributes", "$class"}
        and text.get("NSString") == plistlib.UID(2)
        and isinstance(archive.objects[2], str)
        and _uses(archive.value, plistlib.UID(2)) == 1
    ):
        archive.objects[2] = value
        store["text"] = plistlib.dumps(archive.value, fmt=plistlib.FMT_BINARY, sort_keys=False)
        (staged / "data.plist").write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_BINARY, sort_keys=False))
    else:
        _rewrite_patch_text(staged, control, value, None)


def set_staged_text(staged: Path, control: str, value: str, *, fallback_size: float | None = None) -> None:
    """Change both copies inside a private stage_clone or edit_bundle transaction only."""
    file, raw, index, archive, text, old = _locate(staged, control, fallback_size)
    if old != value:
        if index is None:
            revised = rewrite_sized_layout_text(raw, {fallback_size: (old, value)})
        else:
            if "NSAttributeInfo" in text:
                raise ConcertFormatError(f"Cannot safely replace multi-run text for {control!r}.")
            # MainStage can share empty strings with unrelated controls and style metadata.
            ref = text["NSString"]
            if _uses(archive.value, ref) == 1:
                archive.objects[ref.data] = value
            else:
                text["NSString"] = plistlib.UID(len(archive.objects))
                archive.objects.append(value)
            payload = plistlib.dumps(archive.value, fmt=plistlib.FMT_BINARY, sort_keys=False)
            revised = _replace_embedded(raw, {index: payload})
        file.write_bytes(revised)
    if read_patch_text(staged, control) != value:
        _set_outer_text(staged, control, value)
    if (
        read_patch_text(staged, control) != value
        or read_embedded_text(staged, control, fallback_size=fallback_size) != value
    ):
        raise ConcertFormatError(f"Text read-back failed for {control!r}.")
