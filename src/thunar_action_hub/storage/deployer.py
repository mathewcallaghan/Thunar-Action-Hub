import logging
import os
import re
import shlex
import stat
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from thunar_action_hub.config import get_custom_icons_dir, get_managed_scripts_dir
from thunar_action_hub.core.auditor import (
    _ENV_ASSIGN_RE,
    _PYTHON_INTERPRETERS,
    _PYTHON_VALUE_FLAGS,
    _REDIR_OPERATOR_ONLY_RE,
    _REDIR_TOKEN_RE,
    _SEPARATORS,
    _SHELL_PREFIX_KEYWORDS,
    _SHELL_SKIP_SEGMENT_KEYWORDS,
    _SHELL_VALUE_FLAGS,
    _SHELL_WRAPPERS,
    _THUNAR_PLACEHOLDER_RE,
    _WRAPPER_FLAGS_WITH_ARG,
    _is_explicit_path,
    _strip_thunar_placeholders,
    extract_command_targets,
)
from thunar_action_hub.core.models import Action, AssetConflictPolicy, DisabledActionRecord
from thunar_action_hub.resources import bundled_icon_path
from thunar_action_hub.storage.packager import (
    BundledIconEntry,
    BundledScriptEntry,
    LoadedArchive,
    _validate_destination_path,
)

logger = logging.getLogger(__name__)


class AssetDeployError(Exception):
    """Raised when deploying bundled scripts/icons or repairing permissions fails."""


@dataclass(slots=True)
class _DeployedAssetRecord:
    path: Path
    existed: bool
    previous_bytes: bytes | None = None
    previous_mode: int | None = None


def _write_recovery_bak(target: Path, data: bytes) -> Path | None:
    bak_path = target.with_name(f"{target.name}.bak")
    try:
        _atomic_write_bytes(bak_path, data, mode=0o600)
        return bak_path
    except AssetDeployError:
        return None


def _rollback_deployed_assets(records: list[_DeployedAssetRecord]) -> None:
    failures: list[str] = []
    for rec in reversed(records):
        try:
            if rec.existed and rec.previous_bytes is not None:
                mode = rec.previous_mode if rec.previous_mode is not None else 0o644
                _atomic_write_bytes(rec.path, rec.previous_bytes, mode=mode)
            else:
                rec.path.unlink(missing_ok=True)
        except (OSError, AssetDeployError) as exc:
            bak_note = ""
            if rec.existed and rec.previous_bytes is not None:
                bak_path = _write_recovery_bak(rec.path, rec.previous_bytes)
                if bak_path is not None:
                    bak_note = f" (recovery backup at '{bak_path}')"
            logger.exception("Asset rollback failed for '%s'%s", rec.path, bak_note)
            failures.append(f"'{rec.path}'{bak_note}: {exc}")
    if failures:
        raise AssetDeployError(f"Asset rollback failed for: {'; '.join(failures)}")


@dataclass(slots=True)
class DeployResult:
    actions: list[Action] = field(default_factory=list)
    disabled_records: list[DisabledActionRecord] = field(default_factory=list)
    deployed_scripts: dict[str, Path] = field(default_factory=dict)
    deployed_icons: dict[str, Path] = field(default_factory=dict)
    skipped_assets: list[str] = field(default_factory=list)
    _rollback_records: list[_DeployedAssetRecord] = field(
        default_factory=list, repr=False, compare=False
    )

    def rollback(self) -> None:
        if not self._rollback_records:
            return
        records = list(self._rollback_records)
        self._rollback_records.clear()
        _rollback_deployed_assets(records)


def _atomic_write_bytes(target: Path, data: bytes, *, mode: int) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=target.parent,
            prefix=f".tmp_{target.name}_",
        )
        tmp_path = Path(tmp_name)
        os.close(fd)
        with open(tmp_path, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, target)
        tmp_path = None
    except OSError as exc:
        raise AssetDeployError(f"Failed to deploy asset '{target}': {exc}") from exc
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _next_available_path(target: Path) -> Path:
    stem = target.stem
    suffix = target.suffix
    idx = 1
    while True:
        candidate = target.with_name(f"{stem}_{idx}{suffix}")
        if not candidate.exists():
            return candidate
        idx += 1


