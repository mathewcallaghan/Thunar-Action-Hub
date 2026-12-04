import re
import shlex
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from thunar_action_hub.config import expand_user_path_token, get_managed_scripts_dir
from thunar_action_hub.core.auditor import _is_explicit_path
from thunar_action_hub.storage.deployer import _scan_shell_words
from thunar_action_hub.ui.theme import is_dark_palette, status_colors
from thunar_action_hub.ui.views.editor_tabs.script_editor_widget import (
    ScriptEditorWidget,
    slugify_script_name,
)

_THUNAR_PARAM_RE = re.compile(r"%(?:[fFdDnNuU]|%)")
_THUNAR_PARAMS: tuple[tuple[str, str], ...] = (
    ("%f", "First selected file path"),
    ("%F", "All selected file paths"),
    ("%d", "First file's directory"),
    ("%D", "All selected directories"),
    ("%n", "First selected filename"),
    ("%N", "All selected filenames"),
    ("%u", "First selected URI"),
    ("%U", "All selected URIs"),
    ("%%", "Literal percent sign"),
)
_SHELL_OPERATOR_TOKEN_RE = re.compile(r"^[;|&<>]+$")
_DIRECT_INTERPRETERS = frozenset({"bash", "dash", "sh", "zsh", "python", "python3"})
_SHELL_META_CHARS = frozenset("'\"\\$`();&|*?![]{}<>~")
_EXO_TERMINAL_RE = re.compile(r"^exo-open\s+--launch\s+TerminalEmulator\s+(.+)$")
_XFCE_TERM_X_RE = re.compile(r"^xfce4-terminal\s+-x\s+(.+)$")
_XFCE_TERM_E_RE = re.compile(r'^xfce4-terminal\s+-e\s+(?:"(.*)"|\'(.*)\'|(.+))$')
_BASH_C_RE = re.compile(r"^(?:bash|sh)\s+-c\s+'(.*)'$")
_READ_PAUSE_RE = re.compile(r";\s*(?:echo\s*;?\s*)?read\s+-n\s+1.*$")
_DOUBLE_QUOTE_UNESCAPE_RE = re.compile(r'\\(["\\])')


def _unwrap_bash_pause(inner: str) -> tuple[bool, str]:
    bash_match = _BASH_C_RE.match(inner)
    if bash_match is None:
        return False, inner
    sub_cmd = bash_match.group(1).strip()
    pause_term = bool(_READ_PAUSE_RE.search(sub_cmd))
    if pause_term:
        sub_cmd = _READ_PAUSE_RE.sub("", sub_cmd).strip()
    return pause_term, sub_cmd.replace("'\\''", "'").strip()


def _unwrap_terminal_command(command: str) -> tuple[bool, bool, str]:
    exo_match = _EXO_TERMINAL_RE.match(command)
    if exo_match is not None:
        inner = exo_match.group(1).strip()
        pause_term, unwrapped = _unwrap_bash_pause(inner)
        return True, pause_term, unwrapped

    xfce_x_match = _XFCE_TERM_X_RE.match(command)
    if xfce_x_match is not None:
        inner = xfce_x_match.group(1).strip()
        pause_term, unwrapped = _unwrap_bash_pause(inner)
        return True, pause_term, unwrapped

    xfce_e_match = _XFCE_TERM_E_RE.match(command)
    if xfce_e_match is not None:
        dq_inner = xfce_e_match.group(1)
        sq_inner = xfce_e_match.group(2)
        bare_inner = xfce_e_match.group(3)
        if dq_inner is not None:
            inner = _DOUBLE_QUOTE_UNESCAPE_RE.sub(r"\1", dq_inner).strip()
        elif sq_inner is not None:
            inner = sq_inner.replace("'\\''", "'").strip()
        else:
            inner = (bare_inner or "").strip()
        pause_term, unwrapped = _unwrap_bash_pause(inner)
        return True, pause_term, unwrapped

    return False, False, command


