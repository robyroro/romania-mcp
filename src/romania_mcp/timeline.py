"""Dated events observed locally. A fiscal year end is not a filing date."""

from . import anaf, datasets, market


def timeline(store, cui, limit=50, offset=0):
    market.bounds(limit, offset)
    cui = anaf.clean_cui(cui)
    events = []

    def add(when, kind, source, **facts):
        if when:
            events.append({"date": str(when)[:10], "type": kind, "source": source, **facts})

    registry = datasets.registry(store, cui)
    add(registry.get("registered_on"), "registration", "ONRC")
    history = store.history(cui, 1)
    report = history[0]["report"] if history else {}
    company = report.get("company") or {}
    if not registry.get("registered_on"):
        add(company.get("registered_on"), "registration", "ANAF")
    for field in ("inactive_since", "reactivated_on"):
        add(company.get(field), field, "ANAF")
    for period in company.get("vat_periods") or []:
        add(period.get("from"), "vat_start", "ANAF")
        add(period.get("to"), "vat_end", "ANAF")
    for case in (report.get("court_cases") or {}).get("cases", []):
        for kind, when in (("case_candidate", case.get("registered")),
                           ("hearing_candidate", (case.get("next_hearing") or {}).get("date"))):
            add(when, kind, "Portal Just", number=case["number"], court=case["court"], certainty="candidate")
    with store.connect() as db:
        years = set()
        for row in db.execute("select year,revenue,net_result from financials where cui=? and year in "
                              "(select cast(substr(period_start,1,4) as int) from datasets where kind='finance')", (cui,)):
            years.add(row["year"])
            add(f"{row['year']}-12-31", "fiscal_year_end", "MF", **dict(row))
        for row in report.get("financial_analysis", []):
            if row["year"] not in years:
                add(f"{row['year']}-12-31", "fiscal_year_end", "ANAF", **row)
        for row in db.execute("select saved_at,id from snapshots where cui=?", (cui,)):
            add(row["saved_at"], "snapshot", "local", snapshot_id=row["id"])
        for row in db.execute("select title,start_on,end_on from eu_projects where beneficiary_cui=?", (cui,)):
            add(row["start_on"], "project_start", "Kohesio", title=row["title"])
            add(row["end_on"], "project_end_date", "Kohesio", title=row["title"])
        for row in db.execute("""select * from (select c.*, row_number() over(partition by record_id
            order by d.published_on desc,d.imported_at desc,d.id) as seq from contracts c join datasets d
            on d.id=c.dataset_id where supplier_cui=?) where seq=1""", (cui,)):
            add(row["signed_on"], "contract", "SEAP", buyer=row["buyer"], title=row["title"],
                value=row["value"], currency=row["currency"])
    events.sort(key=lambda e: (e["date"], e["type"]), reverse=True)
    return {"cui": cui, "events": events[offset:offset + limit], "total": len(events), "offset": offset,
            "datasets": sorted({r["kind"] for r in datasets.manifests(store)}),
            "latest_snapshot": history[0]["saved_at"] if history else None,
            "note": "Local imports and latest saved report only. Save a snapshot for ANAF and court candidates. "
                    "Fiscal year ends are not filing dates. Scheduled hearings and project dates can change."}
