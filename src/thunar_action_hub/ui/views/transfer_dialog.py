import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path

from PyQt6.QtCore import QCoreApplication, QObject, QRunnable, Qt, QThreadPool, pyqtSignal
from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from thunar_action_hub.config import ConfigManager
from thunar_action_hub.core.disabled_store import DisabledStoreError, merge_actions
from thunar_action_hub.core.models import (
    Action,
    AssetConflictPolicy,
    ConflictPolicy,
    generate_unique_id,
)
from thunar_action_hub.core.uca_parser import UcaParseError
from thunar_action_hub.storage.backup_service import (
    BackupError,
    BackupService,
    ExternalModificationError,
)
from thunar_action_hub.storage.deployer import (
    AssetDeployer,
    AssetDeployError,
    DeployResult,
    referenced_archive_assets,
)
from thunar_action_hub.storage.packager import (
    ActionCollision,
    ActionPackager,
    AssetCollision,
    CollisionReport,
    LoadedArchive,
    PackageError,
)
from thunar_action_hub.ui.theme import is_dark_palette, status_colors

logger = logging.getLogger(__name__)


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


def _filter_loaded_archive(loaded: LoadedArchive, selected_ids: set[str]) -> LoadedArchive:
    needed_scripts, needed_icons = referenced_archive_assets(loaded, selected_ids)
    filtered_bundle = replace(
        loaded.bundle,
        actions=[a for a in loaded.bundle.actions if a.unique_id in selected_ids],
        disabled_records=[
            r for r in loaded.bundle.disabled_records if r.action.unique_id in selected_ids
        ],
        scripts={k: v for k, v in loaded.bundle.scripts.items() if k in needed_scripts},
        icons={k: v for k, v in loaded.bundle.icons.items() if k in needed_icons},
    )
    return LoadedArchive(
        bundle=filtered_bundle,
        script_entries=[e for e in loaded.script_entries if e.archive_path in needed_scripts],
        icon_entries=[e for e in loaded.icon_entries if e.archive_path in needed_icons],
        script_payloads={
            k: v for k, v in loaded.script_payloads.items() if k in needed_scripts
        },
        icon_payloads={k: v for k, v in loaded.icon_payloads.items() if k in needed_icons},
        raw_actions_xml=loaded.raw_actions_xml,
        raw_disabled_json=loaded.raw_disabled_json,
    )


class _TransferWorkerSignals(QObject):
    backup_finished = pyqtSignal(
        object, object, str, arguments=["task", "created", "error_msg"]
    )
    export_finished = pyqtSignal(
        object, bool, str, str, arguments=["task", "ok", "status_msg", "error_msg"]
    )
    preview_finished = pyqtSignal(
        object,
        object,
        object,
        str,
        str,
        arguments=["task", "loaded", "collisions", "error_msg", "path_str"],
    )
    restore_inspected = pyqtSignal(
        object,
        object,
        object,
        str,
        str,
        arguments=["task", "loaded", "collisions", "error_msg", "path_str"],
    )
    apply_finished = pyqtSignal(
        object,
        bool,
        list,
        str,
        str,
        str,
        arguments=["task", "ok", "actions", "err_title", "err_msg", "status_msg"],
    )

    def __init__(self) -> None:
        super().__init__()


class _TransferWorkerTask(QRunnable):
    def __init__(self, fn: Callable[[], None], signals: _TransferWorkerSignals) -> None:
        super().__init__()
        self.setAutoDelete(False)
        self._fn = fn
        self.signals = signals

    def run(self) -> None:
        self._fn()


