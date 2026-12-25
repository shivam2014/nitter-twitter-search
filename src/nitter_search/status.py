"""Direct lookup of a single tweet from a status URL or numeric id.

Keyword search on public Nitter mirrors is best-effort: a mirror can answer a
status page for a tweet that its search endpoint never returns. This module
fetches ``/<user>/status/<id>`` directly across several public mirrors in
parallel, then falls back to each mirror's RSS timeline and finally to a
bounded browser pass for challenge-gated mirrors.

All network work shares one deadline. Slow or hanging mirrors never block a
working mirror from answering first.
"""

from __future__ import annotations

import queue
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from urllib.parse import unquote, urlparse

from . import instances as instances_mod
from .parse import classify_page, parse_article, parse_html_timeline, parse_rss_feed
from .transport import (
    BrowserSession,
    ChallengeBlocked,
    TransportError,
    http_get,
)

DEFAULT_STATUS_TIMEOUT = 15.0
MAX_CANDIDATES = 8
MAX_HTTP_TIMEOUT = 4.0
HTTP_PHASE_TIMEOUT = 5.0
MAX_RSS_TIMEOUT = 2.5
RSS_PHASE_TIMEOUT = 2.5
MAX_BROWSER_TIMEOUT = 8.0
MAX_BROWSER_CANDIDATES = 2
ERROR_TRUNCATE = 240

