import json
import plistlib
import shutil
from pathlib import Path
from types import SimpleNamespace

from fixture_factory import TEST_LARGE_TEXT_CONTROL, attributed_text, make_concert
from test_enumeration import _plugin_fixture
from test_layout import _concert
from test_mappings import _install_mapping_fixture

from concert_tools import clone_patch, diff_bundles, doctor, health
from concert_tools.cli import main


def _template(concert: Path) -> Path:
    return concert / "Concert.patch" / "Template.patch"


def test_compare_clone_and_channel_changes(tmp_path):
    patch = _template(make_concert(tmp_path / "A.concert"))
    clone = tmp_path / "Clone.patch"
    clone_patch(patch, clone, name="Template", instance_ids=[40, 50])
    assert diff_bundles(patch, clone)
    assert not diff_bundles(patch, clone, ignore_ids=True)
    file = clone / "data.plist"
    data = plistlib.loads(file.read_bytes())
    data["channels"][1]["Volume"] = 0.4
    file.write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_BINARY))
    changes = diff_bundles(patch, clone, ignore_ids=True)
    assert [c.path for c in changes] == [("channels", "Layer 2.cst", "fields", "Volume")]


def test_diff_reports_patch_removal_and_layout_change(tmp_path, capsys):
    first = _concert(make_concert(tmp_path / "A.concert"), "Knob", 1, 2)
    second = _concert(make_concert(tmp_path / "B.concert"), "Knob", 3, 2)
    root = second / "Concert.patch" / "data.plist"
    root.write_bytes(plistlib.dumps({"nodes": ["Template.patch"]}))
    assert main(["diff", str(first), str(second), "--ignore-ids", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["summary"] == {"added": 0, "removed": 1, "modified": 2}
    assert ["layout", "Knob", "x"] in [item["path"] for item in report["changes"]]
    assert main(["controls", str(second), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["identity"] == "Knob"
    assert main(["diff", str(first), str(_template(first))]) == 2


def test_validation_and_doctor_json(tmp_path, capsys):
    concert = make_concert(tmp_path / "A.concert")
    report = doctor(concert)
    assert (report.patches, report.channels, report.mappings) == (2, 4, 4)
    assert not report.issues
    file = _template(concert) / "data.plist"
    data = plistlib.loads(file.read_bytes())
    ui = data["patch"]["engineNode"]["uiPluginDataDict"]
    ui[TEST_LARGE_TEXT_CONTROL]["storeDict"]["text"] = attributed_text("F")
    file.write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_BINARY))
    for command in ("validate", "doctor", "validate-mappings"):
        path = _template(concert) if command == "validate-mappings" else concert
        assert main([command, str(path), "--json", "--text-control", "Large Text=96"]) == 1
        assert "disagree" in json.loads(capsys.readouterr().out)["issues"][0]["message"]
    file.write_bytes(b'<?xml version="1.0"?><plist>')
    report = doctor(concert)
    assert report.errors and report.mappings == 2


def test_doctor_audio_units_and_unmapped_controls(tmp_path, monkeypatch):
    concert = _concert(make_concert(tmp_path / "A.concert"), "Unused", 1, 2)
    _plugin_fixture(_template(concert) / "Layer 2.cst")
    monkeypatch.setattr(
        health.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="aufx abcd TEST  - FX")
    )
    report = doctor(concert)
    assert report.plugins and report.audio_units == "checked"
    assert any("not listed" in i.message for i in report.issues)
    assert any("Unused" in i.message for i in report.issues)
    assert doctor(concert, check_audio_units=False).audio_units == "skipped"
    monkeypatch.setattr(health.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=""))
    assert doctor(concert).audio_units == "unavailable"


def test_mapping_commands_preserve_backup_and_reveal_changes(tmp_path, capsys):
    patch = _template(make_concert(tmp_path / "A.concert"))
    _install_mapping_fixture(patch)
    original = shutil.copytree(patch, tmp_path / "Original.patch")
    backup = tmp_path / "Backup.patch"
    args = [
        "copy-mapping",
        str(patch),
        "--from-control",
        "Performance Knob",
        "--to-control",
        "New",
        "--backup",
        str(backup),
    ]
    assert main([*args, "--dry-run"]) == 0
    assert not backup.exists() and not diff_bundles(original, patch)
    assert main(args) == 0
    assert not diff_bundles(original, backup)
    assert any(c.path == ("mappings", "New") for c in diff_bundles(backup, patch))
    assert main(["retarget-mapping", str(patch), "--control", "New", "--parameter-index", "31"]) == 0
    assert main(["remove-mapping", str(patch), "--control", "New"]) == 0
    assert not diff_bundles(original, patch)
