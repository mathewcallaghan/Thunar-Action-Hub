import shutil
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication

from thunar_action_hub.ui.views.editor_tabs.command_script_tab import CommandScriptTab
from thunar_action_hub.ui.views.editor_tabs.script_editor_widget import ScriptEditorWidget


def test_script_editor_execution_options_ui_and_dependencies(qapp: QApplication) -> None:
    assert qapp is not None
    widget = ScriptEditorWidget()

    assert widget.execution_options() == (False, False, False)
    assert not widget.pause_terminal_cb.isEnabled()
    assert "text output" in widget.run_in_terminal_cb.toolTip()
    assert "closing automatically" in widget.pause_terminal_cb.toolTip()
    assert "pkexec" in widget.require_admin_cb.toolTip()

    widget.run_in_terminal_cb.setChecked(True)
    assert widget.pause_terminal_cb.isEnabled()
    widget.pause_terminal_cb.setChecked(True)
    widget.require_admin_cb.setChecked(True)
    assert widget.execution_options() == (True, True, True)

    widget.run_in_terminal_cb.setChecked(False)
    assert not widget.pause_terminal_cb.isEnabled()
    assert not widget.pause_terminal_cb.isChecked()
    assert widget.execution_options() == (False, False, True)

    widget.set_execution_options(
        run_in_terminal=False,
        pause_after_finish=True,
        require_admin=False,
    )
    assert widget.execution_options() == (False, False, False)
    assert not widget.pause_terminal_cb.isEnabled()


def test_format_managed_command_all_execution_combinations(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qapp is not None
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: "/usr/bin/exo-open" if name == "exo-open" else None,
    )
    tab = CommandScriptTab(scripts_dir=tmp_path)
    tab.set_managed_mode(True)
    tab.script_editor.filename_edit.setText("appimage_info.sh")
    tab.script_editor.params_edit.setText("%f")

    base = f"{tmp_path / 'appimage_info.sh'} %f"

    tab.script_editor.set_execution_options(
        run_in_terminal=False,
        pause_after_finish=False,
        require_admin=False,
    )
    assert tab.format_managed_command() == base

    tab.script_editor.set_execution_options(
        run_in_terminal=False,
        pause_after_finish=False,
        require_admin=True,
    )
    assert tab.format_managed_command() == f"pkexec {base}"

    tab.script_editor.set_execution_options(
        run_in_terminal=True,
        pause_after_finish=False,
        require_admin=False,
    )
    formatted_term = tab.format_managed_command()
    assert formatted_term == f"exo-open --launch TerminalEmulator {base}"
    assert " -e " not in formatted_term

    tab.script_editor.set_execution_options(
        run_in_terminal=True,
        pause_after_finish=False,
        require_admin=True,
    )
    formatted_term_admin = tab.format_managed_command()
    assert formatted_term_admin == f"exo-open --launch TerminalEmulator pkexec {base}"
    assert " -e " not in formatted_term_admin

    tab.script_editor.set_execution_options(
        run_in_terminal=True,
        pause_after_finish=True,
        require_admin=False,
    )
    assert tab.format_managed_command() == (
        f"exo-open --launch TerminalEmulator bash -c '{base}; "
        'echo; read -n 1 -s -r -p "Press any key to close..."\''
    )

    tab.script_editor.set_execution_options(
        run_in_terminal=True,
        pause_after_finish=True,
        require_admin=True,
    )
    assert tab.format_managed_command() == (
        f"exo-open --launch TerminalEmulator bash -c 'pkexec {base}; "
        'echo; read -n 1 -s -r -p "Press any key to close..."\''
    )


