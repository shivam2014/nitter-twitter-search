"""Local query matcher semantics and malformed-input handling."""

import pytest

from nitter_search.query import (
    extract_search_operators,
    matches_query,
    parse_query,
    split_username_query,
)


class TestPlainTerms:
    def test_single_term_substring(self):
        assert matches_query("Check this post", "this")
        assert matches_query("Check this post", "his p")
        assert not matches_query("Check this post", "that")

    def test_terms_are_anded(self):
        assert matches_query("Mars rover landed safely", "mars rover")
        assert not matches_query("Mars rover landed safely", "mars helicopter")

    def test_case_insensitive(self):
        assert matches_query("Check 3uFPSync now", "3ufpsync")
        assert matches_query("3ufpsync is great", "3uFPSync")
        assert matches_query("Cats AND Dogs", "cats and dogs")
        assert matches_query("cats and dogs", "CATS AND DOGS")

    def test_alphanumeric_and_mixed(self):
        assert matches_query("Release v2.0.1 of 3uFPSync", "v2.0.1")
        assert matches_query("Release v2.0.1 of 3uFPSync", "3uFPSync v2.0.1")

    def test_empty_query_matches_everything(self):
        for query in (None, "", "   ", "\t\n"):
            assert matches_query("anything", query) is True

    def test_none_text_is_treated_as_empty(self):
        assert matches_query(None, "hello") is False
        assert matches_query(None, "") is True
        assert matches_query(None, None) is True


class TestQuotedPhrases:
    def test_phrase_is_contiguous(self):
        text = "The quick brown fox jumps"
        assert matches_query(text, '"quick brown"')
        assert not matches_query(text, '"quick fox"')
        assert not matches_query(text, '"brown quick"')

    def test_phrase_is_case_insensitive(self):
        assert matches_query("The Quick Brown Fox", '"quick brown"')

    def test_phrase_combines_with_terms(self):
        text = "The quick brown fox jumps"
        assert matches_query(text, 'fox "quick brown"')
        assert not matches_query(text, 'dog "quick brown"')

    def test_unquoted_words_do_not_need_to_be_contiguous(self):
        text = "quick red brown"
        assert matches_query(text, "quick brown")
        assert not matches_query(text, '"quick brown"')

    def test_empty_quotes_are_ignored(self):
        assert matches_query("anything", '""')
        assert matches_query("anything at all", '"" "at all"')

    def test_backslash_escaped_quote_inside_phrase(self):
        assert matches_query('say "hello" loudly', r'"say \"hello\" loudly"')
        assert matches_query(r"C:\temp\file", r'"C:\temp\file"')

    def test_malformed_quotes_never_raise(self):
        assert matches_query("hello world", 'hello "world') is True
        assert matches_query("hello world", 'hello "world extra') is False
        assert matches_query("hello world", '"hello world') is True
        assert matches_query("hello world", 'hello world"') is True
        assert matches_query("hello world", '"') is True
        assert matches_query("hello world", '""""') is True
        assert matches_query("hello world", 'hello \\"') is False
        assert isinstance(matches_query("hello world", "hello\\"), bool)
        assert isinstance(matches_query("hello world", 'world\\'), bool)

    def test_unterminated_negated_phrase(self):
        assert matches_query("hello world", '-"world') is False
        assert matches_query("hello there", '-"world') is True


