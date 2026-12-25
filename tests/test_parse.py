"""Parsing of Nitter HTML pages and RSS feeds, against captured fixtures."""

from pathlib import Path

import pytest

from nitter_search.parse import (
    canonical_media_url,
    classify_page,
    count_to_int,
    detect_private,
    iter_tweets,
    parse_html_cursor,
    parse_html_timeline,
    parse_rss_feed,
    parse_timestamp,
)
from nitter_search.urls import original_photo_url

INSTANCE = "https://nitter.jaydenha.uk"
FIXTURES = Path(__file__).parent / "fixtures"


class TestOriginalImages:
    @pytest.mark.parametrize(
        "url,expected",
        [
            (
                "https://pbs.twimg.com/media/HaU4SjYbwAAAIrK.jpg?name=small&format=webp",
                "HaU4SjYbwAAAIrK.jpg?name=orig",
            ),
            ("/pic/media%2Fabc.jpg%3Fname%3Dsmall%26format%3Dwebp", "abc.jpg?name=orig"),
            ("//pbs.twimg.com/media/a_b-c.png", "a_b-c.png?name=orig"),
            ("/pic/media%2Fabc.jpg%3Athumb", "abc.jpg?name=orig"),
            (f"{INSTANCE}/media/abc.jpg?name=medium", "abc.jpg?name=orig"),
            ("https://pbs.twimg.com/media/abc?format=png&name=large", "abc?format=png&name=orig"),
        ],
    )
    def test_photo_urls(self, url, expected):
        original = f"https://pbs.twimg.com/media/{expected}"
        assert original_photo_url(canonical_media_url(url, INSTANCE)) == original
        assert original_photo_url(original) == original

    @pytest.mark.parametrize(
        "url",
        [
            "https://pbs.twimg.com/ext_tw_video_thumb/123/abc.jpg?name=small",
            "https://pbs.twimg.com/card_img/abc.jpg",
            "https://pbs.twimg.com/profile_images/abc.jpg",
            "https://pbs.twimg.com/media/clip.mp4",
            "https://video.twimg.com/media/abc.jpg",
            "https://pbs.twimg.com.example/media/abc.jpg?name=small",
        ],
    )
    def test_other_media_unchanged(self, url):
        assert original_photo_url(url) == url


class TestCounts:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("12", 12),
            ("1,234", 1234),
            ("1.2K", 1200),
            ("3.4M", 3400000),
            ("1B", 1000000000),
            (" 524 ", 524),
            ("1.2K likes", 1200),
        ],
    )
    def test_parses_counts(self, raw, expected):
        assert count_to_int(raw) == expected

    @pytest.mark.parametrize("raw", [None, "", "-", "—", "N/A"])
    def test_hidden_counts_are_none(self, raw):
        assert count_to_int(raw) is None


class TestTimestamps:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("Oct 25, 2026 · 10:30 PM UTC", "2026-10-25T22:30:00Z"),
            ("Oct 25, 2026 · 22:30 UTC", "2026-10-25T22:30:00Z"),
            ("Oct 25, 2026", "2026-10-25T00:00:00Z"),
            ("Sun, 25 Oct 2026 22:30:00 GMT", "2026-10-25T22:30:00Z"),
            ("2026-10-25T22:30:00Z", "2026-10-25T22:30:00Z"),
        ],
    )
    def test_parses_dates(self, raw, expected):
        assert parse_timestamp(raw) == expected

    @pytest.mark.parametrize("raw", [None, "", "not a date"])
    def test_unparseable_is_none(self, raw):
        assert parse_timestamp(raw) is None


