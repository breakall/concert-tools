"""Command-line interface for concert-tools."""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import asdict
from pathlib import Path

from .catalog import scan_patch_bundles
from .comparison import diff_bundles
from .composition import compose_patch
from .concert import inspect_concert
from .enumeration import (
    enumerate_channel_strips,
    enumerate_parameters,
    enumerate_patches,
    enumerate_plugins,
)
from .errors import ConcertFormatError
from .health import doctor
from .layout import enumerate_layout_controls
from .manifest import inspect_patch_manifest
from .mappings import (
    copy_screen_control_mapping,
    enumerate_screen_control_mappings,
    install_screen_control_mapping,
    remove_screen_control_mapping,
    retarget_screen_control_mapping,
)
from .parameter_metadata import discover_parameter_metadata
from .validation import validate_concert, validate_patch


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        prog="concert-tools", description="Inspect and transform concert bundles."
    )
    commands = result.add_subparsers(dest="command", required=True)

    inspect = commands.add_parser("inspect", help="List recognized patches and channels")
    inspect.add_argument("concert", type=Path)
    inspect.add_argument("--json", action="store_true", dest="as_json")

    validate = commands.add_parser("validate", help="Check UUIDs, instance IDs, mappings, and display text")
    check = commands.add_parser("validate-mappings", help="Validate one patch and its mapping graph")
    health = commands.add_parser("doctor", help="Report concert health and component availability")
    health.add_argument("--no-au-check", action="store_true", help="Skip the local auval inventory")
    for command in (validate, check, health):
        command.add_argument("path", type=Path, metavar="patch" if command is check else "concert")
        command.add_argument("--json", action="store_true", dest="as_json")
        command.add_argument(
            "--text-control",
            action="append",
            default=[],
            metavar="NAME=SIZE",
            help="Compare a text control with its embedded font size (repeatable)",
        )

    controls = commands.add_parser("controls", help="List workspace screen controls")
    controls.add_argument("concert", type=Path)
    controls.add_argument("--json", action="store_true", dest="as_json")
    diff = commands.add_parser("diff", help="Compare two concerts or two patches")
    diff.add_argument("before", type=Path)
    diff.add_argument("after", type=Path)
    diff.add_argument("--ignore-ids", action="store_true", help="Normalize channel UUIDs and instance IDs")
    diff.add_argument("--json", action="store_true", dest="as_json")

    catalog = commands.add_parser("catalog", help="Discover patch bundles without vendor assumptions")
    catalog.add_argument("root", type=Path)
    catalog.add_argument("--inspect", action="store_true", help="Read and validate every patch manifest")
    catalog.add_argument("--json", action="store_true", dest="as_json")

    compose = commands.add_parser("compose", help="Combine compatible pre-positioned patches")
    compose.add_argument("sources", nargs="+", type=Path)
    compose.add_argument("--output", required=True, type=Path)
    compose.add_argument("--name", required=True)
    compose.add_argument("--instance-id", action="append", type=int, dest="instance_ids")

    patches = commands.add_parser("patches", help="Enumerate patches directly contained by a concert")
    patches.add_argument("concert", type=Path)
    patches.add_argument("--json", action="store_true", dest="as_json")

    channel_strips = commands.add_parser(
        "channel-strips",
        help="Enumerate channel strips directly contained by a patch",
    )
    channel_strips.add_argument("patch", type=Path)
    channel_strips.add_argument("--json", action="store_true", dest="as_json")

    plugins = commands.add_parser("plugins", help="Enumerate plugins in a channel-strip setting")
    plugins.add_argument("channel_strip", type=Path)
    plugins.add_argument("--json", action="store_true", dest="as_json")

    parameters = commands.add_parser("parameters", help="Enumerate parameters for one plugin")
    parameters.add_argument("channel_strip", type=Path)
    parameters.add_argument("--plugin", required=True, type=int, dest="plugin_index")
    parameters.add_argument("--json", action="store_true", dest="as_json")
    parameter_roots = parameters.add_mutually_exclusive_group()
    parameter_roots.add_argument(
        "--metadata-root",
        action="append",
        type=Path,
        dest="metadata_roots",
        help="Search only this Logic Plug-In Settings root; may be repeated",
    )
    parameter_roots.add_argument(
        "--no-metadata",
        action="store_true",
        help="Return raw parameters without installed semantic metadata",
    )

    parameter_metadata = commands.add_parser(
        "parameter-metadata",
        help="Enumerate installed semantic metadata for one plugin",
    )
    parameter_metadata.add_argument("plugin_name")
    parameter_metadata.add_argument(
        "--metadata-root",
        action="append",
        type=Path,
        dest="metadata_roots",
        help="Search only this Logic Plug-In Settings root; may be repeated",
    )
    parameter_metadata.add_argument("--json", action="store_true", dest="as_json")

    mappings = commands.add_parser(
        "mappings",
        help="Enumerate mappings owned by screen controls in one patch",
    )
    mappings.add_argument("patch", type=Path)
    mappings.add_argument("--json", action="store_true", dest="as_json")

    copy_mapping = commands.add_parser(
        "copy-mapping",
        help="Copy one screen control's mappings to another control",
    )
    copy_mapping.add_argument("--from-control", required=True, dest="source_control")
    copy_mapping.add_argument("--to-control", required=True, dest="target_control")
    remove = commands.add_parser("remove-mapping", help="Remove all mappings on a control")
    retarget = commands.add_parser("retarget-mapping", help="Change a control's mapping destinations")
    install = commands.add_parser("install-mapping", help="Install a mapping archive on a control")
    install.add_argument("--template", type=Path, required=True, help="Raw keyed mapping archive")
    for command in (copy_mapping, remove, retarget, install):
        command.add_argument("patch", type=Path)
        command.add_argument("--dry-run", action="store_true", help="Verify edits without publishing")
        command.add_argument("--backup", type=Path, help="Save the original to a new bundle path")
        if command is not copy_mapping:
            command.add_argument("--control", required=True)
        if command is not remove:
            command.add_argument("--parameter-index", type=int)
            command.add_argument("--plugin-slot", type=int, required=command is install)
            command.add_argument("--target-instance-id", type=int, required=command is install)
        if command in (copy_mapping, install):
            command.add_argument("--replace", action="store_true")

    return result


