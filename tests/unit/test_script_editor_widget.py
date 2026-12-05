from PyQt6.QtWidgets import QApplication, QGroupBox, QPlainTextEdit

from thunar_action_hub.ui.views.editor_tabs.script_editor_widget import ScriptEditorWidget


def test_script_editor_execution_options_layout_and_tooltips(qapp: QApplication) -> None:
    assert qapp is not None
    widget = ScriptEditorWidget()

    groups = widget.findChildren(QGroupBox)
    assert len(groups) == 1
    exec_group = groups[0]
    assert exec_group.title() == "Execution Options"

    layout = widget.layout()
    assert layout is not None
    widgets = [layout.itemAt(i).widget() for i in range(layout.count())]
    assert widgets.index(exec_group) == 1
    assert isinstance(widgets[2], QPlainTextEdit)
    assert widgets[2] is widget.editor

    assert widget.run_in_terminal_cb.text() == "Open in a terminal window"
    assert (
        widget.run_in_terminal_cb.toolTip()
        == "Check this if your script produces text output you need to see."
    )
    assert widget.pause_terminal_cb.text() == "Keep window open after finished"
    assert (
        widget.pause_terminal_cb.toolTip()
        == "Prevents the terminal window from closing automatically so you can read output."
    )
    assert widget.require_admin_cb.text() == "Require administrator password (for system actions)"
    assert (
        widget.require_admin_cb.toolTip()
        == "Prompts for your administrator password before executing (uses pkexec)."
    )


def test_script_editor_execution_options_toggling_and_state_persistence(
    qapp: QApplication,
) -> None:
    assert qapp is not None
    widget = ScriptEditorWidget()

    assert widget.execution_options() == (False, False, False)
    assert not widget.run_in_terminal_cb.isChecked()
    assert not widget.pause_terminal_cb.isChecked()
    assert not widget.pause_terminal_cb.isEnabled()
    assert not widget.require_admin_cb.isChecked()

    widget.run_in_terminal_cb.setChecked(True)
    assert widget.pause_terminal_cb.isEnabled()
    widget.pause_terminal_cb.setChecked(True)
    widget.require_admin_cb.setChecked(True)
    assert widget.execution_options() == (True, True, True)

    widget.run_in_terminal_cb.setChecked(False)
    assert not widget.pause_terminal_cb.isEnabled()
    assert not widget.pause_terminal_cb.isChecked()
    assert widget.execution_options() == (False, False, True)

    widget.set_execution_options(
        run_in_terminal=True,
        pause_after_finish=True,
        require_admin=False,
    )
    assert widget.pause_terminal_cb.isEnabled()
    assert widget.execution_options() == (True, True, False)

    widget.set_execution_options(
        run_in_terminal=False,
        pause_after_finish=True,
        require_admin=True,
    )
    assert not widget.pause_terminal_cb.isEnabled()
    assert not widget.pause_terminal_cb.isChecked()
    assert widget.execution_options() == (False, False, True)