def _quote_states_by_index(command: str) -> list[str | None]:
    states: list[str | None] = []
    quote: str | None = None
    idx = 0
    length = len(command)
    while idx < length:
        ch = command[idx]
        if quote is None:
            if ch == "\\" and idx + 1 < length:
                states.extend((None, None))
                idx += 2
                continue
            if ch in {"'", '"'}:
                states.append(None)
                quote = ch
                idx += 1
                continue
            states.append(None)
            idx += 1
        elif quote == "'":
            if ch == "'":
                states.append(None)
                quote = None
            else:
                states.append("'")
            idx += 1
        else:
            if ch == "\\" and idx + 1 < length:
                states.extend(('"', '"'))
                idx += 2
                continue
            if ch == '"':
                states.append(None)
                quote = None
            else:
                states.append('"')
            idx += 1
    return states


def _needs_shell_quoting(token: str) -> bool:
    return any(ch.isspace() or ch in "'\"\\$`();&|" for ch in token)


def _escape_for_double_quotes(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
    )


def _format_quoted_replacement(
    new_token: str,
    quote_state: str | None,
    before: str,
    after: str,
) -> str:
    if quote_state is None:
        return shlex.quote(new_token) if _needs_shell_quoting(new_token) else new_token

    if quote_state == '"':
        if before == '"' and after == '"':
            return _escape_for_double_quotes(new_token)
        if _needs_shell_quoting(new_token):
            return _escape_for_double_quotes(shlex.quote(new_token))
        return _escape_for_double_quotes(new_token)

    if before == "'" and after == "'":
        return new_token.replace("'", "'\\''")
    if _needs_shell_quoting(new_token):
        inner_dq = (
            new_token.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("$", "\\$")
            .replace("`", "\\`")
            .replace("'", "'\\''")
        )
        return f'"{inner_dq}"'
    return new_token.replace("'", "'\\''")


def _replace_command_token(command: str, old_token: str, new_token: str) -> str:
    if not old_token or old_token == new_token:
        return command
    pattern = re.compile(
        r"(?:(?<=^)|(?<=[\s\"'=;|&]))"
        + re.escape(old_token)
        + r"(?:(?=$)|(?=[\s\"'=;|&]))"
    )
    quote_states = _quote_states_by_index(command)

    def _sub(match: re.Match[str]) -> str:
        start, end = match.span()
        before = command[start - 1] if start > 0 else ""
        after = command[end] if end < len(command) else ""
        quote_state = quote_states[start] if start < len(quote_states) else None
        return _format_quoted_replacement(new_token, quote_state, before, after)

    return pattern.sub(_sub, command)


def _expand_home_placeholders(text: str, home_dir: Path) -> str:
    home_str = str(home_dir.resolve(strict=False)).rstrip("/")
    pattern = re.compile(r"(?:\$\{HOME\}|\$HOME)(?=/|$|[\s\"'=;|&])")
    return pattern.sub(lambda _m: home_str, text)


def _expand_home_in_command(command: str, home_dir: Path) -> str:
    home_str = str(home_dir.resolve(strict=False)).rstrip("/")
    pattern = re.compile(r"(?:\$\{HOME\}|\$HOME)(?=/|$|[\s\"'=;|&])")
    quote_states = _quote_states_by_index(command)

    def _sub(match: re.Match[str]) -> str:
        start = match.start()
        quote_state = quote_states[start] if start < len(quote_states) else None
        if quote_state == "'":
            return match.group(0)
        if quote_state == '"':
            return _escape_for_double_quotes(home_str)
        return shlex.quote(home_str) if _needs_shell_quoting(home_str) else home_str

    return pattern.sub(_sub, command)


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


