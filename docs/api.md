# API reference

## Python

### `nitter_search.search_tweets(...)`

```python
def search_tweets(
    user: Optional[str] = None,
    query: Optional[str] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
    limit: int = 20,
    with_stats: bool = False,
    instance: Optional[str] = None,
    sort: str = "latest",
    original_images: bool = False,
    **kwargs,
) -> Dict[str, Any]
```

| Parameter | Type | Default | Meaning |
|-----------|------|---------|---------|
| `user` | str | `None` | Handle without `@`, 1-15 chars of `[A-Za-z0-9_]` |
| `query` | str | `None` | Search text; omit for the plain timeline |
| `since` | str | `None` | `YYYY-MM-DD`, inclusive |
| `until` | str | `None` | `YYYY-MM-DD` |
| `limit` | int | `20` | Max tweets; `0` returns immediately |
| `with_stats` | bool | `False` | Use a browser so counts are populated |
| `original_images` | bool | `False` | Request original-size photo URLs in `media` |
| `instance` | str | `None` | Pin one mirror instead of discovering |
| `sort` | str | `"latest"` | Ranking for query searches: `latest` (`f=tweets`, newest) or `top` (`f=top`, X relevance); aliases `recent`/`relevant` accepted |

Extra keyword arguments map to `SearchRequest`:

| Keyword | Default | Meaning |
|---------|---------|---------|
| `filters` | `[]` | Any of `media`, `links`, `quotes`, `replies`, `nativeretweets` |
| `min_faves` | `None` | Minimum likes |
| `min_retweets` | `None` | Minimum retweets |
| `min_replies` | `None` | Minimum replies |
| `include_replies` | `True` | Keep replies in timeline results |
| `allow_browser` | `True` | `False` forces RSS-only |
| `timeout` | `25` | Overall seconds across all instances |
| `sort` | `"latest"` | Ranking mode: `latest` or `top` |
| `instances` | `None` | List of mirrors to try, in order |

Returns `{"search_metadata": {...}, "tweets": [...]}`. See the README for the
field list.

### `nitter_search.SearchRequest`

The dataclass behind the helper, for callers who prefer to build one object:

```python
from nitter_search import SearchRequest, search

request = SearchRequest(user="NASA", limit=5, with_stats=True).validate()
result = search(request)
```

Raises nothing for bad input: validation failures come back in
`search_metadata.error` so a batch of calls never dies on one bad handle.

### Lower-level pieces

| Function | Purpose |
|----------|---------|
| `nitter_search.urls.build_search_url(...)` | Build a Nitter search URL |
| `nitter_search.urls.build_profile_url(...)` | Build a timeline URL |
| `nitter_search.parse.parse_html_timeline(html, instance)` | Parse rendered HTML |
| `nitter_search.parse.parse_rss_feed(xml, instance)` | Parse a Nitter feed |
| `nitter_search.parse.count_to_int("1.2K")` | `1200` |
| `nitter_search.instances.discover(force=False, capabilities=[...])` | Instance records, best first |
| `nitter_search.instances.check_all(limit=8)` | Live probe of timeline RSS and search RSS |
| `nitter_search.status.get_tweet(url_or_id, user=None, original_images=False)` | Single tweet by status URL or id |
| `nitter_search.query.matches_query(text, query)` | Local query verification |
| `nitter_search.transport.BrowserSession()` | Reusable browser for many fetches |

## CLI

```
nitter-search [--user HANDLE] [--query TEXT] [options]
```

| Flag | Meaning |
|------|---------|
| `--user, -u` | Scope to a handle |
| `--query, -q` | Search text |
| `--sort` | `latest` (newest, default) or `top` (X relevance) |
| `--since`, `--until` | Date bounds, `YYYY-MM-DD` |
| `--filter` | Repeatable: `media`, `links`, `quotes`, `replies` |
| `--min-faves`, `--min-retweets`, `--min-replies` | Engagement floors |
| `--limit` | Max tweets (default 20) |
| `--original-images` | Return original-size URLs for attached photos |
| `--stats` | Collect engagement counts via browser |
| `--no-browser` | RSS only |
| `--exclude-replies` | Drop replies |
| `--instance` | Pin a mirror, repeatable |
| `--timeout` | Overall seconds (default 30) |
| `--json` | JSON document (default) |
| `--ndjson` | One JSON tweet per line |
| `--text` | Tweet text only |
| `--pretty` | Indent JSON |
| `--check` | Probe instances and report health |
| `--list-instances` | Show the candidate list |
| `--refresh` | Ignore the cached instance list |
| `--quiet` | Suppress diagnostics on stderr |

Exit codes: `0` success, `1` transport failure, `2` protected or missing account,
`3` no results, `130` interrupted.

## MCP server

`nitter-search-mcp` speaks JSON-RPC 2.0 over stdio.

```json
{
  "mcp": {
    "servers": {
      "nitter": {"type": "local", "command": ["nitter-search-mcp"]}
    }
  }
}
```

`search_tweets`, `user_tweets` and `get_tweet` accept `original_images` (boolean,
default `false`) to request original-size photo URLs. The server also exposes
`list_nitter_instances`. Responses carry both `content[0].text` (JSON string)
and `structuredContent` (object).
