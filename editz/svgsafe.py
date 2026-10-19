"""Untrusted SVG -> safe SVG: a whitelist of elements and attributes, nothing that can reach outside the file.

Every SVG editz renders (built-in templates, the user's own in the graphics library, anything an agent fills in)
goes through sanitize() first. Refused outright (SvgError naming the first problem):
- a DOCTYPE, ENTITY or any other `<!` declaration (no entity expansion, no external DTD), processing instructions;
- <script>, <foreignObject>, <image>, <style>, animation elements and anything else not on the element whitelist;
- event handlers (on*), the `style` attribute and any attribute not on the attribute whitelist;
- an href that is not a same-document reference (#id), and url(...) other than url(#id);
- more than MAX_BYTES of text, MAX_ELEMENTS elements, MAX_DEPTH nesting, or an attribute value over MAX_VALUE.
Comments and elements/attributes in foreign namespaces (Inkscape's sodipodi:, metadata) are dropped. The result is
re-serialised from the parsed tree, so what is rendered is exactly what was checked. resvg itself runs no scripts
and is given no resources directory, so nothing outside the document can be fetched either way.
"""
import re
import xml.etree.ElementTree as ET

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
MAX_BYTES = 256 * 1024
MAX_ELEMENTS = 2000
MAX_DEPTH = 32
MAX_VALUE = 100_000

ELEMENTS = frozenset("""
svg g defs title desc rect circle ellipse line polyline polygon path text tspan linearGradient radialGradient stop
clipPath mask filter feGaussianBlur feOffset feFlood feComposite feMerge feMergeNode feColorMatrix feDropShadow
feBlend use symbol
""".split())
FORBIDDEN = frozenset("script foreignObject image style iframe a animate animateMotion animateTransform set "
                      "audio video canvas feImage cursor font-face".split())
ATTRIBUTES = frozenset("""
id x y x1 y1 x2 y2 cx cy r rx ry fx fy width height d points transform viewBox preserveAspectRatio version
fill fill-opacity fill-rule stroke stroke-width stroke-opacity stroke-linecap stroke-linejoin stroke-dasharray
stroke-dashoffset stroke-miterlimit opacity visibility display paint-order
font-family font-size font-weight font-style letter-spacing word-spacing text-anchor dominant-baseline
alignment-baseline baseline-shift dx dy rotate textLength lengthAdjust
offset stop-color stop-opacity gradientUnits gradientTransform spreadMethod
clip-path clip-rule clipPathUnits mask maskUnits maskContentUnits
filter filterUnits primitiveUnits in in2 result stdDeviation flood-color flood-opacity operator k1 k2 k3 k4
type values mode href
""".split())
_URL = re.compile(r"url\s*\(", re.I)
_LOCAL_URL = re.compile(r"url\(\s*#[A-Za-z_][\w.-]*\s*\)")


class SvgError(ValueError):
    pass


def _local(tag: str) -> tuple[str | None, str]:
    if tag.startswith("{"):
        ns, _, name = tag[1:].partition("}")
        return ns, name
    return None, tag


def _check_value(where: str, name: str, value: str) -> None:
    if len(value) > MAX_VALUE:
        raise SvgError(f"{where}: attribute {name} is longer than {MAX_VALUE} characters")
    if _URL.search(_LOCAL_URL.sub("", value)):
        raise SvgError(f"{where}: {name} references something outside the document ({value[:60]!r}); "
                       "only url(#id) is allowed")
    if "javascript:" in value.lower() or "data:" in value.lower():
        raise SvgError(f"{where}: {name} has a javascript:/data: reference")


def _clean(el: ET.Element, depth: int, count: list[int]) -> None:
    if depth > MAX_DEPTH:
        raise SvgError(f"the SVG is nested deeper than {MAX_DEPTH} levels")
    for child in list(el):
        if not isinstance(child.tag, str):  # a comment or processing instruction kept by a custom parser
            el.remove(child)
            continue
        ns, name = _local(child.tag)
        if ns not in (None, SVG_NS):
            el.remove(child)  # editor metadata (sodipodi:namedview, rdf:RDF): not rendered
            continue
        if name in FORBIDDEN or name not in ELEMENTS:
            raise SvgError(f"element <{name}> is not allowed in an editz graphic")
        count[0] += 1
        if count[0] > MAX_ELEMENTS:
            raise SvgError(f"the SVG has more than {MAX_ELEMENTS} elements")
        _attrs(child, name)
        _clean(child, depth + 1, count)


def _attrs(el: ET.Element, name: str) -> None:
    for key in list(el.attrib):
        ns, attr = _local(key)
        value = el.attrib[key]
        if attr.lower().startswith("on"):
            raise SvgError(f"<{name}>: event handler {attr} is not allowed")
        if ns == XLINK_NS and attr == "href" or ns is None and attr == "href":
            if not re.fullmatch(r"#[A-Za-z_][\w.-]*", value.strip()):
                raise SvgError(f"<{name}>: href {value[:60]!r} is not a same-document reference (#id)")
            continue
        if ns is not None and ns != SVG_NS:
            del el.attrib[key]  # inkscape:label, sodipodi:..., xml:space
            continue
        if attr not in ATTRIBUTES:
            raise SvgError(f"<{name}>: attribute {attr} is not allowed in an editz graphic")
        _check_value(f"<{name}>", attr, value)


def sanitize(text: str) -> str:
    """Check and clean an SVG document (see the module docstring). Returns the cleaned SVG text."""
    if not isinstance(text, str):
        raise SvgError("an SVG must be text")
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise SvgError(f"the SVG is larger than {MAX_BYTES // 1024} KB")
    body = re.sub(r"^\ufeff?\s*<\?xml\s[^>]*\?>", "", text, count=1)
    stripped = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    if "<!" in stripped:
        raise SvgError("DOCTYPE, ENTITY and other <! declarations are not allowed in an SVG")
    if "<?" in stripped:
        raise SvgError("processing instructions are not allowed in an SVG")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as e:
        raise SvgError(f"not well-formed XML: {e}") from e
    ns, name = _local(root.tag)
    if name != "svg" or ns not in (None, SVG_NS):
        raise SvgError("the root element must be <svg>")
    _attrs(root, "svg")
    _clean(root, 1, [1])
    ET.register_namespace("", SVG_NS)
    ET.register_namespace("xlink", XLINK_NS)
    if ns is None:
        root.set("xmlns", SVG_NS)
    return ET.tostring(root, encoding="unicode")
