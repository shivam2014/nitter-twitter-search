"""Orchestration: one search call, several instances, cheapest path first."""

from __future__ import annotations

import time
from urllib.parse import urlparse
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from . import instances as instances_mod
from .parse import (
    classify_page,
    detect_private,
    parse_html_cursor,
    parse_html_timeline,
    parse_rss_feed,
)
from .query import extract_search_operators, matches_query, split_username_query
from .transport import (
    BrowserSession,
    ChallengeBlocked,
    TransportError,
    get_default_session,
    http_get,
    shutdown_default_session,
)
from .urls import (
    USERNAME_RE,
    ValidationError,
    build_profile_url,
    build_search_url,
    normalize_date,
    normalize_instance,
    normalize_sort,
    normalize_username,
    with_original_images,
)

MAX_PAGES = 5
DEFAULT_TIMEOUT = 25.0
RSS_TIMEOUT = 4.0
BROWSER_ATTEMPT_TIMEOUT = 8.0
BROWSER_STATS_TIMEOUT = 15.0
DISCOVERY_BUDGET = 2.0


class NoResults(TransportError):
    """The instance answered definitively: nothing matches the request."""


@dataclass
class SearchRequest:
    """Everything needed to run one search."""

    user: Optional[str] = None
    query: Optional[str] = None
    sort: str = "latest"
    since: Optional[str] = None
    until: Optional[str] = None
    limit: int = 20
    filters: List[str] = field(default_factory=list)
    min_faves: Optional[int] = None
    min_retweets: Optional[int] = None
    min_replies: Optional[int] = None
    instances: Optional[List[str]] = None
    with_stats: bool = False
    allow_browser: bool = True
    include_replies: bool = True
    timeout: float = DEFAULT_TIMEOUT
    browser: Optional[BrowserSession] = None
    original_images: bool = False
    resolved_user: Optional[str] = None
    server_query: Optional[str] = None
    local_query: Optional[str] = None
    record_health: bool = True

    def validate(self) -> "SearchRequest":
        self.user = normalize_username(self.user)
        raw_query = (self.query or "").strip() or None
        operators: Dict[str, str] = {}
        if raw_query:
            raw_query, operators = extract_search_operators(
                raw_query, extract_from=self.user is None
            )
        if self.user is None and operators.get("from"):
            self.user = normalize_username(operators["from"])
        self.query = raw_query
        self.sort = normalize_sort(self.sort)
        if not self.user and not self.query:
            raise ValidationError("Provide a username, a query, or both")
        if self.since is None and operators.get("since"):
            self.since = operators["since"]
        if self.until is None and operators.get("until"):
            self.until = operators["until"]
        self.since = normalize_date(self.since, "since")
        self.until = normalize_date(self.until, "until")
        if self.since and self.until and self.since > self.until:
            raise ValidationError(f"since ({self.since}) is after until ({self.until})")
        if self.limit is None:
            self.limit = 20
        self.limit = max(0, int(self.limit))
        try:
            self.timeout = float(self.timeout)
        except (TypeError, ValueError):
            self.timeout = DEFAULT_TIMEOUT
        self.timeout = max(0.05, min(self.timeout, 300.0))
        return self


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _envelope(request: SearchRequest, **extra: Any) -> Dict[str, Any]:
    metadata: Dict[str, Any] = {
        "user": request.user,
        "query": request.query,
        "sort": request.sort,
        "since": request.since,
        "until": request.until,
        "limit": request.limit,
        "private_profile": False,
        "timestamp": _now(),
        "mirror_used": None,
        "method": None,
        "total": 0,
        "error": None,
        "instances_tried": [],
    }
    metadata.update(extra)
    return {"search_metadata": metadata, "tweets": []}