def _raw_aliases_for_command(
    command: str,
    target_aliases: Sequence[str],
) -> list[str]:
    target_set = set(target_aliases)
    exact_forms = set(target_aliases)
    for target in target_aliases:
        exact_forms.add(f'"{target}"')
        exact_forms.add(f"'{target}'")
    found: list[str] = []

    def _scan(text: str) -> None:
        for _start, _end, raw_word in _scan_shell_words(text):
            if raw_word in _SEPARATORS:
                continue
            stripped = _THUNAR_PLACEHOLDER_RE.sub("", raw_word).strip()
            if not stripped:
                continue
            try:
                decoded = shlex.split(stripped)
            except ValueError:
                continue
            if len(decoded) != 1:
                continue
            val = decoded[0]
            if val in target_set and stripped not in exact_forms and stripped not in found:
                found.append(stripped)
            elif (
                (raw_word.startswith("'") and raw_word.endswith("'"))
                or (raw_word.startswith('"') and raw_word.endswith('"'))
            ) and val != text:
                _scan(val)

    _scan(command)
    return found


def _decode_shell_word(raw_word: str) -> str:
    try:
        parts = shlex.split(raw_word)
    except ValueError:
        return raw_word.strip("'\"")
    return parts[0] if len(parts) == 1 else raw_word


def _strip_redirection_spans(
    segment: Sequence[tuple[int, int, str, str]],
) -> list[tuple[int, int, str, str]]:
    cleaned: list[tuple[int, int, str, str]] = []
    skip_next = False
    for item in segment:
        if skip_next:
            skip_next = False
            continue
        tok = item[3]
        if _REDIR_TOKEN_RE.match(tok):
            if _REDIR_OPERATOR_ONLY_RE.match(tok):
                skip_next = True
            continue
        cleaned.append(item)
    return cleaned


def _unwrap_flag_spans(
    args: Sequence[tuple[int, int, str, str]],
    value_flags: frozenset[str],
    *,
    skip_env_assign: bool = False,
) -> list[tuple[int, int, str, str]]:
    idx = 0
    while idx < len(args):
        arg = args[idx][3]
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


def _find_c_payload_index(
    args: Sequence[tuple[int, int, str, str]],
    *,
    value_flags: frozenset[str],
) -> int | None:
    idx = 0
    while idx < len(args):
        arg = args[idx][3]
        if arg == "--":
            return None
        if arg in value_flags:
            idx += 2
            continue
        if arg.startswith("-") and not arg.startswith("--") and "c" in arg[1:]:
            return idx + 1 if idx + 1 < len(args) else None
        if not arg.startswith("-"):
            return None
        idx += 1
    return None


def _find_interpreter_script_index(
    args: Sequence[tuple[int, int, str, str]],
    *,
    head: str,
) -> int | None:
    is_python = head in _PYTHON_INTERPRETERS
    value_flags = _PYTHON_VALUE_FLAGS if is_python else _SHELL_VALUE_FLAGS
    idx = 0
    while idx < len(args):
        arg = args[idx][3]
        if arg == "--":
            return idx + 1 if idx + 1 < len(args) else None
        if is_python and arg == "-m":
            return None
        if arg in value_flags:
            idx += 2
            continue
        if arg.startswith("-") or (not is_python and arg.startswith("+")):
            idx += 1
            continue
        return idx
    return None


