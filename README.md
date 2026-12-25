<p align="center">
  <img src="assets/readme/hero.svg" width="100%" alt="nitter-search: public X/Twitter search without an API key, with latest and top ranking modes and known-link lookup, exposed as MCP tools, CLI and Python.">
</p>

<p align="center">
  <img alt="Python 3.9+" src="https://img.shields.io/badge/python-3.9%2B-1E2530?style=flat-square">
  <img alt="License MIT" src="https://img.shields.io/badge/license-MIT-1E2530?style=flat-square">
  <img alt="Tests 442 offline" src="https://img.shields.io/badge/tests-442%20offline-1E2530?style=flat-square">
  <img alt="MCP server" src="https://img.shields.io/badge/MCP-server-FF6B5E?style=flat-square">
  <img alt="CI" src="https://github.com/shivam2014/nitter-twitter-search/actions/workflows/ci.yml/badge.svg">
</p>

Public X/Twitter search without an API key. `nitter-search` works as an MCP
server, CLI and Python library. It merges two public Nitter trackers, ranks
mirrors by what actually works, sweeps RSS before touching a browser, and
keeps one deadline across every fallback. When a mirror dies, the call moves
on.

## What a run looks like

Trimmed from a live call (`search_tweets(query="Claude", limit=3, sort="latest")`):

```json
{
  "search_metadata": {
    "query": "Claude",
    "sort": "latest",
    "mirror_used": "https://xcopy.uk",
    "method": "rss",
    "status": "ok",
    "total": 3,
    "error": null,
    "instances_tried": [
      {"url": "https://xcopy.uk", "ok": true, "method": "rss", "status": "ok", "error": null, "tweets": 28}
    ]
  },
  "tweets": [
    {
      "id": "2136204809133003123",
      "url": "https://xcopy.uk/JBrowss/status/2136204809133003123#m",
      "text": "I’m using Claude and grok bot, having teams of sub agents work on this as much as I can afford",
      "date": "2026-12-24T20:58:09Z",
      "author": "JBrowss",
      "likes": null
    }
  ]
}
```

`method` says where the data came from: `rss` over plain HTTP, `browser` for a
rendered page with engagement counts, or `http` for a known status link. RSS
leaves counts `null`. `status`, `error` and `instances_tried` are the receipt:
read them before trusting an empty result. Every tweet carries `id`, `url`,
`text`, `date` (ISO 8601 UTC), `author`, `author_name`, `likes`, `replies`,
`retweets`, `views`, `is_retweet`, `retweeted_by`, `quote`, `pinned` and
`media` URLs.

## Why it holds up

<p align="center">
  <img src="assets/readme/flow.svg" width="100%" alt="Four stages: normalise the request, discover mirrors from two public trackers with a six hour cache and capability health, resolve over RSS first with a bounded browser fallback and one deadline, return verified tweets with instances_tried; get_tweet sweeps eight mirrors in parallel.">
</p>

- **Two trackers, per-capability health.** Mirrors are merged from `status.d420.de`
  and `status.d420.net` (different Nitter forks and pools), cached for six hours,
  filtered against known-dead hosts, and combined with verified seed mirrors.
  Timeline RSS, search RSS, Top search, rendered HTML and status pages are rated
  separately per mirror. `NITTER_INSTANCES` pins your own instance first.
- **RSS first, browser only when needed.** Timeline and search RSS answer over
  plain HTTP. Challenge pages (Anubis, Gandalf, DogWAF, Cloudflare) are detected
  structurally, never from words inside a tweet, and then handed to a bounded
  browser fallback. A browser goes first only for engagement counts or
  multi-page timelines.
- **One hard deadline.** Every call has a total time budget covering HTTP
  requests, slow or chunked responses and browser startup. Partial results are
  returned instead of hanging past the budget.
- **Recent and relevant modes.** `sort="latest"` maps to Nitter's `f=tweets`
  and returns newest first. `sort="top"` maps to `f=top` and keeps X's
  relevance/engagement order. Both work through MCP, CLI and Python.
