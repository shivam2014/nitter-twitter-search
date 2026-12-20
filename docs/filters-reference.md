# Filter reference

Nitter accepts Twitter's advanced-search parameters in the URL. This package
exposes the ones that work reliably across mirrors.

## Dates

```bash
nitter-search --user NASA --since 2026-10-01 --until 2026-10-26
```

- Format is `YYYY-MM-DD`, validated before any request is made.
- Both bounds are inclusive; `until` behaves like Twitter's — the day itself is
  mostly excluded. Widen by a day when precision matters.
- `since` after `until` is rejected with a clear error.

## Content filters

```bash
nitter-search --query "mars" --filter media
nitter-search --query "mars" --filter links --filter quotes
```

| Value | Meaning |
|-------|---------|
| `media` | Tweets with images, video or GIFs |
| `links` | Tweets containing URLs |
| `quotes` | Quote tweets |
| `replies` | Reply tweets |
| `nativeretweets` | Native retweets |

Repeat `--filter` to combine. Unknown values are rejected rather than silently
dropped, so a typo cannot quietly widen your search.

## Ranking modes

```bash
nitter-search --query "claude" --sort latest   # newest tweets (f=tweets, default)
nitter-search --query "claude" --sort top      # X relevance/engagement (f=top)
```

`latest` maps to Nitter's Latest tab, sorted newest-first after verification.
`top` maps to X's Top ranking; the mirror's ranked order is preserved, so older
popular tweets can rank above newer ones. Mirror support for Top varies and is
tracked separately in health memory. Aliases `recent`/`newest` and
`relevant`/`relevance` are accepted.

## Engagement floors

```bash
nitter-search --query "mars" --min-faves 100 --min-retweets 10 --min-replies 5
```

These are applied by the mirror, not by the client, so they reduce what has to be
transferred and parsed. Negative values are rejected.

## What the client does on top

- Results are de-duplicated by status id.
- With `sort=latest` (default) results are sorted newest-first by `date`, with
  undated tweets last. With `sort=top` the mirror's relevance order is kept.
- `--exclude-replies` drops reply items from timeline results.
- `limit` is applied after ordering, so you get the top N for that mode.
- Local verification understands quoted phrases, OR, negation and operators
  such as `from:`; operators the mirror accepts are passed through in `q=`.

## What is not supported

- Operators a particular mirror drops or rejects. They are passed in `q=`, but
  mirror support for `filter:verified`, `lang:` and similar operators varies.
- Media download. `media` contains URLs; fetching them is left to the caller.
