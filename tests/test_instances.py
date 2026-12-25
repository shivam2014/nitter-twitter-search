"""Instance discovery, capability-aware health memory and probing."""

import http.client
import json
import time
import urllib.error

import pytest

from nitter_search import instances
from nitter_search.instances import (
    HEALTH_TTL,
    SEED_INSTANCES,
    cache_file,
    candidates,
    check_all,
    discover,
    health_file,
    health_rank,
    probe,
    record_result,
)

STATUS_PAYLOAD = {
    "hosts": [
        {
            "url": "https://slow.example",
            "healthy": True,
            "rss": True,
            "points": 10,
            "is_bad_host": False,
        },
        {
            "url": "https://fast.example",
            "healthy": True,
            "rss": True,
            "points": 80,
            "is_bad_host": False,
        },
        {
            "url": "https://dead.example",
            "healthy": False,
            "rss": False,
            "points": 99,
            "is_bad_host": False,
        },
        {
            "url": "https://banned.example",
            "healthy": True,
            "rss": True,
            "points": 100,
            "is_bad_host": True,
        },
        {
            "url": "nitter.net",
            "healthy": True,
            "rss": True,
            "points": 500,
            "is_bad_host": False,
        },
    ]
}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("NITTER_INSTANCES", raising=False)


@pytest.fixture
def status(monkeypatch):
    monkeypatch.setattr(instances, "fetch_status", lambda timeout=8.0: STATUS_PAYLOAD["hosts"])
    return STATUS_PAYLOAD


def write_raw_health(payload):
    health_file().write_text(json.dumps(payload))


def raw_health():
    return json.loads(health_file().read_text())


def host(url, points=50, healthy=True, rss=True):
    return {
        "url": url,
        "healthy": healthy,
        "rss": rss,
        "points": points,
        "is_bad_host": False,
    }


class TestDiscover:
    def test_orders_by_points(self, status):
        urls = [record["url"] for record in discover(force=True)]
        assert urls.index("https://fast.example") < urls.index("https://slow.example")

    def test_drops_unhealthy_and_bad_hosts(self, status):
        urls = {record["url"] for record in discover(force=True)}
        assert "https://dead.example" not in urls
        assert "https://banned.example" not in urls

    def test_drops_known_dead_domains(self, status):
        urls = {record["url"] for record in discover(force=True)}
        assert "https://nitter.net" not in urls

    def test_record_shape_includes_health(self, status):
        record = discover(force=True)[0]
        assert {"url", "healthy", "rss", "bad", "points", "version", "health"} <= set(record)
        assert record["health"] in (0, 1, 2)

    def test_caches_result(self, status, monkeypatch):
        discover(force=True)
        assert cache_file().exists()
        calls = []
        monkeypatch.setattr(
            instances, "fetch_status", lambda timeout=8.0: calls.append(1) or []
        )
        discover()
        assert calls == []

    def test_force_refetches_even_with_cache(self, status, monkeypatch):
        discover(force=True)
        calls = []
        monkeypatch.setattr(
            instances, "fetch_status", lambda timeout=8.0: calls.append(1) or []
        )
        discover(force=True)
        assert calls == [1]

    def test_falls_back_to_seeds(self, monkeypatch):
        monkeypatch.setattr(instances, "fetch_status", lambda timeout=8.0: [])
        urls = [record["url"] for record in discover(force=True)]
        assert SEED_INSTANCES[0] in urls
        assert all(url in urls for url in SEED_INSTANCES)

    def test_xcopy_is_a_seed(self):
        assert "https://xcopy.uk" in SEED_INSTANCES

    def test_include_unknown_keeps_unhealthy(self, status):
        urls = {record["url"] for record in discover(force=True, include_unknown=True)}
        assert "https://dead.example" in urls

    def test_env_instances_prepended_and_deduped(self, status, monkeypatch):
        monkeypatch.setenv(
            "NITTER_INSTANCES",
            "https://self.example/, self.example, https://fast.example",
        )
        records = discover(force=True)
        urls = [record["url"] for record in records]
        assert urls[:2] == ["https://self.example", "https://fast.example"]
        assert urls.count("https://self.example") == 1
        assert urls.count("https://fast.example") == 1
        # Env entries use the normal record shape.
        assert {"url", "healthy", "rss", "bad", "points", "version", "health"} <= set(records[0])

    def test_env_instances_work_without_status(self, monkeypatch):
        monkeypatch.setenv("NITTER_INSTANCES", "my.nitter.local")
        monkeypatch.setattr(instances, "fetch_status", lambda timeout=8.0: [])
        urls = [record["url"] for record in discover(force=True)]
        assert urls[0] == "https://my.nitter.local"

    def test_invalid_env_entries_are_ignored(self, status, monkeypatch):
        monkeypatch.setenv("NITTER_INSTANCES", ", , not a url with spaces, https://ok.example")
        urls = [record["url"] for record in discover(force=True)]
        assert urls[0] == "https://ok.example"

    def test_discover_uses_requested_capability_for_ranking(self, status):
        record_result("https://fast.example", False, "search_rss", "HTTP 503")
        by_search = [r["url"] for r in discover(force=True, capabilities=["search_rss"])]
        by_timeline = [r["url"] for r in discover(force=True, capabilities=["timeline_rss"])]
        assert by_search.index("https://slow.example") < by_search.index("https://fast.example")
        assert by_timeline.index("https://fast.example") < by_timeline.index("https://slow.example")


