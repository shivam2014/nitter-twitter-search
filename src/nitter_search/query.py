"""Local query parsing and verification for tweets returned by mirrors.

Some Nitter mirrors ignore the search query and answer with an unfiltered
timeline, and others apply operators differently.  This module implements the
small, predictable subset of query semantics needed to verify a tweet locally:

* whitespace-separated terms are ANDed and matched as case-insensitive
  substrings;
* ``"quoted phrases"`` match a contiguous substring;
* standalone ``OR`` (surrounded by whitespace) separates alternatives, with
  AND semantics inside each alternative;
* a leading ``-`` negates an unquoted term or a quoted phrase;
* server-side operators such as ``from:user`` or ``since:2026-01-01`` are
  ignored, because they are filters applied by the mirror, not tweet text.

The implementation uses only the standard library and has no imports from the
rest of :mod:`nitter_search`, so it is safe to import from any layer.
"""

from __future__ import annotations

import re
from typing import Dict, List, Literal, Optional, Tuple, Union

#: Server-side Nitter/Twitter search operators.  A token beginning with any of
#: these prefixes is a filter for the server, not literal tweet text.
OPERATOR_PREFIXES = (
    "from:",
    "to:",
    "since:",
    "until:",
    "filter:",
    "lang:",
    "min_faves:",
    "min_retweets:",
    "min_replies:",
    "max_faves:",
    "max_retweets:",
    "max_replies:",
    "near:",
    "within_time:",
    "include:",
    "exclude:",
    "url:",
)

#: One parsed alternative: ``[(term, negated), ...]`` with terms lowercased.
Alternative = List[Tuple[str, bool]]
_Token = Union[Tuple[Literal["or", "op"]], Tuple[Literal["term"], str, bool]]


def _is_operator(token: str) -> bool:
    """True when ``token`` is one of the server-side search filters."""
    lowered = token.lower()
    return any(lowered.startswith(prefix) for prefix in OPERATOR_PREFIXES)


def _read_phrase(query: str, start: int) -> Tuple[str, int]:
    """Read a double-quoted phrase starting just after its opening quote.

    Returns ``(content, next_index)``.  An unterminated quote consumes the rest
    of the query instead of raising.  Backslash escapes are accepted only for
    ``\\"`` and ``\\\\`` so other backslashes (such as Windows paths) survive.
    """
    chars: List[str] = []
    index = start
    length = len(query)
    while index < length:
        char = query[index]
        if char == "\\" and index + 1 < length and query[index + 1] in ('"', "\\"):
            chars.append(query[index + 1])
            index += 2
            continue
        if char == '"':
            return "".join(chars), index + 1
        chars.append(char)
        index += 1
    return "".join(chars), index


def _tokenize(query: str) -> List[_Token]:
    """Turn a query string into ``("or",)``, ``("op",)`` or ``("term", text, negated)``.

    Never raises: malformed quotes are treated as an unterminated phrase, and
    stray punctuation is kept as a literal substring.
    """
    tokens: List[_Token] = []
    index = 0
    length = len(query)

    while index < length:
        while index < length and query[index].isspace():
            index += 1
        if index >= length:
            break

        token_start = index
        negated = False
        if (
            query[index] == "-"
            and index + 1 < length
            and not query[index + 1].isspace()
        ):
            negated = True
            index += 1

        if index < length and query[index] == '"':
            content, index = _read_phrase(query, index + 1)
            content = content.strip().lower()
            if content:
                tokens.append(("term", content, negated))
            continue

        chunk_start = index
        while (
            index < length
            and not query[index].isspace()
            and query[index] != '"'
        ):
            index += 1
        raw = query[chunk_start:index]

        if not raw:
            # A quote begins a new phrase on the next loop iteration.
            continue

        # An operator with a quoted value such as from:"foo bar" swallows the
        # whole value, including any spaces inside the quotes.
        if _is_operator(raw) and raw.endswith(":") and index < length and query[index] == '"':
            _, index = _read_phrase(query, index + 1)
            tokens.append(("op",))
            continue

        lowered = raw.lower()
        if (
            not negated
            and lowered == "or"
            and token_start > 0
            and index < length
            and query[token_start - 1].isspace()
            and query[index].isspace()
        ):
            tokens.append(("or",))
            continue

        if _is_operator(raw):
            # Server-side operator (from:, since:, filter:, ...), not text.
            tokens.append(("op",))
            continue

        tokens.append(("term", lowered, negated))

    return tokens


def parse_query(query: Optional[str]) -> List[Alternative]:
    """Parse ``query`` into a list of alternatives with ANDed clauses.

    Each alternative is a list of ``(term, negated)`` pairs.  Terms are
    lowercased.  An empty or whitespace-only query yields an empty list; a
    query containing only operators yields one empty alternative, which
    matches every tweet.
    """
    if query is None:
        return []
    text = str(query)
    if not text.strip():
        return []

    alternatives: List[Alternative] = [[]]
    # Whether an alternative contained any real query token at all.  An
    # alternative made only of operators still matches everything (no positive
    # terms and no negations), while a placeholder created by a leading,
    # trailing or repeated OR is dropped as malformed syntax.
    touched: List[bool] = [False]
    for token in _tokenize(text):
        if token[0] == "or":
            alternatives.append([])
            touched.append(False)
        elif token[0] == "op":
            touched[-1] = True
        else:
            _, term, negated = token
            alternatives[-1].append((term, bool(negated)))
            touched[-1] = True

    kept = [
        alternative
        for alternative, had_token in zip(alternatives, touched)
        if alternative or had_token
    ]
    if kept:
        return kept
    return [[]]


