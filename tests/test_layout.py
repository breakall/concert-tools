from __future__ import annotations

import plistlib
import zlib
from pathlib import Path

from concert_tools.layout import (
    enumerate_layout_controls,
    extract_layout_controls,
    install_layout_controls,
)


def _layout_archive(identity: str, x: float, y: float) -> bytes:
    objects = [
        "$null",
        {"PluginModels": plistlib.UID(2)},
        {"NS.objects": [plistlib.UID(3)]},
        {
            "pluginIdentity": plistlib.UID(4),
            "RenderLocation": plistlib.UID(6),
            "controlClass": plistlib.UID(7),
            "controlName": plistlib.UID(8),
            "objectName": plistlib.UID(9),
        },
        {"uuidString": plistlib.UID(5)},
        identity,
        f"{{{x}, {y}}}",
        "WsPMSButton",
        "Button",
        "Snapshot",
    ]
    return plistlib.dumps(
        {
            "$version": 100000,
            "$archiver": "NSKeyedArchiver",
            "$top": {"OnScreenObjects": plistlib.UID(1)},
            "$objects": objects,
        },
        fmt=plistlib.FMT_BINARY,
        sort_keys=False,
    )


def _concert(root: Path, identity: str, x: float, y: float) -> Path:
    layout = root / "workspace.layout"
    layout.mkdir(parents=True)
    (layout / "setupZ.layout").write_bytes(zlib.compress(_layout_archive(identity, x, y)))
    return root


def test_extracts_and_installs_controls_with_fresh_identities(tmp_path: Path) -> None:
    source = _concert(tmp_path / "Source.concert", "Button 1", 10, 20)
    target = _concert(tmp_path / "Target.concert", "Existing Control", 1, 2)
    template = tmp_path / "controls.bplist"
    extract_layout_controls(source, ["Button 1"], template)

    [identity] = install_layout_controls(
        target,
        template,
        ["snapshot-1"],
        identity_prefix="Concert Snapshots",
        offset_x=3,
        offset_y=4,
    )

    assert identity.startswith("Concert Snapshots snapshot-1 ")
    controls = enumerate_layout_controls(target)
    assert [control.identity for control in controls] == ["Existing Control", identity]
    assert (controls[1].x, controls[1].y) == (13, 24)
    assert controls[1].control_class == "WsPMSButton"
    assert controls[1].object_name == "Snapshot"


def test_layout_install_does_not_mutate_template_or_existing_control(tmp_path: Path) -> None:
    source = _concert(tmp_path / "Source.concert", "Button 1", 10, 20)
    target = _concert(tmp_path / "Target.concert", "Existing Control", 1, 2)
    template = tmp_path / "controls.bplist"
    extract_layout_controls(source, ["Button 1"], template)
    before = template.read_bytes()

    install_layout_controls(
        target,
        template,
        ["snapshot-1"],
        identity_prefix="Concert Snapshots",
    )

    assert template.read_bytes() == before
    assert enumerate_layout_controls(target)[0].identity == "Existing Control"
