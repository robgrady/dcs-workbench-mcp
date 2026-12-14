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

Results link to the original publisher or Eagle Dynamics listing. The connector reads the [public Workbench catalog](https://dcs-mod-workbench.fly.dev/api/catalog). Users review and apply packages in the Workbench Windows companion.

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

Run `python -m uvicorn http_app:app` for local Streamable HTTP at `http://127.0.0.1:8000/mcp`. For your own Fly app, update `app` and `MCP_PUBLIC_HOST` in `fly.toml` to match the public hostname. The application serves `/mcp` for MCP clients and `/healthz` for Fly service checks. The transport accepts server-to-server requests and checks the Host and any browser Origin against the configured hostname.
