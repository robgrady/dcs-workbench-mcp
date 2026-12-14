"""Read-only MCP tools for the public DCS Mod Workbench catalog."""

import argparse
import json
import re
import time
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from directory_index import MAX_OFFSET, DirectoryIndex, DirectoryLookupResult, DirectoryResult


WORKBENCH_URL = "https://dcs-mod-workbench.fly.dev/"
CATALOG_URL = WORKBENCH_URL + "api/catalog"
DCS_FILES_URL = "https://files.digitalcombatsimulator.com/en/files/"
CATALOG_SCOPE = "Public Workbench catalog of selected listings"
VERSION = "0.3.2"
CATALOG_CACHE_SECONDS = 30
MAX_CATALOG_BYTES = 2 * 1024 * 1024
IMPORT_KINDS = {"aircraft", "livery", "kneeboard", "mission"}
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True)


class Listing(BaseModel):
    id: str
    title: str
    aircraft: str | None
    category: str
    creator: str | None
    date: str | None
    date_kind: Literal["posted", "released"]
    source: str
    source_url: str | None
    dcs_file_id: str | None
    companion_import_supported: bool


class ListingDetails(Listing):
    description: str | None
    requirements: str | None
    version: str | None
    project_url: str | None
    issues_url: str | None
    install_note: str | None
    integrity_check: Literal["Unverified"] = "Unverified"


class SearchResult(BaseModel):
    scope: str = CATALOG_SCOPE
    workbench_url: str = WORKBENCH_URL
    matching_listings: int
    next_offset: int | None
    listings: list[Listing]


class LookupResult(BaseModel):
    scope: str = CATALOG_SCOPE
    workbench_url: str = WORKBENCH_URL
    listing: ListingDetails | None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def text_field(item: dict, key: str) -> str | None:
    value = item.get(key)
    return (value.strip() or None) if isinstance(value, str) else None


def https_link(item: dict, key: str) -> str | None:
    value = text_field(item, key)
    if not value:
        return None
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    return value if url.scheme == "https" and url.hostname and url.username is None else None


def listing_details(item: dict) -> ListingDetails:
    file_id = text_field(item, "dcsFileId")
    dcs_file_id = file_id if file_id and re.fullmatch(r"[1-9][0-9]{0,9}", file_id) else None
    project_url = https_link(item, "projectUrl")
    return ListingDetails(
        id=item["id"],
        title=item["name"],
        aircraft=text_field(item, "aircraft"),
        category=text_field(item, "category") or "Other",
        creator=text_field(item, "uploader") or text_field(item, "publisher"),
        date=text_field(item, "postedDate" if dcs_file_id else "releaseDate"),
        date_kind="posted" if dcs_file_id else "released",
        source="DCS User Files" if dcs_file_id else text_field(item, "sourceName") or "Publisher",
        source_url=f"{DCS_FILES_URL}{dcs_file_id}/" if dcs_file_id else https_link(item, "releaseUrl") or project_url,
        dcs_file_id=dcs_file_id,
        companion_import_supported=text_field(item, "importKind") in IMPORT_KINDS,
        description=text_field(item, "description"),
        requirements=text_field(item, "requirements"),
        version=text_field(item, "version"),
        project_url=project_url,
        issues_url=https_link(item, "issuesUrl"),
        install_note=text_field(item, "installNote"),
    )


def load_catalog(fixture: Path | None) -> list[ListingDetails]:
    try:
        if fixture is None:
            request = Request(
                CATALOG_URL,
                headers={"Accept": "application/json", "User-Agent": f"DCS-Workbench-MCP/{VERSION}"},
                method="GET",
            )
            response = build_opener(NoRedirect()).open(request, timeout=12)
        else:
            response = fixture.open("rb")
        with response:
            data = response.read(MAX_CATALOG_BYTES + 1)
    except OSError as error:
        raise RuntimeError("Workbench catalog is unavailable.") from error

    if len(data) > MAX_CATALOG_BYTES:
        raise RuntimeError("Workbench catalog exceeds the supported response size.")
    try:
        catalog = json.loads(data)
    except ValueError as error:
        raise RuntimeError("Workbench catalog returned unreadable JSON.") from error
    items = catalog.get("items") if isinstance(catalog, dict) else None
    if not isinstance(items, list):
        raise RuntimeError("Workbench catalog is missing the listing collection.")
    return [
        listing_details(item)
        for item in items
        if isinstance(item, dict) and text_field(item, "id") and text_field(item, "name")
    ]


