# România MCP for Claude

Check Romanian companies, compare their filed results and search public contracts from Claude. The plugin contains a local MCP server and a skill that helps Claude pick the right checks. Public data needs no API keys.

> Verifici firme după CUI, compari bilanțuri și cauți contracte publice direct din Claude.

## Install

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) on your PATH and Python 3.10 or newer. Check with `uv --version`, then run this in Claude Code 2.1.275 or later:

```text
/plugin install romania-mcp --marketplace robyroro/romania-mcp
```

The server runs on your computer. It works in Claude Code, and in Cowork when the session runs on your computer. Chat on the web and mobile does not start local servers.

The first start downloads the packages and can take longer than Claude waits. If the `romania` server shows as failed, reconnect it from `/mcp`.

If you already added a server named `romania` by hand, remove it to avoid duplicate tools.

## Try it

- „Verifică firma cu CUI 14399840 pe ultimii trei ani.”
- „Ce agenții de publicitate din Cluj au crescut cu cel puțin 20%?”
- „Compară firma asta cu celelalte din domeniul ei.”

Checks by CUI work immediately. Search by name, industry or county needs local indexes, which Claude downloads when you ask for them. The full [documentation](https://github.com/robyroro/romania-mcp#readme) lists every tool and data source.

## What it runs and sends

- **Code:** `uv run` starts `server.py`, which runs the [romania-mcp-server](https://pypi.org/project/romania-mcp-server/) package from PyPI. `uv.lock` fixes the version and hash of every package.
- **Lookups:** CUIs, VAT numbers, names and case numbers go to the public service that answers the question: ANAF, Portal Just or VIES. Exchange rates come from BNR. Portal Just uses plain HTTP.
- **Shop checks:** the server opens the site you name and looks up its domain at archive.org and, except for `.ro` domains, rdap.org.
- **Datasets:** indexes and official files come from GitHub releases, data.gov.ro and Kohesio.
- **Files:** imported data, saved reports and exports stay in `~/.local/share/romania-mcp`. Cached responses stay in `~/.cache/romania-mcp`. They remain after you uninstall the plugin, and you can delete both folders.

The plugin has no telemetry and sends nothing to its author. Claude receives the tool results you ask for. Court records can name individuals, so use them for a specific purpose.

## License

MIT
