import html
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Literal

from PyQt6.QtCore import (
    QCoreApplication,
    QModelIndex,
    QObject,
    QPoint,
    QPointF,
    QRectF,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QCursor,
    QFont,
    QIcon,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from thunar_action_hub.config import (
    ConfigManager,
    get_managed_scripts_dir,
)
from thunar_action_hub.core.auditor import DependencyAuditor, _is_explicit_path
from thunar_action_hub.core.disabled_store import DisabledStoreError
from thunar_action_hub.core.models import Action, DependencyStatus, generate_unique_id
from thunar_action_hub.core.uca_parser import UcaParseError
from thunar_action_hub.storage.backup_service import (
    BackupError,
    BackupService,
    ExternalModificationError,
)
from thunar_action_hub.storage.deployer import (
    AssetDeployer,
    AssetDeployError,
    _raw_aliases_for_command,
    _replace_bare_command_tokens,
    _replace_command_token,
)
from thunar_action_hub.storage.packager import ActionPackager, PackageError
from thunar_action_hub.ui.models.action_table_model import (
    COL_COMMAND,
    COL_ENABLED,
    COL_NAME,
    COL_PATTERNS,
    COL_STATUS,
    COL_SUBMENU,
    ActionTableModel,
)
from thunar_action_hub.ui.theme import (
    build_stylesheet,
    configure_icon_theme,
    get_app_icon,
    is_dark_palette,
    status_colors,
)
from thunar_action_hub.ui.views.about_dialog import AboutDialog
from thunar_action_hub.ui.views.action_editor_dialog import ActionEditorDialog
from thunar_action_hub.ui.views.settings_dialog import SettingsDialog
from thunar_action_hub.ui.views.transfer_dialog import DataTransferDialog
from thunar_action_hub.utils.desktop_launcher import migrate_legacy_command

logger = logging.getLogger(__name__)

_FILTER_TOOLTIP = "Clear the search filter to reorder actions safely without scrambling uca.xml."

WorkspaceState = Literal["saved", "modified", "external_modification", "backup_warning"]

_WORKSPACE_BADGES: dict[WorkspaceState, tuple[str, str]] = {
    "saved": (
        "🟢 Saved",
        "padding: 2px 10px; border-radius: 10px; font-weight: 600; "
        "background-color: #14532d; color: #bbf7d0; border: 1px solid #22c55e;",
    ),
    "modified": (
        "🟡 Unsaved Changes",
        "padding: 2px 10px; border-radius: 10px; font-weight: 600; "
        "background-color: #78350f; color: #fde68a; border: 1px solid #f59e0b;",
    ),
    "external_modification": (
        "🔴 External Modification",
        "padding: 2px 10px; border-radius: 10px; font-weight: 600; "
        "background-color: #7f1d1d; color: #fecaca; border: 1px solid #ef4444;",
    ),
    "backup_warning": (
        "🟠 Backup Warning",
        "padding: 2px 10px; border-radius: 10px; font-weight: 600; "
        "background-color: #7c2d12; color: #fed7aa; border: 1px solid #f97316;",
    ),
}


def _build_search_icon(color: QColor) -> QIcon:
    pixmap = QPixmap(16, 16)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(color, 1.6)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.drawEllipse(QRectF(2.5, 2.5, 7.5, 7.5))
    painter.drawLine(QPointF(9.0, 9.0), QPointF(13.2, 13.2))
    painter.end()
    return QIcon(pixmap)


class _StatusBadgeDelegate(QStyledItemDelegate):
    @staticmethod
    def _badge_spec(
        raw_text: str,
        *,
        dark: bool,
    ) -> tuple[str, QColor, QColor, QColor]:
        if raw_text == "OK":
            if dark:
                return (
                    "OK",
                    QColor("#4ade80"),
                    QColor(22, 101, 52, 95),
                    QColor("#22c55e"),
                )
            return ("OK", QColor("#16a34a"), QColor("#dcfce7"), QColor("#86efac"))
        if "Unverified" in raw_text:
            if dark:
                return (
                    "Unverified",
                    QColor("#60a5fa"),
                    QColor(30, 64, 175, 95),
                    QColor("#3b82f6"),
                )
            return ("Unverified", QColor("#2563eb"), QColor("#dbeafe"), QColor("#93c5fd"))
        if "Not Executable" in raw_text:
            if dark:
                return (
                    "Not Executable",
                    QColor("#fbbf24"),
                    QColor(146, 64, 14, 105),
                    QColor("#f59e0b"),
                )
            return (
                "Not Executable",
                QColor("#d97706"),
                QColor("#fef3c7"),
                QColor("#fcd34d"),
            )
        if "Missing" in raw_text or "Syntax Error" in raw_text:
            label = "Missing" if "Missing" in raw_text else "Syntax Error"
            if dark:
                return (
                    label,
                    QColor("#f87171"),
                    QColor(153, 27, 27, 105),
                    QColor("#ef4444"),
                )
            return (label, QColor("#dc2626"), QColor("#fee2e2"), QColor("#fca5a5"))
        if dark:
            return (
                raw_text or "Unchecked",
                QColor("#9ca3af"),
                QColor(55, 65, 81, 100),
                QColor("#6b7280"),
            )
        return (
            raw_text or "Unchecked",
            QColor("#6b7280"),
            QColor("#f3f4f6"),
            QColor("#d1d5db"),
        )

    def sizeHint(
        self,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> QSize:
        base = super().sizeHint(option, index)
        raw: object = index.data(Qt.ItemDataRole.DisplayRole)
        text = str(raw) if raw is not None else ""
        label, _, _, _ = self._badge_spec(text, dark=is_dark_palette())
        width = option.fontMetrics.horizontalAdvance(label) + 34
        return QSize(max(base.width(), width), max(base.height(), 28))

    def paint(
        self,
        painter: QPainter | None,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        if painter is None:
            return
        raw: object = index.data(Qt.ItemDataRole.DisplayRole)
        text = str(raw) if raw is not None else ""

        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        if style is not None:
            opt.text = ""
            opt.icon = QIcon()
            style.drawPrimitive(
                QStyle.PrimitiveElement.PE_PanelItemViewItem,
                opt,
                painter,
                opt.widget,
            )

        dark = is_dark_palette(opt.widget)
        label, dot_color, bg_color, border_color = self._badge_spec(text, dark=dark)
        font = QFont(opt.font)
        font.setPointSize(max(8, font.pointSize() - 1))
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        fm = painter.fontMetrics()

        pill_w = min(opt.rect.width() - 10, fm.horizontalAdvance(label) + 26)
        pill_h = min(opt.rect.height() - 8, 22)
        pill_x = opt.rect.x() + 5
        pill_y = opt.rect.y() + (opt.rect.height() - pill_h) // 2
        pill_rect = QRectF(
            float(pill_x),
            float(pill_y),
            float(max(24, pill_w)),
            float(max(16, pill_h)),
        )

        painter.setPen(QPen(border_color, 1.0))
        painter.setBrush(bg_color)
        painter.drawRoundedRect(
            pill_rect, pill_rect.height() / 2.0, pill_rect.height() / 2.0
        )

        dot_r = 3.5
        dot_cx = pill_rect.left() + 9.0
        dot_cy = pill_rect.center().y()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(dot_color)
        painter.drawEllipse(QPointF(dot_cx, dot_cy), dot_r, dot_r)

        text_color = (
            opt.palette.color(QPalette.ColorRole.Text)
            if not (opt.state & QStyle.StateFlag.State_Selected)
            else opt.palette.color(QPalette.ColorRole.HighlightedText)
        )
        painter.setPen(text_color)
        text_rect = QRectF(
            dot_cx + dot_r + 5.0,
            pill_rect.top(),
            max(1.0, pill_rect.right() - (dot_cx + dot_r + 8.0)),
            pill_rect.height(),
        )
        painter.drawText(
            text_rect,
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            label,
        )
        painter.restore()


_THUNAR_PARAM_RE = re.compile(r"%(?:[fFdDnNuU]|%)")


def _clone_actions(actions: Sequence[Action]) -> list[Action]:
    return [
        replace(
            a,
            action_types=list(a.action_types),
            localized_names=dict(a.localized_names),
            localized_descriptions=dict(a.localized_descriptions),
            extra_elements=list(a.extra_elements),
        )
        for a in actions
    ]


def _sanitized_desktop_env() -> dict[str, str] | None:
    if "TAH_ORIG_LD_LIBRARY_PATH" not in os.environ and not getattr(sys, "frozen", False):
        return None
    env = os.environ.copy()
    if "TAH_ORIG_LD_LIBRARY_PATH" in env:
        orig_ld = env.pop("TAH_ORIG_LD_LIBRARY_PATH")
        if orig_ld:
            env["LD_LIBRARY_PATH"] = orig_ld
        else:
            env.pop("LD_LIBRARY_PATH", None)
    for var in ("GIO_MODULE_DIR", "GIO_EXTRA_MODULES"):
        if env.get(var) == "":
            env.pop(var, None)
    env.pop("QT_NO_XDG_DESKTOP_PORTAL", None)
    return env


def _is_thunar_running(proc_root: Path = Path("/proc")) -> bool:
    if not proc_root.is_dir():
        return False
    uid = os.getuid()
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return False
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
            cmdline = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if not cmdline:
            continue
        argv0 = cmdline.split(b"\x00", 1)[0].decode("utf-8", errors="ignore")
        if Path(argv0).name.lower() == "thunar":
            return True
    return False


def _wait_for_thunar_exit(
    *,
    timeout_s: float = 2.0,
    poll_interval_s: float = 0.05,
    proc_root: Path = Path("/proc"),
) -> bool:
    deadline = time.monotonic() + max(0.0, timeout_s)
    while _is_thunar_running(proc_root):
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll_interval_s)
    return True


def _raw_aliases_for_token(command: str, target: str) -> list[str]:
    return _raw_aliases_for_command(command, [target])


class _MainWorkerSignals(QObject):
    load_finished = pyqtSignal(
        object, int, list, dict, arguments=["task", "gen", "actions", "statuses"]
    )
    load_failed = pyqtSignal(object, int, str, arguments=["task", "gen", "message"])
    save_finished = pyqtSignal(
        object,
        int,
        list,
        dict,
        object,
        arguments=["task", "gen", "actions", "statuses", "warning"],
    )
    save_external_modified = pyqtSignal(object, int, arguments=["task", "gen"])
    save_failed = pyqtSignal(object, int, str, arguments=["task", "gen", "message"])
    audit_finished = pyqtSignal(
        object, int, dict, str, arguments=["task", "gen", "statuses", "status_note"]
    )
    audit_failed = pyqtSignal(object, int, str, arguments=["task", "gen", "message"])
    export_finished = pyqtSignal(
        object, str, str, arguments=["task", "status_msg", "error_msg"]
    )
    restart_finished = pyqtSignal(object, str, arguments=["task", "error_msg"])

    def __init__(self) -> None:
        super().__init__()


class _MainWorkerTask(QRunnable):
    def __init__(self, fn: Callable[[], None], signals: _MainWorkerSignals) -> None:
        super().__init__()
        self.setAutoDelete(False)
        self._fn = fn
        self.signals = signals

    def run(self) -> None:
        self._fn()


def _render_inspector_html(
    action: Action,
    status: DependencyStatus | None,
    *,
    dark: bool,
) -> str:
    esc = html.escape
    muted = "#a0a0a0" if dark else "#64748b"
    val_fg = "#f8fafc" if dark else "#0f172a"
    code_bg = "#1e1e1e" if dark else "#f8fafc"
    code_border = "#383838" if dark else "#cbd5e1"
    border = "#3f444d" if dark else "#d1d5db"
    callout_bg = "#1f2430" if dark else "#eff6ff"
    callout_accent = "#3b82f6" if dark else "#2563eb"
    if action.enabled:
        badge_bg = "#14532d" if dark else "#dcfce7"
        badge_fg = "#bbf7d0" if dark else "#166534"
        badge_border = "#22c55e" if dark else "#86efac"
    else:
        badge_bg = "#374151" if dark else "#e5e7eb"
        badge_fg = "#d1d5db" if dark else "#374151"
        badge_border = "#6b7280" if dark else "#cbd5e1"
    state_label = "Enabled" if action.enabled else "Disabled"

    rows = [
        ("Unique ID", action.unique_id, True),
        ("Submenu", action.submenu or "(none)", False),
        ("Icon", action.icon or "(none)", True),
        ("Description", action.description or "(none)", False),
        ("Patterns", action.patterns, True),
        ("Range", action.range or "(any)", True),
        ("Types", ", ".join(action.action_types) or "(none)", False),
        ("Startup Notify", "Yes" if action.startup_notify else "No", False),
        (
            "Localized",
            f"{len(action.localized_names)} name(s), "
            f"{len(action.localized_descriptions)} description(s)",
            False,
        ),
        ("Extra XML Tags", str(len(action.extra_elements)), False),
    ]
    meta_rows_html = "".join(
        "<tr>"
        f"<td width='120' style='color:{muted};font-weight:600;padding:3px 8px 3px 0;"
        f"vertical-align:top;'>{esc(k)}</td>"
        f"<td style='color:{val_fg};padding:3px 0;"
        f"{'font-family:monospace;' if is_mono else 'font-weight:500;'}'>"
        f"{esc(v)}</td>"
        "</tr>"
        for k, v, is_mono in rows
    )

    audit_html = ""
    if status is not None:
        state_color = {
            "ok": "#66bb6a" if dark else "#2e7d32",
            "unverified": "#60a5fa" if dark else "#1d4ed8",
            "not_executable": "#ffb74d" if dark else "#b26a00",
            "missing": "#ef5350" if dark else "#c62828",
            "parse_error": "#ef5350" if dark else "#c62828",
        }[status.overall_state]
        items_html: list[str] = []
        script_checks = [c for c in status.checks if c.kind == "script" and c.resolved_path]
        if script_checks:
            items_html.append(
                "<div style='margin-top:8px;'><b>Scripts:</b>"
                "<ul style='margin:3px 0;'>"
            )
            for sc in script_checks:
                scope_tag = "external (unbundled)" if sc.external else "managed"
                sp = sc.resolved_path or sc.target
                items_html.append(
                    f"<li><code>{esc(sp)}</code> "
                    f"<span style='color:{muted};font-size:11px;'>[{esc(scope_tag)}]</span></li>"
                )
            items_html.append("</ul></div>")

        warn_lines: list[str] = []
        for warning in status.parse_warnings:
            warn_lines.append(
                f"<div style='margin:4px 0;'><b>Syntax error:</b> {esc(warning)}</div>"
            )
        info_lines: list[str] = []
        for check in status.checks:
            if check.state == "missing":
                hint = f" — {esc(check.hint)}" if check.hint else ""
                migrate_link = ""
                if (
                    check.target in {"exo-open", "xfce4-terminal"}
                    and migrate_legacy_command(action.command) != action.command
                ):
                    btn_bg = "#2563eb" if dark else "#1d4ed8"
                    migrate_link = (
                        " <a href='migrate-legacy:' "
                        f"style='background:{btn_bg};color:#ffffff;padding:2px 8px;"
                        "border-radius:4px;text-decoration:none;font-weight:600;'>"
                        "[ Migrate to Cross-Desktop Action ]</a>"
                    )
                warn_lines.append(
                    f"<div style='margin:4px 0;'><b>Missing {esc(check.kind)}:</b> "
                    f"<code>{esc(check.target)}</code>{hint}{migrate_link}</div>"
                )
            elif check.state == "not_executable":
                fix_link = ""
                if check.kind == "script" and check.resolved_path is not None:
                    quoted = urllib.parse.quote(check.resolved_path, safe="/")
                    btn_bg = "#b45309" if dark else "#d97706"
                    fix_link = (
                        f" <a href='fix-script:{esc(quoted)}' "
                        f"style='background:{btn_bg};color:#ffffff;padding:2px 8px;"
                        f"border-radius:4px;text-decoration:none;font-weight:600;'>"
                        f"[ Fix Script (+x) ]</a>"
                    )
                warn_lines.append(
                    f"<div style='margin:4px 0;'><b>Non-executable {esc(check.kind)}:</b> "
                    f"<code>{esc(check.target)}</code>{fix_link}</div>"
                )
            elif check.state == "unverified":
                hint = f" ({esc(check.hint)})" if check.hint else ""
                info_lines.append(
                    f"<div style='color:{state_color};margin-top:4px;'>"
                    f"Unverified {esc(check.kind)}: <code>{esc(check.target)}</code>{hint}</div>"
                )

        warning_box = ""
        if warn_lines:
            warn_bg = "#3b1d1d" if dark else "#fef2f2"
            warn_border = "#ef4444" if dark else "#fca5a5"
            warn_fg = "#fecaca" if dark else "#991b1b"
            warning_box = (
                f"<div style='background:{warn_bg};border:1px solid {warn_border};"
                f"color:{warn_fg};border-radius:6px;padding:8px 10px;margin-top:8px;'>"
                f"<div style='font-weight:700;margin-bottom:4px;'>⚠ Dependency Issues</div>"
                + "".join(warn_lines)
                + "</div>"
            )

        audit_html = (
            f"<hr style='border:0;border-top:1px solid {border};margin:10px 0;'>"
            f"<div><b>Dependency Audit (Heuristic):</b> "
            f"<span style='color:{state_color};font-weight:600;'>"
            f"{esc(status.overall_state)}</span></div>"
            + warning_box
            + "".join(info_lines)
            + "".join(items_html)
        )

    return (
        "<div style='font-size:13px;line-height:1.45;'>"
        "<div style='margin-bottom:10px;'>"
        f"<span style='font-size:16px;font-weight:700;'>{esc(action.name or '(Unnamed)')}</span>"
        "&nbsp;&nbsp;"
        f"<span style='background:{badge_bg};color:{badge_fg};border:1px solid {badge_border};"
        "padding:2px 9px;border-radius:10px;font-size:11px;font-weight:600;'>"
        f"{state_label}</span>"
        "</div>"
        f"<div style='color:{muted};font-size:11px;font-weight:700;"
        "letter-spacing:0.4px;margin-bottom:4px;'>COMMAND</div>"
        f"<div style='background:{code_bg};border:1px solid {code_border};border-radius:6px;"
        f"padding:8px 10px;font-family:monospace;color:{val_fg};margin-bottom:10px;'>"
        f"{esc(action.command)}</div>"
        f"<table width='100%' cellspacing='0' cellpadding='0'>{meta_rows_html}</table>"
        f"{audit_html}"
        f"<div style='margin-top:12px;background:{callout_bg};"
        f"border-left:3px solid {callout_accent};border-radius:4px;"
        f"padding:7px 10px;color:{muted};font-size:11px;'>"
        "ℹ️ Saving actions normalizes <code>uca.xml</code> structure. Manual inline XML "
        "comments outside standard Thunar tags are not preserved."
        "</div>"
        "</div>"
    )


_CLEAR_SUBMENU_LABEL = "(Clear Submenu)"


class BatchSubmenuDialog(QDialog):
    def __init__(
        self,
        existing_submenus: Sequence[str],
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Set Submenu")
        self.resize(400, 140)
        layout = QVBoxLayout(self)

        form = QFormLayout()
        self.submenu_combo = QComboBox(self)
        self.submenu_combo.setEditable(True)
        self.submenu_combo.addItem(_CLEAR_SUBMENU_LABEL)
        for item in existing_submenus:
            cleaned = item.strip()
            if cleaned and cleaned != _CLEAR_SUBMENU_LABEL:
                self.submenu_combo.addItem(cleaned)
        self.submenu_combo.setCurrentText("")
        line_edit = self.submenu_combo.lineEdit()
        if line_edit is not None:
            line_edit.setPlaceholderText("Pick existing, (Clear Submenu), or type new...")
        form.addRow("Submenu:", self.submenu_combo)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setProperty("primary", True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def selected_submenu(self) -> str:
        raw = self.submenu_combo.currentText().strip()
        if raw == _CLEAR_SUBMENU_LABEL:
            return ""
        return raw


class MainWindow(QMainWindow):
    def __init__(
        self,
        *,
        backup_service: BackupService | None = None,
        config: ConfigManager | None = None,
        auditor: DependencyAuditor | None = None,
        deployer: AssetDeployer | None = None,
        scripts_dir: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config if config is not None else ConfigManager()
        self._config.migrate_on_upgrade()
        self._backup_service = (
            backup_service
            if backup_service is not None
            else BackupService(
                config=self._config,
                packager=ActionPackager(scripts_dir=scripts_dir),
            )
        )
        self._scripts_dir = scripts_dir
        self._auditor = (
            auditor
            if auditor is not None
            else DependencyAuditor(scripts_dir=scripts_dir)
        )
        self._deployer = (
            deployer
            if deployer is not None
            else AssetDeployer(scripts_dir=scripts_dir)
        )
        self._model = ActionTableModel(scripts_dir=scripts_dir)
        self._worker_pool = QThreadPool(self)
        self._worker_pool.setMaxThreadCount(1)
        self._active_tasks: set[_MainWorkerTask] = set()
        self._workspace_generation = 0
        self._latest_load_generation = 0
        self._workspace_state: WorkspaceState = "saved"
        self._loading_workspace = False
        self._closing = False

        configure_icon_theme()
        self.setWindowTitle("Thunar Action Hub")
        self.setWindowIcon(get_app_icon())
        self.resize(1140, 720)
        self._build_ui()
        self.setStyleSheet(build_stylesheet(dark=is_dark_palette(self)))
        self._wire_signals()
        self.load_actions()

    @property
    def model(self) -> ActionTableModel:
        return self._model

    @property
    def backup_service(self) -> BackupService:
        return self._backup_service

    @property
    def workspace_state(self) -> WorkspaceState:
        return self._workspace_state

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(12, 10, 12, 8)
        root_layout.setSpacing(10)

        # Tier 1: Workspace Sync & Toolbar Actions
        header_row = QHBoxLayout()
        header_row.setSpacing(6)
        style = self.style()
        self.save_changes_button = QPushButton("Save Changes", central)
        self.save_changes_button.setEnabled(False)
        self.save_changes_button.setToolTip("Commit pending local changes to uca.xml.")
        self.reload_button = QPushButton("Reload", central)
        if style is not None:
            px = QStyle.StandardPixmap
            self.save_changes_button.setIcon(style.standardIcon(px.SP_DialogSaveButton))
            self.reload_button.setIcon(style.standardIcon(px.SP_BrowserReload))

        self.options_button = QToolButton(central)
        self.options_button.setText("⚙️ Options ▾")
        self.options_button.setToolTip("Settings, backup/transfer, Thunar controls, and info.")
        self.options_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)

        self.options_menu = QMenu(self.options_button)
        self.settings_action = QAction("⚙️ Settings...", self.options_menu)
        self.transfer_action = QAction("📦 Backup & Transfer...", self.options_menu)
        self.restart_thunar_action = QAction("🔄 Restart Thunar", self.options_menu)
        self.about_action = QAction("ℹ️ About Thunar Action Hub", self.options_menu)

        self.options_menu.addAction(self.settings_action)
        self.options_menu.addAction(self.transfer_action)
        self.options_menu.addSeparator()
        self.options_menu.addAction(self.restart_thunar_action)
        self.options_menu.addSeparator()
        self.options_menu.addAction(self.about_action)
        self.options_button.setMenu(self.options_menu)

        header_row.addWidget(self.save_changes_button)
        header_row.addWidget(self.reload_button)
        header_row.addStretch(1)
        header_row.addWidget(self.options_button)
        root_layout.addLayout(header_row)

        # Tier 2: Search Filter & Action Controls
        controls_row = QHBoxLayout()
        controls_row.setSpacing(6)
        self.search_edit = QLineEdit(central)
        self.search_edit.setPlaceholderText(
            "Filter by name, command, description, submenu, or patterns..."
        )
        self.search_edit.setClearButtonEnabled(True)
        lens_color = status_colors(dark=is_dark_palette(self))["muted"]
        self.search_edit.addAction(
            _build_search_icon(lens_color),
            QLineEdit.ActionPosition.LeadingPosition,
        )
        controls_row.addWidget(self.search_edit, stretch=1)

        self.add_button = QPushButton("➕ Add", central)
        self.add_button.setProperty("primary", True)
        self.edit_button = QPushButton("✏️ Edit", central)
        self.duplicate_button = QPushButton("📋 Duplicate", central)
        self.delete_button = QPushButton("🗑️ Delete", central)
        self.delete_button.setProperty("danger", True)
        self.move_up_button = QPushButton("▲", central)
        self.move_up_button.setToolTip("Move selected action up")
        self.move_up_button.setFixedWidth(34)
        self.move_down_button = QPushButton("▼", central)
        self.move_down_button.setToolTip("Move selected action down")
        self.move_down_button.setFixedWidth(34)

        for btn in (
            self.add_button,
            self.edit_button,
            self.duplicate_button,
            self.delete_button,
            self.move_up_button,
            self.move_down_button,
        ):
            controls_row.addWidget(btn)
        root_layout.addLayout(controls_row)

        self.central_splitter = QSplitter(Qt.Orientation.Horizontal, central)
        root_layout.addWidget(self.central_splitter, stretch=1)

        self.table_view = QTableView(self.central_splitter)
        self.table_view.setModel(self._model)
        self._status_delegate = _StatusBadgeDelegate(self.table_view)
        self.table_view.setItemDelegateForColumn(COL_STATUS, self._status_delegate)
        self.table_view.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table_view.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        self.table_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table_view.setAlternatingRowColors(True)
        self.table_view.setShowGrid(False)
        self.table_view.setWordWrap(False)

        vheader = self.table_view.verticalHeader()
        if vheader is not None:
            vheader.setVisible(False)
            vheader.setDefaultSectionSize(32)

        horiz_header = self.table_view.horizontalHeader()
        if horiz_header is not None:
            resize = QHeaderView.ResizeMode
            horiz_header.setStretchLastSection(False)
            horiz_header.setSectionResizeMode(COL_ENABLED, resize.Fixed)
            horiz_header.setSectionResizeMode(COL_NAME, resize.Interactive)
            horiz_header.setSectionResizeMode(COL_SUBMENU, resize.Interactive)
            horiz_header.setSectionResizeMode(COL_COMMAND, resize.Stretch)
            horiz_header.setSectionResizeMode(COL_PATTERNS, resize.Interactive)
            horiz_header.setSectionResizeMode(COL_STATUS, resize.ResizeToContents)
            self.table_view.setColumnWidth(COL_ENABLED, 48)
            self.table_view.setColumnWidth(COL_NAME, 190)
            self.table_view.setColumnWidth(COL_SUBMENU, 105)
            self.table_view.setColumnWidth(COL_PATTERNS, 130)
        self.central_splitter.addWidget(self.table_view)

        inspector_box = QGroupBox("Action Inspector", self.central_splitter)
        inspector_layout = QVBoxLayout(inspector_box)
        inspector_layout.setContentsMargins(10, 12, 10, 10)

        script_btn_row = QHBoxLayout()
        script_btn_row.setSpacing(6)
        self.copy_command_button = QPushButton("📋 Copy Command", inspector_box)
        self.copy_command_button.setVisible(False)
        self.import_script_button = QPushButton("Import to Managed", inspector_box)
        self.import_script_button.setVisible(False)
        self.fix_script_button = QPushButton("Fix Script (+x)", inspector_box)
        self.fix_script_button.setVisible(False)
        self.migrate_action_button = QPushButton(
            "Migrate to Cross-Desktop Action", inspector_box
        )
        self.migrate_action_button.setVisible(False)
        script_btn_row.addWidget(self.copy_command_button)
        script_btn_row.addWidget(self.import_script_button)
        script_btn_row.addWidget(self.fix_script_button)
        script_btn_row.addWidget(self.migrate_action_button)
        script_btn_row.addStretch(1)
        inspector_layout.addLayout(script_btn_row)

        self.inspector_text = QTextBrowser(inspector_box)
        self.inspector_text.setReadOnly(True)
        self.inspector_text.setOpenLinks(False)
        self.inspector_text.setOpenExternalLinks(False)
        self.inspector_text.setPlainText("Select an action to inspect its details.")
        inspector_layout.addWidget(self.inspector_text, stretch=1)
        self.central_splitter.addWidget(inspector_box)
        self.central_splitter.setStretchFactor(0, 2)
        self.central_splitter.setStretchFactor(1, 1)
        self.central_splitter.setSizes([741, 399])

        status_bar = self.statusBar()
        bar_parent: QWidget = status_bar if status_bar is not None else self
        self.status_count_label = QLabel("0 Actions | 0 Submenus", bar_parent)
        self.workspace_summary_label = self.status_count_label
        self.audit_alert_label = QLabel("", bar_parent)
        self.audit_alert_label.setStyleSheet(
            "padding: 2px 8px; border-radius: 9px; font-weight: 600; "
            "background-color: #b45309; color: #ffffff;"
        )
        self.audit_alert_label.setVisible(False)
        self.workspace_state_badge = QLabel("🟢 Saved", bar_parent)
        if status_bar is not None:
            status_bar.addWidget(self.status_count_label)
            status_bar.addPermanentWidget(self.audit_alert_label)
            status_bar.addPermanentWidget(self.workspace_state_badge)
            status_bar.messageChanged.connect(self._on_status_message_changed)
        self._set_workspace_state("saved")
        self._update_button_states()

    def _wire_signals(self) -> None:
        self.search_edit.textChanged.connect(self._on_filter_changed)
        self.add_button.clicked.connect(self._on_add_clicked)
        self.edit_button.clicked.connect(self._on_edit_clicked)
        self.duplicate_button.clicked.connect(self._on_duplicate_clicked)
        self.delete_button.clicked.connect(self._on_delete_clicked)
        self.move_up_button.clicked.connect(self._on_move_up_clicked)
        self.move_down_button.clicked.connect(self._on_move_down_clicked)
        self.save_changes_button.clicked.connect(self._on_save_changes_clicked)
        self.reload_button.clicked.connect(self.load_actions)
        self.settings_action.triggered.connect(self._on_settings_clicked)
        self.transfer_action.triggered.connect(self._on_transfer_clicked)
        self.restart_thunar_action.triggered.connect(self._on_restart_thunar_clicked)
        self.about_action.triggered.connect(self._on_about_clicked)
        self.inspector_text.anchorClicked.connect(self._on_inspector_anchor_clicked)
        self.copy_command_button.clicked.connect(self._on_copy_command_clicked)
        self.import_script_button.clicked.connect(self._on_import_script_clicked)
        self.fix_script_button.clicked.connect(self._on_fix_selected_script_clicked)
        self.migrate_action_button.clicked.connect(self._on_migrate_action_clicked)

        self.table_view.doubleClicked.connect(lambda _idx: self._on_edit_clicked())
        self.table_view.customContextMenuRequested.connect(self._show_table_context_menu)
        sel_model = self.table_view.selectionModel()
        if sel_model is not None:
            sel_model.selectionChanged.connect(lambda _s, _d: self._on_selection_changed())
        self._model.action_toggled.connect(self._on_action_toggled)

    def _set_workspace_state(self, state: WorkspaceState) -> None:
        self._workspace_state = state
        label, style = _WORKSPACE_BADGES[state]
        self.workspace_state_badge.setText(label)
        self.workspace_state_badge.setStyleSheet(style)
        has_pending = state in {"modified", "external_modification"}
        self.save_changes_button.setEnabled(has_pending)

    def wait_for_pending_tasks(self, timeout_ms: int = 10_000) -> bool:
        app: QCoreApplication | None = QCoreApplication.instance()
        deadline = time.monotonic() + (timeout_ms / 1000.0)
        while self._active_tasks:
            remaining_ms = int(max(1.0, (deadline - time.monotonic()) * 1000.0))
            self._worker_pool.waitForDone(min(50, remaining_ms))
            if app is not None:
                app.processEvents()
            if time.monotonic() >= deadline and self._active_tasks:
                return False
        return self._worker_pool.waitForDone(
            max(1, int((deadline - time.monotonic()) * 1000.0))
        )

    def closeEvent(self, a0: QCloseEvent | None) -> None:
        self._closing = True
        self.wait_for_pending_tasks()
        super().closeEvent(a0)

    def _submit_task(
        self,
        fn: Callable[[_MainWorkerTask], None],
        signals: _MainWorkerSignals,
    ) -> _MainWorkerTask:
        task_holder: list[_MainWorkerTask] = []
        task = _MainWorkerTask(lambda: fn(task_holder[0]), signals)
        task_holder.append(task)
        self._active_tasks.add(task)
        self._worker_pool.start(task)
        return task

    def load_actions(self) -> None:
        self._workspace_generation += 1
        gen = self._workspace_generation
        self._latest_load_generation = gen
        self._loading_workspace = True
        self._update_button_states()
        signals = _MainWorkerSignals()
        signals.load_finished.connect(self._on_load_finished)
        signals.load_failed.connect(self._on_load_failed)

        def _work(task: _MainWorkerTask) -> None:
            try:
                actions = self._backup_service.load_workspace()
                statuses = self._auditor.audit_actions(actions)
            except (UcaParseError, DisabledStoreError, BackupError) as exc:
                signals.load_failed.emit(task, gen, str(exc))
                return
            except Exception as exc:
                logger.exception("Unexpected error loading workspace")
                signals.load_failed.emit(task, gen, str(exc))
                return
            signals.load_finished.emit(task, gen, actions, statuses)

        self._submit_task(_work, signals)

    def _on_load_finished(
        self,
        task: object,
        gen: int,
        actions: list[Action],
        statuses: dict[str, DependencyStatus],
    ) -> None:
        if isinstance(task, _MainWorkerTask):
            self._active_tasks.discard(task)
        if gen == self._latest_load_generation:
            self._loading_workspace = False
        if gen != self._workspace_generation:
            self._update_button_states()
            return
        self._model.set_actions(actions, statuses)
        self._update_workspace_summary()
        self._update_audit_alert(statuses)
        self._refresh_inspector()
        self._update_button_states()
        self._set_workspace_state("saved")
        status_bar = self.statusBar()
        if status_bar is not None:
            status_bar.clearMessage()

    def _on_load_failed(self, task: object, gen: int, message: str) -> None:
        if isinstance(task, _MainWorkerTask):
            self._active_tasks.discard(task)
        if gen == self._latest_load_generation:
            self._loading_workspace = False
        self._update_button_states()
        if gen != self._workspace_generation:
            return
        if not self._closing:
            self.show_error("Failed to load actions", message)

    def _selected_visible_rows(self) -> list[int]:
        sel_model = self.table_view.selectionModel()
        if sel_model is None:
            return []
        return sorted({idx.row() for idx in sel_model.selectedRows()})

    def _selected_visible_row(self) -> int:
        rows = self._selected_visible_rows()
        if len(rows) != 1:
            return -1
        return rows[0]

    def _select_visible_row(self, row: int) -> None:
        if 0 <= row < self._model.rowCount():
            self.table_view.selectRow(row)

    def _select_action_id(self, action_id: str) -> None:
        target_row = self._model.row_for_action_id(action_id)
        if target_row >= 0:
            self._select_visible_row(target_row)

    def _on_status_message_changed(self, message: str) -> None:
        self.status_count_label.setVisible(not bool(message))

    def _update_workspace_summary(self) -> None:
        total = len(self._model.all_actions())
        submenus = len(self._model.existing_submenus())
        action_word = "Action" if total == 1 else "Actions"
        submenu_word = "Submenu" if submenus == 1 else "Submenus"
        text = f"{total} {action_word} | {submenus} {submenu_word}"
        if self._model.is_filtered:
            text += f" | {self._model.rowCount()} Filtered"
        self.status_count_label.setText(text)

    def _on_filter_changed(self, text: str) -> None:
        self._model.set_filter(text)
        self._update_workspace_summary()
        self._update_button_states()
        self._refresh_inspector()

    def _on_selection_changed(self) -> None:
        self._update_button_states()
        self._refresh_inspector()

    def _update_button_states(self) -> None:
        loading = getattr(self, "_loading_workspace", False)
        self.add_button.setEnabled(not loading)
        self.reload_button.setEnabled(not loading)
        self.table_view.setEnabled(not loading)
        if loading:
            self.edit_button.setEnabled(False)
            self.duplicate_button.setEnabled(False)
            self.delete_button.setEnabled(False)
            self.move_up_button.setEnabled(False)
            self.move_down_button.setEnabled(False)
            return

        rows = self._selected_visible_rows()
        has_selection = bool(rows)
        single_selected = len(rows) == 1
        row = rows[0] if single_selected else -1
        self.edit_button.setEnabled(single_selected)
        self.duplicate_button.setEnabled(has_selection)
        self.delete_button.setEnabled(has_selection)

        if self._model.is_filtered:
            self.move_up_button.setEnabled(False)
            self.move_down_button.setEnabled(False)
            self.move_up_button.setToolTip(_FILTER_TOOLTIP)
            self.move_down_button.setToolTip(_FILTER_TOOLTIP)
        else:
            self.move_up_button.setToolTip("Move selected action up")
            self.move_down_button.setToolTip("Move selected action down")
            self.move_up_button.setEnabled(single_selected and row > 0)
            self.move_down_button.setEnabled(
                single_selected and row < self._model.rowCount() - 1
            )

    def _audit_single_action(self, action: Action) -> None:
        status = self._auditor.audit_action(action)
        self._model.update_action_status(action.unique_id, status)
        self._update_audit_alert(self._model.all_statuses())

    def _update_audit_alert(self, statuses: dict[str, DependencyStatus]) -> None:
        issue_count = sum(
            1
            for st in statuses.values()
            if st.overall_state in {"missing", "not_executable", "parse_error"}
        )
        if issue_count <= 0:
            self.audit_alert_label.setText("")
            self.audit_alert_label.setVisible(False)
            return
        noun = "Action Needs" if issue_count == 1 else "Actions Need"
        self.audit_alert_label.setText(f"⚠️ {issue_count} {noun} Attention")
        self.audit_alert_label.setVisible(True)

    def _selected_repairable_scripts(self) -> list[Path]:
        row = self._selected_visible_row()
        action = self._model.action_at(row)
        if action is None:
            return []
        status = self._model.status_for(action.unique_id)
        if status is None:
            return []
        return [
            Path(c.resolved_path)
            for c in status.non_executable_items
            if c.kind == "script" and c.resolved_path is not None
        ]

    def _on_inspector_anchor_clicked(self, url: QUrl) -> None:
        if url.scheme() == "migrate-legacy":
            self._on_migrate_action_clicked()
            return
        if url.scheme() != "fix-script":
            return
        raw_path = url.path()
        if raw_path:
            self._on_repair_scripts_requested([Path(raw_path)])

    def _on_fix_selected_script_clicked(self) -> None:
        paths = self._selected_repairable_scripts()
        if paths:
            self._on_repair_scripts_requested(paths)

    @staticmethod
    def _can_migrate_legacy_action(
        action: Action,
        status: DependencyStatus | None,
    ) -> bool:
        if status is None:
            return False
        has_missing_xfce = any(
            check.state == "missing" and check.target in {"exo-open", "xfce4-terminal"}
            for check in status.checks
        )
        return has_missing_xfce and migrate_legacy_command(action.command) != action.command

    def _on_migrate_action_clicked(self) -> None:
        row = self._selected_visible_row()
        action = self._model.action_at(row)
        if action is None:
            return
        migrated = migrate_legacy_command(action.command)
        if migrated == action.command:
            return
        action.command = migrated
        self._model.update_action(row, action)
        self._audit_single_action(action)
        self._select_action_id(action.unique_id)
        self._refresh_inspector()
        self._persist_changes()
        status_bar = self.statusBar()
        if status_bar is not None:
            status_bar.showMessage("Migrated action to cross-desktop command", 4000)

    @property
    def managed_scripts_dir(self) -> Path:
        return (
            self._scripts_dir
            if self._scripts_dir is not None
            else get_managed_scripts_dir()
        )

    def _find_action_script_targets(
        self,
        action: Action,
    ) -> tuple[Path | None, tuple[Path, list[str]] | None]:
        home = self._auditor.home_dir.resolve(strict=False)
        managed_root = self.managed_scripts_dir.resolve(strict=False)
        managed_path: Path | None = None
        external_match: tuple[Path, list[str]] | None = None

        status = self._model.status_for(action.unique_id)
        if status is None:
            status = self._auditor.audit_action(action)

        for check in status.checks:
            if check.kind != "script" or not check.resolved_path:
                continue
            try:
                resolved = Path(check.resolved_path).resolve(strict=False)
            except OSError:
                continue
            if resolved.is_relative_to(managed_root):
                if managed_path is None:
                    managed_path = resolved
            elif (
                external_match is None
                and resolved.is_relative_to(home)
                and resolved.is_file()
            ):
                aliases = [
                    check.target,
                    str(resolved),
                    *_raw_aliases_for_token(action.command, check.target),
                ]
                external_match = (resolved, aliases)

        return managed_path, external_match

    def _on_import_script_clicked(self) -> None:
        row = self._selected_visible_row()
        action = self._model.action_at(row)
        if action is None:
            return
        _managed, external = self._find_action_script_targets(action)
        if external is None:
            return
        source_path, aliases = external
        managed_root = self.managed_scripts_dir
        try:
            managed_root.mkdir(parents=True, exist_ok=True)
            dest_path = managed_root / source_path.name
            reuse_existing = False
            if (
                dest_path.is_file()
                and not dest_path.is_symlink()
                and dest_path.read_bytes() == source_path.read_bytes()
            ):
                reuse_existing = True
            elif dest_path.exists() or dest_path.is_symlink():
                stem = source_path.stem
                suffix = source_path.suffix
                idx = 1
                while True:
                    candidate = managed_root / f"{stem}_{idx}{suffix}"
                    if not candidate.exists() and not candidate.is_symlink():
                        dest_path = candidate
                        break
                    idx += 1

            if not reuse_existing:
                tmp_path: Path | None = None
                try:
                    fd, tmp_name = tempfile.mkstemp(
                        dir=managed_root,
                        prefix=f".tmp_{dest_path.name}_",
                    )
                    tmp_path = Path(tmp_name)
                    os.close(fd)
                    shutil.copyfile(source_path, tmp_path)
                    os.chmod(tmp_path, 0o755)
                    os.replace(tmp_path, dest_path)
                    tmp_path = None
                finally:
                    if tmp_path is not None:
                        tmp_path.unlink(missing_ok=True)
            else:
                os.chmod(dest_path, 0o755)
        except OSError as exc:
            self.show_error("Import Script Failed", str(exc))
            return

        updated_cmd = action.command
        explicit_aliases = sorted(
            dict.fromkeys(
                alias for alias in aliases if _is_explicit_path(alias) or "/" in alias
            ),
            key=len,
            reverse=True,
        )
        for alias in explicit_aliases:
            updated_cmd = _replace_command_token(updated_cmd, alias, str(dest_path))

        bare_aliases = dict.fromkeys(
            alias
            for alias in aliases
            if not _is_explicit_path(alias) and "/" not in alias
        )
        for bare_alias in bare_aliases:
            updated_cmd = _replace_bare_command_tokens(
                updated_cmd, bare_alias, str(dest_path)
            )
        action.command = updated_cmd
        self._model.update_action(row, action)
        self._audit_single_action(action)
        self._select_action_id(action.unique_id)
        self._refresh_inspector()
        self._persist_changes()

    def _on_copy_command_clicked(self) -> None:
        row = self._selected_visible_row()
        action = self._model.action_at(row)
        if action is None:
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(action.command)
        status_bar = self.statusBar()
        if status_bar is not None:
            status_bar.showMessage("Command copied to clipboard", 3000)

    def _refresh_inspector(self) -> None:
        selected_rows = self._selected_visible_rows()
        if len(selected_rows) > 1:
            self.inspector_text.setPlainText(
                f"{len(selected_rows)} actions selected. Right-click for batch operations."
            )
            self.copy_command_button.setVisible(False)
            self.import_script_button.setVisible(False)
            self.fix_script_button.setVisible(False)
            self.migrate_action_button.setVisible(False)
            return

        row = selected_rows[0] if selected_rows else -1
        action = self._model.action_at(row)
        if action is None:
            self.inspector_text.setPlainText("Select an action to inspect its details.")
            self.copy_command_button.setVisible(False)
            self.import_script_button.setVisible(False)
            self.fix_script_button.setVisible(False)
            self.migrate_action_button.setVisible(False)
            return

        status = self._model.status_for(action.unique_id)
        self.inspector_text.setHtml(
            _render_inspector_html(action, status, dark=is_dark_palette(self))
        )
        self.copy_command_button.setVisible(True)
        _managed_path, external_match = self._find_action_script_targets(action)
        self.import_script_button.setVisible(external_match is not None)
        self.fix_script_button.setVisible(bool(self._selected_repairable_scripts()))
        self.migrate_action_button.setVisible(
            self._can_migrate_legacy_action(action, status)
        )

    def _on_action_toggled(self, _row: int) -> None:
        if getattr(self, "_loading_workspace", False):
            return
        self._persist_changes()
        self._refresh_inspector()

    def _on_add_clicked(self) -> None:
        created = self.open_action_editor(None, duplicate_mode=False)
        if created is None:
            return
        new_row = self._model.add_action(created)
        self._audit_single_action(created)
        if new_row >= 0:
            self._select_visible_row(new_row)
        self._update_workspace_summary()
        self._refresh_inspector()
        self._update_button_states()
        self._persist_changes()

    def _on_edit_clicked(self) -> None:
        if getattr(self, "_loading_workspace", False):
            return
        row = self._selected_visible_row()
        existing = self._model.action_at(row)
        if existing is None:
            return
        edited = self.open_action_editor(existing, duplicate_mode=False)
        if edited is None:
            return
        self._model.update_action(row, edited)
        self._audit_single_action(edited)
        self._select_action_id(edited.unique_id)
        self._update_workspace_summary()
        self._refresh_inspector()
        self._update_button_states()
        self._persist_changes()

    def _on_duplicate_clicked(self) -> None:
        rows = self._selected_visible_rows()
        if not rows:
            return
        if len(rows) > 1:
            self._duplicate_selected_rows(rows)
            return
        row = rows[0]
        existing = self._model.action_at(row)
        if existing is None:
            return
        duplicated = self.open_action_editor(existing, duplicate_mode=True)
        if duplicated is None:
            return
        new_row = self._model.add_action(duplicated)
        self._audit_single_action(duplicated)
        if new_row >= 0:
            self._select_visible_row(new_row)
        self._update_workspace_summary()
        self._refresh_inspector()
        self._update_button_states()
        self._persist_changes()

    def _clone_managed_script_for_duplicate(self, existing: Action) -> str:
        managed_path, _external = self._find_action_script_targets(existing)
        if managed_path is None or not managed_path.is_file():
            return existing.command

        stem = managed_path.stem
        suffix = managed_path.suffix
        idx = 1
        while True:
            cand_name = f"{stem}_copy{suffix}" if idx == 1 else f"{stem}_copy_{idx}{suffix}"
            dest_path = managed_path.parent / cand_name
            if not dest_path.exists() and not dest_path.is_symlink():
                break
            idx += 1

        try:
            shutil.copyfile(managed_path, dest_path)
            os.chmod(dest_path, 0o755)
        except OSError as exc:
            self.show_error("Duplicate Script Failed", str(exc))
            return existing.command

        managed_root = self.managed_scripts_dir.resolve(strict=False)
        home = self._auditor.home_dir.resolve(strict=False)
        rel_path = managed_path.relative_to(managed_root).as_posix()
        aliases = [
            str(managed_path),
            f"$HOME/.local/share/thunar-action-hub/scripts/{rel_path}",
            f"${{HOME}}/.local/share/thunar-action-hub/scripts/{rel_path}",
            f"~/.local/share/thunar-action-hub/scripts/{rel_path}",
            f"$XDG_DATA_HOME/thunar-action-hub/scripts/{rel_path}",
            f"${{XDG_DATA_HOME}}/thunar-action-hub/scripts/{rel_path}",
        ]
        if managed_path.is_relative_to(home):
            home_rel = managed_path.relative_to(home).as_posix()
            aliases.extend((f"~/{home_rel}", f"$HOME/{home_rel}", f"${{HOME}}/{home_rel}"))

        updated_cmd = existing.command
        raw_aliases = _raw_aliases_for_command(updated_cmd, aliases)
        for alias in sorted(dict.fromkeys([*raw_aliases, *aliases]), key=len, reverse=True):
            updated_cmd = _replace_command_token(updated_cmd, alias, str(dest_path))
        return _replace_bare_command_tokens(updated_cmd, rel_path, str(dest_path))

    def _duplicate_selected_rows(self, rows: Sequence[int]) -> None:
        if len(rows) == 1:
            self._select_visible_row(rows[0])
            self._on_duplicate_clicked()
            return
        added_rows: list[int] = []
        for row in rows:
            existing = self._model.action_at(row)
            if existing is None:
                continue
            copied = replace(
                existing,
                unique_id=generate_unique_id(),
                name=f"{existing.name} (Copy)" if existing.name else "",
                command=self._clone_managed_script_for_duplicate(existing),
                action_types=list(existing.action_types),
                localized_names=dict(existing.localized_names),
                localized_descriptions=dict(existing.localized_descriptions),
                extra_elements=list(existing.extra_elements),
            )
            new_row = self._model.add_action(copied)
            self._audit_single_action(copied)
            if new_row >= 0:
                added_rows.append(new_row)
        if added_rows:
            self._select_visible_row(added_rows[-1])
            self._update_workspace_summary()
            self._refresh_inspector()
            self._update_button_states()
            self._persist_changes()

    def _on_delete_clicked(self) -> None:
        rows = self._selected_visible_rows()
        if not rows:
            return
        if len(rows) > 1:
            self._delete_selected_rows(rows)
            return
        row = rows[0]
        existing = self._model.action_at(row)
        if existing is None:
            return
        if not self.confirm_delete(existing):
            return
        self._model.delete_row(row)
        self._update_audit_alert(self._model.all_statuses())
        self._update_workspace_summary()
        self._refresh_inspector()
        self._update_button_states()
        self._persist_changes()

    def _delete_selected_rows(self, rows: Sequence[int]) -> None:
        if len(rows) == 1:
            self._select_visible_row(rows[0])
            self._on_delete_clicked()
            return
        targets = [
            action
            for r in rows
            if (action := self._model.action_at(r)) is not None
        ]
        if not targets or not self.confirm_delete_multiple(targets):
            return
        for row in sorted(set(rows), reverse=True):
            self._model.delete_row(row)
        self._update_audit_alert(self._model.all_statuses())
        self._update_workspace_summary()
        self._refresh_inspector()
        self._update_button_states()
        self._persist_changes()

    def _build_table_context_menu(self, selected_rows: Sequence[int]) -> QMenu:
        rows = sorted(set(selected_rows))
        menu = QMenu(self)
        actions = [
            action
            for r in rows
            if (action := self._model.action_at(r)) is not None
        ]

        submenu_act = QAction("📁 Set Submenu...", menu)
        submenu_act.triggered.connect(
            lambda _checked=False, target_rows=rows: self._on_batch_set_submenu_clicked(
                target_rows
            )
        )
        menu.addAction(submenu_act)

        enable_act = QAction("⚡ Enable Selected", menu)
        enable_act.setEnabled(any(not a.enabled for a in actions))
        enable_act.triggered.connect(
            lambda _checked=False, target_rows=rows: self._on_batch_toggle_enabled_clicked(
                target_rows, enabled=True
            )
        )
        menu.addAction(enable_act)

        disable_act = QAction("⏸️ Disable Selected", menu)
        disable_act.setEnabled(any(a.enabled for a in actions))
        disable_act.triggered.connect(
            lambda _checked=False, target_rows=rows: self._on_batch_toggle_enabled_clicked(
                target_rows, enabled=False
            )
        )
        menu.addAction(disable_act)

        export_act = QAction("📦 Export Selected to Archive...", menu)
        export_act.triggered.connect(
            lambda _checked=False, target_rows=rows: self._on_batch_export_clicked(target_rows)
        )
        menu.addAction(export_act)

        menu.addSeparator()

        edit_act = QAction("✏️ Edit Action", menu)
        edit_act.setEnabled(len(rows) == 1)
        edit_act.triggered.connect(lambda _checked=False: self._on_edit_clicked())
        menu.addAction(edit_act)

        dup_act = QAction("📋 Duplicate", menu)
        dup_act.triggered.connect(
            lambda _checked=False, target_rows=rows: self._duplicate_selected_rows(target_rows)
        )
        menu.addAction(dup_act)

        del_act = QAction("🗑️ Delete", menu)
        del_act.triggered.connect(
            lambda _checked=False, target_rows=rows: self._delete_selected_rows(target_rows)
        )
        menu.addAction(del_act)
        return menu

    def _show_table_context_menu(self, pos: QPoint) -> None:
        if getattr(self, "_loading_workspace", False):
            return
        clicked_idx = self.table_view.indexAt(pos)
        selected_rows = self._selected_visible_rows()
        if clicked_idx.isValid() and clicked_idx.row() not in selected_rows:
            self.table_view.selectRow(clicked_idx.row())
            selected_rows = self._selected_visible_rows()
        if not selected_rows:
            return
        menu = self._build_table_context_menu(selected_rows)
        viewport = self.table_view.viewport()
        global_pos = viewport.mapToGlobal(pos) if viewport is not None else QCursor.pos()
        menu.exec(global_pos)

    def prompt_batch_submenu(self, existing_submenus: Sequence[str]) -> str | None:
        dlg = BatchSubmenuDialog(existing_submenus, parent=self)
        if dlg.exec() == int(QDialog.DialogCode.Accepted):
            return dlg.selected_submenu()
        return None

    def _on_batch_set_submenu_clicked(self, rows: Sequence[int]) -> None:
        if not rows:
            return
        chosen = self.prompt_batch_submenu(self._model.existing_submenus())
        if chosen is None:
            return
        self._model.batch_set_submenu(rows, chosen)
        self._update_workspace_summary()
        self._refresh_inspector()
        self._persist_changes()

    def _on_batch_toggle_enabled_clicked(
        self,
        rows: Sequence[int],
        *,
        enabled: bool | None = None,
    ) -> None:
        if not rows:
            return
        target_enabled = enabled
        if target_enabled is None:
            selected = [
                action
                for r in rows
                if (action := self._model.action_at(r)) is not None
            ]
            if not selected:
                return
            target_enabled = not all(a.enabled for a in selected)
        self._model.batch_set_enabled(rows, target_enabled)
        self._refresh_inspector()
        self._persist_changes()

    def _choose_batch_export_path(self) -> str:
        chosen, _ = QFileDialog.getSaveFileName(
            self,
            "Export Selected Actions",
            "thunar-actions.uca.tar.gz",
            "Thunar Action Bundles (*.uca.tar.gz)",
        )
        return chosen

    def _on_batch_export_clicked(self, rows: Sequence[int]) -> None:
        selected = [
            action
            for r in rows
            if (action := self._model.action_at(r)) is not None
        ]
        if not selected:
            return
        chosen = self._choose_batch_export_path()
        if not chosen:
            return
        out_path = Path(chosen)
        if not out_path.name.endswith(".uca.tar.gz"):
            out_path = Path(f"{out_path}.uca.tar.gz")

        selected_copy = _clone_actions(selected)
        status_bar = self.statusBar()
        if status_bar is not None:
            status_bar.showMessage("Exporting selected actions...")

        signals = _MainWorkerSignals()
        signals.export_finished.connect(self._on_batch_export_finished)

        def _work(task: _MainWorkerTask) -> None:
            try:
                packager = ActionPackager(scripts_dir=self._scripts_dir)
                packager.export_bundle(selected_copy, out_path, bundle_type="selective")
            except PackageError as exc:
                signals.export_finished.emit(task, "", str(exc))
                return
            except Exception as exc:
                logger.exception("Unexpected error exporting selected actions")
                signals.export_finished.emit(task, "", str(exc))
                return
            signals.export_finished.emit(
                task,
                f"Exported {len(selected_copy)} action(s) to {out_path.name}",
                "",
            )

        self._submit_task(_work, signals)

    def _on_batch_export_finished(
        self,
        task: object,
        status_msg: str,
        error_msg: str,
    ) -> None:
        if isinstance(task, _MainWorkerTask):
            self._active_tasks.discard(task)
        if self._closing:
            return
        if error_msg:
            self.show_error("Export Failed", error_msg)
            return
        status_bar = self.statusBar()
        if status_bar is not None and status_msg:
            status_bar.showMessage(status_msg, 5000)

    def _on_move_up_clicked(self) -> None:
        row = self._selected_visible_row()
        if not self._model.move_up(row):
            return
        self._select_visible_row(row - 1)
        self._update_button_states()
        self._persist_changes()

    def _on_move_down_clicked(self) -> None:
        row = self._selected_visible_row()
        if not self._model.move_down(row):
            return
        self._select_visible_row(row + 1)
        self._update_button_states()
        self._persist_changes()

    def _on_restart_thunar_clicked(self) -> None:
        status_bar = self.statusBar()
        if shutil.which("thunar") is None:
            if status_bar is not None:
                status_bar.showMessage("Thunar executable not found on PATH.", 5000)
            return
        if status_bar is not None:
            status_bar.showMessage("Restarting Thunar...")
        child_env = _sanitized_desktop_env()
        signals = _MainWorkerSignals()
        signals.restart_finished.connect(self._on_restart_thunar_finished)

        def _work(task: _MainWorkerTask) -> None:
            try:
                if child_env is not None:
                    subprocess.run(
                        ["thunar", "-q"],
                        check=False,
                        timeout=5,
                        env=child_env,
                    )
                    _wait_for_thunar_exit()
                    subprocess.Popen(
                        ["thunar"],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                        cwd=Path.home(),
                        env=child_env,
                    )
                else:
                    subprocess.run(["thunar", "-q"], check=False, timeout=5)
                    _wait_for_thunar_exit()
                    subprocess.Popen(
                        ["thunar"],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                        cwd=Path.home(),
                    )
            except (OSError, subprocess.SubprocessError) as exc:
                signals.restart_finished.emit(task, str(exc))
                return
            except Exception as exc:
                logger.exception("Unexpected error restarting Thunar")
                signals.restart_finished.emit(task, str(exc))
                return
            signals.restart_finished.emit(task, "")

        self._submit_task(_work, signals)

    def _on_restart_thunar_finished(self, task: object, error_msg: str) -> None:
        if isinstance(task, _MainWorkerTask):
            self._active_tasks.discard(task)
        if self._closing:
            return
        if error_msg:
            self.show_error("Restart Thunar Failed", error_msg)
            return
        status_bar = self.statusBar()
        if status_bar is not None:
            status_bar.showMessage("Thunar restarted.", 5000)

    def _on_save_changes_clicked(self) -> None:
        self._enqueue_save(self._model.all_actions(), force=False)

    def _persist_changes(self) -> bool:
        self._enqueue_save(self._model.all_actions(), force=False)
        return True

    def _enqueue_save(self, actions: Sequence[Action], *, force: bool) -> None:
        self._workspace_generation += 1
        gen = self._workspace_generation
        if getattr(self, "_loading_workspace", False):
            self._loading_workspace = False
            self._update_button_states()
        self._set_workspace_state("modified")
        status_bar = self.statusBar()
        if status_bar is not None:
            status_bar.showMessage("Saving changes...")

        actions_copy = _clone_actions(actions)
        signals = _MainWorkerSignals()
        signals.save_finished.connect(self._on_save_finished)
        signals.save_external_modified.connect(self._on_save_external_modification)
        signals.save_failed.connect(self._on_save_failed)

        def _work(task: _MainWorkerTask) -> None:
            try:
                materialized = self._deployer.materialize_bundled_icons(actions_copy)
                self._backup_service.save_workspace(materialized, force=force)
                statuses = self._auditor.audit_actions(materialized)
            except ExternalModificationError:
                signals.save_external_modified.emit(task, gen)
                return
            except (AssetDeployError, BackupError, UcaParseError, DisabledStoreError) as exc:
                signals.save_failed.emit(task, gen, str(exc))
                return
            except Exception as exc:
                logger.exception("Unexpected error saving workspace")
                signals.save_failed.emit(task, gen, str(exc))
                return
            actions_copy[:] = materialized
            warning = self._backup_service.last_warning
            signals.save_finished.emit(
                task,
                gen,
                actions_copy,
                statuses,
                warning,
            )

        self._submit_task(_work, signals)

    def _on_save_finished(
        self,
        task: object,
        gen: int,
        actions: list[Action],
        statuses: dict[str, DependencyStatus],
        warning: object,
    ) -> None:
        if isinstance(task, _MainWorkerTask):
            self._active_tasks.discard(task)
        if gen == self._workspace_generation:
            self._model.sync_action_icons({a.unique_id: a.icon for a in actions})
            self._model.set_statuses(statuses)
            self._update_audit_alert(statuses)
            self._refresh_inspector()

            warn_text = warning if isinstance(warning, str) and warning else None
            self._set_workspace_state("backup_warning" if warn_text else "saved")

            status_bar = self.statusBar()
            if status_bar is not None:
                status_bar.showMessage(warn_text if warn_text else "Changes saved", 4000)

    def _on_save_external_modification(self, task: object, gen: int) -> None:
        if isinstance(task, _MainWorkerTask):
            self._active_tasks.discard(task)
        if gen == self._workspace_generation and not self._closing:
            self._set_workspace_state("external_modification")
            choice = self.prompt_external_modification()
            if choice == "reload":
                self.load_actions()
            elif choice == "overwrite":
                self._enqueue_save(self._model.all_actions(), force=True)
            else:
                status_bar = self.statusBar()
                if status_bar is not None:
                    status_bar.showMessage(
                        "External modification detected; local edits kept unsaved.",
                        5000,
                    )

    def _on_save_failed(self, task: object, gen: int, message: str) -> None:
        if isinstance(task, _MainWorkerTask):
            self._active_tasks.discard(task)
        if gen == self._workspace_generation and not self._closing:
            self._set_workspace_state("modified")
            status_bar = self.statusBar()
            if status_bar is not None:
                status_bar.showMessage("Save failed; local changes kept unsaved.", 5000)
            self.show_error("Save failed", message)

    def open_action_editor(
        self,
        action: Action | None,
        *,
        duplicate_mode: bool = False,
    ) -> Action | None:
        dialog = ActionEditorDialog(
            action,
            duplicate_mode=duplicate_mode,
            scripts_dir=self.managed_scripts_dir,
            existing_submenus=self._model.existing_submenus(),
            parent=self,
        )
        if dialog.exec() == int(QDialog.DialogCode.Accepted):
            return dialog.build_action()
        return None

    def confirm_delete(self, action: Action) -> bool:
        label = action.name or action.unique_id
        reply = QMessageBox.question(
            self,
            "Delete Custom Action",
            f"Delete action '{label}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def confirm_delete_multiple(self, actions: Sequence[Action]) -> bool:
        reply = QMessageBox.question(
            self,
            "Delete Custom Actions",
            f"Delete {len(actions)} selected action(s)?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def prompt_external_modification(self) -> Literal["reload", "overwrite", "cancel"]:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("External Modification Detected")
        box.setText("uca.xml was modified externally (for example by Thunar).")
        reload_btn = box.addButton("Reload from Disk", QMessageBox.ButtonRole.AcceptRole)
        overwrite_btn = box.addButton("Overwrite Disk", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked == reload_btn:
            return "reload"
        if clicked == overwrite_btn:
            return "overwrite"
        return "cancel"

    def refresh_audit(self) -> None:
        gen = self._workspace_generation
        actions = _clone_actions(self._model.all_actions())
        signals = _MainWorkerSignals()
        signals.audit_finished.connect(self._on_audit_finished)
        signals.audit_failed.connect(self._on_audit_failed)

        def _work(task: _MainWorkerTask) -> None:
            try:
                statuses = self._auditor.audit_actions(actions)
            except Exception as exc:
                logger.exception("Unexpected error auditing actions")
                signals.audit_failed.emit(task, gen, str(exc))
                return
            signals.audit_finished.emit(task, gen, statuses, "")

        self._submit_task(_work, signals)

    def _on_repair_scripts_requested(self, paths: list[Path]) -> None:
        gen = self._workspace_generation
        target_paths = list(paths)
        actions = _clone_actions(self._model.all_actions())
        signals = _MainWorkerSignals()
        signals.audit_finished.connect(self._on_audit_finished)
        signals.audit_failed.connect(self._on_audit_failed)

        def _work(task: _MainWorkerTask) -> None:
            try:
                repaired_count = 0
                error_msg: str | None = None
                for script_path in target_paths:
                    try:
                        self._deployer.repair_script_permissions(script_path)
                        repaired_count += 1
                    except AssetDeployError as exc:
                        error_msg = str(exc)
                        break
                statuses = self._auditor.audit_actions(actions)
                if error_msg is not None:
                    signals.audit_failed.emit(task, gen, error_msg)
                note = (
                    f"Repaired permissions (+x) on {repaired_count} script(s)"
                    if repaired_count > 0
                    else ""
                )
                signals.audit_finished.emit(task, gen, statuses, note)
            except Exception as exc:
                logger.exception("Unexpected error repairing script permissions")
                signals.audit_failed.emit(task, gen, str(exc))

        self._submit_task(_work, signals)

    def _on_audit_finished(
        self,
        task: object,
        gen: int,
        statuses: dict[str, DependencyStatus],
        status_note: str,
    ) -> None:
        if isinstance(task, _MainWorkerTask):
            self._active_tasks.discard(task)
        if gen == self._workspace_generation:
            self._model.set_statuses(statuses)
            self._update_audit_alert(statuses)
            self._refresh_inspector()
            status_bar = self.statusBar()
            if status_bar is not None and status_note:
                status_bar.showMessage(status_note, 4000)

    def _on_audit_failed(self, task: object, gen: int, message: str) -> None:
        if isinstance(task, _MainWorkerTask):
            self._active_tasks.discard(task)
        if gen == self._workspace_generation and not self._closing:
            self.show_error("Permission Repair Failed", message)

    def _on_transfer_clicked(self) -> None:
        self.wait_for_pending_tasks()
        dialog = DataTransferDialog(
            current_actions=self._model.all_actions(),
            backup_service=self._backup_service,
            config=self._config,
            packager=ActionPackager(scripts_dir=self._scripts_dir),
            deployer=self._deployer,
            parent=self,
        )
        needs_reload = False

        def _mark_dirty(_actions: list[Action]) -> None:
            nonlocal needs_reload
            needs_reload = True

        dialog.workspace_updated.connect(_mark_dirty)
        dialog.exec()
        if needs_reload:
            self.load_actions()

    def _on_settings_clicked(self) -> None:
        self.wait_for_pending_tasks()
        dialog = SettingsDialog(self._config, parent=self)
        if dialog.exec() == int(QDialog.DialogCode.Accepted):
            status_bar = self.statusBar()
            if status_bar is not None:
                status_bar.showMessage("Saved sync & backup settings", 4000)

    def _on_about_clicked(self) -> None:
        dialog = AboutDialog(parent=self)
        dialog.exec()

    def show_error(self, title: str, message: str) -> None:
        QMessageBox.critical(self, title, message)
