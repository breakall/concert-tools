from __future__ import annotations

import json
import plistlib
from pathlib import Path

import pytest
from fixture_factory import make_concert

from concert_tools.cli import main
from concert_tools.errors import ConcertFormatError
from concert_tools.mappings import (
    copy_screen_control_mapping,
    enumerate_screen_control_mappings,
    install_screen_control_mapping,
)


def _mapping_archive() -> bytes:
    objects = [
        "$null",
        {"NS.objects": [plistlib.UID(2), plistlib.UID(8)], "$class": plistlib.UID(10)},
        {
            "$class": plistlib.UID(3),
            "kGInstIDKey": 10,
            "slot": plistlib.UID(4),
            "parameterIndex_1": plistlib.UID(5),
            "kHasSavedValueKey": True,
            "kSavedValueDoubleKey": 0.75,
            "rangeLow": plistlib.UID(6),
            "rangeHigh": plistlib.UID(7),
            "kDiscreteStepsKey": False,
            "momentaryType": False,
        },
        {
            "$classname": "MAPlugInParameterMapping",
            "$classes": ["MAPlugInParameterMapping", "MAMapping", "NSObject"],
        },
        12,
        29,
        450,
        -1,
        {
            "$class": plistlib.UID(9),
            "kGInstIDKey": 20,
            "kHasSavedValueKey": True,
            "kSavedValueFloatKey": 1.0,
            "rangeLow": 0,
            "rangeHigh": 1,
            "kDiscreteStepsKey": True,
            "momentaryType": True,
        },
        {
            "$classname": "MAChannelParameterMapping",
            "$classes": ["MAChannelParameterMapping", "MAMapping", "NSObject"],
        },
        {"$classname": "NSMutableArray", "$classes": ["NSMutableArray", "NSArray"]},
    ]
    return plistlib.dumps(
        {
            "$version": 100000,
            "$archiver": "NSKeyedArchiver",
            "$top": {"root": plistlib.UID(1)},
            "$objects": objects,
        },
        fmt=plistlib.FMT_BINARY,
        sort_keys=False,
    )


def _single_mapping_archive() -> bytes:
    archive = plistlib.loads(_mapping_archive())
    archive["$objects"][1]["NS.objects"] = [plistlib.UID(2)]
    return plistlib.dumps(archive, fmt=plistlib.FMT_BINARY, sort_keys=False)


def _install_mapping_fixture(patch: Path) -> None:
    data_path = patch / "data.plist"
    with data_path.open("rb") as handle:
        data = plistlib.load(handle)
    data["patch"]["engineNode"]["parameterMappingMap"]["storeDict"] = {
        "\x01IDENTITY:Performance Knob": _mapping_archive()
    }
    with data_path.open("wb") as handle:
        plistlib.dump(data, handle, fmt=plistlib.FMT_BINARY, sort_keys=False)


def test_enumerates_screen_control_mappings_and_resolves_channels(tmp_path: Path) -> None:
    concert = make_concert(tmp_path / "Fixture.concert")
    patch = concert / "Concert.patch" / "Template.patch"
    _install_mapping_fixture(patch)

    mappings = enumerate_screen_control_mappings(patch)

    assert len(mappings) == 2
    first, second = mappings
    assert first.control == "Performance Knob"
    assert first.mapping_index == 1
    assert first.mapping_class == "MAPlugInParameterMapping"
    assert (first.target_instance_id, first.target_channel) == (10, "Layer 1")
    assert (first.plugin_slot, first.parameter_index) == (12, 29)
    assert (first.saved_value, first.range_low, first.range_high) == (0.75, 450.0, -1.0)
    assert not first.discrete_steps
    assert not first.momentary
    assert second.mapping_class == "MAChannelParameterMapping"
    assert (second.target_instance_id, second.target_channel) == (20, "Layer 2")
    assert second.plugin_slot is None
    assert second.parameter_index is None
    assert second.discrete_steps
    assert second.momentary


