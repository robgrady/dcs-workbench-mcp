"""Publish a private search snapshot to the DCS Workbench MCP Fly app."""

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from uuid import uuid4

from directory_index import DirectoryIndex


APP = "dcs-workbench-mcp"
STATUS_URL = f"https://{APP}.fly.dev/directory-status"
ROOT = Path(__file__).resolve().parent
REMOTE_SNAPSHOT = "/data/directory.sqlite3"


def fly(*arguments: str) -> str:
    result = subprocess.run(
        ["fly", *arguments, "--app", APP],
        capture_output=True,
        text=True,
        timeout=90,
    )
    if result.returncode:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise RuntimeError(f"Fly {arguments[0]} failed: {detail[-1] if detail else result.returncode}")
    return result.stdout


def public_status() -> dict:
    for attempt in range(3):
        try:
            with urlopen(STATUS_URL, timeout=15) as response:
                status = json.loads(response.read(16 * 1024))
            if not isinstance(status, dict) or "revision" not in status:
                raise RuntimeError("The public directory status has an unexpected format")
            return status
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
            time.sleep(2)


def sync(master: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="dcs-directory-") as temporary:
        snapshot = Path(temporary) / "directory.sqlite3"
        subprocess.run(
            [sys.executable, str(ROOT / "directory_index.py"), "build", str(master), str(snapshot)],
            check=True,
            timeout=60,
        )
        local = DirectoryIndex(snapshot).coverage()
        if not local.revision or not local.indexed_listings:
            raise RuntimeError("The local directory snapshot is empty")
        if public_status()["revision"] == local.revision:
            print(f"Live directory already matches {local.revision} ({local.indexed_listings:,} links)")
            return

        machines = json.loads(fly("machine", "list", "--json"))
        started = [machine["id"] for machine in machines if machine.get("state") == "started"]
        if len(started) != 1:
            raise RuntimeError("Directory publishing expects exactly one started MCP machine")

        staging = f"/data/.directory-{uuid4().hex}.sqlite3"
        fly("ssh", "sftp", "put", str(snapshot), staging, "--machine", started[0])
        fly(
            "ssh", "console", "--machine", started[0],
            "--command", f"python /app/directory_index.py publish {staging} {REMOTE_SNAPSHOT}",
        )
        published = public_status()
        if (published["revision"], published["indexed_listings"]) != (local.revision, local.indexed_listings):
            raise RuntimeError("The public directory does not match the published snapshot")
        print(f"Published {local.indexed_listings:,} links at revision {local.revision}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("master", type=Path, help="Local DCS User Files master SQLite file")
    sync(parser.parse_args().master)
