"""Parsing of Nitter HTML pages and RSS feeds into plain tweet records."""

from __future__ import annotations

import html as html_module
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import parse_qs, quote, unquote, urlparse

from bs4 import BeautifulSoup, Tag

from .urls import extract_status_id, rewrite_host

#: Snippets that mean an anti-bot challenge page was served instead of content.
#: "gandalf" is intentionally not a bare marker: a tweet or username may contain
#: the word. The real Gandalf gate is detected from its title or notice phrases.
CHALLENGE_MARKERS = (
    "making sure you're not a bot",
    "making sure you&#39;re not a bot",
    "making sure you are not a bot",
    "making sure you’re not a bot",
    "verifying you're not a bot",
    "verifying you are not a bot",
    "verifying you’re not a bot",
    "anubis",
    "checking your browser",
    "just a moment",
    "cf-browser-verification",
    "ddos-guard",
    "please wait while we verify",
    "enable javascript",
    "proof of work",
    "proof-of-work",
    "gandalf is checking your connection",
    "please wait while gandalf decides",
    "prove you're human",
    "prove you are human",
    "prove you’re human",
    "click the dog's nose",
    "dogwaf",
)

#: Snippets that mean the instance answered, but with a refusal.
DISABLED_MARKERS = (
    "search disabled",
    "search has been disabled",
    "search is disabled",
)

RATE_LIMIT_MARKERS = (
    "instance has no auth tokens",
    "fully rate limited",
    "rate limited",
    "rate-limited",
)

NOT_FOUND_MARKERS = (
    "user not found",
    "account doesn't exist",
    "this account doesn",
)

#: An empty result set. Unlike a missing account, this may be instance-specific.
EMPTY_MARKERS = (
    "no items found",
    "no results",
)

PROTECTED_MARKERS = (
    "tweets are protected",
    "only confirmed followers",
    "protected account",
)

_COUNT_RE = re.compile(r"([\d.,]+)\s*([KMB])?", re.IGNORECASE)
_COUNT_SUFFIX = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}


def count_to_int(raw: Optional[str]) -> Optional[int]:
    """Convert a Nitter engagement label into an integer.

    ``"1.2K"`` becomes ``1200``, ``"3.4M"`` becomes ``3400000``, ``""`` becomes
    ``None``. Nitter prints ``-`` or nothing at all when a count is hidden.
    """
    if raw is None:
        return None
    text = str(raw).strip().replace("\u00a0", " ")
    if not text or text in {"-", "—", "N/A"}:
        return None
    match = _COUNT_RE.search(text)
    if not match:
        return None
    number, suffix = match.group(1), (match.group(2) or "").upper()
    # Nitter uses "," as a thousands separator and "." as a decimal point.
    cleaned = number.replace(",", "")
    try:
        value = float(cleaned)
    except ValueError:
        return None
    if suffix:
        value *= _COUNT_SUFFIX[suffix]
    return int(round(value))


def parse_timestamp(raw: Optional[str]) -> Optional[str]:
    """Normalise a Nitter date (``Oct 25, 2026 · 10:30 PM UTC``) to ISO 8601."""
    if not raw:
        return None
    text = str(raw).strip()
    candidates = [
        "%b %d, %Y · %I:%M %p %Z",
        "%b %d, %Y · %H:%M %Z",
        "%b %d, %Y · %I:%M %p",
        "%b %d, %Y",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
    ]
    normalised = text.replace("\u00a0", " ").replace("  ", " ")
    for fmt in candidates:
        try:
            parsed = datetime.strptime(normalised, fmt)
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    # RFC 822, used by RSS.
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


_RSS_ITEM_RE = re.compile(r"<item(?:\s[^>]*)?>", re.IGNORECASE)
_TWEET_BODY_SELECTORS = (".quote", ".tweet-content", ".tweet-body")


def _normalise_marker_text(value: str) -> str:
    """Lowercase and flatten notice text, unifying curly apostrophes."""
    text = (value or "").lower()
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    return re.sub(r"\s+", " ", text)


def _is_gandalf_challenge(title_text: str, notice_text: str) -> bool:
    """Detect the Gandalf gate without matching the word inside page content."""
    title = _normalise_marker_text(title_text).strip(" .!-|")
    if title == "gandalf" or title.startswith("gandalf is checking"):
        return True
    if "gandalf" in title and "checking your connection" in title:
        return True
    # Plain-text inputs have no <title> element, so their whole text acts as
    # the title.  HTML pages with a real title only match the phrases above.
    notice = _normalise_marker_text(notice_text).strip()
    if not title_text and (
        notice == "gandalf" or notice.startswith("gandalf is checking")
    ):
        return True
    return False