- **Results are verified.** Some mirrors ignore the query and return a generic
  timeline. Matching tweets are checked before they are accepted, including
  quoted phrases, OR, negation and operators such as `from:`.
- **Known links resolve directly.** `get_tweet` sweeps up to eight mirrors for
  `/<user>/status/<id>` in parallel, then checks mirror RSS feeds, then runs a
  bounded browser pass. It returns only the requested ID, including when the
  post contains just media or an X Article.
- **Honest diagnostics.** `instances_tried` records the transport, status,
  tweet count and failure reason for each mirror that was tried.

## Install

Requires Python 3.9+.

```bash
git clone https://github.com/shivam2014/nitter-twitter-search.git
cd nitter-twitter-search
python3 -m pip install -e .
```

This installs two commands: `nitter-search` (CLI) and `nitter-search-mcp`
(stdio MCP server). If `pip` is blocked by an externally managed Python, use a
virtualenv or `uv tool install`.

Browser fallback uses Playwright Chromium or an installed Google Chrome.
Camoufox is optional, for mirrors that fingerprint stock browsers:

```bash
python3 -m pip install -e '.[camoufox]' && camoufox fetch
```

The tool still works without Camoufox. RSS and HTTP paths need no browser, and
browser fallback degrades to Playwright Chromium, then Chrome.

### Homebrew

On macOS or Linux:

```bash
brew tap shivam2014/tap
brew install nitter-search
```

This installs the `nitter-search` CLI and `nitter-search-mcp` server. Browser
fallback still uses Playwright Chromium or an installed Google Chrome; the
formula caveats show how to add them. The tap checks for new releases hourly
and updates its formula, so the main repo needs no tap token.

## Use

To request original-size photos in `media`, set `original_images=true` on the
`get_tweet`, `search_tweets` or `user_tweets` MCP tool. In Python, pass
`original_images=True` to `get_tweet` or `search_tweets`. For CLI searches and
timelines, use `nitter-search --user NASA --original-images`.

This changes photo URLs such as `…/media/abc.jpg?name=small&format=webp` to
`…/media/abc.jpg?name=orig`. It leaves video thumbnails and cards alone.
The option is off by default and never downloads the images.

### MCP tools

Register `nitter-search-mcp` as a local stdio server named `nitter`. There is no
API key, account, URL or environment variable to configure.

| Tool | Use it for |
|------|------------|
| `search_tweets` | Keyword, date, filter and ranking search. `sort="latest"` returns newest; `sort="top"` returns X relevance. |
| `get_tweet` | One tweet from an X/Nitter status URL or id. |
| `user_tweets` | A user's recent timeline. |
| `list_nitter_instances` | The mirror list; `probe=true` tests live feeds. |

The server's instructions also tell agents to use `search_tweets` alongside
their web search tool for research, news, opinions and current events: once
with `sort="top"` for relevance, once with `sort="latest"` for recency, then
merge the results.

Standard config for hosts that read `mcpServers` (Claude Desktop, Cursor,
Windsurf, Cline and most others):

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

If the host cannot find the command, use the absolute path from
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
for a local server only in the current project.

</details>

<details>
<summary>Codex</summary>

```bash
codex mcp add nitter -- nitter-search-mcp
```

Or edit `~/.codex/config.toml`:

```toml
[mcp_servers.nitter]
command = "nitter-search-mcp"
```

Start Codex and run `/mcp` to confirm the server and tools appear.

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
<summary>Claude Desktop, Cursor, VS Code, Windsurf and others</summary>

