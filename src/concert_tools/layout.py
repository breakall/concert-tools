"""Generic inspection and mutation of MainStage workspace layout controls."""

from __future__ import annotations

import copy
import plistlib
import re
import uuid
import zlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .errors import ConcertFormatError
from .keyed_archive import ArchiveBuilder, KeyedArchive
from .transactions import edit_bundle

POINT = re.compile(r"^\{([^,]+),\s*([^}]+)\}$")


@dataclass(frozen=True)
class LayoutControl:
    identity: str
    control_class: str | None
    control_name: str | None
    object_name: str | None
    x: float
    y: float

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def _layout_path(concert: Path) -> tuple[Path, bool]:
    root = Path(concert) / "workspace.layout"
    compressed = root / "setupZ.layout"
    plain = root / "setup.layout"
    if any(item.is_symlink() for item in (Path(concert), root, compressed, plain)):
        raise ConcertFormatError(f"Symlinked workspace layout is not supported: {concert}")
    if compressed.is_file():
        return compressed, True
    if plain.is_file():
        return plain, False
    raise ConcertFormatError(f"Concert has no recognized workspace layout: {concert}")


def _load_layout(concert: Path) -> tuple[Path, bool, KeyedArchive]:
    path, compressed = _layout_path(concert)
    raw = path.read_bytes()
    if compressed:
        try:
            raw = zlib.decompress(raw)
        except zlib.error as error:
            raise ConcertFormatError(f"Workspace layout is not valid zlib data: {path}") from error
    return path, compressed, KeyedArchive.loads(raw)


def _plugin_models_reference(archive: KeyedArchive) -> plistlib.UID:
    on_screen = archive.dereference(archive.top_reference("OnScreenObjects"))
    reference = on_screen.get("PluginModels") if isinstance(on_screen, dict) else None
    if not isinstance(reference, plistlib.UID):
        raise ConcertFormatError("Workspace archive has no screen-control model set.")
    archive.array_items(reference)
    return reference


def _optional_string(archive: KeyedArchive, value: Any) -> str | None:
    value = archive.dereference(value)
    return value if isinstance(value, str) and value != "$null" else None


def _point(value: Any) -> tuple[float, float]:
    if not isinstance(value, str) or not (match := POINT.match(value)):
        raise ConcertFormatError("Layout control has an unrecognized position.")
    return float(match.group(1)), float(match.group(2))


def _control(archive: KeyedArchive, reference: plistlib.UID) -> LayoutControl:
    model = archive.dereference(reference)
    if not isinstance(model, dict):
        raise ConcertFormatError("Workspace screen-control model is not a dictionary.")
    identity = archive.identity_name(model.get("pluginIdentity"))
    x, y = _point(archive.dereference(model.get("RenderLocation")))
    return LayoutControl(
        identity=identity,
        control_class=_optional_string(archive, model.get("controlClass")),
        control_name=_optional_string(archive, model.get("controlName")),
        object_name=_optional_string(archive, model.get("objectName")),
        x=x,
        y=y,
    )


def enumerate_layout_controls(concert: Path) -> tuple[LayoutControl, ...]:
    """Return every screen-control model from one concert workspace."""
    _path, _compressed, archive = _load_layout(Path(concert))
    return tuple(_control(archive, reference) for reference in archive.array_items(_plugin_models_reference(archive)))


def extract_layout_controls(concert: Path, identities: list[str], output: Path) -> None:
    """Export caller-selected control subgraphs into a standalone keyed archive."""
    if not identities or len(set(identities)) != len(identities):
        raise ValueError("Control identities must be non-empty and unique.")
    if Path(output).exists():
        raise FileExistsError(f"Refusing to overwrite {output}")
    _path, _compressed, archive = _load_layout(Path(concert))
    models = archive.array_items(_plugin_models_reference(archive))
    by_identity = {_control(archive, reference).identity: reference for reference in models}
    missing = [identity for identity in identities if identity not in by_identity]
    if missing:
        raise ConcertFormatError(f"Workspace layout is missing controls: {missing}")

    builder = ArchiveBuilder()
    imported = [builder.import_reference(archive, by_identity[identity]) for identity in identities]
    root = builder.add({"NS.objects": imported})
    raw = builder.dumps(top_key="controls", top_reference=root)
    with Path(output).open("xb") as handle:
        handle.write(raw)


def _fresh_identity(prefix: str, role: str) -> str:
    return f"{prefix} {role} {uuid.uuid4().hex[:12].upper()}"


def install_layout_controls(
    concert: Path,
    template: Path,
    roles: list[str],
    *,
    identity_prefix: str,
    offset_x: float = 0,
    offset_y: float = 0,
    dry_run: bool = False,
    backup: Path | None = None,
) -> tuple[str, ...]:
    """Append template control subgraphs with fresh identities and optional position offsets."""
    if not roles or len(set(roles)) != len(roles):
        raise ValueError("Control roles must be non-empty and unique.")
    with edit_bundle(concert, dry_run=dry_run, backup=backup) as staged:
        original = enumerate_layout_controls(staged)
        identities = _install_layout_controls(staged, template, roles, identity_prefix, offset_x, offset_y)
        result = enumerate_layout_controls(staged)
        added = tuple(control.identity for control in result[len(original):])
        if result[:len(original)] != original or added != identities or len(set(added)) != len(added):
            raise ConcertFormatError("Staged layout controls failed verification.")
        return identities


def _install_layout_controls(
    concert: Path, template: Path, roles: list[str], identity_prefix: str, offset_x: float, offset_y: float
) -> tuple[str, ...]:
    path, compressed, target = _load_layout(concert)
    source = KeyedArchive.loads(Path(template).read_bytes())
    source_refs = source.array_items(source.top_reference("controls"))
    if len(source_refs) != len(roles):
        raise ConcertFormatError("Layout template control count does not match its roles.")

    model_set_ref = _plugin_models_reference(target)
    builder = ArchiveBuilder()
    builder.objects = copy.deepcopy(target.objects)
    imported = [builder.import_reference(source, reference) for reference in source_refs]
    identities: list[str] = []
    for role, reference in zip(roles, imported, strict=True):
        model = builder.objects[reference.data]
        if not isinstance(model, dict):
            raise ConcertFormatError("Imported layout model is not a dictionary.")
        identity = builder.objects[model["pluginIdentity"].data]
        if not isinstance(identity, dict) or not isinstance(identity.get("uuidString"), plistlib.UID):
            raise ConcertFormatError("Imported layout model has no mutable identity.")
        fresh = _fresh_identity(identity_prefix, role)
        builder.objects[identity["uuidString"].data] = fresh
        location_ref = model.get("RenderLocation")
        if not isinstance(location_ref, plistlib.UID):
            raise ConcertFormatError("Imported layout model has no position reference.")
        x, y = _point(builder.objects[location_ref.data])
        builder.objects[location_ref.data] = f"{{{x + offset_x}, {y + offset_y}}}"
        identities.append(fresh)

    model_set = builder.objects[model_set_ref.data]
    if not isinstance(model_set, dict) or not isinstance(model_set.get("NS.objects"), list):
        raise ConcertFormatError("Workspace screen-control model set is invalid.")
    model_set["NS.objects"].extend(imported)
    revised = copy.deepcopy(target.value)
    revised["$objects"] = builder.objects
    raw = plistlib.dumps(revised, fmt=plistlib.FMT_BINARY, sort_keys=False)
    path.write_bytes(zlib.compress(raw) if compressed else raw)
    return tuple(identities)
