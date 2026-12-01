from pathlib import Path

import pytest

from thunar_action_hub.core.auditor import DependencyAuditor
from thunar_action_hub.core.models import Action


def _action(cmd: str, uid: str = "1-1") -> Action:
    return Action(unique_id=uid, name="Test", command=cmd)


def test_auditor_resolves_system_binaries_and_missing_hints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_which(name: str) -> str | None:
        if name in {"convert", "ffmpeg"}:
            return f"/usr/bin/{name}"
        return None

    monkeypatch.setattr("thunar_action_hub.core.auditor.shutil.which", fake_which)
    auditor = DependencyAuditor()

    ok_res = auditor.audit_action(_action("ffmpeg -i %f %n.mp3"))
    assert ok_res.is_ok
    assert ok_res.checks[0].kind == "binary"
    assert ok_res.checks[0].resolved_path == "/usr/bin/ffmpeg"

    magick_res = auditor.audit_action(_action("magick %f %n.png"))
    assert magick_res.overall_state == "missing"
    assert "ImageMagick" in magick_res.checks[0].hint
    assert "'convert' is available" in magick_res.checks[0].hint

    missing_res = auditor.audit_action(_action("definitely-missing-tool %f"))
    assert missing_res.overall_state == "missing"
    assert "definitely-missing-tool" in missing_res.checks[0].hint


def test_auditor_unwraps_shells_wrappers_chains_builtins_and_placeholders(
    monkeypatch: pytest.MonkeyPatch,
    tmp_home: Path,
) -> None:
    script = tmp_home / "bin" / "post.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    script.chmod(0o755)

    present = {"ffmpeg", "gparted", "exo-open"}
    monkeypatch.setattr(
        "thunar_action_hub.core.auditor.shutil.which",
        lambda name: f"/usr/bin/{name}" if name in present else None,
    )

    auditor = DependencyAuditor()
    chained = _action(
        'bash -lc "FOO=1 cd %d && ffmpeg -i %f out_%03d.png 2>/dev/null '
        '| ~/bin/post.sh && printf \'%s\' %n; date +%c"'
    )
    res = auditor.audit_action(chained)
    targets = {c.target: c for c in res.checks}
    assert targets["ffmpeg"].state == "ok"
    assert targets["~/bin/post.sh"].state == "ok"
    assert targets["~/bin/post.sh"].kind == "script"
    assert targets["date"].state == "missing"
    assert "cd" not in targets
    assert "printf" not in targets
    assert "%s" not in targets
    assert "%c" not in targets

    env_pkexec = _action("env -u DISPLAY LANG=C pkexec --user root gparted %f")
    env_res = auditor.audit_action(env_pkexec)
    assert [c.target for c in env_res.checks] == ["gparted"]
    assert env_res.is_ok

    exo_res = auditor.audit_action(
        _action("exo-open --working-directory %f --launch TerminalEmulator")
    )
    assert [c.target for c in exo_res.checks] == ["exo-open"]
    assert exo_res.is_ok


def test_auditor_local_script_permissions_and_home_discovery(
    monkeypatch: pytest.MonkeyPatch,
    tmp_home: Path,
) -> None:
    monkeypatch.setattr("thunar_action_hub.core.auditor.shutil.which", lambda _name: None)
    monkeypatch.setattr(
        "thunar_action_hub.core.auditor.os.access",
        lambda p, _m: Path(p).stat().st_mode & 0o111 != 0,
    )

    local_bin = tmp_home / ".local" / "bin"
    local_bin.mkdir(parents=True)
    non_exec = local_bin / "helper.sh"
    non_exec.write_text("#!/bin/sh\n", encoding="utf-8")
    non_exec.chmod(0o644)

    auditor = DependencyAuditor()

    missing_script = auditor.audit_action(_action("$HOME/bin/nope.sh %f"))
    assert missing_script.overall_state == "missing"
    assert missing_script.checks[0].kind == "script"

    warn_explicit = auditor.audit_action(_action("~/.local/bin/helper.sh %f"))
    assert warn_explicit.overall_state == "not_executable"
    assert warn_explicit.checks[0].kind == "script"
    assert warn_explicit.checks[0].resolved_path == str(non_exec)

    warn_bare = auditor.audit_action(_action("helper.sh %f"))
    assert warn_bare.overall_state == "not_executable"
    assert warn_bare.checks[0].kind == "script"

    non_exec.chmod(0o755)
    ok_explicit = auditor.audit_action(_action("~/.local/bin/helper.sh %f"))
    assert ok_explicit.is_ok
    assert ok_explicit.resolved_scripts == [str(non_exec)]