def test_set_command_unwraps_exo_open_xfce4_terminal_and_pkexec(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    assert qapp is not None
    script_file = tmp_path / "sys_clean.sh"
    script_file.write_text("#!/bin/sh\necho cleaning\n", encoding="utf-8")

    tab = CommandScriptTab(scripts_dir=tmp_path)

    exo_pause_admin = (
        "exo-open --launch TerminalEmulator bash -c "
        f"'pkexec {script_file.as_posix()} %F; "
        'echo; read -n 1 -s -r -p "Press any key to close..."\''
    )
    tab.set_command(exo_pause_admin)
    assert tab.is_managed_mode() is True
    assert tab.script_editor.relative_script_name() == "sys_clean.sh"
    assert tab.script_editor.command_params() == "%F"
    assert tab.script_editor.execution_options() == (True, True, True)

    exo_only = f"exo-open --launch TerminalEmulator {script_file.as_posix()} %f"
    tab.set_command(exo_only)
    assert tab.is_managed_mode() is True
    assert tab.script_editor.command_params() == "%f"
    assert tab.script_editor.execution_options() == (True, False, False)

    legacy_e = (
        'xfce4-terminal -e "bash -c \'pkexec '
        f"{script_file.as_posix()} %F; echo; "
        'read -n 1 -s -r -p \\"Press any key...\\"\'"'
    )
    tab.set_command(legacy_e)
    assert tab.is_managed_mode() is True
    assert tab.script_editor.execution_options() == (True, True, True)

    legacy_x = f"xfce4-terminal -x pkexec {script_file.as_posix()} %F"
    tab.set_command(legacy_x)
    assert tab.is_managed_mode() is True
    assert tab.script_editor.execution_options() == (True, False, True)

    pkexec_only = f"pkexec {script_file.as_posix()} %F"
    tab.set_command(pkexec_only)
    assert tab.is_managed_mode() is True
    assert tab.script_editor.execution_options() == (False, False, True)

    legacy_quoted = f'xfce4-terminal -e "pkexec {script_file.as_posix()} %F"'
    tab.set_command(legacy_quoted)
    assert tab.is_managed_mode() is True
    assert tab.script_editor.command_params() == "%F"
    assert tab.script_editor.execution_options() == (True, False, True)

    for terminal_cmd in (
        f"x-terminal-emulator -e {script_file.as_posix()} %F",
        f"gnome-terminal -- pkexec {script_file.as_posix()} %F",
        f"konsole -e {script_file.as_posix()} %F",
        f"alacritty -e {script_file.as_posix()} %F",
        f"kitty -e {script_file.as_posix()} %F",
        f"foot -e {script_file.as_posix()} %F",
    ):
        tab.set_command(terminal_cmd)
        assert tab.is_managed_mode() is True
        assert tab.script_editor.relative_script_name() == "sys_clean.sh"
        assert tab.script_editor.command_params() == "%F"
        expected_admin = "pkexec " in terminal_cmd
        assert tab.script_editor.execution_options() == (True, False, expected_admin)

    ext_pause = (
        "x-terminal-emulator -e bash -c "
        '\'pkexec ffmpeg -i %f out.mp4; echo; read -n 1 -s -r -p "Press any key to close..."\''
    )
    tab.set_command(ext_pause)
    assert tab.is_managed_mode() is False
    assert tab.command_edit.text() == ext_pause
    assert tab.script_editor.execution_options() == (True, True, True)


@pytest.mark.parametrize(
    ("terminal_bin", "expected_prefix"),
    [
        ("exo-open", "exo-open --launch TerminalEmulator"),
        ("x-terminal-emulator", "x-terminal-emulator -e"),
        ("gnome-terminal", "gnome-terminal --"),
        ("konsole", "konsole -e"),
        ("xfce4-terminal", "xfce4-terminal -e"),
        ("alacritty", "alacritty -e"),
        ("kitty", "kitty -e"),
        ("foot", "foot -e"),
    ],
)
@pytest.mark.parametrize(
    ("run_in_terminal", "pause_after_finish", "require_admin"),
    [
        (False, False, False),
        (True, False, False),
        (True, True, False),
        (False, False, True),
        (True, True, True),
    ],
)
def test_cross_desktop_command_round_trip_combinations(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    terminal_bin: str,
    expected_prefix: str,
    run_in_terminal: bool,
    pause_after_finish: bool,
    require_admin: bool,
) -> None:
    assert qapp is not None
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name == terminal_bin else None,
    )
    script_file = tmp_path / "sys_task.sh"
    script_file.write_text("#!/bin/sh\necho task\n", encoding="utf-8")

    tab = CommandScriptTab(scripts_dir=tmp_path)
    tab.set_managed_mode(True)
    tab.script_editor.filename_edit.setText("sys_task.sh")
    tab.script_editor.params_edit.setText("%F")
    tab.script_editor.set_execution_options(
        run_in_terminal=run_in_terminal,
        pause_after_finish=pause_after_finish,
        require_admin=require_admin,
    )

    formatted = tab.format_managed_command()
    if run_in_terminal:
        assert formatted.startswith(expected_prefix)

    reloaded = CommandScriptTab(scripts_dir=tmp_path)
    reloaded.set_command(formatted)
    assert reloaded.is_managed_mode() is True
    assert reloaded.script_editor.relative_script_name() == "sys_task.sh"
    assert reloaded.script_editor.command_params() == "%F"
    assert reloaded.script_editor.execution_options() == (
        run_in_terminal,
        pause_after_finish,
        require_admin,
    )
    assert reloaded.format_managed_command() == formatted