def _dedupe(tweets: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen: set[str] = set()
    unique: List[Dict[str, Any]] = []
    for tweet in tweets:
        key = tweet.get("id") or tweet.get("url") or tweet.get("text", "")[:80]
        if key in seen:
            continue
        seen.add(key)
        unique.append(tweet)
    return unique


def _matches_query(tweet: Any, query: Optional[str]) -> bool:
    """Backwards-compatible wrapper around :func:`nitter_search.query.matches_query`."""
    if not query:
        return True
    raw = tweet.get("text") if isinstance(tweet, dict) else tweet
    return matches_query(str(raw or ""), query)


def _sort_newest_first(tweets: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Order by ISO timestamp, newest first; undated tweets sink to the end."""
    return sorted(tweets, key=lambda tweet: tweet.get("date") or "", reverse=True)


def _uses_profile(request: SearchRequest) -> bool:
    """True when the request is a plain user timeline with no search filters."""
    return bool(
        request.user
        and not request.query
        and not request.since
        and not request.until
        and not request.filters
        and request.min_faves is None
        and request.min_retweets is None
        and request.min_replies is None
    )


def _url_for(
    request: SearchRequest, instance: str, rss: bool, cursor: Optional[str] = None
) -> str:
    if _uses_profile(request):
        return build_profile_url(instance, request.user, rss=rss, cursor=cursor)
    return build_search_url(
        instance,
        user=request.user,
        query=request.server_query if request.server_query is not None else request.query,
        since=request.since,
        until=request.until,
        filters=request.filters,
        min_faves=request.min_faves,
        min_retweets=request.min_retweets,
        min_replies=request.min_replies,
        cursor=cursor,
        rss=rss,
        sort=request.sort,
    )


@dataclass
class Outcome:
    """Result of one transport attempt against one instance."""

    method: str
    status: str
    tweets: List[Dict[str, Any]] = field(default_factory=list)
    error: Optional[str] = None
    elapsed_ms: int = 0


def _capability(request: SearchRequest, method: str) -> str:
    transport = "html" if method == "browser" else "rss"
    if _uses_profile(request):
        return f"timeline_{transport}"
    if request.sort == "top":
        return f"search_top_{transport}"
    return f"search_{transport}"


def _classify_error(exc: BaseException) -> str:
    text = str(exc).lower()
    if isinstance(exc, ChallengeBlocked) or "challenge" in text or "http 403" in text or "http 429" in text:
        return "challenge"
    if "timeout" in text or "timed out" in text:
        return "timeout"
    if "rate" in text:
        return "ratelimited"
    if "disabled" in text:
        return "disabled"
    return "error"


def _state_outcome(request: SearchRequest, method: str, state: str, detail: str = "") -> Outcome:
    if state == "ok":
        return Outcome(method=method, status="ok")
    if state == "empty":
        return Outcome(method=method, status="empty")
    messages = {
        "challenge": "Instance is challenge-gated",
        "ratelimited": "Instance is rate limited",
        "disabled": "Search is disabled on this instance",
        "missing": "Account not found on this instance",
        "protected": "Account is protected",
    }
    if state in messages:
        return Outcome(
            method=method,
            status=state,
            error=detail or messages[state],
        )
    return Outcome(method=method, status="error", error=detail or state or "unknown page state")


def _local_query(request: SearchRequest) -> Optional[str]:
    if request.resolved_user is not None:
        return request.local_query
    return request.query


def _tweet_belongs_to(tweet: Dict[str, Any], handle: str) -> bool:
    """True when the tweet is authored by (or retweeted by) ``handle``."""
    target = str(handle or "").strip().lstrip("@").lower()
    if not target:
        return True
    author = str(tweet.get("author") or "").strip().lstrip("@").lower()
    if author == target:
        return True
    retweeted_by = str(tweet.get("retweeted_by") or "").strip().lstrip("@").lower()
    if retweeted_by == target:
        return True
    url = str(tweet.get("url") or "")
    try:
        parts = [part for part in urlparse(url).path.split("/") if part]
    except Exception:
        return False
    if len(parts) >= 3 and parts[1].lower() == "status":
        return parts[0].lstrip("@").lower() == target
    return False


def _filter_tweets(request: SearchRequest, tweets: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if request.resolved_user is not None:
        tweets = [
            tweet
            for tweet in tweets
            if _tweet_belongs_to(tweet, request.resolved_user)
        ]
    query = _local_query(request)
    if not query:
        return tweets
    return [tweet for tweet in tweets if matches_query(str(tweet.get("text") or ""), query)]


def _filter_dates(request: SearchRequest, tweets: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Apply date bounds locally when the instance returns ISO timestamps."""
    if not request.since and not request.until:
        return tweets
    since = f"{request.since}T00:00:00Z" if request.since else None
    until = f"{request.until}T23:59:59.999999Z" if request.until else None
    kept: List[Dict[str, Any]] = []
    for tweet in tweets:
        stamp = tweet.get("date")
        if not stamp:
            kept.append(tweet)
            continue
        if since and stamp < since:
            continue
        if until and stamp > until:
            continue
        kept.append(tweet)
    return kept


def _verify_tweets(request: SearchRequest, tweets: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return _filter_dates(request, _filter_tweets(request, tweets))


def _fetch_rss(request: SearchRequest, instance: str, budget: float) -> Outcome:
    started = time.monotonic()
    try:
        payload = http_get(_url_for(request, instance, rss=True), timeout=budget)
        state = classify_page(payload)
        if state != "ok":
            outcome = _state_outcome(request, "rss", state)
            outcome.elapsed_ms = int((time.monotonic() - started) * 1000)
            return outcome

        tweets = parse_rss_feed(payload, instance)
        if not tweets and ".timeline-item" in payload:
            # A few mirrors serve rendered HTML for /rss URLs; parse it instead
            # of throwing away a valid response.
            tweets = parse_html_timeline(payload, instance, include_replies=request.include_replies)
        tweets = _verify_tweets(request, tweets)
        outcome = Outcome("rss", "ok" if tweets else "empty", tweets=tweets)
        outcome.elapsed_ms = int((time.monotonic() - started) * 1000)
        return outcome
    except Exception as exc:  # noqa: BLE001 - one bad mirror must not abort the search
        status = _classify_error(exc)
        detail = str(exc) or type(exc).__name__
        return Outcome(
            "rss",
            status,
            error=detail,
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )


def _fetch_browser(
    request: SearchRequest,
    instance: str,
    session: BrowserSession,
    deadline: float,
) -> Outcome:
    started = time.monotonic()
    collected: List[Dict[str, Any]] = []
    cursor: Optional[str] = None
    last_status = "empty"
    last_error: Optional[str] = None
    saw_page = False

    for page_number in range(MAX_PAGES):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            last_status = "timeout"
            last_error = last_error or "Request deadline exceeded"
            break
        budget = min(
            remaining,
            BROWSER_STATS_TIMEOUT if request.with_stats else BROWSER_ATTEMPT_TIMEOUT,
        )
        try:
            url = _url_for(request, instance, rss=False, cursor=cursor)
        except Exception as exc:  # noqa: BLE001 - mapped into an outcome
            return Outcome(
                "browser",
                _classify_error(exc),
                error=str(exc) or type(exc).__name__,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
        try:
            payload = session.fetch(url, timeout=budget)
        except Exception as exc:  # noqa: BLE001 - mapped into an outcome
            status = _classify_error(exc)
            if collected:
                # Keep the partial page set rather than discarding work.
                return Outcome(
                    "browser",
                    "ok",
                    tweets=collected,
                    error=f"partial: {status}: {exc}",
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                )
            return Outcome(
                "browser",
                status,
                error=str(exc),
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
        saw_page = True
        try:
            state = classify_page(payload)
        except Exception as exc:  # noqa: BLE001 - one bad mirror must not abort the search
            detail = f"Parse error: {type(exc).__name__}: {exc}"
            if collected:
                return Outcome(
                    "browser",
                    "ok",
                    tweets=collected,
                    error=f"partial: {detail}",
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                )
            return Outcome(
                "browser",
                "error",
                error=detail,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
        if state != "ok":
            if state == "empty":
                last_status = "empty"
                if page_number == 0:
                    break
                break
            if state in {"missing", "protected"} and page_number == 0:
                return Outcome(
                    "browser",
                    state,
                    error=f"Instance reported {state}",
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                )
            if collected:
                return Outcome(
                    "browser",
                    "ok",
                    tweets=collected,
                    error=f"partial: {state}",
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                )
            return Outcome(
                "browser",
                state,
                error=f"Instance reported {state}",
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )

        try:
            page_tweets = parse_html_timeline(
                payload, instance, include_replies=request.include_replies
            )
            if not page_tweets and ".timeline-item" in payload:
                return Outcome(
                    "browser",
                    "error",
                    error="Parser found no tweets in timeline markup",
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                )
            page_tweets = _verify_tweets(request, page_tweets)
        except Exception as exc:  # noqa: BLE001 - one bad mirror must not abort the search
            detail = f"Parse error: {type(exc).__name__}: {exc}"
            if collected:
                return Outcome(
                    "browser",
                    "ok",
                    tweets=collected,
                    error=f"partial: {detail}",
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                )
            return Outcome(
                "browser",
                "error",
                error=detail,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
        if page_tweets:
            collected.extend(page_tweets)
            last_status = "ok"
        else:
            last_status = "empty"
        if len(collected) >= request.limit or not page_tweets:
            break
        cursor = parse_html_cursor(payload)
        if not cursor:
            break

    elapsed = int((time.monotonic() - started) * 1000)
    if collected:
        return Outcome("browser", "ok", tweets=collected, elapsed_ms=elapsed)
    if not saw_page and last_status == "empty":
        last_status = "timeout"
        last_error = last_error or "Request deadline exceeded"
    return Outcome(
        "browser",
        last_status,
        error=last_error if last_status not in {"ok", "empty"} else None,
        elapsed_ms=elapsed,
    )


def _record_health(instance: str, request: SearchRequest, outcome: Outcome) -> None:
    if not request.record_health:
        return
    healthy = outcome.status in {"ok", "empty"}
    error = None if healthy else (outcome.error or outcome.status)
    try:
        instances_mod.record_result(
            instance,
            healthy,
            capability=_capability(request, outcome.method),
            error=error,
        )
    except TypeError:
        # Backwards compatibility with older monkeypatched/third-party recorders.
        instances_mod.record_result(instance, healthy)
    except Exception:
        pass


def _new_record(instance: str) -> Dict[str, Any]:
    return {
        "url": instance,
        "ok": False,
        "method": None,
        "status": None,
        "error": None,
        "elapsed_ms": 0,
        "tweets": 0,
    }


def _merge_record(record: Dict[str, Any], outcome: Outcome) -> None:
    record["elapsed_ms"] = int(record.get("elapsed_ms") or 0) + int(outcome.elapsed_ms or 0)
    if outcome.tweets:
        record.update(
            ok=True,
            method=outcome.method,
            status="ok",
            error=outcome.error,
            tweets=len(outcome.tweets),
        )
        return
    previous_error = record.get("error")
    if outcome.status == "empty":
        record.update(ok=True, method=outcome.method, status="empty", tweets=0)
        if previous_error and previous_error != "empty":
            record["error"] = previous_error
        else:
            record["error"] = None
        return
    detail = outcome.error or outcome.status
    if previous_error and previous_error != detail:
        detail = f"{previous_error}; {outcome.method}: {detail}"
    record.update(ok=False, method=outcome.method, status=outcome.status, error=detail, tweets=0)


def _terminal_status(request: SearchRequest, status: str) -> bool:
    if status not in {"missing", "protected"}:
        return False
    return bool(request.user)


def _username_query_hint(request: SearchRequest) -> Optional[str]:
    """Explain the common mistake of searching a bare handle as tweet text."""
    if request.user or not request.query:
        return None
    text = request.query.strip()
    if not text or any(character.isspace() for character in text):
        return None
    handle = text.lstrip("@")
    if not USERNAME_RE.match(handle):
        return None
    return (
        "Nitter keyword search matches tweet text, not usernames; "
        f"pass user='{handle}' or query='from:{handle}' to search that account."
    )


def _empty_error(request: SearchRequest, base: str) -> str:
    hint = _username_query_hint(request)
    return f"{base} {hint}" if hint else base


def _fallback_targets(
    override: Optional[List[str]], limit: int = 5
) -> List[str]:
    """Resolve explicit overrides or local seeds when discovery itself fails."""
    values = list(override) if override else list(getattr(instances_mod, "SEED_INSTANCES", ()))
    targets: List[str] = []
    for value in values:
        try:
            normalized = normalize_instance(value)
        except Exception:
            continue
        if normalized not in targets:
            targets.append(normalized)
        if len(targets) >= limit:
            break
    return targets


def _compose_metadata(
    request: SearchRequest,
    envelope: Dict[str, Any],
    records: List[Dict[str, Any]],
    tweets: List[Dict[str, Any]],
    winner: Optional[Dict[str, Any]],
    *,
    partial: bool = False,
) -> Dict[str, Any]:
    metadata = envelope["search_metadata"]
    metadata["instances_tried"] = records
    if tweets:
        metadata.update(
            mirror_used=winner.get("url") if winner else None,
            method=winner.get("method") if winner else None,
            total=len(tweets),
            status="ok",
            partial=bool(partial),
            error=None,
        )
        if request.original_images:
            tweets = [with_original_images(tweet) for tweet in tweets]
        envelope["tweets"] = tweets
        return envelope

    statuses = [record.get("status") for record in records]
    if records and all(record.get("ok") and record.get("status") == "empty" for record in records):
        metadata.update(
            status="empty",
            error=_empty_error(request, "No tweets found for that request."),
        )
    elif any(status in {"missing", "protected"} for status in statuses) and request.user:
        metadata.update(
            status="not_found",
            error=(
                "The account returned no results. Check the username, the query, "
                "or widen the date range."
            ),
        )
    elif any(status == "timeout" for status in statuses) or any(
        record.get("status") == "empty" for record in records
    ):
        metadata.update(
            status="empty",
            error=_empty_error(
                request,
                "No tweets found for that request, or the remaining mirrors timed out.",
            ),
        )
    else:
        metadata.update(
            status="error",
            error=(
                "Every instance failed; see instances_tried for the reason each "
                "mirror was dropped."
            ),
        )
    return envelope


def _handle_query_fallback(
    request: SearchRequest, deadline: float
) -> Optional[Dict[str, Any]]:
    """Retry an empty keyword query as a handle-scoped Nitter search.

    Normal keyword search always runs first and its results win.  Only when it
    returns nothing do we try interpreting a leading handle as ``from:handle``
    on Nitter's search endpoint, filtering any remaining terms locally.
    """
    if request.user or request.resolved_user or not request.query:
        return None
    split = split_username_query(request.query)
    if split is None:
        return None
    handle, remaining = split
    remaining_time = deadline - time.monotonic()
    if remaining_time <= 0.05:
        return None
    fallback_request = replace(
        request,
        resolved_user=handle,
        server_query=f"from:{handle}",
        local_query=remaining,
        timeout=max(0.05, remaining_time),
        record_health=False,
    )
    result = search(fallback_request)
    if not result["tweets"]:
        return None
    metadata = result["search_metadata"]
    metadata["query"] = request.query
    metadata["user"] = request.user
    metadata["sort"] = request.sort
    metadata["since"] = request.since
    metadata["until"] = request.until
    metadata["limit"] = request.limit
    metadata["resolved_user"] = handle
    return result


def search(request: SearchRequest) -> Dict[str, Any]:
    """Run a search, falling back across instances until one answers."""
    try:
        request.validate()
    except ValidationError as exc:
        return _envelope(request, error=str(exc), status="error")

    if request.limit == 0:
        return _envelope(request, method="skipped", status="ok")

    envelope = _envelope(request)
    metadata = envelope["search_metadata"]
    deadline = time.monotonic() + request.timeout
    try:
        if request.query and request.sort == "top":
            wanted_capabilities = ["search_top_rss", "search_top_html"]
        elif request.query:
            wanted_capabilities = ["search_rss", "search_html"]
        else:
            wanted_capabilities = ["timeline_rss", "timeline_html"]
        discovery_timeout = min(
            DISCOVERY_BUDGET, max(0.05, deadline - time.monotonic())
        )
        targets = instances_mod.candidates(
            request.instances,
            limit=5,
            capabilities=wanted_capabilities,
            timeout=discovery_timeout,
        )
    except ValidationError as exc:
        metadata["error"] = str(exc)
        metadata["status"] = "error"
        return envelope
    except Exception as exc:  # noqa: BLE001 - discovery failure must not crash the call
        targets = _fallback_targets(request.instances)
        if not targets:
            metadata["error"] = (
                f"Could not resolve Nitter instances: {type(exc).__name__}: {exc}"
            )
            metadata["status"] = "error"
            return envelope

    records: List[Dict[str, Any]] = []
    by_url: Dict[str, Dict[str, Any]] = {}

    def record_for(instance: str) -> Dict[str, Any]:
        if instance in by_url:
            return by_url[instance]
        record = _new_record(instance)
        by_url[instance] = record
        return record

    collected: List[Dict[str, Any]] = []
    winner: Optional[Dict[str, Any]] = None
    partial = False
    definitive: Optional[str] = None
    deadline_hit = False

    session = request.browser
    owns_session = session is None
    browser_first = request.with_stats or (
        not request.query and request.limit > 20
    )

    try:
        if session is None:
            session = get_default_session()
        if browser_first:
            # Stats or multi-page timelines require rendered pages; try the
            # browser first but still degrade to RSS per mirror if it fails.
            for instance in targets:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    deadline_hit = True
                    break
                record = record_for(instance)
                outcome = _fetch_browser(request, instance, session, deadline)
                _merge_record(record, outcome)
                _record_health(instance, request, outcome)
                if outcome.tweets:
                    collected = list(outcome.tweets)
                    winner = dict(record)
                    break
                if _terminal_status(request, outcome.status):
                    definitive = outcome.status
                    break
                if request.allow_browser and request.limit <= 20:
                    remaining = deadline - time.monotonic()
                    if remaining > 0:
                        rss_outcome = _fetch_rss(
                            request, instance, min(RSS_TIMEOUT, remaining)
                        )
                        _merge_record(record, rss_outcome)
                        _record_health(instance, request, rss_outcome)
                        if rss_outcome.tweets:
                            collected = list(rss_outcome.tweets)
                            winner = dict(record)
                            break
                        if _terminal_status(request, rss_outcome.status):
                            definitive = rss_outcome.status
                            break
        else:
            # Phase 1: sweep RSS across candidates. It is plain HTTP and fast,
            # and works for both timelines and keyword searches on Nitter forks.
            browser_queue: List[str] = []
            for instance in targets:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    deadline_hit = True
                    break
                record = record_for(instance)
                outcome = _fetch_rss(request, instance, min(RSS_TIMEOUT, remaining))
                _merge_record(record, outcome)
                _record_health(instance, request, outcome)
                if outcome.tweets:
                    if request.limit <= 20 or len(outcome.tweets) >= request.limit:
                        collected = list(outcome.tweets)
                        winner = dict(record)
                        break
                    # RSS is capped at one page. Keep what we have and try a
                    # paginated browser pass for the remainder if time allows.
                    collected = list(outcome.tweets)
                    winner = dict(record)
                    partial = True
                    browser_queue.insert(0, instance)
                    continue
                if _terminal_status(request, outcome.status):
                    definitive = outcome.status
                    break
                if outcome.status in {"challenge", "timeout", "error"} or (
                    request.query and outcome.status in {"empty", "unsupported"}
                ):
                    browser_queue.append(instance)

            # Phase 2: browser fallback only for mirrors that need it, bounded
            # by the same overall deadline.
            if (not collected or partial) and request.allow_browser:
                for instance in browser_queue:
                    if time.monotonic() >= deadline:
                        deadline_hit = True
                        break
                    record = record_for(instance)
                    outcome = _fetch_browser(request, instance, session, deadline)
                    _merge_record(record, outcome)
                    _record_health(instance, request, outcome)
                    if outcome.tweets:
                        collected = list(outcome.tweets)
                        winner = dict(record)
                        partial = False
                        break
                    if _terminal_status(request, outcome.status):
                        definitive = outcome.status
                        break
                    if outcome.status == "timeout" or time.monotonic() >= deadline:
                        deadline_hit = True
                        break
    except Exception as exc:  # noqa: BLE001 - keep the MCP server alive and report why
        metadata["error"] = f"Search failed: {type(exc).__name__}: {exc}"
        metadata["status"] = "error"
        metadata["instances_tried"] = [
            record for record in by_url.values() if record.get("status") is not None
        ]
        return envelope
    finally:
        if owns_session:
            # A CLI call owns its browser; the MCP server keeps its own alive.
            shutdown_default_session()

    # Records are only exposed for instances we actually attempted.
    attempted = [record for record in by_url.values() if record.get("status") is not None]
    # Keep the order in which candidates were targeted.
    attempted.sort(key=lambda item: targets.index(item["url"]) if item["url"] in targets else 10**6)

    if collected:
        tweets = _dedupe(collected)
        if not (request.query and request.sort == "top"):
            tweets = _sort_newest_first(tweets)
        tweets = tweets[: request.limit]
        if not tweets:
            collected = []
        else:
            if request.resolved_user is not None:
                tweets = [
                    tweet
                    for tweet in tweets
                    if _tweet_belongs_to(tweet, request.resolved_user)
                ]
            local_query = _local_query(request)
            if local_query:
                tweets = [tweet for tweet in tweets if _matches_query(tweet, local_query)]
            return _compose_metadata(
                request,
                envelope,
                attempted,
                tweets,
                winner,
                partial=partial or bool(winner and winner.get("error")),
            )

    if definitive and not attempted:
        metadata.update(
            status="not_found" if definitive in {"missing", "protected"} else "error",
            error=(
                "The account returned no results. Check the username, the query, "
                "or widen the date range."
                if definitive in {"missing", "protected"}
                else definitive
            ),
        )
        return envelope

    if definitive:
        metadata["instances_tried"] = attempted
        metadata.update(
            status="not_found" if definitive in {"missing", "protected"} else "error",
            error=(
                "The account returned no results. Check the username, the query, "
                "or widen the date range."
                if definitive in {"missing", "protected"}
                else definitive
            ),
        )
        return envelope

    fallback = _handle_query_fallback(request, deadline)
    if fallback is not None:
        return fallback

    if deadline_hit and not any(record.get("status") == "empty" for record in attempted):
        metadata["instances_tried"] = attempted
        metadata.update(
            status="timeout",
            error="Request timed out before any mirror answered. See instances_tried for details.",
        )
        return envelope

    return _compose_metadata(request, envelope, attempted, [], None, partial=False)


def scrape(
    username: Optional[str] = None,
    query: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    max_tweets: int = 100,
    mirror: Optional[str] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Backwards-compatible wrapper around :func:`search`."""
    request = SearchRequest(
        user=username,
        query=query,
        since=start_date,
        until=end_date,
        limit=max_tweets,
        instances=[mirror] if mirror else None,
        **kwargs,
    )
    return search(request)


def detect_login_wall(html: str, username: Optional[str] = None) -> bool:
    """Public helper kept for callers that only have a page body."""
    return detect_private(html, username)