def classify_page(text: str) -> str:
    """Label a fetched page.

    Returns one of ``ok``, ``challenge``, ``ratelimited``, ``disabled``,
    ``protected``, ``missing`` (account gone) or ``empty`` (no matching posts).
    """
    raw = text or ""

    # Actual result items win over marker checks: words inside tweet bodies or
    # RSS item descriptions must never turn a real feed into a challenge.
    if _RSS_ITEM_RE.search(raw):
        return "ok"
    # An XML feed with no items is a valid empty answer, not an HTML notice
    # page. Skipping the HTML parser also avoids XMLParsedAsHTMLWarning.
    if raw.lstrip().lower().startswith(("<?xml", "<rss", "<feed", "<rdf")):
        return "ok"

    soup = BeautifulSoup(raw, "html.parser")
    if soup.select_one(".timeline-item .tweet-content, .timeline-item .tweet-body"):
        return "ok"

    title_text = " ".join(
        node.get_text(" ", strip=True) for node in soup.find_all("title")
    )
    for selector in _TWEET_BODY_SELECTORS:
        for node in soup.select(selector):
            node.decompose()
    notice_text = soup.get_text(" ", strip=True)

    haystack = _normalise_marker_text(f"{title_text} {notice_text}")
    if _is_gandalf_challenge(title_text, notice_text) or any(
        marker in haystack for marker in CHALLENGE_MARKERS
    ):
        return "challenge"
    if any(marker in haystack for marker in RATE_LIMIT_MARKERS):
        return "ratelimited"
    if any(marker in haystack for marker in DISABLED_MARKERS):
        return "disabled"
    if any(marker in haystack for marker in PROTECTED_MARKERS):
        return "protected"
    if any(marker in haystack for marker in NOT_FOUND_MARKERS):
        return "missing"
    if any(marker in haystack for marker in EMPTY_MARKERS):
        return "empty"
    return "ok"


_TWIMG_MEDIA_PREFIXES = (
    "/media/",
    "/amplify_video_thumb/",
    "/ext_tw_video_thumb/",
    "/tweet_video_thumb/",
    "/card_img/",
    "/semantic_cores/",
)


def canonical_media_url(url: Optional[str], instance: str) -> Optional[str]:
    """Return a stable media URL instead of a mirror-rewritten one.

    Nitter HTML and RSS feeds usually expose absolute ``pbs.twimg.com`` media
    URLs. Rewriting those to the serving mirror creates 404s, so preserve
    Twitter CDN URLs and map legacy Nitter proxy paths (``/pic/...`` or
    mirror-hosted ``/media/...``) back to the canonical CDN host.
    """
    if not url:
        return None
    raw = html_module.unescape(str(url)).strip()
    if not raw:
        return None
    if raw.startswith("//"):
        raw = f"https:{raw}"
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    path = unquote(parsed.path or "")
    query = parsed.query
    if host == "twimg.com" or host.endswith(".twimg.com"):
        return raw
    if not host and path and not path.startswith("/"):
        path = f"/{path}"
    if path.startswith("/pic/media/") or path.startswith("/pic/orig/media/"):
        prefix = "/pic/orig/media/" if path.startswith("/pic/orig/media/") else "/pic/media/"
        tail = path[len(prefix):].lstrip("/")
        tail_path, _, embedded_query = tail.partition("?")
        tail_path = re.sub(r":(?:thumb|small|medium|large|orig)$", "", tail_path)
        if tail_path.startswith("media/"):
            tail_path = tail_path[len("media/"):]
        if tail_path:
            encoded = quote(tail_path, safe=".-_~")
            query_parts = [part for part in (embedded_query, query) if part]
            suffix = f"?{'&'.join(query_parts)}" if query_parts else ""
            return f"https://pbs.twimg.com/media/{encoded}{suffix}"
    for prefix in _TWIMG_MEDIA_PREFIXES:
        if path.startswith(prefix):
            suffix = f"?{query}" if query else ""
            encoded_path = quote(path, safe="/.-_~")
            return f"https://pbs.twimg.com{encoded_path}{suffix}"
    if host:
        return raw
    return rewrite_host(raw, instance)


def _clean_text(value: Optional[str]) -> str:
    if not value:
        return ""
    text = html_module.unescape(value)
    text = text.replace("\u200b", "").replace("\ufeff", "")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _string_attr(tag: Optional[Tag], name: str) -> Optional[str]:
    value = tag.get(name) if tag else None
    return value if isinstance(value, str) else None


