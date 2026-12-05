import shutil
from pathlib import Path

import pytest

from thunar_action_hub.utils.desktop_launcher import (
    build_terminal_command,
    get_terminal_launcher,
    migrate_legacy_command,
)


def test_get_terminal_launcher_prefers_exo_open_then_x_terminal_emulator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in {"exo-open", "x-terminal-emulator"} else None,
    )
    assert get_terminal_launcher() == ["exo-open", "--launch", "TerminalEmulator"]

    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: "/usr/bin/x-terminal-emulator" if name == "x-terminal-emulator" else None,
    )
    assert get_terminal_launcher() == ["x-terminal-emulator"]


@pytest.mark.parametrize(
    ("binary", "expected"),
    [
        ("gnome-terminal", ["gnome-terminal", "--"]),
        ("konsole", ["konsole", "-e"]),
        ("xfce4-terminal", ["xfce4-terminal", "-e"]),
        ("alacritty", ["alacritty", "-e"]),
        ("kitty", ["kitty", "-e"]),
        ("foot", ["foot", "-e"]),
    ],
)
def test_get_terminal_launcher_probes_popular_terminals_in_order(
    monkeypatch: pytest.MonkeyPatch,
    binary: str,
    expected: list[str],
) -> None:
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name == binary else None,
    )
    assert get_terminal_launcher() == expected


def test_get_terminal_launcher_respects_priority_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in {"konsole", "foot"} else None,
    )
    assert get_terminal_launcher() == ["konsole", "-e"]

    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert get_terminal_launcher() == ["x-terminal-emulator"]


def test_build_terminal_command_exo_open_and_generic_with_pause_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: "/usr/bin/exo-open" if name == "exo-open" else None,
    )
    assert build_terminal_command("echo hi %f") == "exo-open --launch TerminalEmulator echo hi %f"
    assert build_terminal_command("echo hi %f", pause_after_finish=True) == (
        "exo-open --launch TerminalEmulator bash -c "
        '\'echo hi %f; echo; read -n 1 -s -r -p "Press any key to close..."\''
    )

    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: "/usr/bin/x-terminal-emulator" if name == "x-terminal-emulator" else None,
    )
    assert build_terminal_command("echo hi %f") == "x-terminal-emulator -e echo hi %f"
    assert build_terminal_command("echo hi %f", pause_after_finish=True) == (
        "x-terminal-emulator -e bash -c "
        '\'echo hi %f; echo; read -n 1 -s -r -p "Press any key to close..."\''
    )


def test_build_terminal_command_handles_preflagged_launchers_quotes_and_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: "/usr/bin/gnome-terminal" if name == "gnome-terminal" else None,
    )
    assert build_terminal_command("ls %F") == "gnome-terminal -- ls %F"
    assert build_terminal_command("echo 'a b'", pause_after_finish=True) == (
        "gnome-terminal -- bash -c "
        "'echo '\\''a b'\\''; echo; read -n 1 -s -r -p \"Press any key to close...\"'"
    )

    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: "/usr/bin/konsole" if name == "konsole" else None,
    )
    assert build_terminal_command("   ") == "konsole -e"
    assert build_terminal_command("   ", pause_after_finish=True) == (
        'konsole -e bash -c \'echo; read -n 1 -s -r -p "Press any key to close..."\''
    )


def test_migrate_legacy_command_converts_exo_open_and_xfce4_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: "/usr/bin/x-terminal-emulator" if name == "x-terminal-emulator" else None,
    )

    assert migrate_legacy_command("exo-open %f") == "xdg-open %f"
    assert migrate_legacy_command("exo-open --launch FileManager %f") == "xdg-open %f"
    assert migrate_legacy_command("exo-open --launch WebBrowser %u") == "xdg-open %u"
    assert (
        migrate_legacy_command("exo-open --launch TerminalEmulator")
        == "x-terminal-emulator"
    )
    assert (
        migrate_legacy_command(
            "exo-open --working-directory %f --launch TerminalEmulator"
        )
        == "sh -c 'cd \"$1\" && x-terminal-emulator' _ %f"
    )
    assert (
        migrate_legacy_command(
            "exo-open --launch TerminalEmulator bash -c "
            '\'pkexec /usr/local/bin/clean.sh %F; echo; read -n 1 -s -r -p "Press..."\''
        )
        == "x-terminal-emulator -e bash -c "
        '\'pkexec /usr/local/bin/clean.sh %F; '
        'echo; read -n 1 -s -r -p "Press any key to close..."\''
    )

    assert (
        migrate_legacy_command('xfce4-terminal -e "htop"')
        == "x-terminal-emulator -e htop"
    )
    assert (
        migrate_legacy_command('xfce4-terminal --hold -e "ls -la %f"')
        == "x-terminal-emulator -e bash -c "
        '\'ls -la %f; echo; read -n 1 -s -r -p "Press any key to close..."\''
    )
    assert (
        migrate_legacy_command("xfce4-terminal -x pkexec /usr/bin/apt update")
        == "x-terminal-emulator -e pkexec /usr/bin/apt update"
    )
    assert migrate_legacy_command("xfce4-terminal") == "x-terminal-emulator"

    spaced_script = tmp_path / "my script.sh"
    spaced_script.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    assert (
        migrate_legacy_command(f"xfce4-terminal -e '{spaced_script}'")
        == f"x-terminal-emulator -e '{spaced_script}'"
    )

    assert migrate_legacy_command("ffmpeg -i %f out.mp4") == "ffmpeg -i %f out.mp4"
    assert migrate_legacy_command("   ") == "   "
