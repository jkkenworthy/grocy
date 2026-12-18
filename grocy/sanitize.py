"""Allow-list HTML sanitizer for rich text fields (descriptions etc.)."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser

ALLOWED_TAGS = {
    "div", "b", "strong", "i", "em", "u", "a", "iframe", "ul", "ol", "li", "p", "br", "span", "img", "table",
    "tbody", "tr", "td", "th", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6",
}
VOID_TAGS = {"br", "img"}
GLOBAL_ATTRS = {"style", "class", "id"}
TAG_ATTRS = {
    "a": {"href", "title", "target"},
    "iframe": {"src", "width", "height", "frameborder"},
    "img": {"width", "height", "alt", "src"},
    "table": {"border", "width"},
}
URL_ATTRS = {"href", "src"}
ALLOWED_CSS = {
    "font", "font-size", "font-weight", "font-style", "font-family", "text-decoration", "padding-left", "color",
    "background-color", "text-align", "width", "height",
}
_SAFE_URL = re.compile(r"^(https?:|data:image/|/|#|[^:]*$)", re.I)


def _clean_style(value: str) -> str:
    out = []
    for decl in value.split(";"):
        if ":" not in decl:
            continue
        prop, val = decl.split(":", 1)
        prop = prop.strip().lower()
        if prop in ALLOWED_CSS and "expression" not in val.lower() and "url(" not in val.lower():
            out.append(f"{prop}: {val.strip()}")
    return "; ".join(out)


class _Sanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.open: list[str] = []
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip_depth += 1
            return
        if tag not in ALLOWED_TAGS or self.skip_depth:
            return
        parts = [tag]
        allowed = GLOBAL_ATTRS | TAG_ATTRS.get(tag, set())
        for name, value in attrs:
            name = name.lower()
            if name not in allowed or value is None:
                continue
            if name in URL_ATTRS and not _SAFE_URL.match(value.strip()):
                continue
            if name == "style":
                value = _clean_style(value)
                if not value:
                    continue
            parts.append(f'{name}="{html.escape(value, quote=True)}"')
        self.out.append("<" + " ".join(parts) + ">")
        if tag not in VOID_TAGS:
            self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag in self.open and tag not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if tag in self.open and not self.skip_depth:
            while self.open:
                t = self.open.pop()
                self.out.append(f"</{t}>")
                if t == tag:
                    break

    def handle_data(self, data):
        if not self.skip_depth:
            self.out.append(html.escape(data, quote=False))


def sanitize_html(value: str) -> str:
    if not value or ("<" not in value and "&" not in value):
        return value
    parser = _Sanitizer()
    parser.feed(value)
    parser.close()
    out = "".join(parser.out) + "".join(f"</{t}>" for t in reversed(parser.open))
    # Like the PHP version: keep a few special chars unescaped for plain text fields
    return out.replace("&amp;", "&").replace("&gt;", ">").replace("&lt;", "<")


def sanitize_body(body: dict) -> dict:
    return {k: sanitize_html(v) if isinstance(v, str) else v for k, v in body.items()}
