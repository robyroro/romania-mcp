"""A prebuilt ONRC index: built monthly from data.gov.ro, published as a release asset, pulled in one step.

The shared index leaves out natural persons registered for business (PF, PFA, II, IF, AF): they are people,
and their exports carry names and home addresses. Anyone who needs them can still import the raw export locally.
"""

import asyncio
import hashlib
import json
import lzma
import os
import re
import shutil
import sqlite3
import tempfile
from datetime import date, datetime
from pathlib import Path

from . import datasets
from .evidence import now
from .storage import Store

FORMAT = 1
RELEASES = "https://api.github.com/repos/robyroro/romania-mcp/releases?per_page=30"
TAG_PREFIX = "onrc-index-"
MAX_INDEX = 1_500_000_000
MAX_UNPACKED = 8_000_000_000
PRESET = 6
TABLES = ("companies", "company_caen", "company_status", "status_codes")
# Rebuilt by the receiving store. Shipping them would roughly double the download.
SECONDARY_INDEXES = ("company_name", "company_registration", "company_address", "caen_lookup", "status_lookup",
                     "snapshots_cui", "contract_supplier", "eu_beneficiary", "market_caen", "market_sales")
# File name in the ONRC dataset -> import kind. N_STARE_FIRMA lives in a separate nomenclature dataset.
FILES = {"od_firme.csv": "onrc", "od_caen_autorizat.csv": "caen", "od_stare_firma.csv": "onrc_status",
         "n_stare_firma.csv": "status_codes"}
ATTRIBUTION = ("Conține date ONRC (Oficiul Național al Registrului Comerțului) publicate pe data.gov.ro "
               "sub licența CC BY 4.0.")


def snapshot_date(title):
    found = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", title or "")
    if not found:
        return None
    day, month, year = map(int, found.groups())
    return date(year, month, day).isoformat()


async def latest_sources(client):
    """The newest ONRC company snapshot and the nomenclature published for the same date."""
    result = await datasets.action(client, "package_search", q="organization:onrc", rows=40,
                                   sort="metadata_modified desc")
    snapshots, nomenclatures = {}, {}
    for package in result["results"]:
        title, when = package.get("title", ""), snapshot_date(package.get("title"))
        if not when:
            continue
        files = {Path(r["url"]).name.lower(): r for r in package.get("resources", [])}
        if title.startswith("Firme înregistrate") and {"od_firme.csv", "od_stare_firma.csv"} <= set(files):
            snapshots.setdefault(when, (package, files))
        elif title.startswith("Nomenclatoare") and "n_stare_firma.csv" in files:
            nomenclatures.setdefault(when, (package, files))
    if not snapshots:
        raise ValueError("data.gov.ro lists no ONRC company snapshot")
    published_on = max(snapshots)
    package, files = snapshots[published_on]
    chosen = {name: files[name] for name in FILES if name in files}
    # The nomenclature changes rarely; use the newest one up to the snapshot date.
    earlier = [d for d in nomenclatures if d <= published_on] or list(nomenclatures)
    if earlier:
        chosen["n_stare_firma.csv"] = nomenclatures[max(earlier)][1]["n_stare_firma.csv"]
    return published_on, package, chosen


