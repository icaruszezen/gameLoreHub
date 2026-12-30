"""Read-only FastMCP server integration mounted at /mcp."""

from app.mcp.server import MCP_ENDPOINT_PATH, create_mcp_server, mount_mcp_routes

__all__ = ["MCP_ENDPOINT_PATH", "create_mcp_server", "mount_mcp_routes"]
