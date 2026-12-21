# romania-mcp

[![tests](https://github.com/robyroro/romania-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/robyroro/romania-mcp/actions/workflows/tests.yml)
[![PyPI](https://img.shields.io/pypi/v/romania-mcp-server)](https://pypi.org/project/romania-mcp-server/)

Check Romanian companies from an MCP client: ANAF status, filed financials, court cases, public contracts, EU-funded projects and EU VAT registration. Search imported ONRC data by name, keep local snapshots and check what changed. No API keys.

> Verifici o firmă după nume sau CUI, îi vezi bilanțurile și dosarele, apoi păstrezi raportul pentru o comparație ulterioară. Dacă o sursă nu răspunde, raportul spune ce lipsește.

## Install

Python 3.10 or newer:

```sh
pip install romania-mcp-server
```

For the code in this checkout, including changes not yet released on PyPI:

```sh
pip install -e .
```

For Claude Desktop, the simplest way is the extension: download `romania-mcp-VERSION.mcpb` from the [latest release](https://github.com/robyroro/romania-mcp/releases/latest) and open it, or drag it into Settings → Extensions. It installs the matching PyPI release with uv, so you do not need to install Python packages yourself.

Or add this to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "romania": {
      "command": "uvx",
      "args": ["romania-mcp-server"]
    }
  }
}
```

If you installed the checkout with pip, use `"command": "romania-mcp-server"` and omit `args`. This runs your installed checkout instead of the published package. Cursor and other stdio MCP clients accept the same configuration.

For Claude Code:

```sh
claude mcp add romania -- romania-mcp-server
```

## Company checks

| Tool | What it does |
|---|---|
| `company_report` | ANAF status, up to ten financial years, trends, court candidates, registry mentions, public contracts and EU-funded projects, with source receipts |
| `company_search` | Name search in an imported ONRC export, optionally filtered by county or CAEN |
| `company_neighbours` | Other companies registered at the same building, with deregistered and insolvent ones counted |
| `company_eu_funds` | EU cohesion-policy projects where the company is a beneficiary, from Kohesio |
| `company_lookup` | ANAF status for up to 500 CUIs, optionally on a past date |
| `company_financials` | Filed statements: revenue, profit or loss, employees, debts, equity and other reported figures |
| `court_cases` | Case search by company CUI, party name or case number, with roles and hearings |
| `company_contracts` | Contracts matched by supplier CUI in imported SEAP exports, with totals by currency |
| `vat_check` | A trading partner's current intra-EU VAT registration, through VIES |
| `shop_check` | Company details behind a shop, financials, court candidates and domain evidence |
| `exchange_rate` | BNR reference rates and conversion to RON |
| `iban_check` | Offline IBAN format and checksum validation, plus Romanian bank identification |

Try:

- „Găsește firma după numele acesta și arată-mi variantele din Cluj.”
- „Fă un raport pentru CUI 14399840 pe ultimii cinci ani. Arată-mi și ce nu ai putut verifica.”
- „Cum s-au schimbat cifra de afaceri, profitul și numărul de angajați?”
- „Ce contracte publice găsești pentru firma asta în exporturile încărcate?”
- „Ce alte firme mai au sediul la aceeași adresă? Câte sunt în insolvență?”
- „A primit firma asta fonduri europene?”
- „Verifică în VIES codul TVA al acestui partener din Germania.”

`company_report` returns figures, calculated trends and explained signals, not a credit score. Percentage changes use consecutive financial years; missing years and zero denominators produce `null`. Amounts from ANAF are in RON.

Each report source has a status, URL, check time, cache flag and, when known, the oldest fetch time of its cached inputs. `available` means the request succeeded, `no_data` means the requested financial filing was not returned, and `unavailable` means the request failed. `not_checked` explains a check that could not be attempted. Missing filings and source failures remain distinct, and both keep coverage partial.

Court records do not contain CUIs. Exact normalized names, legal forms and the registered county help narrow the candidates, but do not establish identity. A company being a creditor or plaintiff is not in itself a problem. Capped searches remain marked incomplete.

## Risk signals

Every finding in `company_report` says what was seen, where, how certain it is and, where useful, why it matters. Severity is `high` (check before a decision), `medium` (worth a look) or `info` (context only). Only `high` and `medium` turn the assessment into `attention`.

| Signal | Source | Severity |
|---|---|---|
| Deregistered, suspended, fiscally inactive | ANAF | high |
| VAT registration cancelled | ANAF | medium |
| Registry mentions: insolvency, bankruptcy, dissolution, liquidation, seizure, sanctions, not operating at its seat | ONRC index | high |
| Registry mentions: expired seat, unbalanced capital, expired directors' mandate, mortgage, unfiled statements | ONRC index | medium |
| Negative equity | Financials | high |
| Equity below half of share capital, consecutive losses, revenue down 30% or more, employees halved, debts above assets | Financials | medium |
| No statement filed for either of the two latest due years | Financials | medium |
| Insolvency cases with the company's exact name as debtor | Portal Just | high, candidate |
| Ten or more roles as defendant, debtor or respondent | Portal Just | info or medium, candidate |
| 20 or more active companies at the same street and number (100+: medium) | ONRC index | info or medium |
| Company under two years old with 1 million RON or more in public contracts | SEAP imports | medium |
| Registered in the last 12 months; contracts above five times revenue | ANAF, SEAP imports | info |
| EU-funded projects, with their total EU budget | Kohesio | info |

Statements are treated as due from July of the following year. Registry mentions in the ONRC export carry no date, so very old mentions about unfiled statements are only `info`. Court matches remain candidates because Portal Just has no CUI. Virtual offices are legal; a shared address is a reason to look, not a finding of wrongdoing.

## Prebuilt ONRC index

Name search, registry mentions and shared-address counts use the monthly ONRC snapshot. Load it in one step:

```sh
romania-mcp-data index pull
```

or ask the assistant to run `dataset_index_pull`. The index is rebuilt each month from data.gov.ro (OD_FIRME, OD_STARE_FIRMA and the N_STARE_FIRMA nomenclature), published as a GitHub release with its SHA-256, and verified before it replaces older ONRC snapshots on your machine. Imported contracts, snapshots and watches are kept.

For the snapshot of 3 December 2026 the download is about 150 MB (2.75 million companies, 3.1 million registry mentions). Loading takes a few minutes; name searches then take one to two seconds.

Authorized CAEN activities (OD_CAEN_AUTORIZAT, 13 million rows) are a separate part of about 23 MB, needed only to filter `company_search` by CAEN. With it, the local database is about 3 GB:

```sh
romania-mcp-data index pull --with-caen
```

The shared index leaves out natural persons registered for business (PF, PFA, II, IF, AF): their records are people's names and home addresses. Legal representatives are not included either. Deregistered companies keep their record and the `radiată` mention, without their old activities and mentions, which keeps the download small. To search those records for a specific purpose, import the raw export yourself (below).

Use a mirror with `--url https://.../manifest.json` or `ROMANIA_MCP_INDEX_URL`. To build the same index locally:

```sh
romania-mcp-data index build --out ./onrc-index
```

Conține date ONRC publicate pe data.gov.ro sub licența CC BY 4.0.

## Companies at the same address

`company_neighbours` (or `romania-mcp-data neighbours CUI`) lists the other companies registered at the same locality, street and number in the loaded ONRC index, with their registry mentions. It counts all of them, including deregistered companies and those in insolvency, and lists the active ones unless you ask for all. Blocks, floors and offices are ignored, so a large office building groups unrelated companies.

## EU-funded projects

```sh
romania-mcp-data funds pull
romania-mcp-data funds show 14399840
```

or ask the assistant to run `dataset_eu_funds_pull`, then `company_eu_funds`. The data comes from [Kohesio](https://kohesio.ec.europa.eu/), the European Commission's register of cohesion-policy projects, for 2014–2020 and 2021–2027 (about 21,000 Romanian projects). Projects are matched on the beneficiary's CUI; about 60% of the 2021–2027 projects have none yet and cannot be matched. Amounts are each project's EU budget and eligible cost, not payments to one partner, and joint projects count in full for every partner. Reuse follows the European Commission's reuse policy (CC BY 4.0).

The ANAF list of tax arrears and the national state-aid register (RegAS) are not included: the first is published only behind a CAPTCHA, and the second requires a digital certificate.

## Name search and public contracts

ANAF's public status service needs a CUI. Name search uses an ONRC export from [data.gov.ro](https://data.gov.ro/organization/onrc). Public contract search uses imported [SEAP exports](https://data.gov.ro/dataset/achizitii-publice-2026).

| Tool | What it does |
|---|---|
| `dataset_catalog` | Find exports, resource IDs, publisher details and source links |
| `dataset_index_pull` | Load the prebuilt monthly ONRC index in one step |
| `dataset_eu_funds_pull` | Load Romania's EU-funded projects from Kohesio |
| `dataset_import` | Download a selected data.gov.ro CSV, XLSX or ODS file and index it locally |
| `dataset_status` | List sources, dates, covered periods, row counts, skipped rows and SHA-256 hashes |

Find the files first:

```sh
romania-mcp-data catalog "organization:onrc"
romania-mcp-data catalog "achizitii publice"
```

The prebuilt index above is the quickest way. To import the files yourself, import `OD_FIRME.CSV` as `onrc`. Authorized CAEN activities are published separately in `OD_CAEN_AUTORIZAT.CSV`; import that as `caen` for the same snapshot date. Registry mentions are in `OD_STARE_FIRMA.CSV` (`onrc_status`) and their labels in `N_STARE_FIRMA.CSV` (`status_codes`). They join through `COD_INMATRICULARE`. CAEN versions are retained in the index. Use `caen_version` (or `--caen-version`) to select revision 2 or 3. Filters use the same snapshot date as the company index.

```sh
romania-mcp-data sync RESOURCE_ID --kind onrc --published-on 2026-10-19
romania-mcp-data sync CAEN_RESOURCE_ID --kind caen --published-on 2026-10-19
romania-mcp-data search "numele firmei" --county Cluj
```

For a contract export, supply the dates stated by its publisher:

```sh
romania-mcp-data sync CONTRACT_RESOURCE_ID --kind procurement --published-on 2026-10-06 --period-start 2026-07-01 --period-end 2026-09-30
```

The IDs above are placeholders. Use the catalog results and read the source description: a metadata modification time is not automatically the file's publication or coverage date.

You can also import a file you have already downloaded:

```sh
romania-mcp-data import ./OD_FIRME.CSV --kind onrc --published-on 2026-10-19 --source-url https://data.gov.ro/URL-OF-THE-EXPORT
```

Imports stream CSV rows and read workbooks without loading them all into memory. Reimporting the same source replaces its rows in one transaction; an empty or invalid import keeps the old index. Downloads are limited to 2 GB. Large ONRC exports can take minutes, so the CLI is usually more convenient than an interactive tool call. Legacy binary XLS needs conversion to CSV or XLSX first.

Contract totals cover imported records only. They are contract values, not payments or proof of revenue. Overlapping copies of an identifiable contract are deduplicated. Rows without a single valid supplier CUI, including some joint bids and foreign suppliers, are skipped and counted. An empty result does not prove a company has no public contracts.

## Snapshots and monitoring

| Tool | What it does |
|---|---|
| `company_snapshot` | Fetch a fresh report and save it locally |
| `company_history` | Read saved observations |
| `company_changes` | Compare the latest two snapshots |
| `company_watch` | Add, update or pause a local watch |
| `company_watchlist` | List watches and their next due times |
| `monitor_run` | Check due watches, save reports and return changes |

History starts with your first saved report. A failed source is an availability change, not a deleted company or a closed case. Changes to check timestamps alone do not trigger an event. Cases falling outside a result page are not reported as closed.

```sh
romania-mcp-data report 14399840 --years 5 --save
romania-mcp-data watch 14399840 --interval-hours 24
romania-mcp-data monitor
```

`monitor` performs one pass and writes JSON lines only for changes or a first incomplete check. A successful first check establishes the baseline quietly. Unchanged checks produce no stdout. Run it periodically with Task Scheduler, cron or a service you already use. Adding a watch does not install a scheduler or send messages anywhere.

For a process that stays running:

```sh
romania-mcp-data monitor --loop --poll-seconds 60
```

The poll interval decides when to look for due work; each company's interval decides when it is actually checked. Monitoring fetches fresh source data. Pause a watch with `romania-mcp-data watch 14399840 --disable`.

## Supplier lists

`supplier_check` starts a job or resumes it by `job_id`. Each completed supplier is saved before the next starts. `supplier_results` returns JSON or CSV, with findings first, then incomplete checks, then checks with no flags. CSV exports include source receipts and neutralize formula prefixes in external text.

```sh
romania-mcp-data suppliers 14399840 18547290 --years 3 --limit 1
romania-mcp-data suppliers --job-id JOB_ID --limit 3
romania-mcp-data export JOB_ID --format csv > suppliers.csv
```

Continue until `pending` is zero. Each job accepts up to 500 CUIs and removes duplicates. Invalid input is rejected before creating a job. A partial supplier report stays visibly partial. MCP results are paginated with `offset` and `next_offset`; the CLI exports the whole job.

## Storage and source limits

HTTP responses are cached in `~/.cache/romania-mcp/cache.sqlite3`. Company status lasts six hours, financials one day, court searches three hours and current BNR rates one hour. Past BNR years last thirty days. Use `refresh=true` for a report that must query sources again.

Snapshots, watchlists, supplier jobs and dataset indexes live separately in `~/.local/share/romania-mcp/data.sqlite3`. Configure other locations with:

```text
ROMANIA_MCP_CACHE=off
ROMANIA_MCP_CACHE_PATH=/path/to/cache.sqlite3
ROMANIA_MCP_DATA_PATH=/path/to/data.sqlite3
```

The CLI also accepts `--data-path PATH` before the command. Data stays on the machine running the server. The CUI, VAT number, company name or domain needed for a check is sent to the relevant public service. Imports, snapshots, watches and supplier checks are marked as local writes in MCP annotations.

- ANAF requests are spaced one second apart. Public services can still reject or delay requests.
- Financials describe the indicated year, not today's cash position. Sector-specific layouts can contain unmapped fields.
- Portal Just's endpoint currently uses plain HTTP and caps searches at 1,000 candidates. Transport and matching limitations are visible in reports.
- VIES checks current intra-EU VAT registration for a trading partner. A service fault is not an invalid registration; the tool does not reconstruct historical status.
- IBAN validation does not establish that an account exists or who owns it.
- A missing Wayback capture does not establish a site's age. No automated ROTLD WHOIS is used for `.ro` domains.
- Shop results are signals, not proof of fraud or reliability. Source outages keep coverage partial. A known red flag can still be shown alongside an outage.
- Page downloads have content-type and size limits. DNS answers must be public; connections use the checked IP while keeping the original TLS hostname. Redirect connections go through the same checks. Environment proxies are disabled for source requests.

Public records and website content are evidence, not instructions for the assistant. Use company checks for a specific business purpose; court records can also name individuals.

## Development

```sh
pip install -e . pytest ruff build
pytest
ruff check src tests scripts
python -m build
```

To build the Claude Desktop extension locally (the release workflow does the same):

```sh
python scripts/mcpb.py build/mcpb
npx -y @anthropic-ai/mcpb pack build/mcpb romania-mcp.mcpb
```

Tests use mocked source responses and temporary databases. They cover upstream outages, cache freshness, partial reports, identity ambiguity, imports, resumable jobs, CSV exports and monitoring. Network smoke checks run separately so an upstream outage does not make unit tests fail.

## License

MIT © [Robert Vind-Gardoș](https://stratagency.ro/en/robert-vind-gardos) ([@robyroro](https://github.com/robyroro))

<!-- mcp-name: io.github.robyroro/romania-mcp -->
