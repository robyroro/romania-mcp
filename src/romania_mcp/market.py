"""Local market queries. Sales and activity come from filings, geography from ONRC."""

from collections import Counter
from datetime import date
from statistics import median
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import anaf, datasets
from .common import fold


class Filters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)
    year: int | None = Field(None, ge=2000, le=2100, description="Latest loaded fiscal year by default.")
    caen: str | None = Field(None, pattern=r"^[0-9]{4}$", description="Four-digit CAEN in the filing.")
    county: str | None = Field(None, min_length=1, max_length=80, description="Current ONRC county.")
    min_revenue: int | None = Field(None, ge=0, description="Minimum turnover in RON.")
    max_revenue: int | None = Field(None, ge=0, description="Maximum turnover in RON.")
    min_profit: int | None = Field(None, description="Minimum net result in RON. Use 1 for profitable firms.")
    min_employees: int | None = Field(None, ge=0, description="Minimum average employee count.")
    max_employees: int | None = Field(None, ge=0, description="Maximum average employee count.")
    min_growth: float | None = Field(None, description="Minimum year-on-year turnover growth in percent.")
    registered_since: date | None = Field(None, description="Earliest registration date, inclusive.")
    registered_until: date | None = Field(None, description="Latest registration date, inclusive.")
    sort: Literal["revenue", "net_result", "growth", "employees", "margin", "cui"] = Field("revenue", description="Descending order, then CUI.")


def bounds(limit, offset):
    if not 1 <= limit <= 200 or offset < 0:
        raise ValueError("Use limit 1..200 and a nonnegative offset")


def context(store, year=None):
    data = datasets.manifests(store)
    filings = sorted([d for d in data if d["kind"] == "finance"], key=lambda d: d["period_start"], reverse=True)
    years = sorted({int(d["period_start"][:4]) for d in filings}, reverse=True)
    onrc = max((d for d in data if d["kind"] == "onrc"),
               key=lambda d: (d["published_on"], d["imported_at"]), default=None)
    return {"year": year or (years[0] if years else None), "years": years, "filings": filings, "onrc": onrc,
            "note": "WEB_UU_AN, WEB_BL_BS_SL_AN and WEB_IR_AN where available. RON, nominal. Geography and names use the latest local ONRC snapshot. "
                    "Growth requires a positive prior year and the same reported CAEN. CAEN revisions are not mapped."}


def require(ctx, geography=False, growth=False):
    if ctx["year"] not in ctx["years"] or (growth and ctx["year"] - 1 not in ctx["years"]):
        raise ValueError("Load the required financial years with dataset_financials_pull first")
    if geography and not ctx["onrc"]:
        raise ValueError("Load dataset_index_pull for county and registration filters")


def enrich(db, ctx, rows):
    if ctx["onrc"]:
        for row in rows:
            info = db.execute("select name,county,registered_on from companies where dataset_id=? and cui=?",
                              (ctx["onrc"]["id"], row["cui"])).fetchone()
            if info:
                row.update(dict(info))
    return rows


GROWTH = "case when p.revenue>0 and p.caen=f.caen then (f.revenue-p.revenue)*100.0/p.revenue end"
MARGIN = "case when f.revenue>0 then f.net_result*100.0/f.revenue end"
BASE = f"""select f.*, {GROWTH} growth, {MARGIN} margin from financials f
           left join financials p on p.year=f.year-1 and p.cui=f.cui"""


def query(ctx, filters):
    args = [ctx["year"]]
    where = ["f.year=?"]
    geo = bool(filters.county or filters.registered_since or filters.registered_until)
    require(ctx, geo, filters.min_growth is not None)
    for lo, hi in ((filters.min_revenue, filters.max_revenue), (filters.min_employees, filters.max_employees),
                   (filters.registered_since, filters.registered_until)):
        if lo is not None and hi is not None and lo > hi:
            raise ValueError("Lower bound exceeds upper bound")
    sql = BASE
    if geo:
        sql += " join companies c on c.cui=f.cui and c.dataset_id=?"
        args.insert(0, ctx["onrc"]["id"])
    for condition, val in (
        ("f.caen=?", filters.caen), ("f.revenue>=?", filters.min_revenue), ("f.revenue<=?", filters.max_revenue),
        ("f.net_result>=?", filters.min_profit), ("f.employees>=?", filters.min_employees),
        ("f.employees<=?", filters.max_employees), (GROWTH + ">=?", filters.min_growth),
        ("c.county_key=?", fold(filters.county) if filters.county else None),
        ("c.registered_on>=?", filters.registered_since), ("c.registered_on<=?", filters.registered_until),
    ):
        if val is not None:
            where.append(condition)
            args.append(val.isoformat() if isinstance(val, date) else val)
    return sql + " where " + " and ".join(where), args


def rounded(row):
    return {k: round(v, 2) if isinstance(v, float) else v for k, v in dict(row).items()}


def discover(store, filters, limit=20, offset=0):
    bounds(limit, offset)
    ctx = context(store, filters.year)
    sql, args = query(ctx, filters)
    with store.connect() as db:
        count_sql = sql if filters.min_growth is not None else sql.replace(BASE, "select f.cui from financials f")
        total = db.execute(f"select count(*) from ({count_sql})", args).fetchone()[0]
        rows = [rounded(r) for r in db.execute(sql + f" order by {filters.sort} desc,f.cui limit ? offset ?",
                                                (*args, limit, offset))]
        enrich(db, ctx, rows)
    return {**ctx, "companies": rows, "total": total, "offset": offset,
            "next_offset": offset + limit if offset + limit < total else None}


