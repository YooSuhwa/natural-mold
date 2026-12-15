"""Shared identifiers for verified, format-specific publishing."""

from types import MappingProxyType

DOCUMENT_STUDIOS = MappingProxyType(
    {
        "xlsx-studio": "xlsx",
        "hwpx-studio": "hwpx",
        "pptx-studio": "pptx",
    }
)
