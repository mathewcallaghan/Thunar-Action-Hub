import importlib
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from copy import deepcopy
from pathlib import Path
from typing import Any
from xml.parsers import expat

from thunar_action_hub.config import get_system_uca_xml_candidates, get_uca_xml_path
from thunar_action_hub.core.models import ACTION_TYPES, Action, generate_unique_id

XML_NAMESPACE = "http://www.w3.org/XML/1998/namespace"
XML_LANG_ATTR = f"{{{XML_NAMESPACE}}}lang"
_ACTION_TYPE_SET = frozenset(ACTION_TYPES)
_KNOWN_TAGS = frozenset(
    {
        "icon",
        "name",
        "unique-id",
        "command",
        "description",
        "range",
        "patterns",
        "submenu",
        "startup-notify",
        *ACTION_TYPES,
    }
)


class UcaParseError(Exception):
    """Raised when uca.xml is malformed or cannot be serialized safely."""


def _load_defusedxml() -> tuple[Any, type[BaseException]] | None:
    try:
        det = importlib.import_module("defusedxml.ElementTree")
        dcommon = importlib.import_module("defusedxml.common")
    except ImportError:
        return None
    exc_cls = getattr(dcommon, "DefusedXmlException", None)
    if not isinstance(exc_cls, type) or not issubclass(exc_cls, BaseException):
        return None
    return det, exc_cls


_DEFUSED_XML = _load_defusedxml()


def _parse_xml_root(xml_text: str) -> ET.Element:
    if _DEFUSED_XML is not None:
        det, defused_exc = _DEFUSED_XML
        try:
            root = det.fromstring(
                xml_text,
                forbid_dtd=False,
                forbid_entities=True,
                forbid_external=True,
            )
        except (ET.ParseError, defused_exc) as exc:
            raise UcaParseError(f"Malformed uca.xml: {exc}") from exc
        if not isinstance(root, ET.Element):
            raise UcaParseError("Malformed uca.xml: invalid root element")
        return root

    checker = expat.ParserCreate()

    def _reject_entity(*_args: object, **_kwargs: object) -> None:
        raise UcaParseError("Malformed uca.xml: Entity declarations are forbidden")

    def _reject_external(*_args: object, **_kwargs: object) -> int:
        raise UcaParseError("Malformed uca.xml: External entities are forbidden")

    checker.EntityDeclHandler = _reject_entity
    checker.UnparsedEntityDeclHandler = _reject_entity
    checker.ExternalEntityRefHandler = _reject_external

    try:
        checker.Parse(xml_text, True)
        return ET.fromstring(xml_text)
    except (expat.ExpatError, ET.ParseError) as exc:
        raise UcaParseError(f"Malformed uca.xml: {exc}") from exc


def _clean_extra_element(element: ET.Element) -> str:
    cloned = deepcopy(element)
    cloned.tail = None
    return ET.tostring(cloned, encoding="unicode").strip()


def _extract_lang(element: ET.Element) -> str | None:
    if XML_LANG_ATTR in element.attrib:
        return element.attrib[XML_LANG_ATTR]
    return element.attrib.get("xml:lang") or element.attrib.get("lang")