class ConflictResolutionDialog(QDialog):
    """Prompts user to choose a policy for an action or asset collision."""

    def __init__(
        self,
        *,
        title: str,
        summary: str,
        options: Sequence[tuple[str, str]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(460, 180)
        layout = QVBoxLayout(self)

        label = QLabel(summary, self)
        label.setWordWrap(True)
        layout.addWidget(label)

        form = QFormLayout()
        self.policy_combo = QComboBox(self)
        for label_text, value in options:
            self.policy_combo.addItem(label_text, value)
        form.addRow("Resolution:", self.policy_combo)
        layout.addLayout(form)

        self.apply_all_checkbox = QCheckBox("Apply to all remaining conflicts of this type", self)
        layout.addWidget(self.apply_all_checkbox)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @property
    def selected_value(self) -> str:
        raw: object = self.policy_combo.currentData()
        return str(raw) if raw is not None else ""

    @property
    def apply_to_all(self) -> bool:
        return self.apply_all_checkbox.isChecked()


def _format_byte_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    return f"{num_bytes / 1024:.1f} KB"


class ExecutableBundleWarningDialog(QDialog):
    """Modal security confirmation listing executable scripts and commands before deploy."""

    def __init__(
        self,
        *,
        script_lines: Sequence[str],
        command_lines: Sequence[str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("⚠️ Security Warning: Executable Bundle Import")
        self.resize(620, 400)
        layout = QVBoxLayout(self)

        header = QLabel("⚠️ Security Warning: Executable Bundle Import", self)
        header_font = header.font()
        header_font.setBold(True)
        header_font.setPointSize(header_font.pointSize() + 1)
        header.setFont(header_font)
        layout.addWidget(header)

        warning_label = QLabel(
            "Importing this bundle will deploy executable scripts (755) and custom "
            "shell commands to your machine that execute with your user privileges.\n\n"
            "Only import archives from sources you trust.",
            self,
        )
        warning_label.setWordWrap(True)
        layout.addWidget(warning_label)

        sections: list[str] = ["🛠️ Executable Scripts to be Deployed (755):"]
        if script_lines:
            sections.extend(f"  • {line}" for line in script_lines)
        else:
            sections.append("  • (none)")
        sections.append("")
        sections.append("⚙️ Custom Shell Commands Introduced:")
        if command_lines:
            sections.extend(f"  • {line}" for line in command_lines)
        else:
            sections.append("  • (none)")

        self.details_text = QPlainTextEdit(self)
        self.details_text.setReadOnly(True)
        self.details_text.setPlainText("\n".join(sections))
        layout.addWidget(self.details_text, stretch=1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.cancel_btn = QPushButton("Cancel", self)
        self.cancel_btn.setDefault(True)
        self.cancel_btn.setAutoDefault(True)
        dark = is_dark_palette(self)
        danger_bg = status_colors(dark=dark)["missing"].name()
        danger_hover = "#b91c1c" if dark else "#991b1b"
        self.trust_btn = QPushButton("🛡️ Trust & Import Executables", self)
        self.trust_btn.setProperty("danger", True)
        self.trust_btn.setStyleSheet(
            f"QPushButton {{ background-color: {danger_bg}; border-color: {danger_bg}; "
            "color: #ffffff; font-weight: 600; padding: 5px 11px; border-radius: 6px; }"
            f"QPushButton:hover {{ background-color: {danger_hover}; "
            f"border-color: {danger_hover}; }}"
        )
        self.cancel_btn.clicked.connect(self.reject)
        self.trust_btn.clicked.connect(self.accept)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.trust_btn)
        layout.addLayout(btn_row)


class DataTransferDialog(QDialog):
    workspace_updated = pyqtSignal(list, arguments=["actions"])

    def __init__(
        self,
        *,
        current_actions: Sequence[Action],
        backup_service: BackupService,
        config: ConfigManager,
        packager: ActionPackager | None = None,
        deployer: AssetDeployer | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._current_actions: list[Action] = [replace(a) for a in current_actions]
        self._backup_service = backup_service
        self._config = config
        self._packager = packager if packager is not None else ActionPackager()
        self._deployer = deployer if deployer is not None else AssetDeployer()
        self._loaded_import: LoadedArchive | None = None
        self._import_collisions: CollisionReport | None = None
        self._worker_pool = QThreadPool(self)
        self._worker_pool.setMaxThreadCount(1)
        self._active_tasks: set[_TransferWorkerTask] = set()
        self._busy = False
        self._closing = False

        self.setWindowTitle("Backup, Export & Import")
        self.resize(700, 520)
        self._build_ui()
        self.refresh_cloud_backups()
        self._populate_export_list()

    @property
    def current_actions(self) -> list[Action]:
        return [replace(a) for a in self._current_actions]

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

    def reject(self) -> None:
        self._closing = True
        self.wait_for_pending_tasks()
        super().reject()

    def closeEvent(self, a0: QCloseEvent | None) -> None:
        self._closing = True
        self.wait_for_pending_tasks()
        super().closeEvent(a0)

    def _submit_task(
        self,
        fn: Callable[[_TransferWorkerTask], None],
        signals: _TransferWorkerSignals,
    ) -> _TransferWorkerTask:
        task_holder: list[_TransferWorkerTask] = []
        task = _TransferWorkerTask(lambda: fn(task_holder[0]), signals)
        task_holder.append(task)
        self._active_tasks.add(task)
        self._worker_pool.start(task)
        return task

    def _set_busy(self, busy: bool, message: str | None = None) -> None:
        self._busy = busy
        has_cloud_dir = self._config.cloud_backup_dir is not None
        self.create_backup_btn.setEnabled(not busy and has_cloud_dir)
        self.refresh_backups_btn.setEnabled(not busy)
        self.restore_backup_btn.setEnabled(
            not busy and has_cloud_dir and self.backups_list.count() > 0
        )
        self.export_btn.setEnabled(not busy)
        self.browse_import_btn.setEnabled(not busy)
        self.preview_import_btn.setEnabled(not busy)
        self.apply_import_btn.setEnabled(
            not busy and self._loaded_import is not None and self.import_preview_list.count() > 0
        )
        if message is not None:
            self.status_label.setText(message)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        self.tabs = QTabWidget(self)
        root.addWidget(self.tabs, stretch=1)

        # Tab 1: Cloud Backup & Restore
        cloud_tab = QWidget(self.tabs)
        cloud_layout = QVBoxLayout(cloud_tab)
        self.cloud_dir_label = QLabel("", cloud_tab)
        self.cloud_dir_label.setWordWrap(True)
        cloud_layout.addWidget(self.cloud_dir_label)

        cloud_btn_row = QHBoxLayout()
        self.create_backup_btn = QPushButton("Create Cloud Backup Now", cloud_tab)
        self.refresh_backups_btn = QPushButton("Refresh", cloud_tab)
        self.restore_backup_btn = QPushButton("Restore Selected Snapshot", cloud_tab)
        cloud_btn_row.addWidget(self.create_backup_btn)
        cloud_btn_row.addWidget(self.refresh_backups_btn)
        cloud_btn_row.addWidget(self.restore_backup_btn)
        cloud_btn_row.addStretch(1)
        cloud_layout.addLayout(cloud_btn_row)

        self.backups_list = QListWidget(cloud_tab)
        cloud_layout.addWidget(self.backups_list, stretch=1)
        self.tabs.addTab(cloud_tab, "Cloud Backup & Restore")

        # Tab 2: Selective Export
        export_tab = QWidget(self.tabs)
        export_layout = QVBoxLayout(export_tab)
        export_sel_row = QHBoxLayout()
        self.select_all_export_btn = QPushButton("Select All", export_tab)
        self.clear_export_btn = QPushButton("Clear", export_tab)
        self.export_btn = QPushButton("Export Selected (.uca.tar.gz)...", export_tab)
        export_sel_row.addWidget(self.select_all_export_btn)
        export_sel_row.addWidget(self.clear_export_btn)
        export_sel_row.addStretch(1)
        export_sel_row.addWidget(self.export_btn)
        export_layout.addLayout(export_sel_row)

        self.export_list = QListWidget(export_tab)
        export_layout.addWidget(self.export_list, stretch=1)
        self.tabs.addTab(export_tab, "Selective Export")

        # Tab 3: Import Bundle
        import_tab = QWidget(self.tabs)
        import_layout = QVBoxLayout(import_tab)
        path_row = QHBoxLayout()
        self.import_path_edit = QLineEdit(import_tab)
        self.import_path_edit.setPlaceholderText("Select a .uca.tar.gz bundle to import...")
        self.browse_import_btn = QPushButton("Browse...", import_tab)
        self.preview_import_btn = QPushButton("Preview", import_tab)
        path_row.addWidget(self.import_path_edit, stretch=1)
        path_row.addWidget(self.browse_import_btn)
        path_row.addWidget(self.preview_import_btn)
        import_layout.addLayout(path_row)

        preview_box = QGroupBox("Bundle Preview", import_tab)
        preview_layout = QVBoxLayout(preview_box)
        self.import_summary_label = QLabel("No archive loaded.", preview_box)
        self.import_summary_label.setWordWrap(True)
        self.import_preview_list = QListWidget(preview_box)
        preview_layout.addWidget(self.import_summary_label)
        preview_layout.addWidget(self.import_preview_list, stretch=1)
        import_layout.addWidget(preview_box, stretch=1)

        import_btn_row = QHBoxLayout()
        import_btn_row.addStretch(1)
        self.apply_import_btn = QPushButton("Import Selected Actions", import_tab)
        self.apply_import_btn.setEnabled(False)
        import_btn_row.addWidget(self.apply_import_btn)
        import_layout.addLayout(import_btn_row)
        self.tabs.addTab(import_tab, "Import Bundle")

        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        close_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        close_box.rejected.connect(self.reject)
        root.addWidget(close_box)

        self.create_backup_btn.clicked.connect(self._on_create_backup_clicked)
        self.refresh_backups_btn.clicked.connect(self.refresh_cloud_backups)
        self.restore_backup_btn.clicked.connect(self._on_restore_clicked)
        self.select_all_export_btn.clicked.connect(lambda: self._set_export_checked(True))
        self.clear_export_btn.clicked.connect(lambda: self._set_export_checked(False))
        self.export_btn.clicked.connect(self._on_export_clicked)
        self.browse_import_btn.clicked.connect(self._on_browse_import)
        self.preview_import_btn.clicked.connect(self._on_preview_import)
        self.apply_import_btn.clicked.connect(self._on_apply_import)

    def refresh_cloud_backups(self) -> None:
        cloud_dir = self._config.cloud_backup_dir
        self.backups_list.clear()
        if cloud_dir is None:
            self.cloud_dir_label.setText(
                "Cloud backup folder is not configured. Configure it in Settings."
            )
            self.create_backup_btn.setEnabled(False)
            self.restore_backup_btn.setEnabled(False)
            return

        self.cloud_dir_label.setText(f"Cloud Sync Folder: {cloud_dir}")
        self.create_backup_btn.setEnabled(True)
        try:
            snapshots = self._backup_service.list_cloud_backups(cloud_dir)
        except BackupError as exc:
            self.cloud_dir_label.setText(f"Cloud Sync Folder: {cloud_dir} (Unavailable)")
            self.restore_backup_btn.setEnabled(False)
            self.status_label.setText(f"Warning: {exc}")
            return
        for snap in snapshots:
            item = QListWidgetItem(snap.name, self.backups_list)
            item.setData(Qt.ItemDataRole.UserRole, str(snap))
        self.restore_backup_btn.setEnabled(bool(snapshots))

    def _populate_export_list(self) -> None:
        self.export_list.clear()
        for action in self._current_actions:
            tag = "" if action.enabled else " [Disabled]"
            label = f"{action.name or action.unique_id}{tag} — {action.command}"
            item = QListWidgetItem(label, self.export_list)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            item.setData(Qt.ItemDataRole.UserRole, action.unique_id)

    def _set_export_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self.export_list.count()):
            item = self.export_list.item(row)
            if item is not None:
                item.setCheckState(state)

    def selected_export_ids(self) -> set[str]:
        selected: set[str] = set()
        for row in range(self.export_list.count()):
            item = self.export_list.item(row)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                uid = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(uid, str):
                    selected.add(uid)
        return selected

    def _start_create_backup(
        self,
        on_done: Callable[[Path | None], None] | None = None,
    ) -> None:
        actions_copy = _clone_actions(self._current_actions)
        self._set_busy(True, "Creating cloud backup...")
        signals = _TransferWorkerSignals()

        def _on_finished(task: object, created: object, error_msg: str) -> None:
            if isinstance(task, _TransferWorkerTask):
                self._active_tasks.discard(task)
            if self._closing:
                if on_done is not None:
                    on_done(None)
                return
            self._set_busy(False)
            created_path = created if isinstance(created, Path) else None
            if error_msg:
                self.show_error("Cloud Backup Failed", error_msg)
            elif created_path is not None:
                self.refresh_cloud_backups()
                self.status_label.setText(f"Created snapshot: {created_path.name}")
            if on_done is not None:
                on_done(created_path)

        signals.backup_finished.connect(_on_finished)

        def _work(task: _TransferWorkerTask) -> None:
            try:
                created = self._backup_service.create_cloud_backup(actions_copy)
            except BackupError as exc:
                signals.backup_finished.emit(task, None, str(exc))
                return
            except Exception as exc:
                logger.exception("Unexpected error creating cloud backup")
                signals.backup_finished.emit(task, None, str(exc))
                return
            signals.backup_finished.emit(task, created, "")

        self._submit_task(_work, signals)

    def create_backup(self) -> Path | None:
        result: list[Path | None] = []
        self._start_create_backup(result.append)
        self.wait_for_pending_tasks()
        return result[0] if result else None

    def _on_create_backup_clicked(self) -> None:
        self._start_create_backup()

    def _start_restore_snapshot(
        self,
        snapshot_path: Path,
        on_done: Callable[[bool], None] | None = None,
    ) -> None:
        self._set_busy(True, f"Inspecting snapshot {snapshot_path.name}...")
        signals = _TransferWorkerSignals()

        def _on_apply_finished(
            task: object,
            ok: bool,
            restored: list[Action],
            _title: str,
            error_msg: str,
            status_msg: str,
        ) -> None:
            if isinstance(task, _TransferWorkerTask):
                self._active_tasks.discard(task)
            if self._closing:
                if ok:
                    self._current_actions = _clone_actions(restored)
                    self.workspace_updated.emit(self.current_actions)
                if on_done is not None:
                    on_done(ok)
                return
            if ok:
                self._current_actions = _clone_actions(restored)
                self.refresh_cloud_backups()
                self._populate_export_list()
                self._refresh_import_collisions()
                self.workspace_updated.emit(self.current_actions)
                self.status_label.setText(status_msg)
            self._set_busy(False)
            if not ok and error_msg:
                self.show_error("Restore Failed", error_msg)
            if on_done is not None:
                on_done(ok)

        def _on_inspected(
            task: object,
            loaded_obj: object,
            collisions_obj: object,
            error_msg: str,
            _path_str: str,
        ) -> None:
            if isinstance(task, _TransferWorkerTask):
                self._active_tasks.discard(task)
            if self._closing:
                if on_done is not None:
                    on_done(False)
                return
            if error_msg or not isinstance(loaded_obj, LoadedArchive) or not isinstance(
                collisions_obj, CollisionReport
            ):
                self._set_busy(False)
                self.show_error("Invalid Snapshot", error_msg or "Failed to inspect snapshot.")
                if on_done is not None:
                    on_done(False)
                return

            if self._is_internal_backup(snapshot_path):
                confirmed = self.confirm_full_restore(snapshot_path)
            else:
                confirmed = self.confirm_executable_bundle_import(loaded_obj)
            if not confirmed:
                self._set_busy(False, "Restore cancelled.")
                if on_done is not None:
                    on_done(False)
                return

            script_policies, icon_policies = self.resolve_asset_conflicts(
                collisions_obj.script_collisions,
                collisions_obj.icon_collisions,
            )
            if script_policies is None or icon_policies is None:
                self._set_busy(False)
                if on_done is not None:
                    on_done(False)
                return

            self._set_busy(True, f"Restoring {snapshot_path.name}...")
            current_copy = _clone_actions(self._current_actions)

            def _apply_work(apply_task: _TransferWorkerTask) -> None:
                try:
                    self._backup_service.maybe_auto_backup(current_copy)
                    deploy_result: DeployResult | None = None
                    try:
                        deploy_result = self._deployer.deploy_bundle(
                            loaded_obj,
                            script_policies=script_policies,
                            icon_policies=icon_policies,
                        )
                    except AssetDeployError as exc:
                        signals.apply_finished.emit(
                            apply_task, False, [], "Restore Failed", str(exc), ""
                        )
                        return

                    try:
                        restored = merge_actions(
                            deploy_result.actions, deploy_result.disabled_records
                        )
                        self._backup_service.save_workspace(
                            restored, force=True, trigger_auto_backup=False
                        )
                    except BaseException as exc:
                        if isinstance(exc, Exception) and not isinstance(
                            exc,
                            (
                                BackupError,
                                ExternalModificationError,
                                UcaParseError,
                                DisabledStoreError,
                            ),
                        ):
                            logger.exception("Unexpected error saving restored snapshot")
                        try:
                            deploy_result.rollback()
                        except AssetDeployError as rb_exc:
                            if isinstance(exc, Exception):
                                signals.apply_finished.emit(
                                    apply_task,
                                    False,
                                    [],
                                    "Restore Failed",
                                    f"{exc}\n\nRollback error: {rb_exc}",
                                    "",
                                )
                                return
                            raise
                        if isinstance(exc, Exception):
                            signals.apply_finished.emit(
                                apply_task, False, [], "Restore Failed", str(exc), ""
                            )
                            return
                        raise

                    signals.apply_finished.emit(
                        apply_task,
                        True,
                        restored,
                        "",
                        "",
                        f"Restored {len(restored)} action(s) from {snapshot_path.name}",
                    )
                except Exception as exc:
                    logger.exception("Unexpected error restoring snapshot")
                    signals.apply_finished.emit(
                        apply_task, False, [], "Restore Failed", str(exc), ""
                    )

            self._submit_task(_apply_work, signals)

        signals.restore_inspected.connect(_on_inspected)
        signals.apply_finished.connect(_on_apply_finished)

        def _inspect_work(task: _TransferWorkerTask) -> None:
            try:
                loaded = self._packager.inspect_archive(snapshot_path)
                collisions = self._packager.detect_collisions(loaded, [])
            except PackageError as exc:
                signals.restore_inspected.emit(
                    task, None, None, str(exc), str(snapshot_path)
                )
                return
            except Exception as exc:
                logger.exception("Unexpected error inspecting snapshot")
                signals.restore_inspected.emit(
                    task, None, None, str(exc), str(snapshot_path)
                )
                return
            signals.restore_inspected.emit(
                task, loaded, collisions, "", str(snapshot_path)
            )

        self._submit_task(_inspect_work, signals)

    def restore_snapshot(self, snapshot_path: Path) -> bool:
        result: list[bool] = []
        self._start_restore_snapshot(snapshot_path, result.append)
        self.wait_for_pending_tasks()
        return result[0] if result else False

    def _on_restore_clicked(self) -> None:
        current = self.backups_list.currentItem()
        if current is None:
            return
        raw_path = current.data(Qt.ItemDataRole.UserRole)
        if not isinstance(raw_path, str):
            return
        snap_path = Path(raw_path)
        self._start_restore_snapshot(snap_path)

    def _start_export_selected(
        self,
        output_path: Path,
        on_done: Callable[[bool], None] | None = None,
    ) -> None:
        selected_ids = self.selected_export_ids()
        selected_actions = _clone_actions(
            [a for a in self._current_actions if a.unique_id in selected_ids]
        )
        if not selected_actions:
            self.show_error("Nothing Selected", "Select at least one action to export.")
            if on_done is not None:
                on_done(False)
            return

        self._set_busy(True, f"Exporting {len(selected_actions)} action(s)...")
        signals = _TransferWorkerSignals()

        def _on_finished(
            task: object, ok: bool, status_msg: str, error_msg: str
        ) -> None:
            if isinstance(task, _TransferWorkerTask):
                self._active_tasks.discard(task)
            if self._closing:
                if on_done is not None:
                    on_done(False)
                return
            self._set_busy(False)
            if ok:
                self.status_label.setText(status_msg)
            else:
                self.show_error("Export Failed", error_msg)
            if on_done is not None:
                on_done(ok)

        signals.export_finished.connect(_on_finished)

        def _work(task: _TransferWorkerTask) -> None:
            try:
                bundle = self._packager.export_bundle(
                    selected_actions,
                    output_path,
                    bundle_type="selective",
                )
            except PackageError as exc:
                signals.export_finished.emit(task, False, "", str(exc))
                return
            except Exception as exc:
                logger.exception("Unexpected error exporting bundle")
                signals.export_finished.emit(task, False, "", str(exc))
                return
            warn_note = f" Warnings: {'; '.join(bundle.warnings)}" if bundle.warnings else ""
            msg = f"Exported {len(selected_actions)} action(s) to {output_path.name}.{warn_note}"
            signals.export_finished.emit(task, True, msg, "")

        self._submit_task(_work, signals)

    def export_selected(self, output_path: Path) -> bool:
        result: list[bool] = []
        self._start_export_selected(output_path, result.append)
        self.wait_for_pending_tasks()
        return result[0] if result else False

    def _on_export_clicked(self) -> None:
        chosen = self._choose_export_path()
        if not chosen:
            return
        out_path = Path(chosen)
        if not out_path.name.endswith(".uca.tar.gz"):
            out_path = Path(f"{out_path}.uca.tar.gz")
        self._start_export_selected(out_path)

    @staticmethod
    def _format_import_summary(
        loaded: LoadedArchive,
        collisions: CollisionReport,
    ) -> str:
        incoming_count = len(loaded.bundle.actions) + len(loaded.bundle.disabled_records)
        asset_conflicts = len(collisions.script_collisions) + len(collisions.icon_collisions)
        summary = (
            f"Actions: {incoming_count} | Scripts: {len(loaded.script_entries)} | "
            f"Icons: {len(loaded.icon_entries)} | "
            f"Action conflicts: {len(collisions.action_collisions)} | "
            f"Asset conflicts: {asset_conflicts}"
        )
        if loaded.bundle.warnings:
            summary += f" | Warnings: {'; '.join(loaded.bundle.warnings)}"
        return summary

    def _refresh_import_collisions(self) -> None:
        if self._loaded_import is None:
            self._import_collisions = None
            return
        try:
            collisions = self._packager.detect_collisions(
                self._loaded_import,
                self._current_actions,
            )
        except PackageError:
            return
        self._import_collisions = collisions
        self.import_summary_label.setText(
            self._format_import_summary(self._loaded_import, collisions)
        )

    def _start_load_import_preview(
        self,
        archive_path: Path,
        on_done: Callable[[bool], None] | None = None,
    ) -> None:
        existing_copy = _clone_actions(self._current_actions)
        self._set_busy(True, f"Inspecting {archive_path.name}...")
        signals = _TransferWorkerSignals()

        def _on_finished(
            task: object,
            loaded_obj: object,
            collisions_obj: object,
            error_msg: str,
            path_str: str,
        ) -> None:
            if isinstance(task, _TransferWorkerTask):
                self._active_tasks.discard(task)
            if self._closing:
                if on_done is not None:
                    on_done(False)
                return
            if error_msg or not isinstance(loaded_obj, LoadedArchive) or not isinstance(
                collisions_obj, CollisionReport
            ):
                self._loaded_import = None
                self._import_collisions = None
                self._set_busy(False)
                self.show_error("Invalid Bundle", error_msg or "Failed to load archive.")
                if on_done is not None:
                    on_done(False)
                return

            self._loaded_import = loaded_obj
            self._import_collisions = collisions_obj
            self.import_path_edit.setText(path_str)
            self.import_preview_list.clear()

            incoming_all = [
                *loaded_obj.bundle.actions,
                *[rec.action for rec in loaded_obj.bundle.disabled_records],
            ]
            for action in incoming_all:
                tag = "" if action.enabled else " [Disabled]"
                item = QListWidgetItem(
                    f"{action.name or action.unique_id}{tag} — {action.command}",
                    self.import_preview_list,
                )
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked)
                item.setData(Qt.ItemDataRole.UserRole, action.unique_id)

            self.import_summary_label.setText(
                self._format_import_summary(loaded_obj, collisions_obj)
            )
            self._set_busy(False, f"Loaded preview for {Path(path_str).name}")
            if on_done is not None:
                on_done(True)

        signals.preview_finished.connect(_on_finished)

        def _work(task: _TransferWorkerTask) -> None:
            try:
                loaded = self._packager.inspect_archive(archive_path)
                collisions = self._packager.detect_collisions(loaded, existing_copy)
            except PackageError as exc:
                signals.preview_finished.emit(
                    task, None, None, str(exc), str(archive_path)
                )
                return
            except Exception as exc:
                logger.exception("Unexpected error inspecting import archive")
                signals.preview_finished.emit(
                    task, None, None, str(exc), str(archive_path)
                )
                return
            signals.preview_finished.emit(
                task, loaded, collisions, "", str(archive_path)
            )

        self._submit_task(_work, signals)

    def load_import_preview(self, archive_path: Path) -> bool:
        result: list[bool] = []
        self._start_load_import_preview(archive_path, result.append)
        self.wait_for_pending_tasks()
        return result[0] if result else False

    def _on_browse_import(self) -> None:
        chosen = self._choose_import_path()
        if chosen:
            self._start_load_import_preview(Path(chosen))

    def _on_preview_import(self) -> None:
        raw = self.import_path_edit.text().strip()
        if raw:
            self._start_load_import_preview(Path(raw))

    def selected_import_ids(self) -> set[str]:
        selected: set[str] = set()
        for row in range(self.import_preview_list.count()):
            item = self.import_preview_list.item(row)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                uid = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(uid, str):
                    selected.add(uid)
        return selected

    def _start_execute_import(
        self,
        *,
        selected_ids: set[str] | None = None,
        on_done: Callable[[bool], None] | None = None,
    ) -> None:
        if self._loaded_import is None or self._import_collisions is None:
            if on_done is not None:
                on_done(False)
            return
        loaded = self._loaded_import
        chosen_ids = selected_ids if selected_ids is not None else self.selected_import_ids()
        if not chosen_ids:
            self.show_error("Nothing Selected", "Select at least one action to import.")
            if on_done is not None:
                on_done(False)
            return

        relevant_action_collisions = [
            c
            for c in self._import_collisions.action_collisions
            if c.incoming.unique_id in chosen_ids
        ]
        action_policies = self.resolve_action_conflicts(relevant_action_collisions)
        if action_policies is None:
            if on_done is not None:
                on_done(False)
            return

        effective_ids = {
            uid
            for uid in chosen_ids
            if action_policies.get(uid, ConflictPolicy.OVERWRITE) != ConflictPolicy.SKIP
        }
        if not effective_ids:
            self.status_label.setText("Import skipped: no actions selected after conflict check.")
            if on_done is not None:
                on_done(True)
            return

        if not self.confirm_executable_bundle_import(
            _filter_loaded_archive(loaded, effective_ids)
        ):
            self.status_label.setText("Import cancelled.")
            if on_done is not None:
                on_done(False)
            return

        needed_scripts, needed_icons = referenced_archive_assets(loaded, effective_ids)
        relevant_script_collisions = [
            c
            for c in self._import_collisions.script_collisions
            if c.archive_path in needed_scripts
        ]
        relevant_icon_collisions = [
            c
            for c in self._import_collisions.icon_collisions
            if c.archive_path in needed_icons
        ]
        script_policies, icon_policies = self.resolve_asset_conflicts(
            relevant_script_collisions,
            relevant_icon_collisions,
        )
        if script_policies is None or icon_policies is None:
            if on_done is not None:
                on_done(False)
            return

        self._set_busy(True, "Importing bundle...")
        current_copy = _clone_actions(self._current_actions)
        signals = _TransferWorkerSignals()

        def _on_finished(
            task: object,
            ok: bool,
            updated_library: list[Action],
            err_title: str,
            err_msg: str,
            status_msg: str,
        ) -> None:
            if isinstance(task, _TransferWorkerTask):
                self._active_tasks.discard(task)
            if self._closing:
                if ok:
                    self._current_actions = _clone_actions(updated_library)
                    self.workspace_updated.emit(self.current_actions)
                if on_done is not None:
                    on_done(ok)
                return
            self._set_busy(False)
            if ok:
                self._current_actions = _clone_actions(updated_library)
                self._populate_export_list()
                self._refresh_import_collisions()
                self.workspace_updated.emit(self.current_actions)
                self.status_label.setText(status_msg)
            elif err_msg:
                self.show_error(err_title, err_msg)
            if on_done is not None:
                on_done(ok)

        signals.apply_finished.connect(_on_finished)

        def _work(task: _TransferWorkerTask) -> None:
            try:
                try:
                    deploy_result = self._deployer.deploy_bundle(
                        loaded,
                        script_policies=script_policies,
                        icon_policies=icon_policies,
                        selected_action_ids=effective_ids,
                    )
                except AssetDeployError as exc:
                    signals.apply_finished.emit(
                        task, False, [], "Asset Deployment Failed", str(exc), ""
                    )
                    return

                try:
                    merged_incoming = merge_actions(
                        deploy_result.actions, deploy_result.disabled_records
                    )
                    updated_library = _clone_actions(current_copy)
                    collisions_by_uid = {
                        c.incoming.unique_id: c for c in relevant_action_collisions
                    }
                    used_target_uids: set[str] = set()

                    for incoming in merged_incoming:
                        collision = collisions_by_uid.get(incoming.unique_id)
                        if collision is None:
                            updated_library.append(incoming)
                            continue

                        policy = action_policies.get(
                            incoming.unique_id, ConflictPolicy.OVERWRITE
                        )
                        if policy == ConflictPolicy.SKIP:
                            continue
                        if policy == ConflictPolicy.IMPORT_AS_COPY:
                            updated_library.append(
                                replace(incoming, unique_id=generate_unique_id())
                            )
                            continue

                        target_existing = collision.matched_by_id or collision.matched_by_name
                        if (
                            target_existing is not None
                            and target_existing.unique_id not in used_target_uids
                        ):
                            preserved_uid = target_existing.unique_id
                            used_target_uids.add(preserved_uid)
                            replaced_idx = next(
                                (
                                    idx
                                    for idx, existing in enumerate(updated_library)
                                    if existing.unique_id == preserved_uid
                                ),
                                -1,
                            )
                            replacement = replace(incoming, unique_id=preserved_uid)
                            if replaced_idx >= 0:
                                updated_library[replaced_idx] = replacement
                            else:
                                updated_library.append(replacement)
                        else:
                            updated_library.append(
                                replace(incoming, unique_id=generate_unique_id())
                            )

                    self._backup_service.save_workspace(updated_library)
                except ExternalModificationError as exc:
                    guidance = (
                        f"{exc} Reload the main workspace before importing so external "
                        "changes to uca.xml are not overwritten."
                    )
                    try:
                        deploy_result.rollback()
                    except AssetDeployError as rb_exc:
                        signals.apply_finished.emit(
                            task,
                            False,
                            [],
                            "External Modification Detected",
                            f"{guidance}\n\nRollback error: {rb_exc}",
                            "",
                        )
                        return
                    signals.apply_finished.emit(
                        task, False, [], "External Modification Detected", guidance, ""
                    )
                    return
                except (BackupError, UcaParseError, DisabledStoreError) as exc:
                    try:
                        deploy_result.rollback()
                    except AssetDeployError as rb_exc:
                        signals.apply_finished.emit(
                            task,
                            False,
                            [],
                            "Import Save Failed",
                            f"{exc}\n\nRollback error: {rb_exc}",
                            "",
                        )
                        return
                    signals.apply_finished.emit(
                        task, False, [], "Import Save Failed", str(exc), ""
                    )
                    return
                except BaseException as exc:
                    if isinstance(exc, Exception):
                        logger.exception("Unexpected error applying bundle import")
                    try:
                        deploy_result.rollback()
                    except AssetDeployError as rb_exc:
                        if isinstance(exc, Exception):
                            signals.apply_finished.emit(
                                task,
                                False,
                                [],
                                "Import Failed",
                                f"{exc}\n\nRollback error: {rb_exc}",
                                "",
                            )
                            return
                        raise
                    if isinstance(exc, Exception):
                        signals.apply_finished.emit(
                            task, False, [], "Import Failed", str(exc), ""
                        )
                        return
                    raise

                signals.apply_finished.emit(
                    task,
                    True,
                    updated_library,
                    "",
                    "",
                    f"Imported {len(merged_incoming)} action(s).",
                )
            except Exception as exc:
                logger.exception("Unexpected error applying bundle import")
                signals.apply_finished.emit(
                    task, False, [], "Import Failed", str(exc), ""
                )

        self._submit_task(_work, signals)

    def execute_import(self, *, selected_ids: set[str] | None = None) -> bool:
        result: list[bool] = []
        self._start_execute_import(selected_ids=selected_ids, on_done=result.append)
        self.wait_for_pending_tasks()
        return result[0] if result else False

    def _on_apply_import(self) -> None:
        self._start_execute_import()

    def resolve_action_conflicts(
        self,
        collisions: Sequence[ActionCollision],
    ) -> dict[str, ConflictPolicy] | None:
        policies: dict[str, ConflictPolicy] = {}
        apply_all_policy: ConflictPolicy | None = None
        options = [
            ("Overwrite existing (preserve unique-id / shortcuts)", ConflictPolicy.OVERWRITE.value),
            ("Import as new copy (generate fresh unique-id)", ConflictPolicy.IMPORT_AS_COPY.value),
            ("Skip incoming action", ConflictPolicy.SKIP.value),
        ]
        for collision in collisions:
            uid = collision.incoming.unique_id
            if apply_all_policy is not None:
                policies[uid] = apply_all_policy
                continue
            matched = collision.matched_by_id or collision.matched_by_name
            match_reason = "unique-id" if collision.matched_by_id is not None else "name"
            matched_name = matched.name if matched is not None else uid
            dlg = ConflictResolutionDialog(
                title="Action Conflict",
                summary=(
                    f"Incoming action '{collision.incoming.name}' conflicts by {match_reason} "
                    f"with existing action '{matched_name}'."
                ),
                options=options,
                parent=self,
            )
            if dlg.exec() != int(QDialog.DialogCode.Accepted):
                return None
            chosen = ConflictPolicy(dlg.selected_value)
            policies[uid] = chosen
            if dlg.apply_to_all:
                apply_all_policy = chosen
        return policies

    def resolve_asset_conflicts(
        self,
        script_collisions: Sequence[AssetCollision],
        icon_collisions: Sequence[AssetCollision],
    ) -> tuple[dict[str, AssetConflictPolicy] | None, dict[str, AssetConflictPolicy] | None]:
        script_policies = self._resolve_asset_group("Script Conflict", script_collisions)
        if script_policies is None:
            return None, None
        icon_policies = self._resolve_asset_group("Icon Conflict", icon_collisions)
        if icon_policies is None:
            return None, None
        return script_policies, icon_policies

    def _resolve_asset_group(
        self,
        title: str,
        collisions: Sequence[AssetCollision],
    ) -> dict[str, AssetConflictPolicy] | None:
        policies: dict[str, AssetConflictPolicy] = {}
        apply_all_policy: AssetConflictPolicy | None = None
        options = [
            ("Overwrite existing file", AssetConflictPolicy.OVERWRITE.value),
            ("Keep existing file", AssetConflictPolicy.KEEP_EXISTING.value),
            ("Rename incoming file", AssetConflictPolicy.RENAME.value),
        ]
        for collision in collisions:
            if apply_all_policy is not None:
                policies[collision.archive_path] = apply_all_policy
                continue
            dlg = ConflictResolutionDialog(
                title=title,
                summary=(
                    f"Target {collision.asset_kind} already exists with different contents:\n"
                    f"{collision.target_path}"
                ),
                options=options,
                parent=self,
            )
            if dlg.exec() != int(QDialog.DialogCode.Accepted):
                return None
            chosen = AssetConflictPolicy(dlg.selected_value)
            policies[collision.archive_path] = chosen
            if dlg.apply_to_all:
                apply_all_policy = chosen
        return policies

    def _choose_export_path(self) -> str:
        chosen, _ = QFileDialog.getSaveFileName(
            self,
            "Export Action Bundle",
            "thunar-actions.uca.tar.gz",
            "Thunar Action Bundles (*.uca.tar.gz)",
        )
        return chosen

    def _choose_import_path(self) -> str:
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Open Action Bundle",
            "",
            "Thunar Action Bundles (*.uca.tar.gz);;All Files (*)",
        )
        return chosen

    def confirm_executable_bundle_import(self, loaded_archive: LoadedArchive) -> bool:
        all_actions = [
            *loaded_archive.bundle.actions,
            *[rec.action for rec in loaded_archive.bundle.disabled_records],
        ]
        if not loaded_archive.script_entries and not all_actions:
            return True

        scripts_root = self._deployer.scripts_dir
        script_lines = [
            (
                f"{entry.rel_path} ({_format_byte_size(len(payload))})"
                f" -> {scripts_root / entry.rel_path}"
            )
            for entry in loaded_archive.script_entries
            for payload in [loaded_archive.script_payloads.get(entry.archive_path, b"")]
        ]
        command_lines = [
            f"{action.name or action.unique_id}: {action.command}"
            for action in all_actions
        ]
        dlg = ExecutableBundleWarningDialog(
            script_lines=script_lines,
            command_lines=command_lines,
            parent=self,
        )
        return dlg.exec() == int(QDialog.DialogCode.Accepted)

    def _is_internal_backup(self, path: Path) -> bool:
        resolved = path.resolve(strict=False)
        roots: list[Path] = [self._backup_service.local_backups_dir]
        if self._config.cloud_backup_dir is not None:
            roots.append(self._config.cloud_backup_dir)
        for root in roots:
            try:
                if resolved.is_relative_to(root.resolve(strict=False)):
                    return True
            except OSError:
                continue
        return False

    def confirm_full_restore(self, snapshot_path: Path) -> bool:
        reply = QMessageBox.question(
            self,
            "Restore Backup Snapshot",
            (
                f"Restore snapshot '{snapshot_path.name}'?\n"
                "This will replace your current workspace actions."
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def show_error(self, title: str, message: str) -> None:
        self.status_label.setText(f"Error: {message}")
        QMessageBox.critical(self, title, message)
