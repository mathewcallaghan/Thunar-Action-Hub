from pathlib import Path

import pytest

from thunar_action_hub.core import uca_parser
from thunar_action_hub.core.models import ACTION_TYPES, Action
from thunar_action_hub.core.uca_parser import UcaParseError, UcaParser

DISTRO_SAMPLE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE actions [
  <!ELEMENT actions (action)*>
]>
<actions>
    <action>
        <icon>utilities-terminal</icon>
        <name>Open Terminal Here</name>
        <name xml:lang="de">Terminal hier öffnen</name>
        <name xml:lang="fr">Ouvrir un terminal ici</name>
        <unique-id>1700000000000000-1</unique-id>
        <command>exo-open --working-directory %f --launch TerminalEmulator</command>
        <description>Example for a custom action</description>
        <description xml:lang="de">Beispiel für eine benutzerdefinierte Aktion</description>
        <range>1-5</range>
        <patterns>*</patterns>
        <submenu>System/Tools</submenu>
        <startup-notify/>
        <directories/>
        <image-files/>
        <upper>-1</upper>
        <custom-meta flag="yes">kept</custom-meta>
    </action>
</actions>
"""


def test_missing_uca_xml_returns_empty_without_creating_file(
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "thunar_action_hub.core.uca_parser.get_system_uca_xml_candidates",
        list,
    )
    parser = UcaParser()
    uca_path = xdg_config_home / "Thunar" / "uca.xml"
    assert not uca_path.exists()
    assert parser.parse_file() == []
    assert not uca_path.exists()


def test_parse_file_falls_back_to_system_default_without_modifying_user_config(
    tmp_path: Path,
    xdg_config_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sys_dir_1 = tmp_path / "xdg_sys_1"
    sys_dir_2 = tmp_path / "xdg_sys_2"
    (sys_dir_1 / "Thunar").mkdir(parents=True)
    (sys_dir_2 / "Thunar").mkdir(parents=True)

    sys_uca_1 = sys_dir_1 / "Thunar" / "uca.xml"
    sys_uca_2 = sys_dir_2 / "Thunar" / "uca.xml"
    sys_uca_1.write_text(DISTRO_SAMPLE_XML, encoding="utf-8")
    sys_uca_2.write_text(
        UcaParser().serialize([Action(unique_id="sys-2", name="Fallback Two", command="ls")]),
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_DIRS", f"{sys_dir_1}:{sys_dir_2}")

    user_uca = xdg_config_home / "Thunar" / "uca.xml"
    assert not user_uca.exists()

    parser = UcaParser()
    actions = parser.parse_file()
    assert len(actions) == 1
    assert actions[0].unique_id == "1700000000000000-1"
    assert actions[0].name == "Open Terminal Here"
    assert not user_uca.exists()
    assert not user_uca.parent.exists()

    assert parser.parse_file(user_uca) == []

    user_uca.parent.mkdir(parents=True)
    user_uca.write_text(
        parser.serialize([Action(unique_id="user-1", name="User Action", command="echo hi")]),
        encoding="utf-8",
    )
    user_actions = parser.parse_file()
    assert [a.unique_id for a in user_actions] == ["user-1"]


def test_parse_distro_xml_preserves_localized_fields_doctype_and_extras(
    xdg_config_home: Path,
) -> None:
    uca_path = xdg_config_home / "Thunar" / "uca.xml"
    uca_path.parent.mkdir(parents=True)
    uca_path.write_text(DISTRO_SAMPLE_XML, encoding="utf-8")

    parser = UcaParser()
    actions = parser.parse_file()
    assert len(actions) == 1
    act = actions[0]
    assert act.unique_id == "1700000000000000-1"
    assert act.name == "Open Terminal Here"
    assert act.localized_names == {
        "de": "Terminal hier öffnen",
        "fr": "Ouvrir un terminal ici",
    }
    assert act.description == "Example for a custom action"
    assert act.localized_descriptions == {
        "de": "Beispiel für eine benutzerdefinierte Aktion",
    }
    assert act.submenu == "System/Tools"
    assert act.range == "1-5"
    assert act.startup_notify is True
    assert act.action_types == ["directories", "image-files"]
    assert act.extra_elements == ["<upper>-1</upper>", '<custom-meta flag="yes">kept</custom-meta>']


def test_serialize_and_round_trip_preserves_xml_lang_and_filters_disabled() -> None:
    parser = UcaParser()
    original = parser.parse_string(DISTRO_SAMPLE_XML)
    disabled = Action(
        unique_id="1700000000000000-2",
        name="Disabled Action",
        command="echo nope",
        enabled=False,
    )

    xml_out = parser.serialize([original[0], disabled])
    assert xml_out.startswith(
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE actions SYSTEM "uca.dtd">\n'
    )
    assert 'xml:lang="de"' in xml_out
    assert "ns0:" not in xml_out
    assert "Disabled Action" not in xml_out

    round_tripped = parser.parse_string(xml_out)
    assert round_tripped == original

    with_disabled = parser.serialize([original[0], disabled], include_disabled=True)
    assert len(parser.parse_string(with_disabled)) == 2


def test_parse_assigns_missing_uid_defaults_patterns_and_handles_all_types() -> None:
    type_tags = "".join(f"<{t}/>" for t in ACTION_TYPES)
    xml_text = (
        "<actions><other-ignored/>"
        f"<action><name>Bare</name><command>ls</command>{type_tags}</action>"
        "</actions>"
    )
    parser = UcaParser()
    actions = parser.parse_string(xml_text)
    assert len(actions) == 1
    assert actions[0].unique_id != ""
    assert actions[0].patterns == "*"
    assert actions[0].action_types == list(ACTION_TYPES)
    assert parser.parse_string("   ") == []


def test_malformed_xml_and_bad_extra_elements_raise_parse_error(tmp_path: Path) -> None:
    parser = UcaParser()
    with pytest.raises(UcaParseError):
        parser.parse_string("<actions><action></actions>")

    with pytest.raises(UcaParseError):
        parser.parse_string("<wrongroot/>")

    bad_file = tmp_path / "uca.xml"
    bad_file.write_bytes(b"\xff\xfe<actions/>")
    with pytest.raises(UcaParseError):
        parser.parse_file(bad_file)

    bad_extra = Action(name="Bad", command="ls", extra_elements=["<unclosed>"])
    with pytest.raises(UcaParseError):
        parser.serialize([bad_extra])


def test_parse_xml_with_doctype_header() -> None:
    xml_with_doctype = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE actions SYSTEM "actions.dtd">
<actions>
    <action>
        <icon>utilities-terminal</icon>
        <name>Terminal</name>
        <unique-id>1700000000000000-42</unique-id>
        <command>exo-open --launch TerminalEmulator</command>
        <patterns>*</patterns>
        <directories/>
    </action>
</actions>
"""
    actions = UcaParser().parse_string(xml_with_doctype)
    assert len(actions) == 1
    assert actions[0].unique_id == "1700000000000000-42"
    assert actions[0].name == "Terminal"


def test_parse_xml_rejects_entity_expansion(monkeypatch: pytest.MonkeyPatch) -> None:
    entity_xml = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE actions [
  <!ENTITY test "expanded_payload">
]>
<actions>
    <action>
        <name>&test;</name>
        <command>echo &test;</command>
    </action>
</actions>
"""
    xxe_xml = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE actions [
  <!ENTITY secret SYSTEM "file:///etc/passwd">
]>
<actions>
    <action>
        <name>&secret;</name>
        <command>echo ok</command>
    </action>
</actions>
"""
    parser = UcaParser()
    with pytest.raises(UcaParseError):
        parser.parse_string(entity_xml)
    with pytest.raises(UcaParseError):
        parser.parse_string(xxe_xml)

    # Fallback stdlib expat parser also rejects entity declarations when defusedxml is absent.
    monkeypatch.setattr(uca_parser, "_DEFUSED_XML", None)
    with pytest.raises(UcaParseError):
        parser.parse_string(entity_xml)
    with pytest.raises(UcaParseError):
        parser.parse_string(xxe_xml)
