import json

import pytest

from thunar_action_hub.core.models import (
    ACTION_TYPES,
    Action,
    ActionBundle,
    AssetConflictPolicy,
    ConflictPolicy,
    DependencyCheck,
    DependencyStatus,
    DisabledActionRecord,
    generate_unique_id,
)


def test_generate_unique_id_format_and_uniqueness() -> None:
    ids = [generate_unique_id() for _ in range(50)]
    assert len(set(ids)) == 50
    for uid in ids:
        ts_part, seq_part = uid.split("-")
        assert ts_part.isdigit()
        assert seq_part.isdigit()


def test_action_json_round_trip_preserves_all_fields() -> None:
    action = Action(
        unique_id="1700000000000000-1",
        name="Convert Image",
        icon="image-x-generic",
        command="magick %f %n.png",
        description="Convert image to PNG",
        patterns="*.jpg;*.webp",
        action_types=["image-files"],
        submenu="Images/Convert",
        range="1-5",
        startup_notify=True,
        localized_names={"de": "Bild konvertieren"},
        localized_descriptions={"de": "In PNG umwandeln"},
        extra_elements=['<upper>-1</upper>', '<custom attr="1">val</custom>'],
        enabled=False,
    )
    encoded = json.dumps(action.to_dict())
    decoded = Action.from_dict(json.loads(encoded))
    assert decoded == action


def test_action_from_dict_validates_types_and_assigns_missing_id() -> None:
    fresh = Action()
    assert fresh.action_types == []

    action = Action.from_dict({"name": "Auto ID"})
    assert action.unique_id != ""
    assert action.patterns == "*"
    assert action.action_types == []
    assert action.enabled is True

    with pytest.raises(ValueError):
        Action.from_dict({"name": 123})
    with pytest.raises(ValueError):
        Action.from_dict({"action_types": "image-files"})
    with pytest.raises(ValueError):
        Action.from_dict({"action_types": [1]})
    with pytest.raises(ValueError):
        Action.from_dict({"localized_names": "de"})
    with pytest.raises(ValueError):
        Action.from_dict({"localized_names": {"de": 1}})
    with pytest.raises(ValueError):
        Action.from_dict({"startup_notify": "yes"})
    with pytest.raises(ValueError):
        Action.from_dict({"enabled": "true"})


def test_disabled_record_validation() -> None:
    with pytest.raises(ValueError):
        DisabledActionRecord.from_dict({"action": "bad"})
    with pytest.raises(ValueError):
        DisabledActionRecord.from_dict({"action": {}, "insert_after_id": 42})
    with pytest.raises(ValueError):
        DisabledActionRecord.from_dict({"action": {}, "relative_index": True})


def test_dependency_status_aggregation_and_enums() -> None:
    ok_status = DependencyStatus(
        action_id="1",
        checks=[
            DependencyCheck(
                target="~/bin/tool.sh",
                kind="script",
                state="ok",
                resolved_path="/home/user/bin/tool.sh",
                detail="external (unbundled)",
                external=True,
            )
        ],
    )
    assert ok_status.overall_state == "ok"
    assert ok_status.is_ok
    assert ok_status.resolved_scripts == ["/home/user/bin/tool.sh"]

    unverified_status = DependencyStatus(
        action_id="1b",
        checks=[
            DependencyCheck(target="echo", kind="binary", state="ok"),
            DependencyCheck(target="$EDITOR", kind="binary", state="unverified"),
        ],
    )
    assert unverified_status.overall_state == "unverified"
    assert not unverified_status.is_ok
    assert len(unverified_status.unverified_items) == 1

    warn_status = DependencyStatus(
        action_id="2",
        checks=[
            DependencyCheck(target="$EDITOR", kind="binary", state="unverified"),
            DependencyCheck(target="~/bin/a.sh", kind="script", state="not_executable"),
        ],
    )
    assert warn_status.overall_state == "not_executable"
    assert not warn_status.is_ok
    assert len(warn_status.non_executable_items) == 1

    missing_status = DependencyStatus(
        action_id="3",
        checks=[
            DependencyCheck(target="~/bin/a.sh", kind="script", state="not_executable"),
            DependencyCheck(target="ffmpeg", kind="binary", state="missing"),
        ],
    )
    assert missing_status.overall_state == "missing"
    assert len(missing_status.missing_items) == 1

    parse_status = DependencyStatus(
        action_id="4",
        checks=[DependencyCheck(target="ffmpeg", kind="binary", state="missing")],
        parse_warnings=["Unclosed quote"],
    )
    assert parse_status.overall_state == "parse_error"

    assert set(ACTION_TYPES) == {
        "directories",
        "audio-files",
        "image-files",
        "other-files",
        "text-files",
        "video-files",
    }
    assert ConflictPolicy.OVERWRITE == "overwrite"
    assert AssetConflictPolicy.RENAME == "rename"
    bundle = ActionBundle()
    assert bundle.schema_version == 1