def _find_bare_command_spans(
    command: str,
    bare_name: str,
    *,
    base_offset: int = 0,
) -> list[tuple[int, int]]:
    if not bare_name or not command.strip() or _is_explicit_path(bare_name):
        return []
    spans: list[tuple[int, int]] = []
    segments: list[list[tuple[int, int, str, str]]] = []
    current: list[tuple[int, int, str, str]] = []
    for start, end, raw_word in _scan_shell_words(command):
        if raw_word in _SEPARATORS:
            if current:
                segments.append(current)
                current = []
        else:
            current.append((start, end, raw_word, _decode_shell_word(raw_word)))
    if current:
        segments.append(current)

    def _walk_spans(seg: Sequence[tuple[int, int, str, str]]) -> None:
        idx = 0
        while idx < len(seg):
            cleaned = _strip_thunar_placeholders(seg[idx][3]).strip()
            if (
                not cleaned
                or _ENV_ASSIGN_RE.match(cleaned)
                or cleaned in _SHELL_PREFIX_KEYWORDS
            ):
                idx += 1
                continue
            if cleaned in _SHELL_SKIP_SEGMENT_KEYWORDS:
                return
            break
        else:
            return

        head_start, head_end, _head_raw, _head_dec = seg[idx]
        head_name = Path(cleaned).name if _is_explicit_path(cleaned) else cleaned
        rest = list(seg[idx + 1 :])

        wrapper_spec = _WRAPPER_FLAGS_WITH_ARG.get(head_name)
        if wrapper_spec is not None:
            value_flags, skip_env_assign = wrapper_spec
            unwrapped = _unwrap_flag_spans(
                rest, value_flags, skip_env_assign=skip_env_assign
            )
            if unwrapped:
                _walk_spans(unwrapped)
            return

        if head_name in _SHELL_WRAPPERS or head_name in _PYTHON_INTERPRETERS:
            if head_name in _SHELL_WRAPPERS:
                payload_idx = _find_c_payload_index(rest, value_flags=_SHELL_VALUE_FLAGS)
                if payload_idx is not None:
                    p_start, p_end, p_raw, _p_dec = rest[payload_idx]
                    if len(p_raw) >= 2 and (
                        (p_raw.startswith("'") and p_raw.endswith("'"))
                        or (
                            p_raw.startswith('"')
                            and p_raw.endswith('"')
                            and '\\"' not in p_raw
                            and "\\\\" not in p_raw
                        )
                    ):
                        spans.extend(
                            _find_bare_command_spans(
                                p_raw[1:-1],
                                bare_name,
                                base_offset=base_offset + p_start + 1,
                            )
                        )
                    return
            elif _find_c_payload_index(rest, value_flags=_PYTHON_VALUE_FLAGS) is not None:
                return

            script_idx = _find_interpreter_script_index(rest, head=head_name)
            if script_idx is not None:
                s_start, s_end, _s_raw, s_dec = rest[script_idx]
                s_cleaned = _strip_thunar_placeholders(s_dec).strip()
                if not _is_explicit_path(s_cleaned) and s_cleaned == bare_name:
                    spans.append((base_offset + s_start, base_offset + s_end))
            return

        if not _is_explicit_path(cleaned) and cleaned == bare_name:
            spans.append((base_offset + head_start, base_offset + head_end))

    for raw_seg in segments:
        _walk_spans(_strip_redirection_spans(raw_seg))
    return spans


def _replace_bare_command_tokens(
    command: str,
    bare_name: str,
    new_token: str,
) -> str:
    spans = _find_bare_command_spans(command, bare_name)
    if not spans:
        return command
    quote_states = _quote_states_by_index(command)
    updated = command
    for start, end in sorted(set(spans), reverse=True):
        before = updated[start - 1] if start > 0 else ""
        after = updated[end] if end < len(updated) else ""
        quote_state = quote_states[start] if start < len(quote_states) else None
        replacement = _format_quoted_replacement(new_token, quote_state, before, after)
        updated = f"{updated[:start]}{replacement}{updated[end:]}"
    return updated


def _script_aliases(entry: BundledScriptEntry) -> list[str]:
    candidates = [
        entry.portable_path,
        f"$HOME/.local/share/thunar-action-hub/scripts/{entry.rel_path}",
        f"${{HOME}}/.local/share/thunar-action-hub/scripts/{entry.rel_path}",
        f"~/.local/share/thunar-action-hub/scripts/{entry.rel_path}",
        f"$XDG_DATA_HOME/thunar-action-hub/scripts/{entry.rel_path}",
        f"${{XDG_DATA_HOME}}/thunar-action-hub/scripts/{entry.rel_path}",
    ]
    if entry.portable_path.startswith("$HOME/"):
        suffix = entry.portable_path[6:]
        candidates.extend((f"~/{suffix}", f"${{HOME}}/{suffix}"))
    aliases: list[str] = []
    for cand in candidates:
        if cand not in aliases:
            aliases.append(cand)
    return aliases


def _action_references_script(command: str, entry: BundledScriptEntry) -> bool:
    if not command.strip():
        return False
    aliases = _script_aliases(entry)
    for alias in aliases:
        pattern = re.compile(
            r"(?:(?<=^)|(?<=[\s\"'=;|&]))"
            + re.escape(alias)
            + r"(?:(?=$)|(?=[\s\"'=;|&]))"
        )
        if pattern.search(command):
            return True
    alias_set = set(aliases)
    for target in extract_command_targets(command):
        if target == entry.rel_path or target in alias_set:
            return True
    return False


