"""Stateless Streamable HTTP entry point for the public MCP connector."""

import os
import re
from pathlib import Path

import anyio
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field
from starlette.responses import JSONResponse

from directory_index import CATEGORIES, MAX_OFFSET, DirectoryIndex, DirectoryResult, DirectoryUnavailable
from server import VERSION, build_server


public_host = os.environ.get("MCP_PUBLIC_HOST", "127.0.0.1")
revision = os.environ.get("MCP_REVISION", "local")
directory = DirectoryIndex(Path(os.environ.get("MCP_DIRECTORY_PATH", "/data/directory.sqlite3")))
server = build_server(directory=directory)
listing_reference = re.compile(
    r"(?:#|https://(?:files|www)\.digitalcombatsimulator\.com/[a-z]{2}/files/)?([1-9][0-9]{0,9})/?"
)


class WebDirectoryFilters(BaseModel):
    query: str = Field(default="", max_length=160)
    category: str = Field(default="", max_length=60)
    offset: int = Field(default=0, ge=0, le=MAX_OFFSET)
    limit: int = Field(default=25, ge=1, le=25)


def search_web_directory(filters: WebDirectoryFilters) -> DirectoryResult:
    reference = listing_reference.fullmatch(filters.query.strip())
    if not reference:
        return directory.search(filters.query, filters.category, filters.limit, filters.offset)
    result = directory.lookup(reference[1])
    item = result.listing
    if item and filters.category and item.category.casefold() != filters.category.strip().casefold():
        item = None
    return DirectoryResult(
        coverage=result.coverage,
        matching_listings=int(item is not None),
        listings=[item] if item and not filters.offset else [],
    )


def web_directory_payload(filters: WebDirectoryFilters) -> dict:
    result = search_web_directory(filters)
    if not result.coverage.indexed_listings:
        raise DirectoryUnavailable("Directory snapshot is not ready")
    titles = directory.listing_titles(result)
    payload = result.model_dump(mode="json")
    for listing in payload["listings"]:
        listing["title"] = titles.get(listing["file_id"])
    return {**payload, "categories": sorted(CATEGORIES.values())}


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
