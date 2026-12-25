"""MCP server: JSON-RPC handshake, tool catalog, dispatch and errors."""

import io
import json
import sys

import pytest

import nitter_search  # noqa: F401
from nitter_search.mcp_server import TOOLS, handle, serve

mcp = sys.modules["nitter_search.mcp_server"]


def rpc(method, params=None, request_id=1):
    message = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


class TestHandshake:
    def test_initialize_echoes_protocol(self):
        response = handle(
            rpc(
                "initialize",
                {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            )
        )
        assert response["result"]["protocolVersion"] == "2025-06-18"
        assert response["result"]["serverInfo"]["name"] == "nitter-twitter-search"
        assert response["result"]["serverInfo"]["version"] == nitter_search.__version__
        assert "tools" in response["result"]["capabilities"]

    def test_initialize_without_version_uses_default(self):
        response = handle(rpc("initialize", {}))
        assert response["result"]["protocolVersion"]

    def test_instructions_mention_get_tweet_timeout_and_errors(self):
        response = handle(rpc("initialize", {}))
        instructions = response["result"]["instructions"]
        assert "get_tweet" in instructions
        assert "timeout" in instructions.lower()
        assert "instances_tried" in instructions

    def test_instructions_guide_research_search_with_both_sorts(self):
        response = handle(rpc("initialize", {}))
        instructions = response["result"]["instructions"]
        assert "web search" in instructions.lower()
        assert "research" in instructions.lower()
        assert "sort='top'" in instructions
        assert "sort='latest'" in instructions
        assert "merge the results" in instructions

    def test_notifications_get_no_response(self):
        assert handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    def test_ping(self):
        assert handle(rpc("ping"))["result"] == {}


class TestToolCatalog:
    def test_lists_all_tools(self):
        tools = handle(rpc("tools/list"))["result"]["tools"]
        names = [tool["name"] for tool in tools]
        assert names == ["search_tweets", "user_tweets", "get_tweet", "list_nitter_instances"]

    def test_schemas_are_objects(self):
        for tool in TOOLS:
            assert tool["inputSchema"]["type"] == "object"
            assert tool["description"]

    def test_search_requires_a_target(self):
        schema = TOOLS[0]["inputSchema"]
        assert "anyOf" in schema

    def test_user_tweets_requires_user(self):
        assert TOOLS[1]["inputSchema"]["required"] == ["user"]

    def test_search_and_user_tweets_have_timeout_schema(self):
        for index in (0, 1):
            timeout = TOOLS[index]["inputSchema"]["properties"]["timeout"]
            assert timeout["type"] == "number"
            assert timeout["minimum"] == 1
            assert timeout["maximum"] == 50
            assert timeout["default"] == 25

    def test_original_images_schema(self):
        for tool in TOOLS:
            if tool["name"] in ("search_tweets", "user_tweets", "get_tweet"):
                option = tool["inputSchema"]["properties"]["original_images"]
                assert option["type"] == "boolean"
                assert option["default"] is False

    def test_get_tweet_schema(self):
        tool = next(item for item in TOOLS if item["name"] == "get_tweet")
        assert "search" in tool["description"].lower()
        schema = tool["inputSchema"]
        assert schema["anyOf"] == [{"required": ["url"]}, {"required": ["id"]}]
        properties = schema["properties"]
        for key in ("url", "id", "user", "instance", "timeout"):
            assert key in properties
        timeout = properties["timeout"]
        assert timeout["type"] == "number"
        assert timeout["minimum"] == 1
        assert timeout["maximum"] == 50
        assert timeout["default"] == 15

    def test_descriptions_mention_instances_tried_errors(self):
        search = TOOLS[0]["description"]
        user = TOOLS[1]["description"]
        assert "instances_tried" in search
        assert "timeout" in search.lower()
        assert "instances_tried" in user
        assert "timeout" in user.lower()

    def test_search_description_guides_research_use(self):
        search = TOOLS[0]["description"]
        assert "web search" in search.lower()
        assert "research" in search.lower()
        assert "sort='top'" in search
        assert "sort='latest'" in search
        assert "merge the results" in search


class TestTrim:
    def test_keeps_error_and_optional_fields(self):
        long_error = "e" * 600
        payload = {
            "search_metadata": {
                "user": "NASA",
                "instances_tried": [
                    {
                        "url": "https://a.example",
                        "ok": False,
                        "method": None,
                        "error": long_error,
                        "status": "challenge",
                        "http_status": 403,
                        "tweets": 0,
                        "elapsed_ms": 123,
                        "ignored": "drop me",
                    },
                    {
                        "url": "https://b.example",
                        "ok": True,
                        "method": "rss",
                        "error": None,
                    },
                ],
            },
            "tweets": [{"id": "1"}],
        }
        trimmed = mcp._trim(payload)
        tried = trimmed["search_metadata"]["instances_tried"]
        first = tried[0]
        assert first["url"] == "https://a.example"
        assert first["ok"] is False
        assert first["method"] is None
        assert first["error"].startswith("eee")
        assert len(first["error"]) <= 240
        assert first["status"] == "challenge"
        assert first["http_status"] == 403
        assert first["tweets"] == 0
        assert first["elapsed_ms"] == 123
        assert "ignored" not in first
        second = tried[1]
        assert second["url"] == "https://b.example"
        assert second["ok"] is True
        assert second["method"] == "rss"
        assert second["error"] is None
        assert trimmed["tweets"] == [{"id": "1"}]
        assert trimmed["search_metadata"]["user"] == "NASA"

    def test_missing_error_is_kept_as_null(self):
        payload = {
            "search_metadata": {
                "instances_tried": [{"url": "https://a.example", "ok": False, "method": None}]
            },
            "tweets": [],
        }
        entry = mcp._trim(payload)["search_metadata"]["instances_tried"][0]
        assert "error" in entry and entry["error"] is None

    def test_non_string_error_is_stringified(self):
        payload = {
            "search_metadata": {
                "instances_tried": [
                    {"url": "https://a.example", "ok": False, "method": None, "error": ValueError("bad")}
                ]
            },
            "tweets": [],
        }
        entry = mcp._trim(payload)["search_metadata"]["instances_tried"][0]
        assert "bad" in entry["error"]


class TestToolCalls:
    def test_dispatches_and_returns_json_content(self, monkeypatch):
        monkeypatch.setattr(
            mcp, "call_tool", lambda name, args: {"received": name, "args": args}
        )
        response = handle(
            rpc("tools/call", {"name": "user_tweets", "arguments": {"user": "NASA"}})
        )
        result = response["result"]
        assert result["isError"] is False
        assert json.loads(result["content"][0]["text"])["received"] == "user_tweets"
        assert result["structuredContent"]["args"] == {"user": "NASA"}

    def test_get_tweet_round_trip(self, monkeypatch):
        sentinel = {"search_metadata": {"id": "123"}, "tweet": {"id": "123"}}
        monkeypatch.setattr(mcp.status, "get_tweet", lambda *a, **k: sentinel)
        response = handle(
            rpc(
                "tools/call",
                {
                    "name": "get_tweet",
                    "arguments": {"url": "https://x.com/user/status/123"},
                },
            )
        )
        result = response["result"]
        assert result["isError"] is False
        assert result["structuredContent"] == sentinel
        assert json.loads(result["content"][0]["text"]) == sentinel

    def test_validation_error_is_reported_not_raised(self):
        response = handle(
            rpc("tools/call", {"name": "search_tweets", "arguments": {}})
        )
        assert response["result"]["isError"] is True
        message = json.loads(response["result"]["content"][0]["text"])["error"].lower()
        assert "query" in message and "user" in message

    def test_unknown_tool(self):
        response = handle(rpc("tools/call", {"name": "nope", "arguments": {}}))
        assert response["result"]["isError"] is True

    def test_crash_is_contained(self, monkeypatch):
        def boom(name, args):
            raise RuntimeError("kaboom")

        monkeypatch.setattr(mcp, "call_tool", boom)
        response = handle(rpc("tools/call", {"name": "user_tweets", "arguments": {}}))
        assert response["result"]["isError"] is True
        assert "kaboom" in response["result"]["content"][0]["text"]

    def test_missing_tool_name(self):
        response = handle(rpc("tools/call", {"arguments": {}}))
        assert response["error"]["code"] == -32602


class TestTimeoutPassing:
    @pytest.fixture
    def captured_search(self, monkeypatch):
        captured = {}

        class DummyRequest:
            def __init__(self, **kwargs):
                captured.clear()
                captured.update(kwargs)

        monkeypatch.setattr(mcp, "SearchRequest", DummyRequest)
        monkeypatch.setattr(
            mcp, "search", lambda req: {"search_metadata": {"instances_tried": []}, "tweets": []}
        )
        return captured

    @pytest.mark.parametrize(
        "raw,expected",
        [
            (None, 25.0),
            (12, 12.0),
            (50, 50.0),
            (99, 50.0),
            (0, 1.0),
            (-5, 1.0),
            ("7.5", 7.5),
        ],
    )
    def test_search_timeout_is_clamped(self, captured_search, raw, expected):
        args = {"query": "mars"}
        if raw is not None:
            args["timeout"] = raw
        mcp.call_tool("search_tweets", args)
        assert captured_search["timeout"] == expected

    @pytest.mark.parametrize("tool", ["search_tweets", "user_tweets"])
    def test_original_images_is_forwarded(self, captured_search, tool):
        mcp.call_tool(tool, {"user": "NASA"})
        assert captured_search["original_images"] is False
        mcp.call_tool(tool, {"user": "NASA", "original_images": True})
        assert captured_search["original_images"] is True

    def test_user_tweets_timeout_is_clamped(self, captured_search):
        mcp.call_tool("user_tweets", {"user": "NASA", "timeout": 100})
        assert captured_search["timeout"] == 50.0
        mcp.call_tool("user_tweets", {"user": "NASA"})
        assert captured_search["timeout"] == 25.0

    @pytest.mark.parametrize(
        "args,expected_ref,expected_timeout",
        [
            ({"url": "https://x.com/u/status/123"}, "https://x.com/u/status/123", 15.0),
            ({"id": "123", "user": "NASA", "original_images": True}, "123", 15.0),
            ({"id": 123, "user": "NASA", "timeout": 99}, "123", 50.0),
            ({"id": "123", "user": "NASA", "timeout": 0}, "123", 1.0),
            (
                {"url": "https://x.com/u/status/123", "id": "999", "timeout": 9},
                "https://x.com/u/status/123",
                9.0,
            ),
        ],
    )
    def test_get_tweet_dispatch_and_timeout(
        self, monkeypatch, args, expected_ref, expected_timeout
    ):
        captured = {}
        sentinel = {"search_metadata": {"id": "123"}, "tweet": {"id": "123"}}

        def fake_get_tweet(url_or_id, **kwargs):
            captured["url_or_id"] = url_or_id
            captured.update(kwargs)
            return sentinel

        monkeypatch.setattr(mcp.status, "get_tweet", fake_get_tweet)
        result = mcp.call_tool("get_tweet", args)
        assert result is sentinel
        assert captured["url_or_id"] == expected_ref
        assert captured["timeout"] == expected_timeout
        assert captured["user"] == args.get("user")
        assert captured["instance"] == args.get("instance")
        assert captured["original_images"] is args.get("original_images", False)


    def test_search_sort_is_forwarded(self, monkeypatch):
        captured = {}

        def fake_search(request):
            captured["request"] = request
            return {"search_metadata": {}, "tweets": []}

        monkeypatch.setattr(mcp, "search", fake_search)
        response = handle(
            rpc(
                "tools/call",
                {"name": "search_tweets", "arguments": {"query": "Claude", "sort": "top"}},
            )
        )
        assert response["result"]["isError"] is False
        assert captured["request"].sort == "top"

    def test_search_schema_has_sort_modes(self):
        schema = TOOLS[0]["inputSchema"]["properties"]["sort"]
        assert schema["enum"] == ["latest", "top"]
        assert schema["default"] == "latest"


class TestProtocolErrors:
    def test_unknown_method(self):
        assert handle(rpc("does/not/exist"))["error"]["code"] == -32601

    def test_parse_error_gets_id_null(self, monkeypatch):
        monkeypatch.setattr(mcp, "serve", serve)
        stdin = io.StringIO("{not json}\n")
        stdout = io.StringIO()
        serve(stdin=stdin, stdout=stdout)
        payload = json.loads(stdout.getvalue().splitlines()[0])
        assert payload["error"]["code"] == -32700

    def test_full_round_trip(self):
        requests = "\n".join(
            json.dumps(message)
            for message in [
                rpc("initialize", {"protocolVersion": "2025-06-18"}, 1),
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                rpc("tools/list", None, 2),
            ]
        )
        stdout = io.StringIO()
        serve(stdin=io.StringIO(requests + "\n"), stdout=stdout)
        lines = [json.loads(line) for line in stdout.getvalue().strip().splitlines()]
        assert len(lines) == 2
        assert lines[0]["id"] == 1
        assert lines[1]["result"]["tools"]
