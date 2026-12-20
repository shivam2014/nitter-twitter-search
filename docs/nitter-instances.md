# Nitter instances

Public Nitter mirrors are unstable: they disappear, get rate limited, or start
serving an anti-bot challenge instead of content. Any hard-coded list is wrong
within a few months — that is why this package discovers instances at runtime.

## How discovery works

1. Two public trackers are merged: `https://status.d420.de/api/v1/instances`
   and `https://status.d420.net/api/v1/instances`. They cover different Nitter
   forks and pools, so losing one tracker or one pool does not empty the list.
   Each host carries `healthy`, `rss` and a reliability score.
2. The merged response is cached for six hours in
   `${XDG_CACHE_HOME:-~/.cache}/nitter-search/instances.json`.
3. Mirrors are filtered: unhealthy ones and known-dead domains are dropped.
4. Verified `SEED_INSTANCES` from `nitter_search/instances.py` (`xcopy.uk`,
   `nitter.cf`, `nitter.mizuki.st`, `nitter.netbub.com`) are merged ahead of
   unprobed aggregator hosts.
5. `NITTER_INSTANCES` (comma-separated URLs) is prepended, even when discovery
   succeeds, so a self-hosted or pinned instance always runs first.

When discovery fails entirely, the seed list keeps the tool working.

## How ordering works

Candidates are ordered by:

1. `NITTER_INSTANCES` pins first,
2. known-dead and bad hosts removed,
3. per-capability health memory: a mirror that recently failed for the
   capability being requested sinks for fifteen minutes; a recent success
   promotes it,
4. verified seeds, then healthy aggregator hosts ranked by reliability points.

Health memory lives in `.../nitter-search/health.json` and is stored per URL
and per capability (`timeline_rss`, `timeline_html`, `search_rss`,
`search_html`, `search_top_rss`, `search_top_html`, `status_html`), with atomic writes. When every candidate has
recently failed for the requested capability, discovery refreshes once.

## Per-instance behaviour that matters

| Response | Classified as | Effect |
|----------|---------------|--------|
| Nitter timeline HTML | `ok` | parse and return |
| Anubis / Gandalf / Cloudflare page | `challenge` | retry in a browser, then next instance |
| "Instance has no auth tokens, or is fully rate limited" | `ratelimited` | next instance |
| "Search has been disabled due to abuse" | `disabled` | next instance, timeline still usable |
| "Prove You're Human" (DogWAF) | `challenge` | skipped or browser fallback, never treated as empty |
| "User not found" | `missing` | terminal for a user lookup |
| "No items found" / "No results" | `empty` | try the next mirror; valid and not a health failure |
| "This account's tweets are protected" | `protected` | terminal for a user lookup |

## Inspecting the list yourself

```bash
nitter-search --list-instances         # cached candidates, in order
nitter-search --check                  # live probe of each candidate
nitter-search --check --instance https://nitter.netbub.com
```

`--check` probes both a known account's timeline RSS feed and a search RSS
canary per instance, then reports latency, `search_ok`, and challenge state.

## Pinning an instance

```bash
nitter-search --user NASA --instance https://nitter.netbub.com
nitter-search --user NASA --instance https://a.example --instance https://b.example
```

Pinning bypasses discovery order but not health memory; a pinned instance that
fails is reported in `search_metadata.instances_tried`.

## Note on nitter.net

`nitter.net` closed and now serves a static "this site is offline" page. It is
kept in `KNOWN_DEAD` so it is never tried, and `--check` will show `HTTP 410`
if you pin it deliberately.