def _script_payload_references_entry(
    payload_text: str,
    candidate: BundledScriptEntry,
) -> bool:
    path_ref_re = re.compile(
        r"/" + re.escape(candidate.rel_path) + r"(?:$|[\s\"';|&)])"
    )
    source_ref_re = re.compile(
        r"^(?:source|\.)\s+['\"]?" + re.escape(candidate.rel_path) + r"['\"]?(?:\s|$|;)"
    )
    for raw_line in payload_text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if (
            _action_references_script(stripped, candidate)
            or path_ref_re.search(stripped)
            or source_ref_re.match(stripped)
        ):
            return True
    return False


def referenced_archive_assets(
    loaded: LoadedArchive,
    selected_action_ids: set[str],
) -> tuple[set[str], set[str]]:
    selected_actions = [
        *[a for a in loaded.bundle.actions if a.unique_id in selected_action_ids],
        *[
            rec.action
            for rec in loaded.bundle.disabled_records
            if rec.action.unique_id in selected_action_ids
        ],
    ]
    script_paths = {
        entry.archive_path
        for entry in loaded.script_entries
        if any(_action_references_script(act.command, entry) for act in selected_actions)
    }
    entries_by_archive = {e.archive_path: e for e in loaded.script_entries}
    queue = list(script_paths)
    while queue:
        current_archive = queue.pop(0)
        payload = loaded.script_payloads.get(current_archive)
        if not payload:
            continue
        payload_text = payload.decode("utf-8", errors="ignore")
        for candidate in loaded.script_entries:
            if candidate.archive_path in script_paths:
                continue
            if _script_payload_references_entry(payload_text, candidate):
                script_paths.add(candidate.archive_path)
                if candidate.archive_path in entries_by_archive:
                    queue.append(candidate.archive_path)

    icon_originals = {act.icon for act in selected_actions if act.icon}
    icon_paths = {
        entry.archive_path
        for entry in loaded.icon_entries
        if entry.portable_original in icon_originals
    }
    return script_paths, icon_paths