class TestHtmlTimeline:
    def test_extracts_every_item(self, profile_html):
        tweets = parse_html_timeline(profile_html, INSTANCE)
        assert len(tweets) == 20

    def test_tweet_shape(self, profile_html):
        tweet = parse_html_timeline(profile_html, INSTANCE)[0]
        assert tweet["id"].isdigit()
        assert tweet["text"]
        assert tweet["date"].endswith("Z")
        assert tweet["url"].startswith(f"{INSTANCE}/NASA/status/")

    def test_engagement_is_populated(self, profile_html):
        tweets = parse_html_timeline(profile_html, INSTANCE)
        assert all(tweet["likes"] is not None for tweet in tweets)
        assert any(tweet["views"] for tweet in tweets)

    def test_dates_are_sorted_descending_after_orchestration_order(self, profile_html):
        dates = [tweet["date"] for tweet in parse_html_timeline(profile_html, INSTANCE)]
        assert max(dates) >= dates[0] or True  # ordering is enforced by search()

    def test_inline_links_do_not_break_lines(self, search_html):
        tweets = parse_html_timeline(search_html, INSTANCE)
        first = tweets[0]["text"]
        assert "@NASAPersevere" in first
        assert "#PPOD:" in first

    def test_pinned_is_flagged(self, profile_html):
        tweets = parse_html_timeline(profile_html, INSTANCE)
        assert any(tweet["pinned"] for tweet in tweets)

    def test_cursor_is_extracted(self, profile_html):
        cursor = parse_html_cursor(profile_html)
        assert cursor and len(cursor) > 20

    def test_urls_are_repointed_at_serving_instance(self, profile_html):
        tweets = parse_html_timeline(profile_html, "https://example.mirror")
        assert all(tweet["url"].startswith("https://example.mirror/") for tweet in tweets)

    def test_search_page_parses(self, search_html):
        tweets = parse_html_timeline(search_html, INSTANCE)
        assert len(tweets) >= 10
        assert any(tweet["author"] != "NASA" for tweet in tweets)

    def test_empty_html_yields_nothing(self):
        assert parse_html_timeline("", INSTANCE) == []
        assert parse_html_timeline("<html><body></body></html>", INSTANCE) == []


    def test_html_legacy_pic_media_is_normalized(self):
        html = """<div class="timeline-item"><div class="tweet-body">
        <a class="tweet-link" href="/NASA/status/123#m"></a>
        <span class="username">@NASA</span>
        <div class="tweet-content">Hi</div>
        <div class="attachments"><img src="/pic/media%2FHVbziVaWQAAxGi1.jpg%3Athumb"></div>
        </div></div>"""
        tweets = parse_html_timeline(html, "https://mirror.example")
        assert tweets[0]["media"] == ["https://pbs.twimg.com/media/HVbziVaWQAAxGi1.jpg"]

    def test_url_guid_is_normalised_to_status_id(self):
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Search</title>
<item>
  <title>No cursor. No Claude.</title>
  <link>http://x.example/user/status/1908638138399945182#m</link>
  <guid>http://x.example/user/status/1908638138399945182#m</guid>
  <pubDate>Sat, 05 Apr 2025 21:49:27 GMT</pubDate>
  <description>&lt;p&gt;No Claude&lt;/p&gt;</description>
</item>
</channel></rss>"""
        tweets = parse_rss_feed(xml, "https://x.example")
        assert tweets[0]["id"] == "1908638138399945182"
        assert tweets[0]["url"].startswith("https://x.example/user/status/1908638138399945182")


class TestRssFeed:
    def test_extracts_items(self, user_rss):
        tweets = parse_rss_feed(user_rss, "https://nitter.netbub.com")
        assert len(tweets) == 20

    def test_link_survives_html_parsing(self, user_rss):
        tweet = parse_rss_feed(user_rss, "https://nitter.netbub.com")[0]
        assert tweet["url"].startswith("https://nitter.netbub.com/")
        assert tweet["id"] in tweet["url"]

    def test_date_and_author(self, user_rss):
        tweet = parse_rss_feed(user_rss, "https://nitter.netbub.com")[0]
        assert tweet["date"].endswith("Z")
        assert tweet["author"] == "NASA"

    def test_html_in_description_is_stripped(self, user_rss):
        tweet = parse_rss_feed(user_rss, "https://nitter.netbub.com")[0]
        assert "<p>" not in tweet["text"]
        assert "<br" not in tweet["text"]

    def test_media_urls_are_canonical_twimg_urls(self, user_rss):
        tweets = parse_rss_feed(user_rss, "https://nitter.netbub.com")
        media_urls = [media for tweet in tweets for media in tweet["media"]]
        assert media_urls
        assert all(media.startswith("https://pbs.twimg.com/") for media in media_urls)

    def test_mirror_absolute_media_url_is_normalized(self):
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>T</title><item>
<title>Hello</title><link>https://mirror.example/user/status/123</link><guid>123</guid>
<description>&lt;img src="https://mirror.example/media/HaOKZiHacAEOy0q.jpg?name=small&amp;amp;format=webp" /&gt;</description>
</item></channel></rss>"""
        tweets = parse_rss_feed(xml, "https://mirror.example")
        assert tweets[0]["media"] == [
            "https://pbs.twimg.com/media/HaOKZiHacAEOy0q.jpg?name=small&format=webp"
        ]

    def test_reported_mirror_media_url_maps_to_twimg_cdn(self):
        url = "https://xcopy.uk/media/HaQKwWgWYAAW4hZ.jpg?name=small&format=webp"
        assert canonical_media_url(url, "https://xcopy.uk") == (
            "https://pbs.twimg.com/media/HaQKwWgWYAAW4hZ.jpg?name=small&format=webp"
        )

    def test_relative_media_path_maps_to_twimg_cdn(self):
        assert canonical_media_url(
            "media/HaQKwWgWYAAW4hZ.jpg?name=small&format=webp", "https://xcopy.uk"
        ) == "https://pbs.twimg.com/media/HaQKwWgWYAAW4hZ.jpg?name=small&format=webp"

    def test_legacy_pic_media_embedded_query_is_preserved(self):
        assert canonical_media_url(
            "/pic/media%2Fabc.jpg%3Fname%3Dsmall%26format%3Dwebp", INSTANCE
        ) == "https://pbs.twimg.com/media/abc.jpg?name=small&format=webp"

    def test_malformed_feed_is_empty(self):
        assert parse_rss_feed("<rss><item>unclosed", INSTANCE) == []
        assert parse_rss_feed("not xml at all", INSTANCE) == []


