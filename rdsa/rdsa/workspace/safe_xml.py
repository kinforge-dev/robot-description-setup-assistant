"""Parse XML from an unknown source: no DTD, no entities, no network, bounded size and depth.

expat refuses a document type declaration, which is where entities, external ones included,
would be declared, and builds the ElementTree tree in the same pass: the text is never handed to
a parser that would expand entities.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from xml.parsers import expat

from rdsa.workspace.errors import WorkspaceError
from rdsa.workspace.limits import Limits


class _Refused(Exception):
    def __init__(self, code: str, message: str, observed: object = None) -> None:
        super().__init__(message)
        self.code, self.message, self.observed = code, message, observed


def parse_xml(data: bytes, limits: Limits | None = None, entity: str | None = None) -> ET.Element:
    """The root element, or a WorkspaceError with XML_* code and the line of the problem."""
    limits = limits or Limits()
    if len(data) > limits.max_xml_bytes:
        raise WorkspaceError("XML_TOO_LARGE", "the XML file is larger than allowed", entity=entity,
                             expected=limits.max_xml_bytes, observed=len(data), unit="byte",
                             next_action="Inspect a smaller file.")
    # "}" as ElementTree's own parser uses it: a namespaced name becomes "{uri}name".
    parser = expat.ParserCreate(namespace_separator="}")
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.buffer_text = True
    parser.ordered_attributes = False
    builder = ET.TreeBuilder()
    depth = [0, 0]  # now, elements so far

    def fix(name: str) -> str:
        return "{" + name if "}" in name else name

    def start(name: str, attributes: dict[str, str]) -> None:
        depth[0] += 1
        depth[1] += 1
        if depth[0] > limits.max_xml_depth:
            raise _Refused("XML_TOO_DEEP", "the XML nests deeper than allowed", depth[0])
        if depth[1] > limits.max_xml_elements:
            raise _Refused("XML_TOO_LARGE", "the XML has more elements than allowed", depth[1])
        builder.start(fix(name), {fix(k): v for k, v in attributes.items()})

    def end(name: str) -> None:
        depth[0] -= 1
        builder.end(fix(name))

    def doctype(*_args: object) -> None:
        raise _Refused("XML_DOCTYPE_FORBIDDEN",
                       "the XML declares a document type, which could define entities")

    def external(*_args: object) -> int:
        raise _Refused("XML_DOCTYPE_FORBIDDEN", "the XML refers to an external entity")

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = builder.data
    parser.StartDoctypeDeclHandler = doctype
    parser.EntityDeclHandler = doctype
    parser.ExternalEntityRefHandler = external
    try:
        parser.Parse(data, True)
    except _Refused as refused:
        raise WorkspaceError(refused.code, refused.message, entity=entity,
                             observed=refused.observed,
                             evidence=f"line {parser.CurrentLineNumber}",
                             next_action="Remove the document type declaration and entities, "
                                         "or expand them with a trusted tool first."
                             if refused.code == "XML_DOCTYPE_FORBIDDEN"
                             else "Inspect a smaller file.") from None
    except expat.ExpatError as error:
        raise WorkspaceError("XML_MALFORMED",
                             f"not well-formed XML: {expat.ErrorString(error.code)}",
                             entity=entity, evidence=f"line {error.lineno}, column {error.offset}",
                             next_action="Fix the XML at that line.") from None
    return builder.close()