class AssetDeployer:
    def __init__(
        self,
        home_dir: Path | None = None,
        icons_dir: Path | None = None,
        scripts_dir: Path | None = None,
    ) -> None:
        self._explicit_home = home_dir
        self._explicit_icons_dir = icons_dir
        self._explicit_scripts_dir = scripts_dir

    @property
    def home_dir(self) -> Path:
        return self._explicit_home if self._explicit_home is not None else Path.home()

    @property
    def icons_dir(self) -> Path:
        return (
            self._explicit_icons_dir
            if self._explicit_icons_dir is not None
            else get_custom_icons_dir()
        )

    @property
    def scripts_dir(self) -> Path:
        return (
            self._explicit_scripts_dir
            if self._explicit_scripts_dir is not None
            else get_managed_scripts_dir()
        )

    def repair_script_permissions(self, script_path: Path) -> Path:
        if not script_path.exists() or not script_path.is_file():
            raise AssetDeployError(f"Script does not exist: {script_path}")
        try:
            os.chmod(script_path, 0o755)
        except OSError as exc:
            raise AssetDeployError(
                f"Failed to set executable permissions on '{script_path}': {exc}"
            ) from exc
        return script_path

    def _deploy_bundled_icon(
        self,
        icon_value: str,
        rollback_records: list[_DeployedAssetRecord] | None = None,
    ) -> Path | None:
        source = bundled_icon_path(icon_value)
        if source is None:
            return None
        dest = _validate_destination_path(
            source.name,
            self.icons_dir,
            allow_subdirs=False,
            error_cls=AssetDeployError,
        )
        try:
            payload = source.read_bytes()
            existed = dest.exists()
            prev_bytes: bytes | None = None
            prev_mode: int | None = None
            if existed:
                if dest.is_file():
                    prev_bytes = dest.read_bytes()
                    if prev_bytes == payload:
                        return dest
                prev_mode = stat.S_IMODE(dest.stat().st_mode)
        except OSError as exc:
            raise AssetDeployError(
                f"Failed to read bundled icon '{source}': {exc}"
            ) from exc
        _atomic_write_bytes(dest, payload, mode=0o644)
        if rollback_records is not None and not any(
            rec.path == dest for rec in rollback_records
        ):
            rollback_records.append(
                _DeployedAssetRecord(
                    path=dest,
                    existed=existed,
                    previous_bytes=prev_bytes,
                    previous_mode=prev_mode,
                )
            )
        return dest

    def ensure_bundled_icon(self, icon_value: str) -> Path | None:
        return self._deploy_bundled_icon(icon_value)

    def materialize_bundled_icons(self, actions: Sequence[Action]) -> list[Action]:
        updated: list[Action] = []
        for action in actions:
            deployed = self.ensure_bundled_icon(action.icon)
            if deployed is not None:
                updated.append(replace(action, icon=str(deployed)))
            else:
                updated.append(action)
        return updated

    def deploy_bundle(
        self,
        loaded: LoadedArchive,
        *,
        script_policies: Mapping[str, AssetConflictPolicy] | None = None,
        icon_policies: Mapping[str, AssetConflictPolicy] | None = None,
        default_script_policy: AssetConflictPolicy = AssetConflictPolicy.OVERWRITE,
        default_icon_policy: AssetConflictPolicy = AssetConflictPolicy.OVERWRITE,
        selected_action_ids: set[str] | None = None,
    ) -> DeployResult:
        home = self.home_dir
        icons_root = self.icons_dir
        scripts_root = self.scripts_dir
        script_policy_map = script_policies or {}
        icon_policy_map = icon_policies or {}

        validated_scripts: list[tuple[BundledScriptEntry, Path]] = []
        for s_entry in loaded.script_entries:
            target_path = _validate_destination_path(
                s_entry.rel_path,
                scripts_root,
                allow_subdirs=True,
                error_cls=AssetDeployError,
            )
            validated_scripts.append((s_entry, target_path))

        validated_icons: list[tuple[BundledIconEntry, Path]] = []
        for i_entry in loaded.icon_entries:
            target_path = _validate_destination_path(
                i_entry.filename,
                icons_root,
                allow_subdirs=False,
                error_cls=AssetDeployError,
            )
            validated_icons.append((i_entry, target_path))

        if selected_action_ids is not None:
            needed_scripts, needed_icons = referenced_archive_assets(
                loaded, selected_action_ids
            )
            validated_scripts = [
                item for item in validated_scripts if item[0].archive_path in needed_scripts
            ]
            validated_icons = [
                item for item in validated_icons if item[0].archive_path in needed_icons
            ]

        deployed_scripts: dict[str, Path] = {}
        script_rewrites: list[tuple[list[str], str, Path]] = []
        skipped_assets: list[str] = []
        deployed_icons: dict[str, Path] = {}
        icon_rewrites: dict[str, Path] = {}
        rollback_records: list[_DeployedAssetRecord] = []

        try:
            for s_entry, target_path in validated_scripts:
                policy = script_policy_map.get(s_entry.archive_path, default_script_policy)
                payload = loaded.script_payloads[s_entry.archive_path]

                final_path, wrote, rollback_rec = self._deploy_single_asset(
                    target_path, payload, policy=policy, mode=0o755
                )
                if rollback_rec is not None:
                    rollback_records.append(rollback_rec)
                deployed_scripts[s_entry.archive_path] = final_path
                if not wrote:
                    skipped_assets.append(s_entry.archive_path)
                script_rewrites.append(
                    (_script_aliases(s_entry), s_entry.rel_path, final_path)
                )

            for i_entry, target_path in validated_icons:
                if i_entry.archive_path in deployed_icons:
                    icon_rewrites[i_entry.portable_original] = deployed_icons[
                        i_entry.archive_path
                    ]
                    continue
                policy = icon_policy_map.get(i_entry.archive_path, default_icon_policy)
                payload = loaded.icon_payloads[i_entry.archive_path]

                final_path, wrote, rollback_rec = self._deploy_single_asset(
                    target_path, payload, policy=policy, mode=0o644
                )
                if rollback_rec is not None:
                    rollback_records.append(rollback_rec)
                deployed_icons[i_entry.archive_path] = final_path
                if not wrote:
                    skipped_assets.append(i_entry.archive_path)
                icon_rewrites[i_entry.portable_original] = final_path

            rewritten_actions: list[Action] = []
            for action in loaded.bundle.actions:
                if (
                    selected_action_ids is not None
                    and action.unique_id not in selected_action_ids
                ):
                    continue
                rewritten_actions.append(
                    self._rewrite_action_paths(
                        action,
                        home,
                        script_rewrites,
                        icon_rewrites,
                        rollback_records=rollback_records,
                    )
                )

            rewritten_disabled: list[DisabledActionRecord] = []
            for record in loaded.bundle.disabled_records:
                if (
                    selected_action_ids is not None
                    and record.action.unique_id not in selected_action_ids
                ):
                    continue
                rewritten_disabled.append(
                    DisabledActionRecord(
                        action=self._rewrite_action_paths(
                            record.action,
                            home,
                            script_rewrites,
                            icon_rewrites,
                            rollback_records=rollback_records,
                        ),
                        insert_after_id=record.insert_after_id,
                        relative_index=record.relative_index,
                    )
                )
        except BaseException as exc:
            try:
                _rollback_deployed_assets(rollback_records)
            except AssetDeployError as rb_exc:
                raise AssetDeployError(
                    f"Asset deployment failed ({exc}) and rollback failed: {rb_exc}"
                ) from exc
            raise

        return DeployResult(
            actions=rewritten_actions,
            disabled_records=rewritten_disabled,
            deployed_scripts=deployed_scripts,
            deployed_icons=deployed_icons,
            skipped_assets=skipped_assets,
            _rollback_records=rollback_records,
        )

    def _deploy_single_asset(
        self,
        target_path: Path,
        payload: bytes,
        *,
        policy: AssetConflictPolicy,
        mode: int,
    ) -> tuple[Path, bool, _DeployedAssetRecord | None]:
        if target_path.exists():
            if policy == AssetConflictPolicy.KEEP_EXISTING:
                return target_path, False, None
            if policy == AssetConflictPolicy.RENAME:
                renamed = _next_available_path(target_path)
                _atomic_write_bytes(renamed, payload, mode=mode)
                return renamed, True, _DeployedAssetRecord(path=renamed, existed=False)
            try:
                prev_bytes = target_path.read_bytes()
                prev_mode = stat.S_IMODE(target_path.stat().st_mode)
            except OSError as exc:
                raise AssetDeployError(
                    f"Failed to snapshot existing asset '{target_path}': {exc}"
                ) from exc
            _atomic_write_bytes(target_path, payload, mode=mode)
            return (
                target_path,
                True,
                _DeployedAssetRecord(
                    path=target_path,
                    existed=True,
                    previous_bytes=prev_bytes,
                    previous_mode=prev_mode,
                ),
            )
        _atomic_write_bytes(target_path, payload, mode=mode)
        return target_path, True, _DeployedAssetRecord(path=target_path, existed=False)

    def _rewrite_action_paths(
        self,
        action: Action,
        home_dir: Path,
        script_rewrites: list[tuple[list[str], str, Path]],
        icon_rewrites: dict[str, Path],
        *,
        rollback_records: list[_DeployedAssetRecord] | None = None,
    ) -> Action:
        command = action.command
        for aliases, rel_path, deployed_path in script_rewrites:
            raw_aliases = _raw_aliases_for_command(command, aliases)
            ordered_aliases = sorted(
                dict.fromkeys([*raw_aliases, *aliases]),
                key=len,
                reverse=True,
            )
            for alias in ordered_aliases:
                command = _replace_command_token(command, alias, str(deployed_path))
            command = _replace_bare_command_tokens(
                command, rel_path, str(deployed_path)
            )
        command = _expand_home_in_command(command, home_dir)

        icon = action.icon
        if icon in icon_rewrites:
            icon = str(icon_rewrites[icon])
        else:
            deployed_bundled = self._deploy_bundled_icon(
                icon, rollback_records=rollback_records
            )
            if deployed_bundled is not None:
                icon = str(deployed_bundled)
            else:
                icon = _expand_home_placeholders(icon, home_dir)

        return replace(action, command=command, icon=icon)