class TestOrAlternatives:
    def test_basic_or(self):
        assert matches_query("I love cats", "cats OR dogs")
        assert matches_query("I love dogs", "cats OR dogs")
        assert not matches_query("I love birds", "cats OR dogs")

    def test_lowercase_or_and_multiple_alternatives(self):
        assert matches_query("I love cats", "cats or dogs or birds")
        assert matches_query("I love dogs", "cats OR dogs OR birds")
        assert matches_query("I love birds", "cats or dogs or birds")
        assert not matches_query("I love fish", "cats OR dogs OR birds")

    def test_or_with_quoted_phrases(self):
        assert matches_query("foo bar", '"foo bar" OR baz')
        assert matches_query("baz", '"foo bar" OR baz')
        assert not matches_query("foo", '"foo bar" OR baz')

    def test_each_alternative_keeps_and_semantics(self):
        query = "cats dogs OR birds"
        assert matches_query("cats and dogs", query)
        assert matches_query("birds", query)
        assert not matches_query("cats only", query)
        assert not matches_query("dogs only", query)

    def test_word_containing_or_is_not_split(self):
        assert matches_query("an orange cat", "orange") is True
        assert not matches_query("an or ange cat", "orange")
        assert matches_query("an orange cat", "orange OR banana") is True
        assert matches_query("for more information", "for more")
        assert matches_query("ORCA pod", "orca")
        assert matches_query("world", "world")

    def test_phrase_containing_or_is_not_split(self):
        assert matches_query("either this or that", '"this or that"')
        assert matches_query("this or that", '"this or that"')
        assert not matches_query("this only", '"this or that"')

    def test_or_must_be_standalone_surrounded_by_spaces(self):
        assert matches_query("word", "word")
        assert not matches_query("cats", "cats OR")
        assert matches_query("cats OR", "cats OR")
        assert matches_query("or cats", "OR cats")
        assert not matches_query("cats", "OR cats")
        assert matches_query("or cats", '"or" cats')

    def test_or_edges_and_consecutive_or_do_not_crash(self):
        assert matches_query("cats", "cats OR") is False
        assert matches_query("cats", "cats OR ") is True
        assert matches_query("cats", " OR cats") is True
        assert matches_query("cats", "cats OR OR dogs") is True
        assert matches_query("fish", "cats OR ") is False

    def test_or_combines_with_negation(self):
        query = "cats -dogs OR birds"
        assert matches_query("cats", query)
        assert not matches_query("cats and dogs", query)
        assert matches_query("birds and dogs", query)


class TestNegation:
    def test_negated_term(self):
        assert matches_query("hello world", "hello -spam")
        assert not matches_query("hello spam world", "hello -spam")
        assert matches_query("hello SPAM world", "hello -SPAM") is False

    def test_negated_phrase(self):
        assert matches_query("hello world", '-"foo bar"')
        assert not matches_query("hello foo bar world", '-"foo bar"')
        assert matches_query("hello foo baz bar", '-"foo bar"')

    def test_negated_phrase_handles_case_and_punctuation(self):
        assert not matches_query("No Spam, thanks", '-"spam, thanks"')

    def test_only_negation_matches_everything_without_it(self):
        assert matches_query("hello", "-spam")
        assert not matches_query("hello spam", "-spam")

    def test_internal_hyphen_is_not_negation(self):
        assert matches_query("well-known fact", "well-known")
        assert matches_query("e-mail address", "e-mail")
        assert not matches_query("well known", "well-known")

    def test_double_negation_and_bare_dash_do_not_crash(self):
        assert isinstance(matches_query("hello", "--spam"), bool)
        assert matches_query("anything", "-") is False
        assert matches_query("a-b", "-") is True


