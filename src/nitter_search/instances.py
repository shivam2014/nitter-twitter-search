"""Nitter instance discovery, health probing and ranking.

Public Nitter instances come and go, and the set that works changes monthly.
Rather than hard-coding a list that rots, we ask a status aggregator which
instances are healthy right now, keep its answer in a small cache, and fall back
to a seed list when the aggregator is unreachable.

Health is tracked per URL and per capability. A mirror that serves timeline RSS
fine may still have search disabled or challenge-gated, so a search failure
should not sink its timeline reputation (and vice versa). Capabilities are
plain strings; standard names live in ``CAPABILITIES`` but any string is
accepted and stored.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .parse import classify_page
from .urls import normalize_instance

#: Public health trackers. Both return the same ``{"hosts": [...]}`` shape;
#: they track different Nitter forks/pools, so both are queried.
STATUS_URLS = (
    "https://status.d420.de/api/v1/instances",
    "https://status.d420.net/api/v1/instances",
)
STATUS_URL = STATUS_URLS[0]
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DISCOVERY_TTL = 6 * 60 * 60

#: Standard capability names. Unknown strings are accepted everywhere.
CAPABILITIES = (
    "timeline_rss",
    "timeline_html",
    "search_rss",
    "search_html",
    "search_top_rss",
    "search_top_html",
    "status_html",
)
DEFAULT_CAPABILITY = "timeline_rss"

#: Known-good instances, used when discovery is unavailable.
SEED_INSTANCES = (
    "https://xcopy.uk",
    "https://nitter.cf",
    "https://nitter.mizuki.st",
    "https://nitter.netbub.com",
)

#: Instances that are known to be dead or permanently closed.
KNOWN_DEAD = {
    "nitter.net",
    "nitter.moe",
    "nitter.pussthecat.org",
    "nitter.snopyta.org",
    "xcancel.com",
    "nitter.poast.org",
    "nitter.woodland.cafe",
    "nitter.kavin.rocks",
}

#: How long a failure keeps an instance out of the preferred order.
HEALTH_TTL = 15 * 60

#: Failure entries are pruned once this many HEALTH_TTL windows have passed.
_HEALTH_RETENTION = HEALTH_TTL * 8

_HEALTH_FIELDS = ("last_ok", "last_fail", "failures", "last_error")
_MAX_ERROR_LEN = 160


def cache_dir() -> Path:
    root = os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")
    path = Path(root) / "nitter-search"
    path.mkdir(parents=True, exist_ok=True)
    return path


def cache_file() -> Path:
    return cache_dir() / "instances.json"


def health_file() -> Path:
    return cache_dir() / "health.json"


# -- small coercion helpers ------------------------------------------------

def _checked_instance(instance: str) -> str:
    """Normalise an instance URL, rejecting whitespace-bearing hosts."""
    normalized = normalize_instance(instance)
    if any(character.isspace() for character in normalized):
        raise ValueError(f"Invalid instance URL: {instance!r}")
    return normalized




def _number(value: Any) -> float:
    try:
        if value is None or isinstance(value, bool):
            return 0.0
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _short_error(error: Any) -> Optional[str]:
    if error is None:
        return None
    text = str(error).strip()
    return text[:_MAX_ERROR_LEN]


def _normalise_entry(raw: Any) -> Optional[Dict[str, Any]]:
    """Coerce one capability entry into the canonical shape."""
    if not isinstance(raw, dict):
        return None
    failures = int(max(0.0, _number(raw.get("failures", 0))))
    last_error = raw.get("last_error")
    if last_error is not None:
        last_error = _short_error(last_error)
    return {
        "last_ok": _number(raw.get("last_ok", 0)),
        "last_fail": _number(raw.get("last_fail", 0)),
        "failures": failures,
        "last_error": last_error,
    }


def _is_flat_entry(raw: Dict[str, Any]) -> bool:
    """True when ``raw`` looks like the old pre-capability shape."""
    if not any(field in raw for field in _HEALTH_FIELDS):
        return False
    # Nested capability maps have dict values; flat entries do not.
    return not any(isinstance(value, dict) for value in raw.values())


def _normalise_health(payload: Any) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """Return ``{url: {capability: entry}}``, tolerating old/malformed files."""
    if not isinstance(payload, dict):
        return {}
    state: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for url, value in payload.items():
        if not isinstance(url, str) or not isinstance(value, dict):
            continue
        try:
            key = _checked_instance(url)
        except ValueError:
            continue
        capabilities: Dict[str, Dict[str, Any]] = {}
        if _is_flat_entry(value):
            # Migrate the v1 flat record under the default capability.
            entry = _normalise_entry(value)
            if entry is not None:
                capabilities[DEFAULT_CAPABILITY] = entry
        else:
            for capability, raw_entry in value.items():
                if not isinstance(capability, str):
                    continue
                entry = _normalise_entry(raw_entry)
                if entry is not None:
                    capabilities[capability] = entry
        if capabilities:
            state.setdefault(key, {}).update(capabilities)
    return state


def _read_health() -> Dict[str, Dict[str, Dict[str, Any]]]:
    path = health_file()
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return _normalise_health(payload)


def _atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically via a sibling temp file."""
    tmp_name: Optional[str] = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_name = handle.name
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        tmp_name = None
    except OSError:
        pass
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _write_health(state: Dict[str, Dict[str, Dict[str, Any]]]) -> None:
    try:
        _atomic_write_text(health_file(), json.dumps(state, indent=2))
    except OSError:
        pass


