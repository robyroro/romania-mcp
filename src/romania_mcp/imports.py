"""Financial statements and quarterly SEAP downloads from their public publishers."""

import asyncio
import calendar
import csv
import gzip
import hashlib
import json
import re
import shutil
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from . import anaf, datasets
from .common import fold
from .evidence import now
from .index import RELEASES
from .storage import Store

ATTRIBUTION = "Ministerul Finanțelor, data.gov.ro, CC BY 4.0. Selected fields from WEB_UU_AN, WEB_BL_BS_SL_AN and WEB_IR_AN, grouped by fiscal year."
COLUMNS = "year,cui,caen,revenue,net_result,employees,debts,equity"


def official(resource):
    url = resource["url"]
    if urlparse(url).scheme != "https" or urlparse(url).netloc != "data.gov.ro":
        raise ValueError("Expected an HTTPS file on data.gov.ro")
    return url


def published(resource):
    return datasets.day((resource.get("last_modified") or resource.get("created") or "")[:10])


async def download(client, resource, path):
    digest = await datasets.download(client, official(resource), path)
    if resource.get("size") and path.stat().st_size != int(resource["size"]):
        raise ValueError("Incomplete download or stale file size at data.gov.ro. Previous data kept.")
    return digest


def financial_sources(packages):
    sources = {}
    for package in packages:
        if (package.get("organization") or {}).get("name") != "mfp":
            continue
        for item in package.get("resources", []):
            match = re.fullmatch(r"web_(uu|bl_bs_sl|ir)_an(20\d\d)\.txt", item["url"].split("/")[-1], re.I)
            if match:
                year, layout = int(match[2]), match[1].lower()
                group = sources.setdefault(year, {})
                if layout not in group or published(item) > published(group[layout]):
                    group[layout] = {**item, "license": package.get("license_title")}
    return {y: group for y, group in sources.items() if "uu" in group}


def load_year(store, year, files):
    with store.connect() as db:
        db.execute("delete from financials where year=?", (year,))
        db.execute("delete from datasets where kind='finance' and period_start=?", (f"{year}-01-01",))
        return [load_file(db, year, *args) for args in files]