class TestHealth:
    def test_failure_is_remembered_per_capability(self):
        record_result("https://fast.example", False, "search_rss", "HTTP 503 upstream")
        state = raw_health()
        entry = state["https://fast.example"]["search_rss"]
        assert entry["failures"] == 1
        assert entry["last_fail"] > 0
        assert entry["last_error"] == "HTTP 503 upstream"

    def test_default_capability_keeps_old_call_shape(self):
        record_result("https://fast.example", False)
        state = raw_health()
        assert state["https://fast.example"]["timeline_rss"]["failures"] == 1
        assert health_rank("https://fast.example") == 2

    def test_success_resets_failures_and_clears_error(self):
        record_result("https://fast.example", False, "search_html", "challenge")
        record_result("https://fast.example", False, "search_html", "challenge")
        record_result("https://fast.example", True, "search_html")
        entry = raw_health()["https://fast.example"]["search_html"]
        assert entry["failures"] == 0
        assert entry["last_ok"] > 0
        assert entry["last_error"] is None
        assert health_rank("https://fast.example", "search_html") == 0

    def test_long_error_is_truncated(self):
        record_result("https://fast.example", False, "search_rss", "x" * 500)
        entry = raw_health()["https://fast.example"]["search_rss"]
        assert len(entry["last_error"]) == 160
        assert entry["last_error"].startswith("xxxx")

    def test_capability_isolation(self):
        record_result("https://fast.example", False, "search_rss", "HTTP 503")
        assert health_rank("https://fast.example", "search_rss") == 2
        assert health_rank("https://fast.example", "timeline_rss") == 1
        assert health_rank("https://fast.example", "search_html") == 1
        # Aggregate across all capabilities still sees the failure.
        assert health_rank("https://fast.example") == 2

    def test_unknown_capability_strings_are_accepted(self):
        record_result("https://fast.example", False, "made_up_capability", "boom")
        assert health_rank("https://fast.example", "made_up_capability") == 2
        assert health_rank("https://fast.example", "another_unknown") == 1
        assert "made_up_capability" in raw_health()["https://fast.example"]

    def test_multiple_capabilities_aggregate_pessimistically(self):
        record_result("https://fast.example", True, "timeline_rss")
        record_result("https://fast.example", False, "search_rss", "HTTP 503")
        assert health_rank("https://fast.example", ["timeline_rss", "search_rss"]) == 2
        assert health_rank("https://fast.example", ["timeline_rss"]) == 0

    def test_recent_failure_sinks_in_default_order(self, status):
        discover(force=True)
        record_result("https://fast.example", False)
        urls = [record["url"] for record in discover()]
        assert urls.index("https://slow.example") < urls.index("https://fast.example")

    def test_old_failure_no_longer_sinks(self):
        now = time.time()
        write_raw_health(
            {
                "https://fast.example": {
                    "timeline_rss": {
                        "last_ok": 0,
                        "last_fail": now - HEALTH_TTL - 5,
                        "failures": 4,
                        "last_error": "old",
                    }
                }
            }
        )
        assert health_rank("https://fast.example", "timeline_rss") == 1

    def test_recent_ok_keeps_rank_zero_within_window(self):
        write_raw_health(
            {
                "https://fast.example": {
                    "timeline_rss": {
                        "last_ok": time.time() - HEALTH_TTL,
                        "last_fail": 0,
                        "failures": 0,
                        "last_error": None,
                    }
                }
            }
        )
        assert health_rank("https://fast.example", "timeline_rss") == 0

    def test_malformed_health_file_is_tolerated(self):
        health_file().write_text("{not json")
        assert health_rank("https://fast.example") == 1
        record_result("https://fast.example", True, "timeline_rss")
        assert raw_health()["https://fast.example"]["timeline_rss"]["last_ok"] > 0

    def test_non_dict_health_file_is_tolerated(self):
        health_file().write_text(json.dumps(["not", "a", "dict"]))
        assert health_rank("https://fast.example") == 1
        record_result("https://fast.example", False, "search_rss", "boom")
        assert raw_health()["https://fast.example"]["search_rss"]["failures"] == 1

    def test_legacy_flat_health_entry_is_migrated(self):
        now = time.time()
        write_raw_health(
            {
                "https://fast.example": {
                    "last_ok": now,
                    "last_fail": 0,
                    "failures": 0,
                }
            }
        )
        assert health_rank("https://fast.example") == 0
        assert health_rank("https://fast.example", "timeline_rss") == 0
        record_result("https://fast.example", False, "search_rss", "later")
        state = raw_health()["https://fast.example"]
        assert state["timeline_rss"]["last_ok"] == now
        assert state["search_rss"]["failures"] == 1

    def test_malformed_nested_entries_are_skipped(self):
        write_raw_health(
            {
                "https://fast.example": {
                    "search_rss": "garbage",
                    "timeline_rss": {"last_ok": "bad", "failures": "worse"},
                },
                "https://bad.example": {"timeline_rss": None},
            }
        )
        assert health_rank("https://fast.example", "search_rss") == 1
        assert health_rank("https://fast.example", "timeline_rss") == 1
        record_result("https://bad.example", True, "timeline_rss")
        assert raw_health()["https://bad.example"]["timeline_rss"]["last_ok"] > 0

    def test_atomic_write_leaves_no_temp_files(self):
        record_result("https://fast.example", False, "search_rss", "boom")
        leftovers = list(health_file().parent.glob("*.tmp"))
        assert leftovers == []

    def test_ttl_constant_is_sane(self):
        assert 0 < HEALTH_TTL <= 24 * 60 * 60

    def test_invalid_instance_is_ignored(self):
        record_result("not a url", False)  # must not raise
        assert health_rank("not a url") == 1


