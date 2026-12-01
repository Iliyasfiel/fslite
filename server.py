from zipfile import BadZipFile

from openpyxl.utils.exceptions import InvalidFileException

from bi import INBOX, SAMPLE, connect, create_sample, import_workbook, query_dashboard


def dashboard(start: str = "", end: str = "", region: str = "", category: str = "", page: int = 1) -> dict:
    """查询销售指标、图表及一页明细。"""
    with connect() as connection:
        result = query_dashboard(connection, start, end, region, category, page)
    result["files"] = sorted(path.name for path in INBOX.glob("*")
                             if path.is_file() and path.suffix.lower() == ".xlsx" and not path.name.startswith("~$"))
    return result


def import_excel(filename: str, sample: bool = False) -> dict:
    """导入指定目录中的工作簿，或生成并导入销售示例。"""
    if sample:
        create_sample()
        filename = SAMPLE
    try:
        with connect() as connection:
            return import_workbook(connection, filename)
    except (BadZipFile, InvalidFileException):
        raise ValueError("无法读取该工作簿，请确认它是有效的 .xlsx 文件") from None


if __name__ == "__main__":
    try:
        from mcp.server.mcpserver import MCPServer
    except ModuleNotFoundError:
        from mcp.server.fastmcp import FastMCP as MCPServer
    from mcp.types import ToolAnnotations

    mcp = MCPServer("本地销售 BI")
    mcp.add_tool(dashboard, annotations=ToolAnnotations(readOnlyHint=True))
    mcp.add_tool(import_excel, annotations=ToolAnnotations(readOnlyHint=False))
    mcp.run(transport="stdio")
