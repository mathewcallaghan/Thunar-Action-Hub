import os
import re
import shlex
import shutil
from pathlib import Path

_TERMINAL_CANDIDATES: tuple[tuple[str, ...], ...] = (
    ("gnome-terminal", "--"),
    ("konsole", "-e"),
    ("xfce4-terminal", "-e"),
    ("alacritty", "-e"),
    ("kitty", "-e"),
    ("foot", "-e"),
)

_PAUSE_SNIPPET = 'echo; read -n 1 -s -r -p "Press any key to close..."'
_EXO_TERMINAL_RE = re.compile(r"^exo-open\s+--launch\s+TerminalEmulator\s+(.+)$")
_XFCE_TERM_X_RE = re.compile(r"^xfce4-terminal\s+-x\s+(.+)$")
_XFCE_TERM_MIGRATE_RE = re.compile(r"^xfce4-terminal\s+(?:(--hold)\s+)?(-[ex])\s+(.+)$")
_GNOME_TERM_RE = re.compile(r"^gnome-terminal\s+--\s+(.+)$")
_DASH_E_TERM_RE = re.compile(
    r"^(?:x-terminal-emulator|xfce4-terminal|konsole|alacritty|kitty|foot)\s+-e\s+(.+)$"
)
_READ_PAUSE_RE = re.compile(r";\s*(?:echo\s*;?\s*)?read\s+(?:[^;]*\s)?-n\s*1.*$")
_DOUBLE_QUOTE_UNESCAPE_RE = re.compile(r'\\(["\\])')
_THUNAR_PLACEHOLDER_RE = re.compile(r"^%(?:%|[fFdDnNuU])$")


def _scan_shell_words(command: str) -> list[tuple[int, int, str]]:
    tokens: list[tuple[int, int, str]] = []
    idx = 0
    length = len(command)
    while idx < length:
        while idx < length and command[idx].isspace():
            idx += 1
        if idx >= length:
            break
        if command[idx : idx + 2] in {"&&", "||"}:
            tokens.append((idx, idx + 2, command[idx : idx + 2]))
            idx += 2
            continue
        if command[idx] in {";", "|"}:
            tokens.append((idx, idx + 1, command[idx]))
            idx += 1
            continue
        if command[idx] == "&" and command[idx : idx + 2] != "&>":
            tokens.append((idx, idx + 1, "&"))
            idx += 1
            continue

        start = idx
        quote: str | None = None
        while idx < length:
            ch = command[idx]
            if quote is None:
                if ch.isspace() or ch in {";", "|"}:
                    break
                if ch == "&" and not (
                    (idx == start and command[idx : idx + 2] == "&>")
                    or (idx > start and command[idx - 1] in {"<", ">"})
                ):
                    break
                if ch == "\\" and idx + 1 < length:
                    idx += 2
                    continue
                if ch in {"'", '"'}:
                    quote = ch
                idx += 1
            elif quote == "'":
                if ch == "'":
                    quote = None
                idx += 1
            else:
                if ch == "\\" and idx + 1 < length:
                    idx += 2
                    continue
                if ch == '"':
                    quote = None
                idx += 1
        tokens.append((start, idx, command[start:idx]))
    return tokens


def get_terminal_launcher() -> list[str]:
    """Detect an available terminal emulator launcher command prefix."""
    if shutil.which("exo-open") is not None:
        return ["exo-open", "--launch", "TerminalEmulator"]
    if shutil.which("x-terminal-emulator") is not None:
        return ["x-terminal-emulator"]
    for candidate in _TERMINAL_CANDIDATES:
        if shutil.which(candidate[0]) is not None:
            return list(candidate)
    return ["x-terminal-emulator"]


def build_terminal_command(core_cmd: str, *, pause_after_finish: bool = False) -> str:
    """Construct a terminal execution command string for the detected desktop environment."""
    launcher = get_terminal_launcher()
    if launcher[0] == "exo-open" or launcher[-1] in {"-e", "--"}:
        prefix = " ".join(launcher)
    else:
        prefix = " ".join([*launcher, "-e"])

    cleaned_cmd = core_cmd.strip()
    if pause_after_finish:
        inner = f"{cleaned_cmd}; {_PAUSE_SNIPPET}" if cleaned_cmd else _PAUSE_SNIPPET
        escaped_inner = inner.replace("'", "'\\''")
        return f"{prefix} bash -c '{escaped_inner}'"

    return f"{prefix} {cleaned_cmd}" if cleaned_cmd else prefix


def unwrap_bash_pause(inner: str) -> tuple[bool, str]:
    """Unwrap `bash -c '...'` / `sh -c '...'` and trailing keypress pause if present."""
    words = _scan_shell_words(inner)
    if (
        len(words) == 3
        and words[0][2] in {"bash", "sh"}
        and words[1][2] == "-c"
        and len(words[2][2]) >= 2
        and words[2][2][0] == words[2][2][-1]
        and words[2][2][0] in {"'", '"'}
    ):
        payload = words[2][2]
        try:
            decoded = shlex.split(payload)
        except ValueError:
            decoded = []
        if len(decoded) == 1:
            sub_cmd = decoded[0].strip()
        elif payload[0] == "'":
            sub_cmd = payload[1:-1].replace("'\\''", "'").strip()
        else:
            sub_cmd = _DOUBLE_QUOTE_UNESCAPE_RE.sub(r"\1", payload[1:-1]).strip()
        pause_term = bool(_READ_PAUSE_RE.search(sub_cmd))
        if pause_term:
            sub_cmd = _READ_PAUSE_RE.sub("", sub_cmd).strip()
        return pause_term, sub_cmd

    return False, inner