class TestStatusTrackers:
    def test_fetch_status_merges_both_trackers(self, monkeypatch):
        payloads = {
            "https://status.d420.de/api/v1/instances": '{"hosts": [{"url": "https://one.example", "healthy": true, "rss": true, "points": 50}]}',
            "https://status.d420.net/api/v1/instances": '{"hosts": [{"url": "https://two.example", "healthy": true, "rss": true, "points": 90}, {"url": "https://one.example", "healthy": true, "rss": true, "points": 10}]}',
        }
        seen = []

        def fake_get(url, timeout=8.0):
            seen.append(url)
            return payloads[url]

        monkeypatch.setattr(instances, "_http_get", fake_get)
        hosts = instances.fetch_status()
        assert seen == list(instances.STATUS_URLS)
        assert [host["url"] for host in hosts] == [
            "https://one.example",
            "https://two.example",
        ]

    def test_fetch_status_skips_failed_tracker(self, monkeypatch):
        def fake_get(url, timeout=8.0):
            if "d420.de" in url:
                raise OSError("down")
            return '{"hosts": [{"url": "https://two.example", "healthy": true}]}'

        monkeypatch.setattr(instances, "_http_get", fake_get)
        hosts = instances.fetch_status()
        assert [host["url"] for host in hosts] == ["https://two.example"]

    def test_fetch_status_skips_tracker_raising_http_exception(self, monkeypatch):
        def fake_get(url, timeout=8.0):
            if "d420.de" in url:
                raise http.client.IncompleteRead(b"partial")
            return '{"hosts": [{"url": "https://two.example", "healthy": true}]}'

        monkeypatch.setattr(instances, "_http_get", fake_get)
        hosts = instances.fetch_status()
        assert [host["url"] for host in hosts] == ["https://two.example"]

    def test_fetch_status_bounds_total_time_across_trackers(self, monkeypatch):
        calls = []

        def fake_get(url, timeout=8.0):
            calls.append(timeout)
            time.sleep(min(float(timeout), 0.06))
            return '{"hosts": [{"url": "https://one.example", "healthy": true}]}'

        monkeypatch.setattr(instances, "_http_get", fake_get)
        started = time.monotonic()
        instances.fetch_status(timeout=0.05)
        elapsed = time.monotonic() - started
        assert len(calls) == 1
        assert elapsed < 0.2


