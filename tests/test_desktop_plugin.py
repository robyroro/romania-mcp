import json
import subprocess
import sys
import zipfile
from pathlib import Path

from romania_mcp import __version__

ROOT = Path(__file__).resolve().parents[1]


def test_marketplace_plugin_and_portable_zip(tmp_path):
    catalog = json.loads((ROOT / ".agents/plugins/marketplace.json").read_text(encoding="utf-8"))
    entry, = catalog["plugins"]
    assert entry["name"] == "romania-mcp"
    assert catalog["name"] == "robyroro"
    folder = (ROOT / entry["source"]["path"]).resolve()
    assert folder.parent == ROOT / "plugins"
    plugin = json.loads((folder / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
    assert plugin["name"] == entry["name"] and plugin["version"] == __version__
    assert plugin["requires_local_executor"] and plugin["skills"] == "./skills/"
    servers = json.loads((folder / plugin["mcpServers"]).read_text(encoding="utf-8"))["mcpServers"]
    assert list(servers) == ["romania"]
    server = servers["romania"]
    assert server["startup_timeout_sec"] >= 120 and server["tool_timeout_sec"] >= 600
    args = ["-I", "-m", "uv", "--no-config", "tool", "run", "--from",
            f"romania-mcp-server=={__version__}", "romania-mcp-server"]
    assert server["command"] == "python" and server["args"] == args
    script = ROOT / "scripts/desktop_plugin.py"
    subprocess.run([sys.executable, str(script), "--out", str(tmp_path)], check=True)
    with zipfile.ZipFile(tmp_path / f"romania-mcp-{__version__}-desktop.zip") as archive:
        assert archive.testzip() is None
        assert sorted(archive.namelist()) == [
            "assets/icon.png", "mcp.json", "plugin.json", "skills/romanian-companies/SKILL.md",
        ]
        meta = json.loads(archive.read("plugin.json"))
        assert meta["name"] == plugin["name"] and meta["version"] == __version__
        ext = meta["extensions"]["com.openai"]
        assert ext["interface"] == plugin["interface"] and ext["requires_local_executor"]
        assert archive.read(ext["interface"]["logo"].removeprefix("./")).startswith(b"\x89PNG")
        assert archive.read("skills/romanian-companies/SKILL.md").startswith(b"---\nname: romanian-companies")
        assert json.loads(archive.read("mcp.json"))["mcpServers"] == {
            "romania": {"type": "stdio", "command": "python", "args": args}}