def _inspect(path: Path, as_json: bool) -> int:
    info = inspect_concert(path)
    payload = [
        {
            "name": patch.name,
            "error": patch.error,
            "channels": [
                {
                    "name": channel.get("Channel_name"),
                    "instance_id": channel.get("Channel_instID"),
                    "uuid": channel.get("UUID"),
                    "file": channel.get("Filename"),
                }
                for channel in patch.channels
            ],
        }
        for patch in info.patches
    ]
    if as_json:
        print(
            json.dumps(
                {
                    "concert": str(path),
                    "patches": payload,
                    "issues": [issue.__dict__ for issue in info.issues],
                },
                indent=2,
            )
        )
    else:
        for index, patch in enumerate(payload, start=1):
            print(f"{index}. {patch['name']} ({len(patch['channels'])} channels)")
            if patch["error"]:
                print(f"   ERROR: {patch['error']}")
    return 1 if info.issues else 0


def _diagnostics(args: argparse.Namespace) -> int:
    text_controls = {}
    for pair in args.text_control:
        name, _, size = pair.rpartition("=")
        if not name or name in text_controls or not math.isfinite(float(size)) or float(size) <= 0:
            raise ValueError("Use a unique --text-control NAME=SIZE with a positive font size.")
        text_controls[name] = float(size)
    if args.command == "doctor":
        report = doctor(
            args.path, text_controls=text_controls or None, check_audio_units=not args.no_au_check
        )
        issues = report.issues
        payload = report.as_dict()
        if not args.as_json:
            print(
                f"{report.patches} patches, {report.channels} channels, {report.plugins} plugins, "
                f"{report.mappings} mappings. Audio Units: {report.audio_units}."
            )
            print(f"{report.errors} errors, {payload['warnings']} warnings")
    else:
        validate = validate_patch if args.command == "validate-mappings" else validate_concert
        issues = validate(args.path, text_controls=text_controls or None)
        payload = {"path": str(args.path), "issues": [asdict(issue) for issue in issues]}
    if args.as_json:
        print(json.dumps(payload, indent=2))
    elif not issues:
        print(f"OK: {args.path}")
    else:
        for issue in issues:
            print(f"{issue.severity.upper()}: {issue.location}: {issue.message}")
    return int(any(issue.severity == "error" for issue in issues))