def test_auditor_handles_syntax_errors_empty_commands_and_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("thunar_action_hub.core.auditor.shutil.which", lambda _name: None)
    auditor = DependencyAuditor()

    bad_top = _action('ffmpeg -i "unclosed', uid="1")
    bad_nested = _action('bash -c "echo \'unclosed"', uid="2")
    empty_cmd = _action("   ", uid="3")
    placeholder_only = _action("%f %F", uid="4")
    builtin_only = _action("cd %d && echo ok", uid="5")
    redir_cmd = _action("echo hi > out.txt && env -u X", uid="6")
    wrappers = _action("pkexec --user root && bash -c && bash -- && bash script.sh", uid="7")
    sys_abs = _action("/nonexistent/bin/tool %f && /nonexistent/bin/tool %f", uid="8")
    percent_cmd = _action("date +%%Y", uid="9")

    batch = auditor.audit_actions(
        [
            bad_top,
            bad_nested,
            empty_cmd,
            placeholder_only,
            builtin_only,
            redir_cmd,
            wrappers,
            sys_abs,
            percent_cmd,
        ]
    )
    assert batch["1"].overall_state == "parse_error"
    assert len(batch["1"].parse_warnings) == 1
    assert batch["2"].overall_state == "parse_error"
    assert batch["3"].is_ok
    assert batch["4"].is_ok
    assert batch["5"].is_ok
    assert batch["6"].checks[0].target == "env"
    assert {c.target for c in batch["7"].checks} == {"pkexec", "bash", "script.sh"}
    assert len(batch["8"].checks) == 1
    assert batch["8"].checks[0].kind == "binary"
    assert batch["8"].checks[0].state == "missing"
    assert batch["9"].checks[0].target == "date"


def test_auditor_handles_shell_control_flow_keywords(
    monkeypatch: pytest.MonkeyPatch,
    tmp_home: Path,
) -> None:
    present = {"exo-open", "magick"}
    monkeypatch.setattr(
        "thunar_action_hub.core.auditor.shutil.which",
        lambda name: f"/usr/bin/{name}" if name in present else None,
    )
    loop_script = tmp_home / "bin" / "loop.sh"
    loop_script.parent.mkdir(parents=True)
    loop_script.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    loop_script.chmod(0o755)

    auditor = DependencyAuditor()

    for_loop = _action('for f in %F; do magick "$f" "${f%.heic}.jpg"; done')
    for_res = auditor.audit_action(for_loop)
    assert [c.target for c in for_res.checks] == ["magick"]
    assert for_res.is_ok

    if_chain = _action(
        "if [ -d %f ]; then exo-open --launch TerminalEmulator; "
        "elif test -f %f; then ~/bin/loop.sh %f; "
        "else missing-term; fi"
    )
    if_res = auditor.audit_action(if_chain)
    targets = {c.target: c for c in if_res.checks}
    assert set(targets) == {"exo-open", "~/bin/loop.sh", "missing-term"}
    assert targets["exo-open"].state == "ok"
    assert targets["~/bin/loop.sh"].state == "ok"
    assert targets["missing-term"].state == "missing"

    while_block = _action("{ while IFS= read -r line; do time magick %f; done; }")
    while_res = auditor.audit_action(while_block)
    assert [c.target for c in while_res.checks] == ["magick"]
    assert while_res.is_ok