def test_mappings_cli_is_an_independent_json_call(tmp_path: Path, capsys) -> None:
    concert = make_concert(tmp_path / "Fixture.concert")
    patch = concert / "Concert.patch" / "Template.patch"
    _install_mapping_fixture(patch)

    assert main(["mappings", str(patch), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload) == 2
    assert payload[0]["control"] == "Performance Knob"
    assert payload[0]["target_channel"] == "Layer 1"


def test_copies_mapping_and_retargets_only_plugin_parameter_indexes(tmp_path: Path) -> None:
    concert = make_concert(tmp_path / "Fixture.concert")
    patch = concert / "Concert.patch" / "Template.patch"
    _install_mapping_fixture(patch)
    data_path = patch / "data.plist"
    with data_path.open("rb") as handle:
        original_data = plistlib.load(handle)
    original_blob = original_data["patch"]["engineNode"]["parameterMappingMap"]["storeDict"][
        "\x01IDENTITY:Performance Knob"
    ]

    changed = copy_screen_control_mapping(
        patch,
        "Performance Knob",
        "Snapshot Button",
        parameter_index=31,
    )

    assert changed == 1
    mappings = enumerate_screen_control_mappings(patch)
    copied = [entry for entry in mappings if entry.control == "Snapshot Button"]
    assert len(copied) == 2
    assert copied[0].parameter_index == 31
    assert copied[0].target_instance_id == 10
    assert copied[0].saved_value == pytest.approx(0.75)
    assert not copied[0].discrete_steps
    assert copied[1].parameter_index is None
    assert copied[1].target_instance_id == 20
    assert copied[1].saved_value == pytest.approx(1.0)
    assert copied[1].discrete_steps
    with data_path.open("rb") as handle:
        revised_data = plistlib.load(handle)
    copied_blob = revised_data["patch"]["engineNode"]["parameterMappingMap"]["storeDict"][
        "\x01IDENTITY:Snapshot Button"
    ]
    assert len(copied_blob) == len(original_blob)
    assert sum(old != new for old, new in zip(original_blob, copied_blob, strict=True)) == 1


def test_copy_mapping_refuses_to_replace_an_existing_target_by_default(tmp_path: Path) -> None:
    concert = make_concert(tmp_path / "Fixture.concert")
    patch = concert / "Concert.patch" / "Template.patch"
    _install_mapping_fixture(patch)
    copy_screen_control_mapping(patch, "Performance Knob", "Snapshot Button")

    with pytest.raises(FileExistsError, match="already has a mapping"):
        copy_screen_control_mapping(patch, "Performance Knob", "Snapshot Button")


def test_copy_mapping_cli_reports_retargeted_count(tmp_path: Path, capsys) -> None:
    concert = make_concert(tmp_path / "Fixture.concert")
    patch = concert / "Concert.patch" / "Template.patch"
    _install_mapping_fixture(patch)

    assert (
        main(
            [
                "copy-mapping",
                str(patch),
                "--from-control",
                "Performance Knob",
                "--to-control",
                "Snapshot Button",
                "--parameter-index",
                "33",
            ]
        )
        == 0
    )
    assert "retargeted 1 plug-in mapping(s)" in capsys.readouterr().out


def test_installs_exact_mapping_template_with_byte_preserving_destination_rewrites(
    tmp_path: Path,
) -> None:
    concert = make_concert(tmp_path / "Fixture.concert")
    patch = concert / "Concert.patch" / "Template.patch"
    blob = _single_mapping_archive()
    data_path = patch / "data.plist"
    data = plistlib.load(data_path.open("rb"))
    data["patch"]["engineNode"]["parameterMappingMap"]["storeDict"] = {}
    plistlib.dump(data, data_path.open("wb"), fmt=plistlib.FMT_BINARY, sort_keys=False)

    install_screen_control_mapping(
        patch,
        blob,
        "Generated Snapshot",
        target_instance_id=20,
        plugin_slot=14,
    )

    [mapping] = [
        entry
        for entry in enumerate_screen_control_mappings(patch)
        if entry.control == "Generated Snapshot"
    ]
    assert mapping.target_channel == "Layer 2"
    assert mapping.plugin_slot == 14
    assert mapping.parameter_index == 29
    data = plistlib.load(data_path.open("rb"))
    installed = data["patch"]["engineNode"]["parameterMappingMap"]["storeDict"][
        "\x01IDENTITY:Generated Snapshot"
    ]
    assert len(installed) == len(blob)


def test_rejects_malformed_mapping_archive(tmp_path: Path) -> None:
    concert = make_concert(tmp_path / "Fixture.concert")
    patch = concert / "Concert.patch" / "Template.patch"
    data_path = patch / "data.plist"
    with data_path.open("rb") as handle:
        data = plistlib.load(handle)
    data["patch"]["engineNode"]["parameterMappingMap"]["storeDict"] = {
        "\x01IDENTITY:Broken": b"not a keyed archive"
    }
    with data_path.open("wb") as handle:
        plistlib.dump(data, handle, fmt=plistlib.FMT_BINARY, sort_keys=False)

    with pytest.raises(ConcertFormatError, match="Could not enumerate mappings for 'Broken'"):
        enumerate_screen_control_mappings(patch)
