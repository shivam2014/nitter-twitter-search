<p align="center">
  <img src="assets/readme/hero.svg" width="100%" alt="nitter-search: public X/Twitter posts without an API key. Mirrors fail; the search keeps going across public Nitter pools.">
</p>

<p align="center">
  <img alt="Python 3.9+" src="https://img.shields.io/badge/python-3.9%2B-1E2530?style=flat-square">
  <img alt="License MIT" src="https://img.shields.io/badge/license-MIT-1E2530?style=flat-square">
  <img alt="Tests 409 offline" src="https://img.shields.io/badge/tests-409%20offline-1E2530?style=flat-square">
  <img alt="MCP server" src="https://img.shields.io/badge/MCP-server-FF6B5E?style=flat-square">
</p>

Public Nitter mirrors are volunteer-run and they die constantly. Most scrapers
break when that happens, because a mirror URL is baked into the code. This one
discovers mirrors at runtime, prefers the cheapest transport that works, falls
back across instances, and remembers which ones failed.

Three ways in: MCP tools for agents, a CLI for scripts, a Python function for
everything else.

## What a call looks like

Trimmed from a real run (`--query "mars rover" --limit 3 --stats`):

```json
{
  "search_metadata": {
    "user": null,
    "query": "mars rover",
    "mirror_used": "https://nitter.netbub.com",
    "method": "browser",
    "total": 3,
    "error": null,
    "instances_tried": [
      {"url": "https://nitter.netbub.com", "ok": true, "method": "browser", "error": null}
    ]
  },
  "tweets": [
    {
      "id": "2114976333751025928",
      "url": "https://nitter.netbub.com/engineers_feed/status/2114976333751025928#m",
      "text": "Japan's MMX spacecraft just left Earth for Phobos, Mars's tiny, lumpy, mysterious moon...",
      "date": "2026-10-27T07:03:00Z",
      "author": "engineers_feed",
      "likes": 11
    }
  ]
}
```

`method` says where the data came from: `rss`, `browser`, `http` or `rss`
fallback for a known status link. `rss` is the fast path and leaves counts
`null`; `browser` renders the page and fills them in. `instances_tried` is the
receipt: read it before believing an empty result.

Every tweet carries `id`, `url`, `text`, `date` (ISO 8601 UTC), `author`,
`author_name`, `likes`, `replies`, `retweets`, `views`, `is_retweet`,
`retweeted_by`, `quote`, `pinned`, and `media` URLs.

## Install

```bash
git clone https://github.com/shivam2014/nitter-twitter-search.git
cd nitter-twitter-search
pip install -e .
```

Optional, for mirrors that fingerprint the browser:

```bash
pip install -e '.[camoufox]' && camoufox fetch
```

Without Camoufox it still works: it falls back to Playwright's Chromium, then to
an installed Google Chrome, then to RSS-only mode.

## Use

### Set up with your MCP harness

`pip install -e .` installs two commands: `nitter-search` (CLI) and
`nitter-search-mcp` (stdio MCP server). There is no API key, account, URL or
environment variable to configure. Register `nitter-search-mcp` as a local
stdio server named `nitter` in whichever host you use.

Standard config for hosts that read `mcpServers` (Claude Desktop, Cursor,
Windsurf, Cline, and most others):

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

If the host cannot find the command, use its absolute path from
`command -v nitter-search-mcp` (macOS/Linux) or `where nitter-search-mcp`
(Windows) as `command`. On Windows, if your host needs a shell wrapper, use
`"command": "cmd", "args": ["/c", "nitter-search-mcp"]`.

<details>
<summary>Claude Code</summary>

```bash
claude mcp add --scope user nitter -- nitter-search-mcp
claude mcp list
```

Use `--scope project` to share the config in `.mcp.json`, or omit `--scope`
for a local server only in the current project. Restart Claude Code if the
server list does not refresh automatically.

</details>

<details>
<summary>Codex</summary>

```bash
codex mcp add nitter -- nitter-search-mcp
```

Or edit `~/.codex/config.toml` directly:

```toml
[mcp_servers.nitter]
command = "nitter-search-mcp"
```

Start Codex and run `/mcp` to confirm the `nitter` server and its tools appear.

</details>

