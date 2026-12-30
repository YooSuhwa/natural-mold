"""Shared identifiers for verified, format-specific publishing."""

from types import MappingProxyType

DOCUMENT_STUDIOS = MappingProxyType(
    {
        "xlsx-studio": "xlsx",
        "hwpx-studio": "hwpx",
        "pptx-studio": "pptx",
    }
)

STUDIO_LISTINGS = MappingProxyType(
    {
        "xlsx-studio": ("엑셀 스튜디오", "수식, 합계, 차트가 연결된 엑셀 분석표를 만듭니다."),
        "hwpx-studio": (
            "한글 스튜디오",
            "조사와 분석표로 한글 요약 3쪽 또는 공문서형 검토안 10쪽을 만듭니다.",
        ),
        "pptx-studio": (
            "발표 스튜디오",
            "분석표와 한글 보고서를 바탕으로 차트와 표를 편집할 수 있는 발표 자료를 만듭니다.",
        ),
    }
)
