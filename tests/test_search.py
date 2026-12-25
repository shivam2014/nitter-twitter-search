"""Orchestration: instance fallback, transport choice, result shaping."""

import time
from pathlib import Path

import pytest

import sys

import nitter_search  # noqa: F401  (ensures the submodule is imported)

search_module = sys.modules["nitter_search.search"]
from nitter_search.search import SearchRequest, _dedupe, _sort_newest_first, search
from nitter_search.transport import ChallengeBlocked, TransportError

FIXTURES = Path(__file__).parent / "fixtures"
PROFILE = (FIXTURES / "profile.html").read_text()
SEARCH_PAGE = (FIXTURES / "search.html").read_text()
RSS = (FIXTURES / "user_rss.xml").read_text()
CHALLENGE = "<html><title>Making sure you're not a bot!</title></html>"
ANUBIS = (
    "<html><head><title>Verifying you're not a bot</title></head>"
    "<body>Verifying you're not a bot... please wait.</body></html>"
)
RATE_LIMITED = "<html><div class='error-panel'>Instance has no auth tokens, or is fully rate limited.</div></html>"
NO_RESULTS = "<html><div class='error-panel'>No items found</div></html>"
EMPTY_RSS = "<rss><channel><title>Search</title></channel></rss>"
TOP_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Search results</title>
<item>
  <title>Claude older but ranked first</title>
  <link>https://a.example/user/status/101</link>
  <guid>101</guid>
  <pubDate>Sun, 05 Apr 2025 21:49:27 GMT</pubDate>
  <description>&lt;p&gt;Claude older but ranked first&lt;/p&gt;</description>
</item>
<item>
  <title>Claude newer ranked second</title>
  <link>https://a.example/user/status/102</link>
  <guid>102</guid>
  <pubDate>Sun, 20 Dec 2026 21:00:00 GMT</pubDate>
  <description>&lt;p&gt;Claude newer ranked second&lt;/p&gt;</description>
</item>
</channel></rss>"""

OPERATOR_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
<channel><title>Search results</title>
<item>
  <title>3uFPSync is a new tool</title>
  <link>https://b.example/qwerty__cs/status/2134273197235380471</link>
  <guid>2134273197235380471</guid>
  <pubDate>Sun, 20 Dec 2026 22:30:00 GMT</pubDate>
  <description>&lt;p&gt;3uFPSync is a new tool&lt;/p&gt;</description>
  <dc:creator>qwerty__cs</dc:creator>
</item>
</channel></rss>"""

USER_QUERY_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
<channel><title>Chan / @ChanOnCharts</title>
<item>
  <title>ChanOnCharts RS setup recap</title>
  <link>https://a.example/ChanOnCharts/status/2135855339295883410</link>
  <guid>2135855339295883410</guid>
  <pubDate>Wed, 23 Dec 2026 21:49:29 GMT</pubDate>
  <description>&lt;p&gt;ChanOnCharts RS setup recap&lt;/p&gt;</description>
  <dc:creator>@ChanOnCharts</dc:creator>
</item>
<item>
  <title>Unrelated trading note</title>
  <link>https://a.example/ChanOnCharts/status/2135480497740681665</link>
  <guid>2135480497740681665</guid>
  <pubDate>Tue, 22 Dec 2026 21:00:00 GMT</pubDate>
  <description>&lt;p&gt;Unrelated trading note&lt;/p&gt;</description>
  <dc:creator>@ChanOnCharts</dc:creator>