<details>
<summary>OpenCode</summary>

```bash
opencode mcp add nitter --global -- "$(command -v nitter-search-mcp)"
```

Or add to `~/.config/opencode/opencode.json` (or a project `opencode.json`):

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "nitter": {
      "type": "local",
      "command": ["nitter-search-mcp"],
      "enabled": true
    }
  }
}
```

Check with `opencode mcp list`.

</details>

<details>
<summary>Claude Desktop</summary>

Add the standard `mcpServers` block above to:

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`
- Linux: `~/.config/Claude/claude_desktop_config.json`

Restart Claude Desktop after saving.

</details>

<details>
<summary>Cursor</summary>

Add the standard `mcpServers` block to `~/.cursor/mcp.json` (global) or
`.cursor/mcp.json` (project), then reload the MCP servers from Cursor Settings
-> MCP. You can also add a new MCP server there with command
`nitter-search-mcp` and no arguments.

</details>

<details>
<summary>VS Code</summary>

Create `.vscode/mcp.json` (or add to your user MCP config):

```json
{
  "servers": {
    "nitter": {
      "type": "stdio",
      "command": "nitter-search-mcp"
    }
  }
}
```

Or run:

```bash
code --add-mcp '{"name":"nitter","command":"nitter-search-mcp"}'
```

</details>

<details>
<summary>Windsurf</summary>

Add the standard `mcpServers` block to
`~/.codeium/windsurf/mcp_config.json`, then refresh MCP servers in Windsurf.

</details>

<details>
<summary>Other MCP hosts</summary>

Use the standard `mcpServers` block above, or the host's own "add stdio MCP
server" UI with command `nitter-search-mcp` and no arguments. Some hosts use a
different top-level key or require `"type": "stdio"`; follow your host's MCP
documentation for the wrapper and keep the `command`/`args` the same.

</details>

#### For agents: set this up for the user

If a user asks you to install or enable this toolkit:

1. Check whether the server exists: `command -v nitter-search-mcp` on
   macOS/Linux, or `where nitter-search-mcp` on Windows.
2. If it is missing, install it without prompting for interpretation details:

   ```bash
   git clone https://github.com/shivam2014/nitter-twitter-search.git \
     ~/.local/share/nitter-twitter-search
   python3 -m pip install -e ~/.local/share/nitter-twitter-search
   ```

   Optional browser support:

   ```bash
   python3 -m pip install -e "$HOME/.local/share/nitter-twitter-search[camoufox]" && camoufox fetch
   ```

   The tool still works without Camoufox, using Playwright Chromium, Chrome or
   RSS. If `pip` is blocked by an externally managed Python, install into a
   virtualenv or with `uv tool` and use that environment's
   `nitter-search-mcp` path.
3. Register a **stdio** MCP server named `nitter` in the harness you are
   running in, using that harness's CLI (commands above) or its MCP config.
   Merge into existing config; do not overwrite other servers. Prefer the
   absolute path to `nitter-search-mcp` if the harness has a minimal `PATH`.
4. Reload or restart the MCP connection, then verify by calling
   `list_nitter_instances` and `get_tweet` on a known status URL. If the
   harness cannot modify its own MCP config, use the CLI (`nitter-search`) or
   Python API instead and tell the user what to register.

A user can also paste this into an agent:

> Install and register the MCP server from
> https://github.com/shivam2014/nitter-twitter-search in this harness, then
> verify it with `list_nitter_instances`.

After setup, four MCP tools should appear: `user_tweets` (a timeline, ~2s),
`search_tweets` (keywords, dates, filters, ranking mode), `get_tweet` (a
single tweet by status URL or id), and `list_nitter_instances`. `search_tweets`
takes `sort="latest"` for the newest tweets or `sort="top"` for X's
relevance/engagement ranking. The server keeps a warm browser and a warm
instance list between calls. Search calls take a `timeout` argument (default
25s, max 50s), and `instances_tried` keeps the per-mirror error reason.
`get_tweet` sweeps public mirrors in parallel, so one dead or challenge-gated
host cannot block a working one.

### From the shell