def _capability_list(capability: Any) -> Optional[List[str]]:
    """Normalise ``capability`` into ``None`` (aggregate) or a list of names."""
    if capability is None:
        return None
    if isinstance(capability, str):
        return [capability]
    try:
        names = [str(item) for item in capability if item is not None]
    except TypeError:
        return [str(capability)]
    return names or None


def record_result(
    instance: str,
    ok: bool,
    capability: str = DEFAULT_CAPABILITY,
    error: Any = None,
) -> None:
    """Remember whether an instance answered, per capability.

    Success clears the failure counter and records ``last_ok``. Failure bumps
    ``failures``, records ``last_fail`` and stores a short ``last_error``.
    Writes are atomic so concurrent CLI/MCP processes cannot truncate the
    health cache.
    """
    try:
        key = _checked_instance(instance)
    except ValueError:
        return
    capability = DEFAULT_CAPABILITY if capability is None else str(capability)
    state = _read_health()
    url_state = state.setdefault(key, {})
    entry = dict(url_state.get(capability) or {})
    entry.setdefault("last_ok", 0.0)
    entry.setdefault("last_fail", 0.0)
    entry.setdefault("failures", 0)
    entry.setdefault("last_error", None)
    now = time.time()
    if ok:
        entry.update(last_ok=now, failures=0, last_error=None)
    else:
        entry.update(
            last_fail=now,
            failures=int(max(0, _number(entry.get("failures", 0)))) + 1,
            last_error=_short_error(error),
        )
    url_state[capability] = entry
    state[key] = url_state

    # Prune entries that no longer matter.
    for url in list(state):
        caps = state.get(url)
        if not isinstance(caps, dict):
            state.pop(url, None)
            continue
        for name in list(caps):
            cap_entry = caps.get(name)
            if not isinstance(cap_entry, dict):
                caps.pop(name, None)
                continue
            newest = max(
                _number(cap_entry.get("last_ok", 0)),
                _number(cap_entry.get("last_fail", 0)),
            )
            if newest == 0 or now - newest > _HEALTH_RETENTION:
                caps.pop(name, None)
        if not caps:
            state.pop(url, None)
    _write_health(state)