class TestCandidates:
    def test_override_wins(self, status, monkeypatch):
        monkeypatch.setenv("NITTER_INSTANCES", "https://self.example")
        assert candidates(["https://only.example"]) == ["https://only.example"]

    def test_override_wins_over_env_and_dedupes_in_order(self, monkeypatch):
        monkeypatch.setenv("NITTER_INSTANCES", "https://self.example")
        assert candidates(
            ["b.example", "https://b.example", "https://a.example/"]
        ) == ["https://b.example", "https://a.example"]

    def test_limit_applies(self, status):
        assert len(candidates(limit=1)) == 1

    def test_known_seeds_precede_unprobed_status_hosts(self, status):
        urls = candidates(limit=2)
        assert urls[0] == instances.SEED_INSTANCES[0]

    def test_env_instances_come_first(self, status, monkeypatch):
        monkeypatch.setenv("NITTER_INSTANCES", "https://first.example, second.example")
        urls = candidates(limit=4)
        assert urls[:2] == ["https://first.example", "https://second.example"]

    def test_capability_ordering(self, status, monkeypatch):
        monkeypatch.setattr(instances, "SEED_INSTANCES", ())
        record_result("https://fast.example", False, "search_rss", "HTTP 503")
        by_search = candidates(limit=2, capabilities=["search_rss"])
        by_timeline = candidates(limit=2, capabilities=["timeline_rss"])
        assert by_search == ["https://slow.example", "https://fast.example"]
        assert by_timeline == ["https://fast.example", "https://slow.example"]

    def test_refreshes_discovery_once_when_all_candidates_failed(self, monkeypatch):
        monkeypatch.setattr(instances, "SEED_INSTANCES", ())
        calls = []

        def fake_status(timeout=8.0):
            calls.append(timeout)
            if len(calls) == 1:
                return [host("https://old.example", points=90)]
            return [host("https://new.example", points=40)]

        monkeypatch.setattr(instances, "fetch_status", fake_status)
        record_result("https://old.example", False, "timeline_rss", "down")
        urls = candidates(limit=1)
        assert urls == ["https://new.example"]
        assert len(calls) == 2
        assert all(0 < value <= 8.0 for value in calls)

    def test_refresh_does_not_loop(self, monkeypatch):
        monkeypatch.setattr(instances, "SEED_INSTANCES", ())
        calls = []

        def fake_status(timeout=8.0):
            calls.append(timeout)
            return [host("https://down.example", points=90)]

        monkeypatch.setattr(instances, "fetch_status", fake_status)
        record_result("https://down.example", False, "search_rss", "down")
        urls = candidates(limit=1, capabilities=["search_rss"])
        assert urls == ["https://down.example"]
        assert len(calls) == 2

    def test_forced_discovery_does_not_double_fetch(self, monkeypatch):
        monkeypatch.setattr(instances, "SEED_INSTANCES", ())
        calls = []
        monkeypatch.setattr(
            instances,
            "fetch_status",
            lambda timeout=8.0: calls.append(timeout) or [host("https://down.example", points=90)],
        )
        record_result("https://down.example", False, "timeline_rss", "down")
        assert candidates(limit=1, force=True) == ["https://down.example"]
        assert len(calls) == 1

    def test_refresh_ignores_failures_in_other_capabilities(self, monkeypatch):
        monkeypatch.setattr(instances, "SEED_INSTANCES", ())
        calls = []
        monkeypatch.setattr(
            instances,
            "fetch_status",
            lambda timeout=8.0: calls.append(timeout) or [host("https://flaky.example", points=90)],
        )
        record_result("https://flaky.example", False, "timeline_rss", "down")
        urls = candidates(limit=1, capabilities=["search_rss"])
        assert urls == ["https://flaky.example"]
        assert len(calls) == 1


