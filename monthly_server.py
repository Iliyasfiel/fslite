"""Magpie MCP entry point for the local monthly BI app."""

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from monthly_bi import get_config, initialize, query_rows, query_trends, save_config
from monthly_import import apply_import, begin_upload, cancel_import, preview_import, upload_chunk, workbook_template


READS = (get_config, query_rows, query_trends, workbook_template)
WRITES = (save_config, begin_upload, upload_chunk, preview_import, apply_import, cancel_import)


if __name__ == "__main__":
    initialize()
    mcp = FastMCP("集团月度 BI")
    for tools, read_only in ((READS, True), (WRITES, False)):
        for tool in tools:
            mcp.add_tool(tool, annotations=ToolAnnotations(readOnlyHint=read_only))
    mcp.run(transport="stdio")
