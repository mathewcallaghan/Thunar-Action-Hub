import os
import re
import tempfile
from pathlib import Path

from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from thunar_action_hub.config import get_managed_scripts_dir
from thunar_action_hub.ui.theme import is_dark_palette, status_colors

_TEMPLATES: tuple[tuple[str, str], ...] = (
    ("Bash (#!/usr/bin/env bash)", "#!/usr/bin/env bash"),
    ("Python 3 (#!/usr/bin/env python3)", "#!/usr/bin/env python3"),
)
_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _slugify_script_name(raw: str) -> str:
    cleaned = _SLUG_RE.sub("_", raw.strip().lower()).strip("._-")
    return cleaned or "custom_script"


class ScriptEditorDialog(QDialog):
    def __init__(
        self,
        *,
        scripts_dir: Path | None = None,
        script_path: Path | None = None,
        suggested_name: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._scripts_dir = (
            scripts_dir if scripts_dir is not None else get_managed_scripts_dir()
        )
        self._script_path = script_path
        self._saved_path: Path | None = None

        self.setWindowTitle(
            "Edit Managed Script" if script_path is not None else "Create Managed Script"
        )
        self.resize(640, 480)
        self._build_ui()
        self._populate(suggested_name)

    @property
    def saved_path(self) -> Path | None:
        return self._saved_path

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        form = QFormLayout()

        self.filename_edit = QLineEdit(self)
        self.filename_edit.setPlaceholderText("e.g. convert_images or resize.py")
        self.template_combo = QComboBox(self)
        for label, shebang in _TEMPLATES:
            self.template_combo.addItem(label, shebang)

        form.addRow("Script Name:", self.filename_edit)
        form.addRow("Interpreter / Shebang:", self.template_combo)
        root.addLayout(form)

        self.editor = QPlainTextEdit(self)
        mono = QFont("Monospace")
        mono.setStyleHint(QFont.StyleHint.TypeWriter)
        self.editor.setFont(mono)
        root.addWidget(self.editor, stretch=1)

        err_color = status_colors(dark=is_dark_palette(self))["missing"].name()
        self.validation_label = QLabel("", self)
        self.validation_label.setStyleSheet(f"color: {err_color};")
        self.validation_label.setWordWrap(True)
        root.addWidget(self.validation_label)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self.template_combo.currentIndexChanged.connect(self._on_template_changed)

    def _populate(self, suggested_name: str) -> None:
        scripts_root = self._scripts_dir.resolve(strict=False)
        if self._script_path is not None:
            resolved = self._script_path.resolve(strict=False)
            if resolved.is_relative_to(scripts_root):
                rel = resolved.relative_to(scripts_root).as_posix()
            else:
                rel = self._script_path.name
            self.filename_edit.setText(rel)
            self.filename_edit.setReadOnly(True)
            if self._script_path.is_file():
                text = self._script_path.read_text(encoding="utf-8", errors="replace")
                self.editor.setPlainText(text)
                if "python" in (text.splitlines()[0].lower() if text.splitlines() else ""):
                    self.template_combo.setCurrentIndex(1)
            else:
                self.editor.setPlainText(f"{self.selected_shebang()}\n\n")
            return

        self.filename_edit.setText(_slugify_script_name(suggested_name))
        self.editor.setPlainText(f"{self.selected_shebang()}\n\n")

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

    def validate(self) -> tuple[Path | None, str | None]:
        rel = self.filename_edit.text().strip()
        if not rel:
            return None, "Script filename is required."
        if "\x00" in rel or "\\" in rel or rel.startswith("/") or ":" in rel.split("/", 1)[0]:
            return None, "Script filename contains unsafe path characters."
        segments = rel.split("/")
        if any(seg in {"", ".", ".."} for seg in segments):
            return None, "Script filename must be a valid relative path inside managed scripts."
        root = self._scripts_dir.resolve(strict=False)
        target = (self._scripts_dir / rel).resolve(strict=False)
        if target == root or not target.is_relative_to(root):
            return None, "Script path escapes the managed scripts directory."
        if not self.editor.toPlainText().strip():
            return None, "Script contents cannot be empty."
        return target, None

    def accept(self) -> None:
        target, error = self.validate()
        if error is not None or target is None:
            self.validation_label.setText(error or "Invalid script.")
            return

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
        except OSError as exc:
            self.validation_label.setText(f"Failed to save script: {exc}")
            return
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)

        self.validation_label.setText("")
        self._saved_path = target
        super().accept()
