"""Offline tests for steam/reviews.py's upstream contract: the review list
comes from /ajaxappreviews (/appreviews 302s to the store front since
2026-10), and its `{"success": 42}` for an unknown app is a 404, not a 502.
fetch.store_json is stubbed; no network.

    python -m pytest steam/test_reviews.py -q
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from steam import fetch, reviews  # noqa: E402

PAGE = {"success": 1, "cursor": "AoJ4", "query_summary": {"num_reviews": 1, "review_score": 8,
        "review_score_desc": "Very Positive", "total_positive": 9, "total_negative": 1, "total_reviews": 10},
        "reviews": [{"recommendationid": "1", "author": {"steamid": "7"}, "review": "good", "voted_up": True,
                     "timestamp_created": 1, "timestamp_updated": 1, "language": "english"}]}


@pytest.fixture
def store(monkeypatch):
    calls = []
    answers = {}

    def store_json(path, params=None, not_found=None, label=None):
        calls.append(path)
        for prefix, body in answers.items():
            if path.startswith(prefix):
                return body
        raise AssertionError(f"unexpected path {path}")
    monkeypatch.setattr(fetch, "store_json", store_json)
    return calls, answers


def test_reviews_come_from_ajaxappreviews(store):
    calls, answers = store
    answers["ajaxappreviews/"] = PAGE
    out = reviews.reviews("1245620", limit=1)
    assert calls == ["ajaxappreviews/1245620"]
    assert out["summary"]["total"] == 10 and len(out["reviews"]) == 1 and out["next_cursor"] == "AoJ4"


def test_unknown_app_is_a_404_not_a_502(store):
    _, answers = store
    answers["ajaxappreviews/"] = {"success": 42}
    answers["api/appdetails"] = {"99999999": {"success": False}}
    with pytest.raises(fetch.SteamNotFound):
        reviews.reviews("99999999")


def test_success_42_for_a_real_app_stays_an_upstream_error(store):
    _, answers = store
    answers["ajaxappreviews/"] = {"success": 42}
    answers["api/appdetails"] = {"1245620": {"success": True}}
    with pytest.raises(fetch.SteamUpstreamError, match="unexpected answer"):
        reviews.reviews("1245620")
