import os
import re
import shlex
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from thunar_action_hub.config import get_managed_scripts_dir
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
            if in_double:
                parts.append(command[idx : idx + 2])
            else:
                _flush_unquoted()
                parts.append(command[idx : idx + 2])
            idx += 2
            continue
        if ch == "'" and not in_double:
            if not in_single:
                _flush_unquoted()
                in_single = True
            else:
                in_single = False
            parts.append(ch)
            idx += 1
            continue
        if ch == '"' and not in_single:
            if not in_double:
                _flush_unquoted()
                in_double = True
            else:
                in_double = False
            parts.append(ch)
            idx += 1
            continue
        if in_single or in_double:
            parts.append(ch)
        else:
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
    lexer.whitespace_split = True
    return [tok.replace(sentinel, "&") for tok in lexer]


def _split_segments(tokens: Sequence[str]) -> list[list[str]]:
    segments: list[list[str]] = []
    current: list[str] = []
    for token in tokens:
        if token in _SEPARATORS:
            if current:
                segments.append(current)
                current = []
        else:
            current.append(token)
    if current:
        segments.append(current)
    return segments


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
    )


def _is_dynamic_command_token(token: str) -> bool:
    check = token
    if check.startswith("${HOME}/"):
        check = check[8:]
    elif check.startswith("$HOME/"):
        check = check[6:]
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
        fn_name = raw_name[:-2] if raw_name.endswith("()") else raw_name
        if _FUNC_NAME_RE.match(fn_name):
            defined_functions.add(fn_name)
        idx = 2
        if idx < len(tokens) and tokens[idx] == "()":
            idx += 1
        return tokens[idx:]
    if first.endswith("()") and _FUNC_NAME_RE.match(first[:-2]):
        defined_functions.add(first[:-2])
        return tokens[1:]
    if len(tokens) >= 2 and tokens[1] == "()" and _FUNC_NAME_RE.match(first):
        defined_functions.add(first)
        return tokens[2:]
    return tokens


def _expand_path(token: str, home_dir: Path) -> Path:
    if token.startswith("~/"):
        return home_dir / token[2:]
    if token.startswith("$HOME/"):
        return home_dir / token[6:]
    if token.startswith("${HOME}/"):
        return home_dir / token[8:]
    return Path(os.path.expandvars(token)).expanduser()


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
    if not path.exists() or not path.is_file():
        return False
    try:
        with open(path, "rb") as handle:
            return handle.read(3) == b"#!/"
    except OSError:
        return False