</item>
</channel></rss>"""


class FakeSession:
    def __init__(self, pages):
        self.pages = list(pages)
        self.urls = []
        self.timeouts = []
        self.closed = False

    def fetch(self, url, timeout=None):
        self.urls.append(url)
        self.timeouts.append(timeout)
        if not self.pages:
            raise TransportError("no more pages queued")
        page = self.pages.pop(0)
        if isinstance(page, Exception):
            raise page
        return page

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def no_health_writes(monkeypatch):
    monkeypatch.setattr(search_module.instances_mod, "record_result", lambda *a, **k: None)


def wire(monkeypatch, instances, http=None, session=None):
    monkeypatch.setattr(
        search_module.instances_mod,
        "candidates",
        lambda override, limit=5, **kwargs: list(instances),
    )
    if http is not None:
        monkeypatch.setattr(search_module, "http_get", http)
    if session is not None:
        monkeypatch.setattr(search_module, "get_default_session", lambda **kw: session)
        monkeypatch.setattr(search_module, "shutdown_default_session", lambda: session.close())


class TestTransportChoice:
    @pytest.mark.parametrize("with_stats", [False, True])
    def test_original_images(self, monkeypatch, with_stats):
        wire(
            monkeypatch,
            ["https://a.example"],
            http=lambda url, timeout: RSS,
            session=FakeSession([PROFILE]),
        )
        result = nitter_search.search_tweets(user="NASA", with_stats=with_stats, original_images=True)
        media = [url for tweet in result["tweets"] for url in tweet["media"]]
        assert "https://pbs.twimg.com/media/HVbziVaWQAAxGi1.jpg?name=orig" in media

    def test_rss_first_for_plain_requests(self, monkeypatch):
        session = FakeSession([])
        wire(monkeypatch, ["https://a.example"], http=lambda url, timeout=10: RSS, session=session)
        result = search(SearchRequest(user="NASA", limit=5))
        assert result["search_metadata"]["method"] == "rss"
        assert result["search_metadata"]["total"] == 5
        assert session.urls == []

    def test_challenge_falls_back_to_browser(self, monkeypatch):
        session = FakeSession([PROFILE])
        wire(
            monkeypatch,
            ["https://a.example"],
            http=lambda url, timeout=10: CHALLENGE,
            session=session,
        )
        result = search(SearchRequest(user="NASA", limit=5))
        assert result["search_metadata"]["method"] == "browser"
        assert session.urls and "/NASA" in session.urls[0]

    def test_stats_prefers_browser(self, monkeypatch):
        session = FakeSession([SEARCH_PAGE])
        calls = []
        wire(
            monkeypatch,
            ["https://a.example"],
            http=lambda url, timeout=10: calls.append(url) or RSS,
            session=session,
        )
        result = search(SearchRequest(query="mars", limit=5, with_stats=True))
        assert result["search_metadata"]["method"] == "browser"
        assert calls == []
        assert all(tweet["likes"] is not None for tweet in result["tweets"][:5])

    def test_stats_degrades_to_rss_when_browser_fails(self, monkeypatch):
        session = FakeSession([ChallengeBlocked("nope")] * 3)
        wire(
            monkeypatch,
            ["https://a.example"],
            http=lambda url, timeout=10: RSS,
            session=session,
        )
        result = search(SearchRequest(user="NASA", limit=3, with_stats=True))
        assert result["search_metadata"]["method"] == "rss"
        assert result["search_metadata"]["total"] == 3

    def test_no_browser_flag_does_not_launch_one(self, monkeypatch):
        session = FakeSession([PROFILE])
        wire(monkeypatch, ["https://a.example"], http=lambda url, timeout=10: CHALLENGE, session=session)
        result = search(SearchRequest(user="NASA", limit=3, allow_browser=False))
        assert result["tweets"] == []
        assert session.urls == []

    def test_query_uses_rss_before_browser(self, monkeypatch):
        rss = OPERATOR_RSS
        session = FakeSession([])
        wire(monkeypatch, ["https://a.example"], http=lambda url, timeout=10: rss, session=session)
        result = search(SearchRequest(query="3uFPSync", limit=5))
        assert result["search_metadata"]["method"] == "rss"
        assert [tweet["id"] for tweet in result["tweets"]] == ["2134273197235380471"]
        assert session.urls == []

    def test_empty_query_rss_falls_back_to_browser(self, monkeypatch):
        session = FakeSession([SEARCH_PAGE])
        calls = []
        wire(
            monkeypatch,
            ["https://a.example"],
            http=lambda url, timeout=10: calls.append(url) or EMPTY_RSS,
            session=session,
        )
        result = search(SearchRequest(query="mars", limit=5))
        assert calls, "RSS should be tried first"
        assert result["search_metadata"]["method"] == "browser"
        assert result["tweets"]

    def test_browser_challenge_does_not_accept_empty_success(self, monkeypatch):
        session = FakeSession([ANUBIS, PROFILE])
        calls = []

        def http(url, timeout=10):
            calls.append(url)
            return OPERATOR_RSS

        wire(monkeypatch, ["https://a.example"], http=http, session=session)
        result = search(SearchRequest(query="3uFPSync", limit=5, with_stats=True))
        # Browser is challenge-gated, so the RSS fallback must still be used.
        assert result["search_metadata"]["method"] == "rss"
        assert result["tweets"]
        assert calls


class TestFallback:
    def test_rate_limited_instance_is_skipped(self, monkeypatch):
        pages = [RATE_LIMITED, PROFILE]
        session = FakeSession([])
        wire(monkeypatch, ["https://a.example", "https://b.example"], session=session)

        def http(url, timeout=10):
            return pages.pop(0)

        monkeypatch.setattr(search_module, "http_get", http)
        result = search(SearchRequest(user="NASA", limit=3, allow_browser=True))
        tried = result["search_metadata"]["instances_tried"]
        assert "rate limited" in tried[0]["error"].lower()
        assert tried[1]["ok"] is True

    def test_all_instances_failing_is_reported(self, monkeypatch):
        wire(
            monkeypatch,
            ["https://a.example"],
            http=lambda url, timeout=10: (_ for _ in ()).throw(TransportError("refused")),
            session=FakeSession([]),
        )
        result = search(SearchRequest(user="NASA", limit=3))
        assert result["tweets"] == []
        assert "every instance failed" in result["search_metadata"]["error"].lower()

    def test_empty_result_tries_the_next_instance(self, monkeypatch):
        calls = []

        def http(url, timeout=10):
            calls.append(url)
            return NO_RESULTS if len(calls) == 1 else RSS

        wire(monkeypatch, ["https://a.example", "https://b.example"], http=http, session=FakeSession([]))
        result = search(SearchRequest(user="NASA", query="moon", limit=3))
        # The first mirror had nothing; the second did, so this is a success.
        assert len(calls) >= 2
        assert result["tweets"]

    def test_unfiltered_timeline_is_not_accepted_as_query_result(self, monkeypatch):
        calls = []

        def http(url, timeout=10):
            calls.append(url)
            return RSS if "a.example" in url else OPERATOR_RSS

        wire(
            monkeypatch,
            ["https://a.example", "https://b.example"],
            http=http,
            session=FakeSession([PROFILE]),
        )
        result = search(SearchRequest(query="3uFPSync", limit=5))
        assert len(calls) >= 2
        assert result["search_metadata"]["mirror_used"] == "https://b.example"
        assert [tweet["id"] for tweet in result["tweets"]] == ["2134273197235380471"]

    def test_missing_account_is_terminal(self, monkeypatch):
        calls = []

        def http(url, timeout=10):
            calls.append(url)
            return "<html><span>User not found</span></html>"

        wire(monkeypatch, ["https://a.example", "https://b.example"], http=http, session=FakeSession([]))
        result = search(SearchRequest(user="NASA", limit=3))
        assert len(calls) == 1
        assert result["tweets"] == []
        assert "no results" in result["search_metadata"]["error"].lower()

    def test_deadline_stops_before_next_instance(self, monkeypatch):
        calls = []

        def slow_http(url, timeout=10):
            calls.append((url, timeout))
            time.sleep(0.06)
            raise TimeoutError("timed out")

        session = FakeSession([])
        wire(
            monkeypatch,
            ["https://a.example", "https://b.example"],
            http=slow_http,
            session=session,
        )
        result = search(SearchRequest(user="NASA", limit=3, timeout=0.05))
        assert len(calls) == 1
        assert result["tweets"] == []
        assert result["search_metadata"]["status"] == "timeout"
        assert "timed out" in result["search_metadata"]["error"].lower()

    def test_empty_is_not_a_health_failure(self, monkeypatch):
        health = []

        def record(instance, ok, capability="timeline_rss", error=None):
            health.append((instance, ok, capability, error))

        monkeypatch.setattr(search_module.instances_mod, "record_result", record)
        session = FakeSession([NO_RESULTS])
        wire(
            monkeypatch,
            ["https://a.example"],
            http=lambda url, timeout=10: EMPTY_RSS,
            session=session,
        )
        result = search(SearchRequest(query="nothingmatches", limit=5))
        assert result["tweets"] == []
        assert result["search_metadata"]["status"] == "empty"
        assert "no tweets found" in result["search_metadata"]["error"].lower()
        assert health and all(ok for _, ok, _, _ in health)
        assert {cap for _, _, cap, _ in health} == {"search_rss", "search_html"}

    def test_browser_challenge_after_empty_rss_reports_challenge(self, monkeypatch):
        session = FakeSession([ANUBIS])
        wire(
            monkeypatch,
            ["https://a.example"],
            http=lambda url, timeout=10: EMPTY_RSS,
            session=session,
        )
        result = search(SearchRequest(query="nothingmatches", limit=5))
        assert result["tweets"] == []
        tried = result["search_metadata"]["instances_tried"]
        assert tried[0]["status"] == "challenge"
        assert "challenge" in tried[0]["error"].lower()


class TestValidation:
    def test_missing_target(self):
        result = search(SearchRequest())
        assert "provide a username" in result["search_metadata"]["error"].lower()

    def test_bad_username(self):
        result = search(SearchRequest(user="not a user"))
        assert "username" in result["search_metadata"]["error"].lower()

    def test_bad_date(self):
        result = search(SearchRequest(user="NASA", since="nope"))
        assert "since" in result["search_metadata"]["error"].lower()

    def test_zero_limit_skips_transport(self, monkeypatch):
        session = FakeSession([])
        wire(monkeypatch, ["https://a.example"], http=lambda url, timeout=10: RSS, session=session)
        result = search(SearchRequest(user="NASA", limit=0))
        assert result["tweets"] == []
        assert result["search_metadata"]["method"] == "skipped"
        assert session.urls == []


class TestResultShaping:
    def test_deduplicates_by_id(self):
        tweets = [{"id": "1"}, {"id": "1"}, {"id": "2"}]
        assert len(_dedupe(tweets)) == 2

    def test_sorts_newest_first(self):
        tweets = [{"date": "2026-01-01T00:00:00Z"}, {"date": "2026-02-01T00:00:00Z"}, {"date": None}]
        ordered = _sort_newest_first(tweets)
        assert ordered[0]["date"] == "2026-02-01T00:00:00Z"
        assert ordered[-1]["date"] is None

    def test_limit_is_applied_after_sorting(self, monkeypatch):
        wire(monkeypatch, ["https://a.example"], http=lambda url, timeout=10: PROFILE, session=FakeSession([PROFILE]))
        result = search(SearchRequest(user="NASA", limit=4, with_stats=True))
        dates = [tweet["date"] for tweet in result["tweets"]]
        assert len(dates) == 4
        assert dates == sorted(dates, reverse=True)

    def test_metadata_contract(self, monkeypatch):
        wire(monkeypatch, ["https://a.example"], http=lambda url, timeout=10: RSS, session=FakeSession([]))
        metadata = search(SearchRequest(user="NASA", limit=2))["search_metadata"]
        for key in (
            "user", "query", "since", "until", "timestamp", "mirror_used",
            "method", "total", "error", "status", "instances_tried",
        ):
            assert key in metadata
        assert metadata["private_profile"] is False

    def test_unknown_instance_is_rejected_cleanly(self):
        result = search(SearchRequest(user="NASA", instances=["https://nitter.net/NASA"]))
        assert "host root" in result["search_metadata"]["error"]

    def test_date_bounds_are_verified_locally(self, monkeypatch):
        wire(monkeypatch, ["https://a.example"], http=lambda url, timeout=10: RSS, session=FakeSession([]))
        result = search(
            SearchRequest(user="NASA", since="2026-10-25", until="2026-10-25", limit=20)
        )
        assert result["tweets"]
        assert all(tweet["date"].startswith("2026-10-25") for tweet in result["tweets"])


class TestSortModes:
    def test_top_uses_f_top_and_preserves_feed_order(self, monkeypatch):
        calls = []

        def http(url, timeout=10):
            calls.append(url)
            return TOP_RSS

        wire(monkeypatch, ["https://a.example"], http=http, session=FakeSession([]))
        result = search(SearchRequest(query="Claude", sort="top", limit=2))
        assert calls and "f=top" in calls[0]
        assert [tweet["id"] for tweet in result["tweets"]] == ["101", "102"]
        assert result["search_metadata"]["sort"] == "top"

    def test_latest_sorts_newest_first(self, monkeypatch):
        calls = []

        def http(url, timeout=10):
            calls.append(url)
            return TOP_RSS

        wire(monkeypatch, ["https://a.example"], http=http, session=FakeSession([]))
        result = search(SearchRequest(query="Claude", sort="latest", limit=2))
        assert calls and "f=tweets" in calls[0]
        assert [tweet["id"] for tweet in result["tweets"]] == ["102", "101"]

    def test_top_health_capability_is_separate(self, monkeypatch):
        health = []

        def record(instance, ok, capability="timeline_rss", error=None):
            health.append((instance, ok, capability, error))

        monkeypatch.setattr(search_module.instances_mod, "record_result", record)
        wire(monkeypatch, ["https://a.example"], http=lambda url, timeout=10: TOP_RSS, session=FakeSession([]))
        result = search(SearchRequest(query="Claude", sort="top", limit=1))
        assert result["tweets"]
        assert health and health[0][2] == "search_top_rss"

    def test_top_browser_capability_name(self):
        request = SearchRequest(query="Claude", sort="top")
        assert search_module._capability(request, "browser") == "search_top_html"
        assert search_module._capability(request, "rss") == "search_top_rss"
        latest = SearchRequest(query="Claude")
        assert search_module._capability(latest, "browser") == "search_html"

    def test_invalid_sort_is_rejected_cleanly(self):
        result = search(SearchRequest(query="Claude", sort="bogus"))
        assert result["tweets"] == []
        assert "unsupported sort" in result["search_metadata"]["error"].lower()


class TestQueryVerification:
    def test_matches_every_token(self):
        assert search_module._matches_query({"text": "Mars rover landed safely"}, "mars rover")

    def test_rejects_partial_match(self):
        assert not search_module._matches_query({"text": "Mars rover landed"}, "mars helicopter")

    def test_operator_query_matches_tweet_text(self):
        assert search_module._matches_query(
            {"text": "3uFPSync is a new tool"}, "from:qwerty__cs 3uFPSync"
        )

    def test_empty_query_allows_everything(self):
        assert search_module._matches_query({"text": "anything at all"}, None)

    def test_unrelated_tweets_are_dropped(self, monkeypatch):
        wire(
            monkeypatch,
            ["https://a.example"],
            http=lambda url, timeout=10: PROFILE,
            session=FakeSession([PROFILE]),
        )
        result = search(SearchRequest(user="NASA", query="artemis", limit=20, with_stats=True))
        assert result["tweets"]
        for tweet in result["tweets"]:
            assert "artemis" in tweet["text"].lower()


class TestDiscoveryAndRobustness:
    def test_discovery_timeout_is_bounded_by_request_budget(self, monkeypatch):
        captured = {}

        def fake_candidates(override, limit=5, **kwargs):
            captured.update(kwargs)
            return ["https://a.example"]

        monkeypatch.setattr(search_module.instances_mod, "candidates", fake_candidates)
        monkeypatch.setattr(search_module, "http_get", lambda url, timeout: RSS)
        result = search(SearchRequest(user="NASA", limit=1, timeout=2.0))
        assert result["tweets"]
        assert "timeout" in captured
        assert 0 < captured["timeout"] <= 2.0

    def test_discovery_failure_falls_back_to_seeds(self, monkeypatch):
        def boom(*args, **kwargs):
            raise OSError("tracker down")

        monkeypatch.setattr(search_module.instances_mod, "candidates", boom)
        monkeypatch.setattr(
            search_module.instances_mod, "SEED_INSTANCES", ("https://seed.example",)
        )
        monkeypatch.setattr(search_module, "http_get", lambda url, timeout: RSS)
        result = search(SearchRequest(user="NASA", limit=2))
        assert result["tweets"]
        assert result["search_metadata"]["mirror_used"] == "https://seed.example"

    def test_parse_failure_on_one_mirror_falls_back(self, monkeypatch):
        wire(
            monkeypatch,
            ["https://bad.example", "https://good.example"],
            http=lambda url, timeout: RSS,
            session=FakeSession([]),
        )
        real_parse = search_module.parse_rss_feed

        def flaky_parse(xml, instance):
            if instance == "https://bad.example":
                raise RuntimeError("bad markup")
            return real_parse(xml, instance)

        monkeypatch.setattr(search_module, "parse_rss_feed", flaky_parse)
        result = search(SearchRequest(user="NASA", limit=2))
        assert result["tweets"]
        assert result["search_metadata"]["mirror_used"] == "https://good.example"
        tried = result["search_metadata"]["instances_tried"]
        assert tried[0]["ok"] is False
        assert "bad markup" in tried[0]["error"]


class TestQueryOperators:
    def test_from_operator_scopes_search_and_applies_dates(self, monkeypatch):
        calls = []

        def http(url, timeout=10):
            calls.append(url)
            return OPERATOR_RSS

        wire(monkeypatch, ["https://a.example"], http=http, session=FakeSession([]))
        result = search(
            SearchRequest(
                query="from:chanoncharts since:2026-12-21 until:2026-12-24",
                limit=5,
            )
        )
        assert calls
        assert "/chanoncharts/search/rss" in calls[0]
        assert "since=2026-12-21" in calls[0]
        assert "until=2026-12-24" in calls[0]
        assert "from%3A" not in calls[0]
        # OPERATOR_RSS is dated 2026-12-20, outside the requested range.
        assert result["tweets"] == []

    def test_from_operator_with_text_keeps_text_query(self, monkeypatch):
        calls = []

        def http(url, timeout=10):
            calls.append(url)
            return OPERATOR_RSS

        wire(monkeypatch, ["https://a.example"], http=http, session=FakeSession([]))
        result = search(SearchRequest(query="from:chanoncharts 3uFPSync", limit=5))
        assert calls
        assert "/chanoncharts/search/rss" in calls[0]
        assert "q=3uFPSync" in calls[0]
        assert "from%3A" not in calls[0]
        assert [tweet["id"] for tweet in result["tweets"]] == ["2134273197235380471"]

    def test_user_with_dates_only_uses_search_url(self, monkeypatch):
        calls = []

        def http(url, timeout=10):
            calls.append(url)
            return OPERATOR_RSS

        wire(monkeypatch, ["https://a.example"], http=http, session=FakeSession([]))
        result = search(
            SearchRequest(
                user="chanoncharts",
                since="2026-12-20",
                until="2026-12-24",
                limit=5,
            )
        )
        assert calls
        assert "/chanoncharts/search/rss" in calls[0]
        assert "since=2026-12-20" in calls[0]
        assert "until=2026-12-24" in calls[0]
        assert result["tweets"]

    def test_empty_username_query_error_suggests_user_scope(self, monkeypatch):
        wire(
            monkeypatch,
            ["https://a.example"],
            http=lambda url, timeout: EMPTY_RSS,
            session=FakeSession([EMPTY_RSS]),
        )
        result = search(SearchRequest(query="chanoncharts", limit=5))
        error = result["search_metadata"]["error"]
        assert "no tweets found" in error.lower()
        assert "user=" in error or "from:" in error


class TestHandleLedQueries:
    def test_bare_username_query_retries_as_from_search(self, monkeypatch):
        calls = []

        def http(url, timeout=10):
            calls.append(url)
            if "from%3Achanoncharts" in url:
                return USER_QUERY_RSS
            return EMPTY_RSS

        wire(
            monkeypatch,
            ["https://a.example"],
            http=http,
            session=FakeSession([EMPTY_RSS]),
        )
        result = search(SearchRequest(query="chanoncharts", limit=5))
        assert result["tweets"]
        assert result["search_metadata"]["query"] == "chanoncharts"
        assert result["search_metadata"]["resolved_user"] == "chanoncharts"
        assert any("from%3Achanoncharts" in url for url in calls)
        assert all("/chanoncharts/rss" not in url for url in calls)

    def test_username_plus_term_retries_as_from_search_and_filters(self, monkeypatch):
        calls = []

        def http(url, timeout=10):
            calls.append(url)
            if "from%3AChanOnCharts" in url:
                return USER_QUERY_RSS
            return EMPTY_RSS

        wire(
            monkeypatch,
            ["https://a.example"],
            http=http,
            session=FakeSession([EMPTY_RSS]),
        )
        result = search(SearchRequest(query="ChanOnCharts RS", limit=5))
        assert [tweet["id"] for tweet in result["tweets"]] == ["2135855339295883410"]
        assert result["search_metadata"]["query"] == "ChanOnCharts RS"
        assert result["search_metadata"]["resolved_user"] == "ChanOnCharts"
        assert any("from%3AChanOnCharts" in url for url in calls)

    def test_normal_keyword_results_are_never_scoped(self, monkeypatch):
        calls = []

        def http(url, timeout=10):
            calls.append(url)
            return USER_QUERY_RSS

        wire(monkeypatch, ["https://a.example"], http=http, session=FakeSession([]))
        result = search(SearchRequest(query="ChanOnCharts RS", limit=5))
        assert result["tweets"]
        assert "resolved_user" not in result["search_metadata"]
        assert calls and all("from%3A" not in url for url in calls)

    def test_handle_retry_rejects_tweets_from_other_authors(self, monkeypatch):
        def http(url, timeout=10):
            if "from%3Achanoncharts" in url:
                return RSS
            return EMPTY_RSS

        wire(
            monkeypatch,
            ["https://a.example"],
            http=http,
            session=FakeSession([EMPTY_RSS]),
        )
        result = search(SearchRequest(query="chanoncharts", limit=5))
        assert result["tweets"] == []
        assert "resolved_user" not in result["search_metadata"]

    def test_short_keyword_query_stays_global(self, monkeypatch):
        calls = []

        def http(url, timeout=10):
            calls.append(url)
            return EMPTY_RSS

        wire(
            monkeypatch,
            ["https://a.example"],
            http=http,
            session=FakeSession([EMPTY_RSS]),
        )
        result = search(SearchRequest(query="mars rover", limit=5))
        assert result["tweets"] == []
        assert "resolved_user" not in result["search_metadata"]
        assert calls and "q=mars+rover" in calls[0]
        assert "from%3A" not in calls[0]