def strip_pkexec_prefix(command: str) -> tuple[bool, str]:
    """Strip a leading `pkexec ` privilege-escalation wrapper if present."""
    if command.startswith("pkexec "):
        return True, command[7:].strip()
    return False, command


def _unwrap_dash_e_payload(payload: str) -> tuple[bool, str, str | None]:
    words = _scan_shell_words(payload)
    if (
        len(words) == 1
        and len(payload) >= 2
        and payload[0] == payload[-1]
        and payload[0] in {"'", '"'}
    ):
        try:
            decoded = shlex.split(payload)
        except ValueError:
            decoded = []
        if len(decoded) == 1:
            unquoted = decoded[0].strip()
            pause_term, unwrapped = unwrap_bash_pause(unquoted)
            if unwrapped != unquoted or pause_term:
                return pause_term, unwrapped, None
            return False, payload, unquoted
    pause_term, unwrapped = unwrap_bash_pause(payload)
    return pause_term, unwrapped, None


def unwrap_terminal_command(command: str) -> tuple[bool, bool, str, str | None]:
    """Unwrap desktop terminal and subshell pause wrappers from a command string."""
    for direct_re in (_EXO_TERMINAL_RE, _XFCE_TERM_X_RE, _GNOME_TERM_RE):
        match = direct_re.match(command)
        if match is not None:
            inner = match.group(1).strip()
            pause_term, unwrapped = unwrap_bash_pause(inner)
            return True, pause_term, unwrapped, None

    dash_e_match = _DASH_E_TERM_RE.match(command)
    if dash_e_match is not None:
        payload = dash_e_match.group(1).strip()
        pause_term, unwrapped, alt_cmd = _unwrap_dash_e_payload(payload)
        return True, pause_term, unwrapped, alt_cmd

    return False, False, command, None


def _is_existing_script_token(candidate: str) -> bool:
    if not candidate or "\x00" in candidate:
        return False
    if candidate.startswith("~/"):
        path = Path.home() / candidate[2:]
    elif candidate.startswith("$HOME/"):
        path = Path.home() / candidate[6:]
    elif candidate.startswith("${HOME}/"):
        path = Path.home() / candidate[8:]
    else:
        path = Path(os.path.expandvars(candidate)).expanduser()
    try:
        return path.is_file()
    except OSError:
        return False


def _migrate_exo_open(stripped: str) -> str | None:
    exo_term_match = _EXO_TERMINAL_RE.match(stripped)
    if exo_term_match is not None:
        pause_term, clean_inner = unwrap_bash_pause(exo_term_match.group(1).strip())
        return build_terminal_command(clean_inner, pause_after_finish=pause_term)

    words = _scan_shell_words(stripped)
    if not words or words[0][2] != "exo-open":
        return None

    try:
        tokens = shlex.split(stripped)
    except ValueError:
        tokens = [tok for _, _, tok in words]

    if "--launch" in tokens:
        launch_idx = tokens.index("--launch")
        if launch_idx + 1 >= len(tokens):
            return None
        category = tokens[launch_idx + 1]
        if category == "TerminalEmulator":
            workdir = ""
            remaining: list[str] = []
            idx = 1
            while idx < len(tokens):
                tok = tokens[idx]
                if idx == launch_idx:
                    idx += 2
                    continue
                if tok == "--working-directory" and idx + 1 < len(tokens):
                    workdir = tokens[idx + 1]
                    idx += 2
                    continue
                if tok.startswith("--working-directory="):
                    workdir = tok.split("=", 1)[1]
                    idx += 1
                    continue
                remaining.append(tok)
                idx += 1
            if remaining:
                pause_term, clean_inner = unwrap_bash_pause(" ".join(remaining))
                return build_terminal_command(clean_inner, pause_after_finish=pause_term)
            launcher = get_terminal_launcher()
            term_bin = launcher[0] if launcher[0] != "exo-open" else "x-terminal-emulator"
            if workdir:
                quoted_dir = (
                    workdir
                    if _THUNAR_PLACEHOLDER_RE.fullmatch(workdir)
                    else shlex.quote(workdir)
                )
                return f"sh -c 'cd \"$1\" && {term_bin}' _ {quoted_dir}"
            return term_bin

        if category in {"FileManager", "WebBrowser"}:
            rest = stripped[words[launch_idx + 1][1] :].strip()
            return f"xdg-open {rest}" if rest else "xdg-open"
        return None

    rest = stripped[words[0][1] :].strip()
    return f"xdg-open {rest}" if rest else "xdg-open"


def migrate_legacy_command(command: str) -> str:
    """Convert legacy Xfce-specific `exo-open` or `xfce4-terminal` commands to cross-desktop."""
    stripped = command.strip()
    if not stripped:
        return command

    if stripped.startswith("exo-open"):
        migrated = _migrate_exo_open(stripped)
        if migrated is not None:
            return migrated

    xfce_match = _XFCE_TERM_MIGRATE_RE.match(stripped)
    if xfce_match is not None:
        hold_flag = xfce_match.group(1)
        flag = xfce_match.group(2)
        payload = xfce_match.group(3).strip()
        if flag == "-x":
            pause_term, clean_inner = unwrap_bash_pause(payload)
            return build_terminal_command(
                clean_inner,
                pause_after_finish=pause_term or bool(hold_flag),
            )
        pause_term, raw_cmd, alt_cmd = _unwrap_dash_e_payload(payload)
        if alt_cmd is not None and not _is_existing_script_token(alt_cmd):
            clean_inner = alt_cmd
        else:
            clean_inner = raw_cmd
        return build_terminal_command(
            clean_inner,
            pause_after_finish=pause_term or bool(hold_flag),
        )

    if stripped == "xfce4-terminal":
        launcher = get_terminal_launcher()
        return launcher[0] if launcher[0] != "xfce4-terminal" else "x-terminal-emulator"

    return command
