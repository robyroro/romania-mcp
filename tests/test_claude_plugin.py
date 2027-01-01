import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = "skills/romanian-companies/SKILL.md"


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_marketplace_points_at_the_plugin():
    catalog = json.loads(read(".claude-plugin/marketplace.json"))
    entry, = catalog["plugins"]
    plugin = json.loads(read(f"{entry['source']}/.claude-plugin/plugin.json"))
    assert catalog["name"] == "robyroro"
    assert entry["name"] == plugin["name"] == "romania-mcp"
    assert (ROOT / entry["source"] / plugin["icon"]).read_bytes().startswith(b"\x89PNG")


def test_plugin_runs_one_locked_release():
    # The lock needs hashes from PyPI, so the plugin may trail the project version during a release.
    version = json.loads(read("plugins/claude/.claude-plugin/plugin.json"))["version"]
    project = read("plugins/claude/pyproject.toml")
    assert f'version = "{version}"' in project
    assert f'dependencies = ["romania-mcp-server=={version}"]' in project
    locked = re.search(r'name = "romania-mcp-server"\nversion = "([^"]+)"\nsource = (.+)', read("plugins/claude/uv.lock"))
    assert locked.groups() == (version, '{ registry = "https://pypi.org/simple" }')


def test_server_starts_from_the_lock_inside_the_plugin():
    server = json.loads(read("plugins/claude/.mcp.json"))["mcpServers"]["romania"]
    root = "${CLAUDE_PLUGIN_ROOT}"
    assert server == {"command": "uv", "args": [
        "run", "--directory", root, "--project", root, "--frozen", "--isolated", "--no-dev",
        "--no-build", "--no-config", "--no-python-downloads", f"{root}/server.py"]}


def test_both_plugins_share_the_same_guidance():
    claude, codex = (read(f"plugins/{name}/{SKILL}").split("\n## Setup\n")[0] for name in ("claude", "romania-mcp"))
    assert claude == codex
