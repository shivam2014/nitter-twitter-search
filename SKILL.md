---
name: nitter-twitter-search
description: Search Twitter/X via Nitter mirrors with automatic instance discovery and browser fallback. Returns structured JSON for agents. Use when you need recent tweets, a user timeline, date-scoped keyword searches, or engagement data without an API key.
version: 2.0.0
author: shivam2014
license: MIT
metadata:
  tags: [twitter, nitter, ai-agents, web-scraping, camouflage, search, mcp]
---

# Nitter Twitter Search

Read public X/Twitter posts through Nitter mirrors. No API key, no login, no
account. Built to survive the fact that public mirrors disappear, rate limit, or
hide behind proof-of-work gates.

## How it decides where to look

1. **Instance discovery.** Healthy mirrors are merged from `status.d420.de`
   and `status.d420.net` (different Nitter pools), cached for six hours, and
   merged with verified seed mirrors. `NITTER_INSTANCES` pins your own
   instance first.
2. **Cheapest transport first.** Timeline and search RSS are plain HTTP and
   answer in about a second. RSS is swept across candidates before a bounded
   browser fallback. A browser goes first only for engagement counts or
   multi-page timelines.
3. **Browser fallback.** Camoufox if installed, otherwise Playwright with bundled
   Chromium, otherwise your installed Google Chrome. The browser clears the
   JavaScript proof-of-work gate and the cookies are reused for later calls.
4. **Per-capability health memory.** Timeline, search and status health are
   tracked separately per mirror, so a search failure does not sink a working
   timeline; valid empty answers never count as failures.
5. **Hard deadline.** Every call has a total time budget covering HTTP and
   browser startup, and returns partial results rather than hanging.

## Install

```bash
git clone https://github.com/shivam2014/nitter-twitter-search.git
cd nitter-twitter-search
pip install -e .
```

Optional but recommended, for instances that fingerprint the browser:

```bash
pip install -e '.[camoufox]'
camoufox fetch
```

If neither Camoufox nor a Chromium is present, the tool still works for RSS
endpoints and says so clearly instead of hanging.

## Option A: MCP tools (best for agents)

The package ships a stdio MCP server named `nitter-search-mcp` with no
required arguments, API key or environment variables. Register it once in the
harness you are running in:

```bash
# OpenCode
opencode mcp add nitter --global -- "$(command -v nitter-search-mcp)"

# Claude Code
claude mcp add --scope user nitter -- nitter-search-mcp

# Codex
codex mcp add nitter -- nitter-search-mcp
```

Most other MCP hosts use this standard config:

```json
{
  "mcpServers": {
    "nitter": {
      "command": "nitter-search-mcp",
      "args": []
    }
  }
}
```

If the harness cannot find `nitter-search-mcp`, use the absolute path from
`command -v nitter-search-mcp` (macOS/Linux) or `where nitter-search-mcp`
(Windows). After registering, reload the MCP connection and verify with
`list_nitter_instances` and a `get_tweet` call.

That yields four native tools:

| Tool | Use it for |
|------|------------|
| `search_tweets` | Keyword, date-scoped, filtered search; `sort="latest"` (newest) or `sort="top"` (X relevance). |
| `user_tweets` | A person's timeline, newest first. Fastest path. |
| `get_tweet` | One tweet by status URL or id. Use when search misses a known link. |
| `list_nitter_instances` | Which mirrors are reachable right now. |

Use `get_tweet` when you already have an X/Twitter/Nitter status link. Nitter's
keyword search can miss a tweet that its status page still serves. Pass `url`
(a full status URL) or `id` with `user` (needed for a raw numeric id). It
sweeps public mirrors in parallel, so one dead or challenge-gated host does not
block the rest, then checks mirror RSS feeds before a bounded browser pass.

Only the requested status ID can match. A media-only post or an X Article
can have empty `tweet.text`. For article cards, read `tweet.article.title`,
`tweet.article.url` and `tweet.article.text`. A null article text means the
mirror did not provide the body within the lookup budget.

`search_tweets` also takes `sort`: `"latest"` (default, Nitter `f=tweets`,
newest tweets) or `"top"` (Nitter `f=top`, X relevance/engagement ranking).
Latest results are filtered and verified; Top results keep the mirror's ranked
order, which can include older popular tweets.

