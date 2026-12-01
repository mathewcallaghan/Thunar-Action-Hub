import logging
from pathlib import Path

import pytest

from thunar_action_hub.core.disabled_store import (
    DisabledActionStore,
    DisabledStoreError,
    merge_actions,
    split_actions,
)
from thunar_action_hub.core.models import Action, DisabledActionRecord


def _make_action(uid: str, name: str, *, enabled: bool = True) -> Action:
    return Action(unique_id=uid, name=name, command=f"echo {uid}", enabled=enabled)


def test_missing_store_returns_empty_list(xdg_data_home: Path) -> None:
    store = DisabledActionStore()
    assert store.path == xdg_data_home / "thunar-action-hub" / "disabled_actions.json"
    assert store.load() == []


def test_save_and_load_round_trip_with_explicit_path(tmp_path: Path) -> None:
    store_path = tmp_path / "nested" / "disabled.json"
    store = DisabledActionStore(path=store_path)
    records = [
        DisabledActionRecord(
            action=Action(
                unique_id="100-1",
                name="Disabled Tool",
                command="echo hi",
                localized_names={"fr": "Outil désactivé"},
                extra_elements=["<upper>-1</upper>"],
                enabled=True,
            ),
            insert_after_id="99-1",
            relative_index=3,
        )
    ]

    store.save(records)
    assert store_path.exists()
    assert (store_path.stat().st_mode & 0o777) == 0o600
    assert not list(store_path.parent.glob(".tmp_*"))

    loaded = store.load()
    assert len(loaded) == 1
    assert loaded[0].insert_after_id == "99-1"
    assert loaded[0].relative_index == 3
    assert loaded[0].action.enabled is False
    assert loaded[0].action.localized_names == {"fr": "Outil désactivé"}
    assert loaded[0].action.extra_elements == ["<upper>-1</upper>"]


def test_load_raises_on_corrupt_or_invalid_store(tmp_path: Path) -> None:
    store_path = tmp_path / "disabled.json"
    store = DisabledActionStore(path=store_path)

    store_path.write_text("{not json", encoding="utf-8")
    with pytest.raises(DisabledStoreError):
        store.load()

    store_path.write_text("[]", encoding="utf-8")
    with pytest.raises(DisabledStoreError):
        store.load()

    store_path.write_text('{"disabled_actions": "bad"}', encoding="utf-8")
    with pytest.raises(DisabledStoreError):
        store.load()

    store_path.write_text('{"disabled_actions": ["bad"]}', encoding="utf-8")
    with pytest.raises(DisabledStoreError):
        store.load()

    store_path.write_text(
        '{"disabled_actions": [{"action": {}, "relative_index": "bad"}]}',
        encoding="utf-8",
    )
    with pytest.raises(DisabledStoreError):
        store.load()


def test_save_cleans_up_temp_file_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_path = tmp_path / "disabled.json"
    store = DisabledActionStore(path=store_path)

    def _boom(src: Path, dst: Path) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("thunar_action_hub.core.disabled_store.os.replace", _boom)
    with pytest.raises(DisabledStoreError):
        store.save([DisabledActionRecord(action=_make_action("1-1", "A", enabled=False))])
    assert not list(tmp_path.glob(".tmp_*"))


def test_save_preserves_symlink_target_permissions_and_dangling_symlink(tmp_path: Path) -> None:
    dotfiles_dir = tmp_path / "dotfiles"
    target_dir = tmp_path / "xdg_data"
    target_dir.mkdir()
    real_file = dotfiles_dir / "disabled.json"
    symlink_path = target_dir / "disabled.json"
    symlink_path.symlink_to(real_file)

    # Dangling symlink becomes populated without replacing the symlink itself.
    store = DisabledActionStore(path=symlink_path)
    assert store.load() == []
    store.save([DisabledActionRecord(action=_make_action("1-1", "Hidden", enabled=False))])
    assert symlink_path.is_symlink()
    assert real_file.exists()

    real_file.chmod(0o640)
    store.save([DisabledActionRecord(action=_make_action("1-2", "Hidden2", enabled=False))])
    assert symlink_path.is_symlink()
    assert (real_file.stat().st_mode & 0o777) == 0o640
    assert not list(target_dir.glob(".tmp_*"))
    assert not list(dotfiles_dir.glob(".tmp_*"))


def test_split_and_merge_preserves_exact_ordering_and_clamps_orphans(
    caplog: pytest.LogCaptureFixture,
) -> None:
    combined = [
        _make_action("d0", "Top Disabled", enabled=False),
        _make_action("e1", "First Enabled", enabled=True),
        _make_action("d1", "Mid Disabled 1", enabled=False),
        _make_action("d2", "Mid Disabled 2", enabled=False),
        _make_action("e2", "Second Enabled", enabled=True),
        _make_action("d3", "End Disabled", enabled=False),
    ]

    enabled, records = split_actions(combined)
    assert [a.unique_id for a in enabled] == ["e1", "e2"]
    assert [(r.action.unique_id, r.insert_after_id, r.relative_index) for r in records] == [
        ("d0", None, 0),
        ("d1", "e1", 2),
        ("d2", "e1", 3),
        ("d3", "e2", 5),
    ]

    rebuilt = merge_actions(enabled, records)
    assert [a.unique_id for a in rebuilt] == ["d0", "e1", "d1", "d2", "e2", "d3"]
    assert [a.enabled for a in rebuilt] == [False, True, False, False, True, False]

    # Duplicate ID present in enabled wins; orphaned anchors clamp deterministically.
    extra_records = [
        *records,
        DisabledActionRecord(
            action=_make_action("d1", "Duplicate Disabled", enabled=False),
            insert_after_id="e1",
            relative_index=2,
        ),
        DisabledActionRecord(
            action=_make_action("e2", "Duplicate", enabled=False),
            insert_after_id="e1",
            relative_index=1,
        ),
        DisabledActionRecord(
            action=_make_action("orphan_neg", "Orphan Neg", enabled=False),
            insert_after_id="deleted-id",
            relative_index=-10,
        ),
        DisabledActionRecord(
            action=_make_action("orphan_far", "Orphan Far", enabled=False),
            insert_after_id="deleted-id",
            relative_index=999,
        ),
    ]
    with caplog.at_level(logging.WARNING, logger="thunar_action_hub.core.disabled_store"):
        merged_with_orphans = merge_actions([enabled[1]], extra_records)
    ids = [a.unique_id for a in merged_with_orphans]
    assert ids.count("e2") == 1
    assert ids[0] == "orphan_neg"
    assert ids[-1] == "orphan_far"
    assert any("unique-id 'e2'" in rec.message for rec in caplog.records)
