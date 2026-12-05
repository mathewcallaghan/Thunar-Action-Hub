import os
import re
import shlex
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from thunar_action_hub.config import expand_user_path_token, get_managed_scripts_dir
from thunar_action_hub.core.models import (
    Action,
    DependencyCheck,
    DependencyKind,
    DependencyState,
    DependencyStatus,
)

_THUNAR_PLACEHOLDER_RE = re.compile(r"%(?:%|[fFdDnNuU])")
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
_FUNC_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DYNAMIC_TOKEN_RE = re.compile(r"(?:\$\(|\$\{|\$[A-Za-z_@*#?$!0-9]|`)")
_REDIR_TOKEN_RE = re.compile(r"^(?:\d*[<>]+.*|&>.*)$")
_REDIR_OPERATOR_ONLY_RE = re.compile(r"^(?:\d*[<>]+&?|&>>?)$")
_FD_REDIR_SUB_RE = re.compile(r"(\d*[<>])&")
_AMP_REDIR_SUB_RE = re.compile(r"(^|[\s;|&(])&(>{1,2})")
_SEPARATORS = frozenset({"&&", "||", ";", "|", "&"})
_CASE_TERMINATORS = frozenset({";;", ";&", ";;&"})

_SHELL_BUILTINS = frozenset(
    {
        ".",
        ":",
        "[",
        "[[",
        "builtin",
        "cd",
        "command",
        "declare",
        "echo",
        "eval",
        "exec",
        "exit",
        "export",
        "false",
        "local",
        "popd",
        "printf",
        "pushd",
        "pwd",
        "read",
        "readonly",
        "return",
        "set",
        "shift",
        "source",
        "test",
        "true",
        "type",
        "unset",
    }
)

_SHELL_PREFIX_KEYWORDS = frozenset(
    {"!", "{", "do", "elif", "else", "if", "then", "until", "while"}
)
_SHELL_SKIP_SEGMENT_KEYWORDS = frozenset(
    {"}", "case", "done", "esac", "fi", "for", "select"}
)
_SHELL_WRAPPERS = frozenset({"bash", "dash", "sh", "zsh"})
_INTERPRETER_WRAPPERS = frozenset(
    {"bash", "dash", "python", "python3", "sh", "zsh"}
)
_PYTHON_INTERPRETERS = frozenset({"python", "python3"})
_PYTHON_VALUE_FLAGS = frozenset({"-W", "-X", "--check-hash-based-pycs"})
_SHELL_VALUE_FLAGS = frozenset({"-o", "+o"})
_SCRIPT_EXTENSIONS = frozenset({".sh", ".py", ".bash", ".pl", ".rb"})
_FILE_UTILITY_COMMANDS = frozenset(
    {
        "cat",
        "chmod",
        "chown",
        "cp",
        "head",
        "ln",
        "ls",
        "mkdir",
        "mv",
        "readlink",
        "realpath",
        "rm",
        "rmdir",
        "rsync",
        "stat",
        "tail",
        "tar",
        "touch",
        "unzip",
        "zip",
    }
)
_ENV_FLAGS_WITH_ARG = frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"})
_PKEXEC_FLAGS_WITH_ARG = frozenset({"--user"})
_SUDO_FLAGS_WITH_ARG = frozenset(
    {
        "-C",
        "--close-from",
        "-D",
        "--chdir",
        "-g",
        "--group",
        "-h",
        "--host",
        "-p",
        "--prompt",
        "-r",
        "--role",
        "-R",
        "--chroot",
        "-t",
        "--type",
        "-T",
        "--command-timeout",
        "-u",
        "--user",
        "-U",
        "--other-user",
    }
)
_NOHUP_FLAGS_WITH_ARG: frozenset[str] = frozenset()
_NICE_FLAGS_WITH_ARG = frozenset({"-n", "--adjustment"})
_IONICE_FLAGS_WITH_ARG = frozenset(
    {"-c", "--class", "-n", "--classdata", "-p", "--pid", "-P", "--pgid", "-u", "--uid"}
)
_XARGS_FLAGS_WITH_ARG = frozenset(
    {
        "-a",
        "--arg-file",
        "-d",
        "--delimiter",
        "-E",
        "-e",
        "--eof",
        "-I",
        "-i",
        "--replace",
        "-L",
        "-l",
        "--max-lines",
        "-n",
        "--max-args",
        "-P",
        "--max-procs",
        "-s",
        "--max-chars",
        "--process-slot-var",
    }
)
_TIME_FLAGS_WITH_ARG = frozenset({"-f", "--format", "-o", "--output"})
_WRAPPER_FLAGS_WITH_ARG: dict[str, tuple[frozenset[str], bool]] = {
    "env": (_ENV_FLAGS_WITH_ARG, True),
    "pkexec": (_PKEXEC_FLAGS_WITH_ARG, False),
    "sudo": (_SUDO_FLAGS_WITH_ARG, True),
    "nohup": (_NOHUP_FLAGS_WITH_ARG, False),
    "nice": (_NICE_FLAGS_WITH_ARG, False),
    "ionice": (_IONICE_FLAGS_WITH_ARG, False),
    "xargs": (_XARGS_FLAGS_WITH_ARG, False),
    "time": (_TIME_FLAGS_WITH_ARG, False),
}
_FLATPAK_GLOBAL_VALUE_FLAGS = frozenset({"--installation"})
_FLATPAK_RUN_VALUE_FLAGS = frozenset(
    {
        "--app-path",
        "--arch",
        "--branch",
        "--command",
        "--commit",
        "--cwd",
        "--device",
        "--env",
        "--env-fd",
        "--filesystem",
        "--installation",
        "--nofilesystem",
        "--own-name",
        "--parent-pid",
        "--persist",
        "--runtime",
        "--runtime-version",
        "--share",
        "--socket",
        "--system-own-name",
        "--system-talk-name",
        "--talk-name",
        "--unset-env",
        "--usr-path",
    }
)


