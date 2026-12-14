"""Stateless Streamable HTTP entry point for the public MCP connector."""

import os

from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse

from server import VERSION, build_server


public_host = os.environ.get("MCP_PUBLIC_HOST", "127.0.0.1")
revision = os.environ.get("MCP_REVISION", "local")
server = build_server()


@server.custom_route("/healthz", methods=["GET"])
async def health(_request):
    return JSONResponse({"status": "ok", "version": VERSION, "revision": revision})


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