_STATUS_STATUS_RE = re.compile(r"/status/(\d+)", re.IGNORECASE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _short_error(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    if len(text) <= ERROR_TRUNCATE:
        return text
    return text[: ERROR_TRUNCATE - 3] + "..."


def _combine_errors(*messages: Any) -> str:
    parts: List[str] = []
    for message in messages:
        if not message:
            continue
        text = str(message).strip()
        if text and text not in parts:
            parts.append(text)
    return "; ".join(parts)


def _clean_user(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip().lstrip("@")
    return text or None


def parse_status_reference(value: str) -> Tuple[Optional[str], Optional[str]]:
    """Extract ``(username, status_id)`` from a status URL or raw numeric id.

    Accepts full ``x.com`` / ``twitter.com`` / Nitter URLs such as
    ``https://x.com/user/status/123?s=19#m`` as well as a bare numeric status
    id (which yields ``(None, id)``). Raises :class:`ValueError` when no status
    id can be extracted.
    """
    if value is None:
        raise ValueError("A status URL or numeric id is required")
    text = str(value).strip()
    if not text:
        raise ValueError("A status URL or numeric id is required")
    if text.isdigit():
        return None, text

    candidate = text
    if candidate.startswith("//"):
        candidate = f"https:{candidate}"
    elif "://" not in candidate:
        candidate = f"https://{candidate}"

    try:
        parsed = urlparse(candidate)
    except ValueError as exc:
        raise ValueError(f"Could not parse status reference: {value!r}") from exc

    segments = [unquote(segment) for segment in parsed.path.split("/") if segment]
    status_index: Optional[int] = None
    status_id: Optional[str] = None
    for index, segment in enumerate(segments):
        if segment.lower() == "status" and index + 1 < len(segments):
            next_segment = segments[index + 1]
            if next_segment.isdigit():
                status_index = index
                status_id = next_segment
                break

    if status_id is None:
        match = _STATUS_STATUS_RE.search(parsed.path or "")
        if match:
            status_id = match.group(1)
        else:
            raise ValueError(f"Could not extract a status id from {value!r}")

    username: Optional[str] = None
    if status_index is not None and status_index > 0:
        previous = segments[status_index - 1].strip().lstrip("@")
        if previous and previous.lower() not in {"i", "web"}:
            username = previous
    return username, status_id


def _candidates(instance: Optional[str]) -> List[str]:
    """Ask ``instances`` for status-page capable mirrors, tolerating old APIs."""
    override = [instance] if instance else None
    try:
        result = instances_mod.candidates(
            override=override,
            limit=MAX_CANDIDATES,
            capabilities=["status_html"],
        )
    except TypeError:
        # Older instances module without capability-aware candidates.
        result = instances_mod.candidates(override=override, limit=MAX_CANDIDATES)
    return list(result or [])


def _record_result(instance: str, ok: bool, error: Optional[str]) -> None:
    """Record health for the status capability, tolerating old APIs."""
    try:
        instances_mod.record_result(
            instance, ok, "status_html", error=_short_error(error)
        )
    except TypeError:
        try:
            instances_mod.record_result(instance, ok)
        except Exception:
            pass
    except Exception:
        pass


def _envelope(
    *,
    status_id: Optional[str],
    user: Optional[str],
    tweet: Optional[Dict[str, Any]] = None,
    mirror_used: Optional[str] = None,
    method: Optional[str] = None,
    error: Optional[str] = None,
    tried: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    return {
        "search_metadata": {
            "id": status_id,
            "user": user,
            "mirror_used": mirror_used,
            "method": method,
            "error": _short_error(error),
            "instances_tried": tried if tried is not None else [],
            "timestamp": _now(),
        },
        "tweet": tweet,
    }


def _pick_tweet(
    body: str, instance: str, status_id: str
) -> Optional[Dict[str, Any]]:
    try:
        tweets = parse_html_timeline(body, instance, status_id=status_id)
    except Exception:
        return None
    return next(iter(tweets), None)


def _remaining(deadline: float) -> float:
    return deadline - time.monotonic()


def _iter_parallel(
    jobs: List[Tuple[str, Callable[[], Dict[str, Any]]]], wait_budget: float
) -> Iterator[Tuple[str, Dict[str, Any], Optional[BaseException]]]:
    """Yield completed job results as they finish, up to ``wait_budget``.

    Workers are daemon threads so one hanging mirror cannot keep the caller or
    the process alive after the overall deadline.
    """
    if not jobs or wait_budget <= 0:
        return
    completed: "queue.Queue[Tuple[str, Dict[str, Any], Optional[BaseException]]]" = queue.Queue()

    def runner(key: str, fn: Callable[[], Dict[str, Any]]) -> None:
        try:
            completed.put((key, fn(), None))
        except BaseException as exc:  # noqa: BLE001 - reported to caller
            completed.put((key, {}, exc))

    for key, fn in jobs:
        threading.Thread(target=runner, args=(key, fn), daemon=True).start()

    pending = {key for key, _ in jobs}
    end = time.monotonic() + max(0.0, wait_budget)
    while pending:
        timeout = end - time.monotonic()
        if timeout <= 0:
            return
        try:
            item = completed.get(timeout=timeout)
        except queue.Empty:
            return
        if item[0] in pending:
            pending.discard(item[0])
            yield item


def _fetch_article(
    url: str, status_id: str, deadline: float, session: Optional[BrowserSession]
) -> Dict[str, str]:
    """Keep the matched status even if its article is slow or unavailable."""
    remaining = _remaining(deadline)
    if remaining <= 0.05:
        return {}
    if session is not None:
        try:
            body = session.fetch(url, timeout=min(MAX_BROWSER_TIMEOUT, remaining))
            return parse_article(body, status_id)
        except Exception:
            return {}

    timeout = min(MAX_HTTP_TIMEOUT, remaining)

    def fetch() -> Dict[str, str]:
        return parse_article(http_get(url, timeout=timeout), status_id)

    for _, result, _ in _iter_parallel([(url, fetch)], timeout):
        return result
    return {}


def _http_probe(
    base: str, page_url: str, status_id: str, timeout: float
) -> Dict[str, Any]:
    started = time.monotonic()
    try:
        body = http_get(page_url, timeout=timeout)
    except ChallengeBlocked as exc:
        return {
            "ok": False,
            "status": "challenge",
            "error": _combine_errors("http challenge", exc),
            "need_browser": True,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }
    except TransportError as exc:
        return {
            "ok": False,
            "status": "error",
            "error": _combine_errors("http", exc),
            "need_browser": False,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "status": "error",
            "error": _combine_errors("http", f"{type(exc).__name__}: {exc}"),
            "need_browser": False,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }

    state = classify_page(body)
    elapsed = int((time.monotonic() - started) * 1000)
    if state == "ok":
        tweet = _pick_tweet(body, base, status_id)
        if tweet is not None:
            return {
                "ok": True,
                "method": "http",
                "status": "ok",
                "error": None,
                "tweet": tweet,
                "need_browser": False,
                "elapsed_ms": elapsed,
            }
        return {
            "ok": False,
            "status": "empty",
            "error": "http: no matching tweet",
            "need_browser": True,
            "elapsed_ms": elapsed,
        }
    if state == "empty":
        return {
            "ok": False,
            "status": "empty",
            "error": "http: empty",
            "need_browser": True,
            "elapsed_ms": elapsed,
        }
    return {
        "ok": False,
        "status": state,
        "error": _combine_errors("http", state),
        "need_browser": state == "challenge",
        "elapsed_ms": elapsed,
    }


def _rss_probe(base: str, user: str, status_id: str, timeout: float) -> Dict[str, Any]:
    started = time.monotonic()
    try:
        body = http_get(f"{base}/{user}/rss", timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "status": "error",
            "error": _combine_errors("rss", str(exc)),
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }
    state = classify_page(body)
    elapsed = int((time.monotonic() - started) * 1000)
    if state != "ok":
        return {
            "ok": False,
            "status": state,
            "error": _combine_errors("rss", state),
            "elapsed_ms": elapsed,
        }
    tweets = parse_rss_feed(body, base)
    for tweet in tweets:
        if str(tweet.get("id") or "") == str(status_id):
            return {
                "ok": True,
                "method": "rss",
                "status": "ok",
                "error": None,
                "tweet": tweet,
                "elapsed_ms": elapsed,
            }
    return {
        "ok": False,
        "status": "empty",
        "error": "rss: no matching tweet",
        "elapsed_ms": elapsed,
    }


def get_tweet(
    url_or_id: str,
    user: Optional[str] = None,
    instance: Optional[str] = None,
    timeout: float = 15.0,
    allow_browser: bool = True,
) -> Dict[str, Any]:
    """Fetch one tweet by status URL or numeric id.

    Returns ``{"search_metadata": {...}, "tweet": {...} or None}``. Network,
    classification and timeout failures are reported in the envelope's
    ``error`` field instead of raised.
    """
    supplied_user = _clean_user(user)
    try:
        parsed_user, status_id = parse_status_reference(url_or_id)
    except ValueError as exc:
        return _envelope(status_id=None, user=supplied_user, error=str(exc))
    except Exception as exc:  # defensive: never raise from tool code
        return _envelope(
            status_id=None,
            user=supplied_user,
            error=f"Invalid status reference: {type(exc).__name__}: {exc}",
        )

    resolved_user = parsed_user or supplied_user
    if not resolved_user:
        return _envelope(
            status_id=status_id,
            user=None,
            error=(
                "A username is required when only a numeric status id is given; "
                "pass user='handle' or use a full status URL."
            ),
        )

    try:
        total_timeout = float(timeout)
    except (TypeError, ValueError):
        total_timeout = DEFAULT_STATUS_TIMEOUT
    if total_timeout != total_timeout:  # NaN
        total_timeout = DEFAULT_STATUS_TIMEOUT
    total_timeout = max(0.0, total_timeout)
    deadline = time.monotonic() + total_timeout

    try:
        targets = _candidates(instance)
    except Exception as exc:
        return _envelope(
            status_id=status_id,
            user=resolved_user,
            error=f"Could not get Nitter instances: {type(exc).__name__}: {exc}",
        )

    if not targets:
        return _envelope(
            status_id=status_id,
            user=resolved_user,
            error="No Nitter instances available to try.",
        )

    if total_timeout <= 0:
        return _envelope(
            status_id=status_id,
            user=resolved_user,
            error=(
                "Timed out (deadline exceeded) before a mirror returned the tweet. "
                "Check instances_tried for reasons."
            ),
            tried=[
                {
                    "url": targets[0],
                    "ok": False,
                    "method": None,
                    "error": "deadline exceeded",
                    "status": "timeout",
                }
            ],
        )

    records: Dict[str, Dict[str, Any]] = {
        base: {
            "url": base,
            "ok": False,
            "method": None,
            "error": None,
            "status": "pending",
        }
        for base in targets
    }
    finalized: set[str] = set()
    browser_candidates: List[str] = []
    rss_candidates: List[str] = []

    def completed_tried() -> List[Dict[str, Any]]:
        return [
            records[base]
            for base in targets
            if base in finalized or records[base].get("status") != "pending"
        ]

    def finalize(
        base: str,
        *,
        ok: bool,
        method: Optional[str],
        error: Optional[str],
        status: str,
        elapsed_ms: Optional[int] = None,
        record_health: bool = True,
    ) -> None:
        record = records[base]
        record["ok"] = ok
        record["method"] = method
        record["error"] = _short_error(error)
        record["status"] = status
        if elapsed_ms is not None:
            record["elapsed_ms"] = elapsed_ms
        if record_health:
            _record_result(base, ok, record["error"])
        finalized.add(base)

    def pending_http(base: str) -> None:
        record = records[base]
        if record.get("status") != "pending":
            return
        record["url"] = base
        record["ok"] = False
        record["method"] = None
        record["status"] = "timeout"
        record["error"] = "deadline exceeded"
        record["elapsed_ms"] = 0
        finalized.add(base)
        _record_result(base, False, record["error"])

    def success_envelope(
        base: str,
        method: str,
        tweet: Dict[str, Any],
    ) -> Dict[str, Any]:
        article = tweet.get("article")
        if article and article.get("url"):
            article.update(_fetch_article(article["url"], tweet["id"], deadline, session))
        return _envelope(
            status_id=status_id,
            user=resolved_user,
            tweet=tweet,
            mirror_used=base,
            method=method,
            error=None,
            tried=completed_tried(),
        )

    session: Any = None
    try:
        # Phase 1: sweep every mirror's status page over plain HTTP in
        # parallel. Fast challenges/errors are recorded without blocking a
        # working mirror later in the list.
        remaining = _remaining(deadline)
        if remaining > 0:
            http_timeout = min(MAX_HTTP_TIMEOUT, remaining)
            jobs: List[Tuple[str, Callable[[], Dict[str, Any]]]] = []
            for base in targets:
                page_url = f"{str(base).rstrip('/')}/{resolved_user}/status/{status_id}"
                jobs.append(
                    (
                        base,
                        lambda b=base, u=page_url, t=http_timeout: _http_probe(
                            b, u, status_id, t
                        ),
                    )
                )
            for base, result, exc in _iter_parallel(
                jobs, min(HTTP_PHASE_TIMEOUT, remaining)
            ):
                if exc is not None:
                    finalize(
                        base,
                        ok=False,
                        method=None,
                        error=_combine_errors("http", f"{type(exc).__name__}: {exc}"),
                        status="error",
                    )
                    continue
                if result.get("ok") and result.get("tweet"):
                    finalize(
                        base,
                        ok=True,
                        method=result.get("method") or "http",
                        error=None,
                        status="ok",
                        elapsed_ms=result.get("elapsed_ms"),
                    )
                    return success_envelope(base, result.get("method") or "http", result["tweet"])
                record = records[base]
                record["status"] = result.get("status") or "error"
                record["error"] = _short_error(result.get("error") or record["status"])
                record["elapsed_ms"] = result.get("elapsed_ms") or 0
                if result.get("need_browser"):
                    record["ok"] = False
                    record["method"] = None
                    browser_candidates.append(base)
                    rss_candidates.append(base)
                else:
                    finalize(
                        base,
                        ok=False,
                        method=None,
                        error=record["error"],
                        status=record["status"],
                        elapsed_ms=record.get("elapsed_ms"),
                    )
            for base in targets:
                pending_http(base)

        # Phase 2: some mirrors block the status page but still serve the
        # user's RSS feed. Check that before paying for a browser.
        remaining = _remaining(deadline)
        if rss_candidates and remaining > 0.05:
            rss_timeout = min(MAX_RSS_TIMEOUT, remaining)
            rss_jobs = [
                (
                    base,
                    lambda b=base, t=rss_timeout: _rss_probe(
                        b, resolved_user, status_id, t
                    ),
                )
                for base in rss_candidates
            ]
            for base, result, exc in _iter_parallel(
                rss_jobs, min(RSS_PHASE_TIMEOUT, remaining)
            ):
                if exc is not None:
                    continue
                if result.get("ok") and result.get("tweet"):
                    finalize(
                        base,
                        ok=True,
                        method=result.get("method") or "rss",
                        error=None,
                        status="ok",
                        elapsed_ms=result.get("elapsed_ms"),
                    )
                    return success_envelope(base, result.get("method") or "rss", result["tweet"])
                # Keep the original status page reason first for diagnostics.
                record = records[base]
                if base not in finalized and result.get("error"):
                    record["error"] = _short_error(
                        _combine_errors(record.get("error"), result.get("error"))
                    )

        # Phase 3: bounded browser pass for challenge-gated pages.
        if browser_candidates and allow_browser:
            for base in browser_candidates[:MAX_BROWSER_CANDIDATES]:
                remaining = _remaining(deadline)
                record = records[base]
                if remaining <= 0.05:
                    finalize(
                        base,
                        ok=False,
                        method=None,
                        error=_combine_errors(record.get("error"), "deadline exceeded"),
                        status="timeout",
                    )
                    continue
                page_url = f"{str(base).rstrip('/')}/{resolved_user}/status/{status_id}"
                started = time.monotonic()
                try:
                    if session is None:
                        session = BrowserSession()
                    rendered = session.fetch(
                        page_url, timeout=min(MAX_BROWSER_TIMEOUT, remaining)
                    )
                except Exception as exc:  # noqa: BLE001
                    finalize(
                        base,
                        ok=False,
                        method=None,
                        error=_combine_errors(
                            record.get("error"),
                            f"browser: {type(exc).__name__}: {exc}",
                        ),
                        status="browser_error",
                        elapsed_ms=int((time.monotonic() - started) * 1000),
                    )
                    continue
                browser_state = classify_page(rendered)
                if browser_state in {
                    "challenge",
                    "ratelimited",
                    "disabled",
                    "missing",
                    "protected",
                }:
                    finalize(
                        base,
                        ok=False,
                        method=None,
                        error=_combine_errors(
                            record.get("error"), f"browser {browser_state}"
                        ),
                        status=browser_state,
                        elapsed_ms=int((time.monotonic() - started) * 1000),
                    )
                    continue
                tweet = _pick_tweet(rendered, base, status_id)
                if tweet is not None:
                    finalize(
                        base,
                        ok=True,
                        method="browser",
                        error=None,
                        status="ok",
                        elapsed_ms=int((time.monotonic() - started) * 1000),
                    )
                    return success_envelope(base, "browser", tweet)
                finalize(
                    base,
                    ok=False,
                    method=None,
                    error=_combine_errors(
                        record.get("error"), "browser: no matching tweet"
                    ),
                    status=browser_state if browser_state != "ok" else "empty",
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                )
        elif browser_candidates and not allow_browser:
            for base in browser_candidates:
                record = records[base]
                if base not in finalized:
                    record["error"] = _short_error(
                        _combine_errors(record.get("error"), "browser disabled")
                    )

        # Any mirror that needed the browser but was not reached (limit,
        # deadline, or browser disabled) still gets a final health record.
        for base in targets:
            if base not in finalized:
                record = records[base]
                status = record.get("status")
                if status == "pending":
                    status = "timeout"
                    record["status"] = status
                finalize(
                    base,
                    ok=bool(record.get("ok")),
                    method=record.get("method"),
                    error=record.get("error") or status or "error",
                    status=status or "error",
                    elapsed_ms=record.get("elapsed_ms") or 0,
                )
    except Exception as exc:  # never raise from lookup code
        return _envelope(
            status_id=status_id,
            user=resolved_user,
            error=f"Status lookup failed: {type(exc).__name__}: {exc}",
            tried=completed_tried(),
        )
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:
                pass

    tried = [records[base] for base in targets]
    errors = [record.get("error") or "" for record in tried]
    if any("deadline exceeded" in error.lower() for error in errors):
        final_error = (
            "Timed out (deadline exceeded) before a mirror returned the tweet. "
            "Check instances_tried for reasons."
        )
    elif any(record.get("ok") for record in tried):
        final_error = "No tweet was returned by any instance."
    elif all(
        record.get("status") in {"missing", "protected", "empty"}
        for record in tried
    ):
        final_error = "No tweet found on any attempted instance."
    else:
        final_error = "Every instance failed. Check instances_tried for reasons."
    return _envelope(
        status_id=status_id,
        user=resolved_user,
        error=final_error,
        tried=tried,
    )