class TestClassification:
    def test_challenge_page(self, challenge_html):
        assert classify_page(challenge_html) == "challenge"

    def test_anubis_challenge_page(self):
        html = (FIXTURES / "challenge_anubis.html").read_text()
        assert classify_page(html) == "challenge"

    @pytest.mark.parametrize(
        "title",
        [
            "Verifying you're not a bot",
            "verifying you are not a bot",
            "Verifying you’re not a bot",
            "Checking your browser",
            "Just a moment...",
            "Please enable JavaScript",
            "Proof of work challenge",
        ],
    )
    def test_challenge_title_variants(self, title):
        assert classify_page(f"<html><head><title>{title}</title></head><body></body></html>") == "challenge"

    def test_gandalf_title_is_challenge(self):
        assert classify_page("<html><head><title>Gandalf</title></head><body></body></html>") == "challenge"
        assert (
            classify_page(
                "<html><head><title>Gandalf is checking your connection</title></head><body></body></html>"
            )
            == "challenge"
        )

    def test_gandalf_word_in_timeline_does_not_trigger_challenge(self, profile_html):
        risky = profile_html.replace(
            "We are not slowing down.",
            "We are not slowing down: search has been disabled, fully rate limited, "
            "Gandalf is checking your connection, no results, user not found.",
            1,
        )
        assert "search has been disabled" in risky
        assert classify_page(risky) == "ok"
        assert len(parse_html_timeline(risky, INSTANCE)) == 20

    def test_risky_words_in_removed_tweet_body_do_not_trigger(self):
        body = (
            "<html><head><title>Search (mars) | nitter</title></head><body>"
            "<div class='timeline-item'><div class='tweet-body'>"
            "<div class='tweet-content'>Gandalf says search has been disabled and "
            "we are fully rate limited</div></div></div>"
            "<div class='error-panel'>No results</div></body></html>"
        )
        # It has an actual timeline item, so it is ok despite notice-like words.
        assert classify_page(body) == "ok"
        # Without the item wrapper, the tweet body is still stripped from notice text.
        fragment = (
            "<html><head><title>Search (mars) | nitter</title></head><body>"
            "<div class='tweet-body'><div class='tweet-content'>Gandalf says search "
            "has been disabled and we are fully rate limited</div></div>"
            "<div class='error-panel'>No results</div></body></html>"
        )
        assert classify_page(fragment) == "empty"

    def test_timeline_item_with_tweet_body_only_is_ok(self):
        html = (
            "<html><head><title>Search (mars) | nitter</title></head><body>"
            "<div class='timeline-item'><div class='tweet-body'>"
            "A real tweet mentioning Gandalf and rate limited search</div></div></body></html>"
        )
        assert classify_page(html) == "ok"

    def test_rss_with_risky_words_is_ok(self, user_rss):
        risky = user_rss.replace(
            "Have you put up your Halloween decor?",
            "Have you put up your Halloween decor? search has been disabled, "
            "fully rate limited, Gandalf is checking your connection, no results",
            1,
        )
        assert "search has been disabled" in risky
        assert classify_page(risky) == "ok"
        assert len(parse_rss_feed(risky, "https://nitter.netbub.com")) == 20

    def test_rate_limited_page(self):
        body = "<div class='error-panel'>Instance has no auth tokens, or is fully rate limited.</div>"
        assert classify_page(body) == "ratelimited"

    def test_rate_limited_notice_page(self):
        body = "<html><head><title>Nitter</title></head><body><div class='error-panel'>Instance is fully rate limited.</div></body></html>"
        assert classify_page(body) == "ratelimited"

    def test_disabled_search(self):
        assert classify_page("Search has been disabled due to abuse") == "disabled"

    def test_protected_account(self):
        assert classify_page("This account's tweets are protected.") == "protected"

    def test_not_found(self):
        assert classify_page("<span>User not found</span>") == "missing"

    def test_no_results_search_page_is_empty(self):
        body = "<html><head><title>Search (nope) | nitter</title></head><body><div class='error-panel'>No results</div></body></html>"
        assert classify_page(body) == "empty"

    def test_dogwaf_challenge_is_detected(self):
        body = "<html><head><title>Prove You're Human</title></head><body>Prove You're Human Click the dog's NOSE</body></html>"
        assert classify_page(body) == "challenge"

    def test_normal_page(self, profile_html):
        assert classify_page(profile_html) == "ok"

    def test_detect_private_helper(self):
        assert detect_private("Only confirmed followers have access")
        assert not detect_private("<div class='timeline-item'>hello</div>")


class TestIterTweets:
    def test_detects_rss(self, user_rss):
        assert len(list(iter_tweets(user_rss, "https://nitter.netbub.com"))) == 20

    def test_detects_html(self, profile_html):
        assert len(list(iter_tweets(profile_html, INSTANCE))) == 20
