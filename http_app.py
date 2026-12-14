"""Stateless Streamable HTTP entry point for the public MCP connector."""

import os
from pathlib import Path

import anyio
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse

from directory_index import DirectoryIndex
from server import VERSION, build_server


public_host = os.environ.get("MCP_PUBLIC_HOST", "127.0.0.1")
revision = os.environ.get("MCP_REVISION", "local")
directory = DirectoryIndex(Path(os.environ.get("MCP_DIRECTORY_PATH", "/data/directory.sqlite3")))
server = build_server(directory=directory)


@server.custom_route("/healthz", methods=["GET"])
async def health(_request):
    return JSONResponse({"status": "ok", "version": VERSION, "revision": revision})


@server.custom_route("/directory-status", methods=["GET"])
async def directory_status(_request):
    coverage = await anyio.to_thread.run_sync(directory.coverage)
    return JSONResponse(coverage.model_dump(mode="json"))


app = server.streamable_http_app(
    streamable_http_path="/mcp",
    stateless_http=True,
    json_response=True,
    max_request_body_size=16 * 1024,
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[public_host, f"{public_host}:*"],
        allowed_origins=[f"https://{public_host}"],
    ),
)