class UcaParser:
    def parse_file(self, path: Path | None = None) -> list[Action]:
        if path is not None:
            target = path
        else:
            user_uca = get_uca_xml_path()
            if user_uca.exists():
                target = user_uca
            else:
                candidates = get_system_uca_xml_candidates()
                if not candidates:
                    return []
                target = candidates[0]
        if not target.exists():
            return []
        try:
            content = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise UcaParseError(f"Failed to read '{target}': {exc}") from exc
        return self.parse_string(content)

    def parse_string(self, xml_text: str) -> list[Action]:
        if not xml_text.strip():
            return []
        root = _parse_xml_root(xml_text)

        if root.tag != "actions":
            raise UcaParseError(f"Expected <actions> root element, got <{root.tag}>")

        actions: list[Action] = []
        for child in root:
            if child.tag != "action":
                continue
            actions.append(self._parse_action_element(child))
        return actions

    def _parse_action_element(self, elem: ET.Element) -> Action:
        unique_id = ""
        name = ""
        icon = ""
        command = ""
        description = ""
        patterns = "*"
        has_patterns = False
        submenu = ""
        item_range = ""
        startup_notify = False
        action_types: list[str] = []
        localized_names: dict[str, str] = {}
        localized_descriptions: dict[str, str] = {}
        extra_elements: list[str] = []

        for child in elem:
            tag = child.tag
            text = child.text or ""

            if tag == "unique-id":
                unique_id = text.strip()
            elif tag == "icon":
                icon = text
            elif tag == "name":
                lang = _extract_lang(child)
                if lang:
                    localized_names[lang] = text
                else:
                    name = text
            elif tag == "command":
                command = text
            elif tag == "description":
                lang = _extract_lang(child)
                if lang:
                    localized_descriptions[lang] = text
                else:
                    description = text
            elif tag == "patterns":
                patterns = text
                has_patterns = True
            elif tag == "submenu":
                submenu = text
            elif tag == "range":
                item_range = text
            elif tag == "startup-notify":
                startup_notify = True
            elif tag in _ACTION_TYPE_SET:
                if tag not in action_types:
                    action_types.append(tag)
            elif tag not in _KNOWN_TAGS:
                extra_elements.append(_clean_extra_element(child))

        if not unique_id:
            unique_id = generate_unique_id()
        if not has_patterns:
            patterns = "*"

        return Action(
            unique_id=unique_id,
            name=name,
            icon=icon,
            command=command,
            description=description,
            patterns=patterns,
            action_types=action_types,
            submenu=submenu,
            range=item_range,
            startup_notify=startup_notify,
            localized_names=localized_names,
            localized_descriptions=localized_descriptions,
            extra_elements=extra_elements,
            enabled=True,
        )

    def serialize(
        self,
        actions: Sequence[Action],
        *,
        include_disabled: bool = False,
    ) -> str:
        root = ET.Element("actions")
        for action in actions:
            if not include_disabled and not action.enabled:
                continue
            root.append(self._build_action_element(action))

        ET.indent(root, space="    ")
        body = ET.tostring(root, encoding="unicode")
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE actions SYSTEM "uca.dtd">\n'
            f"{body}\n"
        )

    def _build_action_element(self, action: Action) -> ET.Element:
        elem = ET.Element("action")

        icon_el = ET.SubElement(elem, "icon")
        icon_el.text = action.icon

        name_el = ET.SubElement(elem, "name")
        name_el.text = action.name

        for lang, value in action.localized_names.items():
            loc_name = ET.SubElement(elem, "name", {XML_LANG_ATTR: lang})
            loc_name.text = value

        uid_el = ET.SubElement(elem, "unique-id")
        uid_el.text = action.unique_id or generate_unique_id()

        cmd_el = ET.SubElement(elem, "command")
        cmd_el.text = action.command

        desc_el = ET.SubElement(elem, "description")
        desc_el.text = action.description

        for lang, value in action.localized_descriptions.items():
            loc_desc = ET.SubElement(elem, "description", {XML_LANG_ATTR: lang})
            loc_desc.text = value

        if action.range:
            range_el = ET.SubElement(elem, "range")
            range_el.text = action.range

        patterns_el = ET.SubElement(elem, "patterns")
        patterns_el.text = action.patterns

        if action.submenu:
            submenu_el = ET.SubElement(elem, "submenu")
            submenu_el.text = action.submenu

        if action.startup_notify:
            ET.SubElement(elem, "startup-notify")

        for action_type in action.action_types:
            if action_type in _ACTION_TYPE_SET:
                ET.SubElement(elem, action_type)

        for raw_extra in action.extra_elements:
            try:
                extra_el = _parse_xml_root(raw_extra)
            except UcaParseError as exc:
                raise UcaParseError(
                    f"Malformed extra XML element in action '{action.unique_id}': {exc}"
                ) from exc
            extra_el.tail = None
            elem.append(extra_el)

        return elem