- **Claude Desktop:** add the standard `mcpServers` block to
  `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS),
  `%APPDATA%\Claude\claude_desktop_config.json` (Windows) or
  `~/.config/Claude/claude_desktop_config.json` (Linux), then restart.
- **Cursor:** add the standard block to `~/.cursor/mcp.json` (global) or
  `.cursor/mcp.json` (project), then reload MCP servers in Cursor Settings.
- **VS Code:** create `.vscode/mcp.json` with
  `{"servers":{"nitter":{"type":"stdio","command":"nitter-search-mcp"}}}`, or run
  `code --add-mcp '{"name":"nitter","command":"nitter-search-mcp"}'`.
- **Windsurf:** add the standard block to
  `~/.codeium/windsurf/mcp_config.json` and refresh MCP servers.
- **Any other host:** use the standard block or the host's "add stdio MCP
  server" UI with command `nitter-search-mcp` and no arguments. Some hosts use a
  different top-level key or require `"type": "stdio"`; keep `command`/`args` the
  same.

</details>

<details>
<summary>For agents: install and register automatically</summary>

If a user asks you to install or enable this toolkit:

1. Check `command -v nitter-search-mcp` on macOS/Linux, or
   `where nitter-search-mcp` on Windows.
2. If missing, install it:

   ```bash
   git clone https://github.com/shivam2014/nitter-twitter-search.git \
     ~/.local/share/nitter-twitter-search
   python3 -m pip install -e ~/.local/share/nitter-twitter-search
   ```

   Optional browser support:
   `python3 -m pip install -e "$HOME/.local/share/nitter-twitter-search[camoufox]" && camoufox fetch`.
   If `pip` is externally managed, use a virtualenv or `uv tool` and use that
   environment's `nitter-search-mcp` path.
3. Register a **stdio** MCP server named `nitter` in the harness you are
   running in, using its CLI or MCP config. Merge into existing config; do not
   overwrite other servers. Prefer the absolute path to `nitter-search-mcp` if
   the harness has a minimal `PATH`.
4. Reload or restart the MCP connection, then verify with
   `list_nitter_instances` and `get_tweet` on a known status URL. If the harness
   cannot change its own config, use the CLI or Python API and tell the user what
   to register.

Or paste this into an agent:

> Install and register the MCP server from
> https://github.com/shivam2014/nitter-twitter-search in this harness, then
> verify it with `list_nitter_instances`.

</details>

### CLI

```bash
nitter-search --user NASA --limit 5
nitter-search --user elonmusk --query tesla --since 2026-10-01
nitter-search --query "mars rover" --filter media --min-faves 100 --stats
nitter-search --query "Claude" --sort top     # X relevance (f=top)
nitter-search --query "Claude" --sort latest  # newest (f=tweets, default)
nitter-search --check                         # live mirror probe
```

`--text` prints one tweet per line, `--ndjson` emits one JSON object per line,
`--instance URL` pins a mirror, and `--timeout` sets the total budget (default
30 seconds). Output is JSON on stdout; diagnostics go to stderr.

| Exit code | Meaning |
|-----------|---------|
| `0` | Tweets returned |
| `1` | Every mirror failed |
| `2` | Protected or missing account |
| `3` | No results for that query or range |

### Python

```python
from nitter_search import search_tweets
from nitter_search.status import get_tweet

timeline = search_tweets(user="NASA", limit=10)
for tweet in timeline["tweets"]:
    print(tweet["date"], tweet["text"])

recent = search_tweets(query="Claude", limit=10, sort="latest")
relevant = search_tweets(query="Claude", limit=10, sort="top")