def build_from_files(paths, published_on, out_dir, source_urls=None, include_natural_persons=False, license=None):
    """paths: {file name: local path}. Writes <tag>.sqlite3.xz and manifest.json into out_dir."""
    published_on = datasets.day(published_on)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    source_urls = source_urls or {}
    tag = TAG_PREFIX + published_on
    work = Path(tempfile.mkdtemp(prefix="romania-mcp-index-"))
    try:
        store = Store(work / "index.sqlite3", bulk=True)
        with store.connect() as db:
            for name in SECONDARY_INDEXES:
                db.execute(f"drop index if exists {name}")
        imports = []
        for name, kind in FILES.items():
            if name not in paths:
                continue
            url = source_urls.get(name) or f"https://data.gov.ro/{name}"
            result = datasets.import_file(
                store, paths[name], kind, url, published_on, license=license,
                exclude_forms=() if include_natural_persons else datasets.NATURAL_PERSON_FORMS)
            imports.append({"file": name, "kind": kind, "source_url": url, "rows": result["rows"],
                            "skipped": result["skipped"], "sha256": result["sha256"],
                            **({"excluded_natural_persons": result["excluded_natural_persons"]}
                               if "excluded_natural_persons" in result else {})})
        if not any(i["kind"] == "onrc" for i in imports):
            raise ValueError("The index needs OD_FIRME.CSV")
        with store.connect() as db:
            db.execute("create index registered_numbers on companies(registration_number)")
            db.execute("""create temp table gone as select distinct registration_number from company_status
                where code=?""", (datasets.DEREGISTERED,))
            db.execute("create index temp.gone_number on gone(registration_number)")
            if not include_natural_persons:
                # Registry mentions and activities of excluded people must not stay behind without their names.
                for table in ("company_caen", "company_status"):
                    db.execute(f"""delete from {table} where not exists (select 1 from companies c
                        where c.registration_number={table}.registration_number)""")
            # A deregistered company keeps its record and that one mention; its old activities and
            # mentions are history that no current check needs.
            db.execute("""delete from company_caen where exists
                (select 1 from gone g where g.registration_number=company_caen.registration_number)""")
            db.execute("""delete from company_status where code<>? and exists
                (select 1 from gone g where g.registration_number=company_status.registration_number)""",
                       (datasets.DEREGISTERED,))
            db.execute("drop index registered_numbers")
            for table in ("snapshots", "watches", "jobs", "job_items", "contracts"):
                db.execute(f"delete from {table}")
            for item in imports:
                if item["kind"] in ("caen", "onrc_status"):
                    table = datasets.KINDS[item["kind"]]
                    item["rows"] = db.execute(f"select count(*) from {table}").fetchone()[0]
                    db.execute("update datasets set row_count=? where kind=?", (item["rows"], item["kind"]))
        parts = {"core": _pack(store.path, work, out_dir / f"{tag}.sqlite3.xz", split_caen=True)}
        caen_file = work / "caen.sqlite3"
        if caen_file.exists():
            parts["caen"] = _pack(caen_file, work, out_dir / f"{tag}-caen.sqlite3.xz")
        manifest = {"format": FORMAT, "tag": tag, "published_on": published_on, "built_at": now(),
                    **parts["core"], "parts": parts,
                    "natural_persons": "included" if include_natural_persons else
                        "excluded (" + ", ".join(sorted(datasets.NATURAL_PERSON_FORMS)) + ")",
                    "deregistered": "record and 'radiată' mention kept; activities and other mentions dropped",
                    "license": license or "Creative Commons Attribution 4.0", "attribution": ATTRIBUTION,
                    "sources": imports}
        (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        return manifest
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _pack(path, work, target, split_caen=False):
    """Vacuum and xz-compress one part. With split_caen, authorized activities move to caen.sqlite3:
    they are over half the data and only the CAEN filter of company_search needs them."""
    raw = sqlite3.connect(path)
    try:
        if split_caen and raw.execute("select count(*) from datasets where kind='caen'").fetchone()[0]:
            raw.execute("attach database ? as part", (str(work / "caen.sqlite3"),))
            schema = {r[0]: r[1] for r in raw.execute(
                "select name, sql from main.sqlite_master where type='table' and name in ('datasets','company_caen')")}
            for name, sql in schema.items():
                raw.execute(sql.replace(f"CREATE TABLE {name}", f"CREATE TABLE part.{name}", 1)
                            .replace(f"create table {name}", f"create table part.{name}", 1))
            raw.execute("insert into part.datasets select * from main.datasets where kind='caen'")
            raw.execute("insert into part.company_caen select * from main.company_caen")
            raw.commit()
            raw.execute("detach database part")
            raw.execute("delete from company_caen")
            raw.execute("delete from datasets where kind='caen'")
            raw.commit()
        raw.execute("pragma journal_mode=delete")
        raw.execute("vacuum")
    finally:
        raw.close()
    digest, size = hashlib.sha256(), 0
    with open(path, "rb") as source, lzma.open(target, "wb", preset=PRESET) as packed:
        shutil.copyfileobj(source, packed, 1024 * 1024)
    with open(target, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    return {"file": target.name, "sha256": digest.hexdigest(), "size": size,
            "unpacked_size": Path(path).stat().st_size}


async def build(client, out_dir, include_natural_persons=False):
    published_on, package, resources = await latest_sources(client)
    with tempfile.TemporaryDirectory(prefix="romania-mcp-onrc-") as folder:
        paths, urls = {}, {}
        for name, resource in resources.items():
            url = resource["url"]
            if not url.startswith("https://data.gov.ro/"):
                raise ValueError("ONRC files must be hosted on data.gov.ro")
            paths[name], urls[name] = Path(folder) / name, url
            await datasets.download(client, url, paths[name])
        return await asyncio.to_thread(build_from_files, paths, published_on, out_dir, urls,
                                       include_natural_persons, package.get("license_title"))


async def find_release(client, url=None):
    """The newest index manifest and the download URL of each of its files."""
    url = url or os.environ.get("ROMANIA_MCP_INDEX_URL")
    if url:
        if not url.startswith("https://"):
            raise ValueError("Use an https manifest URL")
        response = await client.get(url)
        response.raise_for_status()
        manifest = response.json()
        base = url.rsplit("/", 1)[0] + "/"
        return manifest, {part["file"]: base + part["file"] for part in _parts(manifest).values()}
    response = await client.get(RELEASES, headers={"Accept": "application/vnd.github+json"})
    response.raise_for_status()
    for release in response.json():
        if release.get("draft") or not str(release.get("tag_name", "")).startswith(TAG_PREFIX):
            continue
        assets = {a["name"]: a["browser_download_url"] for a in release.get("assets", [])}
        if "manifest.json" not in assets:
            continue
        manifest_response = await client.get(assets["manifest.json"])
        manifest_response.raise_for_status()
        manifest = manifest_response.json()
        if manifest.get("file") in assets:
            return manifest, assets
    raise ValueError("No prebuilt ONRC index has been published yet; import OD_FIRME.CSV with romania-mcp-data sync")


def _parts(manifest):
    return manifest.get("parts") or {"core": {k: manifest[k] for k in ("file", "sha256", "size")}}


def attach(store, path, replace_kinds=()):
    """Copy an unpacked index part into the store in one transaction, replacing the same datasets and older
    snapshots of the same kinds (plus replace_kinds). A failure leaves the store as it was."""
    db = sqlite3.connect(store.path, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        db.execute("attach database ? as idx", (str(path),))
        rows = [dict(r) for r in db.execute("select * from idx.datasets")]
        if not rows:
            raise ValueError("The index part contains no datasets")
        newest = max(r["published_on"] for r in rows)
        kinds = sorted({r["kind"] for r in rows})
        extra = sorted(set(replace_kinds) - set(kinds))
        with db:
            older = [r["id"] for r in db.execute(
                f"""select id from main.datasets where kind in ({",".join("?" * len(kinds))})
                and published_on<=? and id not in (select id from idx.datasets)""", (*kinds, newest))]
            # Other kinds go only when they belong to an older snapshot.
            older += [r["id"] for r in db.execute(
                f"""select id from main.datasets where kind in ({",".join("?" * len(extra))})
                and published_on<?""", (*extra, newest))] if extra else []
            replaced = older + [r["id"] for r in rows]
            marks = ",".join("?" * len(replaced))
            for table in TABLES:
                names = ",".join(r["name"] for r in db.execute(f"pragma idx.table_info({table})"))
                db.execute(f"delete from main.{table} where dataset_id in ({marks})", replaced)
                if names:
                    db.execute(f"insert into main.{table}({names}) select {names} from idx.{table}")
            db.execute(f"delete from main.datasets where id in ({marks})", replaced)
            names = ",".join(rows[0])
            db.execute(f"insert into main.datasets({names}) select {names} from idx.datasets")
    finally:
        db.close()
    return rows, older


async def _fetch_part(client, store, part, url, folder, replace_kinds=()):
    packed, unpacked = Path(folder) / (part["file"]), Path(folder) / (part["file"] + ".sqlite3")
    digest = await datasets.download(client, url, packed, limit=MAX_INDEX)
    if digest != part["sha256"]:
        raise ValueError(f"{part['file']} does not match its published SHA-256; nothing was changed")

    def unpack():
        size = 0
        with lzma.open(packed) as source, open(unpacked, "wb") as target:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                size += len(chunk)
                if size > MAX_UNPACKED:
                    raise ValueError("The index expands beyond the size limit; nothing was changed")
                target.write(chunk)
        packed.unlink()
        check = sqlite3.connect(unpacked)
        try:
            if check.execute("pragma quick_check").fetchone()[0] != "ok":
                raise ValueError("The downloaded index is damaged; nothing was changed")
        finally:
            check.close()
        try:
            return attach(store, unpacked, replace_kinds)
        finally:
            unpacked.unlink()
    return await asyncio.to_thread(unpack)


async def pull(client, store, url=None, force=False, with_caen=False):
    manifest, urls = await find_release(client, url)
    if manifest.get("format") != FORMAT:
        raise ValueError("This index format needs a newer romania-mcp; upgrade the package")
    published_on = datasets.day(manifest["published_on"])
    parts = _parts(manifest)
    if with_caen and "caen" not in parts:
        raise ValueError("This index release has no authorized-activities (CAEN) part")
    have = {d["kind"] for d in datasets.manifests(store) if d["published_on"] >= published_on}
    wanted = ["core"] * ("onrc" not in have or force) + ["caen"] * (with_caen and ("caen" not in have or force))
    if not wanted:
        return {"status": "up_to_date", "published_on": published_on, "datasets": datasets.manifests(store, "onrc")}
    imported, removed = [], []
    with tempfile.TemporaryDirectory(prefix="romania-mcp-pull-") as folder:
        for name in wanted:
            part = parts[name]
            if part["file"] not in urls:
                raise ValueError(f"The release does not contain {part['file']}")
            # A new snapshot makes older CAEN rows unusable for search, so the core part removes them too.
            rows, older = await _fetch_part(client, store, part, urls[part["file"]], folder,
                                            replace_kinds=("caen",) if name == "core" else ())
            imported += rows
            removed += older
    return {"status": "imported", "tag": manifest.get("tag"), "published_on": published_on, "parts": wanted,
            "built_at": manifest.get("built_at"),
            "natural_persons": manifest.get("natural_persons"), "attribution": manifest.get("attribution"),
            "datasets": [{k: d[k] for k in ("id", "kind", "published_on", "row_count", "source_url")} for d in imported],
            "removed_older_datasets": removed,
            **({} if with_caen or "caen" not in parts else
               {"hint": "Authorized CAEN activities are a separate download: pull with with_caen to filter search by CAEN."}),
            "pulled_at": datetime.now().astimezone().isoformat(timespec="seconds")}
