"""Stage the Claude Desktop extension (.mcpb) for the current version.

    python scripts/mcpb.py build/mcpb
    npx -y @anthropic-ai/mcpb pack build/mcpb romania-mcp.mcpb

The bundle uses the uv server type: Claude Desktop installs the published PyPI package with uv, so the
extension carries no Python packages of its own. Tool names and the version come from the code, so the
manifest cannot drift from the server.
"""

import asyncio
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from romania_mcp.server import mcp  # noqa: E402

LONG_DESCRIPTION = """Romanian public data for company checks, without API keys:

- **Company report**: ANAF status (VAT, fiscally inactive, deregistered), filed financial statements with trends, \
court cases from Portal Just, public contracts and EU-funded projects, with explained risk signals.
- **Find a company by name** in the prebuilt ONRC index (load it once with *Load the prebuilt ONRC index*), \
and list other companies registered at the same building.
- **Market research**: discover companies by activity, sales, growth and county. Compare filings, see industry medians and export a PDF or workbook.
- **Online shop checks**, IBAN and EU VAT (VIES) checks, BNR exchange rates.
- **Local monitoring**: snapshots, watchlists and supplier lists, stored on this computer.

Signals are reasons to look closer, not a credit score. Natural persons are left out of the shared index."""


def tools():
    found = asyncio.run(mcp.list_tools())
    out = []
    for tool in sorted(found, key=lambda t: t.name):
        text = " ".join((tool.description or tool.title or tool.name).split())
        first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
        out.append({"name": tool.name, "description": first})
    return out


def manifest(version):
    return {
        "manifest_version": "0.4",
        "name": "romania-mcp",
        "display_name": "Romania – companii, ANAF, ONRC",
        "version": version,
        "description": "Romanian company checks: ANAF status, financial statements, court cases, ONRC search, "
                       "public contracts, EU funds and risk signals.",
        "long_description": LONG_DESCRIPTION,
        "author": {"name": "Robert Vind-Gardoș", "url": "https://github.com/robyroro"},
        "repository": {"type": "git", "url": "https://github.com/robyroro/romania-mcp"},
        "homepage": "https://github.com/robyroro/romania-mcp",
        "documentation": "https://github.com/robyroro/romania-mcp#readme",
        "support": "https://github.com/robyroro/romania-mcp/issues",
        "server": {
            "type": "uv",
            "entry_point": "src/server.py",
            "mcp_config": {"command": "uv", "args": ["run", "--directory", "${__dirname}", "src/server.py"]},
        },
        "tools": tools(),
        "keywords": ["romania", "anaf", "onrc", "cui", "company", "kyb", "bnr", "portal-just"],
        "license": "MIT",
        "compatibility": {"platforms": ["darwin", "win32", "linux"], "runtimes": {"python": ">=3.10"}},
    }


def stage(out):
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    # tomllib needs Python 3.11; the package still supports 3.10.
    version = re.search(r'^version = "([^"]+)"', text, re.M).group(1)
    requires = re.search(r'^requires-python = "([^"]+)"', text, re.M).group(1)
    out = Path(out)
    if out.exists():
        shutil.rmtree(out)
    (out / "src").mkdir(parents=True)
    (out / "manifest.json").write_text(json.dumps(manifest(version), ensure_ascii=False, indent=2) + "\n",
                                       encoding="utf-8")
    # No build-system table: uv treats this as a plain environment and installs the pinned release from PyPI.
    (out / "pyproject.toml").write_text(
        f'[project]\nname = "romania-mcp-extension"\nversion = "{version}"\n'
        f'requires-python = "{requires}"\n'
        f'dependencies = ["romania-mcp-server=={version}"]\n', encoding="utf-8")
    (out / "src" / "server.py").write_text("from romania_mcp.server import main\n\nmain()\n", encoding="utf-8")
    shutil.copy(ROOT / "LICENSE", out / "LICENSE")
    return out


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python scripts/mcpb.py OUTPUT_DIR")
    print(stage(sys.argv[1]))
