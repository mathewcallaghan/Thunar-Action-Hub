import re
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QFont, QIcon
from PyQt6.QtWidgets import QApplication, QStyle

from thunar_action_hub.config import expand_user_path_token, get_managed_scripts_dir
from thunar_action_hub.core.auditor import (
    _PYTHON_INTERPRETERS,
    _PYTHON_VALUE_FLAGS,
    _SHELL_VALUE_FLAGS,
    _extract_c_payload,
    _is_explicit_path,
)
from thunar_action_hub.core.models import Action, DependencyStatus
from thunar_action_hub.ui.theme import is_dark_palette, resolve_action_icon, status_colors

COL_ENABLED = 0
COL_NAME = 1
COL_SUBMENU = 2
COL_COMMAND = 3
COL_PATTERNS = 4
COL_STATUS = 5

_HEADERS = ("On", "Name", "Submenu", "Command", "Patterns", "Status")


def _clone_action(action: Action) -> Action:
    return replace(
        action,
        action_types=list(action.action_types),
        localized_names=dict(action.localized_names),
        localized_descriptions=dict(action.localized_descriptions),
        extra_elements=list(action.extra_elements),
    )


_THUNAR_PARAM_RE = re.compile(r"%(?:[fFdDnNuU]|%)")
_SHELL_OPERATOR_TOKEN_RE = re.compile(r"^[;|&<>]+$")
_DIRECT_INTERPRETERS = frozenset({"bash", "dash", "sh", "zsh", "python", "python3"})


def _relative_to_managed(
    candidate: Path,
    managed_roots: Sequence[Path],
) -> str | None:
    resolved_candidate = candidate.resolve(strict=False)
    has_parent_ref = ".." in candidate.parts
    for root in managed_roots:
        pairs = (
            ((resolved_candidate, root.resolve(strict=False)),)
            if has_parent_ref
            else ((candidate, root), (resolved_candidate, root.resolve(strict=False)))
        )
        for cand_path, root_path in pairs:
            if cand_path != root_path and cand_path.is_relative_to(root_path):
                return cand_path.relative_to(root_path).as_posix()
    return None


def _find_script_token_index(tokens: Sequence[str]) -> int | None:
    if not tokens:
        return None
    head = tokens[0]
    if head not in _DIRECT_INTERPRETERS:
        return 0
    rest = tokens[1:]
    is_python = head in _PYTHON_INTERPRETERS
    value_flags = _PYTHON_VALUE_FLAGS if is_python else _SHELL_VALUE_FLAGS
    has_c, _ = _extract_c_payload(rest, value_flags=value_flags)
    if has_c:
        return None
    idx = 0
    while idx < len(rest):
        arg = rest[idx]
        if arg == "--":
            return 1 + idx + 1 if idx + 1 < len(rest) else None
        if is_python and arg == "-m":
            return None
        if arg in value_flags:
            idx += 2
            continue
        if arg.startswith("-") or (not is_python and arg.startswith("+")):
            idx += 1
            continue
        return 1 + idx
    return None


def _format_display_command(command: str, scripts_dir: Path | None = None) -> str:
    if not command.strip():
        return command

    raw_root = scripts_dir if scripts_dir is not None else get_managed_scripts_dir()
    home = Path.home().resolve(strict=False)
    managed_roots: list[Path] = [raw_root]
    if scripts_dir is None:
        default_portable_root = home / ".local" / "share" / "thunar-action-hub" / "scripts"
        if default_portable_root not in managed_roots:
            managed_roots.append(default_portable_root)

    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";|&<>")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        tokens = command.split()

    if any(_SHELL_OPERATOR_TOKEN_RE.fullmatch(tok) for tok in tokens):
        return command

    target_idx = _find_script_token_index(tokens)
    if target_idx is None:
        return command

    cleaned = _THUNAR_PARAM_RE.sub("", tokens[target_idx]).strip()
    if not cleaned or cleaned.startswith("-"):
        return command
    if _is_explicit_path(cleaned):
        expanded = expand_user_path_token(cleaned, home)
        rel = _relative_to_managed(expanded, managed_roots)
        if rel is not None:
            parts = [f"🛠️ {rel}", *tokens[target_idx + 1 :]]
            return " ".join(parts)
    elif target_idx == 0:
        candidate = (raw_root / cleaned).resolve(strict=False)
        resolved_root = raw_root.resolve(strict=False)
        if (
            candidate != resolved_root
            and candidate.is_relative_to(resolved_root)
            and candidate.is_file()
        ):
            rel = candidate.relative_to(resolved_root).as_posix()
            parts = [f"🛠️ {rel}", *tokens[target_idx + 1 :]]
            return " ".join(parts)

    return command