def test_auditor_resolves_script_positional_arguments_under_interpreters(
    monkeypatch: pytest.MonkeyPatch,
    tmp_home: Path,
) -> None:
    present = {"bash", "python3"}
    monkeypatch.setattr(
        "thunar_action_hub.core.auditor.shutil.which",
        lambda name: f"/usr/bin/{name}" if name in present else None,
    )
    bin_dir = tmp_home / "bin"
    local_bin = tmp_home / ".local" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    local_bin.mkdir(parents=True, exist_ok=True)

    spec = bin_dir / "spectrogram"
    spec.write_text("#!/bin/sh\necho spec\n", encoding="utf-8")
    spec.chmod(0o755)

    py_tool = local_bin / "tool.py"
    py_tool.write_text("#!/usr/bin/env python3\nprint('ok')\n", encoding="utf-8")
    py_tool.chmod(0o755)

    auditor = DependencyAuditor()

    sh_action = _action("bash ~/bin/spectrogram %F", uid="sh-1")
    sh_res = auditor.audit_action(sh_action)
    assert str(spec) in sh_res.resolved_scripts
    targets = {c.target: c.state for c in sh_res.checks}
    assert targets.get("bash") == "ok"
    assert targets.get("~/bin/spectrogram") == "ok"

    py_action = _action("python3 -u ~/.local/bin/tool.py %f", uid="py-1")
    py_res = auditor.audit_action(py_action)
    assert str(py_tool) in py_res.resolved_scripts
    py_targets = {c.target: c.state for c in py_res.checks}
    assert py_targets.get("python3") == "ok"
    assert py_targets.get("~/.local/bin/tool.py") == "ok"


def test_auditor_unwraps_extended_shell_wrappers_and_flatpak_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    present = {"ffmpeg", "convert", "flatpak", "notify-send"}
    which_calls: list[str] = []

    def fake_which(name: str) -> str | None:
        which_calls.append(name)
        return f"/usr/bin/{name}" if name in present else None

    monkeypatch.setattr("thunar_action_hub.core.auditor.shutil.which", fake_which)
    auditor = DependencyAuditor()

    wrapped = _action(
        "sudo -u root FOO=1 nice -n 10 ionice -c 2 -n 0 nohup time -p ffmpeg -i %f out.mp4"
    )
    res_wrapped = auditor.audit_action(wrapped)
    assert [c.target for c in res_wrapped.checks] == ["ffmpeg"]
    assert res_wrapped.is_ok

    xargs_cmd = _action("nohup xargs -0 -P 4 -I {} convert {} {}.png")
    res_xargs = auditor.audit_action(xargs_cmd)
    assert [c.target for c in res_xargs.checks] == ["convert"]
    assert res_xargs.is_ok

    flatpak_cmd = _action(
        "flatpak --user run --branch=stable --filesystem=home --socket wayland org.gimp.GIMP %F"
    )
    res_flatpak = auditor.audit_action(flatpak_cmd)
    assert [c.target for c in res_flatpak.checks] == ["flatpak"]
    assert res_flatpak.is_ok
    assert "org.gimp.GIMP" not in which_calls

    flatpak_only = _action("flatpak list")
    assert [c.target for c in auditor.audit_action(flatpak_only).checks] == ["flatpak"]

    time_only = _action("time -p")
    assert [c.target for c in auditor.audit_action(time_only).checks] == ["time"]


def test_auditor_marks_dynamic_tokens_and_inline_functions_as_unverified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "thunar_action_hub.core.auditor.shutil.which",
        lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None,
    )
    auditor = DependencyAuditor()

    for cmd in (
        "$EDITOR %f",
        "${MY_VIEWER:-xdg-open} %f",
        "$(which ffmpeg) -i %f out.mp4",
        "`which ffmpeg` %f",
        "~/bin/$DYNAMIC_SCRIPT %f",
    ):
        res = auditor.audit_action(_action(cmd))
        assert res.overall_state == "unverified"
        assert not res.missing_items
        assert len(res.unverified_items) == 1

    fn_res = auditor.audit_action(
        _action('my_helper() { ffmpeg -i "$1" out.mp4; }; my_helper %f')
    )
    states = {c.target: c.state for c in fn_res.checks}
    assert states["ffmpeg"] == "ok"
    assert states["my_fn" if "my_fn" in states else "my_helper"] == "unverified"
    assert fn_res.overall_state == "unverified"

    fn_kw_res = auditor.audit_action(
        _action("function run_step { missing_bin %f; }; run_step %f")
    )
    kw_states = {c.target: c.state for c in fn_kw_res.checks}
    assert kw_states["missing_bin"] == "missing"
    assert kw_states["run_step"] == "unverified"


