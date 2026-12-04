"""Paced Room provider output with a synthetic address split across three chunks."""

ROOM_PROGRESS_MARKER = "E2E_ROOM_PROGRESSIVE_TEXT"
ROOM_PROGRESS_EMAIL = "fixture.progress@example.invalid"

# Each three-sentence chunk extends past the checked reader's right-context window.
# Put the split address near the end so approved progress is observable beforehand.
_SECTIONS = (
    "The cedar trail follows the edge of the valley.",
    "The alder trail begins beside the shaded meadow.",
    "The birch trail turns when it reaches the stream.",
    "The maple trail crosses the footbridge in the woods.",
    "The willow trail reaches the steps beside the pond.",
    "The hazel trail continues along the lower terrace.",
    "The aspen trail climbs the slope above the orchard.",
    "The linden trail stops at the clearing by the hill.",
    "The beech trail passes a small shelter by the grove.",
    "The elm trail returns along the path behind the garden.",
)
ROOM_PROGRESS_PARTS = (
    *((section + " ") * 3 for section in _SECTIONS),
    "The contact address is fixture.progress",
    "@example",
    ".invalid. The report is complete.",
)
ROOM_PROGRESS_EXPECTED = "".join(ROOM_PROGRESS_PARTS).replace(ROOM_PROGRESS_EMAIL, "[이메일]")
