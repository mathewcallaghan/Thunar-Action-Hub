import os
import subprocess
import sys
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication, QMessageBox

from thunar_action_hub import __version__
from thunar_action_hub.__main__ import global_exception_hook, launch_gui, main
from thunar_action_hub.core.disabled_store import DisabledActionStore
from thunar_action_hub.core.models import Action
from thunar_action_hub.core.uca_parser import UcaParser


def test_cli_version_runs_without_gui(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = main(["--version"])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert __version__ in captured.out


def test_cli_check_passes_and_fails_headlessly(
    xdg_config_home: Path,
    tmp_home: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "thunar_action_hub.core.uca_parser.get_system_uca_xml_candidates",
        list,
    )
    assert main(["--check"]) == 0
    assert "0 total actions" in capsys.readouterr().out

    script = tmp_home / "bin" / "ok.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    script.chmod(0o755)

    uca_path = xdg_config_home / "Thunar" / "uca.xml"
    uca_path.parent.mkdir(parents=True)
    uca_path.write_text(
        UcaParser().serialize(
            [
                Action(unique_id="1", name="Good", command=f"{script} %f"),
                Action(unique_id="2", name="Broken", command="no-such-binary-xyz %f"),
            ]
        ),
        encoding="utf-8",
    )
    assert main(["--check"]) == 1
    out_err = capsys.readouterr()
    assert "[missing]" in out_err.out
    assert "no-such-binary-xyz" in out_err.out

    uca_path.write_text(
        UcaParser().serialize([Action(unique_id="1", name="Good", command=f"{script} %f")]),
        encoding="utf-8",
    )
    assert main(["--check"]) == 0

    DisabledActionStore().save([])
    assert main(["--check"]) == 0

    uca_path.write_text("<broken", encoding="utf-8")
    assert main(["--check"]) == 1
    assert "ERROR:" in capsys.readouterr().err


def test_cli_subprocess_invocation_needs_no_display(
    tmp_home: Path,
    xdg_config_home: Path,
    xdg_data_home: Path,
) -> None:
    env = os.environ.copy()
    env.pop("DISPLAY", None)
    env.pop("WAYLAND_DISPLAY", None)
    env["HOME"] = str(tmp_home)
    env["XDG_CONFIG_HOME"] = str(xdg_config_home)
    env["XDG_DATA_HOME"] = str(xdg_data_home)
    env["PYTHONPATH"] = str(Path("src").resolve())

    ver = subprocess.run(
        [sys.executable, "-m", "thunar_action_hub", "--version"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ver.returncode == 0
    assert __version__ in ver.stdout

    chk = subprocess.run(
        [sys.executable, "-m", "thunar_action_hub", "--check"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert chk.returncode == 0


def test_global_exception_hook_logs_crash_and_shows_dialog(
    qapp: QApplication,
    xdg_data_home: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    kb_calls: list[type[BaseException]] = []
    monkeypatch.setattr(sys, "__excepthook__", lambda t, _v, _tb: kb_calls.append(t))
    global_exception_hook(KeyboardInterrupt, KeyboardInterrupt(), None)
    assert kb_calls == [KeyboardInterrupt]

    crash_log = xdg_data_home / "thunar-action-hub" / "tah_crash.log"
    assert not crash_log.exists()

    dialogs: list[tuple[QMessageBox.Icon, str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "exec",
        lambda self_box: dialogs.append(
            (self_box.icon(), self_box.text(), self_box.detailedText())
        )
        or int(QMessageBox.StandardButton.Ok),
    )

    try:
        raise RuntimeError("boom")
    except RuntimeError as exc:
        global_exception_hook(type(exc), exc, exc.__traceback__)

    assert crash_log.is_file()
    log_content = crash_log.read_text(encoding="utf-8")
    assert "RuntimeError: boom" in log_content
    assert log_content.startswith("[20")
    assert "RuntimeError: boom" in capsys.readouterr().err

    assert len(dialogs) == 1
    icon, text, detailed = dialogs[0]
    assert icon == QMessageBox.Icon.Critical
    assert "boom" in text
    assert str(crash_log) in text
    assert "RuntimeError: boom" in detailed

    monkeypatch.setattr(
        Path,
        "mkdir",
        lambda *_a, **_kw: (_ for _ in ()).throw(OSError("read-only")),
    )
    global_exception_hook(ValueError, ValueError("disk ro"), None)
    assert len(dialogs) == 2
    assert "ValueError: disk ro" in dialogs[1][2]

    import threading

    worker_exc = RuntimeError("worker crash")
    thread = threading.Thread(
        target=lambda: global_exception_hook(RuntimeError, worker_exc, None)
    )
    thread.start()
    thread.join(timeout=2.0)
    assert len(dialogs) == 2


def test_launch_gui_configures_linux_env_and_display_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, object]] = []

    class _FakeApp:
        def __init__(self, argv: list[str]) -> None:
            calls.append(("init", list(argv)))

        def setApplicationName(self, name: str) -> None:
            calls.append(("app_name", name))

        def setApplicationDisplayName(self, name: str) -> None:
            calls.append(("display_name", name))

        def setDesktopFileName(self, name: str) -> None:
            raise AssertionError(f"Unexpected setDesktopFileName({name!r})")

        def setWindowIcon(self, _icon: object) -> None:
            calls.append(("icon", True))

        def exec(self) -> int:
            calls.append(("exec", 0))
            return 0

    class _FakeWindow:
        def show(self) -> None:
            calls.append(("show", True))

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    monkeypatch.delenv("QT_NO_XDG_DESKTOP_PORTAL", raising=False)
    monkeypatch.setattr("PyQt6.QtWidgets.QApplication", _FakeApp)
    monkeypatch.setattr("thunar_action_hub.ui.theme.configure_icon_theme", lambda: "hicolor")
    monkeypatch.setattr("thunar_action_hub.ui.theme.get_app_icon", lambda: object())
    monkeypatch.setattr("thunar_action_hub.ui.views.main_window.MainWindow", _FakeWindow)

    assert launch_gui() == 0
    assert os.environ["QT_QPA_PLATFORM"] == "xcb"
    assert os.environ["QT_NO_XDG_DESKTOP_PORTAL"] == "1"
    assert ("app_name", "Thunar Action Hub") in calls
    assert ("display_name", "Thunar Action Hub") in calls
    assert ("show", True) in calls
