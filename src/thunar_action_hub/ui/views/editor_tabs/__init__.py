"""Modular tab and editor widgets for ActionEditorDialog."""

from thunar_action_hub.ui.views.editor_tabs.appearance_conditions_tab import (
    AppearanceConditionsTab,
    AppearanceData,
)
from thunar_action_hub.ui.views.editor_tabs.basic_info_tab import (
    BasicInfoData,
    BasicInfoTab,
)
from thunar_action_hub.ui.views.editor_tabs.command_script_tab import CommandScriptTab
from thunar_action_hub.ui.views.editor_tabs.script_editor_widget import ScriptEditorWidget

__all__ = [
    "AppearanceConditionsTab",
    "AppearanceData",
    "BasicInfoData",
    "BasicInfoTab",
    "CommandScriptTab",
    "ScriptEditorWidget",
]
