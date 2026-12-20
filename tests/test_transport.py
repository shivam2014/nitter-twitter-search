"""Transport layer tests: browser deadline, challenge handling, recycling.

All tests are offline. Fake pages advance a fake monotonic clock, so deadline
behaviour is deterministic and no real browser or network is touched.
"""

from __future__ import annotations

import urllib.error
from types import SimpleNamespace

import pytest

from nitter_search import transport
from nitter_search.transport import (
    BrowserSession,
    BrowserUnavailable,
    ChallengeBlocked,
    TransportError,
    http_get,
)

CHALLENGE_BODY = (
    "<html><title>Making sure you&#39;re not a bot!</title>"
    "<body>Checking your browser...</body></html>"
)
TIMELINE_BODY = (
    "<html><title>Home / X</title>"
    "<body><div class='timeline-item'>hello</div></body></html>"
)
DISABLED_BODY = (
    "<html><title>Search</title>"
    "<body>Search has been disabled due to abuse</body></html>"
)


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def monotonic(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakePage:
    def __init__(
        self,
        clock: FakeClock,
        *,
        title: str = "Home / X",
        body: str = TIMELINE_BODY,
        timeline: bool = True,
        notice: bool = False,
        closed: bool = False,
        goto_error: Exception | None = None,
        goto_delay: float = 0.0,
        on_wait=None,
        loaded: bool = True,
        text: str = "loaded page text",
        title_error: Exception | None = None,
        content_error: Exception | None = None,
        selector_error: Exception | None = None,
        evaluate_error: Exception | None = None,
    ) -> None:
        self.clock = clock
        self._title = title
        self.body = body
        self.timeline = timeline
        self.notice = notice
        self.closed = closed
        self.goto_error = goto_error
        self.goto_delay = goto_delay
        self.on_wait = on_wait
        self.loaded = loaded
        self.text = text
        self.title_error = title_error
        self.content_error = content_error
        self.selector_error = selector_error
        self.evaluate_error = evaluate_error
        self.goto_calls: list[dict] = []
        self.wait_calls: list[float] = []
        self.route_calls: list[str] = []
        self.close_calls = 0
        self.default_timeout = None

    # -- page API used by BrowserSession ----------------------------------
    def goto(self, url, wait_until=None, timeout=None):
        self.goto_calls.append({"url": url, "wait_until": wait_until, "timeout": timeout})
        if self.goto_delay:
            self.clock.advance(self.goto_delay)
        if self.goto_error is not None:
            raise self.goto_error

    def title(self):
        if self.title_error is not None:
            raise self.title_error
        return self._title

    def content(self):
        if self.content_error is not None:
            raise self.content_error
        return self.body

    def query_selector(self, selector):
        if self.selector_error is not None:
            raise self.selector_error
        if selector == ".timeline-item":
            return object() if self.timeline else None
        if selector in {".error-panel", ".timeline", ".profile-card"}:
            return object() if self.notice else None
        return None

    def wait_for_timeout(self, ms):
        self.wait_calls.append(ms)
        self.clock.advance(ms / 1000.0)
        if self.on_wait is not None:
            self.on_wait(self, len(self.wait_calls))

    def evaluate(self, script):
        if self.evaluate_error is not None:
            raise self.evaluate_error
        if "readyState" in script:
            return "complete" if self.loaded else "loading"
        if "document.body" in script:
            return len(self.text)
        return None

    def is_closed(self):
        return self.closed

    def close(self):
        self.closed = True
        self.close_calls += 1

    def set_default_timeout(self, timeout):
        self.default_timeout = timeout

    def route(self, pattern, handler):
        self.route_calls.append(pattern)


class FakeContext:
    def __init__(self, pages=None, clock: FakeClock | None = None) -> None:
        self.pages = list(pages or [])
        self.clock = clock or FakeClock()
        self.new_page_calls = 0
        self.close_calls = 0
        self.closed = False

    def new_page(self):
        self.new_page_calls += 1
        if self.pages:
            return self.pages.pop(0)
        return FakePage(self.clock)

    def close(self):
        self.closed = True
        self.close_calls += 1


class FakeBrowser:
    def __init__(self, contexts=None, clock: FakeClock | None = None) -> None:
        self.contexts = list(contexts or [])
        self.clock = clock or FakeClock()
        self.new_context_calls = 0
        self.close_calls = 0

    def new_context(self):
        self.new_context_calls += 1
        if self.contexts:
            return self.contexts.pop(0)
        return FakeContext(clock=self.clock)

    def close(self):
        self.close_calls += 1


@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(transport, "time", SimpleNamespace(monotonic=fake.monotonic))
    return fake


def make_session(page, *, context=None, browser=None, **kwargs):
    session = BrowserSession(**kwargs)
    session._browser = browser if browser is not None else FakeBrowser()
    session._context = context if context is not None else FakeContext()
    session._page = page
    session._pages_served = 1
    return session


class TestDeadline:
    def test_timeout_caps_goto_and_total_challenge_wait(self, clock):
        page = FakePage(
            clock,
            title="Making sure you're not a bot!",
            body=CHALLENGE_BODY,
            timeline=False,
            notice=False,
        )
        session = make_session(page, page_timeout=25.0, challenge_timeout=15.0)
        started = clock.now

        with pytest.raises(ChallengeBlocked):
            session.fetch("https://mirror.example/search", timeout=1.5)

        assert len(page.goto_calls) == 1
        assert page.goto_calls[0]["url"] == "https://mirror.example/search"
        assert 0 < page.goto_calls[0]["timeout"] <= 1500
        assert sum(page.wait_calls) / 1000.0 <= 1.5 + 1e-3
        assert clock.now - started <= 1.5 + 1e-3
        assert all(ms <= 400 + 1e-6 for ms in page.wait_calls)

    def test_navigation_time_counts_against_total_budget(self, clock):
        page = FakePage(
            clock,
            title="Making sure you're not a bot!",
            body=CHALLENGE_BODY,
            timeline=False,
            notice=False,
            goto_delay=1.0,
        )
        session = make_session(page, page_timeout=25.0, challenge_timeout=15.0)
        started = clock.now

        with pytest.raises(ChallengeBlocked):
            session.fetch("https://mirror.example/search", timeout=1.5)

        assert page.goto_calls[0]["timeout"] <= 1500
        # Navigation consumed 1.0s, leaving only ~0.5s for the challenge wait.
        assert sum(page.wait_calls) <= 500 + 1e-3
        assert clock.now - started <= 1.5 + 1e-3

    def test_default_budget_adds_page_and_challenge_timeouts(self, clock):
        page = FakePage(clock)
        session = make_session(page, page_timeout=2.0, challenge_timeout=1.0)

        body = session.fetch("https://mirror.example/NASA")

        assert body == TIMELINE_BODY
        assert session._total_budget(None) == 3.0
        assert page.goto_calls[0]["timeout"] <= 3000
        assert page.wait_calls == []

    def test_goto_timeout_is_clear_transport_error_and_recycles(self, clock):
        page = FakePage(
            clock,
            goto_error=TimeoutError("Page.goto: Timeout 1000ms exceeded"),
        )
        context = FakeContext()
        browser = FakeBrowser()
        session = make_session(page, context=context, browser=browser)

        with pytest.raises(TransportError, match="(?i)timed out loading"):
            session.fetch("https://mirror.example/NASA", timeout=1.0)

        assert page.close_calls == 1
        assert context.closed
        assert session._page is None
        assert session._context is None
        assert session._browser is browser
        assert browser.close_calls == 0

    def test_waiting_timeout_raises_transport_error_within_budget(self, clock):
        page = FakePage(
            clock,
            title="Home / X",
            body="",
            timeline=False,
            notice=False,
            loaded=False,
            text="",
        )
        session = make_session(page)
        started = clock.now

        with pytest.raises(TransportError, match="(?i)timed out waiting"):
            session.fetch("https://mirror.example/NASA", timeout=0.6)

        assert sum(page.wait_calls) <= 600 + 1e-3
        assert clock.now - started <= 0.6 + 1e-3


class TestChallengeAndSettledPages:
    def test_challenge_title_raises_after_budget(self, clock):
        page = FakePage(
            clock,
            title="Making sure you're not a bot!",
            body=CHALLENGE_BODY,
            timeline=False,
            notice=False,
        )
        session = make_session(page)
        started = clock.now

        with pytest.raises(ChallengeBlocked, match="did not clear"):
            session._await_content(page, 0.5)

        assert clock.now - started <= 0.5 + 1e-3
        assert sum(page.wait_calls) <= 500 + 1e-3
        assert all(ms <= 400 + 1e-6 for ms in page.wait_calls)

    def test_challenge_body_raises_after_budget(self, clock):
        page = FakePage(
            clock,
            title="Home / X",
            body=CHALLENGE_BODY,
            timeline=True,
            notice=False,
        )
        session = make_session(page)
        started = clock.now

        with pytest.raises(ChallengeBlocked):
            session._await_content(page, 0.5)

        assert clock.now - started <= 0.5 + 1e-3
        assert all(ms <= 400 + 1e-6 for ms in page.wait_calls)

    def test_settled_timeline_returns_body_before_budget(self, clock):
        page = FakePage(clock, body=TIMELINE_BODY, timeline=True)
        session = make_session(page)
        started = clock.now

        body = session._await_content(page, 10.0)

        assert body == TIMELINE_BODY
        assert page.wait_calls == []
        assert clock.now == started

    def test_challenge_clearing_returns_once_timeline_settles(self, clock):
        def on_wait(page, _count):
            page._title = "Home / X"
            page.timeline = True

        page = FakePage(
            clock,
            title="Making sure you're not a bot!",
            body=TIMELINE_BODY,
            timeline=False,
            notice=False,
            on_wait=on_wait,
        )
        session = make_session(page)
        started = clock.now

        body = session._await_content(page, 15.0)

        assert body == TIMELINE_BODY
        assert len(page.wait_calls) == 1
        assert page.wait_calls[0] <= 400 + 1e-6
        assert clock.now - started <= 0.5

    def test_bare_disabled_notice_returns_without_full_budget(self, clock):
        page = FakePage(
            clock,
            title="Search",
            body=DISABLED_BODY,
            timeline=False,
            notice=False,
            loaded=True,
            text="Search has been disabled due to abuse",
        )
        session = make_session(page)
        started = clock.now

        body = session._await_content(page, 5.0)

        assert body == DISABLED_BODY
        assert clock.now - started < 5.0


class TestRecyclingAndPages:
    def test_navigation_failure_recycles_page_and_keeps_browser(self, clock):
        page = FakePage(clock, goto_error=RuntimeError("connection reset"))
        context = FakeContext()
        browser = FakeBrowser()
        session = make_session(page, context=context, browser=browser)

        with pytest.raises(TransportError, match="Navigation failed"):
            session.fetch("https://mirror.example/NASA")

        assert page.close_calls == 1
        assert context.closed and context.close_calls == 1
        assert session._page is None
        assert session._context is None
        assert session._pages_served == 0
        assert session._browser is browser
        assert browser.close_calls == 0

    def test_challenge_timeout_recycles_page_and_keeps_browser(self, clock):
        page = FakePage(
            clock,
            title="Making sure you're not a bot!",
            body=CHALLENGE_BODY,
            timeline=False,
            notice=False,
        )
        context = FakeContext()
        browser = FakeBrowser()
        session = make_session(page, context=context, browser=browser)

        with pytest.raises(ChallengeBlocked):
            session.fetch("https://mirror.example/NASA", timeout=0.25)

        assert page.close_calls == 1
        assert context.closed
        assert session._page is None
        assert session._context is None
        assert session._browser is browser
        assert browser.close_calls == 0

    def test_next_fetch_after_failure_recreates_context(self, clock):
        failing = FakePage(clock, goto_error=RuntimeError("nav failed"))
        fresh = FakePage(clock, body=TIMELINE_BODY, timeline=True)
        first_context = FakeContext([failing])
        second_context = FakeContext([fresh])
        browser = FakeBrowser([second_context])
        session = BrowserSession(page_timeout=5.0, challenge_timeout=2.0)
        session._browser = browser
        session._context = first_context
        session._pages_served = 0

        with pytest.raises(TransportError):
            session.fetch("https://mirror.example/one", timeout=1.0)
        assert browser.new_context_calls == 0

        assert session.fetch("https://mirror.example/two", timeout=1.0) == TIMELINE_BODY
        assert browser.new_context_calls == 1
        assert session._context is second_context
        assert session._browser is browser

    def test_new_page_recycles_after_max_pages(self, clock):
        old_page = FakePage(clock)
        new_page = FakePage(clock)
        old_context = FakeContext()
        new_context = FakeContext([new_page])
        browser = FakeBrowser([new_context])
        session = BrowserSession(max_pages=2)
        session._browser = browser
        session._context = old_context
        session._page = old_page
        session._pages_served = 2

        page = session._new_page()

        assert page is new_page
        assert old_page.close_calls == 1
        assert old_context.closed and old_context.close_calls == 1
        assert browser.new_context_calls == 1
        assert new_context.new_page_calls == 1
        assert session._page is new_page
        assert session._pages_served == 1

    def test_new_page_replaces_closed_page_on_existing_context(self, clock):
        closed = FakePage(clock, closed=True)
        fresh = FakePage(clock)
        context = FakeContext([fresh])
        session = BrowserSession()
        session._browser = FakeBrowser()
        session._context = context
        session._page = closed
        session._pages_served = 1

        page = session._new_page()

        assert page is fresh
        assert session._page is fresh
        assert context.new_page_calls == 1
        assert session._pages_served == 2

    def test_new_page_reuses_open_page(self, clock):
        page = FakePage(clock)
        session = make_session(page)

        assert session._new_page() is page
        assert session._page is page


class TestBrowserBackends:
    def test_missing_backends_raise_browser_unavailable(self, monkeypatch):
        monkeypatch.setattr(transport, "camoufox_ready", lambda: False)
        monkeypatch.setattr(transport, "_playwright_ready", lambda firefox=False: False)
        session = BrowserSession()

        with pytest.raises(BrowserUnavailable):
            session.start()

    def test_unknown_backend_raises_browser_unavailable(self, monkeypatch):
        monkeypatch.setattr(transport, "camoufox_ready", lambda: False)
        monkeypatch.setattr(transport, "_playwright_ready", lambda firefox=False: False)

        with pytest.raises(BrowserUnavailable):
            BrowserSession(backend="does-not-exist").start()


class TestHttpGet:
    @staticmethod
    def http_error(code: int) -> urllib.error.HTTPError:
        return urllib.error.HTTPError(
            "https://mirror.example/x", code, "error", {}, None
        )

    @pytest.mark.parametrize("code", [403, 429, 451])
    def test_challenge_statuses_map_to_challenge_blocked(self, monkeypatch, code):
        def fake_urlopen(*args, **kwargs):
            raise self.http_error(code)

        monkeypatch.setattr(transport.urllib.request, "urlopen", fake_urlopen)

        with pytest.raises(ChallengeBlocked):
            http_get("https://mirror.example/x")

    def test_other_http_errors_map_to_transport_error(self, monkeypatch):
        def fake_urlopen(*args, **kwargs):
            raise self.http_error(500)

        monkeypatch.setattr(transport.urllib.request, "urlopen", fake_urlopen)

        with pytest.raises(TransportError) as excinfo:
            http_get("https://mirror.example/x")
        assert not isinstance(excinfo.value, ChallengeBlocked)
        assert "HTTP 500" in str(excinfo.value)

    def test_url_error_maps_to_transport_error(self, monkeypatch):
        def fake_urlopen(*args, **kwargs):
            raise urllib.error.URLError("connection refused")

        monkeypatch.setattr(transport.urllib.request, "urlopen", fake_urlopen)

        with pytest.raises(TransportError, match="connection refused"):
            http_get("https://mirror.example/x")

    def test_os_error_maps_to_transport_error(self, monkeypatch):
        def fake_urlopen(*args, **kwargs):
            raise OSError("network unreachable")

        monkeypatch.setattr(transport.urllib.request, "urlopen", fake_urlopen)

        with pytest.raises(TransportError, match="network unreachable"):
            http_get("https://mirror.example/x")

    def test_success_returns_decoded_body(self, monkeypatch):
        class FakeHeaders:
            def get_content_charset(self):
                return "utf-8"

        class FakeResponse:
            headers = FakeHeaders()

            def __init__(self):
                self._data = "hello".encode("utf-8")

            def read(self, amount=-1):
                data, self._data = self._data, b""
                return data

            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                return False

        monkeypatch.setattr(
            transport.urllib.request, "urlopen", lambda *a, **kw: FakeResponse()
        )

        assert http_get("https://mirror.example/x") == "hello"


class TestPublicApi:
    def test_public_names_remain_available(self):
        for name in (
            "BrowserSession",
            "TransportError",
            "ChallengeBlocked",
            "BrowserUnavailable",
            "get_default_session",
            "shutdown_default_session",
            "http_get",
            "camoufox_ready",
        ):
            assert hasattr(transport, name)
