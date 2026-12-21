"""Server-layer tests: direct verb calls through the MCP-registered functions,
plus one true end-to-end stdio JSON-RPC smoke test."""

import asyncio
import json
import os
import subprocess
import sys

import pytest

from nametag import server


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("NAMETAG_DB", str(tmp_path / "mcp.db"))
    server._store = None  # reset the singleton per test
    yield server.get_store()
    server._store.close()
    server._store = None


def test_verbs_roundtrip_through_server_functions(store):
    created = server.observe("telegram", "12345", context="test room")
    assert created["created"] is True
    hit = server.resolve("telegram", "12345")
    assert hit["uuid"] == created["uuid"]

    server.introduce("Ada", "human", platform="telegram", platform_id="12345")
    assert server.recall("Ada")["name"] == "Ada"

    assert server.note("Ada", "test note")["entity"]
    assert server.graduate("Ada", "familiar")["changed"] is True
    assert server.list_entities(relation="familiar")[0]["name"] == "Ada"

    server.observe("telegram", "999")
    e2 = server.resolve("telegram", "999")
    assert server.name(e2["uuid"], "k9")["changed"] is True
    out = server.relate("Ada", "k9", "friend")
    assert out["created"] is True

    hits = server.lookup("k9")
    assert len(hits) == 1


def test_domain_errors_raise_as_tool_errors(store):
    from mcp.server.mcpserver.exceptions import ToolError

    with pytest.raises(ToolError, match="no entity found"):
        server.recall("missing-being")


def test_stdio_end_to_end(tmp_path):
    """True transport test: spawn the server as a subprocess over stdio and
    speak JSON-RPC to it."""

    async def run():
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "nametag.server"],
            env={
                **os.environ,
                "NAMETAG_DB": str(tmp_path / "e2e.db"),
                "PYTHONPATH": "src",
            },
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                names = {t.name for t in tools.tools}
                assert {
                    "resolve", "recall", "lookup", "list_entities", "events",
                    "observe", "note", "name", "introduce",
                    "link", "graduate", "relate",
                } <= names
                result = await session.call_tool(
                    "observe", {"platform": "telegram", "platform_id": "42"}
                )
                payload = json.loads(result.content[0].text)
                assert payload["created"] is True
                result = await session.call_tool(
                    "resolve", {"platform": "telegram", "platform_id": "42"}
                )
                payload = json.loads(result.content[0].text)
                assert payload["relation"] == "stranger"

    asyncio.run(run())


def test_main_entrypoint_starts(tmp_path):
    """The console entrypoint boots, prints the collection path, and stays up."""
    proc = subprocess.Popen(
        [sys.executable, "-m", "nametag.server"],
        # Inherit the parent environment rather than replacing it: a fully
        # replaced env strips SystemRoot on Windows, and Winsock then fails
        # to initialize (WinError 10106) inside the mcp import chain. The
        # test controls what it needs to control through overrides.
        env={
            **os.environ,
            "NAMETAG_DB": str(tmp_path / "entry.db"),
            "PYTHONPATH": "src",
        },
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        # initialize handshake: server must respond to a real MCP initialize.
        # communicate() rather than raw pipe reads: a blocking readline cannot
        # distinguish "child slow" from "child dead", and on Windows the pipe
        # discipline differs enough that the difference matters. The timeout
        # keeps a hung server a test failure rather than a stuck suite.
        init = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            },
        }
        try:
            out, err = proc.communicate((json.dumps(init) + "\n").encode(), timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
            raise AssertionError(
                "server did not answer initialize within 10s; "
                f"stderr: {err.decode(errors='replace')}"
            ) from None
        line = out.splitlines()[0] if out.splitlines() else b""
        assert line, (
            "no response to initialize; "
            f"exit code {proc.returncode}, stderr: {err.decode(errors='replace')}"
        )
        response = json.loads(line)
        assert response.get("result", {}).get("serverInfo", {}).get("name") == "nametag"
    finally:
        proc.kill()
