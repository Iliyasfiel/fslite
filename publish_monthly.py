"""Publish or update the monthly BI page using local Magpie stdio."""

import argparse
import asyncio
import shutil
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, stdio_client

from monthly_server import READS, WRITES


ROOT = Path(__file__).resolve().parent
ASSETS = ("base.css", "tokens.css", "dashboard.css", "monthly.css", "monthly.js", "monthly_charts.js")


def manifest():
    return {
        "html": (ROOT / "monthly.html").read_text(encoding="utf-8"),
        "description": "配置集团月度指标模板，导入 Excel，筛选明细并对比指标趋势。",
        "files": {name: {"text": (ROOT / name).read_text(encoding="utf-8")} for name in ASSETS},
        "capabilities": {"mcp": {"servers": [{
            "server": "fslite-monthly-bi", "tools": [tool.__name__ for tool in (*READS, *WRITES)],
        }]}},
    }


async def publish(command, artifact_id, version):
    server = StdioServerParameters(command=command, args=["mcp", "artifacts"])
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            args = manifest()
            if artifact_id:
                current = await session.call_tool("read_artifact", {"id": artifact_id})
                if current.isError:
                    return current
                args.update(id=artifact_id, version=version)
            return await session.call_tool("publish_artifact", args)


def main():
    parser = argparse.ArgumentParser(description="Publish the monthly BI Artifact on this computer.")
    parser.add_argument("--id", help="Existing Artifact ID when publishing an update.")
    parser.add_argument("--version", type=int, help="Expected current version of that Artifact.")
    args = parser.parse_args()
    if (args.id is None) != (args.version is None) or (args.version is not None and args.version < 1):
        parser.error("Pass --id and a positive --version together for an update.")
    command = shutil.which("magpie.exe") or shutil.which("magpie") or shutil.which("magpie.com")
    if not command:
        parser.error("Magpie must be installed and available on PATH.")
    try:
        result = asyncio.run(asyncio.wait_for(publish(command, args.id, args.version), timeout=30))
    except TimeoutError:
        parser.exit(1, "Magpie timed out. Check its Artifact list before retrying.\n")
    for block in result.content:
        if block.type == "text":
            print(block.text)
    return int(bool(result.isError))


if __name__ == "__main__":
    raise SystemExit(main())
