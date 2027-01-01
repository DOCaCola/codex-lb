from __future__ import annotations

import json
from datetime import datetime

import pytest

from app.modules.quota_reset_announcements.feed_engine import post_comment
from app.modules.quota_reset_announcements.feed_providers import (
    FeedError,
    parse_codexreset,
    parse_feed,
    parse_nextreset,
    parse_tokenusage,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 19, 9, 0)
POST = "2134162240869916889"


def _body(document: dict) -> bytes:
    return json.dumps(document).encode()


def _evidence(role: str, post: str, at: str, *, url: str | None = None) -> dict:
    return {
        "role": role,
        "tier": "primary",
        "sourceUrl": url or f"https://x.com/thsottiaux/status/{post}",
        "publishedAt": at,
    }


def _event(lifecycle: str, evidence: list[dict], **fields: str | None) -> dict:
    return {"resetType": "automatic_global", "lifecycle": lifecycle, "revision": 2, "evidence": evidence, **fields}


def test_tokenusage_reports_fresh_posts_about_every_account():
    report = parse_tokenusage(
        _body(
            {
                "lastPolledAt": "2026-12-19T08:43:03.138Z",
                "resets": [
                    {
                        "postId": POST,
                        "url": f"https://x.com/i/status/{POST}",
                        "postedAt": "2026-12-19T05:41:43.000Z",
                        "detectedAt": "2026-12-19T05:42:08.037Z",
                        "resetType": "automatic",
                    },
                    {
                        "postId": "2131494304573215049",
                        "url": "https://x.com/i/status/2131494304573215049",
                        "postedAt": "2026-12-11T21:00:18.000Z",
                        "detectedAt": "2026-12-11T21:01:11.653Z",
                        "resetType": "automatic",
                    },
                    {
                        "postId": "2130000000000000000",
                        "url": "https://x.com/i/status/2130000000000000000",
                        "postedAt": "2026-12-19T06:00:00.000Z",
                        "detectedAt": "2026-12-19T06:00:30.000Z",
                        "resetType": "banked",
                    },
                ],
            }
        ),
        NOW,
    )

    assert report.data_at == datetime(2026, 12, 19, 8, 43, 3, 138000)
    assert [(signal.role, signal.post_id, signal.live) for signal in report.signals] == [
        ("sighting", POST, True),
        ("sighting", "2131494304573215049", False),
    ]
    assert report.signals[0].posted_at == datetime(2026, 12, 19, 5, 41, 43)


def test_codexreset_reports_the_deadline_and_text_of_its_post():
    signal = {
        "tweet_id": POST,
        "summary": "OK fine. Reset landing tomorrow by 4pm PST. https://t.co/iOBNi47gWr",
        "at": "2026-12-19T05:41:43.000Z",
        "url": f"https://x.com/thsottiaux/status/{POST}",
        "window": {"target_kind": "deadline", "target_at": "2026-12-20T00:00:00.000Z"},
    }

    (dated,) = parse_codexreset(
        _body({"updated_at": "2026-12-19T08:42:48.461Z", "official_signal": signal}), NOW
    ).signals
    (undated,) = parse_codexreset(_body({"official_signal": signal | {"window": None}}), NOW).signals

    assert (dated.role, dated.post_id, dated.live) == ("detail", POST, False)
    assert dated.expected_at == datetime(2026, 12, 20)
    assert dated.text is not None and post_comment(dated.text) == "OK fine. Reset landing tomorrow by 4pm PST."
    assert undated.expected_at is None
    assert parse_codexreset(_body({"official_signal": None}), NOW).signals == []


def test_nextreset_reports_each_post_of_a_reset_for_every_account():
    report = parse_nextreset(
        _body(
            {
                "dataAsOf": "2026-12-19T09:00:25.564Z",
                "events": [
                    _event(
                        "scheduled",
                        [
                            _evidence("announcement", POST, "2026-12-19T05:41:43.000Z"),
                            _evidence("timing_update", "2134200000000000000", "2026-12-19T07:00:00.000Z"),
                            _evidence("analysis", "2134200000000000001", "2026-12-19T07:10:00.000Z"),
                            _evidence("announcement", "0", "2026-12-19T07:20:00.000Z", url="https://example.com/post"),
                        ],
                        expectedAt="2026-12-20T00:00:00.000Z",
                        targetWindowText="tomorrow by 4pm PST",
                    ),
                    {
                        **_event(
                            "confirmed", [_evidence("announcement", "2130000000000000000", "2026-12-19T06:00:00.000Z")]
                        ),
                        "resetType": "banked",
                    },
                ],
            }
        ),
        NOW,
    )

    assert report.data_at == datetime(2026, 12, 19, 9, 0, 25, 564000)
    assert [(signal.role, signal.post_id, signal.announcing_post_id) for signal in report.signals] == [
        ("announcement", POST, POST),
        ("announcement", "2134200000000000000", POST),
    ]
    announcement, update = report.signals
    # The event's time and text come from its latest post.
    assert (announcement.superseded, announcement.expected_at, announcement.text) == (True, None, None)
    assert (update.superseded, update.updates_time) == (False, True)
    assert (update.expected_at, update.text) == (datetime(2026, 12, 20), "tomorrow by 4pm PST")
    for signal in report.signals:
        assert (signal.live, signal.expired) == (True, False)
        assert signal.announced_at == datetime(2026, 12, 19, 5, 41, 43)