def _entry_rank(entry: Any, now: float) -> int:
    """Rank one capability entry: 0 worked, 1 unknown/stale, 2 failed."""
    if not isinstance(entry, dict):
        return 1
    failures = _number(entry.get("failures", 0))
    last_fail = _number(entry.get("last_fail", 0))
    last_ok = _number(entry.get("last_ok", 0))
    if failures > 0 and now - last_fail < HEALTH_TTL:
        return 2
    if last_ok > 0 and now - last_ok < HEALTH_TTL * 4:
        return 0
    return 1


def health_rank(
    instance: str,
    capability: Optional[Any] = None,
    state: Optional[Dict[str, Any]] = None,
) -> int:
    """Rank an instance's health: 0 worked, 1 unknown/stale, 2 failed.

    ``capability`` may be a single capability string, an iterable of strings or
    ``None`` to aggregate across every stored capability. Aggregation is
    pessimistic: any requested capability that recently failed yields 2, else
    any recently working capability yields 0, else 1.
    """
    try:
        key = _checked_instance(instance)
    except ValueError:
        return 1
    payload = _read_health() if state is None else _normalise_health(state)
    url_state = payload.get(key)
    if not isinstance(url_state, dict) or not url_state:
        return 1
    names = _capability_list(capability)
    now = time.time()
    if names is None:
        ranks = [
            _entry_rank(entry, now)
            for entry in url_state.values()
            if isinstance(entry, dict)
        ]
    else:
        ranks = [_entry_rank(url_state.get(name), now) for name in names]
    if not ranks:
        return 1
    if 2 in ranks:
        return 2
    if 0 in ranks:
        return 0
    return 1


def _health_rank(instance: str, state: Dict[str, Any]) -> int:
    """Backwards-compatible private alias for aggregate health ranking."""
    return health_rank(instance, None, state=state)


# -- discovery -------------------------------------------------------------


def _http_get(url: str, timeout: float = 8.0) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        body: bytes = response.read()
        return body.decode(charset, errors="replace")


def _read_cache() -> List[Dict[str, Any]]:
    path = cache_file()
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return []
    if not isinstance(payload, dict):
        return []
    if time.time() - _number(payload.get("fetched_at", 0)) > DISCOVERY_TTL:
        return []
    hosts = payload.get("hosts")
    return hosts if isinstance(hosts, list) else []


def _write_cache(hosts: List[Dict[str, Any]]) -> None:
    try:
        _atomic_write_text(
            cache_file(),
            json.dumps({"fetched_at": time.time(), "hosts": hosts}, indent=2),
        )
    except OSError:
        pass


def _hostname(instance: str) -> str:
    return normalize_instance(instance).split("://", 1)[1].split(":", 1)[0]


def fetch_status(timeout: float = 8.0) -> List[Dict[str, Any]]:
    """Return the merged instance list from every tracker, or ``[]`` if none answer.

    ``timeout`` bounds the whole discovery pass across all trackers, not each
    tracker separately, so a slow or hanging tracker cannot delay a search.
    """
    merged: List[Dict[str, Any]] = []
    seen: set[str] = set()
    try:
        budget = max(0.05, float(timeout))
    except (TypeError, ValueError):
        budget = 8.0
    deadline = time.monotonic() + budget
    for url in STATUS_URLS:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        per_tracker = min(remaining, 4.0)
        try:
            payload = json.loads(_http_get(url, timeout=per_tracker))
        except Exception:
            continue
        hosts = payload.get("hosts") if isinstance(payload, dict) else None
        if not isinstance(hosts, list):
            continue
        for host in hosts:
            if not isinstance(host, dict):
                continue
            value = host.get("url")
            if not value:
                continue
            try:
                key = normalize_instance(value)
            except ValueError:
                continue
            if key in seen:
                continue
            seen.add(key)
            merged.append(host)
    return merged


def _env_instances() -> List[str]:
    """Normalised instances from ``NITTER_INSTANCES``, in user order."""
    raw = os.environ.get("NITTER_INSTANCES") or ""
    ordered: List[str] = []
    for part in raw.split(","):
        candidate = part.strip()
        if not candidate:
            continue
        try:
            normalized = _checked_instance(candidate)
        except (ValueError, TypeError):
            continue
        if normalized not in ordered:
            ordered.append(normalized)
    return ordered


