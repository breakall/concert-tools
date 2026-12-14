import plistlib
from pathlib import Path

import pytest
from fixture_factory import (
    TEST_LARGE_TEXT_CONTROL,
    attributed_text,
    make_component_patch,
    make_concert,
    mapping_archive,
)

from concert_tools.validation import validate_concert, validate_patch


@pytest.fixture
def patch(tmp_path: Path) -> Path:
    return make_concert(tmp_path / "Demo.concert") / "Concert.patch" / "Template.patch"


def _change_engine(patch: Path, mutate) -> None:
    path = patch / "data.plist"
    data = plistlib.loads(path.read_bytes())
    mutate(data["patch"]["engineNode"])
    path.write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_BINARY))


def test_invalid_engine_does_not_hide_other_errors(patch: Path) -> None:
    path = patch / "data.plist"
    data = plistlib.loads(path.read_bytes())
    data["patch"]["engineNode"] = []
    path.write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_BINARY))
    second = patch.parent / "Second.patch"
    _change_engine(second, lambda engine: engine.pop("parameterMappingMap"))
    issues = validate_concert(patch.parent.parent)
    assert [issue.location for issue in issues] == [patch.name, second.name]
    assert "engine node" in issues[0].message
    assert "without an outer mapping store" in issues[1].message


def test_flat_mapping_copy_preserves_multiplicity(patch: Path) -> None:
    assert not validate_patch(patch)
    _change_engine(
        patch,
        lambda engine: engine["parameterMappingMap"]["storeDict"].update(
            controls=mapping_archive([10, 20, 10])
        ),
    )
    assert "counts disagree" in validate_patch(patch)[0].message


def test_display_warning_and_explicit_size_check(patch: Path) -> None:
    assert not validate_concert(patch.parent.parent, text_controls={"Large Text": 96})
    _change_engine(
        patch,
        lambda engine: engine["uiPluginDataDict"][TEST_LARGE_TEXT_CONTROL]["storeDict"].update(
            text=attributed_text("changed")
        ),
    )
    assert validate_patch(patch)[0].severity == "warning"
    (issue,) = validate_patch(patch, text_controls={TEST_LARGE_TEXT_CONTROL: 96})
    assert issue.severity == "error"
    assert "disagree" in issue.message
    assert "Expected one" in validate_patch(patch, text_controls={"Large Text": 30})[0].message


@pytest.mark.parametrize(
    "change, expected",
    [
        ("name", "controls disagree"),
        ("parameterIndex_1", "parameter 123"),
        ("slot", "slot 123"),
        ("kGInstIDKey", "Unknown target channel"),
        ("order", "Mapping 1"),
    ],
)
def test_identity_coordinates_and_order(tmp_path: Path, change: str, expected: str) -> None:
    patch = tmp_path / "Layered.patch"
    make_component_patch(patch, name="Demo", instance_ids=[12, 13], controls=["A", "B"], ui={}, labels=[])
    assert not validate_patch(patch)

    def change_mapping(engine):
        store = engine["parameterMappingMap"]["storeDict"]
        key = "\x01IDENTITY:A"
        if change == "name":
            store["\x01IDENTITY:C"] = store.pop(key)
            return
        archive = plistlib.loads(store[key])
        if change == "order":
            archive["$objects"][archive["$top"]["root"].data]["NS.objects"].reverse()
        else:
            archive["$objects"][1][change] = 123
        store[key] = plistlib.dumps(archive, fmt=plistlib.FMT_BINARY)

    _change_engine(patch, change_mapping)
    issues = validate_patch(patch)
    assert any(expected in issue.message and issue.severity == "error" for issue in issues)
    if change == "slot":
        assert any("resolve plugin slot 123" in issue.message for issue in issues)


def test_standalone_validation_rejects_symlinked_plist(patch: Path) -> None:
    path = patch / "data.plist"
    path.rename(patch / "backup")
    path.symlink_to("backup")
    assert "Symlinked" in validate_patch(patch)[0].message
