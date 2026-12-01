import os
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

from thunar_action_hub.config import get_managed_scripts_dir
from thunar_action_hub.core.auditor import _is_explicit_path
from thunar_action_hub.ui.theme import is_dark_palette, status_colors
from thunar_action_hub.ui.views.editor_tabs.script_editor_widget import ScriptEditorWidget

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
_PORTABLE_MANAGED_PREFIX = "~/.local/share/thunar-action-hub/scripts"


def _expand_token(token: str, home: Path) -> Path:
    if token.startswith("~/"):
        return home / token[2:]
    if token.startswith("$HOME/"):
        return home / token[6:]
    if token.startswith("${HOME}/"):
        return home / token[8:]
    return Path(os.path.expandvars(token)).expanduser()


def _relative_to_roots(candidate: Path, roots: Sequence[Path]) -> str | None:
    resolved_cand = candidate.resolve(strict=False)
    for root in roots:
        for cand_p, root_p in ((candidate, root), (resolved_cand, root.resolve(strict=False))):
            if cand_p != root_p and cand_p.is_relative_to(root_p):
                return cand_p.relative_to(root_p).as_posix()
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

    def _find_managed_target(self, command: str) -> tuple[str, str] | None:
        if not command.strip():
            return None
        managed_root = self.managed_scripts_dir
        home = Path.home().resolve(strict=False)
        roots: list[Path] = [managed_root]
        portable_root = home / ".local" / "share" / "thunar-action-hub" / "scripts"
        if portable_root not in roots:
            roots.append(portable_root)

        try:
            tokens = shlex.split(command)
        except ValueError:
            tokens = command.split()

        for idx, raw_tok in enumerate(tokens):
            cleaned = _THUNAR_PARAM_RE.sub("", raw_tok).strip()
            if not cleaned or cleaned.startswith("-"):
                continue
            if _is_explicit_path(cleaned) or cleaned.startswith(
                ("$XDG_DATA_HOME/", "${XDG_DATA_HOME}/")
            ):
                expanded = _expand_token(cleaned, home)
                rel = _relative_to_roots(expanded, roots)
                if rel is not None:
                    params = " ".join(tokens[idx + 1 :])
                    return rel, params
            elif idx == 0:
                candidate = (managed_root / cleaned).resolve(strict=False)
                resolved_root = managed_root.resolve(strict=False)
                if (
                    candidate != resolved_root
                    and candidate.is_relative_to(resolved_root)
                    and candidate.is_file()
                ):
                    rel = candidate.relative_to(resolved_root).as_posix()
                    params = " ".join(tokens[idx + 1 :])
                    return rel, params
        return None

    def set_command(self, command: str, *, suggested_name: str = "") -> None:
        self.command_edit.setText(command)
        self._update_command_hint(command)
        match = self._find_managed_target(command)
        if match is not None:
            rel_name, params = match
            self.script_editor.load_script(
                rel_name,
                scripts_dir=self.managed_scripts_dir,
                params=params,
            )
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
            self.script_editor.set_suggested_name(name)

    def validate(self) -> str | None:
        if self.is_managed_mode():
            _, err = self.script_editor.validate(self.managed_scripts_dir)
            return err
        if not self.command_edit.text().strip():
            return "Command is required."
        return None

    def format_managed_command(self) -> str:
        rel_name = self.script_editor.relative_script_name()
        raw_path = f"{_PORTABLE_MANAGED_PREFIX}/{rel_name}"
        if any(ch.isspace() for ch in rel_name):
            raw_path = f'"{raw_path}"'
        params = self.script_editor.command_params()
        return f"{raw_path} {params}" if params else raw_path

    def resolve_command_and_save_script(self) -> str:
        if self.is_managed_mode():
            self.script_editor.save_script(self.managed_scripts_dir)
            return self.format_managed_command()
        return self.command_edit.text().strip()
