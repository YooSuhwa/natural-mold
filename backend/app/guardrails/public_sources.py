"""Keep temporary download credentials out of public web evidence."""

from __future__ import annotations

import re
from collections.abc import Mapping
from urllib.parse import unquote

from langchain_core.messages import ToolMessage

PUBLIC_WEB_TOOLS = frozenset(
    {
        "research_search",
        "web_scraper",
        "web_search",
        "tavily_search",
        "google_search_web",
        "google_search_news",
        "google_search_image",
        "naver_search_blog",
        "naver_search_news",
        "naver_search_image",
        "naver_search_shop",
        "naver_search_local",
    }
)
_SIGNED = re.compile(
    r"(?:^|[?&#;\s])(?:x-(?:amz|goog)-(?:credential|security-token|signature)"
    r"|awsaccesskeyid|googleaccessid|access_token|refresh_token)="
    r"|(?:[?&](?:sig|signature)=)(?=[^ \t\r\n]+)",
    re.IGNORECASE | re.ASCII,
)
OMITTED = "인증 정보가 있는 자료를 제외했습니다. 다른 공개 출처를 사용하세요."


def has_signed_link(value: object) -> bool:
    if isinstance(value, str):
        if _SIGNED.search(value):
            return True
        if "%" in value:
            decoded = unquote(value)
            return decoded != value and _SIGNED.search(decoded) is not None
    elif isinstance(value, Mapping):
        return any(has_signed_link(k) or has_signed_link(v) for k, v in value.items())
    elif isinstance(value, (list, tuple)):
        return any(has_signed_link(v) for v in value)
    return False


def public_text(text: str) -> str:
    if not has_signed_link(text):
        return text
    return "\n".join(OMITTED if has_signed_link(line) else line for line in text.split("\n"))


def safe_tool_result(message: ToolMessage) -> ToolMessage:
    if not (has_signed_link(message.content) or has_signed_link(message.artifact)):
        return message
    return message.model_copy(update={"content": OMITTED, "artifact": None})
