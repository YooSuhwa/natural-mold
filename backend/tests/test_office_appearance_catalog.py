from typing import get_args

from app.schemas.office_appearance import OfficeAppearance
from app.schemas.office_appearance_catalog import (
    EMPLOYEE_TINTS,
    INCOMPATIBLE,
    ITEM_LABELS,
    TINT_PRESETS,
    OfficeFace,
    OfficeHand,
    OfficeHead,
    OfficeNeck,
    OfficeShape,
    OfficeTop,
)

PREVIOUS = {
    "shape": ("normal", "tall", "chubby", "mini"),
    "top": ("sprout", "flower", "antenna", "none"),
    "head": (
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
    ),
    "face": ("none", "glasses", "sunglasses", "monocle", "heart"),
    "neck": ("none", "bowtie", "scarf", "tie", "bell"),
    "hand": (
        "none",
        "book",
        "mug",
        "wrench",
        "magnifier",
        "pencil",
        "pea-pod-cushion",
        "leaf-coaster",
    ),
}


PORTED: dict[str, tuple[str, ...]] = {
    "shape": (),
    "top": (
        "top-clover",
        "top-ginkgo",
        "top-fern",
        "top-lotus-leaf",
        "top-maple",
        "top-bells",
        "top-sunflower",
        "top-tulip",
        "top-lavender",
        "top-cherries",
        "top-mandarin",
        "top-acorn",
        "top-peach",
        "top-strawberry",
        "top-windkey",
        "top-paper-crane",
        "top-pinwheel",
        "top-shell",
        "top-mushroom",
        "top-feather",
    ),
    "head": ("tassel-square",),
    "face": ("halfmoon", "labshield", "lapidary", "stage-mic"),
    "neck": (
        "library-pass",
        "film-camera",
        "field-binoculars",
        "postal-satchel",
        "watercolour-apron",
        "clinic-stethoscope",
        "pocket-watch",
    ),
    "hand": (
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
    ),
}

MADE: dict[str, tuple[str, ...]] = {
    "shape": (),
    "top": (),
    "head": (),
    "face": (),
    "neck": ("coin-pouch",),
    "hand": (
        "chart-board",
        "calculator",
        "globe",
        "padlock",
        "smartphone",
        "clipboard",
        "desk-calendar",
        "megaphone",
        "folded-newspaper",
        "laptop",
    ),
}

GENERAL: dict[str, tuple[str, ...]] = {
    "shape": (),
    "top": (),
    "head": (
        "sailor-cup",
        "ribbon-boater",
        "velvet-topper",
        "silk-alice",
        "sleeping-tassel",
        "field-cap",
        "rain-bucket",
        "ranger-hat",
        "polar-aviator",
        "swim-cap",
        "skate-helmet",
        "midnight-wizard",
        "paper-skiff",
        "towel-coils",
        "hare-bonnet",
        "dragon-bonnet",
    ),
    "face": (
        "aviator",
        "cateye",
        "browline",
        "honeycomb",
        "swim-goggles",
        "peach-petals",
        "orbital",
        "gingham-patch",
        "kitten-paint",
        "butterfly-clip",
    ),
    "neck": (
        "berry-kerchief",
        "tideline-collar",
        "petal-collar",
        "river-pearls",
        "desert-bolo",
        "comet-medal",
        "poppy-pin",
        "moon-locket",
        "climb-carabiner",
        "scallop-pendant",
        "honey-sling",
    ),
    "hand": (
        "paper-fan",
        "watering-can",
        "tulip-bouquet",
        "potted-succulent",
        "firefly-jar",
        "camp-lantern",
        "small-ukulele",
        "soft-serve",
        "wood-tambourine",
        "picnic-basket",
    ),
}

PORTED_CATEGORY = {"top": "marker", "head": "work", "face": "work", "neck": "work", "hand": "work"}


def expected_choices(slot: str) -> tuple[str, ...]:
    previous = PREVIOUS[slot]
    if previous[-1] == "none":
        return previous[:-1] + PORTED[slot] + MADE[slot] + GENERAL[slot] + ("none",)
    return previous + PORTED[slot] + MADE[slot] + GENERAL[slot]


def test_generated_choices_keep_the_previous_values_and_order() -> None:
    generated = {
        "shape": OfficeShape,
        "top": OfficeTop,
        "head": OfficeHead,
        "face": OfficeFace,
        "neck": OfficeNeck,
        "hand": OfficeHand,
    }
    assert {slot: get_args(kind) for slot, kind in generated.items()} == {
        slot: expected_choices(slot) for slot in PREVIOUS
    }
    for slot, kind in generated.items():
        assert OfficeAppearance.model_fields[slot].annotation is kind


def test_generated_colors_keep_the_client_order() -> None:
    assert TINT_PRESETS == (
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
    assert EMPLOYEE_TINTS == ("#68c9a6", "#74b8ca", "#a9bd76", "#dba877", "#b098ce", "#efa8ad")


def test_item_labels_cover_every_choice_except_none() -> None:
    for slot in ("top", "head", "face", "neck", "hand"):
        choices = tuple(choice for choice in expected_choices(slot) if choice != "none")
        assert tuple(ITEM_LABELS[slot]) == choices
        for item, (name, category) in ITEM_LABELS[slot].items():
            assert name
            if item in MADE[slot]:
                assert category == "work"
            elif item in GENERAL[slot]:
                assert category == "general"
            else:
                assert category == (PORTED_CATEGORY[slot] if item in PORTED[slot] else "office")


def test_incompatible_pairs_name_listed_items_on_both_sides() -> None:
    for key, others in INCOMPATIBLE.items():
        slot, item = key.split("/")
        assert item in ITEM_LABELS[slot]
        for other in others:
            other_slot, other_item = other.split("/")
            assert other_slot != slot
            assert other_item in ITEM_LABELS[other_slot]
            assert key in INCOMPATIBLE[other]
