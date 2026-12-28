"""The state Vigie's Google mirror shows (custom_components/vigie_alarm/core/google_mirror.py)."""

import pytest

from vigie_core.google_mirror import mirror_state  # noqa: E402 - loaded by conftest.py


@pytest.mark.parametrize("source,override,visitor,expected", [
    ("disarmed", None, False, "disarmed"),
    ("armed_night", None, False, "armed_away"),       # Google knows one arm level only
    ("armed_away", None, False, "armed_away"),
    ("armed_custom_bypass", None, False, "armed_away"),
    ("arming", None, False, "armed_away"),           # exit delay counts as armed
    ("disarming", None, False, "disarmed"),
    ("pending", None, False, "pending"),
    ("triggered", None, False, "triggered"),
    ("unavailable", None, False, None),
    ("unknown", None, False, None),
    (None, None, False, None),
    ("armed_away", None, True, "disarmed"),          # visitor mode: disarmed for Google
    ("armed_night", None, True, "disarmed"),
    ("arming", None, True, "disarmed"),
    ("disarmed", None, True, "disarmed"),
    ("triggered", None, True, "triggered"),          # never hidden
    ("pending", None, True, "pending"),
    ("unavailable", None, True, None),
    ("armed_away", "disarmed", False, "disarmed"),   # a disarm just asked: shown at once
    ("armed_away", "armed_away", True, "armed_away"),  # an arm just asked, visit not ended yet
    ("unavailable", "disarmed", False, "disarmed"),
])
def test_mirror_state(source, override, visitor, expected):
    assert mirror_state(source, override, visitor) == expected