def _inline_text(node) -> str:
    """Flatten a tweet body without injecting breaks around inline links."""
    if node is None:
        return ""
    for br in node.find_all("br"):
        br.replace_with("\n")
    return _clean_text(node.get_text())


def _stat_lookup(item) -> Dict[str, Optional[int]]:
    """Map Nitter's ``.tweet-stat`` icons onto engagement fields."""
    stats: Dict[str, Optional[int]] = {
        "replies": None,
        "retweets": None,
        "likes": None,
        "views": None,
    }
    icon_to_field = {
        "icon-comment": "replies",
        "icon-retweet": "retweets",
        "icon-heart": "likes",
        "icon-views": "views",
    }
    for stat in item.select(".tweet-stat"):
        icon = stat.select_one(".icon-container span")
        classes = " ".join(icon.get("class", [])) if icon else ""
        field = next((value for key, value in icon_to_field.items() if key in classes), None)
        if not field:
            continue
        stats[field] = count_to_int(stat.get_text(" ", strip=True))
    return stats


def _article_card(item, instance: str, status_id: str) -> Optional[Dict[str, Any]]:
    card = item.select_one(".article-card, .card:has(a.card-container[href*='/article/'])")
    if card is None:
        return None
    link = card.select_one("a[href]")
    href = link.get("href", "") if link else ""
    # Nitter uses the sharing status ID in both /i/article/ and /<user>/article/.
    if not re.fullmatch(r"/[A-Za-z0-9_]{1,15}/article/" + re.escape(status_id), href):
        if "article-card" not in card.get("class", []):
            return None
        href = ""
    return {
        "url": rewrite_host(href, instance) if href else None,
        "title": _inline_text(card.select_one(".card-title")) or None,
        "text": None,
    }


def parse_article(html: str, status_id: str) -> Dict[str, str]:
    """Extract the article itself, excluding the byline, engagement and navigation."""
    soup = BeautifulSoup(html, "html.parser")
    article = soup.select_one("article.article-body, .note article")
    if article is None:
        return {}
    link = article.select_one("a.article-date[href]")
    if link and extract_status_id(str(link["href"])) != status_id:
        return {}
    heading = article.select_one("h1")
    title = _inline_text(heading.extract()) if heading else ""
    for node in article.select(".article-author, .author, .tweet-stats, .timeline-item"):
        node.extract()
    blocks = []
    for block in article.select("h1, h2, h3, h4, h5, h6, p, li, blockquote, pre"):
        if block.find_parent(["li", "blockquote", "pre"]):
            continue
        text = block.get_text().strip("\n") if block.name == "pre" else _inline_text(block)
        if text:
            blocks.append(text)
    result = {"title": title} if title else {}
    if blocks:
        result["text"] = "\n\n".join(blocks)
    return result


def parse_html_timeline(
    html: str, instance: str, include_replies: bool = True, *, status_id: Optional[str] = None
) -> List[Dict[str, Any]]:
    """Extract timeline tweets or a single exact status, including textless posts."""
    soup = BeautifulSoup(html or "", "html.parser")
    tweets: List[Dict[str, Any]] = []

    for item in soup.select(".timeline-item"):
        if "show-more" in (item.get("class") or []):
            continue
        quote = item.select_one(".quote")
        if status_id is not None and quote:
            quote.extract()

        classes = item.get_attribute_list("class")
        is_reply = "tweet-body" in " ".join(classes) and item.select_one(
            ".replying-to"
        ) is not None
        if is_reply and not include_replies:
            continue

        article = _article_card(item, instance, status_id) if status_id is not None else None
        has_media = (
            status_id is not None and item.select_one(".attachments, .still-image") is not None
        )
        content = item.select_one(".tweet-content")
        if content is None and not (article or has_media):
            content = item.select_one(".tweet-body")
        text = _inline_text(content)
        if not (text or article or has_media):
            continue

        date_link = item.select_one(".tweet-date a") or item.select_one("a.tweet-date")
        published = parse_timestamp(
            _string_attr(date_link, "title")
            or (date_link.get_text(strip=True) if date_link else None)
        )

        link_el = item.select_one("a.tweet-link") or item.select_one(".tweet-date a")
        href = _string_attr(link_el, "href")
        url = rewrite_host(href, instance) if href else None

        tweet_id = extract_status_id(url)
        if status_id is not None and tweet_id != status_id:
            continue

        username_el = item.select_one(".username") or item.select_one(".tweet-header .username")
        username = username_el.get_text(strip=True).lstrip("@") if username_el else None
        fullname_el = item.select_one(".fullname")
        fullname = fullname_el.get_text(strip=True) if fullname_el else None

        stats = _stat_lookup(item)
        pinned = item.select_one(".pinned") is not None
        retweeted_by = item.select_one(".retweet-header .username")
        quoted = quote.select_one(".tweet-content") if quote else None

        tweets.append(
            {
                "id": tweet_id,
                "url": url,
                "text": text,
                **({"article": article} if article else {}),
                "date": published,
                "author": username,
                "author_name": fullname,
                "likes": stats["likes"],
                "replies": stats["replies"],
                "retweets": stats["retweets"],
                "views": stats["views"],
                "is_retweet": retweeted_by is not None,
                "retweeted_by": retweeted_by.get_text(strip=True).lstrip("@")
                if retweeted_by
                else None,
                "quote": _inline_text(quoted) or None,
                "pinned": pinned,
                "media": [
                    canonical_media_url(src, instance)
                    for img in item.select(".attachments img, .still-image img")
                    if (src := _string_attr(img, "src"))
                ],
            }
        )
        if status_id is not None:
            break
    return tweets


