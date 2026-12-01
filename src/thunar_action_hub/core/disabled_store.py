import json
import logging
import os
import stat
import tempfile
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from thunar_action_hub.config import get_disabled_actions_path
from thunar_action_hub.core.models import Action, DisabledActionRecord

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1


class DisabledStoreError(Exception):
    """Raised when disabled_actions.json cannot be parsed or saved safely."""


def _copy_action(action: Action, *, enabled: bool) -> Action:
    return replace(
        action,
        enabled=enabled,
        action_types=list(action.action_types),
        localized_names=dict(action.localized_names),
        localized_descriptions=dict(action.localized_descriptions),
        extra_elements=list(action.extra_elements),
    )


def split_actions(
    ordered_actions: Sequence[Action],
) -> tuple[list[Action], list[DisabledActionRecord]]:
    """Split a combined action list into enabled actions and anchored disabled records."""
    enabled: list[Action] = []
    disabled_records: list[DisabledActionRecord] = []
    last_enabled_id: str | None = None

    for index, action in enumerate(ordered_actions):
        if action.enabled:
            enabled.append(_copy_action(action, enabled=True))
            last_enabled_id = action.unique_id
        else:
            disabled_records.append(
                DisabledActionRecord(
                    action=_copy_action(action, enabled=False),
                    insert_after_id=last_enabled_id,
                    relative_index=index,
                )
            )
    return enabled, disabled_records


def merge_actions(
    enabled_actions: Sequence[Action],
    disabled_records: Sequence[DisabledActionRecord],
) -> list[Action]:
    """Merge enabled uca.xml actions with disabled sidecar records deterministically."""
    enabled_list = [_copy_action(action, enabled=True) for action in enabled_actions]
    enabled_ids = {action.unique_id for action in enabled_list}

    anchored: dict[str | None, list[tuple[int, DisabledActionRecord]]] = {}
    orphaned: list[tuple[int, DisabledActionRecord]] = []
    seen_disabled_ids: set[str] = set()

    for order, record in enumerate(disabled_records):
        uid = record.action.unique_id
        if uid in enabled_ids:
            logger.warning(
                "Disabled action '%s' (unique-id '%s') collides with an enabled "
                "action in uca.xml and was omitted during merge.",
                record.action.name,
                uid,
            )
            continue
        if uid in seen_disabled_ids:
            logger.warning(
                "Duplicate disabled action unique-id '%s' for '%s' ignored during merge.",
                uid,
                record.action.name,
            )
            continue
        seen_disabled_ids.add(uid)

        normalized_record = DisabledActionRecord(
            action=_copy_action(record.action, enabled=False),
            insert_after_id=record.insert_after_id,
            relative_index=record.relative_index,
        )
        anchor = normalized_record.insert_after_id
        if anchor is None or anchor in enabled_ids:
            anchored.setdefault(anchor, []).append((order, normalized_record))
        else:
            orphaned.append((order, normalized_record))

    def _sorted_bucket(items: list[tuple[int, DisabledActionRecord]]) -> list[Action]:
        return [
            rec.action
            for _, rec in sorted(items, key=lambda pair: (pair[1].relative_index, pair[0]))
        ]

    merged: list[Action] = []
    merged.extend(_sorted_bucket(anchored.get(None, [])))
    for action in enabled_list:
        merged.append(action)
        merged.extend(_sorted_bucket(anchored.get(action.unique_id, [])))

    for _, orphan in sorted(orphaned, key=lambda pair: (pair[1].relative_index, pair[0])):
        insert_pos = max(0, min(orphan.relative_index, len(merged)))
        merged.insert(insert_pos, orphan.action)

    return merged


class DisabledActionStore:
    def __init__(self, path: Path | None = None) -> None:
        self._explicit_path = path

    @property
    def path(self) -> Path:
        if self._explicit_path is not None:
            return self._explicit_path
        return get_disabled_actions_path()

    def load(self) -> list[DisabledActionRecord]:
        target = self.path
        if not target.exists():
            return []
        try:
            raw_text = target.read_text(encoding="utf-8")
            payload: object = json.loads(raw_text)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DisabledStoreError(
                f"Failed to read disabled actions store '{target}': {exc}"
            ) from exc

        if not isinstance(payload, dict):
            raise DisabledStoreError(f"Invalid disabled store format in '{target}'")

        entries = payload.get("disabled_actions")
        if not isinstance(entries, list):
            raise DisabledStoreError(f"Missing 'disabled_actions' list in '{target}'")

        records: list[DisabledActionRecord] = []
        for idx, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise DisabledStoreError(
                    f"Invalid entry at index {idx} in '{target}'"
                )
            try:
                records.append(DisabledActionRecord.from_dict(entry))
            except ValueError as exc:
                raise DisabledStoreError(
                    f"Invalid record at index {idx} in '{target}': {exc}"
                ) from exc
        return records

    def save(self, records: Sequence[DisabledActionRecord]) -> None:
        target = self.path
        resolved = target.resolve(strict=False) if target.is_symlink() else target
        resolved.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "disabled_actions": [
                DisabledActionRecord(
                    action=_copy_action(rec.action, enabled=False),
                    insert_after_id=rec.insert_after_id,
                    relative_index=rec.relative_index,
                ).to_dict()
                for rec in records
            ],
        }
        serialized = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
        tmp_path: Path | None = None
        try:
            existing_mode: int | None = None
            if resolved.exists():
                existing_mode = stat.S_IMODE(resolved.stat().st_mode)
            fd, tmp_name = tempfile.mkstemp(
                dir=resolved.parent,
                prefix=f".tmp_{resolved.name}_",
            )
            tmp_path = Path(tmp_name)
            os.close(fd)
            with open(tmp_path, "w", encoding="utf-8") as handle:
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_path, existing_mode if existing_mode is not None else 0o600)
            os.replace(tmp_path, resolved)
            tmp_path = None
        except OSError as exc:
            raise DisabledStoreError(
                f"Failed to save disabled actions store '{target}': {exc}"
            ) from exc
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
