from __future__ import annotations

import pytest

from app.agent_runtime.builder_v3.default_appearance import default_appearance

PINNED = [
    ("00000000-0000-0000-0000-000000000000", "#dba877", "none"),
    ("00000000-0000-0000-0000-000000000003", "#68c9a6", "bowtie"),
    ("ffffffff-ffff-ffff-ffff-ffffffffffff", "#dba877", "none"),
    ("00000000-0000-9e38-17f0-f903fb5f7c15", "#dba877", "none"),
    ("00000000-0001-3c70-2fe1-f207f6bef82a", "#a9bd76", "none"),
    ("00000000-0001-daa8-47d2-eb0bf21e743f", "#b098ce", "bowtie"),
    ("00000000-0002-78e0-5fc3-e40fed7df054", "#68c9a6", "none"),
    ("00000000-0003-1718-77b4-dd13e8dd6c69", "#68c9a6", "bowtie"),
    ("00000000-0003-b550-8fa5-d617e43ce87e", "#b098ce", "bowtie"),
    ("00000000-0004-5388-a796-cf1bdf9c6493", "#a9bd76", "none"),
    ("00000000-0004-f1c0-bf87-c81fdafbe0a8", "#74b8ca", "bowtie"),
    ("00000000-0005-8ff8-d778-c123d65b5cbd", "#b098ce", "none"),
]


@pytest.mark.parametrize(("session_id", "tint", "neck"), PINNED)
def test_session_default_matches_the_package_default(session_id: str, tint: str, neck: str):
    assert default_appearance(session_id) == {
        "tint": tint,
        "shape": "normal",
        "top": "sprout",
        "head": "none",
        "face": "none",
        "neck": neck,
        "hand": "none",
    }
