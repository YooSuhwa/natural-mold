"""Only reconstruct static, local report markup in the disposable print copy."""

import html
import re
from html.parser import HTMLParser


class StaticReport(HTMLParser):
    def __init__(self, resources: dict[str, str]):
        super().__init__()
        self.resources = resources
        self.assets: dict[str, str] = {}
        self.stack: list[str] = []
        self.content: list[str] = []
        self.words: list[str] = []

    def handle_starttag(self, tag, attrs):
        if (
            tag
            not in {
                "html",
                "head",
                "body",
                "title",
                "meta",
                "style",
                "div",
                "article",
                "section",
                "main",
                "header",
                "footer",
                "p",
                "br",
                "hr",
                "img",
                "table",
                "thead",
                "tbody",
                "tfoot",
                "tr",
                "td",
                "th",
                "caption",
                "span",
                "b",
                "i",
                "strong",
                "em",
                "u",
                "h1",
                "h2",
                "h3",
                "h4",
                "h5",
                "h6",
            }
            or len(self.stack) > 64
        ):
            raise ValueError("Unsupported print element")
        names = {k: v for k, v in attrs if v is not None}
        if len(names) != len(attrs):
            raise ValueError("Ambiguous attribute")
        if tag == "meta" and names != {"charset": "utf-8"}:
            raise ValueError("Unsupported metadata")
        if tag == "img":
            resource = self.resources.get(names.get("src", ""), "")
            mime, _, encoded = resource.partition(",")
            suffix = {"data:image/png;base64": "png", "data:image/jpeg;base64": "jpg"}[mime]
            filename = f"asset{len(self.assets)}.{suffix}"
            self.assets[filename] = encoded
            names["src"] = filename
        extra = {"meta": {"charset"}, "img": {"src", "alt", "width", "height"}}.get(tag, set())
        if set(names) - {"id", "class", "lang", "dir", "style"} - extra:
            raise ValueError("Unsupported print attribute")
        self.stylesheet(names.get("style", ""))
        attributes = "".join(f' {key}="{html.escape(value)}"' for key, value in names.items())
        self.content.append(f"<{tag}{attributes}>")
        if tag not in {"meta", "img", "br", "hr"}:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in {"meta", "img", "br", "hr"}:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack.pop() != tag:
            raise ValueError("Mismatched element")
        self.content.append(f"</{tag}>")

    @staticmethod
    def stylesheet(css: str):
        if re.search(r"[\\@<]|/\*|url\s*\(|image-set|expression|content\s*:", css, re.I):
            raise ValueError("Unsupported stylesheet")

    def handle_data(self, data):
        if self.stack and self.stack[-1] == "style":
            self.stylesheet(data)
            self.content.append(data)
        else:
            self.content.append(html.escape(data))
            if "title" not in self.stack:
                self.words.append(data)

    def prepare(self, data: bytes):
        try:
            self.feed(data.decode("utf-8-sig"))
            self.close()
        except AssertionError as exc:
            raise ValueError("Malformed HTML") from exc
        if self.stack or len(self.assets) > 8:
            raise ValueError("Incomplete HTML report")
        return (
            ("<!doctype html>" + "".join(self.content)).encode(),
            self.assets,
            "".join(self.words),
        )
