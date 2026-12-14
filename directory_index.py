"""Build and query a private search index that returns DCS User Files links."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import unicodedata
from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from pydantic import BaseModel


DCS_FILES_URL = "https://files.digitalcombatsimulator.com/en/files/"
APPLICATION_ID = 0x44534357
SCHEMA_VERSION = 2
MAX_LISTING_TITLE_LENGTH = 320
MAX_QUERY_LENGTH = 160
MAX_CATEGORY_LENGTH = 60
MAX_TERMS = 24
MAX_PAGE_SIZE = 25
MAX_OFFSET = 100_000
FILE_ID = re.compile(r"[1-9][0-9]{0,9}")
QUERY_GROUP = re.compile(r'"([^"]+)"|([^\s"]+)')
WORD = re.compile(r"[^\W_]+")
CATEGORIES = {
    name.casefold(): name
    for name in (
        "Campaign", "Device profile", "Document", "Kneeboard", "Livery", "Mod", "Multiplayer mission", "Other",
        "Single-player mission", "Sound", "Static template", "Terrain", "Track", "Utility", "Video",
    )
}
EVIDENCE = {
    "Historical snapshot - current availability unknown": "Historical snapshot - current availability unknown",
    "Previously indexed": "Previously indexed",
    "Seen in official directory snapshot": "Seen in official directory snapshot",
}
DIRECTORY_TABLE_COLUMNS = {
    "listings": ("file_id", "category", "evidence", "last_seen"),
    "coverage": ("id", "indexed_listings", "latest_snapshot", "revision"),
    "listing_search": ("title", "category", "aircraft", "map_name"),
}
FTS_TABLES = {f"listing_search_{suffix}" for suffix in ("data", "idx", "docsize", "config")}
SCHEMA = f"""
    CREATE TABLE listings(
        file_id INTEGER PRIMARY KEY CHECK(file_id BETWEEN 1 AND 9999999999),
        category TEXT NOT NULL COLLATE NOCASE,
        evidence TEXT NOT NULL,
        last_seen TEXT NOT NULL
    ) STRICT;
    CREATE TABLE coverage(
        id INTEGER PRIMARY KEY CHECK(id = 1),
        indexed_listings INTEGER NOT NULL CHECK(indexed_listings > 0),
        latest_snapshot TEXT NOT NULL,
        revision TEXT NOT NULL
    ) STRICT;
    CREATE TABLE listing_titles(
        file_id INTEGER PRIMARY KEY REFERENCES listings(file_id),
        title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND {MAX_LISTING_TITLE_LENGTH})
    ) STRICT;
    CREATE VIRTUAL TABLE listing_search USING fts5(title, category, aircraft, map_name, content='');