def test_execution_options_round_trip_with_spaces_quotes_and_duplicate_mode(
    qapp: QApplication,
    tmp_path: Path,
    tmp_home: Path,
) -> None:
    assert qapp is not None
    spaced_scripts = tmp_home / "my scripts"
    spaced_scripts.mkdir(parents=True)
    (spaced_scripts / "run tool.sh").write_text("#!/bin/sh\necho spaced\n", encoding="utf-8")

    tab = CommandScriptTab(scripts_dir=spaced_scripts)
    tab.set_managed_mode(True)
    tab.script_editor.filename_edit.setText("run tool.sh")
    tab.script_editor.params_edit.setText("'Hello World' %F")
    tab.script_editor.set_execution_options(
        run_in_terminal=True,
        pause_after_finish=True,
        require_admin=True,
    )
    formatted = tab.format_managed_command()

    reload_tab = CommandScriptTab(scripts_dir=spaced_scripts)
    reload_tab.set_command(formatted)
    assert reload_tab.is_managed_mode() is True
    assert reload_tab.script_editor.relative_script_name() == "run tool.sh"
    assert reload_tab.script_editor.command_params() == "'Hello World' %F"
    assert reload_tab.script_editor.execution_options() == (True, True, True)

    dup_tab = CommandScriptTab(scripts_dir=spaced_scripts)
    dup_tab.set_command(formatted, suggested_name="Run Tool Copy", duplicate_mode=True)
    assert dup_tab.is_managed_mode() is True
    assert dup_tab.script_editor.relative_script_name() == "run_tool_copy.sh"
    assert dup_tab.script_editor.execution_options() == (True, True, True)

    ext_scripts = tmp_path / "ext&scripts"
    ext_scripts.mkdir(parents=True)
    (ext_scripts / "run;1.sh").write_text("#!/bin/sh\necho ext\n", encoding="utf-8")
    ext_tab = CommandScriptTab(scripts_dir=ext_scripts)
    ext_tab.set_managed_mode(True)
    ext_tab.script_editor.filename_edit.setText("run;1.sh")
    ext_tab.script_editor.params_edit.setText("%f")
    ext_tab.script_editor.set_execution_options(
        run_in_terminal=True,
        pause_after_finish=True,
        require_admin=False,
    )
    ext_formatted = ext_tab.format_managed_command()

    ext_reload = CommandScriptTab(scripts_dir=ext_scripts)
    ext_reload.set_command(ext_formatted)
    assert ext_reload.is_managed_mode() is True
    assert ext_reload.script_editor.relative_script_name() == "run;1.sh"
    assert ext_reload.script_editor.execution_options() == (True, True, False)