def test_auditor_ignores_destination_directories_and_file_commands(
    monkeypatch: pytest.MonkeyPatch,
    tmp_home: Path,
) -> None:
    present = {"ln", "cp", "cat", "myviewer"}
    monkeypatch.setattr(
        "thunar_action_hub.core.auditor.shutil.which",
        lambda name: f"/usr/bin/{name}" if name in present else None,
    )

    bin_dir = tmp_home / "bin"
    pictures_dir = tmp_home / "Pictures"
    bin_dir.mkdir(parents=True)
    pictures_dir.mkdir(parents=True)
    readme = bin_dir / "readme.txt"
    readme.write_text("notes\n", encoding="utf-8")
    readme.chmod(0o644)

    auditor = DependencyAuditor()

    ln_res = auditor.audit_action(_action("ln -s %f ~/bin/"))
    assert ln_res.is_ok
    assert not ln_res.non_executable_items
    assert [c.target for c in ln_res.checks] == ["ln"]

    cp_res = auditor.audit_action(_action("cp %f ~/Pictures/"))
    assert cp_res.is_ok
    assert not cp_res.non_executable_items
    assert [c.target for c in cp_res.checks] == ["cp"]

    cp_missing_dir_res = auditor.audit_action(_action("cp %f ~/NonExistentDir/"))
    assert cp_missing_dir_res.is_ok
    assert [c.target for c in cp_missing_dir_res.checks] == ["cp"]

    cat_res = auditor.audit_action(_action("cat ~/bin/readme.txt"))
    assert cat_res.is_ok
    assert not cat_res.non_executable_items

    viewer_res = auditor.audit_action(_action("myviewer ~/Pictures/"))
    assert viewer_res.is_ok
    assert not viewer_res.non_executable_items
    assert [c.target for c in viewer_res.checks] == ["myviewer"]


def test_auditor_handles_extensionless_scripts_and_shebangs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_home: Path,
) -> None:
    present = {"bash", "myviewer"}
    monkeypatch.setattr(
        "thunar_action_hub.core.auditor.shutil.which",
        lambda name: f"/usr/bin/{name}" if name in present else None,
    )
    monkeypatch.setattr(
        "thunar_action_hub.core.auditor.os.access",
        lambda p, _m: Path(p).stat().st_mode & 0o111 != 0,
    )

    bin_dir = tmp_home / "bin"
    docs_dir = tmp_home / "Documents"
    bin_dir.mkdir(parents=True)
    docs_dir.mkdir(parents=True)

    watermark = bin_dir / "watermark"
    watermark.write_text("#!/usr/bin/env bash\necho watermark\n", encoding="utf-8")
    watermark.chmod(0o755)

    home_data = docs_dir / "data_file"
    home_data.write_text("plain data\n", encoding="utf-8")
    home_data.chmod(0o644)

    shebang_outside_bin = docs_dir / "custom_tool"
    shebang_outside_bin.write_text("#!/bin/sh\necho tool\n", encoding="utf-8")
    shebang_outside_bin.chmod(0o644)

    auditor = DependencyAuditor()

    res = auditor.audit_action(
        _action("bash ~/bin/watermark %F '/path/to/data_file' ~/Documents/data_file ~/missing_arg")
    )
    assert res.is_ok
    assert not res.missing_items
    assert not res.non_executable_items
    assert str(watermark) in res.resolved_scripts
    assert {c.target for c in res.checks} == {"bash", "~/bin/watermark"}

    # Non-executable shebang script outside ~/bin still flags not_executable,
    # whereas non-executable data files do not.
    shebang_res = auditor.audit_action(_action("myviewer ~/Documents/custom_tool"))
    assert shebang_res.overall_state == "not_executable"
    assert [c.target for c in shebang_res.non_executable_items] == ["~/Documents/custom_tool"]

    data_res = auditor.audit_action(_action("myviewer ~/Documents/data_file"))
    assert data_res.is_ok
    assert [c.target for c in data_res.checks] == ["myviewer"]

    # Missing secondary script with .sh extension or inside ~/bin is still flagged.
    missing_script_res = auditor.audit_action(_action("myviewer ~/Documents/helper.sh"))
    assert missing_script_res.overall_state == "missing"


