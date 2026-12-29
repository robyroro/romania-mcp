"""Build the portable desktop ZIP from the repository marketplace plugin."""

import argparse
import json
import re
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "romania-mcp"
MANIFEST = PLUGIN / ".codex-plugin" / "plugin.json"
MCP = PLUGIN / ".mcp.json"
SCHEMA = "https://agent-plugins.org/schemas/1.0.0/"


def encode(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode()


def package(out, sync=False):
    version = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)[1]
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    config = json.loads(MCP.read_text(encoding="utf-8"))
    server = config["mcpServers"]["romania"]
    args = server["args"]
    pin = args.index("--from") + 1
    expected = f"romania-mcp-server=={version}"
    if sync:
        manifest["version"] = version
        args[pin] = expected
        MANIFEST.write_bytes(encode(manifest))
        MCP.write_bytes(encode(config))
    if args[pin] != expected or manifest["version"] != version:
        raise ValueError("Run scripts/desktop_plugin.py --sync before releasing a new version")

    # The portable format discovers skills and transport from fixed root paths.
    manifest.pop("skills")
    manifest.pop("mcpServers")
    extension = {key: manifest.pop(key) for key in ("interface", "requires_local_executor")}
    portable = {"$schema": SCHEMA + "plugin.schema.json", **manifest, "extensions": {"com.openai": extension}}
    # Client-specific timeout overrides are valid only in the Codex compatibility manifest.
    stdio = {"type": "stdio", "command": server["command"], "args": args}
    transport = {"$schema": SCHEMA + "mcp.schema.json", "mcpServers": {"romania": stdio}}
    files = {"plugin.json": encode(portable), "mcp.json": encode(transport)}
    skill = "skills/romanian-companies/SKILL.md"
    files[skill] = (PLUGIN / skill).read_text(encoding="utf-8").encode()
    files["assets/icon.png"] = (PLUGIN / "assets/icon.png").read_bytes()
    out.mkdir(exist_ok=True, parents=True)
    target = out / f"romania-mcp-{version}-desktop.zip"
    with ZipFile(target, "w") as archive:
        for path, data in files.items():
            entry = ZipInfo(path)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "build")
    parser.add_argument("--sync", action="store_true", help="Update the marketplace plugin to the project version first")
    options = parser.parse_args()
    print(package(options.out, options.sync))
