"""Synchronous bridge to the EnergyPlus co-sim MCP server (which runs in the
container). AEGIS's engine interface is sync and called from both sync and
async contexts, but the MCP client is async — so we run the MCP session in a
dedicated background event-loop thread and expose a blocking `call()` via
run_coroutine_threadsafe. One long-lived MCP session per client."""
import asyncio
import json
import logging
import threading

logger = logging.getLogger("aegis.mcp_client")


def _unwrap(result) -> dict | list | str | None:
    if getattr(result, "structuredContent", None) is not None:
        sc = result.structuredContent
        # FastMCP wraps non-dict returns under {"result": ...}
        if isinstance(sc, dict) and set(sc.keys()) == {"result"}:
            return sc["result"]
        return sc
    for c in getattr(result, "content", []) or []:
        text = getattr(c, "text", None)
        if text is not None:
            try:
                return json.loads(text)
            except Exception:
                return text
    return None


class McpCosimClient:
    def __init__(self, url: str):
        self.url = url
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._session = None
        self._cm_http = None
        self._cm_session = None
        self._call_lock = threading.Lock()  # serialize tool calls (co-sim is single-session)

    def start(self, timeout: float = 60.0):
        # Force a STANDARD selector loop, never uvloop. The AEGIS server runs
        # on uvloop; asyncio.new_event_loop() would honor that policy and hand
        # back a SECOND uvloop instance for this client thread, and two uvloop
        # loops in one process deadlock (libuv global/thread state). A plain
        # SelectorEventLoop in this dedicated thread coexists cleanly.
        self._loop = asyncio.SelectorEventLoop()
        self._thread = threading.Thread(target=self._run_loop, name="mcp-cosim-loop", daemon=True)
        self._thread.start()
        fut = asyncio.run_coroutine_threadsafe(self._connect(), self._loop)
        fut.result(timeout=timeout)
        logger.info("connected to co-sim MCP server at %s", self.url)

    def _run_loop(self):
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    async def _connect(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client

        self._cm_http = streamablehttp_client(self.url)
        read, write, _ = await self._cm_http.__aenter__()
        self._cm_session = ClientSession(read, write)
        self._session = await self._cm_session.__aenter__()
        await self._session.initialize()

    def call(self, tool: str, args: dict | None = None, timeout: float = 180.0):
        if self._loop is None:
            raise RuntimeError("client not started")
        with self._call_lock:
            fut = asyncio.run_coroutine_threadsafe(self._call(tool, args or {}), self._loop)
            return fut.result(timeout=timeout)

    async def _call(self, tool: str, args: dict):
        res = await self._session.call_tool(tool, args)
        return _unwrap(res)

    def close(self):
        if self._loop is None:
            return
        async def _shutdown():
            try:
                if self._cm_session is not None:
                    await self._cm_session.__aexit__(None, None, None)
                if self._cm_http is not None:
                    await self._cm_http.__aexit__(None, None, None)
            except Exception:
                pass
        try:
            asyncio.run_coroutine_threadsafe(_shutdown(), self._loop).result(timeout=10)
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)