def load_file(db, year, layout, path, url, date, digest, license):
    """Three general filing layouts share the same indicators. An absent amount stays absent."""
    identity = f"finance-{year}-{layout}"
    count = skipped = 0
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        if next(reader, []) != ["CUI", "CAEN", *(f"I{i}" for i in range(1, 21))]:
            raise ValueError("Unexpected WEB_UU_AN columns")
        for row in reader:
            try:
                if len(row) != 22 or (row[1] and not re.fullmatch(r"\d{1,4}", row[1])):
                    raise ValueError("Malformed financial record")
                cui = anaf.clean_cui(row[0])
                revenue, profit, loss, employees, debts, equity = (
                    int(row[i]) if row[i] else None for i in (14, 19, 20, 21, 8, 11))
                net = None if profit is loss is None else (profit or 0) - (loss or 0)
                db.execute("insert into financials values (?,?,?,?,?,?,?,?)", (
                    year, cui, row[1].zfill(4) if row[1] else None, revenue, net, employees, debts, equity))
                count += 1
            except (ValueError, OverflowError):
                skipped += 1
        if not count or skipped > max(10, count // 20):
            raise ValueError("Too many invalid records. Previous data kept.")
        db.execute("insert or replace into datasets values (?,?,?,?,?,?,?,?,?,?,?)", (
            identity, "finance", url, datasets.day(date), f"{year}-01-01", f"{year}-12-31",
            now(), count, skipped, digest, license))
    return {"year": year, "rows": count, "skipped": skipped, "source_url": url, "sha256": digest}


async def pull_finance(client, store, years=None, official_only=False, force=False):
    if not official_only:
        for release in await _releases(client):
            if release["tag_name"].startswith("financial-index-") and not release.get("draft"):
                assets = {a["name"]: a["browser_download_url"] for a in release["assets"]}
                if "finance.json" not in assets:
                    continue
                response = await client.get(assets["finance.json"])
                response.raise_for_status()
                manifest = response.json()
                covered = manifest["years"]
                if years and not set(years) <= set(covered):
                    break
                return await pull_prebuilt(client, store, assets, manifest, years or covered, force)
    found = await datasets.action(client, "package_search", q="situatii financiare", rows=100)
    sources = financial_sources(found["results"])
    years = sorted(set(years or sorted(sources, reverse=True)[:2]))
    if not years or not set(years) <= set(sources):
        raise ValueError(f"No matching WEB_UU_AN file. Available years: {sorted(sources)}")
    results = []
    with tempfile.TemporaryDirectory() as folder:
        for year in years:
            group = sources[year]
            existing = {(d["source_url"], d["published_on"]) for d in datasets.manifests(store, "finance")
                        if d["period_start"] == f"{year}-01-01"}
            if not force and existing == {(official(item), published(item)) for item in group.values()}:
                results.append({"year": year, "status": "up_to_date"})
                continue
            files = []
            for layout, item in sorted(group.items()):
                path = Path(folder) / (layout + ".txt")
                digest = await download(client, item, path)
                files.append((layout, path, official(item), published(item), digest, item["license"]))
            results.extend(await asyncio.to_thread(load_year, store, year, files))
    return {"source": "data.gov.ro", "files": results, "attribution": ATTRIBUTION}


async def _releases(client):
    import httpx
    try:
        response = await client.get(RELEASES)
        response.raise_for_status()
        return response.json()
    except httpx.HTTPError:
        return []


def pack(store, out):
    """Package the public rows and the source receipts separately."""
    sources = datasets.manifests(store, "finance")
    if not sources or any(not d["source_url"].startswith("https://data.gov.ro/") for d in sources):
        raise ValueError("A financial index needs official data.gov.ro sources")
    years = sorted({int(d["period_start"][:4]) for d in sources})
    name = "financials.sqlite3.gz"
    out.mkdir(parents=True, exist_ok=True)
    # Only the public financial columns can enter an archive, even if a different Store is passed here.
    with tempfile.TemporaryDirectory() as folder:
        clean = Path(folder) / "finance.sqlite3"
        with store.connect() as db:
            db.execute("attach database ? as public", (str(clean),))
            db.execute(f"create table public.financials as select {COLUMNS} from main.financials order by year,cui")
            db.execute("create unique index public.year_cui on financials(year,cui)")
            db.execute("create index public.sector on financials(year,caen,revenue desc)")
        with clean.open("rb") as src, gzip.open(out / name, "wb", compresslevel=5) as dest:
            shutil.copyfileobj(src, dest)
    digest = hashlib.sha256((out / name).read_bytes()).hexdigest()
    manifest = {"format": 1, "file": name, "years": years, "sha256": digest, "datasets": sources,
                "tag": "financial-index-" + max(d["published_on"] for d in sources),
                "attribution": ATTRIBUTION}
    (out / "finance.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return manifest


async def build_finance(client, out, years=None):
    with tempfile.TemporaryDirectory() as folder:
        store = Store(Path(folder) / "fresh.db", bulk=True)
        await pull_finance(client, store, years, official_only=True)
        return await asyncio.to_thread(pack, store, Path(out))


def merge(store, archive, manifest, years):
    path = archive.with_suffix("")
    with gzip.open(archive, "rb") as src, path.open("wb") as target:
        while chunk := src.read(1024 * 1024):
            if target.tell() + len(chunk) > 1_000_000_000:
                raise ValueError("Expanded index exceeds limit")
            target.write(chunk)
    with store.connect() as db:
        db.execute("pragma trusted_schema=off")
        db.execute("attach database ? as src", (str(path),))
        if db.execute("pragma src.quick_check").fetchone()[0] != "ok":
            raise ValueError("Damaged financial index")
        for year in years:
            receipts = [d for d in manifest["datasets"] if d["period_start"] == f"{year}-01-01"]
            db.execute("delete from main.financials where year=?", (year,))
            cursor = db.execute(f"insert into main.financials ({COLUMNS}) select {COLUMNS} from src.financials where year=?", (year,))
            if cursor.rowcount <= 0 or cursor.rowcount != sum(d["row_count"] for d in receipts):
                raise ValueError("Unexpected financial row count")
            db.execute("delete from main.datasets where kind='finance' and period_start=?", (f"{year}-01-01",))
            for receipt in receipts:
                if not re.fullmatch(f"finance-{year}-(uu|ir|bl_bs_sl)", receipt["id"]):
                    raise ValueError("Unexpected financial source")
                db.execute("insert into main.datasets values (?,?,?,?,?,?,?,?,?,?,?)", (
                    receipt["id"], "finance", official({"url": receipt["source_url"]}), receipt["published_on"],
                    receipt["period_start"], receipt["period_end"], now(), receipt["row_count"], receipt["skipped"],
                    receipt["sha256"], receipt["license"]))


async def pull_prebuilt(client, store, assets, manifest, years, force):
    if manifest["format"] != 1:
        raise ValueError("Unsupported financial index version")
    have = datasets.manifests(store, "finance")
    wanted = []
    for year in sorted(set(years)):
        remote = [d for d in manifest["datasets"] if d["period_start"] == f"{year}-01-01"]
        local = [d for d in have if d["period_start"] == f"{year}-01-01"]
        different = {r["sha256"] for r in remote} != {r["sha256"] for r in local}
        if force or not local or (different and max(r["published_on"] for r in local) <= max(r["published_on"] for r in remote)):
            wanted.append(year)
    if wanted:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "finance.db.gz"
            if await datasets.download(client, assets[manifest["file"]], path, limit=400_000_000) != manifest["sha256"]:
                raise ValueError("Financial index SHA-256 mismatch")
            await asyncio.to_thread(merge, store, path, manifest, wanted)
    return {"source": "prebuilt", "imported": wanted, "datasets": datasets.manifests(store, "finance"),
            "attribution": ATTRIBUTION}


async def pull_seap(client, store, year, quarter=None, kind="contracts", force=False):
    if not 2000 <= year <= 2100 or quarter not in (None, 1, 2, 3, 4) or kind not in ("contracts", "direct", "both"):
        raise ValueError("Expected a year, optional quarter 1..4 and contracts, direct or both")
    package = await datasets.action(client, "package_show", id=f"achizitii-publice-{year}")
    resources = {}
    for resource in package["resources"]:
        name = fold(resource.get("name") or "").strip()
        match = re.fullmatch(r"(contracte|achizitii directe)\s+t(?:rim(?:estrul)?\.?)?\s*(iv|iii|ii|i|[1-4])\s+" + str(year), name)
        if not match or not resource["url"].lower().endswith((".xlsx", ".ods", ".csv")):
            continue
        q = int(match[2]) if match[2].isdigit() else ("i", "ii", "iii", "iv").index(match[2]) + 1
        label = "contracts" if match[1] == "contracte" else "direct"
        if (quarter and q != quarter) or kind not in ("both", label):
            continue
        if (q, label) not in resources or published(resource) > published(resources[q, label]):
            resources[q, label] = resource
    if not resources:
        raise ValueError("No matching quarterly SEAP files published in a supported format")
    results = []
    with tempfile.TemporaryDirectory() as folder:
        for (q, label), item in sorted(resources.items()):
            url, when = official(item), published(item)
            start = f"{year}-{q * 3 - 2:02d}-01"
            end = f"{year}-{q * 3:02d}-{calendar.monthrange(year, q * 3)[1]}"
            identity = f"seap-{year}-{q}-{label}"
            if not force and any(d["id"] == identity and d["published_on"] == when and d["source_url"] == url
                                 for d in datasets.manifests(store, "procurement")):
                results.append({"id": identity, "status": "up_to_date"})
                continue
            path = Path(folder) / ("seap" + Path(url).suffix)
            await download(client, item, path)
            results.append(await asyncio.to_thread(datasets.import_file, store, path, "procurement", url,
                                                   when, start, end, identity, package.get("license_title")))
    return {"files": results, "note": "Published exports only. Contract signing dates may predate the export quarter."}