```bash
nitter-search --user NASA --limit 5
nitter-search --user elonmusk --query tesla --since 2026-10-01
nitter-search --query "mars rover" --filter media --min-faves 100 --stats
nitter-search --query "Claude" --sort top    # X relevance ranking (f=top)
nitter-search --query "Claude" --sort latest # newest tweets (f=tweets, default)
nitter-search --check                 # which mirrors answer right now
```

`--text` prints one tweet per line, `--ndjson` one JSON object per line,
`--instance URL` pins a mirror. Output is JSON on stdout, diagnostics on stderr.

| Exit code | Meaning |
|-----------|---------|
| `0` | Tweets returned |
| `1` | Every mirror failed — run `--check` |
| `2` | Protected or missing account |
| `3` | No results for that query or range |

### From Python

```python
from nitter_search import search_tweets
from nitter_search.status import get_tweet

result = search_tweets(user="NASA", limit=10)
for tweet in result["tweets"]:
    print(tweet["date"], tweet["text"])

# Newest tweets (Nitter f=tweets) and X relevance ranking (Nitter f=top)
recent = search_tweets(query="Claude", limit=10, sort="latest")
relevant = search_tweets(query="Claude", limit=10, sort="top")

one = get_tweet("https://x.com/Chenvi91/status/2134410562746679336?s=19")
print(one["tweet"]["author"], one["tweet"]["text"])
```

### As an agent skill

Point an agent at [`SKILL.md`](SKILL.md). It documents the tool calls, the
result envelope, and the failure modes worth retrying — the MCP server is the
same package, so both paths share the fallback logic.

## Why it holds up

<p align="center">
  <img src="assets/readme/flow.svg" width="100%" alt="Four stages: normalise the request, discover healthy mirrors from public Nitter trackers with a six hour cache, try RSS first and the browser on challenge, return the envelope with the instances tried.">
</p>

- **Two public trackers, not one list.** Healthy mirrors are merged from
  `status.d420.de` and `status.d420.net` (different Nitter forks and pools),
  cached for six hours, filtered against known-dead hosts, and combined with
  verified seed mirrors. `NITTER_INSTANCES` pins your own instance first.
  `nitter.net` has been offline since 2024 and is skipped by name.
- **RSS before browsers.** Timeline and search RSS are plain HTTP and answer in
  about a second. RSS is swept across candidates before a bounded browser
  fallback runs; a browser goes first only for engagement counts or multi-page
  timelines.
- **Challenge pages are classified structurally.** Anubis, Gandalf, DogWAF and
  Cloudflare gates are detected from titles and notice elements, never from
  words inside a tweet, then cleared in a browser with cookies reused.
- **Per-capability health memory.** Timeline RSS, search RSS, Top search,
  rendered HTML and status pages are tracked separately per mirror. A search
  failure does not sink a working timeline, and a valid empty answer never
  counts as a failure.
- **One hard deadline.** Every call has a total time budget covering HTTP
  requests, chunked/slow responses and browser startup. Partial results are
  returned rather than hanging past the budget.
- **Recent and relevant modes.** Nitter exposes X's Latest tab as
  `f=tweets` and its Top/relevance tab as `f=top`; the toolkit passes
  `sort="latest"` or `sort="top"` through CLI, MCP and Python. Latest sorts
  newest-first; Top preserves the mirror's ranked order.
- **Results are verified.** Some mirrors ignore the query and answer with a
  generic timeline; every token of the query is checked before a tweet is
  accepted. Quotes, OR, negation and operators like `from:` are understood.
- **Direct status lookup with parallel fallback.** `get_tweet` sweeps up to
  eight public mirrors for `/<user>/status/<id>` in parallel, then checks
  mirror RSS feeds and a bounded browser pass. A known link still resolves when
  one mirror or one pool is down.
- **Honest diagnostics.** `search_metadata.instances_tried` says which mirror
  was tried, over which transport, its status and why it was dropped.

## Filters and ranking

Passed straight to Nitter's query string, server-side:

```bash
nitter-search --query "mars" --filter media --min-faves 100 --min-retweets 10
nitter-search --query "Claude" --sort top
```

