import plistlib
from pathlib import Path

import pytest
from fixture_factory import TEST_LARGE_TEXT_CONTROL, make_concert, rewrite_synthetic_text

from concert_tools import clone_patch, read_patch_text, rewrite_patch_text
from concert_tools.errors import ConcertFormatError
from concert_tools.transactions import edit_bundle, stage_clone


@pytest.fixture
def template(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr("concert_tools.patch.rewrite_attributed_plain_text", rewrite_synthetic_text)
    return make_concert(tmp_path / "Example.concert") / "Concert.patch" / "Template.patch"


def _contents(path: Path) -> dict[str, bytes]:
    return {item.name: item.read_bytes() for item in path.iterdir()}


def test_final_plist_write_failure_preserves_both_copies(template: Path, monkeypatch) -> None:
    original = _contents(template)
    dump = plistlib.dump

    def fail_final_write(data, handle, **kwargs):
        if str(getattr(handle, "name", "")).endswith("data.plist"):
            assert (Path(handle.name).parent / "Layer 1.cst").read_bytes() != original["Layer 1.cst"]
            raise OSError("simulated full disk")
        return dump(data, handle, **kwargs)

    monkeypatch.setattr(plistlib, "dump", fail_final_write)
    with pytest.raises(OSError, match="full disk"):
        rewrite_patch_text(template, TEST_LARGE_TEXT_CONTROL, "F", embedded_font_size=96.0)
    assert _contents(template) == original
    assert not list(template.parent.glob(".concert-tools-*"))


def test_unexpected_staged_text_is_discarded(template: Path, monkeypatch) -> None:
    original = _contents(template)
    monkeypatch.setattr("concert_tools.patch.rewrite_attributed_plain_text", lambda blob, *_: blob)
    with pytest.raises(ConcertFormatError, match="Staged patch text"):
        rewrite_patch_text(template, TEST_LARGE_TEXT_CONTROL, "F", embedded_font_size=96.0)
    assert _contents(template) == original


def test_text_backup_and_dry_run(template: Path, tmp_path: Path) -> None:
    backup = tmp_path / "Original.patch"
    original = _contents(template)
    rewrite_patch_text(
        template, TEST_LARGE_TEXT_CONTROL, "F", embedded_font_size=96, dry_run=True, backup=backup
    )
    assert _contents(template) == original
    assert not backup.exists()
    rewrite_patch_text(template, TEST_LARGE_TEXT_CONTROL, "F", embedded_font_size=96, backup=backup)
    assert _contents(backup) == original
    assert read_patch_text(template, TEST_LARGE_TEXT_CONTROL) == "F"
    assert _contents(template)["Layer 1.cst"] != original["Layer 1.cst"]
    with pytest.raises(FileExistsError):
        rewrite_patch_text(template, TEST_LARGE_TEXT_CONTROL, "G", backup=backup)
    assert _contents(backup) == original


def test_concurrent_edit_is_not_overwritten(template: Path) -> None:
    with pytest.raises(ConcertFormatError, match="changed during edit"), edit_bundle(template) as staged:
        (staged / "data.plist").write_bytes(b"staged")
        (template / "data.plist").write_bytes(b"concurrent edit")
    assert (template / "data.plist").read_bytes() == b"concurrent edit"


def test_refuses_nested_output_and_symlinks(template: Path) -> None:
    with pytest.raises(ConcertFormatError, match="Destination"):
        clone_patch(template, template / "Nested.patch", name="Nested", instance_ids=[1, 2])
    with (
        pytest.raises(ConcertFormatError, match="Destination"),
        edit_bundle(template, backup=template / "Nested.patch"),
    ):
        pytest.fail("Nested backup accepted")
    (template / "alias").symlink_to(template / "data.plist")
    with pytest.raises(ConcertFormatError, match="Symlink"):
        rewrite_patch_text(template, TEST_LARGE_TEXT_CONTROL, "F")


def test_failed_atomic_publication_preserves_original(template: Path, monkeypatch) -> None:
    original = _contents(template)

    def fail(*args, **kwargs):
        raise OSError("unsupported exchange")

    monkeypatch.setattr("concert_tools.transactions._rename", fail)
    with pytest.raises(OSError, match="unsupported exchange"):
        rewrite_patch_text(template, TEST_LARGE_TEXT_CONTROL, "F", embedded_font_size=96)
    assert _contents(template) == original


def test_clone_never_overwrites_late_arriving_output(template: Path, tmp_path: Path) -> None:
    output = tmp_path / "Clone.patch"
    with pytest.raises(FileExistsError), stage_clone(template, output):
        output.mkdir()
    assert output.is_dir()
    assert not list(output.iterdir())


@pytest.mark.parametrize("link", ["concert", "workspace.layout", "setupZ.layout", "setup.layout"])
def test_layout_reader_rejects_symlinks(tmp_path: Path, link: str) -> None:
    from concert_tools.layout import enumerate_layout_controls

    path = tmp_path / "Target.concert"
    workspace = path / "workspace.layout"
    workspace.mkdir(parents=True)
    if link == "concert":
        alias = tmp_path / "Alias.concert"
        alias.symlink_to(path)
        path = alias
    elif link == "workspace.layout":
        workspace.rmdir()
        workspace.symlink_to(tmp_path)
    else:
        (workspace / link).symlink_to(tmp_path / "Missing")
    with pytest.raises(ConcertFormatError, match="Symlinked workspace"):
        enumerate_layout_controls(path)


def test_layout_dry_run_and_backup(tmp_path: Path) -> None:
    from test_layout import _concert

    from concert_tools.layout import (
        enumerate_layout_controls,
        extract_layout_controls,
        install_layout_controls,
    )

    concert = _concert(tmp_path / "Source.concert", "Button", 1, 2)
    template = tmp_path / "Controls.plist"
    backup = tmp_path / "Backup.concert"
    extract_layout_controls(concert, ["Button"], template)
    before = enumerate_layout_controls(concert)
    install_layout_controls(concert, template, ["New"], identity_prefix="Extra", dry_run=True, backup=backup)
    assert enumerate_layout_controls(concert) == before
    assert not backup.exists()
    added = install_layout_controls(concert, template, ["New"], identity_prefix="Extra", backup=backup)
    assert enumerate_layout_controls(backup) == before
    assert enumerate_layout_controls(concert)[1].identity == added[0]


def test_mac_staging_disables_copy_on_write_clones(template: Path, tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    from concert_tools import transactions

    calls = []

    def capture_copy(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0)

    target = tmp_path / "Stage.patch"
    monkeypatch.setattr(transactions, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(transactions.subprocess, "run", capture_copy)
    transactions._copy(template, target)
    assert calls == [["/usr/bin/ditto", "--noclone", template, target]]


def test_clone_rejects_source_change_before_publication(template: Path, tmp_path: Path) -> None:
    destination = tmp_path / "Clone.patch"
    with pytest.raises(ConcertFormatError, match="changed during cloning"), stage_clone(template, destination):
        (template / "Layer 1.cst").write_bytes(b"concurrent edit")
    assert not destination.exists()


def test_clone_clears_embedded_text_independently(template: Path, tmp_path: Path) -> None:
    from concert_tools.ocua import read_sized_layout_text, rewrite_sized_layout_text

    destination = tmp_path / "Cleared.patch"
    original = _contents(template)
    with stage_clone(template, destination) as staged:
        setting = staged / "Layer 1.cst"
        setting.write_bytes(rewrite_sized_layout_text(setting.read_bytes(), {48.0: ("Template note", "")}))
        assert _contents(template) == original
    assert _contents(template) == original
    result = (destination / "Layer 1.cst").read_bytes()
    assert read_sized_layout_text(result, (48.0, 96.0)) == {48.0: "", 96.0: "D"}
