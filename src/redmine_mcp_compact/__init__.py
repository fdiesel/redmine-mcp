"""Compact, forgiving front for redmine-mcp-server.

Loaded with ``REDMINE_MCP_EXTENSIONS=redmine_mcp_compact``. It registers no
tools of its own: it narrows the server to the tools in ``specs.SPECS``,
rewrites calls into the exact form the server accepts, and rewrites results
into short, unambiguous ones.
"""

import os

from redmine_mcp_server.extensions import mcp

from .middleware import CompactMiddleware
from .specs import SPECS

# The server reads its allow list after extensions are imported, so a default
# set here is enforced by the server itself. An operator's own list wins.
if not (
    os.environ.get("REDMINE_MCP_ALLOW_TOOLS")
    or os.environ.get("REDMINE_MCP_ALLOW_TOOLS_FILE")
):
    os.environ["REDMINE_MCP_ALLOW_TOOLS"] = ",".join(SPECS)

mcp.add_middleware(CompactMiddleware())
