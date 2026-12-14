# DCS Mod Workbench MCP

Search the public DCS Mod Workbench catalog from any client that supports MCP over Streamable HTTP. Discovery works without a Workbench account.

## Connect an agent

Add [https://dcs-workbench-mcp.fly.dev/mcp](https://dcs-workbench-mcp.fly.dev/mcp) as a Streamable HTTP MCP server. In Codex, run:

```sh
codex mcp add dcs-workbench --url https://dcs-workbench-mcp.fly.dev/mcp
```

| Tool | What it returns |
|---|---|
| `search_listings` | Listings matched by query, category, or source, with pages of up to 25 results |
| `get_listing` | Requirements, source links, and installation notes for an exact Workbench or DCS User Files ID |
| `search_user_files` | Original DCS User Files links matched by title terms, aircraft, map, or category, with snapshot evidence |
| `get_user_file` | Original DCS User Files link and snapshot evidence for an indexed numeric ID |

Results link to the original publisher or Eagle Dynamics listing. The connector reads the [public Workbench catalog](https://dcs-mod-workbench.fly.dev/api/catalog). Users review and apply packages in the Workbench Windows companion.

The broader directory search uses a local snapshot of the master index. Historical records can describe listings that have since changed or been removed. Search results provide source links and evidence dates. The [directory status](https://dcs-workbench-mcp.fly.dev/directory-status) reports snapshot coverage. Workbench's website uses the read-only `/directory-search` endpoint to show indexed listing titles and filter or sort by posted date, type, and recorded aircraft.

## Run locally

Use Python 3.11 or newer. Create a virtual environment and install the [official MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) and its dependencies.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Register a stdio server in your MCP client using the absolute path to the virtual environment’s Python executable as the command and the absolute path to `server.py` as its first argument. On Windows, use `.venv\Scripts\python.exe`.

Clients that use an `mcpServers` JSON configuration can use this example.

```json
{
  "mcpServers": {
    "dcs-workbench": {
      "command": "/absolute/path/to/.venv/bin/python",
      "args": ["/absolute/path/to/server.py"]
    }
  }
}
```

Try asking your client to find DCS User Files listings for a Hornet and return the original source links. To test against a saved Workbench catalog, add `--catalog-fixture` and the saved JSON path after `server.py`.

## Host the endpoint

Run `python -m uvicorn http_app:app` for local Streamable HTTP at `http://127.0.0.1:8000/mcp`. Set `MCP_DIRECTORY_PATH` to use a local search snapshot. For your own Fly app, update `app` and `MCP_PUBLIC_HOST` in `fly.toml` to match the public hostname and provision the `mcp_index` volume. The application serves `/mcp` for MCP clients and `/healthz` for Fly service checks. The transport accepts server-to-server requests and checks the Host and any browser Origin against the configured hostname.

To build the private search snapshot, use `python directory_index.py build MASTER.sqlite3 directory.sqlite3`. The Workbench operator can run `python sync_directory.py MASTER.sqlite3` with authenticated Fly CLI access. It compares revisions, validates the staged SQLite file, and replaces the live snapshot atomically. The operator's daily index refresh invokes this command after checking the recent official listing page.
