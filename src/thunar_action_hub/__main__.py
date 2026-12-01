import argparse
import os
import sys
import traceback
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType

from thunar_action_hub import __version__
from thunar_action_hub.config import get_xdg_data_home
from thunar_action_hub.core.auditor import DependencyAuditor
from thunar_action_hub.core.disabled_store import (
    DisabledActionStore,
    DisabledStoreError,
    merge_actions,
)
from thunar_action_hub.core.uca_parser import UcaParseError, UcaParser


def _get_crash_log_path() -> Path:
    return get_xdg_data_home() / "thunar-action-hub" / "tah_crash.log"


def _write_crash_log(formatted_tb: str) -> Path | None:
    log_path = _get_crash_log_path()
    timestamp = datetime.now(UTC).isoformat()
    entry = f"[{timestamp}] Unhandled exception:\n{formatted_tb}\n"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(entry)
    except OSError:
        return None
    return log_path


def _show_crash_dialog(
    exc_type: type[BaseException],
    exc_value: BaseException,
    formatted_tb: str,
    log_path: Path | None,
) -> None:
    if "PyQt6.QtWidgets" not in sys.modules:
        return
    from PyQt6.QtCore import QThread
    from PyQt6.QtWidgets import QApplication, QMessageBox

    app: object = QApplication.instance()
    if not isinstance(app, QApplication) or app.closingDown():
        return
    if QThread.currentThread() != app.thread():
        return

    log_note = f"\n\nCrash log saved to:\n{log_path}" if log_path is not None else ""
    box = QMessageBox()
    box.setIcon(QMessageBox.Icon.Critical)
    box.setWindowTitle("Thunar Action Hub - Unexpected Error")
    box.setText(
        f"An unexpected error occurred ({exc_type.__name__}): {exc_value}{log_note}"
    )
    box.setDetailedText(formatted_tb)
    box.exec()


def global_exception_hook(
    exc_type: type[BaseException],
    exc_value: BaseException,
    exc_tb: TracebackType | None,
) -> None:
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_tb)
        return

    formatted_tb = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    print(formatted_tb, end="", file=sys.stderr)
    log_path = _write_crash_log(formatted_tb)
    _show_crash_dialog(exc_type, exc_value, formatted_tb, log_path)


def _install_exception_hook() -> None:
    sys.excepthook = global_exception_hook


def run_check() -> int:
    parser = UcaParser()
    disabled_store = DisabledActionStore()
    try:
        enabled = parser.parse_file()
        disabled_records = disabled_store.load()
    except (UcaParseError, DisabledStoreError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    actions = merge_actions(enabled, disabled_records)
    auditor = DependencyAuditor()
    statuses = auditor.audit_actions(actions)

    print(
        f"Thunar Action Hub check: {len(actions)} total actions "
        f"({len(enabled)} enabled, {len(disabled_records)} disabled)"
    )

    issue_count = 0
    for action in actions:
        status = statuses[action.unique_id]
        if status.is_ok:
            continue
        state_tag = "enabled" if action.enabled else "disabled"
        label = action.name or action.unique_id
        for warning in status.parse_warnings:
            issue_count += 1
            print(f"  [parse_error] ({state_tag}) {label}: {warning}")
        for check in status.checks:
            if check.state in {"missing", "not_executable"}:
                issue_count += 1
                hint_suffix = f" -> {check.hint}" if check.hint else ""
                print(
                    f"  [{check.state}] ({state_tag}) {label}: "
                    f"{check.kind} '{check.target}'{hint_suffix}"
                )

    if issue_count > 0:
        print(f"Check failed with {issue_count} dependency/syntax issue(s).", file=sys.stderr)
        return 1

    print("All action dependencies and configurations look good.")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(
        prog="thunar-action-hub",
        description="Manage, audit, and sync Thunar custom actions (uca.xml).",
    )
    cli.add_argument(
        "--version",
        action="store_true",
        help="Print version and exit.",
    )
    cli.add_argument(
        "--check",
        action="store_true",
        help="Audit uca.xml, disabled_actions.json, and action dependencies headlessly.",
    )
    return cli


def launch_gui() -> int:
    if sys.platform.startswith("linux"):
        os.environ.setdefault("QT_QPA_PLATFORM", "xcb")
        os.environ.setdefault("QT_NO_XDG_DESKTOP_PORTAL", "1")

    from PyQt6.QtWidgets import QApplication

    from thunar_action_hub.ui.theme import configure_icon_theme, get_app_icon
    from thunar_action_hub.ui.views.main_window import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName("Thunar Action Hub")
    app.setApplicationDisplayName("Thunar Action Hub")
    configure_icon_theme()
    app.setWindowIcon(get_app_icon())
    window = MainWindow()
    window.show()
    return int(app.exec())


def main(argv: Sequence[str] | None = None) -> int:
    _install_exception_hook()
    args = build_arg_parser().parse_args(list(argv) if argv is not None else None)
    if args.version:
        print(f"thunar-action-hub {__version__}")
        return 0
    if args.check:
        return run_check()
    return launch_gui()


if __name__ == "__main__":
    raise SystemExit(main())