def test_nextreset_reports_a_lapsed_announcement_and_a_confirmation_on_its_own():
    document = {
        "events": [
            _event(
                "confirmed",
                [_evidence("confirmation", "2131602423676641488", "2026-12-12T04:09:55.000Z")],
                expectedAt="2026-12-12T04:00:00.000Z",
                confirmedAt="2026-12-12T04:09:55.000Z",
            ),
            _event(
                "expired_unconfirmed",
                [_evidence("announcement", "2131494304573215049", "2026-12-11T21:00:18.000Z")],
                expectedAt="2026-12-12T04:00:00.000Z",
            ),
        ]
    }

    confirmation, announcement = parse_nextreset(_body(document), NOW).signals
    (pending, _) = parse_nextreset(_body(document), datetime(2026, 12, 12, 5, 0)).signals

    assert (confirmation.role, confirmation.announcing_post_id, confirmation.live) == ("confirmation", None, False)
    assert (confirmation.expected_at, confirmation.expired) == (None, False)
    assert (announcement.role, announcement.live, announcement.expired) == ("announcement", False, True)
    # A confirmation counts as pending for a day, the time accounts keep resetting.
    assert pending.live is True


@pytest.mark.parametrize(
    ("expected_at", "reported"),
    [
        # The first reset's time, kept for a post made an hour after it.
        ("2026-12-29T00:00:00.000Z", None),
        ("2026-12-30T08:00:00.000Z", datetime(2026, 12, 30, 8, 0)),
    ],
)
def test_nextreset_time_that_passed_before_the_latest_post_is_left_out(expected_at, reported):
    evidence = [
        _evidence("announcement", "2137685978311720999", "2026-12-28T23:03:48.000Z"),
        _evidence("announcement", "2137714741552595054", "2026-12-29T00:58:05.000Z"),
    ]
    document = {"events": [_event("scheduled", evidence, expectedAt=expected_at)]}

    first, second = parse_nextreset(_body(document), datetime(2026, 12, 29, 1, 0)).signals

    assert (first.superseded, first.expected_at) == (True, None)
    assert (second.superseded, second.expected_at) == (False, reported)


@pytest.mark.parametrize("group", ["source-2138509638547222619", None, "event-7"])
def test_nextreset_time_filed_as_its_own_event_belongs_to_the_post_its_group_names(group):
    update = "2138759663550452084"
    event = _event(
        "scheduled",
        [_evidence("timing_update", update, "2026-12-31T22:10:14.000Z")],
        expectedAt="2027-01-01T01:00:00.000Z",
        targetWindowText="5pm PST",
        announcementGroupId=group,
    )

    signals = parse_nextreset(_body({"events": [event]}), datetime(2026, 12, 31, 22, 20)).signals

    if group != "source-2138509638547222619":
        assert signals == []
        return
    (signal,) = signals
    assert (signal.role, signal.post_id, signal.updates_time, signal.live) == ("announcement", update, True, True)
    assert (signal.expected_at, signal.text) == (datetime(2027, 1, 1, 1, 0), "5pm PST")
    # The named post is not part of the event. Its ID tells when it was published.
    assert signal.announcing_post_id == "2138509638547222619"
    assert signal.announced_at == datetime(2026, 12, 31, 5, 36, 44)


def test_nextreset_group_does_not_replace_the_announcement_of_an_event():
    evidence = [
        _evidence("announcement", POST, "2026-12-19T05:41:43.000Z"),
        _evidence("confirmation", "2134200000000000000", "2026-12-19T07:00:00.000Z"),
    ]
    event = _event("scheduled", evidence, announcementGroupId="source-2134200000000000000")

    signals = parse_nextreset(_body({"events": [event]}), NOW).signals

    assert [signal.announcing_post_id for signal in signals] == [POST, POST]


def test_nextreset_reports_a_post_that_confirms_one_reset_and_announces_the_next():
    shared = "2127987172976529572"
    report = parse_nextreset(
        _body(
            {
                "events": [
                    _event(
                        "confirmed",
                        [
                            _evidence("announcement", shared, "2026-12-02T04:44:12.000Z"),
                            _evidence("rollout", "2128395632465576043", "2026-12-03T07:47:17.000Z"),
                        ],
                        confirmedAt="2026-12-03T07:47:17.000Z",
                    ),
                    _event(
                        "confirmed",
                        [
                            _evidence("announcement", "2127647342405054646", "2026-12-01T06:13:50.000Z"),
                            _evidence("confirmation", shared, "2026-12-02T04:44:12.000Z"),
                        ],
                        expectedAt="2026-12-02T00:00:00.000Z",
                        confirmedAt="2026-12-02T04:44:12.000Z",
                    ),
                ]
            }
        ),
        NOW,
    )

    assert sorted((signal.post_id, signal.role, signal.announcing_post_id) for signal in report.signals) == [
        ("2127647342405054646", "announcement", "2127647342405054646"),
        (shared, "announcement", shared),
        (shared, "confirmation", "2127647342405054646"),
        ("2128395632465576043", "confirmation", shared),
    ]


def test_unreadable_document_is_a_tracker_error():
    with pytest.raises(FeedError, match="unknown format"):
        parse_feed("tokenusage", b'{"resets": [{"postId": 5}]}', NOW)
    with pytest.raises(FeedError, match="unknown format"):
        parse_feed("nextreset", b"<html>", NOW)


def test_post_text_becomes_a_one_line_comment_without_links():
    assert post_comment("Reset is live.\n\nhttps://t.co/abc  Enjoy") == "Reset is live. Enjoy"
    assert post_comment("https://t.co/abc") is None
    long = post_comment("word " * 60)
    assert long is not None and len(long) == 120 and long.endswith("…")
