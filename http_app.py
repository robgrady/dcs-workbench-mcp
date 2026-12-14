"""Stateless Streamable HTTP entry point for the public MCP connector."""

import os
import re
from pathlib import Path

import anyio
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse

from directory_index import CATEGORIES, DirectoryIndex, DirectoryUnavailable, WebDirectoryFilters
from server import VERSION, build_server


public_host = os.environ.get("MCP_PUBLIC_HOST", "127.0.0.1")
revision = os.environ.get("MCP_REVISION", "local")
directory = DirectoryIndex(Path(os.environ.get("MCP_DIRECTORY_PATH", "/data/directory.sqlite3")))
server = build_server(directory=directory)
listing_reference = re.compile(
    r"(?:#|https://(?:files|www)\.digitalcombatsimulator\.com/[a-z]{2}/files/)?([1-9][0-9]{0,9})/?"
)


def web_directory_payload(filters: WebDirectoryFilters) -> dict:
    reference = listing_reference.fullmatch(filters.query.strip())
    result = directory.search_web(filters, file_id=reference[1] if reference else None)
    return {**result.model_dump(mode="json"), "categories": sorted(CATEGORIES.values())}


@server.custom_route("/healthz", methods=["GET"])
async def health(_request):
    return JSONResponse({"status": "ok", "version": VERSION, "revision": revision})


@server.custom_route("/directory-status", methods=["GET"])
async def directory_status(_request):
    coverage = await anyio.to_thread.run_sync(directory.coverage)
    return JSONResponse(coverage.model_dump(mode="json"))


@server.custom_route("/directory-search", methods=["GET"])
async def directory_search(request):
    try:
        filters = WebDirectoryFilters.model_validate(dict(request.query_params))
        payload = await anyio.to_thread.run_sync(web_directory_payload, filters)
    except ValueError:
        return JSONResponse({"error": "Check your search filters and try again."}, status_code=400)
    except DirectoryUnavailable:
        return JSONResponse({"error": "DCS User Files search is temporarily unavailable."}, status_code=503)
    return JSONResponse(payload)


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
