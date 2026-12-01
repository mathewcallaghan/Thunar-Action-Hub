from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor
from PyQt6.QtWidgets import (
    QCheckBox,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from thunar_action_hub.core.models import (
    Action,
    DependencyKind,
    DependencyState,
    DependencyStatus,
)
from thunar_action_hub.ui.theme import is_dark_palette, status_colors

_COL_STATUS = 0
_COL_KIND = 1
_COL_TARGET = 2
_COL_ACTIONS = 3
_COL_HINT = 4

_HEADERS = ("Status", "Kind", "Tool / Script", "Used By", "Hint / Path")


@dataclass(slots=True)
class _AggregatedEntry:
    state: DependencyState
    kind: DependencyKind
    target: str
    resolved_path: str | None
    hint: str
    action_names: list[str] = field(default_factory=list)


def _badge_text_and_color(state: DependencyState, *, dark: bool) -> tuple[str, QColor]:
    colors = status_colors(dark=dark)
    if state == "ok":
        return "✓ OK", colors["ok"]
    if state == "unverified":
        return "? Unverified", colors["unverified"]
    if state == "not_executable":
        return "⚠ Not Executable", colors["not_executable"]
    if state == "missing":
        return "✗ Missing", colors["missing"]
    return "✗ Syntax Error", colors["parse_error"]


class DependencyPanel(QGroupBox):
    repair_requested = pyqtSignal(list, arguments=["paths"])

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Dependency && Script Audit (Heuristic)", parent)
        self.setToolTip(
            "Static heuristic audit of command tokens. Dynamic variables, shell "
            "substitutions, and inline functions are marked Unverified rather than Missing."
        )
        self._entries: list[_AggregatedEntry] = []
        self._visible_entries: list[_AggregatedEntry] = []
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 12, 10, 10)
        layout.setSpacing(8)

        top_row = QHBoxLayout()
        self.summary_label = QLabel("No dependencies audited.", self)
        self.issues_only_checkbox = QCheckBox("Issues only", self)
        self.repair_selected_btn = QPushButton("Fix Selected Script (+x)", self)
        self.repair_all_btn = QPushButton("Fix All Non-Executable Scripts", self)
        self.repair_selected_btn.setEnabled(False)
        self.repair_all_btn.setEnabled(False)

        top_row.addWidget(self.summary_label, stretch=1)
        top_row.addWidget(self.issues_only_checkbox)
        top_row.addWidget(self.repair_selected_btn)
        top_row.addWidget(self.repair_all_btn)
        layout.addLayout(top_row)

        self.table = QTableWidget(0, len(_HEADERS), self)
        self.table.setHorizontalHeaderLabels(list(_HEADERS))
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)

        vheader = self.table.verticalHeader()
        if vheader is not None:
            vheader.setVisible(False)
            vheader.setDefaultSectionSize(28)

        header = self.table.horizontalHeader()
        if header is not None:
            resize = QHeaderView.ResizeMode
            header.setSectionResizeMode(_COL_STATUS, resize.ResizeToContents)
            header.setSectionResizeMode(_COL_KIND, resize.ResizeToContents)
            header.setSectionResizeMode(_COL_TARGET, resize.Interactive)
            header.setSectionResizeMode(_COL_ACTIONS, resize.Interactive)
            header.setSectionResizeMode(_COL_HINT, resize.Stretch)
            self.table.setColumnWidth(_COL_TARGET, 180)
            self.table.setColumnWidth(_COL_ACTIONS, 210)
        layout.addWidget(self.table)

        self.issues_only_checkbox.toggled.connect(lambda _checked: self._render_rows())
        sel_model = self.table.selectionModel()
        if sel_model is not None:
            sel_model.selectionChanged.connect(lambda _s, _d: self._update_repair_buttons())
        self.repair_selected_btn.clicked.connect(self._on_repair_selected)
        self.repair_all_btn.clicked.connect(self._on_repair_all)

    def set_audit_results(
        self,
        actions: Sequence[Action],
        statuses: Mapping[str, DependencyStatus],
    ) -> None:
        buckets: dict[
            tuple[DependencyState, DependencyKind, str, str | None],
            _AggregatedEntry,
        ] = {}

        for action in actions:
            status = statuses.get(action.unique_id)
            if status is None:
                continue
            label = action.name or action.unique_id
            for check in status.checks:
                key = (check.state, check.kind, check.target, check.resolved_path)
                entry = buckets.get(key)
                if entry is None:
                    detail_hint = check.hint or check.detail or (check.resolved_path or "")
                    entry = _AggregatedEntry(
                        state=check.state,
                        kind=check.kind,
                        target=check.target,
                        resolved_path=check.resolved_path,
                        hint=detail_hint,
                    )
                    buckets[key] = entry
                if label not in entry.action_names:
                    entry.action_names.append(label)

        order_rank = {
            "parse_error": 0,
            "missing": 1,
            "not_executable": 2,
            "unverified": 3,
            "ok": 4,
        }
        self._entries = sorted(
            buckets.values(),
            key=lambda e: (order_rank[e.state], e.kind, e.target.lower()),
        )

        ok_count = sum(1 for e in self._entries if e.state == "ok")
        unverified_count = sum(1 for e in self._entries if e.state == "unverified")
        warn_count = sum(1 for e in self._entries if e.state == "not_executable")
        err_count = sum(1 for e in self._entries if e.state in {"missing", "parse_error"})
        self.summary_label.setText(
            f"Dependencies: {ok_count} OK, {unverified_count} Unverified, "
            f"{warn_count} Non-Executable, {err_count} Missing/Error"
        )
        self._render_rows()

    def _render_rows(self) -> None:
        issues_only = self.issues_only_checkbox.isChecked()
        self._visible_entries = [
            e for e in self._entries if not issues_only or e.state != "ok"
        ]
        self.table.setRowCount(len(self._visible_entries))
        dark = is_dark_palette(self)

        for row, entry in enumerate(self._visible_entries):
            badge_text, color = _badge_text_and_color(entry.state, dark=dark)
            status_item = QTableWidgetItem(badge_text)
            status_item.setForeground(QBrush(color))
            status_item.setData(Qt.ItemDataRole.UserRole, entry.resolved_path)

            kind_item = QTableWidgetItem(entry.kind)
            target_item = QTableWidgetItem(entry.target)
            actions_item = QTableWidgetItem(", ".join(entry.action_names))
            hint_item = QTableWidgetItem(entry.hint)

            self.table.setItem(row, _COL_STATUS, status_item)
            self.table.setItem(row, _COL_KIND, kind_item)
            self.table.setItem(row, _COL_TARGET, target_item)
            self.table.setItem(row, _COL_ACTIONS, actions_item)
            self.table.setItem(row, _COL_HINT, hint_item)

        self._update_repair_buttons()

    def non_executable_script_paths(self) -> list[Path]:
        paths: list[Path] = []
        seen: set[Path] = set()
        for entry in self._entries:
            if (
                entry.kind == "script"
                and entry.state == "not_executable"
                and entry.resolved_path is not None
            ):
                p = Path(entry.resolved_path)
                if p not in seen:
                    seen.add(p)
                    paths.append(p)
        return paths

    def _selected_repairable_path(self) -> Path | None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._visible_entries)):
            return None
        entry = self._visible_entries[row]
        if (
            entry.kind == "script"
            and entry.state == "not_executable"
            and entry.resolved_path is not None
        ):
            return Path(entry.resolved_path)
        return None

    def _update_repair_buttons(self) -> None:
        self.repair_all_btn.setEnabled(bool(self.non_executable_script_paths()))
        self.repair_selected_btn.setEnabled(self._selected_repairable_path() is not None)

    def _on_repair_selected(self) -> None:
        selected = self._selected_repairable_path()
        if selected is not None:
            self.repair_requested.emit([selected])

    def _on_repair_all(self) -> None:
        targets = self.non_executable_script_paths()
        if targets:
            self.repair_requested.emit(targets)
