"""Direct tweet lookup: reference parsing, transport fallback, errors, deadline."""

import sys
import threading
import time

import pytest

import nitter_search  # noqa: F401
from nitter_search import status

CHALLENGE_PAGE = "<html><title>Making sure you're not a bot!</title></html>"
NO_ITEMS_PAGE = "<html><div class='error-panel'>No items found</div></html>"
RATE_LIMITED_PAGE = (
    "<html><div class='error-panel'>Instance has no auth tokens, "
    "or is fully rate limited.</div></html>"
)
DISABLED_PAGE = "<html><body>Search has been disabled due to abuse</body></html>"
MISSING_PAGE = "<html><body><span>User not found</span></body></html>"


def make_tweet_html(status_id="123", user="NASA", text="Hello from the status page", extra=""):
    return f"""<html><body><div class="timeline">
      <div class="timeline-item ">
        <a class="tweet-link" href="/{user}/status/{status_id}#m"></a>
        <div class="tweet-body">
          <div class="tweet-header">
            <a class="username" href="/{user}">@{user}</a>
          </div>
          <span class="tweet-date">
            <a href="/{user}/status/{status_id}#m" title="Dec 19, 2026 · 1:02 PM UTC">Dec 19</a>
          </span>
          <div class="tweet-content">{text}</div>
          {extra}
        </div>
      </div>
    </div></body></html>"""


STATUS_HTML = make_tweet_html()


def make_status_page(*tweet_htmls):
    items = []
    for page in tweet_htmls:
        items.append(
            page.split('<div class="timeline">', 1)[1].rsplit(
                "</div></body></html>", 1
            )[0]
        )
    return '<html><body><div class="timeline">' + "".join(items) + "</div></body></html>"


def patch_candidates(monkeypatch, targets):
    calls = []

    def fake_candidates(override=None, limit=5, capabilities=None):
        calls.append(
            {"override": override, "limit": limit, "capabilities": capabilities}
        )
        if override:
            return list(override)
        return list(targets)

    monkeypatch.setattr(status.instances_mod, "candidates", fake_candidates)
    return calls


def patch_record_result(monkeypatch):
    records = []

    def fake_record(instance, ok, capability=None, error=None):
        records.append(
            {
                "instance": instance,
                "ok": ok,
                "capability": capability,
                "error": error,
            }
        )

    monkeypatch.setattr(status.instances_mod, "record_result", fake_record)
    return records


def patch_http(monkeypatch, result):
    calls = []

    def fake_http(url, timeout=10.0):
        calls.append({"url": url, "timeout": timeout})
        value = result(url) if callable(result) else result
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(status, "http_get", fake_http)
    return calls


def patch_browser(monkeypatch, result):
    calls = []
    sessions = []

    class FakeBrowserSession:
        def __init__(self, *args, **kwargs):
            self.closed = False
            sessions.append(self)

        def fetch(self, url, timeout=None):
            calls.append({"url": url, "timeout": timeout})
            value = result(url) if callable(result) else result
            if isinstance(value, Exception):
                raise value
            return value

        def close(self):
            self.closed = True

    monkeypatch.setattr(status, "BrowserSession", FakeBrowserSession)
    return calls, sessions


class TestParseStatusReference:
    @pytest.mark.parametrize(
        "value,expected",
        [
            (
                "https://x.com/qwerty__cs/status/2134273197235380471?s=19",
                ("qwerty__cs", "2134273197235380471"),
            ),
            ("https://twitter.com/user/status/123", ("user", "123")),
            ("https://instance/user/status/123#m", ("user", "123")),
            ("https://x.com/user/status/123/photo/1", ("user", "123")),
            ("https://x.com/status/123", (None, "123")),
            ("https://x.com/i/web/status/123", (None, "123")),
            ("2134273197235380471", (None, "2134273197235380471")),
            ("  123  ", (None, "123")),
            ("x.com/user/status/123", ("user", "123")),
        ],
    )
    def test_variants(self, value, expected):
        assert status.parse_status_reference(value) == expected

    @pytest.mark.parametrize(
        "value",
        [
            "",
            "   ",
            "not-a-link",
            "https://x.com/user",
            "https://x.com/user/status/",
            "https://x.com/user/status/notanid",
            "https://x.com/user/status/abc/photos",
        ],
    )
    def test_invalid_raises_value_error(self, value):
        with pytest.raises(ValueError):
            status.parse_status_reference(value)