class TestProbe:
    def test_ok_when_timeline_and_search_feeds_have_items(self, monkeypatch):
        requested = []

        def fake_get(url, timeout=8.0):
            requested.append(url)
            if "/search/" in url:
                return "<rss><item>search</item></rss>"
            return "<rss><item>timeline</item></rss>"

        monkeypatch.setattr(instances, "_http_get", fake_get)
        result = probe("https://fast.example")
        assert result["ok"] and result["rss"] and not result["challenge"]
        assert result["search_ok"] is True
        assert result["detail"] == "" and result["search_detail"] == ""
        assert any(url.endswith("/NASA/rss") for url in requested)
        assert any(
            "/search/rss?f=tweets&q=NASA" in url for url in requested
        )
        assert isinstance(result["latency_ms"], int)

    def test_search_feed_failure_is_reported_without_failing_timeline(self, monkeypatch):
        def fake_get(url, timeout=8.0):
            if "/search/" in url:
                raise OSError("search refused")
            return "<rss><item>timeline</item></rss>"

        monkeypatch.setattr(instances, "_http_get", fake_get)
        result = probe("https://fast.example")
        assert result["ok"] is True
        assert result["search_ok"] is False
        assert "refused" in result["search_detail"]
        assert result["latency_ms"] is not None

    def test_disabled_search_is_reported(self, monkeypatch):
        def fake_get(url, timeout=8.0):
            if "/search/" in url:
                return "Search has been disabled due to abuse"
            return "<rss><item>x</item></rss>"

        monkeypatch.setattr(instances, "_http_get", fake_get)
        result = probe("https://fast.example")
        assert result["ok"] is True
        assert result["search_ok"] is False
        assert result["search_detail"] == "disabled"

    def test_search_challenge_is_detected(self, monkeypatch):
        def fake_get(url, timeout=8.0):
            if "/search/" in url:
                return "Making sure you're not a bot!"
            return "<rss><item>x</item></rss>"

        monkeypatch.setattr(instances, "_http_get", fake_get)
        result = probe("https://fast.example")
        assert result["ok"] is True
        assert result["search_ok"] is False
        assert result["challenge"] is True
        assert result["search_detail"] == "challenge"

    def test_search_http_error_is_reported(self, monkeypatch):
        def fake_get(url, timeout=8.0):
            if "/search/" in url:
                raise urllib.error.HTTPError(url, 429, "Too Many Requests", None, None)
            return "<rss><item>x</item></rss>"

        monkeypatch.setattr(instances, "_http_get", fake_get)
        result = probe("https://fast.example")
        assert result["ok"] is True
        assert result["search_ok"] is False
        assert result["search_detail"] == "HTTP 429"

    def test_challenge_detected(self, monkeypatch):
        calls = []

        def fake_get(url, timeout=8.0):
            calls.append(url)
            return "Making sure you're not a bot!"

        monkeypatch.setattr(instances, "_http_get", fake_get)
        result = probe("https://fast.example")
        assert result["challenge"] and not result["ok"]
        assert result["search_ok"] is False
        # A challenge on the timeline probe skips the search probe.
        assert len(calls) == 1

    def test_network_error_is_reported(self, monkeypatch):
        def boom(url, timeout=8.0):
            raise OSError("connection refused")

        monkeypatch.setattr(instances, "_http_get", boom)
        result = probe("https://fast.example")
        assert not result["ok"]
        assert not result["search_ok"]
        assert "refused" in result["detail"]
        assert result["latency_ms"] is not None

    def test_timeline_http_error_is_reported(self, monkeypatch):
        def fake_get(url, timeout=8.0):
            raise urllib.error.HTTPError(url, 503, "Service Unavailable", None, None)

        monkeypatch.setattr(instances, "_http_get", fake_get)
        result = probe("https://fast.example")
        assert result["ok"] is False
        assert result["detail"] == "HTTP 503"
        assert result["search_ok"] is False

    def test_check_all_sorts_healthy_first(self, monkeypatch):
        probes = {
            "https://slow.example": {
                "url": "https://slow.example",
                "ok": True,
                "latency_ms": 500,
            },
            "https://dead.example": {
                "url": "https://dead.example",
                "ok": False,
                "latency_ms": 10,
            },
            "https://fast.example": {
                "url": "https://fast.example",
                "ok": True,
                "latency_ms": 50,
            },
        }
        monkeypatch.setattr(instances, "probe", lambda url: probes[url])
        results = check_all(
            ["https://slow.example", "https://dead.example", "https://fast.example"]
        )
        assert [item["url"] for item in results] == [
            "https://fast.example",
            "https://slow.example",
            "https://dead.example",
        ]
