"""The visitor card: opt-in (how long its visit lasts: test_visit.py)."""

import copy

import vigie_core as E
from test_engine import RAW


def test_card_is_opt_in():
    assert not E.parse_config(RAW).visits.card  # whoever can fire the event silences the house: off by default
    raw = copy.deepcopy(RAW)
    raw["visits"] = {"card": True}
    assert E.parse_config(raw).visits.card
