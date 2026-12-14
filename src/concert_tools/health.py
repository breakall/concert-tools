"""Collect diagnostics without loading any third-party plug-in or applying its state."""

from __future__ import annotations

import re
import subprocess
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

from .bundle import confined_child
from .concert import load_concert_data
from .enumeration import enumerate_plugins
from .layout import enumerate_layout_controls
from .mappings import IDENTITY_PREFIX
from .patch import load_patch_data
from .validation import _READ_ERRORS, ValidationIssue, _outer, validate_concert


@dataclass(frozen=True)
class HealthReport:
    patches: int
    channels: int
    plugins: int
    mappings: int
    audio_units: str
    issues: tuple[ValidationIssue, ...]

    @property
    def errors(self) -> int:
        return sum(i.severity == "error" for i in self.issues)

    def as_dict(self) -> dict:
        return {**asdict(self), "errors": self.errors, "warnings": len(self.issues) - self.errors}


def _installed_units() -> set[tuple[str, str, str]]:
    result = subprocess.run(
        ["/usr/bin/auval", "-a"], text=True, errors="replace", capture_output=True, check=True, timeout=20
    )
    # Preserve spaces inside four-character component codes.
    units = set()
    for line in result.stdout.splitlines():
        match = re.match(r"^(.{4}) (.{4}) (.{4})(?:\s|$)", line)
        if match and match[1].startswith("au"):
            units.add(match.groups())
    if not units:
        raise ValueError("No recognizable components returned by auval.")
    return units


def doctor(
    path: Path, *, text_controls: dict[str, float] | None = None, check_audio_units: bool = True
) -> HealthReport:
    """Count readable items and keep scanning other patches after local failures."""
    path = Path(path)
    issues = validate_concert(path, text_controls=text_controls)
    counts = Counter()
    status = "not needed" if check_audio_units else "skipped"
    units = None

    def report() -> HealthReport:
        return HealthReport(
            counts["patches"],
            counts["channels"],
            counts["plugins"],
            counts["mappings"],
            status,
            tuple(dict.fromkeys(issues)),
        )

    def warn(location: str, message: str) -> None:
        issues.append(ValidationIssue("warning", location, message))

    try:
        root, data = load_concert_data(path)
    except _READ_ERRORS:
        return report()
    layout = None
    if (path / "workspace.layout").exists():
        try:
            identities = Counter(
                c.identity.removeprefix(IDENTITY_PREFIX) for c in enumerate_layout_controls(path)
            )
            layout = set(identities)
            for name, count in identities.items():
                if count > 1:
                    warn("workspace.layout", f"Duplicate control identity {name!r} ({count} copies).")
        except _READ_ERRORS as error:
            warn("workspace.layout", str(error))
    used = set()
    for node in data["nodes"]:
        counts["patches"] += 1
        try:
            patch = confined_child(root, node, suffix=".patch", kind="patch node")
            if (patch / "data.plist").is_symlink():
                continue
            raw = load_patch_data(patch)
        except _READ_ERRORS:
            continue  # validate_concert already reports unreadable nodes.
        if not isinstance(raw, dict) or not isinstance(raw.get("channels"), list):
            continue
        for channel in raw["channels"]:
            if not isinstance(channel, dict):
                continue
            counts["channels"] += 1
            try:
                setting = confined_child(patch, channel.get("Filename"), suffix=".cst", kind="channel")
                if not setting.is_file():
                    continue
                plugins = enumerate_plugins(setting)
            except _READ_ERRORS as error:
                warn(node, f"Plugin inventory incomplete: {error}")
                continue
            counts["plugins"] += len(plugins)
            for plugin in plugins:
                location = f"{node}/{setting.name} slot {plugin.slot}"
                codes = (plugin.type, plugin.subtype, plugin.manufacturer)
                if plugin.format == "aupreset" and not all(codes):
                    warn(location, "Audio Unit component codes unavailable.")
                if not check_audio_units or not all(codes):
                    continue
                if status == "not needed":
                    try:
                        units = _installed_units()
                        status = "checked"
                    except (OSError, subprocess.SubprocessError, ValueError) as error:
                        status = "unavailable"
                        warn("Audio Units", f"Could not check installed components: {error}")
                if units is not None and codes not in units:
                    warn(location, f"Audio Unit not listed by auval: {plugin.name or ''} {codes}")
        try:
            engine = raw["patch"]["engineNode"]
            store = engine["parameterMappingMap"]["storeDict"]
            if not isinstance(store, dict):
                continue
        except (TypeError, KeyError):
            continue
        names = {name.removeprefix(IDENTITY_PREFIX) for name in store if isinstance(name, str)}
        used.update(names)
        if layout is not None:
            for name in sorted(names - layout):
                warn(node, f"Mapping has no matching workspace control: {name!r}.")
        try:
            controls = _outer(store)
        except _READ_ERRORS:
            continue  # Already reported by validation.
        for name, entries in controls.items():
            counts["mappings"] += len(entries)
            for entry in entries:
                if entry.slot is not None and entry.parameter is None:
                    warn(node, f"{name!r} slot {entry.slot} has no readable parameter index.")
    if layout is not None:
        for name in sorted(layout - used):
            warn("workspace.layout", f"No patch mapping found for {name!r}.")
    return report()