one = get_tweet("https://x.com/Chenvi91/status/2134410562746679336?s=19")
print(one["tweet"]["author"], one["tweet"]["text"])
```

When a status page has an X Article card, `get_tweet` follows its article
link on the same mirror within the original timeout. Read the title and
body from `tweet["article"]["title"]` and `tweet["article"]["text"]`.
The post's own `tweet["text"]` can be empty. If the body is unavailable,
the post and card title are still returned with `article.text` set to `null`.

### Agent skill

[`SKILL.md`](SKILL.md) documents the tool calls, result envelope, setup commands
and failure modes worth retrying. The MCP server is the same package, so both
paths share the same fallback logic.

## Filters and ranking

Passed straight to Nitter's query string, server-side:

```bash
nitter-search --query "mars" --filter media --min-faves 100 --min-retweets 10
nitter-search --query "Claude" --sort top
```

| Option | Flag | Notes |
|--------|------|-------|
| Ranking | `--sort latest\|top` | `latest` = newest (`f=tweets`, default); `top` = X relevance/engagement (`f=top`) |
| Date range | `--since`, `--until` | `YYYY-MM-DD`, inclusive |
| Media | `--filter media` | images, video, GIFs |
| Links | `--filter links` | tweets containing URLs |
| Quotes | `--filter quotes` | quote tweets |
| Replies | `--filter replies` | reply tweets |
| Minimum likes | `--min-faves N` | |
| Minimum retweets | `--min-retweets N` | |
| Minimum replies | `--min-replies N` | |

Full parameter list: [docs/api.md](docs/api.md). Mirror behaviour:
[docs/nitter-instances.md](docs/nitter-instances.md). Filter reference:
[docs/filters-reference.md](docs/filters-reference.md).

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| `Every instance failed` | All candidate mirrors refused | Read `instances_tried[].error`, then pin a mirror with `--instance` or `NITTER_INSTANCES` |
| Keyword search misses a known tweet | Mirrors may not index every status | Fetch it with `get_tweet` |
| `No usable browser` | Browser fallback is unavailable | `playwright install chromium`, install Google Chrome, or `pip install -e '.[camoufox]' && camoufox fetch` |
| Counts are `null` | RSS carries no engagement data | Add `--stats` / `with_stats=True` to use the browser path |
| `No matching distribution found for camoufox` | Your package index lacks the optional extra | Install without it; RSS, Chromium and Chrome fallbacks still work |

## Limits

- Public mirrors rate limit hard, and several tracker hostnames can be aliases
  of one backend (the Teapawt pool shares one backend). Coverage can be narrower
  than the host count suggests. Every call is bounded by `timeout` (25s in MCP,
  30s in CLI).
- Some mirrors disable search entirely. Those are skipped; timeline endpoints
  may still work.
- Protected accounts, deleted tweets and age-restricted media are unreachable.
- `sort="top"` is X's relevance/engagement ranking, not semantic search, so it
  can rank older popular tweets above new ones. Mirror support varies and is
  tracked separately from Latest.
- Some mirrors serve cached RSS results that lag behind their HTML search.
  `sort="latest"` returns newest-first, but retry or pin another mirror if
  freshness matters.
- RSS returns the newest ~20 items; ask for more and the browser path paginates.
- Camoufox is an optional backend and does not guarantee every challenge clears.
- Use this for research and monitoring at a human pace, not bulk harvesting.

## Development

```bash
./run_tests.sh          # 442 offline tests, under two seconds
nitter-search --check   # live mirror health
```

Tests never touch the network: HTTP payloads come from `tests/fixtures/`,
captured from live instances, and browser calls are faked. Passing them proves
the fallback logic, not that any public mirror is alive today. See
[tests/TESTING.md](tests/TESTING.md) for the fixture map.

CI runs the suite on Python 3.9 through 3.13 for every push and pull request.
To cut a release, update the version in `pyproject.toml` and
`src/nitter_search/__init__.py`, commit it, then push a matching tag:

```bash
git tag v2.1.0
git push origin v2.1.0
```

The release workflow tests the tag, builds the wheel and sdist, checks them
with Twine, and publishes a GitHub Release with generated notes and
`SHA256SUMS`. A tag that does not match the package version fails the workflow.
The separate Homebrew tap checks for the latest release hourly and updates its
formula without needing a token in this repository.

Live checks in December 2026: `search_tweets(query="Claude", limit=3)` returned
in 1.8 seconds for `sort="latest"` and 1.2 seconds for `sort="top"`, both via
`xcopy.uk` RSS. `get_tweet` on a known status URL returned via `xitter.cf` HTTP
in 2.2 seconds, and parallel fallback resolved links when earlier mirrors were
challenged or rate limited.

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

Originally built as an agent skill with [Hermes Agent](https://github.com/NousResearch/hermes-agent); the MCP server, CLI, Python API and direct status lookup were added as the project grew.