def _diff(args: argparse.Namespace) -> int:
    changes = diff_bundles(args.before, args.after, ignore_ids=args.ignore_ids)
    counts = {kind: sum(c.kind == kind for c in changes) for kind in ("added", "removed", "modified")}
    if args.as_json:
        print(json.dumps({"summary": counts, "changes": [c.as_dict() for c in changes]}, indent=2))
    else:
        for change in changes:
            detail = ""
            if change.kind == "modified":
                detail = f": {change.before!r} -> {change.after!r}"
                if str(change.before).startswith("sha256:"):
                    detail = " (binary content changed)"
            print(f"{change.kind.upper()} {' / '.join(change.path)}{detail}")
        print(", ".join(f"{value} {key}" for key, value in counts.items()))
    return 0


def _catalog(args: argparse.Namespace) -> int:
    paths = scan_patch_bundles(args.root)
    manifests = [inspect_patch_manifest(path) for path in paths] if args.inspect else []
    if args.as_json:
        payload: dict[str, object] = {"root": str(args.root), "patches": [str(path) for path in paths]}
        if args.inspect:
            payload["manifests"] = [manifest.as_dict() for manifest in manifests]
        print(json.dumps(payload, indent=2))
    else:
        print(f"Patch bundles: {len(paths)}")
        if args.inspect:
            print(f"Valid manifests: {len(manifests)}")
    return 0


def _compose(args: argparse.Namespace) -> int:
    manifest = compose_patch(
        args.sources,
        args.output,
        name=args.name,
        instance_ids=args.instance_ids,
    )
    print(f"Created {manifest.path} with {len(manifest.channels)} channels.")
    return 0


def _patches(args: argparse.Namespace) -> int:
    entries = enumerate_patches(args.concert)
    if args.as_json:
        print(json.dumps([entry.as_dict() for entry in entries], indent=2))
    else:
        for entry in entries:
            suffix = f" — ERROR: {entry.error}" if entry.error else ""
            print(f"{entry.index}. {entry.name} — {entry.path}{suffix}")
    return 1 if any(entry.error for entry in entries) else 0


def _channel_strips(args: argparse.Namespace) -> int:
    entries = enumerate_channel_strips(args.patch)
    if args.as_json:
        print(json.dumps([entry.as_dict() for entry in entries], indent=2))
    else:
        for entry in entries:
            print(f"{entry.index}. {entry.name} — {entry.path}")
    return 0


def _plugins(args: argparse.Namespace) -> int:
    entries = enumerate_plugins(args.channel_strip)
    if args.as_json:
        print(json.dumps([entry.as_dict() for entry in entries], indent=2))
    else:
        for entry in entries:
            name = entry.name or "Unknown plugin"
            preset = f" — {entry.preset_name}" if entry.preset_name else ""
            print(f"{entry.index}. [{entry.role}] {name}{preset}")
    return 0


