"""Observe real cache/budget writes with a fake transport and no network."""
from unittest.mock import Mock

import pytest

from stampede.context.xmentions import XMentions, x_source
from stampede.store import Store


@pytest.fixture
def store(tmp_path):
    db = Store(tmp_path / "mentions.sqlite")
    yield db
    db.close()


def test_provider_selection_is_explicit(monkeypatch):
    monkeypatch.delenv("STAMPEDE_X_PROVIDER", raising=False)
    monkeypatch.setenv("TWITTERAPI_KEY", "old-secret")
    monkeypatch.setenv("BLIPBIRD_API_KEY", "new-secret")
    assert x_source().key == "old-secret"
    assert x_source().base == "https://api.twitterapi.io"
    monkeypatch.setenv("STAMPEDE_X_PROVIDER", "blipbird")
    assert x_source().key == "new-secret"
    assert "new-secret" not in repr(x_source())
    monkeypatch.delenv("BLIPBIRD_API_KEY")
    assert not x_source().key
    monkeypatch.setenv("STAMPEDE_X_PROVIDER", "other")
    with pytest.raises(ValueError, match="STAMPEDE_X_PROVIDER"):
        x_source()


def test_search_keeps_cursor_cache_and_daily_limit(store, monkeypatch):
    monkeypatch.setenv("STAMPEDE_X_PROVIDER", "blipbird")
    monkeypatch.setenv("BLIPBIRD_API_KEY", "new-secret")
    x = XMentions(store, x_source(), daily_budget=2)
    x.s.get = Mock(side_effect=[
        Mock(status_code=200, **{"json.return_value": {"tweets": [], "has_next_page": True, "next_cursor": "+/="}}),
        Mock(status_code=200, **{"json.return_value": {"tweets": [], "has_next_page": False}}),
    ])
    assert x.mentions("TEST", "0x123")["mentions_1h"] == 0
    assert x.s.get.call_args.args[0] == "https://api.blipbird.com/twitter/tweet/advanced_search"
    assert x.s.get.call_args.kwargs["params"]["cursor"] == "+/="
    assert x.s.get.call_args.kwargs["allow_redirects"] is False
    assert x.s.headers["x-api-key"] == "new-secret"
    assert x.mentions("TEST", "0x123")["mentions_24h"] == 0
    assert x.mentions("OTHER", "0x999") is None
    assert x.s.get.call_count == 2
    assert not store.db.in_transaction


def test_api_failure_is_not_a_cached_zero(store, monkeypatch):
    monkeypatch.setenv("TWITTERAPI_KEY", "test")
    monkeypatch.setenv("STAMPEDE_X_PROVIDER", "twitterapi.io")
    x = XMentions(store, x_source())
    x.s.get = Mock(side_effect=[
        Mock(status_code=410),
        Mock(status_code=200, **{"json.return_value": {"status": "error", "msg": "user not found"}}),
    ])
    assert x.mentions("TEST", "0x123") is None
    assert x.account("missing") is None
    assert store.db.execute("SELECT count(*) FROM x_cache").fetchone()[0] == 0
    assert store.db.execute("SELECT calls FROM api_budget WHERE name='twitterapi'").fetchone()[0] == 2


def test_later_failures_preserve_but_mark_partial_results(store):
    x = XMentions(store, api_key="legacy")
    x.s.get = Mock(side_effect=[
        Mock(status_code=200, **{"json.return_value": {
            "tweets": [{"id": "1", "createdAt": "2026-01-01T00:00:00Z"}],
            "has_next_page": True, "next_cursor": "page2",
        }}),
        Mock(status_code=429),
    ])
    result = x.mentions("TEST", "0x123")
    assert result["counted_tweets"] == 1
    assert result["truncated"]
    assert x.s.get.call_args.args[0].startswith("https://api.twitterapi.io/")
    assert x.s.headers["x-api-key"] == "legacy"


def test_account_lookup_and_cache(store, monkeypatch):
    monkeypatch.setenv("STAMPEDE_X_PROVIDER", "blipbird")
    monkeypatch.setenv("BLIPBIRD_API_KEY", "new-secret")
    x = XMentions(store, x_source())
    x.s.get = Mock(return_value=Mock(status_code=200, **{"json.return_value": {
        "data": {"userName": "Test", "followers": 7},
    }}))
    assert x.account("Test")["followers"] == 7
    assert x.account("test")["handle"] == "Test"
    assert x.s.get.call_args.args[0] == "https://api.blipbird.com/twitter/user/info"
    assert x.s.get.call_count == 1