| Filter | Flag | Notes |
|--------|------|-------|
| Ranking | `--sort latest\|top` | `latest` = newest (`f=tweets`, default); `top` = X relevance/engagement ranking (`f=top`) |
| Date range | `--since`, `--until` | `YYYY-MM-DD`, inclusive |
| Media | `--filter media` | images, video, GIFs |
| Links | `--filter links` | tweets containing URLs |
| Quotes | `--filter quotes` | quote tweets |
| Replies | `--filter replies` | reply tweets |
| Minimum likes | `--min-faves N` | |
| Minimum retweets | `--min-retweets N` | |
| Minimum replies | `--min-replies N` | |

Full parameter list: [docs/api.md](docs/api.md). Mirror behaviour and status
handling: [docs/nitter-instances.md](docs/nitter-instances.md).

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| `No matching distribution found for camoufox>=0.5.0` | The `[camoufox]` extra was requested from an index that does not carry 0.5.x | Install without the extra (`pip install -e .`); the Chrome and RSS fallbacks still work |
| `No usable browser` | No Camoufox payload, Chromium, or Chrome found | `camoufox fetch`, or `playwright install chromium`, or install Google Chrome |
| `Every instance failed` | All candidate mirrors refused | check `instances_tried[].error`, then pin a working one with `--instance` or `NITTER_INSTANCES` |
| Keyword search misses a known tweet | Mirrors may not index every status | fetch it with `get_tweet`, or pin a working mirror with `--instance` |
| Always `method: rss`, counts are `null` | RSS carries no engagement data | add `--stats` to use the browser path |

## Limits

- Public mirrors rate limit hard and several tracker hostnames can be aliases of
  one backend (the Teapawt pool shares one backend). Public status-page coverage
  can therefore be narrower than the host count suggests. A single call can
  return nothing; retry or pin another instance. Every call is bounded by
  `timeout` (25s in MCP, 30s in CLI).
- Some mirrors disable search entirely ("Search has been disabled due to abuse").
  Those are skipped and the timeline endpoints still work.
- Protected accounts, deleted tweets, and age-restricted media are unreachable.
- `sort="top"` uses X's own relevance/engagement ranking, not semantic search,
  so it can return older popular tweets. Mirror support for Top varies and is
  tracked separately from Latest in health memory.
- Some mirrors serve cached RSS search results that lag minutes or hours behind
  their HTML search. `sort="latest"` is sorted newest-first, but retry or pin
  another mirror if extremely fresh results matter.
- RSS returns the newest ~20 items. Ask for more and the browser path paginates.
- This scrapes public pages through third-party mirrors. Use it for research and
  monitoring at a human pace, not for bulk harvesting.

## Development

```bash
./run_tests.sh          # 409 offline tests, under two seconds
nitter-search --check   # live mirror health
```

Tests never touch the network: HTTP payloads come from `tests/fixtures/`,
captured from live instances, and browser calls are faked. Passing them proves
the fallback logic, not that any public mirror is alive today; use
`nitter-search --check` for live health. See [tests/TESTING.md](tests/TESTING.md)
for the fixture map and why v1's "73 passing tests" were passing without
testing anything.

Live smoke checks on 2026-12-20: `get_tweet` on
`https://x.com/Chenvi91/status/2134410562746679336?s=19` returned the tweet via
`xcopy.uk` in 2.04s and via the Teapawt pool (`xitter.gq`) in 0.36s; a keyword
timeline search returned through `nitter.cf` RSS in 2.62s. `search_tweets`
for "Claude" with `sort="top"` returned ranked results via `xcopy.uk` RSS in
0.29s, and `sort="latest"` returned newest-first results in 2.55s.

```
src/nitter_search/
├── urls.py        URL building and validation
├── parse.py       HTML/RSS parsing, counts, dates, page classification
├── query.py       local query matcher (quotes, OR, negation, operators)
├── instances.py   capability-aware discovery, health memory, probing
├── transport.py   http_get + BrowserSession (camoufox → chromium → chrome)
├── search.py      orchestration, deadlines and the result envelope
├── status.py      direct single-tweet lookup by status URL or id
├── mcp_server.py  stdio MCP server
└── cli.py         command line entry point
```

## License

MIT. See [LICENSE](LICENSE).

Built as an agent skill; the MCP server and CLI came later. Originally created
with [Hermes Agent](https://github.com/NousResearch/hermes-agent), rewritten for
v2 after public Nitter instances changed shape.