def _make_seed_record(url: str) -> Dict[str, Any]:
    return {
        "url": url,
        "healthy": None,
        "rss": None,
        "bad": False,
        "points": 0,
        "version": "",
    }


def discover(
    force: bool = False,
    timeout: float = 8.0,
    include_unknown: bool = False,
    capabilities: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """Return instance records, healthiest first.

    Each record is ``{"url", "healthy", "rss", "bad", "points", "version",
    "health"}``. Unhealthy status-aggregator instances are dropped unless
    ``include_unknown`` is set. Instances pinned through ``NITTER_INSTANCES``
    are prepended in user order, even when status discovery succeeds.
    """
    hosts = [] if force else _read_cache()
    if not hosts:
        hosts = fetch_status(timeout=timeout)
        if hosts:
            _write_cache(hosts)

    records: List[Dict[str, Any]] = []
    seen: set[str] = set()

    env_urls = _env_instances()
    env_positions: Dict[str, int] = {}
    for position, url in enumerate(env_urls):
        env_positions[url] = position
        seen.add(url)
        records.append(_make_seed_record(url))

    for host in hosts:
        if not isinstance(host, dict):
            continue
        host_url = host.get("url")
        if not host_url:
            continue
        try:
            normalized = _checked_instance(host_url)
        except (ValueError, TypeError):
            continue
        if _hostname(normalized) in KNOWN_DEAD or normalized in seen:
            continue
        seen.add(normalized)
        healthy = bool(host.get("healthy"))
        bad = bool(host.get("is_bad_host"))
        if bad:
            continue
        if not healthy and not include_unknown:
            continue
        records.append(
            {
                "url": normalized,
                "healthy": healthy,
                "rss": bool(host.get("rss")),
                "bad": bad,
                "points": int(_number(host.get("points") or 0)),
                "version": host.get("version") or "",
            }
        )

    seed_order: List[str] = []
    for seed in SEED_INSTANCES:
        try:
            normalized = _checked_instance(seed)
        except (ValueError, TypeError):
            continue
        if _hostname(normalized) in KNOWN_DEAD or normalized in seed_order:
            continue
        seed_order.append(normalized)
    seed_positions = {url: position for position, url in enumerate(seed_order)}
    for normalized in seed_order:
        if normalized in seen:
            continue
        seen.add(normalized)
        records.append(_make_seed_record(normalized))

    health = _read_health()
    cap_value = capabilities if capabilities is not None else None
    for record in records:
        record["health"] = health_rank(record["url"], cap_value, state=health)

    def sort_key(record: Dict[str, Any]) -> Tuple[Any, ...]:
        url = record["url"]
        env_index = env_positions.get(url)
        if env_index is not None:
            # Explicitly pinned instances stay at the front regardless of
            # status-aggregator points or stale health.
            return (
                record["bad"],
                -1,
                env_index,
                record["health"],
                not record["healthy"],
                -record["points"],
            )
        seed_index = seed_positions.get(url)
        if seed_index is not None:
            # Local seeds are verified known-good and sit ahead of unprobed
            # aggregator hosts when capability health is equal.
            return (
                record["bad"],
                record["health"],
                0,
                seed_index,
                not record["healthy"],
                -record["points"],
            )
        return (
            record["bad"],
            record["health"],
            1,
            not record["healthy"],
            -record["points"],
            0,
        )

    records.sort(key=sort_key)
    return records


def candidates(
    override: Optional[Iterable[str]] = None,
    limit: int = 5,
    force: bool = False,
    timeout: float = 8.0,
    capabilities: Optional[Any] = None,
) -> List[str]:
    """Return instance URLs to try, in order.

    Explicit ``override`` entries win over everything and are deduplicated in
    order. Otherwise ``NITTER_INSTANCES`` entries lead, followed by discovered
    and seed instances ranked by status points and capability health. When the
    first page of candidates has failed recently for every requested
    capability, discovery is refreshed once (bounded) and re-ranked.
    """
    if override:
        ordered: List[str] = []
        for value in override:
            normalized = normalize_instance(value)
            if normalized not in ordered:
                ordered.append(normalized)
        return ordered

    try:
        page_limit = max(0, int(limit))
    except (TypeError, ValueError):
        page_limit = 5
    try:
        budget = max(0.05, float(timeout))
    except (TypeError, ValueError):
        budget = 8.0
    started = time.monotonic()

    records = discover(
        force=force, timeout=budget, capabilities=capabilities
    )
    if not force:
        chosen = records[:page_limit]
        state = _read_health()
        if chosen and all(
            health_rank(record["url"], capabilities, state=state) == 2
            for record in chosen
        ):
            # Cached/status list may be stale; refresh discovery once, bounded
            # by whatever remains of the caller's discovery budget.
            remaining = budget - (time.monotonic() - started)
            if remaining > 0.05:
                records = discover(
                    force=True,
                    timeout=min(remaining, 8.0),
                    capabilities=capabilities,
                )
    return [record["url"] for record in records][:page_limit]


# -- probing ---------------------------------------------------------------


def probe(instance: str, timeout: float = 8.0) -> Dict[str, Any]:
    """Check one instance with a timeline RSS probe and a search RSS probe.

    Existing fields describe the timeline feed. ``search_ok`` and
    ``search_detail`` describe ``/search/rss?f=tweets&q=NASA``. Combined
    latency covers both requests. HTTP and network failures are reported in
    the result instead of raised.
    """
    base = normalize_instance(instance)
    started = time.monotonic()
    result: Dict[str, Any] = {
        "url": base,
        "ok": False,
        "challenge": False,
        "rss": False,
        "latency_ms": None,
        "detail": "",
        "search_ok": False,
        "search_detail": "",
    }

    timeline_body: Optional[str] = None
    timeline_state: Optional[str] = None
    try:
        timeline_body = _http_get(f"{base}/NASA/rss", timeout=timeout)
    except urllib.error.HTTPError as exc:
        result["detail"] = f"HTTP {exc.code}"
    except (urllib.error.URLError, OSError) as exc:
        result["detail"] = str(getattr(exc, "reason", exc))[:160]
    except Exception as exc:  # keep probing callers alive on odd failures
        result["detail"] = str(exc)[:160]
    else:
        timeline_state = classify_page(timeline_body)
        has_items = "<item>" in timeline_body
        result["challenge"] = timeline_state == "challenge"
        result["rss"] = has_items
        result["ok"] = has_items
        result["detail"] = timeline_state if timeline_state != "ok" else ""

    # Skip the second request when the timeline probe already timed out or hit
    # a challenge; otherwise run the lightweight search RSS canary.
    if timeline_body is not None and timeline_state != "challenge":
        try:
            search_body = _http_get(
                f"{base}/search/rss?f=tweets&q=NASA", timeout=timeout
            )
        except urllib.error.HTTPError as exc:
            result["search_detail"] = f"HTTP {exc.code}"
        except (urllib.error.URLError, OSError) as exc:
            result["search_detail"] = str(getattr(exc, "reason", exc))[:160]
        except Exception as exc:
            result["search_detail"] = str(exc)[:160]
        else:
            search_state = classify_page(search_body)
            search_items = "<item>" in search_body
            result["search_ok"] = bool(search_items)
            if search_state == "challenge":
                result["challenge"] = True
            result["search_detail"] = search_state if search_state != "ok" else ""

    result["latency_ms"] = int((time.monotonic() - started) * 1000)
    return result


def check_all(
    instances: Optional[Iterable[str]] = None, limit: int = 8
) -> List[Dict[str, Any]]:
    """Probe several instances and return their status, healthy first."""
    targets = list(instances) if instances else candidates(limit=limit)
    results = [probe(target) for target in targets]
    results.sort(key=lambda item: (not item["ok"], item["latency_ms"] or 10**6))
    return results