def compare(store, cuis, year=None):
    ids = list(dict.fromkeys(anaf.clean_cui(c) for c in cuis))
    if not 1 <= len(ids) <= 50:
        raise ValueError("Compare 1..50 different CUIs")
    ctx = context(store, year)
    require(ctx)
    with store.connect() as db:
        rows = [rounded(r) for cui in ids for r in db.execute(BASE + " where f.year=? and f.cui=?", (ctx["year"], cui))]
        enrich(db, ctx, rows)
    return {**ctx, "companies": rows, "missing": sorted(set(ids) - {r["cui"] for r in rows})}


def overview(store, caen, year=None, county=None, limit=10):
    bounds(limit, 0)
    ctx = context(store, year)
    require(ctx, bool(county))
    history, leaders = [], []
    regions = Counter()
    with store.connect() as db:
        for period in ctx["years"]:
            if period > ctx["year"]:
                continue
            sql, args = query({**ctx, "year": period}, Filters(caen=caen, county=county))
            items = [dict(r) for r in db.execute(sql + " order by f.revenue desc,f.cui", args)]
            summary = {"year": period, "count": len(items)}
            for field in ("revenue", "net_result", "employees", "margin"):
                values = [r[field] for r in items if r[field] is not None]
                summary[field] = {"observed": len(values), "median": round(median(values), 2) if values else None}
                if field != "margin":
                    summary[field]["total"] = sum(values) if values else None
            history.append(summary)
            if period == ctx["year"]:
                if ctx["onrc"]:
                    enrich(db, ctx, items)
                    regions.update(r.get("county") or "Unknown" for r in items)
                leaders = [rounded(r) for r in items if r["revenue"] is not None][:limit]
    return {**ctx, "caen": caen, "county": county, "history": history, "by_county": dict(regions.most_common()),
            "leaders": leaders, "scope": "Sum of reported turnover, not a measure of final demand. Each year uses its own filers."}


def peers(store, cui, year=None, same_county=False, limit=10, benchmark=False):
    bounds(limit, 0)
    result = compare(store, [cui], year)
    if not result["companies"] or not result["companies"][0]["caen"]:
        raise ValueError("No filing with a CAEN for the selected company and year")
    target = result.pop("companies")[0]
    if same_county and not target.get("county"):
        raise ValueError("No ONRC county for this company")
    filters = Filters(caen=target["caen"], county=target.get("county") if same_county else None)
    sql, args = query(result, filters)
    with store.connect() as db:
        rows = [dict(r) for r in db.execute(sql, args)]
        result.update(target=target, cohort_size=len(rows), same_county=same_county)
        if benchmark:
            metrics = {}
            for key in ("revenue", "net_result", "employees", "margin", "growth"):
                values = [round(r[key], 2) for r in rows if r[key] is not None]
                value = target[key]
                metrics[key] = {"observed": len(values), "median": round(median(values), 2) if values else None,
                                "percentile": round(100 * sum(v <= value for v in values) / len(values), 2)
                                if value is not None and values else None}
            return {**result, "metrics": metrics, "method": "Percentage at or below target among observed values including target."}
        if target["revenue"] is None:
            raise ValueError("No turnover for comparison")
        candidates = [r for r in rows if r["cui"] != target["cui"] and r["revenue"] is not None]
        candidates.sort(key=lambda r: (abs(r["revenue"] - target["revenue"]), r["cui"]))
        return {**result, "companies": enrich(db, result, [rounded(r) for r in candidates[:limit]]),
                "method": "Same reported CAEN, nearest turnover in RON. Possible peers, not confirmed competitors."}


def new_companies(store, since, until=None, county=None, caen=None, limit=20, offset=0):
    bounds(limit, offset)
    onrc = context(store)["onrc"]
    if not onrc:
        raise ValueError("Load dataset_index_pull first")
    end = datasets.day(until or onrc["published_on"])
    if datasets.day(since) > end:
        raise ValueError("Invalid interval or ONRC snapshot predates the requested start")
    sql = " from companies c where dataset_id=? and registered_on between ? and ?"
    args = [onrc["id"], since, end]
    if county:
        sql += " and county_key=?"
        args.append(fold(county))
    if caen:
        Filters(caen=caen)
        ids = [r["id"] for r in datasets.manifests(store, "caen") if r["published_on"] == onrc["published_on"]]
        if not ids:
            raise ValueError("Load the ONRC index with_caen=true first")
        sql += """ and exists (select 1 from company_caen a where a.dataset_id=? and
                     a.registration_number=c.registration_number and a.caen=?)"""
        args.extend([ids[0], caen])
    with store.connect() as db:
        total = db.execute("select count(*)" + sql, args).fetchone()[0]
        rows = [dict(r) for r in db.execute("select cui,name,county,registered_on,legal_form" + sql +
                                            " order by registered_on desc,cui limit ? offset ?", (*args, limit, offset))]
    return {"companies": rows, "total": total, "offset": offset, "onrc": onrc,
            "note": "Registration dates in this snapshot. CAEN matches authorized activities across revisions. "
                    "Not proof of current operation."}
