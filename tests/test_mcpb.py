import json
import re
import subprocess
import sys
from pathlib import Path

from test_server import TOOLS

ROOT = Path(__file__).resolve().parent.parent


def test_bundle_manifest_matches_the_server_and_package(tmp_path):
    out = tmp_path / "bundle"
    subprocess.run([sys.executable, str(ROOT / "scripts" / "mcpb.py"), str(out)], check=True, capture_output=True)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    version = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)
    assert manifest["version"] == version
    assert manifest["server"]["type"] == "uv"
    assert (out / manifest["server"]["entry_point"]).is_file()
    assert sorted(t["name"] for t in manifest["tools"]) == sorted(t.name for t in TOOLS)
    assert all(t["description"] for t in manifest["tools"])
    # The extension installs exactly the release it was built for, and bundles no packages of its own.
    assert f'"romania-mcp-server=={version}"' in (out / "pyproject.toml").read_text(encoding="utf-8")
    assert sorted(p.name for p in out.iterdir()) == ["LICENSE", "manifest.json", "pyproject.toml", "src"]
