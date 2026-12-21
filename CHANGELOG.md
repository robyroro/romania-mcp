# Changelog

## Unreleased

- Prebuilt ONRC index: `romania-mcp-data index pull` or the `dataset_index_pull` tool downloads the monthly snapshot, checks its SHA-256 and loads it in one transaction. A scheduled workflow builds it from data.gov.ro and publishes it as a release. Natural persons (PF, PFA, II, IF, AF) and legal representatives are left out; deregistered companies keep only their record and `radiată`.
- `index build` makes the same index locally. Authorized CAEN activities are a separate part, loaded with `--with-caen`.
- New databases store CAEN rows and registry mentions in `WITHOUT ROWID` tables, roughly halving their size.
- New import kinds `onrc_status` (OD_STARE_FIRMA) and `status_codes` (N_STARE_FIRMA). ONRC imports also keep legal form, registration date and a building-level address key.
- Explained risk signals in `company_report`, each with severity, source, certainty and evidence: registry mentions, shared addresses, VAT cancellation, consecutive losses, equity below half of share capital, employee drop, debts above assets, missing recent filings, many cases as defendant and young companies with large public contracts. Reports add `signal_counts` and a `registry` section.
- `info` signals no longer make the assessment `attention`. Two due years without a filed statement now does.
- Snapshot comparisons report new or removed registry mentions.
- Name search filters before ranking and scans sequentially: about 1.7 s instead of over a minute on a full ONRC snapshot. Legal-form words such as SRL are ignored next to other words.

## 0.2.0

- Company reports with financial trends, source receipts, cache age and incomplete-coverage handling.
- ONRC name search with county and CAEN filters, plus atomic CSV, XLSX and ODS imports from data.gov.ro.
- Public contract search by supplier CUI, with source periods, decimal totals and overlap deduplication.
- VIES checks that distinguish invalid VAT registrations from unavailable services.
- Local snapshots, comparisons, watchlists and a monitor command suitable for an existing scheduler.
- Resumable supplier checks with JSON and CSV exports.
- Fixed ANAF failure handling in shop checks. Unavailable financial and court checks no longer pass as clean results.
- Public-address DNS validation, pinned connections and bounded web-page downloads.
- Added `romania-mcp-data` for imports, reports, supplier jobs and monitoring. Existing stdio commands remain available.

## 0.1.0

First release: `shop_check`, `company_lookup`, `company_financials`, `court_cases`, `exchange_rate`, `iban_check`.