def _status_label(status: DependencyStatus | None) -> str:
    if status is None:
        return "Unchecked"
    state = status.overall_state
    if state == "ok":
        return "OK"
    if state == "unverified":
        return "⚠ Unverified"
    if state == "not_executable":
        return "⚠ Not Executable"
    if state == "missing":
        return "⚠ Missing"
    return "⚠ Syntax Error"


def _warning_status_icon() -> QIcon:
    app: object = QApplication.instance()
    if isinstance(app, QApplication):
        style = app.style()
        if style is not None:
            return style.standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning)
    return QIcon()


class ActionTableModel(QAbstractTableModel):
    action_toggled = pyqtSignal(int, arguments=["row"])

    def __init__(self, scripts_dir: Path | None = None) -> None:
        super().__init__()
        self._scripts_dir = scripts_dir
        self._actions: list[Action] = []
        self._statuses: dict[str, DependencyStatus] = {}
        self._filter_text: str = ""
        self._visible_indices: list[int] = []
        self._icon_cache: dict[str, QIcon] = {}

    @property
    def filter_text(self) -> str:
        return self._filter_text

    @property
    def is_filtered(self) -> bool:
        return bool(self._filter_text.strip())

    def all_actions(self) -> list[Action]:
        return [_clone_action(a) for a in self._actions]

    def existing_submenus(self) -> list[str]:
        return sorted(
            {action.submenu.strip() for action in self._actions if action.submenu.strip()}
        )

    def batch_set_submenu(self, visible_rows: Sequence[int], new_submenu: str) -> None:
        cleaned = new_submenu.strip().rstrip("/")
        changed_rows: list[int] = []
        for row in visible_rows:
            if 0 <= row < len(self._visible_indices):
                master_idx = self._visible_indices[row]
                if self._actions[master_idx].submenu != cleaned:
                    self._actions[master_idx].submenu = cleaned
                    changed_rows.append(row)
        if not changed_rows:
            return
        if self.is_filtered:
            new_indices = self._matching_indices()
            if new_indices == self._visible_indices:
                top = self.index(min(changed_rows), COL_SUBMENU)
                bottom = self.index(max(changed_rows), COL_SUBMENU)
                self.dataChanged.emit(top, bottom, [Qt.ItemDataRole.DisplayRole])
            else:
                self.beginResetModel()
                self._visible_indices = new_indices
                self.endResetModel()
        else:
            top = self.index(min(changed_rows), COL_SUBMENU)
            bottom = self.index(max(changed_rows), COL_SUBMENU)
            self.dataChanged.emit(top, bottom, [Qt.ItemDataRole.DisplayRole])

    def batch_set_enabled(self, visible_rows: Sequence[int], enabled: bool) -> None:
        changed_rows: list[int] = []
        for row in visible_rows:
            if 0 <= row < len(self._visible_indices):
                master_idx = self._visible_indices[row]
                if self._actions[master_idx].enabled != enabled:
                    self._actions[master_idx].enabled = enabled
                    changed_rows.append(row)
        if not changed_rows:
            return
        left = self.index(min(changed_rows), 0)
        right = self.index(max(changed_rows), self.columnCount() - 1)
        self.dataChanged.emit(
            left,
            right,
            [Qt.ItemDataRole.CheckStateRole, Qt.ItemDataRole.ForegroundRole],
        )

    def set_actions(
        self,
        actions: Sequence[Action],
        statuses: Mapping[str, DependencyStatus] | None = None,
    ) -> None:
        self.beginResetModel()
        self._icon_cache.clear()
        self._actions = [_clone_action(a) for a in actions]
        if statuses is not None:
            self._statuses = dict(statuses)
        self._rebuild_visible_indices()
        self.endResetModel()

    def set_statuses(self, statuses: Mapping[str, DependencyStatus]) -> None:
        self._statuses = dict(statuses)
        if self._visible_indices:
            top = self.index(0, COL_STATUS)
            bottom = self.index(len(self._visible_indices) - 1, COL_STATUS)
            self.dataChanged.emit(
                top,
                bottom,
                [
                    Qt.ItemDataRole.DisplayRole,
                    Qt.ItemDataRole.DecorationRole,
                    Qt.ItemDataRole.ForegroundRole,
                ],
            )

    def set_filter(self, text: str) -> None:
        normalized = text.strip().lower()
        if normalized == self._filter_text:
            return
        self.beginResetModel()
        self._filter_text = normalized
        self._rebuild_visible_indices()
        self.endResetModel()

    def _matching_indices(self) -> list[int]:
        if not self._filter_text:
            return list(range(len(self._actions)))
        needle = self._filter_text
        return [
            idx
            for idx, action in enumerate(self._actions)
            if needle in action.name.lower()
            or needle in action.command.lower()
            or needle in action.description.lower()
            or needle in action.submenu.lower()
            or needle in action.patterns.lower()
        ]

    def _rebuild_visible_indices(self) -> None:
        self._visible_indices = self._matching_indices()

    def action_at(self, visible_row: int) -> Action | None:
        if 0 <= visible_row < len(self._visible_indices):
            return _clone_action(self._actions[self._visible_indices[visible_row]])
        return None

    def row_for_action_id(self, action_id: str) -> int:
        for visible_row, master_idx in enumerate(self._visible_indices):
            if self._actions[master_idx].unique_id == action_id:
                return visible_row
        return -1

    def status_for(self, action_id: str) -> DependencyStatus | None:
        return self._statuses.get(action_id)

    def all_statuses(self) -> dict[str, DependencyStatus]:
        return dict(self._statuses)

    def update_action_status(
        self,
        action_id: str,
        status: DependencyStatus | None,
    ) -> None:
        if status is None:
            self._statuses.pop(action_id, None)
        else:
            self._statuses[action_id] = status
        row = self.row_for_action_id(action_id)
        if row >= 0:
            idx = self.index(row, COL_STATUS)
            self.dataChanged.emit(
                idx,
                idx,
                [
                    Qt.ItemDataRole.DisplayRole,
                    Qt.ItemDataRole.DecorationRole,
                    Qt.ItemDataRole.ForegroundRole,
                ],
            )

    def add_action(self, action: Action) -> int:
        self.beginResetModel()
        self._actions.append(_clone_action(action))
        self._rebuild_visible_indices()
        self.endResetModel()
        master_idx = len(self._actions) - 1
        if master_idx in self._visible_indices:
            return self._visible_indices.index(master_idx)
        return -1

    def update_action(self, visible_row: int, updated: Action) -> bool:
        if not (0 <= visible_row < len(self._visible_indices)):
            return False
        master_idx = self._visible_indices[visible_row]
        self._icon_cache.pop(self._actions[master_idx].icon, None)
        self._icon_cache.pop(updated.icon, None)
        self._actions[master_idx] = _clone_action(updated)
        if self.is_filtered:
            new_indices = self._matching_indices()
            if new_indices == self._visible_indices:
                left = self.index(visible_row, 0)
                right = self.index(visible_row, self.columnCount() - 1)
                self.dataChanged.emit(left, right)
            else:
                self.beginResetModel()
                self._visible_indices = new_indices
                self.endResetModel()
        else:
            left = self.index(visible_row, 0)
            right = self.index(visible_row, self.columnCount() - 1)
            self.dataChanged.emit(left, right)
        return True

    def sync_action_icons(self, icon_by_id: Mapping[str, str]) -> None:
        changed_visible: list[int] = []
        for master_idx, action in enumerate(self._actions):
            updated_icon = icon_by_id.get(action.unique_id)
            if updated_icon is not None and action.icon != updated_icon:
                self._icon_cache.pop(action.icon, None)
                self._icon_cache.pop(updated_icon, None)
                action.icon = updated_icon
                if master_idx in self._visible_indices:
                    changed_visible.append(self._visible_indices.index(master_idx))
        if changed_visible:
            top = self.index(min(changed_visible), COL_NAME)
            bottom = self.index(max(changed_visible), COL_NAME)
            self.dataChanged.emit(top, bottom, [Qt.ItemDataRole.DecorationRole])

    def delete_row(self, visible_row: int) -> Action | None:
        if not (0 <= visible_row < len(self._visible_indices)):
            return None
        master_idx = self._visible_indices[visible_row]
        self.beginRemoveRows(QModelIndex(), visible_row, visible_row)
        removed = self._actions.pop(master_idx)
        self._statuses.pop(removed.unique_id, None)
        self._rebuild_visible_indices()
        self.endRemoveRows()
        return removed

    def move_up(self, visible_row: int) -> bool:
        if self.is_filtered or visible_row <= 0 or visible_row >= len(self._actions):
            return False
        self.beginResetModel()
        self._actions[visible_row - 1], self._actions[visible_row] = (
            self._actions[visible_row],
            self._actions[visible_row - 1],
        )
        self._rebuild_visible_indices()
        self.endResetModel()
        return True

    def move_down(self, visible_row: int) -> bool:
        if self.is_filtered or visible_row < 0 or visible_row >= len(self._actions) - 1:
            return False
        self.beginResetModel()
        self._actions[visible_row], self._actions[visible_row + 1] = (
            self._actions[visible_row + 1],
            self._actions[visible_row],
        )
        self._rebuild_visible_indices()
        self.endResetModel()
        return True

    def _cached_icon(self, icon_value: str) -> QIcon:
        cached = self._icon_cache.get(icon_value)
        if cached is None:
            cached = resolve_action_icon(icon_value)
            self._icon_cache[icon_value] = cached
        return cached

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        if parent.isValid():
            return 0
        return len(self._visible_indices)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        if parent.isValid():
            return 0
        return len(_HEADERS)

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = int(Qt.ItemDataRole.DisplayRole),
    ) -> Any:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            if 0 <= section < len(_HEADERS):
                return _HEADERS[section]
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() == COL_ENABLED:
            return base | Qt.ItemFlag.ItemIsUserCheckable
        return base

    def data(
        self,
        index: QModelIndex,
        role: int = int(Qt.ItemDataRole.DisplayRole),
    ) -> Any:
        if not index.isValid():
            return None
        row = index.row()
        col = index.column()
        if not (0 <= row < len(self._visible_indices)):
            return None
        action = self._actions[self._visible_indices[row]]
        status = self._statuses.get(action.unique_id)

        if role == Qt.ItemDataRole.CheckStateRole and col == COL_ENABLED:
            return Qt.CheckState.Checked if action.enabled else Qt.CheckState.Unchecked

        if role == Qt.ItemDataRole.DecorationRole and col == COL_NAME:
            icon = self._cached_icon(action.icon)
            return icon if not icon.isNull() else None

        if (
            role == Qt.ItemDataRole.DecorationRole
            and col == COL_STATUS
            and status is not None
            and not status.is_ok
        ):
            warn_icon = _warning_status_icon()
            return warn_icon if not warn_icon.isNull() else None

        if role == Qt.ItemDataRole.ToolTipRole and col == COL_COMMAND:
            return action.command

        if role == Qt.ItemDataRole.FontRole and col in (COL_COMMAND, COL_PATTERNS):
            mono = QFont("Monospace")
            mono.setStyleHint(QFont.StyleHint.TypeWriter)
            return mono

        if role == Qt.ItemDataRole.DisplayRole:
            if col == COL_ENABLED:
                return ""
            if col == COL_NAME:
                return action.name
            if col == COL_SUBMENU:
                return action.submenu
            if col == COL_COMMAND:
                return _format_display_command(action.command, self._scripts_dir)
            if col == COL_PATTERNS:
                return action.patterns
            if col == COL_STATUS:
                return _status_label(status)

        if role == Qt.ItemDataRole.ForegroundRole:
            colors = status_colors(dark=is_dark_palette())
            if not action.enabled:
                return QBrush(colors["muted"])
            if col == COL_STATUS and status is not None:
                return QBrush(colors[status.overall_state])

        return None

    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = int(Qt.ItemDataRole.EditRole),
    ) -> bool:
        if not index.isValid() or index.column() != COL_ENABLED:
            return False
        if role != Qt.ItemDataRole.CheckStateRole:
            return False
        row = index.row()
        if not (0 <= row < len(self._visible_indices)):
            return False

        master_idx = self._visible_indices[row]
        new_enabled = value in (
            Qt.CheckState.Checked,
            Qt.CheckState.Checked.value,
            True,
        )
        if self._actions[master_idx].enabled == new_enabled:
            return False

        self._actions[master_idx].enabled = new_enabled
        left = self.index(row, 0)
        right = self.index(row, self.columnCount() - 1)
        self.dataChanged.emit(
            left,
            right,
            [Qt.ItemDataRole.CheckStateRole, Qt.ItemDataRole.ForegroundRole],
        )
        self.action_toggled.emit(row)
        return True