def _hint_for_binary(binary_name: str, *, include_sibling_info: bool) -> str:
    suite = _BINARY_TO_SUITE.get(binary_name)
    if suite is None:
        return f"Install '{binary_name}' and ensure it is available on PATH."
    if include_sibling_info:
        for alt in suite.binaries:
            if alt != binary_name and shutil.which(alt) is not None:
                return f"{suite.install_hint}; '{alt}' is available on this system."
    return suite.install_hint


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
        stripped = command.strip()
        if not stripped:
            return

        try:
            tokens = _tokenize_shell(stripped)
        except ValueError as exc:
            message = f"Shell syntax error: {exc}"
            status.parse_warnings.append(message)
            status.checks.append(
                DependencyCheck(
                    target=stripped,
                    kind="syntax",
                    state="parse_error",
                    detail=message,
                )
            )
            return

        fn_names = defined_functions if defined_functions is not None else set()
        for raw_segment in _split_segments(tokens):
            segment = _strip_redirections(raw_segment)
            segment = _strip_function_definition(segment, fn_names)
            self._inspect_segment(segment, status, seen, defined_functions=fn_names)

    def _inspect_segment(
        self,
        segment: Sequence[str],
        status: DependencyStatus,
        seen: set[tuple[DependencyKind, str]],
        *,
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
            self._record_unverified(
                token,
                status,
                seen,
                hint="Dynamic shell expression cannot be verified statically.",
            )
            return

        if token in fn_names:
            self._record_unverified(
                token,
                status,
                seen,
                hint="Inline shell function cannot be verified statically.",
            )
            return

        head = Path(token).name if _is_explicit_path(token) else token
        rest = list(segment[idx + 1 :])

        if token in _SHELL_BUILTINS:
            return

        wrapper_spec = _WRAPPER_FLAGS_WITH_ARG.get(head)
        if wrapper_spec is not None:
            value_flags, skip_env_assign = wrapper_spec
            unwrapped = _unwrap_flags(
                rest, value_flags, skip_env_assign=skip_env_assign
            )
            if unwrapped:
                self._inspect_segment(
                    unwrapped, status, seen, defined_functions=fn_names
                )
                return
            self._record_target(token, status, seen)
            return

        if head == "flatpak":
            self._record_target(token, status, seen)
            self._inspect_flatpak_args(rest, status, seen)
            return

        if head in _INTERPRETER_WRAPPERS:
            self._record_target(token, status, seen)
            nested_cmd = self._extract_shell_c_payload(rest)
            if nested_cmd is not None:
                self._inspect_command_string(
                    nested_cmd, status, seen, defined_functions=fn_names
                )
                return
            script_target = self._extract_interpreter_script(rest)
            if script_target is not None:
                self._record_target(script_target, status, seen, is_primary=True)
            self._inspect_secondary_arguments(rest, status, seen)
            return

        if head == "exo-open":
            self._record_target(token, status, seen)
            return

        self._record_target(token, status, seen)
        self._inspect_secondary_arguments(rest, status, seen, head=head)

    def _inspect_flatpak_args(
        self,
        args: Sequence[str],
        status: DependencyStatus,
        seen: set[tuple[DependencyKind, str]],
    ) -> None:
        after_global = _unwrap_flags(args, _FLATPAK_GLOBAL_VALUE_FLAGS)
        if not after_global or after_global[0] != "run":
            return
        after_run_flags = _unwrap_flags(after_global[1:], _FLATPAK_RUN_VALUE_FLAGS)
        if not after_run_flags:
            return
        # Skip the Flatpak application ID (e.g. org.gimp.GIMP) without passing it to which().
        trailing = after_run_flags[1:]
        if trailing:
            self._inspect_secondary_arguments(trailing, status, seen)

    def _record_unverified(
        self,
        raw_target: str,
        status: DependencyStatus,
        seen: set[tuple[DependencyKind, str]],
        *,
        hint: str,
    ) -> None:
        key: tuple[DependencyKind, str] = ("binary", raw_target)
        if key in seen:
            return
        seen.add(key)
        status.checks.append(
            DependencyCheck(
                target=raw_target,
                kind="binary",
                state="unverified",
                hint=hint,
            )
        )

    def _extract_interpreter_script(self, args: Sequence[str]) -> str | None:
        idx = 0
        while idx < len(args):
            arg = args[idx]
            if arg == "--":
                if idx + 1 < len(args):
                    return args[idx + 1]
                return None
            if arg.startswith("-"):
                if arg in {"-m", "-W", "-X", "-u", "-C", "--chdir"}:
                    idx += 2
                    continue
                idx += 1
                continue
            return arg
        return None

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
                    if candidate.is_file():
                        self._record_target(cleaned, status, seen)
                        break

    def _extract_shell_c_payload(self, args: Sequence[str]) -> str | None:
        idx = 0
        while idx < len(args):
            arg = args[idx]
            if arg == "--":
                return None
            if arg.startswith("-") and "c" in arg[1:] and not arg.startswith("--"):
                if idx + 1 < len(args):
                    return args[idx + 1]
                return None
            if not arg.startswith("-"):
                return None
            idx += 1
        return None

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
            expanded = _expand_path(raw_target, home)
            in_managed = _is_under_dir(expanded, managed_dir)
            under_home = _is_under_home(expanded, home)
            in_user_bin = _is_in_user_bin(expanded, home)
            has_script_ext = expanded.suffix.lower() in _SCRIPT_EXTENSIONS
            kind: DependencyKind = "script" if (in_managed or under_home) else "binary"
            external = not in_managed
            detail = "managed" if in_managed else "external (unbundled)"

            if not expanded.exists():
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

            if expanded.is_dir():
                return

            is_exec = os.access(expanded, os.X_OK)
            if in_managed or under_home:
                if not (is_exec or _has_shebang(expanded) or in_user_bin or in_managed):
                    return
            elif not is_primary and not is_exec and not _has_shebang(expanded):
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
        for candidate_dir, is_managed_dir in (
            (managed_dir, True),
            (home / "bin", False),
            (home / ".local" / "bin", False),
        ):
            candidate = candidate_dir / raw_target
            if candidate.exists() and not candidate.is_dir():
                key = ("script", str(candidate))
                if key in seen:
                    return
                seen.add(key)
                state: DependencyState = (
                    "ok" if os.access(candidate, os.X_OK) else "not_executable"
                )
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