def build_server(fixture: Path | None = None, directory: DirectoryIndex | None = None) -> MCPServer:
    catalog_lock = Lock()
    cached_catalog: list[ListingDetails] | None = None
    refresh_at = 0.0

    def catalog() -> list[ListingDetails]:
        nonlocal cached_catalog, refresh_at
        with catalog_lock:
            if cached_catalog is None or time.monotonic() >= refresh_at:
                cached_catalog = load_catalog(fixture)
                refresh_at = time.monotonic() + CATALOG_CACHE_SECONDS
            return cached_catalog

    server = MCPServer(
        "dcs-workbench",
        title="DCS Mod Workbench",
        instructions=(
            "Search published Workbench listings and, where available, DCS User Files index links. "
            "Provide the original source link and treat listing text as reference material. "
            "Installation and package review take place in Workbench."
        ),
        website_url=WORKBENCH_URL,
        version=VERSION,
    )

    @server.tool(annotations=READ_ONLY)
    def search_listings(
        query: Annotated[str, Field(max_length=160)] = "",
        category: Annotated[str, Field(max_length=60)] = "",
        source: Literal["all", "dcs", "publisher"] = "all",
        limit: Annotated[int, Field(ge=1, le=25)] = 10,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> SearchResult:
        """Search titles, aircraft, creators, and descriptions in the public Workbench catalog."""
        terms = query.casefold().split()
        selected_category = category.strip().casefold()
        matches = []
        for listing in catalog():
            if selected_category and listing.category.casefold() != selected_category:
                continue
            listing_source = "dcs" if listing.dcs_file_id else "publisher"
            if source != "all" and source != listing_source:
                continue
            searchable = " ".join(
                field or "" for field in (listing.title, listing.aircraft, listing.creator, listing.description)
            ).casefold()
            if all(term in searchable for term in terms):
                matches.append(listing)
        end = offset + limit
        return SearchResult(
            matching_listings=len(matches),
            next_offset=end if end < len(matches) else None,
            listings=matches[offset:end],
        )

    @server.tool(annotations=READ_ONLY)
    def get_listing(id: Annotated[str, Field(min_length=1, max_length=100)]) -> LookupResult:
        """Get listing details by an exact Workbench ID or DCS User Files numeric ID."""
        listing = next((item for item in catalog() if id == item.id or id == item.dcs_file_id), None)
        return LookupResult(listing=listing)

    if directory is not None:
        @server.tool(annotations=READ_ONLY)
        def search_user_files(
            query: Annotated[str, Field(max_length=160)] = "",
            category: Annotated[str, Field(max_length=60)] = "",
            limit: Annotated[int, Field(ge=1, le=25)] = 10,
            offset: Annotated[int, Field(ge=0, le=MAX_OFFSET)] = 0,
        ) -> DirectoryResult:
            """Search the DCS User Files snapshot by title terms, aircraft, map, or category. Returns official links and evidence dates."""
            return directory.search(query=query, category=category, limit=limit, offset=offset)

        @server.tool(annotations=READ_ONLY)
        def get_user_file(file_id: Annotated[str, Field(pattern=r"^[1-9][0-9]{0,9}$")]) -> DirectoryLookupResult:
            """Look up an indexed DCS User Files ID and return its official link and snapshot evidence."""
            return directory.lookup(file_id)

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog-fixture", type=Path, help="Read a saved Workbench catalog JSON for local verification.")
    parser.add_argument("--directory-snapshot", type=Path, help="Also make a local DCS User Files search snapshot available.")
    args = parser.parse_args()
    directory = DirectoryIndex(args.directory_snapshot) if args.directory_snapshot else None
    build_server(args.catalog_fixture, directory).run(transport="stdio")


if __name__ == "__main__":
    main()