The server keeps one browser alive between calls, so the second search is much
faster than the first. It also remembers which instances work.

Both search tools take `timeout` in seconds (default 25, max 50); `get_tweet`
takes `timeout` too (default 15, max 50). `search_metadata.instances_tried`
keeps the per-mirror `error` reason, so you can see which mirrors failed and why.

## Option B: CLI

```bash
nitter-search --user NASA --limit 10
nitter-search --query "mars rover" --since 2026-10-01 --until 2026-10-26
nitter-search --query "Claude" --sort top      # X relevance (f=top)
nitter-search --query "Claude" --sort latest   # newest (f=tweets, default)
nitter-search --user elonmusk --query AI --stats --limit 5
nitter-search --check
nitter-search --list-instances
```

Exit codes: `0` success, `1` transport failure, `2` protected or missing account,
`3` no results.

## Option C: Python

```python
from nitter_search import search_tweets

result = search_tweets(user="NASA", limit=10)
for tweet in result["tweets"]:
    print(tweet["date"], tweet["text"])

recent = search_tweets(query="Claude", limit=10, sort="latest")
relevant = search_tweets(query="Claude", limit=10, sort="top")
```

Set `with_stats=True` to collect likes, replies, retweets and views.
`sort="top"` is X's Top ranking; mirror support for Top varies and cached RSS
results can lag, so retry or pin another mirror when freshness matters.

## Result shape

```json
{
  "search_metadata": {
    "user": "NASA",
    "query": null,
    "sort": "latest",
    "since": null,
    "until": null,
    "limit": 10,
    "timestamp": "2026-10-26T15:22:54Z",
    "mirror_used": "https://nitter.netbub.com",
    "method": "rss",
    "total": 10,
    "private_profile": false,
    "error": null,
    "instances_tried": [{"url": "https://nitter.netbub.com", "ok": true, "method": "rss", "error": null}]
  },
  "tweets": [
    {
      "id": "2114484649430798432",
      "url": "https://nitter.netbub.com/NASA/status/2114484649430798432",
      "text": "Tweet text",
      "date": "2026-10-25T22:30:00Z",
      "author": "NASA",
      "author_name": "NASA",
      "likes": null,
      "replies": null,
      "retweets": null,
      "views": null,
      "is_retweet": false,
      "retweeted_by": null,
      "quote": null,
      "pinned": false,
      "media": []
    }
  ]
}
```

`method: "rss"` means counts are `null` by design. `method: "browser"` fills them.

## Error handling

Read `search_metadata.error` first, then `instances_tried` to see why each mirror
was dropped (every entry carries `error`, `status` and timing when available).
The common ones:

| Symptom | Meaning | What to do |
|---------|---------|-----------|
| `challenge` | Proof-of-work or Cloudflare gate | Retry; it clears once the browser solves it |
| `rate limited` | Mirror exhausted its backend tokens | Wait, or let health memory skip it |
| `Search is disabled` | Mirror turned search off | Use `--user` (timeline) instead |
| `No results` | Terminal for a user lookup: bad handle or protected content | Check the handle; for a keyword search widen dates |
| Empty search | Every mirror answered with zero verified matches | Widen dates or use `get_tweet` for a known status URL |
| `Every instance failed` | All candidates refused | Inspect `instances_tried[].error`, then pin a working mirror |
| Timed out | The timeout budget ran out before a mirror answered | Raise `timeout` (max 50) or retry |

## Limits

- Public mirrors are best-effort. Treat any single call as flaky.
- RSS returns at most one page (about twenty tweets). Ask for more and the tool
  switches to the browser to paginate.
- Date filters are server-side and inclusive per Twitter's semantics, so an
  `until` bound excludes that day's later tweets. Widen by a day when in doubt.
- Protected accounts, deleted tweets, and age-restricted media are not reachable.

## See also

- [README.md](README.md) — overview, install, examples
- [docs/api.md](docs/api.md) — full Python and CLI reference
- [docs/filters-reference.md](docs/filters-reference.md) — Nitter filter syntax
- [docs/nitter-instances.md](docs/nitter-instances.md) — how discovery works