def _format_param_tokens(command: str, start_tok_idx: int) -> str:
    raw_spans = _scan_shell_words(command)
    if start_tok_idx >= len(raw_spans):
        return ""
    param_pieces: list[str] = []
    for _s, _e, raw_word in raw_spans[start_tok_idx:]:
        if (
            len(raw_word) >= 2
            and raw_word.startswith('"')
            and raw_word.endswith('"')
            and any(c in raw_word for c in ("$", "`"))
        ):
            param_pieces.append(raw_word)
        else:
            try:
                decoded = shlex.split(raw_word)
                tok_val = decoded[0] if len(decoded) == 1 else raw_word
            except ValueError:
                tok_val = raw_word
            param_pieces.append(shlex.quote(tok_val))
    return " ".join(param_pieces)


def _needs_shell_quoting(token: str) -> bool:
    return any(ch.isspace() or ch in _SHELL_META_CHARS for ch in token)


def _format_managed_dir_prefix(scripts_dir: Path) -> str:
    home = Path.home()
    for dir_cand, home_cand in (
        (scripts_dir, home),
        (scripts_dir.resolve(strict=False), home.resolve(strict=False)),
    ):
        if dir_cand == home_cand:
            return "~"
        if dir_cand.is_relative_to(home_cand):
            return f"~/{dir_cand.relative_to(home_cand).as_posix()}"
    return str(scripts_dir)


def _relative_to_roots(
    candidate: Path,
    roots: Sequence[Path],
) -> tuple[Path, str] | None:
    resolved_cand = candidate.resolve(strict=False)
    has_parent_ref = ".." in candidate.parts
    for root in roots:
        pairs = (
            ((resolved_cand, root.resolve(strict=False)),)
            if has_parent_ref
            else ((candidate, root), (resolved_cand, root.resolve(strict=False)))
        )
        for cand_p, root_p in pairs:
            if cand_p != root_p and cand_p.is_relative_to(root_p):
                return root, cand_p.relative_to(root_p).as_posix()
    return None