_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _raw_tokens(text: str) -> List[str]:
    """Split ``text`` into raw tokens, keeping quoted phrases intact."""
    tokens: List[str] = []
    index = 0
    length = len(text)
    while index < length:
        while index < length and text[index].isspace():
            index += 1
        if index >= length:
            break
        start = index
        if text[index] == "-" and index + 1 < length and text[index + 1] == '"':
            _, end = _read_phrase(text, index + 2)
            tokens.append(text[start:end])
            index = end
            continue
        if text[index] == '"':
            _, index = _read_phrase(text, index + 1)
            tokens.append(text[start:index])
            continue
        while index < length and not text[index].isspace() and text[index] != '"':
            index += 1
        raw = text[start:index]
        if not raw:
            continue
        if _is_operator(raw) and raw.endswith(":") and index < length and text[index] == '"':
            _, end = _read_phrase(text, index + 1)
            raw = text[start:end]
            index = end
        tokens.append(raw)
    return tokens


def extract_search_operators(
    query: Optional[str], *, extract_from: bool = True
) -> Tuple[Optional[str], Dict[str, str]]:
    """Split server-side ``from:``/``since:``/``until:`` filters from a query.

    Returns ``(remaining_query, operators)``.  Only valid usernames and
    ``YYYY-MM-DD`` dates are extracted; anything else stays in the query so
    the server and the local matcher keep their existing behaviour.  Quoted
    phrases are preserved verbatim and never treated as operators.  Queries
    with a standalone ``OR`` are left untouched because moving an operator
    into URL parameters would change which alternative it applies to.
    """
    if query is None:
        return None, {}
    text = str(query)
    if not text.strip():
        return None, {}

    tokens = _raw_tokens(text)
    if any(token.lower() == "or" for token in tokens):
        return text.strip() or None, {}

    kept: List[str] = []
    operators: Dict[str, str] = {}
    for raw in tokens:
        lowered = raw.lower()
        if not raw.startswith("-"):
            if extract_from and lowered.startswith("from:") and "from" not in operators:
                handle = raw[5:].strip().lstrip("@")
                if _USERNAME_RE.match(handle):
                    operators["from"] = handle
                    continue
            if lowered.startswith("since:") and "since" not in operators:
                value = raw[6:].strip()
                if _DATE_RE.match(value):
                    operators["since"] = value
                    continue
            if lowered.startswith("until:") and "until" not in operators:
                value = raw[6:].strip()
                if _DATE_RE.match(value):
                    operators["until"] = value
                    continue
        kept.append(raw)

    if not operators:
        return text.strip() or None, {}
    remaining = " ".join(kept).strip()
    return (remaining or None), operators


def split_username_query(query: Optional[str]) -> Optional[Tuple[str, Optional[str]]]:
    """Return ``(username, remaining_query)`` when a query leads with a handle.

    A query is treated as handle-led when it starts with ``@``, or its first
    token looks like a handle rather than a short keyword: mixed case,
    underscore or digits, or a long lowercase handle.  This keeps ordinary
    keyword searches such as ``mars rover`` or ``Claude`` global while making
    queries like ``chanoncharts`` and ``ChanOnCharts RS`` user-scoped.
    """
    if query is None:
        return None
    text = str(query)
    if not text.strip():
        return None
    tokens = _raw_tokens(text)
    if not tokens:
        return None
    if any(token.lower() == "or" for token in tokens):
        return None
    if any(_is_operator(token) for token in tokens):
        return None
    first_token = tokens[0]
    if first_token.startswith("-") or first_token.startswith('"'):
        return None
    explicit = first_token.startswith("@")
    handle = first_token[1:] if explicit else first_token
    if not _USERNAME_RE.match(handle):
        return None
    if not explicit:
        has_upper = any(character.isupper() for character in handle)
        has_digit = any(character.isdigit() for character in handle)
        has_underscore = "_" in handle
        all_lower_letters = handle.isalpha() and handle.islower()
        if len(tokens) == 1:
            if not (
                (all_lower_letters and len(handle) >= 11)
                or (has_upper and not has_digit and not has_underscore and len(handle) >= 10)
            ):
                return None
        else:
            if not (
                has_upper
                or has_digit
                or has_underscore
                or (all_lower_letters and len(handle) >= 11)
            ):
                return None
    remaining = " ".join(tokens[1:]).strip() or None
    return handle, remaining


def _alternative_matches(haystack: str, alternative: Alternative) -> bool:
    for term, negated in alternative:
        present = term in haystack
        if negated:
            if present:
                return False
        elif not present:
            return False
    return True


def matches_query(text: str, query: Optional[str]) -> bool:
    """Return True when ``text`` satisfies the local semantics of ``query``.

    Empty/``None`` queries always match.  Matching is case-insensitive and
    substring-based.  The function never raises on malformed queries.
    """
    if query is None:
        return True
    query_text = str(query)
    if not query_text.strip():
        return True

    alternatives = parse_query(query_text)
    if not alternatives:
        return True

    haystack = ("" if text is None else str(text)).lower()
    for alternative in alternatives:
        if _alternative_matches(haystack, alternative):
            return True
    return False


__all__ = [
    "OPERATOR_PREFIXES",
    "extract_search_operators",
    "matches_query",
    "parse_query",
    "split_username_query",
]