class TestHttpSuccess:
    def test_original_images_opt_in(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example"])
        patch_record_result(monkeypatch)
        photo = "https://pbs.twimg.com/media/HaU4SjYbwAAAIrK.jpg"
        preview = f"{photo}?name=small&format=webp"
        html = make_tweet_html(text=f'Hi <span class="attachments"><img src="{preview}"></span>')
        patch_http(monkeypatch, html)

        assert status.get_tweet("123", user="NASA")["tweet"]["media"] == [preview]
        result = status.get_tweet("123", user="NASA", original_images=True)
        assert result["tweet"]["media"] == [f"{photo}?name=orig"]

    def test_fetches_status_page_over_http(self, monkeypatch):
        candidates = patch_candidates(monkeypatch, ["https://a.example"])
        records = patch_record_result(monkeypatch)
        http_calls = patch_http(monkeypatch, STATUS_HTML)

        result = status.get_tweet(
            "https://x.com/NASA/status/123?s=19"
        )

        metadata = result["search_metadata"]
        assert metadata["id"] == "123"
        assert metadata["user"] == "NASA"
        assert metadata["mirror_used"] == "https://a.example"
        assert metadata["method"] == "http"
        assert metadata["error"] is None
        assert metadata["timestamp"].endswith("Z")
        assert "instances_tried" in metadata
        for key in (
            "id",
            "user",
            "mirror_used",
            "method",
            "error",
            "instances_tried",
            "timestamp",
        ):
            assert key in metadata

        tweet = result["tweet"]
        assert tweet["id"] == "123"
        assert tweet["text"] == "Hello from the status page"
        assert tweet["author"] == "NASA"
        assert tweet["url"].startswith("https://a.example/NASA/status/123")

        assert http_calls == [
            {"url": "https://a.example/NASA/status/123", "timeout": 4.0}
        ]
        assert candidates == [
            {"override": None, "limit": 8, "capabilities": ["status_html"]}
        ]
        tried = metadata["instances_tried"]
        assert len(tried) == 1
        assert tried[0]["url"] == "https://a.example"
        assert tried[0]["ok"] is True
        assert tried[0]["method"] == "http"
        assert tried[0]["error"] is None
        assert records == [
            {
                "instance": "https://a.example",
                "ok": True,
                "capability": "status_html",
                "error": None,
            }
        ]

    def test_raw_id_requires_and_uses_user_param(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example"])
        patch_record_result(monkeypatch)
        html = make_tweet_html(status_id="456", user="NASA", text="From raw id")
        http_calls = patch_http(monkeypatch, html)

        result = status.get_tweet("456", user="@NASA")

        assert result["tweet"]["id"] == "456"
        assert result["search_metadata"]["user"] == "NASA"
        assert result["search_metadata"]["id"] == "456"
        assert http_calls[0]["url"] == "https://a.example/NASA/status/456"

    def test_override_instance_is_forwarded(self, monkeypatch):
        candidates = patch_candidates(monkeypatch, ["https://ignored.example"])
        patch_record_result(monkeypatch)
        patch_http(monkeypatch, STATUS_HTML)

        result = status.get_tweet(
            "https://x.com/NASA/status/123",
            instance="https://pinned.example",
        )

        assert candidates[0]["override"] == ["https://pinned.example"]
        assert result["search_metadata"]["mirror_used"] == "https://pinned.example"

    def test_short_timeout_is_forwarded_to_http(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example"])
        patch_record_result(monkeypatch)
        http_calls = patch_http(monkeypatch, STATUS_HTML)

        status.get_tweet("https://x.com/NASA/status/123", timeout=2.5)

        assert 2.0 < http_calls[0]["timeout"] <= 2.5

    def test_prefers_matching_id_over_first_tweet(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example"])
        patch_record_result(monkeypatch)
        page = make_status_page(
            make_tweet_html(status_id="999", user="NASA", text="First tweet"),
            make_tweet_html(status_id="123", user="NASA", text="Wanted tweet"),
        )
        patch_http(monkeypatch, page)

        result = status.get_tweet("https://x.com/NASA/status/123")

        assert result["tweet"]["id"] == "123"
        assert result["tweet"]["text"] == "Wanted tweet"

    def test_rejects_unrelated_tweet_over_http_and_browser(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example"])
        patch_record_result(monkeypatch)
        patch_http(monkeypatch, make_tweet_html(status_id="999", text="Only tweet"))
        browser_calls, _ = patch_browser(monkeypatch, make_tweet_html(status_id="1234"))

        result = status.get_tweet("https://x.com/NASA/status/123")

        assert browser_calls
        assert result["tweet"] is None
        assert "no matching tweet" in result["search_metadata"]["instances_tried"][0]["error"]

    def test_media_only_status_keeps_its_own_id_and_attachments(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example"])
        patch_record_result(monkeypatch)
        media = '<div class="attachments"><img src="/pic/media%2Fphoto.jpg"></div>'
        page = make_status_page(
            make_tweet_html(text="", extra=media),
            make_tweet_html(status_id="999", text="Reply"),
        )
        calls = patch_http(monkeypatch, page)

        tweet = status.get_tweet("123", user="NASA")["tweet"]

        assert tweet["id"] == "123"
        assert tweet["text"] == ""
        assert tweet["media"] == ["https://pbs.twimg.com/media/photo.jpg"]
        assert "article" not in tweet
        assert len(calls) == 1


def article_status(href="/i/article/123", card_class="article-card", text=""):
    card = f"""<div class="{card_class} card large">
      <a class="card-container" href="{href}">
        <h2 class="card-title">Card title</h2>
        <p class="card-description">Preview only</p>
      </a></div>"""
    post = make_tweet_html(text=text, extra=card).replace(
        '<a class="tweet-link" href="/NASA/status/123#m"></a>', ""
    )
    return make_status_page(post, make_tweet_html(status_id="999", text="Reply"))


class TestArticles:
    @pytest.fixture(autouse=True)
    def mirror(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example"])
        patch_record_result(monkeypatch)

    def test_fetches_full_article_within_budget(self, monkeypatch):
        page = article_status()
        article = """<div class="article-page"><article class="article-body">
          <h1 class="article-title">Full &amp; final</h1>
          <div class="article-author"><a class="article-date" href="/NASA/status/123">Dec 19</a>
            <p>Byline</p><div class="tweet-stats">42</div></div>
          <p>Read <a href="/other">this</a>!</p><h2>Steps</h2>
          <ul><li>One</li><li><strong>Two</strong></li></ul>
          <blockquote>Last<br>line</blockquote></article></div><p>Footer</p>"""
        calls = patch_http(monkeypatch, lambda url: article if "/article/" in url else page)

        result = status.get_tweet("123", user="NASA", timeout=2)

        tweet = result["tweet"]
        assert tweet["id"] == "123"
        assert tweet["author"] == "NASA"
        assert tweet["text"] == ""
        assert tweet["article"] == {
            "url": "https://a.example/i/article/123",
            "title": "Full & final",
            "text": "Read this!\n\nSteps\n\nOne\n\nTwo\n\nLast\nline",
        }
        assert len(calls) == 2
        assert calls[1]["url"] == tweet["article"]["url"]
        assert 0 < calls[1]["timeout"] < calls[0]["timeout"] <= 2

    def test_user_article_path_reuses_browser_session(self, monkeypatch):
        patch_http(monkeypatch, CHALLENGE_PAGE)
        page = article_status("/NASA/article/123", card_class="", text="Caption")
        article = """<div class="note"><article><h1>Title</h1>
          <div class="author"><p>Author</p></div><p>Body</p></article></div>"""
        calls, sessions = patch_browser(
            monkeypatch, lambda url: article if "/article/" in url else page
        )

        tweet = status.get_tweet("123", user="NASA")["tweet"]

        assert tweet["text"] == "Caption"
        assert tweet["article"]["text"] == "Body"
        assert calls[1]["url"] == "https://a.example/NASA/article/123"
        assert len(sessions) == 1 and sessions[0].closed

    @pytest.mark.parametrize(
        "response",
        [
            status.TransportError("timeout"),
            CHALLENGE_PAGE,
            '<article class="article-body"><a class="article-date" href="/NASA/status/999"></a>'
            "<p>Wrong article</p></article>",
        ],
    )
    def test_missing_body_keeps_title_and_null_text(self, monkeypatch, response):
        patch_http(monkeypatch, lambda url: response if "/article/" in url else article_status())

        result = status.get_tweet("123", user="NASA", allow_browser=False)

        assert result["search_metadata"]["error"] is None
        assert result["tweet"]["id"] == "123"
        assert result["tweet"]["article"]["title"] == "Card title"
        assert result["tweet"]["article"]["text"] is None

    @pytest.mark.parametrize("href", ["https://other.example/i/article/123", "/i/article/999"])
    def test_never_follows_unrelated_card_links(self, monkeypatch, href):
        calls = patch_http(monkeypatch, article_status(href))
        tweet = status.get_tweet("123", user="NASA")["tweet"]
        assert tweet["id"] == "123"
        assert tweet["article"]["text"] is None
        assert len(calls) == 1

    def test_quoted_card_does_not_belong_to_the_status(self, monkeypatch):
        quote = """<div class="quote"><div class="tweet-content">Quote</div>
          <div class="article-card"><a href="/i/article/999">Title</a></div></div>"""
        calls = patch_http(monkeypatch, make_tweet_html(text="Comment", extra=quote))
        tweet = status.get_tweet("123", user="NASA")["tweet"]
        assert tweet["text"] == "Comment"
        assert tweet["quote"] == "Quote"
        assert "article" not in tweet
        assert len(calls) == 1

    def test_slow_article_does_not_lose_the_status(self, monkeypatch):
        def http(url):
            if "/article/" in url:
                time.sleep(0.6)
                return '<article class="article-body"><p>Late</p></article>'
            return article_status()

        calls = patch_http(monkeypatch, http)
        started = time.monotonic()
        tweet = status.get_tweet("123", user="NASA", timeout=0.15)["tweet"]
        assert time.monotonic() - started < 0.45
        assert tweet["id"] == "123"
        assert tweet["article"]["text"] is None
        assert len(calls) == 2


class TestBrowserFallback:
    def test_http_challenge_exception_falls_back_to_browser(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example"])
        records = patch_record_result(monkeypatch)
        patch_http(monkeypatch, status.ChallengeBlocked("HTTP 403"))
        browser_calls, sessions = patch_browser(monkeypatch, STATUS_HTML)

        result = status.get_tweet("https://x.com/NASA/status/123")

        assert result["tweet"]["id"] == "123"
        metadata = result["search_metadata"]
        assert metadata["method"] == "browser"
        assert metadata["error"] is None
        assert metadata["mirror_used"] == "https://a.example"
        assert browser_calls == [
            {"url": "https://a.example/NASA/status/123", "timeout": 8.0}
        ]
        assert sessions and sessions[0].closed
        assert metadata["instances_tried"][0]["ok"] is True
        assert metadata["instances_tried"][0]["method"] == "browser"
        assert records[-1] == {
            "instance": "https://a.example",
            "ok": True,
            "capability": "status_html",
            "error": None,
        }

    def test_http_challenge_page_falls_back_to_browser(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example"])
        patch_record_result(monkeypatch)
        patch_http(monkeypatch, CHALLENGE_PAGE)
        browser_calls, _ = patch_browser(monkeypatch, STATUS_HTML)

        result = status.get_tweet("https://x.com/NASA/status/123")

        assert result["tweet"]["id"] == "123"
        assert result["search_metadata"]["method"] == "browser"
        assert browser_calls

    def test_http_empty_page_falls_back_to_browser(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example"])
        patch_record_result(monkeypatch)
        patch_http(monkeypatch, NO_ITEMS_PAGE)
        browser_calls, _ = patch_browser(monkeypatch, STATUS_HTML)

        result = status.get_tweet("https://x.com/NASA/status/123")

        assert result["tweet"]["id"] == "123"
        assert result["search_metadata"]["method"] == "browser"
        assert browser_calls

    def test_browser_failure_is_reported_not_raised(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example"])
        records = patch_record_result(monkeypatch)
        patch_http(monkeypatch, status.ChallengeBlocked("HTTP 403"))
        _, sessions = patch_browser(monkeypatch, status.TransportError("No usable browser"))

        result = status.get_tweet("https://x.com/NASA/status/123")

        assert result["tweet"] is None
        metadata = result["search_metadata"]
        assert metadata["error"]
        assert "failed" in metadata["error"].lower()
        tried = metadata["instances_tried"]
        assert tried[0]["ok"] is False
        assert "browser" in tried[0]["error"].lower()
        assert records[-1]["ok"] is False
        assert sessions and sessions[0].closed

    def test_browser_disabled_skips_browser(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example"])
        records = patch_record_result(monkeypatch)
        patch_http(monkeypatch, status.ChallengeBlocked("HTTP 403"))
        browser_calls, _ = patch_browser(monkeypatch, STATUS_HTML)

        result = status.get_tweet(
            "https://x.com/NASA/status/123", allow_browser=False
        )

        assert result["tweet"] is None
        assert result["search_metadata"]["error"]
        assert browser_calls == []
        assert records[0]["ok"] is False

    def test_browser_constructor_failure_is_contained(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example"])
        patch_record_result(monkeypatch)
        patch_http(monkeypatch, CHALLENGE_PAGE)

        class BrokenBrowser:
            def __init__(self):
                raise RuntimeError("no browser")

        monkeypatch.setattr(status, "BrowserSession", BrokenBrowser)

        result = status.get_tweet("https://x.com/NASA/status/123")

        assert result["tweet"] is None
        assert "no browser" in result["search_metadata"]["instances_tried"][0]["error"]


class TestParallelSweepAndRssFallback:
    def test_working_mirror_wins_while_another_blocks(self, monkeypatch):
        patch_candidates(
            monkeypatch, ["https://slow.example", "https://working.example"]
        )
        records = patch_record_result(monkeypatch)

        def http(url, timeout=10.0):
            if "slow.example" in url:
                time.sleep(0.8)
                return STATUS_HTML
            return STATUS_HTML

        monkeypatch.setattr(status, "http_get", http)
        started = time.monotonic()
        result = status.get_tweet("https://x.com/NASA/status/123", timeout=2.0)
        elapsed = time.monotonic() - started

        assert result["tweet"] is not None
        assert result["search_metadata"]["mirror_used"] == "https://working.example"
        assert elapsed < 0.5
        assert records and records[-1]["ok"] is True

    def test_challenge_status_page_uses_rss_before_browser(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example"])
        records = patch_record_result(monkeypatch)
        rss = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>NASA</title>
<item>
  <title>Wanted tweet</title>
  <link>https://a.example/NASA/status/123</link>
  <guid>123</guid>
  <pubDate>Sat, 19 Dec 2026 13:02:37 GMT</pubDate>
  <description>&lt;p&gt;Wanted tweet&lt;/p&gt;</description>
</item>
</channel></rss>"""

        def http(url, timeout=10.0):
            if url.endswith("/rss"):
                return rss
            return CHALLENGE_PAGE

        monkeypatch.setattr(status, "http_get", http)
        monkeypatch.setattr(status, "BrowserSession", pytest.fail)

        result = status.get_tweet("https://x.com/NASA/status/123")

        assert result["tweet"]["id"] == "123"
        assert result["tweet"]["text"] == "Wanted tweet"
        assert result["search_metadata"]["method"] == "rss"
        assert result["search_metadata"]["mirror_used"] == "https://a.example"
        assert records[-1]["ok"] is True

    def test_failed_first_mirror_does_not_block_next(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://down.example", "https://up.example"])
        patch_record_result(monkeypatch)

        def http(url, timeout=10.0):
            if "down.example" in url:
                raise status.TransportError("connection refused")
            return STATUS_HTML

        monkeypatch.setattr(status, "http_get", http)
        result = status.get_tweet("https://x.com/NASA/status/123")
        assert result["tweet"] is not None
        assert result["search_metadata"]["mirror_used"] == "https://up.example"
        tried = result["search_metadata"]["instances_tried"]
        assert [item["url"] for item in tried] == [
            "https://down.example",
            "https://up.example",
        ]


class TestFailures:
    def test_raw_id_without_user_returns_error_envelope(self, monkeypatch):
        candidates = patch_candidates(monkeypatch, ["https://a.example"])
        records = patch_record_result(monkeypatch)
        http_calls = patch_http(monkeypatch, STATUS_HTML)

        result = status.get_tweet("2134273197235380471")

        metadata = result["search_metadata"]
        assert result["tweet"] is None
        assert metadata["id"] == "2134273197235380471"
        assert metadata["user"] is None
        assert "user" in metadata["error"].lower()
        assert metadata["instances_tried"] == []
        assert candidates == []
        assert records == []
        assert http_calls == []

    @pytest.mark.parametrize("reference", ["", "https://x.com/user", "not a link"])
    def test_invalid_reference_returns_error_envelope(self, monkeypatch, reference):
        candidates = patch_candidates(monkeypatch, ["https://a.example"])
        result = status.get_tweet(reference)
        assert result["tweet"] is None
        assert result["search_metadata"]["error"]
        assert candidates == []

    def test_all_instances_failing_is_reported(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example", "https://b.example"])
        records = patch_record_result(monkeypatch)

        def fail(url):
            if "a.example" in url:
                return status.TransportError("connection refused")
            return status.TransportError("HTTP 503")

        http_calls = patch_http(monkeypatch, fail)
        result = status.get_tweet("https://x.com/NASA/status/123")

        metadata = result["search_metadata"]
        assert result["tweet"] is None
        assert "every instance failed" in metadata["error"].lower()
        tried = metadata["instances_tried"]
        assert len(tried) == 2
        assert len(http_calls) == 2
        assert all(item["ok"] is False for item in tried)
        assert "connection refused" in tried[0]["error"]
        assert "503" in tried[1]["error"]
        assert [entry["ok"] for entry in records] == [False, False]

    def test_rate_limited_and_disabled_advance_to_next_instance(self, monkeypatch):
        patch_candidates(
            monkeypatch,
            ["https://a.example", "https://b.example", "https://c.example"],
        )
        records = patch_record_result(monkeypatch)

        def page(url):
            if "a.example" in url:
                return RATE_LIMITED_PAGE
            if "b.example" in url:
                return DISABLED_PAGE
            return STATUS_HTML

        patch_http(monkeypatch, page)
        monkeypatch.setattr(status, "BrowserSession", pytest.fail)

        result = status.get_tweet("https://x.com/NASA/status/123")

        assert result["tweet"]["id"] == "123"
        assert result["search_metadata"]["mirror_used"] == "https://c.example"
        tried = result["search_metadata"]["instances_tried"]
        assert tried[0]["status"] == "ratelimited"
        assert tried[1]["status"] == "disabled"
        assert tried[2]["ok"] is True
        assert [entry["ok"] for entry in records] == [False, False, True]

    def test_missing_status_page_advances_to_next_instance(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example", "https://b.example"])
        patch_record_result(monkeypatch)
        patch_http(
            monkeypatch,
            lambda url: MISSING_PAGE if "a.example" in url else STATUS_HTML,
        )

        result = status.get_tweet("https://x.com/NASA/status/123")

        assert result["tweet"]["id"] == "123"
        tried = result["search_metadata"]["instances_tried"]
        assert tried[0]["status"] == "missing"
        assert tried[1]["ok"] is True


class TestDeadline:
    def test_zero_timeout_skips_fetch(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example"])
        records = patch_record_result(monkeypatch)
        http_calls = patch_http(monkeypatch, STATUS_HTML)

        result = status.get_tweet("https://x.com/NASA/status/123", timeout=0)

        metadata = result["search_metadata"]
        assert result["tweet"] is None
        assert "timed out" in metadata["error"].lower()
        assert "deadline" in metadata["error"].lower()
        assert http_calls == []
        assert records == []
        assert metadata["instances_tried"][0]["error"] == "deadline exceeded"

    def test_deadline_returns_while_slow_http_is_still_running(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example", "https://b.example"])
        records = patch_record_result(monkeypatch)
        calls = []

        def slow_http(url, timeout=10.0):
            calls.append(url)
            time.sleep(0.6)
            return STATUS_HTML

        monkeypatch.setattr(status, "http_get", slow_http)
        started = time.monotonic()
        result = status.get_tweet("https://x.com/NASA/status/123", timeout=0.15)
        elapsed = time.monotonic() - started

        metadata = result["search_metadata"]
        assert result["tweet"] is None
        assert elapsed < 0.45
        assert "timed out" in metadata["error"].lower()
        assert len(calls) == 2
        assert [entry["ok"] for entry in records] == [False, False]
        assert all(
            entry["status"] == "timeout"
            for entry in metadata["instances_tried"]
        )

    def test_deadline_cancels_browser_fallback(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example"])
        patch_record_result(monkeypatch)

        def slow_challenge(url, timeout=10.0):
            time.sleep(0.4)
            return CHALLENGE_PAGE

        monkeypatch.setattr(status, "http_get", slow_challenge)
        browser_calls, _ = patch_browser(monkeypatch, STATUS_HTML)

        result = status.get_tweet("https://x.com/NASA/status/123", timeout=0.15)

        assert result["tweet"] is None
        assert browser_calls == []
        assert "timed out" in result["search_metadata"]["error"].lower()


class TestCompatibilityAndSafety:
    def test_old_candidates_and_record_result_signatures(self, monkeypatch):
        monkeypatch.setattr(
            status.instances_mod,
            "candidates",
            lambda override=None, limit=5: ["https://a.example"],
        )
        seen = []
        monkeypatch.setattr(
            status.instances_mod,
            "record_result",
            lambda instance, ok: seen.append((instance, ok)),
        )
        patch_http(monkeypatch, STATUS_HTML)

        result = status.get_tweet("https://x.com/NASA/status/123")

        assert result["tweet"]["id"] == "123"
        assert seen == [("https://a.example", True)]

    def test_candidates_failure_returns_envelope(self, monkeypatch):
        def boom(*args, **kwargs):
            raise RuntimeError("discovery down")

        monkeypatch.setattr(status.instances_mod, "candidates", boom)
        result = status.get_tweet("https://x.com/NASA/status/123")
        assert result["tweet"] is None
        assert "discovery down" in result["search_metadata"]["error"]

    def test_empty_candidate_list_returns_envelope(self, monkeypatch):
        patch_candidates(monkeypatch, [])
        result = status.get_tweet("https://x.com/NASA/status/123")
        assert result["tweet"] is None
        assert result["search_metadata"]["error"]

    def test_no_result_page_does_not_raise(self, monkeypatch):
        patch_candidates(monkeypatch, ["https://a.example"])
        patch_record_result(monkeypatch)
        patch_http(monkeypatch, NO_ITEMS_PAGE)
        patch_browser(monkeypatch, NO_ITEMS_PAGE)

        result = status.get_tweet("https://x.com/NASA/status/123")
        assert result["tweet"] is None
        assert result["search_metadata"]["error"]