class TestOperators:
    def test_from_operator_is_ignored_for_text(self):
        text = (
            "牛逼了这次！不用开发者账号，不用越狱，能给 iPhone 永久签名已下架 App！"
            "有人反向了 3uTools 的 FairPlay 凭证同步协议，做了一个 Python 脚本 3uFPSync"
        )
        assert matches_query(text, "from:qwerty__cs 3uFPSync") is True
        assert matches_query(text, "from:qwerty__cs 3ufpsync") is True

    @pytest.mark.parametrize(
        "operator",
        [
            "from:qwerty__cs",
            "to:someone",
            "since:2026-12-01",
            "until:2026-12-31",
            "filter:media",
            "filter:links",
            "lang:en",
            "min_faves:10",
            "min_retweets:2",
            "min_replies:1",
            "max_faves:100",
            "max_retweets:50",
            "max_replies:20",
            "near:London",
            "within_time:7d",
            "include:foo",
            "exclude:bar",
            "url:https://example.com/a",
        ],
    )
    def test_all_supported_operators_are_ignored(self, operator):
        assert matches_query("plain tweet text", operator) is True
        assert matches_query("plain tweet text", f"{operator} hello") is False
        assert matches_query("plain tweet text", f"{operator} plain") is True

    def test_operator_only_query_matches_everything(self):
        assert matches_query("nothing special", "from:qwerty__cs since:2026-12-01")
        assert matches_query("", "from:qwerty__cs since:2026-12-01 min_faves:5")

    def test_operator_prefixes_are_case_insensitive(self):
        assert matches_query("3uFPSync", "FROM:qwerty__cs 3uFPSync")

    def test_bare_from_is_not_ignored(self):
        assert matches_query("from the top", "from") is True
        assert matches_query("from the top", "from:user") is True
        assert matches_query("to the top", "from") is False
        assert matches_query("from", "from user") is False
        assert matches_query("from user", "from user") is True

    def test_unknown_colon_token_is_literal_text(self):
        assert matches_query("meeting at 12:30", "12:30")
        assert matches_query("color:red", "color:red") is True
        assert matches_query("color: red", "color:red") is False
        assert matches_query("nothing", "color:red") is False

    def test_operator_with_quoted_value_is_ignored(self):
        assert matches_query("hello world", 'from:"foo bar" hello') is True
        assert matches_query("hello world", 'from:"foo bar" missing') is False

    def test_quoted_operator_text_is_not_a_server_operator(self):
        assert matches_query("say from:user here", '"from:user"')
        assert not matches_query("say hello here", '"from:user"')

    def test_operator_alone_does_not_satisfy_positive_term_elsewhere(self):
        assert matches_query("3uFPSync", "from:qwerty__cs 3uFPSync") is True
        assert matches_query("other text", "from:qwerty__cs 3uFPSync") is False

    def test_operator_with_negation(self):
        assert matches_query("hello", "from:user hello -spam") is True
        assert matches_query("hello spam", "from:user hello -spam") is False
        assert matches_query("hello", "-from:user") is True

    def test_operator_only_alternative_matches_everything(self):
        # After removing the operator the alternative has no positive terms
        # and no negations, so it passes by the same rule as a bare operator
        # query, even when combined with another alternative via OR.
        assert matches_query("anything", "from:user OR cats") is True
        assert matches_query("anything", "cats OR from:user") is True
        assert matches_query("cats", "from:user OR cats") is True


class TestMentionsAndHashtags:
    def test_mentions_and_hashtags_keep_symbols(self):
        text = "Thanks @NASA and #Mars team"
        assert matches_query(text, "@nasa #mars")
        assert matches_query("Thanks NASA and Mars team", "@nasa") is False
        assert matches_query("Thanks NASA and Mars team", "#mars") is False

    def test_symbol_terms_combine_with_phrases_and_negation(self):
        text = "@NASA says #mars is great"
        assert matches_query(text, '#mars -"is bad"')
        assert not matches_query("#mars is bad", '#mars -"is bad"')

    def test_empty_symbol_terms_do_not_crash(self):
        assert isinstance(matches_query("@", "@"), bool)
        assert isinstance(matches_query("#", "#"), bool)


class TestPunctuation:
    def test_punctuation_is_part_of_term(self):
        assert matches_query("Hello, world!", "hello, world!")
        assert matches_query("Hello, world!", "hello,")
        assert not matches_query("Hello world", "world!")

    def test_common_symbols(self):
        assert matches_query("Use C++ and Rust (nightly)", "C++")
        assert matches_query("Use C++ and Rust (nightly)", "(nightly)")
        assert matches_query("100% done", "100%")

    def test_query_with_only_punctuation_does_not_crash(self):
        assert matches_query("hello", "!!!") is False
        assert matches_query("hello !!!", "!!!") is True
        assert matches_query("hello", "") is True


class TestUnicodeAndCjk:
    def test_cjk_terms(self):
        text = "牛逼了这次！能给 iPhone 永久签名已下架 App"
        assert matches_query(text, "永久签名")
        assert matches_query(text, "iPhone 永久签名")
        assert matches_query(text, "永久签名 已下架")
        assert not matches_query(text, "永久签名 未下架")

    def test_cjk_quoted_phrase(self):
        text = "从零开号到订阅成功"
        assert matches_query(text, '"开号到订阅"')
        assert not matches_query(text, '"开号到成功"')
        assert matches_query(text, '"订阅成功" -"封号退款"')

    def test_emoji(self):
        text = "Launch day 🚀 is here 🎉"
        assert matches_query(text, "🚀")
        assert matches_query(text, "launch 🚀 here")
        assert matches_query(text, '"day 🚀 is"')
        assert not matches_query(text, "🔥")

    def test_mixed_scripts(self):
        text = "3uFPSync：永久签名 iOS App 🚀"
        assert matches_query(text, "3ufpsync 永久签名 ios app")
        assert matches_query(text, '"fpsync：永久"')