class CommandScriptTab(QWidget):
    def __init__(
        self,
        *,
        scripts_dir: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(cast(Any, parent))
        self._scripts_dir = scripts_dir
        self._build_ui()

    @property
    def managed_scripts_dir(self) -> Path:
        return (
            self._scripts_dir
            if self._scripts_dir is not None
            else get_managed_scripts_dir()
        )

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        mode_row = QHBoxLayout()
        self.external_radio = QRadioButton("System / External Command", self)
        self.managed_radio = QRadioButton("Managed Script", self)
        mode_row.addWidget(self.external_radio)
        mode_row.addWidget(self.managed_radio)
        mode_row.addStretch(1)
        root.addLayout(mode_row)

        self.mode_stack = QStackedWidget(self)
        root.addWidget(self.mode_stack, stretch=1)

        # Page 0: System / External Command
        external_page = QWidget(self.mode_stack)
        external_layout = QFormLayout(external_page)
        self.command_edit = QLineEdit(external_page)
        mono = QFont("Monospace")
        mono.setStyleHint(QFont.StyleHint.TypeWriter)
        self.command_edit.setFont(mono)
        self.command_edit.textChanged.connect(self._update_command_hint)

        param_row = QHBoxLayout()
        param_row.setContentsMargins(0, 2, 0, 2)
        param_row.setSpacing(6)
        for token, tip in _THUNAR_PARAMS:
            btn = QPushButton(token, external_page)
            btn.setToolTip(tip)
            btn.setMinimumWidth(44)
            btn.setMinimumHeight(28)
            btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
            btn.setStyleSheet(
                "padding: 3px 6px; font-weight: 600; font-family: monospace;"
            )
            btn.clicked.connect(lambda _checked=False, tok=token: self.insert_param(tok))
            param_row.addWidget(btn)
        param_row.addStretch(1)

        warn_color = status_colors(dark=is_dark_palette(self))["not_executable"].name()
        self.command_hint_label = QLabel("", external_page)
        self.command_hint_label.setStyleSheet(f"color: {warn_color};")
        self.command_hint_label.setWordWrap(True)

        external_layout.addRow("Command*:", self.command_edit)
        external_layout.addRow("Insert:", param_row)
        external_layout.addRow("", self.command_hint_label)
        self.mode_stack.addWidget(external_page)

        # Page 1: Managed Script
        self.script_editor = ScriptEditorWidget(self.mode_stack)
        self.mode_stack.addWidget(self.script_editor)

        self.managed_radio.toggled.connect(self._on_mode_toggled)
        self.external_radio.setChecked(True)
        self.mode_stack.setCurrentIndex(0)

    def _on_mode_toggled(self, managed: bool) -> None:
        target = self.script_editor if managed else self.mode_stack.widget(0)
        self.mode_stack.setCurrentWidget(target)

    def is_managed_mode(self) -> bool:
        return self.managed_radio.isChecked()

    def set_managed_mode(self, enabled: bool) -> None:
        if enabled:
            self.managed_radio.setChecked(True)
            self.mode_stack.setCurrentWidget(self.script_editor)
        else:
            self.external_radio.setChecked(True)
            self.mode_stack.setCurrentIndex(0)

    def insert_param(self, token: str) -> None:
        self.command_edit.insert(token)
        self.command_edit.setFocus()

    def _update_command_hint(self, text: str) -> None:
        stripped = text.strip()
        if not stripped:
            self.command_hint_label.setText("")
            return
        try:
            shlex.split(stripped)
        except ValueError as exc:
            self.command_hint_label.setText(f"Warning: {exc}")
            return
        self.command_hint_label.setText("")

    def _find_managed_target(self, command: str) -> tuple[Path, str, str] | None:
        if not command.strip():
            return None
        managed_root = self.managed_scripts_dir
        home = Path.home().resolve(strict=False)
        roots: list[Path] = [managed_root]
        portable_root = home / ".local" / "share" / "thunar-action-hub" / "scripts"
        if portable_root not in roots:
            roots.append(portable_root)

        try:
            lexer = shlex.shlex(command, posix=True, punctuation_chars=";|&<>")
            lexer.whitespace_split = True
            tokens = list(lexer)
        except ValueError:
            return None

        if any(_SHELL_OPERATOR_TOKEN_RE.fullmatch(tok) for tok in tokens):
            return None

        for idx, raw_tok in enumerate(tokens):
            if idx > 1 or (idx == 1 and tokens[0] not in _DIRECT_INTERPRETERS):
                break
            cleaned = _THUNAR_PARAM_RE.sub("", raw_tok).strip()
            if not cleaned or cleaned.startswith("-"):
                continue
            if _is_explicit_path(cleaned):
                expanded = expand_user_path_token(cleaned, home)
                matched = _relative_to_roots(expanded, roots)
                if matched is not None:
                    matched_root, rel = matched
                    params = _format_param_tokens(command, idx + 1)
                    return matched_root, rel, params
            elif idx == 0:
                candidate = (managed_root / cleaned).resolve(strict=False)
                resolved_root = managed_root.resolve(strict=False)
                if (
                    candidate != resolved_root
                    and candidate.is_relative_to(resolved_root)
                    and candidate.is_file()
                ):
                    rel = candidate.relative_to(resolved_root).as_posix()
                    params = _format_param_tokens(command, idx + 1)
                    return managed_root, rel, params
        return None

    def _unique_duplicate_script_name(
        self,
        orig_rel: str,
        *,
        suggested_name: str,
    ) -> str:
        orig_path = Path(orig_rel)
        suffix = orig_path.suffix
        parent = orig_path.parent
        if suggested_name.strip():
            stem = slugify_script_name(suggested_name)
            if suffix and stem.endswith(suffix):
                stem = stem[: -len(suffix)] or "custom_script"
        else:
            stem = f"{orig_path.stem}_copy"

        scripts_dir = self.managed_scripts_dir
        idx = 1
        while True:
            cand_stem = stem if idx == 1 else f"{stem}_{idx}"
            cand_name = f"{cand_stem}{suffix}"
            rel_cand = (
                (parent / cand_name).as_posix()
                if parent != Path(".")
                else cand_name
            )
            if rel_cand != orig_rel and not (scripts_dir / rel_cand).exists():
                return rel_cand
            idx += 1

    def set_command(
        self,
        command: str,
        *,
        suggested_name: str = "",
        duplicate_mode: bool = False,
    ) -> None:
        run_in_term, pause_term, raw_command = _unwrap_terminal_command(command.strip())
        req_admin = False
        if raw_command.startswith("pkexec "):
            req_admin = True
            raw_command = raw_command[7:].strip()

        self.script_editor.set_execution_options(
            run_in_terminal=run_in_term,
            pause_after_finish=pause_term,
            require_admin=req_admin,
        )

        self.command_edit.setText(command)
        self._update_command_hint(command)
        match = self._find_managed_target(raw_command)
        if match is not None:
            matched_root, rel_name, params = match
            target_root = (
                self.managed_scripts_dir
                if (self.managed_scripts_dir / rel_name).is_file()
                else matched_root
            )
            self.script_editor.load_script(
                rel_name,
                scripts_dir=target_root,
                params=params,
            )
            if duplicate_mode:
                copy_rel = self._unique_duplicate_script_name(
                    rel_name,
                    suggested_name=suggested_name,
                )
                self.script_editor.set_duplicate_target(copy_rel)
            self.set_managed_mode(True)
            return

        self.set_managed_mode(False)
        if suggested_name:
            self.script_editor.set_suggested_name(suggested_name, force=True)
        found_params = [m.group(0) for m in _THUNAR_PARAM_RE.finditer(command)]
        if found_params:
            self.script_editor.params_edit.setText(" ".join(found_params))

    def set_suggested_name(self, name: str) -> None:
        if name.strip():
            self.script_editor.set_suggested_name(
                name, scripts_dir=self.managed_scripts_dir
            )

    def would_overwrite_existing_script(self) -> Path | None:
        if self.is_managed_mode():
            return self.script_editor.would_overwrite_existing(self.managed_scripts_dir)
        return None

    def validate(self) -> str | None:
        if self.is_managed_mode():
            _, err = self.script_editor.validate(self.managed_scripts_dir)
            return err
        if not self.command_edit.text().strip():
            return "Command is required."
        return None

    def format_managed_command(self) -> str:
        rel_name = self.script_editor.relative_script_name()
        prefix = _format_managed_dir_prefix(self.managed_scripts_dir)
        raw_path = f"{prefix}/{rel_name}"
        if raw_path.startswith("~/"):
            suffix = raw_path[2:]
            if _needs_shell_quoting(suffix):
                if not any(ch in suffix for ch in ('"', "$", "`", "\\")):
                    raw_path = f'"$HOME/{suffix}"'
                else:
                    raw_path = f"~/{shlex.quote(suffix)}"
        elif _needs_shell_quoting(raw_path):
            raw_path = shlex.quote(raw_path)
        params = self.script_editor.command_params()
        core_cmd = f"{raw_path} {params}" if params else raw_path

        run_in_term, pause_term, req_admin = self.script_editor.execution_options()
        if req_admin:
            core_cmd = f"pkexec {core_cmd}"

        if run_in_term:
            if pause_term:
                pause_snippet = '; echo; read -n 1 -s -r -p "Press any key to close..."'
                escaped_for_bash = f"{core_cmd}{pause_snippet}".replace("'", "'\\''")
                return f"exo-open --launch TerminalEmulator bash -c '{escaped_for_bash}'"
            return f"exo-open --launch TerminalEmulator {core_cmd}"

        return core_cmd

    def resolve_command_and_save_script(self) -> str:
        if self.is_managed_mode():
            self.script_editor.save_script(self.managed_scripts_dir)
            return self.format_managed_command()
        return self.command_edit.text().strip()
