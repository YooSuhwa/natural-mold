from typing import Final, Literal

OfficeShape = Literal[
    "normal",
    "tall",
    "chubby",
    "mini",
]

OfficeTop = Literal[
    "sprout",
    "flower",
    "antenna",
    "top-clover",
    "top-ginkgo",
    "top-fern",
    "top-lotus-leaf",
    "top-maple",
    "top-bells",
    "top-sunflower",
    "none",
]

OfficeHead = Literal[
    "none",
    "mailcap",
    "headphones",
    "hardhat",
    "beret",
    "crown",
    "ribbon",
    "beanie",
    "party",
    "chef",
    "tassel-square",
]

OfficeFace = Literal[
    "none",
    "glasses",
    "sunglasses",
    "monocle",
    "heart",
    "halfmoon",
    "labshield",
    "lapidary",
    "stage-mic",
]

OfficeNeck = Literal[
    "none",
    "bowtie",
    "scarf",
    "tie",
    "bell",
    "library-pass",
    "film-camera",
    "field-binoculars",
    "postal-satchel",
    "watercolour-apron",
    "clinic-stethoscope",
    "pocket-watch",
]

OfficeHand = Literal[
    "none",
    "book",
    "mug",
    "wrench",
    "magnifier",
    "pencil",
    "pea-pod-cushion",
    "leaf-coaster",
    "field-journal",
    "fountain-pen",
    "paint-palette",
    "pocket-cassette",
    "wooden-stamp",
    "folding-rule",
    "tape-cutter",
    "trail-map",
    "sealed-letter",
    "pocket-compass",
    "stage-mic",
    "brass-bell",
    "sand-timer",
]

TINT_PRESETS: Final = (
    "#5fd6b4",
    "#4cc3c9",
    "#8fd36a",
    "#7cbcf0",
    "#b49ce0",
    "#ffaf85",
    "#f6a3c6",
    "#f0d264",
    "#9aa3ad",
)

EMPLOYEE_TINTS: Final = (
    "#68c9a6",
    "#74b8ca",
    "#a9bd76",
    "#dba877",
    "#b098ce",
    "#efa8ad",
)

ITEM_LABELS: Final[dict[str, dict[str, tuple[str, str]]]] = {
    "top": {
        "sprout": ("새싹", "office"),
        "flower": ("꽃", "office"),
        "antenna": ("안테나", "office"),
        "top-clover": ("네잎클로버", "marker"),
        "top-ginkgo": ("은행잎", "marker"),
        "top-fern": ("고사리", "marker"),
        "top-lotus-leaf": ("이슬 맺힌 연잎", "marker"),
        "top-maple": ("가을 단풍잎", "marker"),
        "top-bells": ("은방울꽃", "marker"),
        "top-sunflower": ("해바라기", "marker"),
    },
    "head": {
        "mailcap": ("우편모자", "office"),
        "headphones": ("헤드폰", "office"),
        "hardhat": ("안전모", "office"),
        "beret": ("베레모", "office"),
        "crown": ("왕관", "office"),
        "ribbon": ("리본", "office"),
        "beanie": ("털모자", "office"),
        "party": ("고깔모자", "office"),
        "chef": ("셰프모자", "office"),
        "tassel-square": ("학사모", "work"),
    },
    "face": {
        "glasses": ("동그란 안경", "office"),
        "sunglasses": ("선글라스", "office"),
        "monocle": ("외눈 안경", "office"),
        "heart": ("하트 안경", "office"),
        "halfmoon": ("반달 독서경", "work"),
        "labshield": ("실험실 보안경", "work"),
        "lapidary": ("세공사 루페", "work"),
        "stage-mic": ("무대용 헤드 마이크", "work"),
    },
    "neck": {
        "bowtie": ("보타이", "office"),
        "scarf": ("목도리", "office"),
        "tie": ("넥타이", "office"),
        "bell": ("방울", "office"),
        "library-pass": ("도서관 출입증", "work"),
        "film-camera": ("필름 카메라", "work"),
        "field-binoculars": ("탐조 쌍안경", "work"),
        "postal-satchel": ("우편 배달 가방", "work"),
        "watercolour-apron": ("물감 앞치마", "work"),
        "clinic-stethoscope": ("청진기", "work"),
        "pocket-watch": ("회중시계", "work"),
    },
    "hand": {
        "book": ("책", "office"),
        "mug": ("머그컵", "office"),
        "wrench": ("렌치", "office"),
        "magnifier": ("돋보기", "office"),
        "pencil": ("연필", "office"),
        "pea-pod-cushion": ("완두 꼬투리 쿠션", "office"),
        "leaf-coaster": ("두 잎 펠트 컵받침", "office"),
        "field-journal": ("책갈피 수첩", "work"),
        "fountain-pen": ("잉크 만년필", "work"),
        "paint-palette": ("나무 팔레트", "work"),
        "pocket-cassette": ("포켓 카세트", "work"),
        "wooden-stamp": ("나무 도장", "work"),
        "folding-rule": ("접는 나무 자", "work"),
        "tape-cutter": ("테이프 커터", "work"),
        "trail-map": ("접이식 산책 지도", "work"),
        "sealed-letter": ("밀랍 봉인 편지", "work"),
        "pocket-compass": ("황동 나침반", "work"),
        "stage-mic": ("무대 마이크", "work"),
        "brass-bell": ("손잡이 종", "work"),
        "sand-timer": ("작은 모래시계", "work"),
    },
}

CAPTURE_VERSION: Final = 1

INCOMPATIBLE: Final[dict[str, tuple[str, ...]]] = {
    "head/headphones": ("face/stage-mic",),
    "face/stage-mic": ("head/headphones",),
}