class TestParseQuery:
    def test_parse_plain_terms(self):
        assert parse_query("Mars rover") == [[("mars", False), ("rover", False)]]

    def test_parse_negation_and_phrase(self):
        assert parse_query('-spam "Foo Bar"') == [
            [("spam", True), ("foo bar", False)]
        ]

    def test_parse_or_alternatives(self):
        assert parse_query("cats OR dogs") == [
            [("cats", False)],
            [("dogs", False)],
        ]

    def test_parse_ignores_operators(self):
        assert parse_query("from:qwerty__cs 3uFPSync") == [
            [("3ufpsync", False)]
        ]

    def test_parse_operator_only(self):
        assert parse_query("from:user since:2026-12-01") == [[]]

    def test_parse_empty(self):
        assert parse_query(None) == []
        assert parse_query("") == []
        assert parse_query("   ") == []


class TestNoCrashFuzz:
    @pytest.mark.parametrize(
        "query",
        [
            '"',
            '""',
            '"""',
            '-',
            '--',
            '-"',
            '"" OR',
            'OR ""',
            'from:',
            ':',
            ':::',
            'a OR OR b',
            '"unterminated phrase OR term',
            '-"unterminated phrase',
            "cats OR -dogs",
            "from:user OR cats",
            "\\",
            '"\\"',
            "\x00\x01",
            "🚀 OR 🎉",
        ],
    )
    def test_malformed_queries_return_bool(self, query):
        for text in ("", "cats", "dogs", "foo bar", "🚀 🎉", "from:user"):
            assert isinstance(matches_query(text, query), bool)


class TestExtractSearchOperators:
    def test_extracts_from_and_date_bounds(self):
        assert extract_search_operators(
            "from:chanoncharts since:2026-12-21 until:2026-12-24"
        ) == (
            None,
            {"from": "chanoncharts", "since": "2026-12-21", "until": "2026-12-24"},
        )

    def test_keeps_other_terms_and_quoted_phrases(self):
        assert extract_search_operators('from:chanoncharts "hello world" cats') == (
            '"hello world" cats',
            {"from": "chanoncharts"},
        )

    def test_or_queries_are_left_untouched(self):
        query = 'from:chanoncharts "hello world" OR cats'
        assert extract_search_operators(query) == (query, {})

    def test_quoted_operator_text_is_not_extracted(self):
        assert extract_search_operators('"from:user" hello') == (
            '"from:user" hello',
            {},
        )

    def test_can_leave_from_in_query(self):
        assert extract_search_operators(
            "from:chanoncharts hello", extract_from=False
        ) == ("from:chanoncharts hello", {})

    def test_invalid_dates_are_left_alone(self):
        assert extract_search_operators("since:yesterday hello") == (
            "since:yesterday hello",
            {},
        )

    def test_strips_at_sign_from_handle(self):
        assert extract_search_operators("from:@chanoncharts") == (
            None,
            {"from": "chanoncharts"},
        )


class TestSplitUsernameQuery:
    def test_bare_username(self):
        assert split_username_query("chanoncharts") == ("chanoncharts", None)
        assert split_username_query("ChanOnCharts") == ("ChanOnCharts", None)
        assert split_username_query("@ChanOnCharts") == ("ChanOnCharts", None)

    def test_username_with_terms(self):
        assert split_username_query("ChanOnCharts RS") == ("ChanOnCharts", "RS")
        assert split_username_query("chanoncharts varis setup") == (
            "chanoncharts",
            "varis setup",
        )

    def test_short_keyword_queries_stay_global(self):
        assert split_username_query("mars") is None
        assert split_username_query("Claude") is None
        assert split_username_query("mars rover") is None
        assert split_username_query("3uFPSync") is None

    def test_quoted_phrase_is_not_a_username(self):
        assert split_username_query('"ChanOnCharts" RS') is None

    def test_negated_quoted_phrase_is_preserved(self):
        assert split_username_query('chanoncharts -"RS setup"') == (
            "chanoncharts",
            '-"RS setup"',
        )

    def test_double_at_is_not_a_handle(self):
        assert split_username_query("@@chanoncharts") is None

    def test_operators_and_or_are_not_username_queries(self):
        assert split_username_query("from:chanoncharts RS") is None
        assert split_username_query("filter:media chanoncharts") is None
        assert split_username_query("chanoncharts OR cats") is None
        assert split_username_query("not-a-valid-handle") is None
        assert split_username_query("") is None
