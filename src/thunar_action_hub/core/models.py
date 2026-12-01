from __future__ import annotations

import itertools
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

ACTION_TYPES: tuple[str, ...] = (
    "directories",
    "audio-files",
    "image-files",
    "other-files",
    "text-files",
    "video-files",
)

_UNIQUE_ID_COUNTER = itertools.count(1)


def generate_unique_id() -> str:
    """Generate a Thunar-compatible unique ID (<epoch_microseconds>-<counter>)."""
    timestamp_us = time.time_ns() // 1000
    counter = next(_UNIQUE_ID_COUNTER)
    return f"{timestamp_us}-{counter}"


class ConflictPolicy(StrEnum):
    OVERWRITE = "overwrite"
    IMPORT_AS_COPY = "import_as_copy"
    SKIP = "skip"


class AssetConflictPolicy(StrEnum):
    OVERWRITE = "overwrite"
    KEEP_EXISTING = "keep_existing"
    RENAME = "rename"


DependencyKind = Literal["binary", "script", "syntax"]
DependencyState = Literal["ok", "unverified", "missing", "not_executable", "parse_error"]


@dataclass(slots=True)
class DependencyCheck:
    target: str
    kind: DependencyKind
    state: DependencyState
    resolved_path: str | None = None
    hint: str = ""
    detail: str = ""
    external: bool = False


@dataclass(slots=True)
class DependencyStatus:
    action_id: str
    checks: list[DependencyCheck] = field(default_factory=list)
    parse_warnings: list[str] = field(default_factory=list)

    @property
    def overall_state(self) -> DependencyState:
        if self.parse_warnings or any(c.state == "parse_error" for c in self.checks):
            return "parse_error"
        if any(c.state == "missing" for c in self.checks):
            return "missing"
        if any(c.state == "not_executable" for c in self.checks):
            return "not_executable"
        if any(c.state == "unverified" for c in self.checks):
            return "unverified"
        return "ok"

    @property
    def is_ok(self) -> bool:
        return self.overall_state == "ok"

    @property
    def unverified_items(self) -> list[DependencyCheck]:
        return [c for c in self.checks if c.state == "unverified"]

    @property
    def missing_items(self) -> list[DependencyCheck]:
        return [c for c in self.checks if c.state == "missing"]

    @property
    def non_executable_items(self) -> list[DependencyCheck]:
        return [c for c in self.checks if c.state == "not_executable"]

    @property
    def resolved_scripts(self) -> list[str]:
        return [
            c.resolved_path
            for c in self.checks
            if c.kind == "script" and c.resolved_path is not None
        ]


def _coerce_str(value: object, field_name: str, default: str = "") -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f"Expected string for '{field_name}'")
    return value


def _coerce_str_list(value: object, field_name: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"Expected list of strings for '{field_name}'")
    return list(value)


def _coerce_str_dict(value: object, field_name: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError(f"Expected mapping for '{field_name}'")
    result: dict[str, str] = {}
    for k, v in value.items():
        if not isinstance(k, str) or not isinstance(v, str):
            raise ValueError(f"Expected string keys and values for '{field_name}'")
        result[k] = v
    return result


@dataclass(slots=True)
class Action:
    unique_id: str = field(default_factory=generate_unique_id)
    name: str = ""
    icon: str = ""
    command: str = ""
    description: str = ""
    patterns: str = "*"
    action_types: list[str] = field(default_factory=list)
    submenu: str = ""
    range: str = ""
    startup_notify: bool = False
    localized_names: dict[str, str] = field(default_factory=dict)
    localized_descriptions: dict[str, str] = field(default_factory=dict)
    extra_elements: list[str] = field(default_factory=list)
    enabled: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "unique_id": self.unique_id,
            "name": self.name,
            "icon": self.icon,
            "command": self.command,
            "description": self.description,
            "patterns": self.patterns,
            "action_types": list(self.action_types),
            "submenu": self.submenu,
            "range": self.range,
            "startup_notify": self.startup_notify,
            "localized_names": dict(self.localized_names),
            "localized_descriptions": dict(self.localized_descriptions),
            "extra_elements": list(self.extra_elements),
            "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> Action:
        unique_id = _coerce_str(data.get("unique_id"), "unique_id")
        if not unique_id:
            unique_id = generate_unique_id()
        startup_raw = data.get("startup_notify", False)
        if not isinstance(startup_raw, bool):
            raise ValueError("Expected bool for 'startup_notify'")
        enabled_raw = data.get("enabled", True)
        if not isinstance(enabled_raw, bool):
            raise ValueError("Expected bool for 'enabled'")

        return cls(
            unique_id=unique_id,
            name=_coerce_str(data.get("name"), "name"),
            icon=_coerce_str(data.get("icon"), "icon"),
            command=_coerce_str(data.get("command"), "command"),
            description=_coerce_str(data.get("description"), "description"),
            patterns=_coerce_str(data.get("patterns"), "patterns", default="*"),
            action_types=_coerce_str_list(data.get("action_types"), "action_types"),
            submenu=_coerce_str(data.get("submenu"), "submenu"),
            range=_coerce_str(data.get("range"), "range"),
            startup_notify=startup_raw,
            localized_names=_coerce_str_dict(data.get("localized_names"), "localized_names"),
            localized_descriptions=_coerce_str_dict(
                data.get("localized_descriptions"), "localized_descriptions"
            ),
            extra_elements=_coerce_str_list(data.get("extra_elements"), "extra_elements"),
            enabled=enabled_raw,
        )


@dataclass(slots=True)
class DisabledActionRecord:
    action: Action
    insert_after_id: str | None = None
    relative_index: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "action": self.action.to_dict(),
            "insert_after_id": self.insert_after_id,
            "relative_index": self.relative_index,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> DisabledActionRecord:
        action_raw = data.get("action")
        if not isinstance(action_raw, Mapping):
            raise ValueError("Expected mapping for 'action'")
        action = Action.from_dict(action_raw)
        action.enabled = False

        anchor_raw = data.get("insert_after_id")
        if anchor_raw is not None and not isinstance(anchor_raw, str):
            raise ValueError("Expected string or null for 'insert_after_id'")

        rel_raw = data.get("relative_index", 0)
        if isinstance(rel_raw, bool) or not isinstance(rel_raw, int):
            raise ValueError("Expected integer for 'relative_index'")

        return cls(
            action=action,
            insert_after_id=anchor_raw,
            relative_index=rel_raw,
        )


@dataclass(slots=True)
class ActionBundle:
    schema_version: int = 1
    created_at: str = ""
    bundle_type: Literal["selective", "full_backup"] = "selective"
    actions: list[Action] = field(default_factory=list)
    disabled_records: list[DisabledActionRecord] = field(default_factory=list)
    scripts: dict[str, str] = field(default_factory=dict)
    icons: dict[str, str] = field(default_factory=dict)
    checksums: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