def test_auditor_marks_managed_vs_external_unbundled_dependencies(
    monkeypatch: pytest.MonkeyPatch,
    tmp_home: Path,
    xdg_data_home: Path,
) -> None:
    monkeypatch.setattr(
        "thunar_action_hub.core.auditor.shutil.which",
        lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None,
    )
    managed_dir = xdg_data_home / "thunar-action-hub" / "scripts"
    managed_dir.mkdir(parents=True)
    managed_script = managed_dir / "managed_tool"
    managed_script.write_text("#!/bin/sh\necho managed\n", encoding="utf-8")
    managed_script.chmod(0o755)

    ext_bin = tmp_home / "bin"
    ext_bin.mkdir(parents=True)
    ext_script = ext_bin / "external_tool"
    ext_script.write_text("#!/bin/sh\necho ext\n", encoding="utf-8")
    ext_script.chmod(0o755)

    auditor = DependencyAuditor()

    managed_res = auditor.audit_action(_action(f"{managed_script} %f"))
    assert managed_res.is_ok
    assert managed_res.checks[0].kind == "script"
    assert managed_res.checks[0].external is False
    assert managed_res.checks[0].detail == "managed"

    ext_res = auditor.audit_action(_action("~/bin/external_tool %f"))
    assert ext_res.is_ok
    assert ext_res.checks[0].kind == "script"
    assert ext_res.checks[0].external is True
    assert "external" in ext_res.checks[0].detail

    sys_res = auditor.audit_action(_action("ffmpeg -i %f out.mp4"))
    assert sys_res.is_ok
    assert sys_res.checks[0].kind == "binary"
    assert sys_res.checks[0].external is True
    assert "external" in sys_res.checks[0].detail


def test_audit_command_with_stdout_stderr_redirections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    present = {"foo", "bar", "bash"}
    monkeypatch.setattr(
        "thunar_action_hub.core.auditor.shutil.which",
        lambda name: f"/usr/bin/{name}" if name in present else None,
    )
    auditor = DependencyAuditor()

    commands = [
        "foo 2>&1",
        "foo >&2",
        "foo 1>&2",
        "foo 2>&-",
        "foo &> /dev/null",
        "foo &>/dev/null",
        "foo &>> /tmp/out.log",
        "foo >/dev/null 2>&1",
        "foo 2>&1 && bar >&2",
        'bash -c "foo >/dev/null 2>&1 | bar 2>&1"',
    ]
    for cmd in commands:
        res = auditor.audit_action(_action(cmd))
        assert res.overall_state == "ok", f"Unexpected state for {cmd!r}: {res.checks}"
        assert not res.missing_items
        targets = {c.target for c in res.checks}
        assert "1" not in targets
        assert "2" not in targets


def test_audit_command_with_bare_redirect_operators(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "thunar_action_hub.core.auditor.shutil.which",
        lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None,
    )
    auditor = DependencyAuditor()

    for cmd in (
        "ffmpeg -i %f out.mp4 >& /dev/null",
        "ffmpeg -i %f out.mp4 >&/dev/null",
        "ffmpeg -i %f out.mp4 >&out.log",
        "ffmpeg -i %f out.mp4 &> /dev/null",
    ):
        res = auditor.audit_action(_action(cmd))
        assert res.overall_state == "ok", f"Unexpected state for {cmd!r}: {res.checks}"
        assert not res.missing_items
        assert [c.target for c in res.checks] == ["ffmpeg"]
