"""The SVG sanitiser: a whitelist; anything that can reach outside the document is refused."""
import pytest

from editz.svgsafe import MAX_ELEMENTS, SvgError, sanitize

NS = 'xmlns="http://www.w3.org/2000/svg"'


def svg(body: str, attrs: str = "") -> str:
    return f'<svg {NS} width="100" height="50" {attrs}>{body}</svg>'


def test_plain_shapes_text_and_gradients_pass():
    out = sanitize(svg('<defs><linearGradient id="g"><stop offset="0" stop-color="#fff"/></linearGradient>'
                       '<filter id="f"><feGaussianBlur stdDeviation="2"/></filter></defs>'
                       '<rect width="10" height="10" fill="url(#g)" filter="url(#f)"/>'
                       '<text x="5" y="20" font-family="Inter" font-size="12">hi &amp; bye</text>'
                       '<use href="#g"/>'))
    assert "<rect" in out and "url(#g)" in out and "hi &amp; bye" in out


def test_xml_declaration_comments_and_editor_metadata_are_dropped():
    text = ('<?xml version="1.0" encoding="UTF-8"?><!-- made in a tool -->'
            '<svg xmlns="http://www.w3.org/2000/svg" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" '
            'xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd" width="10" height="10">'
            '<sodipodi:namedview id="n"/><g inkscape:label="Layer 1"><rect width="1" height="1"/></g></svg>')
    out = sanitize(text)
    assert "namedview" not in out and "inkscape" not in out and "<rect" in out


@pytest.mark.parametrize("body,why", [
    ("<script>alert(1)</script>", "script"),
    ('<foreignObject><div xmlns="http://www.w3.org/1999/xhtml">x</div></foreignObject>', "foreignObject"),
    ('<image href="https://evil.example/x.png" width="1" height="1"/>', "image"),
    ("<style>@import url(https://evil.example/a.css);</style>", "style"),
    ('<rect width="1" height="1" onclick="alert(1)"/>', "onclick"),
    ('<rect width="1" height="1" onload="alert(1)"/>', "onload"),
    ('<rect width="1" height="1" style="fill:url(https://x)"/>', "style"),
    ('<rect width="1" height="1" fill="url(https://evil.example/p.svg#a)"/>', "outside"),
    ('<rect width="1" height="1" fill="url( file:///etc/passwd )"/>', "outside"),
    ('<use href="https://evil.example/a.svg#x"/>', "same-document"),
    ('<use xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="file:///etc/passwd"/>', "same-document"),
    ('<use href="javascript:alert(1)"/>', "same-document"),
    ('<animate attributeName="x" to="1"/>', "animate"),
    ('<set attributeName="x" to="1"/>', "set"),
    ('<blink/>', "blink"),
])
def test_dangerous_content_is_refused(body, why):
    with pytest.raises(SvgError, match=why):
        sanitize(svg(body))


def test_entities_and_doctype_are_refused():
    bomb = ('<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;">]>'
            f'<svg {NS}><text>&b;</text></svg>')
    with pytest.raises(SvgError, match="DOCTYPE"):
        sanitize(bomb)
    ext = f'<!DOCTYPE svg SYSTEM "file:///etc/passwd"><svg {NS}/>'
    with pytest.raises(SvgError, match="DOCTYPE"):
        sanitize(ext)
    with pytest.raises(SvgError, match="processing"):
        sanitize(f'<?xml-stylesheet href="https://x/a.css"?><svg {NS}/>')


def test_caps():
    with pytest.raises(SvgError, match="larger than"):
        sanitize(svg('<path d="' + "M0 0 " * 60000 + '"/>'))
    with pytest.raises(SvgError, match="more than"):
        sanitize(svg("<g/>" * (MAX_ELEMENTS + 5)))
    with pytest.raises(SvgError, match="deeper"):
        sanitize(svg("<g>" * 40 + "</g>" * 40))


def test_root_must_be_svg_and_well_formed():
    with pytest.raises(SvgError, match="root"):
        sanitize(f'<html {NS}/>')
    with pytest.raises(SvgError, match="well-formed"):
        sanitize("<svg><rect></svg>")
    with pytest.raises(SvgError):
        sanitize(b"<svg/>")  # type: ignore[arg-type]
