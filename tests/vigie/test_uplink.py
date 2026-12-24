"""Whether Drive answers (core/uplink.py), and the archives of what an outage held back."""

from datetime import timezone

import pytest

import vigie_core as E  # noqa: E402 - loaded by conftest.py
from vigie_core.clients import ApiError

CUT, SLOW, BUSY = ApiError(0, "x", "network"), ApiError(0, "x", "timeout"), ApiError(503, "x")
QUOTA, REFUSED = ApiError(429, "x"), ApiError(403, "x")


def test_down_after_three_failures_in_a_row_until_an_answer():
    u = E.Uplink()
    assert [u.failed(e, 10) for e in (CUT, SLOW)] == [False, False] and not u.down
    assert u.answered(11) is None  # one went through in between
    assert [u.failed(e, 20) for e in (CUT, SLOW, BUSY, CUT)] == [False, False, True, False] and u.down
    assert u.answered(80) == 60 and not u.down
    assert u.failed(CUT, 90) is False


@pytest.mark.parametrize("answer", [QUOTA, REFUSED])
def test_a_refusal_is_an_answer(answer):
    u = E.Uplink()
    assert not any(u.failed(e, 1) for e in (CUT, CUT, answer, CUT, CUT)) and not u.down


def test_the_pauses_grow_and_stay_bounded():
    assert [E.resend_pause(n, 0) for n in range(5)] == [10, 15, 30, 30, 30]
    assert [E.resend_pause(0, n) for n in range(1, 7)] == [30, 60, 120, 240, 300, 300]


def test_late_archives_newest_first_named_after_their_first_picture():
    items = [(3601, "/b.jpg"), (3600.5, "/a.jpg"), (3601, "/b.jpg"), (3950, "/c.jpg"), (3950, "/v.mp4")]
    assert E.late_chunks(items, timezone.utc) == [("late_19700101_010550.tar.gz", ["/c.jpg"]),
                                                  ("late_19700101_010000.tar.gz", ["/a.jpg", "/b.jpg"])]
