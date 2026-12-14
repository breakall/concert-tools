import plistlib
from pathlib import Path

import pytest
from fixture_factory import make_component_patch, make_concert
from test_enumeration import _named_plugin_block, _pst_payload
from test_mappings import _install_mapping_fixture, _single_mapping_archive

from concert_tools.errors import ConcertFormatError
from concert_tools.mappings import (
    copy_screen_control_mapping,
    enumerate_screen_control_mappings,
    install_screen_control_mapping,
    remove_screen_control_mapping,
    retarget_screen_control_mapping,
)
from concert_tools.ocua import read_mapping_targets
from concert_tools.validation import validate_patch


def _component(tmp_path: Path) -> Path:
    patch = tmp_path / "Indexed.patch"
    make_component_patch(patch, name="Test", instance_ids=[10], controls=["A", "B"], ui={}, labels=["A"])
    return patch


def _snapshot(path: Path) -> dict[str, bytes]:
    return {item.name: item.read_bytes() for item in path.iterdir()}


def test_indexed_host_copy_replace_remove_and_reinstall(tmp_path: Path) -> None:
    patch = _component(tmp_path)
    copy_screen_control_mapping(patch, "A", "C")
    copy_screen_control_mapping(patch, "C", "A", replace=True)
    remove_screen_control_mapping(patch, "B")
    assert [entry.control for entry in enumerate_screen_control_mappings(patch)] == ["A", "C"]
    assert read_mapping_targets((patch / "Layer 1.cst").read_bytes()) == [10, 10]
    assert validate_patch(patch) == []
    remove_screen_control_mapping(patch, "C")
    remove_screen_control_mapping(patch, "A")
    assert enumerate_screen_control_mappings(patch) == ()
    assert validate_patch(patch) == []

    install_screen_control_mapping(
        patch, _single_mapping_archive(), "D", target_instance_id=10, plugin_slot=12
    )
    copy_screen_control_mapping(patch, "D", "E", plugin_slot=13, parameter_index=40)
    retarget_screen_control_mapping(patch, "D", parameter_index=50)
    assert [
        (m.control, m.plugin_slot, m.parameter_index) for m in enumerate_screen_control_mappings(patch)
    ] == [("D", 12, 50), ("E", 13, 40)]
    assert not any(issue.severity == "error" for issue in validate_patch(patch))


def test_dry_run_and_backup_cover_both_files(tmp_path: Path) -> None:
    patch = _component(tmp_path)
    old = _snapshot(patch)
    backup = tmp_path / "Backup.patch"
    remove_screen_control_mapping(patch, "A", dry_run=True, backup=backup)
    assert _snapshot(patch) == old
    assert not backup.exists()
    remove_screen_control_mapping(patch, "A", backup=backup)
    assert _snapshot(backup) == old
    assert all(_snapshot(patch)[key] != old[key] for key in old)


def test_retarget_checks_channel_and_recognized_slots(tmp_path: Path) -> None:
    patch = make_concert(tmp_path / "Show.concert") / "Concert.patch" / "Template.patch"
    _install_mapping_fixture(patch)
    setting = patch / "Layer 2.cst"
    block = _named_plugin_block(slot=14, role=8, name="Test", preset="Test.pst", payload=_pst_payload())
    setting.write_bytes(setting.read_bytes() + block)
    install_screen_control_mapping(
        patch, _single_mapping_archive(), "D", target_instance_id=10, plugin_slot=12
    )
    old = _snapshot(patch)
    with pytest.raises(ConcertFormatError, match="channel instance ID"):
        retarget_screen_control_mapping(patch, "D", target_instance_id=99)
    with pytest.raises(ConcertFormatError, match="slot 12"):
        retarget_screen_control_mapping(patch, "D", target_instance_id=20)
    assert _snapshot(patch) == old
    retarget_screen_control_mapping(patch, "D", target_instance_id=20, plugin_slot=14)
    assert read_mapping_targets((patch / "Layer 1.cst").read_bytes()) == [10, 20, 20]


def test_shared_keyed_reference_is_rejected(tmp_path: Path) -> None:
    patch = _component(tmp_path)
    old = _snapshot(patch)
    obj = plistlib.loads(_single_mapping_archive())
    entry = obj["$objects"][2]
    entry["unknown"] = entry["slot"]
    with pytest.raises(ConcertFormatError, match="shared"):
        install_screen_control_mapping(
            patch, plistlib.dumps(obj, fmt=plistlib.FMT_BINARY), "C", target_instance_id=10, plugin_slot=14
        )
    assert _snapshot(patch) == old


def test_mismatched_host_is_rejected(tmp_path: Path) -> None:
    patch = _component(tmp_path)
    path = patch / "data.plist"
    data = plistlib.loads(path.read_bytes())
    del data["patch"]["engineNode"]["parameterMappingMap"]["storeDict"]["\x01IDENTITY:B"]
    path.write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_BINARY))
    old = _snapshot(patch)
    with pytest.raises(ConcertFormatError, match="controls disagree"):
        copy_screen_control_mapping(patch, "A", "C")
    assert _snapshot(patch) == old
