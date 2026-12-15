import pytest
from fixture_factory import (
    TEST_LARGE_TEXT_CONTROL,
    _ArchiveTable,
    _dictionary,
    _identity,
    make_concert,
    rewrite_synthetic_text,
    ucua_block,
)

from concert_tools import read_embedded_text, read_patch_text, synchronize_patch_text
from concert_tools.errors import ConcertFormatError


def _labels(names):
    table = _ArchiveTable()
    shared = table.add("F")
    entries = []
    for name in names:
        text = table.add({"NSString": shared})
        record = _dictionary(table, [(table.add("text"), text)])
        entries.append((_identity(table, name), record))
    labels = _dictionary(table, entries)
    root = _dictionary(table, [(table.add("kLgControlLabelLookupKey"), labels)])
    return ucua_block(table.dump("dictionary", root))


def test_named_display_in_second_layer_wins_over_font_and_preserves_shared_text(tmp_path, monkeypatch):
    patch = make_concert(tmp_path / "Test.concert") / "Concert.patch/Template.patch"
    monkeypatch.setattr("concert_tools.patch.rewrite_attributed_plain_text", rewrite_synthetic_text)
    name = TEST_LARGE_TEXT_CONTROL.split(":")[-1]
    host = patch / "Layer 2.cst"
    host.write_bytes(host.read_bytes() + _labels([name, "Another"]))
    first = (patch / "Layer 1.cst").read_bytes()
    assert read_embedded_text(patch, name) == "F"
    synchronize_patch_text(patch, TEST_LARGE_TEXT_CONTROL, "Bb", fallback_size=96)
    assert read_embedded_text(patch, name) == read_patch_text(patch, TEST_LARGE_TEXT_CONTROL) == "Bb"
    assert read_embedded_text(patch, "Another") == "F"
    assert (patch / "Layer 1.cst").read_bytes() == first


@pytest.mark.parametrize("copies", [0, 2])
def test_missing_or_ambiguous_label_fails_without_writing(tmp_path, copies):
    patch = make_concert(tmp_path / "Test.concert") / "Concert.patch/Template.patch"
    host = patch / "Layer 2.cst"
    name = TEST_LARGE_TEXT_CONTROL.split(":")[-1]
    host.write_bytes(host.read_bytes() + _labels(["Other"] + [name] * copies))
    original = {f.name: f.read_bytes() for f in patch.iterdir()}
    with pytest.raises(ConcertFormatError, match="Expected one embedded"):
        synchronize_patch_text(patch, TEST_LARGE_TEXT_CONTROL, "G", fallback_size=96)
    assert original == {f.name: f.read_bytes() for f in patch.iterdir()}


def test_single_style_outer_key_preserves_formatting_without_swift(tmp_path):
    import plistlib

    patch = make_concert(tmp_path / "Test.concert") / "Concert.patch/Template.patch"
    path = patch / "data.plist"
    data = plistlib.loads(path.read_bytes())
    store = data["patch"]["engineNode"]["uiPluginDataDict"][TEST_LARGE_TEXT_CONTROL]["storeDict"]
    archive = {
        "$archiver": "NSKeyedArchiver",
        "$top": {"root": plistlib.UID(1)},
        "$objects": [
            "$null",
            {"NSString": plistlib.UID(2), "NSAttributes": plistlib.UID(3)},
            "F",
            {"NSSize": 96.0},
        ],
    }
    store["text"] = plistlib.dumps(archive, fmt=plistlib.FMT_BINARY)
    path.write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_BINARY))
    synchronize_patch_text(patch, TEST_LARGE_TEXT_CONTROL, "F#", fallback_size=96)
    result = plistlib.loads(path.read_bytes())["patch"]["engineNode"]["uiPluginDataDict"]
    archive["$objects"][2] = "F#"
    assert plistlib.loads(result[TEST_LARGE_TEXT_CONTROL]["storeDict"]["text"]) == archive
    assert read_embedded_text(patch, TEST_LARGE_TEXT_CONTROL, fallback_size=96) == "F#"
