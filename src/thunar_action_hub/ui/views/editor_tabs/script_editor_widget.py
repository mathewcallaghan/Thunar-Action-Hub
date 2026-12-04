import os
import re
import tempfile
from pathlib import Path
from typing import Any, cast

from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

_TEMPLATES: tuple[tuple[str, str], ...] = (
    ("Bash (#!/usr/bin/env bash)", "#!/usr/bin/env bash"),
    ("Python 3 (#!/usr/bin/env python3)", "#!/usr/bin/env python3"),
    ("POSIX Shell (#!/bin/sh)", "#!/bin/sh"),
)
_SCRIPT_PARAM_BUTTONS: tuple[tuple[str, str], ...] = (
    ("%F", "All selected file paths"),
    ("%f", "First selected file path"),
    ("%d", "First file's directory"),
    ("%D", "All selected directories"),
    ("%n", "First selected filename"),
    ("%N", "All selected filenames"),
    ("%u", "First selected URI"),
    ("%U", "All selected URIs"),
)
_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


def slugify_script_name(raw: str) -> str:
    cleaned = _SLUG_RE.sub("_", raw.strip().lower()).strip("._-")
    return cleaned or "custom_script"


class ScriptEditorWidget(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(cast(Any, parent))
        self._filename_dirty = False
        self._loaded_rel_path: str | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        form = QFormLayout()
        self.filename_edit = QLineEdit(self)
        self.filename_edit.setPlaceholderText("e.g. convert_images or resize.py")
        self.filename_edit.textEdited.connect(self._on_filename_edited)

        self.params_edit = QLineEdit(self)
        self.params_edit.setPlaceholderText("Optional Thunar arguments (e.g. %F)")
        self.params_edit.setText("%F")

        param_row = QHBoxLayout()
        param_row.setContentsMargins(0, 2, 0, 2)
        param_row.setSpacing(6)
        for token, tip in _SCRIPT_PARAM_BUTTONS:
            btn = QPushButton(token, self)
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

        self.template_combo = QComboBox(self)
        for label, shebang in _TEMPLATES:
            self.template_combo.addItem(label, shebang)
        self.template_combo.currentIndexChanged.connect(self._on_template_changed)

        form.addRow("Script Name*:", self.filename_edit)
        form.addRow("Arguments:", self.params_edit)
        form.addRow("Insert Param:", param_row)
        form.addRow("Interpreter / Shebang:", self.template_combo)
        root.addLayout(form)

        exec_group = QGroupBox("Execution Options", self)
        exec_layout = QVBoxLayout(exec_group)
        exec_layout.setSpacing(4)

        self.run_in_terminal_cb = QCheckBox("Open in a terminal window", exec_group)
        self.run_in_terminal_cb.setToolTip(
            "Check this if your script produces text output you need to see."
        )

        self.pause_terminal_cb = QCheckBox("Keep window open after finished", exec_group)
        self.pause_terminal_cb.setToolTip(
            "Prevents the terminal window from closing automatically so you can read output."
        )
        self.pause_terminal_cb.setEnabled(False)

        self.require_admin_cb = QCheckBox(
            "Require administrator password (for system actions)",
            exec_group,
        )
        self.require_admin_cb.setToolTip(
            "Prompts for your administrator password before executing (uses pkexec)."
        )

        exec_layout.addWidget(self.run_in_terminal_cb)
        exec_layout.addWidget(self.pause_terminal_cb)
        exec_layout.addWidget(self.require_admin_cb)
        root.addWidget(exec_group)

        self.run_in_terminal_cb.toggled.connect(self._on_terminal_toggled)

        self.editor = QPlainTextEdit(self)
        mono = QFont("Monospace")
        mono.setStyleHint(QFont.StyleHint.TypeWriter)
        self.editor.setFont(mono)
        self.editor.setPlainText(f"{self.selected_shebang()}\n\n")
        root.addWidget(self.editor, stretch=1)

    def _on_filename_edited(self, _text: str) -> None:
        self._filename_dirty = True

    def _on_terminal_toggled(self, checked: bool) -> None:
        self.pause_terminal_cb.setEnabled(checked)
        if not checked:
            self.pause_terminal_cb.setChecked(False)

    def execution_options(self) -> tuple[bool, bool, bool]:
        """Return (run_in_terminal, pause_after_finish, require_admin)."""
        return (
            self.run_in_terminal_cb.isChecked(),
            self.pause_terminal_cb.isChecked(),
            self.require_admin_cb.isChecked(),
        )

    def set_execution_options(
        self,
        *,
        run_in_terminal: bool = False,
        pause_after_finish: bool = False,
        require_admin: bool = False,
    ) -> None:
        self.run_in_terminal_cb.setChecked(run_in_terminal)
        self.pause_terminal_cb.setEnabled(run_in_terminal)
        self.pause_terminal_cb.setChecked(pause_after_finish if run_in_terminal else False)
        self.require_admin_cb.setChecked(require_admin)

    def selected_shebang(self) -> str:
        raw: object = self.template_combo.currentData()
        return str(raw) if raw is not None else _TEMPLATES[0][1]

    def _on_template_changed(self, _index: int) -> None:
        text = self.editor.toPlainText()
        shebang = self.selected_shebang()
        if not text.strip():
            self.editor.setPlainText(f"{shebang}\n\n")
            return
        lines = text.splitlines()
        known_shebangs = {s for _, s in _TEMPLATES}
        if lines and lines[0].strip() in known_shebangs:
            rest = "\n".join(lines[1:])
            self.editor.setPlainText(f"{shebang}\n{rest}" if rest else f"{shebang}\n\n")

    def insert_param(self, token: str) -> None:
        current = self.params_edit.text()
        if current and not current.endswith((" ", "\t")):
            self.params_edit.insert(f" {token}")
        else:
            self.params_edit.insert(token)
        self.params_edit.setFocus()

    def set_suggested_name(
        self,
        name: str,
        *,
        force: bool = False,
        scripts_dir: Path | None = None,
    ) -> None:
        if force or not self._filename_dirty:
            base_slug = slugify_script_name(name)
            final_name = base_slug
            if scripts_dir is not None and self._loaded_rel_path is None:
                orig_stem = Path(base_slug).stem
                suffix = Path(base_slug).suffix
                idx = 1
                cand = scripts_dir / final_name
                while cand.exists() or cand.is_symlink():
                    idx += 1
                    final_name = f"{orig_stem}_{idx}{suffix}" if suffix else f"{base_slug}_{idx}"
                    cand = scripts_dir / final_name
            self.filename_edit.setText(final_name)

    def set_duplicate_target(self, rel_name: str) -> None:
        self._filename_dirty = True
        self._loaded_rel_path = None
        self.filename_edit.setText(rel_name)

    def load_script(
        self,
        rel_name: str,
        *,
        scripts_dir: Path,
        params: str = "",
    ) -> None:
        self._filename_dirty = True
        self._loaded_rel_path = rel_name
        self.filename_edit.setText(rel_name)
        self.params_edit.setText(params)
        target = scripts_dir / rel_name
        if target.is_file():
            text = target.read_text(encoding="utf-8", errors="replace")
            self.editor.setPlainText(text)
            first_line = text.splitlines()[0].lower() if text.splitlines() else ""
            if "python" in first_line:
                self.template_combo.setCurrentIndex(1)
            elif first_line.strip() == "#!/bin/sh":
                self.template_combo.setCurrentIndex(2)
            else:
                self.template_combo.setCurrentIndex(0)
        else:
            self.editor.setPlainText(f"{self.selected_shebang()}\n\n")

    def relative_script_name(self) -> str:
        return self.filename_edit.text().strip()

    def command_params(self) -> str:
        return " ".join(self.params_edit.text().split())

    def would_overwrite_existing(self, scripts_dir: Path) -> Path | None:
        rel = self.relative_script_name()
        if not rel or self._loaded_rel_path == rel:
            return None
        target = (scripts_dir / rel).resolve(strict=False)
        if target.exists() or target.is_symlink():
            return target
        return None

    def validate(self, scripts_dir: Path) -> tuple[Path | None, str | None]:
        rel = self.relative_script_name()
        if not rel:
            return None, "Script filename is required."
        if "\x00" in rel or "\\" in rel or rel.startswith("/") or ":" in rel.split("/", 1)[0]:
            return None, "Script filename contains unsafe path characters."
        segments = rel.split("/")
        if any(seg in {"", ".", ".."} for seg in segments):
            return None, "Script filename must be a valid relative path inside managed scripts."
        root = scripts_dir.resolve(strict=False)
        target = (scripts_dir / rel).resolve(strict=False)
        if target == root or not target.is_relative_to(root):
            return None, "Script path escapes the managed scripts directory."
        if not self.editor.toPlainText().strip():
            return None, "Script contents cannot be empty."
        return target, None

    def save_script(self, scripts_dir: Path) -> Path:
        target, error = self.validate(scripts_dir)
        if error is not None or target is None:
            raise ValueError(error or "Invalid script.")

        content = self.editor.toPlainText()
        if not content.lstrip().startswith("#!"):
            content = f"{self.selected_shebang()}\n{content}"
        if not content.endswith("\n"):
            content += "\n"

        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            fd, tmp_name = tempfile.mkstemp(
                dir=target.parent,
                prefix=f".tmp_{target.name}_",
            )
            tmp_path = Path(tmp_name)
            os.close(fd)
            with open(tmp_path, "w", encoding="utf-8") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_path, 0o755)
            os.replace(tmp_path, target)
            tmp_path = None
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
        return target
