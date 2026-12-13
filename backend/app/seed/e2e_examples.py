"""Localized examples shared by the scripted model and browser journeys."""

import json
from pathlib import Path

EXAMPLES = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