@dataclass(frozen=True, slots=True)
class ToolSuite:
    suite_name: str
    binaries: tuple[str, ...]
    install_hint: str


_TOOL_SUITES: tuple[ToolSuite, ...] = (
    ToolSuite(
        suite_name="ImageMagick",
        binaries=("magick", "convert", "mogrify", "identify", "composite", "montage"),
        install_hint="Install ImageMagick (package: imagemagick)",
    ),
    ToolSuite(
        suite_name="FFmpeg",
        binaries=("ffmpeg", "ffprobe"),
        install_hint="Install FFmpeg (package: ffmpeg)",
    ),
    ToolSuite(
        suite_name="Poppler",
        binaries=("pdftotext", "pdfunite", "pdftoppm", "pdfinfo"),
        install_hint="Install Poppler utilities (package: poppler-utils / poppler)",
    ),
    ToolSuite(
        suite_name="ExifTool",
        binaries=("exiftool",),
        install_hint="Install ExifTool (package: libimage-exiftool-perl / perl-image-exiftool)",
    ),
    ToolSuite(
        suite_name="Zenity",
        binaries=("zenity",),
        install_hint="Install Zenity (package: zenity)",
    ),
    ToolSuite(
        suite_name="libnotify",
        binaries=("notify-send",),
        install_hint="Install notification tools (package: libnotify-bin / libnotify)",
    ),
    ToolSuite(
        suite_name="wl-clipboard",
        binaries=("wl-copy", "wl-paste"),
        install_hint="Install Wayland clipboard utilities (package: wl-clipboard)",
    ),
    ToolSuite(
        suite_name="xclip",
        binaries=("xclip",),
        install_hint="Install xclip (package: xclip)",
    ),
    ToolSuite(
        suite_name="7-Zip",
        binaries=("7z", "7za"),
        install_hint="Install 7-Zip (package: p7zip-full / 7zip)",
    ),
    ToolSuite(
        suite_name="exo",
        binaries=("exo-open",),
        install_hint="Install Xfce exo utilities (package: exo-utils / exo)",
    ),
)

_BINARY_TO_SUITE: dict[str, ToolSuite] = {
    binary: suite for suite in _TOOL_SUITES for binary in suite.binaries
}