"""


class DirectoryUnavailable(RuntimeError):
    """The private directory snapshot could not be opened or queried."""


class DirectoryCoverage(BaseModel):
    indexed_listings: int = 0
    latest_snapshot: str | None = None
    revision: str | None = None
    is_complete: Literal[False] = False
    availability: Literal["Historical records may no longer be listed"] = "Historical records may no longer be listed"


class DirectoryListing(BaseModel):
    file_id: str
    source_url: str
    category: str
    evidence: str
    last_seen: str


class DirectoryResult(BaseModel):
    coverage: DirectoryCoverage
    matching_listings: int
    next_offset: int | None = None
    listings: list[DirectoryListing]


class DirectoryLookupResult(BaseModel):
    coverage: DirectoryCoverage
    listing: DirectoryListing | None


@contextmanager
def open_snapshot(path: Path):
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro&immutable=1", uri=True)) as database:
        database.row_factory = sqlite3.Row
        database.execute("PRAGMA trusted_schema=OFF")
        yield database


def read_coverage(database: sqlite3.Connection) -> DirectoryCoverage:
    row = database.execute("SELECT indexed_listings, latest_snapshot, revision FROM coverage WHERE id = 1").fetchone()
    if row is None:
        raise DirectoryUnavailable("Directory snapshot has no coverage information.")
    return DirectoryCoverage(**dict(row))


def public_listing(row: sqlite3.Row) -> DirectoryListing:
    file_id = str(row["file_id"])
    return DirectoryListing(
        file_id=file_id,
        source_url=f"{DCS_FILES_URL}{file_id}/",
        category=row["category"],
        evidence=row["evidence"],
        last_seen=row["last_seen"],
    )


def search_expression(query: str) -> str | None:
    """Build an FTS query from literal terms and double-quoted phrases."""
    clauses = []
    words = 0
    for phrase, term in QUERY_GROUP.findall(unicodedata.normalize("NFC", query)):
        tokens = WORD.findall(phrase or term)
        words += len(tokens)
        if phrase and tokens:
            clauses.append(" ".join(tokens))
        else:
            clauses.extend(tokens)
    if words > MAX_TERMS:
        raise ValueError(f"Use at most {MAX_TERMS} search terms.")
    return " AND ".join(f'"{clause}"' for clause in clauses) or None


class DirectoryIndex:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _open(self):
        if not self.path.exists():
            yield None
            return
        try:
            with open_snapshot(self.path) as database:
                yield database
        except sqlite3.Error as error:
            raise DirectoryUnavailable("Directory search snapshot is unavailable.") from error

    def coverage(self) -> DirectoryCoverage:
        with self._open() as database:
            return read_coverage(database) if database is not None else DirectoryCoverage()

    def listing_titles(self, result: DirectoryResult) -> dict[str, str]:
        if not result.listings:
            return {}
        file_ids = tuple(int(item.file_id) for item in result.listings)
        with self._open() as database:
            if database is None or database.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
                return {}
            if read_coverage(database).revision != result.coverage.revision:
                return {}
            placeholders = ",".join("?" for _ in file_ids)
            return {
                str(file_id): title
                for file_id, title in database.execute(
                    f"SELECT file_id, title FROM listing_titles WHERE file_id IN ({placeholders})", file_ids
                )
            }

    def lookup(self, file_id: str) -> DirectoryLookupResult:
        with self._open() as database:
            if database is None:
                return DirectoryLookupResult(coverage=DirectoryCoverage(), listing=None)
            coverage = read_coverage(database)
            if not FILE_ID.fullmatch(file_id):
                return DirectoryLookupResult(coverage=coverage, listing=None)
            row = database.execute(
                "SELECT file_id, category, evidence, last_seen FROM listings WHERE file_id = ?", (int(file_id),)
            ).fetchone()
            return DirectoryLookupResult(coverage=coverage, listing=public_listing(row) if row else None)

    def search(self, query: str = "", category: str = "", limit: int = 10, offset: int = 0) -> DirectoryResult:
        if len(query) > MAX_QUERY_LENGTH or len(category) > MAX_CATEGORY_LENGTH:
            raise ValueError("Directory search text exceeds the supported length.")
        if not 1 <= limit <= MAX_PAGE_SIZE or not 0 <= offset <= MAX_OFFSET:
            raise ValueError("Invalid directory page bounds.")
        query = query.strip()
        category = category.strip()
        expression = search_expression(query)
        with self._open() as database:
            if database is None:
                return DirectoryResult(coverage=DirectoryCoverage(), matching_listings=0, listings=[])
            coverage = read_coverage(database)
            if query and not expression:
                return DirectoryResult(coverage=coverage, matching_listings=0, listings=[])

            table = "listings"
            predicates = []
            parameters = []
            order = "listings.file_id DESC"
            if expression:
                table += " JOIN listing_search ON listing_search.rowid = listings.file_id"
                predicates.append("listing_search MATCH ?")
                parameters.append(expression)
                order = "listing_search.rank, " + order
            if category:
                predicates.append("listings.category = ?")
                parameters.append(category)
            where = "WHERE " + " AND ".join(predicates) if predicates else ""
            matches = database.execute(f"SELECT COUNT(*) FROM {table} {where}", parameters).fetchone()[0]
            rows = database.execute(
                "SELECT listings.file_id, listings.category, listings.evidence, listings.last_seen "
                f"FROM {table} {where} ORDER BY {order} LIMIT ? OFFSET ?",
                (*parameters, limit, offset),
            )
            following = offset + limit
            return DirectoryResult(
                coverage=coverage,
                matching_listings=matches,
                next_offset=following if following < matches and following <= MAX_OFFSET else None,
                listings=[public_listing(row) for row in rows],
            )


def iso_date(value: str) -> str:
    if date.fromisoformat(value).isoformat() != value:
        raise ValueError("Expected a directory evidence date in YYYY-MM-DD format.")
    return value


def validate_snapshot(path: Path, *, allow_previous: bool = False) -> DirectoryCoverage:
    with open_snapshot(path) as database:
        if database.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
            raise ValueError("Unexpected directory snapshot application ID.")
        version = database.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA_VERSION and not (allow_previous and version == 1):
            raise ValueError("Unsupported directory snapshot schema version.")
        expected_columns = dict(DIRECTORY_TABLE_COLUMNS)
        if version == SCHEMA_VERSION:
            expected_columns["listing_titles"] = ("file_id", "title")
        schema = {
            (row["type"], row["name"])
            for row in database.execute("SELECT type, name FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*'")
        }
        if schema != {("table", name) for name in {*expected_columns, *FTS_TABLES}}:
            raise ValueError("Unexpected tables, indexes, views, or triggers in directory snapshot.")
        for table, columns in expected_columns.items():
            actual = tuple(column["name"] for column in database.execute(f"PRAGMA table_info({table})"))
            if actual != columns:
                raise ValueError(f"Unexpected columns in directory snapshot table {table}.")
        fts_sql = database.execute("SELECT sql FROM sqlite_schema WHERE name = 'listing_search'").fetchone()[0]
        if "".join(fts_sql.casefold().split()) != (
            "createvirtualtablelisting_searchusingfts5(title,category,aircraft,map_name,content='')"
        ):
            raise ValueError("Directory search must use a contentless FTS index.")
        if database.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Directory snapshot integrity check failed.")

        coverage = read_coverage(database)
        if not coverage.revision or not re.fullmatch(r"[0-9a-f]{64}", coverage.revision):
            raise ValueError("Invalid directory snapshot revision.")
        count, latest = database.execute("SELECT COUNT(*), MAX(last_seen) FROM listings").fetchone()
        if not count or count != coverage.indexed_listings or latest != coverage.latest_snapshot:
            raise ValueError("Directory coverage does not match its listings.")
        search_count = database.execute("SELECT COUNT(*) FROM listing_search").fetchone()[0]
        if search_count != count or database.execute(
            "SELECT file_id FROM listings EXCEPT SELECT rowid FROM listing_search LIMIT 1"
        ).fetchone():
            raise ValueError("Directory search index does not match its listings.")
        if version == SCHEMA_VERSION and database.execute(
            "SELECT 1 FROM listing_titles AS names LEFT JOIN listings AS items USING (file_id) "
            "WHERE items.file_id IS NULL OR length(names.title) NOT BETWEEN 1 AND ? LIMIT 1",
            (MAX_LISTING_TITLE_LENGTH,),
        ).fetchone():
            raise ValueError("Unexpected directory listing title.")
        for file_id, category, evidence, last_seen in database.execute("SELECT * FROM listings"):
            if (
                not FILE_ID.fullmatch(str(file_id))
                or category not in CATEGORIES.values()
                or evidence not in EVIDENCE.values()
            ):
                raise ValueError("Invalid directory listing fields.")
            iso_date(last_seen)
        return coverage


def build_snapshot(master: Path, output: Path) -> DirectoryCoverage:
    if master.resolve() == output.resolve():
        raise ValueError("Use a separate path for the directory snapshot.")
    with NamedTemporaryFile(prefix=".directory-", suffix=".sqlite3", dir=output.parent, delete=False) as staging:
        temporary = Path(staging.name)

    try:
        with closing(sqlite3.connect(f"{master.resolve().as_uri()}?mode=ro", uri=True)) as source, closing(
            sqlite3.connect(temporary)
        ) as destination:
            destination.executescript(SCHEMA)
            destination.execute(f"PRAGMA application_id={APPLICATION_ID}")
            destination.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            digest = hashlib.sha256(f"directory-v{SCHEMA_VERSION}\n".encode())
            count = 0
            latest = ""
            for file_id, title, category, aircraft, map_name, evidence, last_seen in source.execute(
                "SELECT file_id, title, category, aircraft, map_name, evidence, last_seen "
                "FROM listings ORDER BY CAST(file_id AS INTEGER), file_id"
            ):
                if not FILE_ID.fullmatch(file_id):
                    raise ValueError("Private master contains an invalid DCS file ID.")
                category = CATEGORIES.get(category.strip().casefold(), "Other")
                evidence = EVIDENCE.get(evidence, "Previously indexed")
                last_seen = iso_date(last_seen)
                record = (int(file_id), category, evidence, last_seen)
                terms = (int(file_id), title, category, aircraft, map_name)
                destination.execute("INSERT INTO listings VALUES (?, ?, ?, ?)", record)
                display_title = " ".join(title.split())
                if display_title and display_title != f"DCS User Files #{file_id}":
                    destination.execute(
                        "INSERT INTO listing_titles VALUES (?, ?)",
                        (int(file_id), display_title[:MAX_LISTING_TITLE_LENGTH]),
                    )
                destination.execute(
                    "INSERT INTO listing_search(rowid, title, category, aircraft, map_name) VALUES (?, ?, ?, ?, ?)",
                    terms,
                )
                serialized = json.dumps((*record, *terms[1:]), ensure_ascii=False, separators=(",", ":"))
                digest.update(f"{serialized}\n".encode())
                count += 1
                latest = max(latest, last_seen)
            if not count:
                raise ValueError("Private master has no directory listings.")
            destination.execute("INSERT INTO coverage VALUES (1, ?, ?, ?)", (count, latest, digest.hexdigest()))
            destination.commit()

        coverage = validate_snapshot(temporary)
        temporary.replace(output)
        return coverage
    finally:
        temporary.unlink(missing_ok=True)


def publish_snapshot(staged: Path, destination: Path) -> DirectoryCoverage:
    import fcntl

    if staged.parent.resolve() != destination.parent.resolve() or staged.resolve() == destination.resolve():
        raise ValueError("Stage the snapshot beside its distinct destination.")
    if staged.is_symlink() or not staged.is_file():
        raise ValueError("Expected a regular staged snapshot file.")
    with destination.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        coverage = validate_snapshot(staged)
        if destination.exists():
            current = validate_snapshot(destination, allow_previous=True)
            if coverage.revision == current.revision:
                staged.unlink()
                return current
            if coverage.indexed_listings < current.indexed_listings or coverage.latest_snapshot < current.latest_snapshot:
                raise ValueError("Staged snapshot would regress directory coverage.")
        # Fly's SSH operator uploads the file, while the application runs as a separate unprivileged user.
        staged.chmod(0o644)
        with staged.open("rb") as uploaded:
            os.fsync(uploaded.fileno())
        staged.replace(destination)
        return coverage


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="Build a directory snapshot from the private master database.")
    build.add_argument("master", type=Path)
    build.add_argument("output", type=Path)
    validate = commands.add_parser("validate", help="Check a staged snapshot and print its coverage.")
    validate.add_argument("snapshot", type=Path)
    publish = commands.add_parser("publish", help="Validate and atomically activate a staged snapshot.")
    publish.add_argument("staged", type=Path)
    publish.add_argument("destination", type=Path)
    args = parser.parse_args()
    if args.command == "build":
        coverage = build_snapshot(args.master, args.output)
    elif args.command == "validate":
        coverage = validate_snapshot(args.snapshot)
    else:
        coverage = publish_snapshot(args.staged, args.destination)
    print(coverage.model_dump_json())


if __name__ == "__main__":
    main()