def parse_html_cursor(html: str) -> Optional[str]:
    """Return the ``show-more`` cursor value from a results page, if any."""
    soup = BeautifulSoup(html or "", "html.parser")
    link = soup.select_one(".show-more a") or soup.select_one("a.more")
    href = _string_attr(link, "href")
    if not href:
        return None
    query = parse_qs(urlparse(href).query)
    cursor = (query.get("cursor") or [""])[0]
    if cursor:
        return cursor
    # Older layouts put the raw cursor in the path segment.
    match = re.search(r"cursor=([^&]+)", href)
    return match.group(1) if match else None


def _strip_html(fragment: str) -> str:
    return _clean_text(BeautifulSoup(fragment or "", "html.parser").get_text("\n", strip=True))


def parse_rss_feed(xml: str, instance: str) -> List[Dict[str, Any]]:
    """Extract tweets from a Nitter RSS feed (``/<user>/rss`` or search feed).

    RSS is parsed with the standard library's ElementTree rather than an HTML
    parser: ``<link>`` is a void element in HTML, so an HTML parser silently
    drops its text and every tweet loses its URL.
    """
    if not xml or "<item" not in xml:
        return []
    try:
        root = ET.fromstring(xml.encode("utf-8"))
    except ET.ParseError:
        return []

    def text_of(node: ET.Element, *tags: str) -> Optional[str]:
        for tag in tags:
            found = node.findtext(tag)
            if found:
                return found.strip()
        return None

    dc_creator = "{http://purl.org/dc/elements/1.1/}creator"
    tweets: List[Dict[str, Any]] = []
    for item in root.iter("item"):
        description = text_of(item, "description") or ""
        headline = _clean_text(text_of(item, "title") or "")
        body = _strip_html(description)
        text = body or headline
        if not text:
            continue

        href = text_of(item, "link")
        guid = text_of(item, "guid")
        raw_id = guid or extract_status_id(href)
        # Some mirrors put a full status URL in <guid>; normalise it to the
        # numeric status id so dedupe and callers see the same id everywhere.
        status_id = extract_status_id(raw_id) or raw_id
        creator = text_of(item, dc_creator, "creator")
        tweets.append(
            {
                "id": status_id,
                "url": rewrite_host(href, instance) if href else None,
                "text": text,
                "date": parse_timestamp(text_of(item, "pubDate", "pubdate")),
                "author": creator.lstrip("@") if creator else None,
                "author_name": None,
                "likes": None,
                "replies": None,
                "retweets": None,
                "views": None,
                "is_retweet": False,
                "retweeted_by": None,
                "quote": None,
                "pinned": False,
                "media": [
                    canonical_media_url(src, instance)
                    for img in BeautifulSoup(description, "html.parser").find_all("img")
                    if (src := _string_attr(img, "src"))
                ],
            }
        )
    return tweets


def detect_private(text: str, username: Optional[str] = None) -> bool:
    """True when a page is a protected-account notice rather than a timeline."""
    haystack = (text or "").lower()
    if any(marker in haystack for marker in PROTECTED_MARKERS):
        return True
    if username:
        needle = f"@{username.lower()}"
        if needle in haystack and "private" in haystack:
            return True
    return False


def iter_tweets(payload: str, instance: str) -> Iterator[Dict[str, Any]]:
    """Parse ``payload`` as RSS when it looks like XML, otherwise as HTML."""
    stripped = (payload or "").lstrip()
    if stripped.startswith("<?xml") or "<rss" in stripped[:200]:
        yield from parse_rss_feed(payload, instance)
    else:
        yield from parse_html_timeline(payload, instance)