def _strip_thunar_placeholders(token: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        raw = match.group(0)
        return "%" if raw == "%%" else ""

    return _THUNAR_PLACEHOLDER_RE.sub(_replace, token)


def _normalize_redirections(command: str, sentinel: str) -> str:
    parts: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    idx = 0
    length = len(command)
    last_meaningful = ""

    def _flush_unquoted() -> None:
        if not buf:
            return
        chunk = "".join(buf)
        buf.clear()
        chunk = _FD_REDIR_SUB_RE.sub(rf"\1{sentinel}", chunk)
        chunk = _AMP_REDIR_SUB_RE.sub(rf"\1{sentinel}\2", chunk)
        parts.append(chunk)

    while idx < length:
        ch = command[idx]
        if ch == "\\" and not in_single and idx + 1 < length:
            if command[idx + 1] == "\n":
                idx += 2
                continue
            if in_double:
                parts.append(command[idx : idx + 2])
                last_meaningful = "a"
            else:
                _flush_unquoted()
                parts.append(command[idx : idx + 2])
                last_meaningful = "a"
            idx += 2
            continue
        if ch == "'" and not in_double:
            if not in_single:
                _flush_unquoted()
                in_single = True
            else:
                in_single = False
            parts.append(ch)
            last_meaningful = "a"
            idx += 1
            continue
        if ch == '"' and not in_single:
            if not in_double:
                _flush_unquoted()
                in_double = True
            else:
                in_double = False
            parts.append(ch)
            last_meaningful = "a"
            idx += 1
            continue
        if in_single or in_double:
            parts.append(ch)
        else:
            if ch == "#":
                prev_ch = command[idx - 1] if idx > 0 else "\n"
                if prev_ch.isspace() or prev_ch in ";|&({":
                    while idx < length and command[idx] != "\n":
                        idx += 1
                    continue
            if ch == "\n":
                if last_meaningful and last_meaningful not in ";|&({":
                    buf.append(";")
                    last_meaningful = ";"
                buf.append("\n")
                idx += 1
                continue
            if not ch.isspace():
                last_meaningful = ch
            buf.append(ch)
        idx += 1

    _flush_unquoted()
    return "".join(parts)


def _tokenize_shell(command: str) -> list[str]:
    sentinel = next(
        (cand for cand in ("\x00", "\x01", "\x02", "\x03", "\uf000") if cand not in command),
        "\x00",
    )
    normalized = _normalize_redirections(command, sentinel)
    lexer = shlex.shlex(normalized, posix=True, punctuation_chars=";|&")
    lexer.commenters = ""
    lexer.whitespace_split = True
    return [tok.replace(sentinel, "&") for tok in lexer]


def _split_segments_with_terminators(
    tokens: Sequence[str],
) -> list[tuple[list[str], bool]]:
    segments: list[tuple[list[str], bool]] = []
    current: list[str] = []
    idx = 0
    length = len(tokens)
    while idx < length:
        token = tokens[idx]
        if token in _SEPARATORS or token in _CASE_TERMINATORS:
            seps: list[str] = []
            while idx < length and (
                tokens[idx] in _SEPARATORS or tokens[idx] in _CASE_TERMINATORS
            ):
                seps.append(tokens[idx])
                idx += 1
            is_case_term = any(sep in _CASE_TERMINATORS for sep in seps) or (
                len(seps) >= 2 and seps[0] == ";" and seps[1] in {";", "&"}
            )
            if current:
                segments.append((current, is_case_term))
                current = []
            elif segments and is_case_term:
                prev_seg, _prev_term = segments[-1]
                segments[-1] = (prev_seg, True)
            continue
        current.append(token)
        idx += 1
    if current:
        segments.append((current, False))
    return segments


def _split_segments(tokens: Sequence[str]) -> list[list[str]]:
    return [seg for seg, _term in _split_segments_with_terminators(tokens)]


def _strip_redirections(segment: Sequence[str]) -> list[str]:
    cleaned: list[str] = []
    skip_next = False
    for token in segment:
        if skip_next:
            skip_next = False
            continue
        if _REDIR_TOKEN_RE.match(token):
            if _REDIR_OPERATOR_ONLY_RE.match(token):
                skip_next = True
            continue
        cleaned.append(token)
    return cleaned


def _is_explicit_path(token: str) -> bool:
    return (
        token.startswith("~/")
        or token.startswith("/")
        or token.startswith("./")
        or token.startswith("../")
        or token.startswith("$HOME/")
        or token.startswith("${HOME}/")
        or token.startswith("$XDG_DATA_HOME/")
        or token.startswith("${XDG_DATA_HOME}/")
    )


def _is_dynamic_command_token(token: str) -> bool:
    check = token
    for prefix in ("${HOME}/", "$HOME/", "${XDG_DATA_HOME}/", "$XDG_DATA_HOME/"):
        if check.startswith(prefix):
            check = check[len(prefix) :]
            break
    return bool(_DYNAMIC_TOKEN_RE.search(check))


def _unwrap_flags(
    args: Sequence[str],
    value_flags: frozenset[str],
    *,
    skip_env_assign: bool = False,
) -> list[str]:
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg == "--":
            return list(args[idx + 1 :])
        if arg in value_flags:
            idx += 2
            continue
        if arg.startswith("-") or (skip_env_assign and _ENV_ASSIGN_RE.match(arg)):
            idx += 1
            continue
        return list(args[idx:])
    return []


def _strip_function_definition(
    segment: Sequence[str],
    defined_functions: set[str],
) -> list[str]:
    tokens = list(segment)
    if not tokens:
        return tokens
    first = tokens[0]
    if first == "function" and len(tokens) >= 2:
        raw_name = tokens[1]
        if raw_name.endswith("(){"):
            fn_name = raw_name[:-3]
            if _FUNC_NAME_RE.match(fn_name):
                defined_functions.add(fn_name)
            return ["{", *tokens[2:]]
        fn_name = raw_name[:-2] if raw_name.endswith("()") else raw_name
        if _FUNC_NAME_RE.match(fn_name):
            defined_functions.add(fn_name)
        idx = 2
        if idx < len(tokens) and tokens[idx] == "(){":
            return ["{", *tokens[3:]]
        if idx < len(tokens) and tokens[idx] == "()":
            idx += 1
        return tokens[idx:]
    if first.endswith("(){") and _FUNC_NAME_RE.match(first[:-3]):
        defined_functions.add(first[:-3])
        return ["{", *tokens[1:]]
    if first.endswith("()") and _FUNC_NAME_RE.match(first[:-2]):
        defined_functions.add(first[:-2])
        return tokens[1:]
    if len(tokens) >= 2 and tokens[1] == "(){" and _FUNC_NAME_RE.match(first):
        defined_functions.add(first)
        return ["{", *tokens[2:]]
    if len(tokens) >= 2 and tokens[1] == "()" and _FUNC_NAME_RE.match(first):
        defined_functions.add(first)
        return tokens[2:]
    return tokens


def _is_under_home(path: Path, home_dir: Path) -> bool:
    try:
        resolved = path.resolve(strict=False)
        home = home_dir.resolve(strict=False)
        return resolved.is_relative_to(home)
    except OSError:
        return False


def _is_under_dir(path: Path, root: Path) -> bool:
    try:
        return path.resolve(strict=False).is_relative_to(root.resolve(strict=False))
    except OSError:
        return False


def _is_in_user_bin(path: Path, home_dir: Path) -> bool:
    try:
        resolved = path.resolve(strict=False)
        for candidate in (home_dir / "bin", home_dir / ".local" / "bin"):
            if resolved.is_relative_to(candidate.resolve(strict=False)):
                return True
        return False
    except OSError:
        return False


def _has_shebang(path: Path) -> bool:
    try:
        if not path.exists() or not path.is_file():
            return False
        with open(path, "rb") as handle:
            return handle.read(2) == b"#!"
    except OSError:
        return False


_SPECIAL_BINARY_HINTS: dict[str, str] = {
    "exo-open": (
        "Xfce launcher 'exo-open' is missing. Consider replacing with desktop-agnostic "
        "'xdg-open' or using TAH's Managed Script mode. "
        "Install Xfce exo utilities (package: exo-utils / exo)."
    ),
    "xfce4-terminal": (
        "Terminal launcher 'xfce4-terminal' is missing. Consider replacing with "
        "'x-terminal-emulator' or checking 'Open in a terminal window' in Execution Options. "
        "Install Xfce Terminal (package: xfce4-terminal)."
    ),
}


def _hint_for_binary(binary_name: str, *, include_sibling_info: bool) -> str:
    special = _SPECIAL_BINARY_HINTS.get(binary_name)
    if special is not None:
        return special
    suite = _BINARY_TO_SUITE.get(binary_name)
    if suite is None:
        return f"Install '{binary_name}' and ensure it is available on PATH."
    if include_sibling_info:
        for alt in suite.binaries:
            if alt != binary_name and shutil.which(alt) is not None:
                return f"{suite.install_hint}; '{alt}' is available on this system."
    return suite.install_hint


def _extract_c_payload(
    args: Sequence[str],
    *,
    value_flags: frozenset[str] = frozenset(),
) -> tuple[bool, str | None]:
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg == "--":
            return False, None
        if arg in value_flags:
            idx += 2
            continue
        if arg.startswith("-") and not arg.startswith("--") and "c" in arg[1:]:
            payload = args[idx + 1] if idx + 1 < len(args) else None
            return True, payload
        if not arg.startswith("-"):
            return False, None
        idx += 1
    return False, None


def _extract_interpreter_script(
    args: Sequence[str],
    *,
    head: str = "",
) -> str | None:
    is_python = head in _PYTHON_INTERPRETERS
    value_flags = _PYTHON_VALUE_FLAGS if is_python else _SHELL_VALUE_FLAGS
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg == "--":
            if idx + 1 < len(args):
                cleaned = _strip_thunar_placeholders(args[idx + 1]).strip()
                return cleaned or None
            return None
        if is_python and arg == "-m":
            return None
        if arg in value_flags:
            idx += 2
            continue
        if arg.startswith("-") or (not is_python and arg.startswith("+")):
            idx += 1
            continue
        cleaned = _strip_thunar_placeholders(arg).strip()
        return cleaned or None
    return None


def _extract_env_split_payload(
    args: Sequence[str],
) -> tuple[str | None, list[str]]:
    env_value_flags = frozenset({"-u", "--unset", "-C", "--chdir"})
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg == "--":
            return None, []
        if arg in {"-S", "--split-string"}:
            if idx + 1 < len(args):
                return args[idx + 1], list(args[idx + 2 :])
            return "", []
        if arg.startswith("--split-string="):
            return arg.split("=", 1)[1], list(args[idx + 1 :])
        if arg.startswith("-") and not arg.startswith("--") and "S" in arg[1:]:
            s_pos = arg.index("S", 1)
            if s_pos + 1 < len(arg):
                return arg[s_pos + 1 :], list(args[idx + 1 :])
            if idx + 1 < len(args):
                return args[idx + 1], list(args[idx + 2 :])
            return "", []
        if arg in env_value_flags:
            idx += 2
            continue
        if arg.startswith("-") or _ENV_ASSIGN_RE.match(arg):
            idx += 1
            continue
        return None, []
    return None, []


def _consume_case_pattern(tokens: Sequence[str]) -> tuple[list[str], bool]:
    for idx, tok in enumerate(tokens):
        if tok == "esac":
            return list(tokens[idx:]), False
        if tok.endswith(")"):
            return list(tokens[idx + 1 :]), False
    return [], True


def _walk_command_string(
    command: str,
    *,
    on_target: Callable[[str, bool], None],
    on_secondary_args: Callable[[Sequence[str], str | None], None],
    on_dynamic: Callable[[str], None] | None = None,
    on_function_call: Callable[[str], None] | None = None,
    on_parse_error: Callable[[str, ValueError], None] | None = None,
    defined_functions: set[str] | None = None,
) -> None:
    stripped = command.strip()
    if not stripped:
        return

    try:
        tokens = _tokenize_shell(stripped)
    except ValueError as exc:
        if on_parse_error is not None:
            on_parse_error(stripped, exc)
        return

    fn_names = defined_functions if defined_functions is not None else set()
    case_depth = 0
    expect_case_pattern = False

    for raw_segment, is_case_term in _split_segments_with_terminators(tokens):
        segment = _strip_redirections(raw_segment)
        segment = _strip_function_definition(segment, fn_names)

        if case_depth > 0:
            if segment and segment[0] == "esac":
                case_depth -= 1
                expect_case_pattern = case_depth > 0 and is_case_term
                continue
            if expect_case_pattern:
                segment, expect_case_pattern = _consume_case_pattern(segment)
                if not segment:
                    if is_case_term and case_depth > 0:
                        expect_case_pattern = True
                    continue
                if segment[0] == "esac":
                    case_depth -= 1
                    expect_case_pattern = case_depth > 0 and is_case_term
                    continue

        prefix_idx = 0
        while prefix_idx < len(segment):
            pref_tok = _strip_thunar_placeholders(segment[prefix_idx]).strip()
            if (
                not pref_tok
                or _ENV_ASSIGN_RE.match(pref_tok)
                or pref_tok in _SHELL_PREFIX_KEYWORDS
            ):
                prefix_idx += 1
                continue
            break

        if prefix_idx < len(segment) and segment[prefix_idx] == "case":
            case_depth += 1
            after_case = segment[prefix_idx + 1 :]
            try:
                in_pos = after_case.index("in")
                after_in = after_case[in_pos + 1 :]
            except ValueError:
                after_in = []
            remaining, expect_case_pattern = _consume_case_pattern(after_in)
            if remaining and remaining[0] == "esac":
                case_depth -= 1
                expect_case_pattern = case_depth > 0 and is_case_term
                continue
            if remaining:
                _walk_segment(
                    remaining,
                    on_target=on_target,
                    on_secondary_args=on_secondary_args,
                    on_dynamic=on_dynamic,
                    on_function_call=on_function_call,
                    on_parse_error=on_parse_error,
                    defined_functions=fn_names,
                )
            if is_case_term and case_depth > 0:
                expect_case_pattern = True
            continue

        _walk_segment(
            segment,
            on_target=on_target,
            on_secondary_args=on_secondary_args,
            on_dynamic=on_dynamic,
            on_function_call=on_function_call,
            on_parse_error=on_parse_error,
            defined_functions=fn_names,
        )
        if is_case_term and case_depth > 0:
            expect_case_pattern = True


def _walk_segment(
    segment: Sequence[str],
    *,
    on_target: Callable[[str, bool], None],
    on_secondary_args: Callable[[Sequence[str], str | None], None],
    on_dynamic: Callable[[str], None] | None = None,
    on_function_call: Callable[[str], None] | None = None,
    on_parse_error: Callable[[str, ValueError], None] | None = None,
    defined_functions: set[str] | None = None,
) -> None:
    fn_names = defined_functions if defined_functions is not None else set()
    idx = 0
    while idx < len(segment):
        token = _strip_thunar_placeholders(segment[idx]).strip()
        if (
            not token
            or _ENV_ASSIGN_RE.match(token)
            or token in _SHELL_PREFIX_KEYWORDS
        ):
            idx += 1
            continue
        if token in _SHELL_SKIP_SEGMENT_KEYWORDS:
            return
        break
    else:
        return

    if _is_dynamic_command_token(token):
        if on_dynamic is not None:
            on_dynamic(token)
        return

    if token in fn_names:
        if on_function_call is not None:
            on_function_call(token)
        return

    head = Path(token).name if _is_explicit_path(token) else token
    rest = list(segment[idx + 1 :])

    if token in _SHELL_BUILTINS:
        return

    if head == "env":
        split_payload, split_trailing = _extract_env_split_payload(rest)
        if split_payload is not None:
            stripped_payload = split_payload.strip()
            if not stripped_payload and not split_trailing:
                on_target(token, True)
                return
            try:
                split_tokens = _tokenize_shell(stripped_payload) if stripped_payload else []
            except ValueError as exc:
                if on_parse_error is not None:
                    on_parse_error(stripped_payload, exc)
                return
            split_segments = _split_segments(split_tokens)
            if not split_segments:
                _walk_segment(
                    split_trailing,
                    on_target=on_target,
                    on_secondary_args=on_secondary_args,
                    on_dynamic=on_dynamic,
                    on_function_call=on_function_call,
                    on_parse_error=on_parse_error,
                    defined_functions=fn_names,
                )
                return
            for seg_idx, raw_seg in enumerate(split_segments):
                seg = _strip_redirections(raw_seg)
                if seg_idx == len(split_segments) - 1 and split_trailing:
                    seg = [*seg, *split_trailing]
                _walk_segment(
                    seg,
                    on_target=on_target,
                    on_secondary_args=on_secondary_args,
                    on_dynamic=on_dynamic,
                    on_function_call=on_function_call,
                    on_parse_error=on_parse_error,
                    defined_functions=fn_names,
                )
            return

    wrapper_spec = _WRAPPER_FLAGS_WITH_ARG.get(head)
    if wrapper_spec is not None:
        value_flags, skip_env_assign = wrapper_spec
        unwrapped = _unwrap_flags(
            rest, value_flags, skip_env_assign=skip_env_assign
        )
        if unwrapped:
            _walk_segment(
                unwrapped,
                on_target=on_target,
                on_secondary_args=on_secondary_args,
                on_dynamic=on_dynamic,
                on_function_call=on_function_call,
                on_parse_error=on_parse_error,
                defined_functions=fn_names,
            )
            return
        on_target(token, True)
        return

    if head == "flatpak":
        on_target(token, True)
        after_global = _unwrap_flags(rest, _FLATPAK_GLOBAL_VALUE_FLAGS)
        if after_global and after_global[0] == "run":
            after_run_flags = _unwrap_flags(
                after_global[1:], _FLATPAK_RUN_VALUE_FLAGS
            )
            if after_run_flags:
                trailing = after_run_flags[1:]
                if trailing:
                    on_secondary_args(trailing, None)
        return

    if head in _INTERPRETER_WRAPPERS:
        on_target(token, True)
        if head in _SHELL_WRAPPERS:
            _, nested_cmd = _extract_c_payload(rest, value_flags=_SHELL_VALUE_FLAGS)
            if nested_cmd is not None:
                _walk_command_string(
                    nested_cmd,
                    on_target=on_target,
                    on_secondary_args=on_secondary_args,
                    on_dynamic=on_dynamic,
                    on_function_call=on_function_call,
                    on_parse_error=on_parse_error,
                    defined_functions=fn_names,
                )
                return
        else:
            has_c, _ = _extract_c_payload(rest, value_flags=_PYTHON_VALUE_FLAGS)
            if has_c:
                return
        script_target = _extract_interpreter_script(rest, head=head)
        if head in _PYTHON_INTERPRETERS and script_target is None:
            return
        if script_target is not None:
            on_target(script_target, True)
        on_secondary_args(rest, None)
        return

    if head == "exo-open":
        on_target(token, True)
        return

    on_target(token, True)
    on_secondary_args(rest, head)


def extract_command_targets(command: str) -> list[str]:
    targets: list[str] = []

    def _add_target(raw: str, _is_primary: bool) -> None:
        if raw not in targets:
            targets.append(raw)

    def _add_secondary(args: Sequence[str], head: str | None) -> None:
        if head in _FILE_UTILITY_COMMANDS:
            return
        for raw_arg in args:
            cleaned = _strip_thunar_placeholders(raw_arg).strip()
            if not cleaned or cleaned.startswith("-") or cleaned in _SEPARATORS:
                continue
            if _is_explicit_path(cleaned) and cleaned not in targets:
                targets.append(cleaned)

    _walk_command_string(
        command,
        on_target=_add_target,
        on_secondary_args=_add_secondary,
    )
    return targets


class DependencyAuditor:
    def __init__(
        self,
        home_dir: Path | None = None,
        scripts_dir: Path | None = None,
    ) -> None:
        self._explicit_home = home_dir
        self._explicit_scripts_dir = scripts_dir

    @property
    def home_dir(self) -> Path:
        return self._explicit_home if self._explicit_home is not None else Path.home()

    @property
    def scripts_dir(self) -> Path:
        return (
            self._explicit_scripts_dir
            if self._explicit_scripts_dir is not None
            else get_managed_scripts_dir()
        )

    def audit_actions(self, actions: Sequence[Action]) -> dict[str, DependencyStatus]:
        return {action.unique_id: self.audit_action(action) for action in actions}

    def audit_action(self, action: Action) -> DependencyStatus:
        status = DependencyStatus(action_id=action.unique_id)
        seen: set[tuple[DependencyKind, str]] = set()
        self._inspect_command_string(action.command, status, seen)
        return status

    def _inspect_command_string(
        self,
        command: str,
        status: DependencyStatus,
        seen: set[tuple[DependencyKind, str]],
        defined_functions: set[str] | None = None,
    ) -> None:
        def _on_parse_error(expr: str, exc: ValueError) -> None:
            message = f"Shell syntax error: {exc}"
            status.parse_warnings.append(message)
            status.checks.append(
                DependencyCheck(
                    target=expr,
                    kind="syntax",
                    state="parse_error",
                    detail=message,
                )
            )

        _walk_command_string(
            command,
            on_target=lambda raw, is_primary: self._record_target(
                raw, status, seen, is_primary=is_primary
            ),
            on_secondary_args=lambda args, head: self._inspect_secondary_arguments(
                args, status, seen, head=head
            ),
            on_dynamic=lambda tok: self._record_unverified(
                tok,
                status,
                seen,
                hint="Dynamic shell expression cannot be verified statically.",
            ),
            on_function_call=lambda tok: self._record_unverified(
                tok,
                status,
                seen,
                hint="Inline shell function cannot be verified statically.",
            ),
            on_parse_error=_on_parse_error,
            defined_functions=defined_functions,
        )

    def _record_unverified(
        self,
        raw_target: str,
        status: DependencyStatus,
        seen: set[tuple[DependencyKind, str]],
        *,
        hint: str,
        kind: DependencyKind = "binary",
        resolved_path: str | None = None,
        detail: str = "",
        external: bool = False,
        seen_target: str | None = None,
    ) -> None:
        key: tuple[DependencyKind, str] = (kind, seen_target or raw_target)
        if key in seen:
            return
        seen.add(key)
        status.checks.append(
            DependencyCheck(
                target=raw_target,
                kind=kind,
                state="unverified",
                resolved_path=resolved_path,
                hint=hint,
                detail=detail,
                external=external,
            )
        )

    def _inspect_secondary_arguments(
        self,
        args: Sequence[str],
        status: DependencyStatus,
        seen: set[tuple[DependencyKind, str]],
        *,
        head: str | None = None,
    ) -> None:
        if head in _FILE_UTILITY_COMMANDS:
            return
        home = self.home_dir
        for raw_arg in args:
            cleaned = _strip_thunar_placeholders(raw_arg).strip()
            if not cleaned or cleaned.startswith("-") or cleaned in _SEPARATORS:
                continue
            if _is_explicit_path(cleaned):
                self._record_target(cleaned, status, seen, is_primary=False)
            else:
                for candidate_dir in (home / "bin", home / ".local" / "bin"):
                    candidate = candidate_dir / cleaned
                    try:
                        is_cand_file = candidate.is_file()
                    except OSError:
                        continue
                    if is_cand_file:
                        self._record_target(cleaned, status, seen)
                        break

    def _record_target(
        self,
        raw_target: str,
        status: DependencyStatus,
        seen: set[tuple[DependencyKind, str]],
        *,
        is_primary: bool = True,
    ) -> None:
        if _is_dynamic_command_token(raw_target):
            self._record_unverified(
                raw_target,
                status,
                seen,
                hint="Dynamic shell expression cannot be verified statically.",
            )
            return
        home = self.home_dir
        managed_dir = self.scripts_dir
        if _is_explicit_path(raw_target):
            expanded = expand_user_path_token(raw_target, home)
            in_managed = _is_under_dir(expanded, managed_dir)
            under_home = _is_under_home(expanded, home)
            in_user_bin = _is_in_user_bin(expanded, home)
            has_script_ext = expanded.suffix.lower() in _SCRIPT_EXTENSIONS
            kind: DependencyKind = "script" if (in_managed or under_home) else "binary"
            external = not in_managed
            detail = "managed" if in_managed else "external (unbundled)"

            try:
                path_exists = expanded.exists()
            except OSError as exc:
                if not is_primary and not in_managed and not in_user_bin and not has_script_ext:
                    return
                self._record_unverified(
                    raw_target,
                    status,
                    seen,
                    kind=kind,
                    resolved_path=str(expanded),
                    hint=f"Cannot inspect path ({exc}).",
                    detail=detail,
                    external=external,
                    seen_target=str(expanded),
                )
                return

            if not path_exists:
                if not is_primary and not in_managed and not in_user_bin and not has_script_ext:
                    return
                key = (kind, str(expanded))
                if key in seen:
                    return
                seen.add(key)
                hint = (
                    f"Create or restore script at '{expanded}'."
                    if kind == "script"
                    else _hint_for_binary(expanded.name, include_sibling_info=True)
                )
                status.checks.append(
                    DependencyCheck(
                        target=raw_target,
                        kind=kind,
                        state="missing",
                        resolved_path=str(expanded),
                        hint=hint,
                        detail=detail,
                        external=external,
                    )
                )
                return

            try:
                is_dir = expanded.is_dir()
                is_exec = False if is_dir else os.access(expanded, os.X_OK)
            except OSError as exc:
                self._record_unverified(
                    raw_target,
                    status,
                    seen,
                    kind=kind,
                    resolved_path=str(expanded),
                    hint=f"Cannot inspect path ({exc}).",
                    detail=detail,
                    external=external,
                    seen_target=str(expanded),
                )
                return

            if is_dir:
                return
            if not is_primary:
                if in_managed or under_home:
                    if not (is_exec or _has_shebang(expanded) or in_user_bin or in_managed):
                        return
                elif not is_exec and not _has_shebang(expanded):
                    return

            key = (kind, str(expanded))
            if key in seen:
                return
            seen.add(key)

            if not is_exec:
                status.checks.append(
                    DependencyCheck(
                        target=raw_target,
                        kind=kind,
                        state="not_executable",
                        resolved_path=str(expanded),
                        hint=f"Grant executable permissions: chmod +x {expanded}",
                        detail=detail,
                        external=external,
                    )
                )
                return

            status.checks.append(
                DependencyCheck(
                    target=raw_target,
                    kind=kind,
                    state="ok",
                    resolved_path=str(expanded),
                    detail=detail,
                    external=external,
                )
            )
            return

        # Check managed scripts directory, ~/bin, and ~/.local/bin so user scripts
        # resolve even when those directories are not on PATH.
        allow_candidate_lookup = (
            ".." not in Path(raw_target).parts and "\\" not in raw_target
        )
        if allow_candidate_lookup:
            for candidate_dir, is_managed_dir in (
                (managed_dir, True),
                (home / "bin", False),
                (home / ".local" / "bin", False),
            ):
                candidate = candidate_dir / raw_target
                if not _is_under_dir(candidate, candidate_dir):
                    continue
                try:
                    cand_exists = candidate.exists() and not candidate.is_dir()
                    cand_exec = os.access(candidate, os.X_OK) if cand_exists else False
                except OSError as exc:
                    self._record_unverified(
                        raw_target,
                        status,
                        seen,
                        kind="script",
                        resolved_path=str(candidate),
                        hint=f"Cannot inspect script path ({exc}).",
                        detail="managed" if is_managed_dir else "external (unbundled)",
                        external=not is_managed_dir,
                        seen_target=str(candidate),
                    )
                    return
                if cand_exists:
                    key = ("script", str(candidate))
                    if key in seen:
                        return
                    seen.add(key)
                    state: DependencyState = "ok" if cand_exec else "not_executable"
                    hint = (
                        ""
                        if state == "ok"
                        else f"Grant executable permissions: chmod +x {candidate}"
                    )
                    status.checks.append(
                        DependencyCheck(
                            target=raw_target,
                            kind="script",
                            state=state,
                            resolved_path=str(candidate),
                            hint=hint,
                            detail="managed" if is_managed_dir else "external (unbundled)",
                            external=not is_managed_dir,
                        )
                    )
                    return

        resolved = shutil.which(raw_target)
        if resolved is not None:
            resolved_path = Path(resolved)
            in_managed = _is_under_dir(resolved_path, managed_dir)
            kind = "script" if (in_managed or _is_under_home(resolved_path, home)) else "binary"
            key = (kind, raw_target)
            if key in seen:
                return
            seen.add(key)
            status.checks.append(
                DependencyCheck(
                    target=raw_target,
                    kind=kind,
                    state="ok",
                    resolved_path=resolved,
                    detail="managed" if in_managed else "external (unbundled)",
                    external=not in_managed,
                )
            )
            return

        key = ("binary", raw_target)
        if key in seen:
            return
        seen.add(key)
        status.checks.append(
            DependencyCheck(
                target=raw_target,
                kind="binary",
                state="missing",
                hint=_hint_for_binary(raw_target, include_sibling_info=True),
                detail="external (unbundled)",
                external=True,
            )
        )