def _parameters(args: argparse.Namespace) -> int:
    metadata_roots = () if args.no_metadata else args.metadata_roots
    entries = enumerate_parameters(
        args.channel_strip,
        args.plugin_index,
        metadata_roots=metadata_roots,
    )
    if args.as_json:
        print(json.dumps([entry.as_dict() for entry in entries], indent=2))
    else:
        for entry in entries:
            label = entry.name or entry.identifier or f"byte offset {entry.byte_offset}"
            display = entry.display_value
            if display is None:
                display = str(entry.value) if entry.value is not None else entry.raw_bits or "unavailable"
            print(f"{entry.address}. {label} = {display}")
    return 0


def _parameter_metadata(args: argparse.Namespace) -> int:
    table = discover_parameter_metadata(args.plugin_name, args.metadata_roots)
    if table is None:
        if args.as_json:
            print("null")
        else:
            print(f"No installed parameter metadata found for {args.plugin_name!r}.")
        return 1
    if args.as_json:
        print(json.dumps(table.as_dict(), indent=2))
    else:
        print(f"{table.plugin_name} — {table.path}")
        for entry in table.entries:
            print(f"{entry.parameter_id}. {entry.name}")
    return 0


def _mappings(args: argparse.Namespace) -> int:
    entries = enumerate_screen_control_mappings(args.patch)
    if args.as_json:
        print(json.dumps([entry.as_dict() for entry in entries], indent=2))
    else:
        for entry in entries:
            destination = entry.target_channel or "Unresolved destination"
            detail = ""
            if entry.plugin_slot is not None:
                detail = f" slot {entry.plugin_slot}"
            if entry.parameter_index is not None:
                detail += f" parameter {entry.parameter_index}"
            print(f"{entry.control}[{entry.mapping_index}] -> {destination}{detail}")
    return 0


def _edit(args: argparse.Namespace) -> int:
    options = {"dry_run": args.dry_run, "backup": args.backup}
    if args.command != "remove-mapping":
        options.update(
            target_instance_id=args.target_instance_id,
            plugin_slot=args.plugin_slot,
            parameter_index=args.parameter_index,
        )
    if args.command == "copy-mapping":
        changed = copy_screen_control_mapping(
            args.patch, args.source_control, args.target_control, replace=args.replace, **options
        )
        message = f"Copied {args.source_control!r} to {args.target_control!r}"
        if args.parameter_index is not None:
            message += f" and retargeted {changed} plug-in mapping(s)"
    elif args.command == "remove-mapping":
        remove_screen_control_mapping(args.patch, args.control, **options)
        message = f"Removed mappings for {args.control!r}"
    elif args.command == "install-mapping":
        install_screen_control_mapping(
            args.patch, args.template.read_bytes(), args.control, replace=args.replace, **options
        )
        message = f"Installed mapping for {args.control!r}"
    else:
        retarget_screen_control_mapping(args.patch, args.control, **options)
        message = f"Retargeted mappings for {args.control!r}"
    print(("Dry run (no files changed): " if args.dry_run else "") + message + ".")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "inspect":
            return _inspect(args.concert, args.as_json)
        if args.command in {"validate", "validate-mappings", "doctor"}:
            return _diagnostics(args)
        if args.command == "diff":
            return _diff(args)
        if args.command == "controls":
            controls = enumerate_layout_controls(args.concert)
            if args.as_json:
                print(json.dumps([c.as_dict() for c in controls], indent=2))
            else:
                for c in controls:
                    print(
                        f"{c.identity} — {c.object_name or c.control_name or c.control_class} ({c.x}, {c.y})"
                    )
            return 0
        if args.command == "catalog":
            return _catalog(args)
        if args.command == "compose":
            return _compose(args)
        if args.command == "patches":
            return _patches(args)
        if args.command == "channel-strips":
            return _channel_strips(args)
        if args.command == "plugins":
            return _plugins(args)
        if args.command == "parameters":
            return _parameters(args)
        if args.command == "parameter-metadata":
            return _parameter_metadata(args)
        if args.command == "mappings":
            return _mappings(args)
        if args.command.endswith("-mapping"):
            return _edit(args)
    except (ConcertFormatError, OSError, TypeError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
