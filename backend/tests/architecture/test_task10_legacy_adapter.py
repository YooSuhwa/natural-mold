from pathlib import Path

import pytest

from scripts import task10_root_artifact_io as io
from scripts import task10_root_authority as auth
from tests.architecture import task10_authority_fixtures as fx


def test_registered_legacy_adapter(tmp_path: Path) -> None:
    fixture = fx.register_private_baseline(tmp_path / "private")
    chain = auth.validate_authority(fixture.root)
    registered = auth.resolve_role(chain, "I1_AUTHORITY_BASELINE", "r7_plan")
    path = fixture.root / registered["path"]
    legacy = {"path": str(path), "sha256": registered["sha256"], "bytes": registered["bytes"]}
    adapted = auth.adapt_registered_legacy(chain, legacy, "I1_AUTHORITY_BASELINE", "r7_plan")
    assert adapted == registered
    with pytest.raises(io.ArtifactIOError, match="legacy_tuple_not_registered"):
        io.adapt_legacy_tuple(fixture.root, legacy, "source", registered)
