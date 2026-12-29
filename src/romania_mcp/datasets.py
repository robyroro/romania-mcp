"""Search and import official open-data exports. Imports are atomic and keep their provenance."""

import asyncio
import csv
import hashlib
import json
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlparse

from . import anaf
from .common import fold
from .evidence import now

API = "https://data.gov.ro/api/3/action/"
MAX_DOWNLOAD = 2_000_000_000


def day(value):
    return date.fromisoformat(value).isoformat()


def key(value):
    return re.sub(r"[^a-z0-9]", "", fold(str(value or "")))


KINDS = {"onrc": "companies", "caen": "company_caen", "procurement": "contracts",
         "onrc_status": "company_status", "status_codes": "status_codes", "eu_funds": "eu_projects"}
# Kohesio, the European Commission's register of cohesion-policy projects. One file per programming period.
KOHESIO = "https://kohesio.ec.europa.eu/api/data/object?id=data/"
KOHESIO_FILES = {"2014-2020": KOHESIO + "projects-2014-2020/latest/RO-pp14-20-latest.csv",
                 "2021-2027": KOHESIO + "projects-2021-2027/latest/RO-pp21-27-latest.csv"}
KOHESIO_LICENSE = "European Commission reuse policy (CC BY 4.0)"
# Sole traders, sole proprietorships and family businesses are people. Their names and home addresses
# stay out of shared indexes. AF is the older family association form.
NATURAL_PERSON_FORMS = frozenset({"PF", "PFA", "II", "IF", "AF"})
STREET_WORDS = frozenset({"str", "strada", "bd", "bdul", "blvd", "bulevardul", "b", "dul", "sos", "soseaua",
                          "cal", "calea", "al", "aleea", "int", "intrarea", "spl", "splaiul", "pta", "piata",
                          "nr", "numar", "numarul"})


def address_key(locality, street, number):
    """Building-level key: the same locality, street and number. Blocks, floors and flats are ignored."""
    def tokens(value):
        return [t for t in re.findall(r"[a-z0-9]+", fold(str(value or ""))) if t not in STREET_WORDS]
    street, number = tokens(street), tokens(number)
    if not street or not number or not any(c.isdigit() for c in number[0]):
        return None  # without a street number a match would group a whole street
    return "|".join((" ".join(tokens(locality)), " ".join(street), number[0]))


def registered(value):
    if not value:
        return None
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(value[:10], fmt).date().isoformat()
        except ValueError:
            pass
    return None


async def action(client, name, **params):
    response = await client.get(API + name, params=params)
    response.raise_for_status()
    data = response.json()
    if not data.get("success"):
        raise ValueError("data.gov.ro could not complete the request")
    return data["result"]


async def catalog(client, query, limit=10):
    result = await action(client, "package_search", q=query, rows=limit, sort="metadata_modified desc")
    return {"total": result["count"], "datasets": [
        {"id": d["id"], "title": d["title"], "url": "https://data.gov.ro/dataset/" + d["name"],
         "publisher": (d.get("organization") or {}).get("title"),
         "metadata_modified": d.get("metadata_modified"), "license": d.get("license_title"),
         "resources": [{"id": r["id"], "name": r.get("name"), "format": r.get("format"), "url": r["url"]}
                       for r in d.get("resources", [])]}
        for d in result["results"]],
        "note": "Metadata modification dates do not establish the period covered by a file. Read its title and notes."}


def _rows(path):
    suffix = Path(path).suffix.lower()
    if suffix == ".xlsx":
        from openpyxl import load_workbook
        with zipfile.ZipFile(path) as archive:
            if sum(i.file_size for i in archive.infolist()) > 4_000_000_000:
                raise ValueError("The workbook expands beyond the import limit")
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            # SEAP adds a second 'Legenda' sheet. It contains no records.
            sheet = workbook.worksheets[0]
            iterator = sheet.iter_rows(values_only=True)
            headers = next(iterator, ())
            for values in iterator:
                yield dict(zip(headers, values))
        finally:
            workbook.close()
    elif suffix == ".ods":
        ns = {"t": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
              "x": "urn:oasis:names:tc:opendocument:xmlns:text:1.0"}
        with zipfile.ZipFile(path) as archive:
            if archive.getinfo("content.xml").file_size > 4_000_000_000:
                raise ValueError("The workbook expands beyond the import limit")
            with archive.open("content.xml") as stream:
                headers = None
                for _, element in ET.iterparse(stream, events=("end",)):
                    if element.tag == f"{{{ns['t']}}}table":
                        break  # only the data sheet, not the legend
                    if element.tag != f"{{{ns['t']}}}table-row":
                        continue
                    values = []
                    for cell in element:
                        repeat = min(int(cell.get(f"{{{ns['t']}}}number-columns-repeated", "1")), 512)
                        text = " ".join("".join(p.itertext()) for p in cell.findall("x:p", ns))
                        values.extend([text] * repeat)
                    if headers is None:
                        headers = values
                    elif any(values):
                        yield dict(zip(headers, values))
                    element.clear()
    elif suffix in (".csv", ".txt"):
        with open(path, encoding="utf-8-sig", newline="") as stream:
            sample = stream.read(65536)
            stream.seek(0)
            header = sample.splitlines()[0] if sample else ""
            delimiter = max(("^", ";", "\t", ","), key=header.count)
            yield from csv.DictReader(stream, delimiter=delimiter)
    else:
        raise ValueError("Import a CSV, XLSX or ODS export; legacy XLS must be converted first")


def _get(row, *names):
    for name in names:
        value = row.get(key(name))
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _money(value):
    value = str(value).replace("\xa0", "").replace(" ", "")
    if "," in value:
        value = value.replace(".", "").replace(",", ".")
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("Invalid contract value") from exc
    if not number.is_finite() or number < 0:
        raise ValueError("Invalid contract value")
    return str(number)


def _signed(value):
    if not value:
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(value[:10], fmt).date().isoformat()
        except ValueError:
            pass
    raise ValueError("Unrecognized contract date")


def import_file(store, path, kind, source_url, published_on, period_start=None, period_end=None,
                dataset_id=None, license=None, exclude_forms=()):
    if kind not in KINDS:
        raise ValueError("kind must be " + ", ".join(KINDS))
    published_on = day(published_on)
    period_start = day(period_start) if period_start else None
    period_end = day(period_end) if period_end else None
    if period_start and period_end and period_start > period_end:
        raise ValueError("The period start must precede its end")
    if not source_url.startswith("https://"):
        raise ValueError("Provide the https URL of the source export")
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    dataset_id = dataset_id or hashlib.sha256(source_url.encode()).hexdigest()[:24]
    table = KINDS[kind]
    count = skipped = excluded = 0
    with store.connect() as db:
        previous = db.execute("select kind from datasets where id=?", (dataset_id,)).fetchone()
        if previous and previous["kind"] != kind:
            raise ValueError("This dataset ID was previously imported with a different kind")
        db.execute(f"delete from {table} where dataset_id=?", (dataset_id,))
        for raw in _rows(path):
            if not any(v is not None and str(v).strip() for v in raw.values()):
                continue
            row = {key(k): v for k, v in raw.items() if k is not None}
            try:
                if kind == "onrc":
                    legal_form = _get(row, "forma_juridica", "legal_form")
                    if legal_form.upper() in exclude_forms:
                        excluded += 1
                        continue
                    cui = anaf.clean_cui(_get(row, "cui", "cif"))
                    name = _get(row, "denumire", "name", "denumire firma")
                    if not name:
                        raise ValueError("Missing company name")
                    county = _get(row, "adr_judet", "judet", "county")
                    locality = _get(row, "adr_localitate", "localitate", "locality")
                    street, number = _get(row, "adr_den_strada", "strada"), _get(row, "adr_nr_strada", "numar")
                    db.execute("""insert or replace into companies(dataset_id,cui,name,name_key,county,county_key,
                        caen,registration_number,address,legal_form,registered_on,address_key)
                        values (?,?,?,?,?,?,?,?,?,?,?,?)""", (
                        dataset_id, cui, name, " ".join(re.findall(r"[a-z0-9]+", fold(name))), county,
                        fold(county), _get(row, "caen", "cod caen"),
                        _get(row, "cod_inmatriculare", "nr reg com", "registration_number"),
                        _get(row, "address", "adresa") or " ".join(_get(row, field) for field in
                            ("adr_localitate", "adr_den_strada", "adr_nr_strada")).strip(),
                        legal_form or None, registered(_get(row, "data_inmatriculare", "registered_on")),
                        address_key(locality, street, number)))
                elif kind == "onrc_status":
                    registration = _get(row, "cod_inmatriculare", "registration_number")
                    code = _get(row, "cod", "code")
                    if not registration or not code.isdigit():
                        raise ValueError("Missing registration number or status code")
                    db.execute("insert or replace into company_status values (?,?,?)", (dataset_id, registration, code))
                elif kind == "status_codes":
                    code, label = _get(row, "cod", "code"), _get(row, "denumire", "label")
                    if not code.isdigit() or not label:
                        raise ValueError("Missing status code or label")
                    db.execute("insert or replace into status_codes values (?,?,?)", (dataset_id, code, label))
                elif kind == "eu_funds":
                    project = _get(row, "operation_local_identifier", "project_id")
                    # Joint projects list every partner's CUI, separated by '|'. Amounts are for the whole project.
                    partners = [anaf.clean_cui(c) for c in
                                _get(row, "beneficiary_local_identifier", "beneficiary_cui").split("|") if c.strip()]
                    if not project or not partners:
                        raise ValueError("Missing project ID or beneficiary CUI")
                    programme_code = _get(row, "programme_code")
                    period = _get(row, "programming_period") or (
                        "2021-2027" if programme_code.startswith("2021") else
                        "2014-2020" if programme_code.startswith("2014") else None)
                    eligible, budget = _get(row, "total_eligible_expenditure_amount"), _get(row, "project_eu_budget")
                    values = (_get(row, "operation_name_programme_language", "operation_name_english", "title"),
                              _get(row, "programme_name", "programme"), _get(row, "fund_code", "fund"), period,
                              registered(_get(row, "operation_start_date")), registered(_get(row, "operation_end_date")),
                              _money(eligible) if eligible else None, _money(budget) if budget else None,
                              _get(row, "total_eligible_expenditure_currency", "currency") or "EUR")
                    for cui in dict.fromkeys(partners):
                        db.execute("insert or replace into eu_projects values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                            dataset_id, project, cui, _get(row, "beneficiary_name", "beneficiary"),
                            len(set(partners)), *values))
                elif kind == "caen":
                    registration = _get(row, "cod_inmatriculare", "registration_number")
                    caen = _get(row, "cod_caen_autorizat", "cod caen", "caen")
                    if caen:
                        caen = caen.zfill(4)
                    if not registration or not re.fullmatch(r"\d{4}", caen):
                        raise ValueError("Missing registration number or CAEN code")
                    db.execute("insert or replace into company_caen values (?,?,?,?)", (
                        dataset_id, registration, caen, _get(row, "ver_caen_autorizat", "version")))
                else:
                    supplier_cui = anaf.clean_cui(_get(row, "cui ofertant castigator", "cui furnizor",
                                                     "cif ofertant", "supplier_cui"))
                    buyer = _get(row, "autoritate contractanta", "denumire autoritate contractanta", "buyer")
                    title = _get(row, "denumire contract", "denumire achizitie", "denumire cpv", "title")
                    value = _money(_get(row, "valoare contract (ron)", "valoare cumparare directa", "valoare achizitie (ron)", "value"))
                    signed = _signed(_get(row, "data contract", "data finalizare", "signed_on"))
                    if not buyer or not title:
                        raise ValueError("Missing buyer or contract title")
                    identity = [_get(row, "numar anunt atribuire", "numar achizitie directa", "id"), _get(row, "numar contract"),
                                _get(row, "numar lot"), str(supplier_cui), buyer]
                    if not identity[0] and not identity[1]:
                        identity.extend([signed, title, value])
                    record_id = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
                    db.execute("insert or replace into contracts values (?,?,?,?,?,?,?,?,?)", (
                        dataset_id, record_id, supplier_cui,
                        _get(row, "ofertant castigator", "denumire furnizor", "supplier"), buyer, title, signed,
                        value, _get(row, "currency", "moneda") or "RON"))
                count += 1
            except (ValueError, InvalidOperation):
                skipped += 1
        if not count:
            raise ValueError("No usable rows found. Check the file type, headers and import kind; previous data was kept")
        actual = db.execute(f"select count(*) from {table} where dataset_id=?", (dataset_id,)).fetchone()[0]
        db.execute("insert or replace into datasets values (?,?,?,?,?,?,?,?,?,?,?)", (
            dataset_id, kind, source_url, published_on, period_start, period_end, now(), actual,
            skipped, digest.hexdigest(), license))
    result = {"id": dataset_id, "kind": kind, "rows": actual, "skipped": skipped,
            "published_on": published_on, "sha256": digest.hexdigest(),
            "note": "Rows with missing or invalid identifiers were skipped. This is an export, not a live registry query."}
    if exclude_forms:
        result["excluded_natural_persons"] = excluded
    return result


async def download(client, url, path, limit=MAX_DOWNLOAD):
    """Stream a file to disk with a size cap. Returns its SHA-256."""
    digest = hashlib.sha256()
    async with client.stream("GET", url, timeout=180) as response:
        response.raise_for_status()
        size = 0
        with Path(path).open("wb") as target:
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > limit:
                    raise ValueError(f"Download exceeds the {limit // 1_000_000} MB limit")
                digest.update(chunk)
                target.write(chunk)
    return digest.hexdigest()


async def sync_resource(client, store, resource_id, kind, published_on, period_start=None, period_end=None):
    day(published_on)
    if period_start:
        day(period_start)
    if period_end:
        day(period_end)
    resource = await action(client, "resource_show", id=resource_id)
    package = await action(client, "package_show", id=resource["package_id"])
    url = resource["url"]
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != "data.gov.ro":
        raise ValueError("This importer downloads files hosted on data.gov.ro only")
    suffix = Path(parsed.path).suffix.lower()
    if suffix not in (".csv", ".txt", ".xlsx", ".ods"):
        raise ValueError("Select a CSV, XLSX or ODS resource")
    with tempfile.TemporaryDirectory(prefix="romania-mcp-") as folder:
        path = Path(folder) / ("export" + suffix)
        await download(client, url, path)
        return await asyncio.to_thread(import_file, store, path, kind, url, published_on,
                                       period_start, period_end, resource_id, package.get("license_title"))


async def pull_eu_funds(client, store):
    """Download Kohesio's Romanian project files and replace the previous import of each."""
    results = []
    with tempfile.TemporaryDirectory(prefix="romania-mcp-") as folder:
        for period, url in KOHESIO_FILES.items():
            path = Path(folder) / f"kohesio-{period}.csv"
            await download(client, url, path, limit=500_000_000)
            # 'latest' carries no date of its own; record when it was fetched.
            results.append(await asyncio.to_thread(import_file, store, path, "eu_funds", url, date.today().isoformat(),
                                                   license=KOHESIO_LICENSE))
    return {"status": "imported", "datasets": results,
            "note": "Kohesio lists projects reported by the managing authorities. Recent projects may be missing, "
                    "and projects without a beneficiary CUI cannot be matched to a company."}


def eu_funds(store, cui, limit=20, offset=0):
    with store.connect() as db:
        # Kohesio gives one beneficiary name per project; for joint projects it may be another partner's.
        rows = [dict(r) for r in db.execute("""select p.project_id, p.title, p.programme, p.fund, p.period,
            p.start_on, p.end_on, p.eligible_total, p.eu_budget, p.currency, p.beneficiary listed_beneficiary,
            p.beneficiaries
            from eu_projects p where p.beneficiary_cui=? order by p.start_on desc, p.project_id""", (cui,))]
    totals, periods = {}, {}
    for row in rows:
        if row["eu_budget"]:
            totals[row["currency"]] = totals.get(row["currency"], Decimal(0)) + Decimal(row["eu_budget"])
        periods[row["period"]] = periods.get(row["period"], 0) + 1
    loaded = manifests(store, "eu_funds")
    return {"cui": cui, "status": "available" if loaded else "not_loaded", "total": len(rows),
            # Kohesio amounts carry float artefacts (e.g. 411330.525000001); totals are rounded to cents.
            "eu_budget_by_currency": {k: str(v.quantize(Decimal("0.01"))) for k, v in totals.items()},
            "projects_by_period": periods,
            "joint_projects": sum(r["beneficiaries"] > 1 for r in rows), "projects": rows[offset:offset + limit],
            "offset": offset, "datasets": loaded,
            **({} if loaded else {"hint": "Load EU-funded projects with dataset_eu_funds_pull or romania-mcp-data funds pull"}),
            "note": "Amounts are the EU budget and eligible cost of each whole project, not payments to this company. "
                    "Joint projects count in full for every partner. No match does not prove a company received no EU funds."}


def manifests(store, kind=None):
    with store.connect() as db:
        query = "select * from datasets" + (" where kind=?" if kind else "")
        return [dict(r) for r in db.execute(query + " order by published_on desc", (kind,) if kind else ())]


# Legal-form words match millions of names and narrow nothing.
FORM_WORDS = frozenset({"srl", "sa", "snc", "scs", "sca", "ra", "pfa", "ii", "if", "s", "r", "l", "d", "srld"})


def search(store, name, county=None, caen=None, limit=20, offset=0, caen_version=None):
    tokens = re.findall(r"[a-z0-9]+", fold(name))
    if not tokens:
        raise ValueError("Enter at least part of a company name")
    tokens = [t for t in tokens if t not in FORM_WORDS]
    if not tokens:
        raise ValueError("Enter part of the name besides the legal form, e.g. 'dante' rather than 'srl'")
    clauses = ["c.name_key like ? escape '\\'" for _ in tokens]
    args = ["%" + t + "%" for t in tokens]
    if county:
        clauses.append("c.county_key=?")
        args.append(fold(county))
    if caen:
        condition = """exists(select 1 from company_caen cc join datasets cd on cd.id=cc.dataset_id
            where cc.registration_number=c.registration_number and cc.caen=? and cd.published_on=d.published_on"""
        if caen_version:
            condition += " and cc.version=?"
        condition += ")"
        if caen_version:
            clauses.append(condition)
            args.extend([caen, caen_version])
        else:
            clauses.append("(c.caen=? or " + condition + ")")
            args.extend([caen, caen])
    with store.connect() as db:
        # On a full ONRC export, ranking the whole snapshot before filtering takes minutes, and walking the
        # primary-key index costs millions of random reads. A plain scan with the filters takes under a second.
        prefix = """with ranked as (select c.*, d.published_on,
            row_number() over(partition by c.cui order by d.imported_at desc) rank
            from companies c not indexed join datasets d on d.id=c.dataset_id
            where d.kind='onrc' and d.published_on=(select max(published_on) from datasets where kind='onrc')
            and """ + " and ".join(clauses) + """)
            select c.* from ranked c where c.rank=1"""
        total = db.execute("select count(*) from (" + prefix + ")", args).fetchone()[0]
        rows = [dict(r) for r in db.execute(prefix + " order by c.name,c.cui limit ? offset ?",
                                          (*args, limit, offset))]
    for row in rows:
        row.pop("rank", None)
        row.pop("name_key", None)
        row.pop("county_key", None)
    extra = {}
    onrc_dates = {d["published_on"] for d in manifests(store, "onrc")}
    if caen and not onrc_dates & {d["published_on"] for d in manifests(store, "caen")}:
        extra = {"caen_status": "not_loaded", "caen_hint": "No authorized-activities export matches this snapshot. "
                 "Load it with dataset_index_pull(with_caen=true) or romania-mcp-data index pull --with-caen."}
    return {**extra, "companies": rows, "total": total, "offset": offset, "caen_version": caen_version,
            "datasets": manifests(store, "onrc"),
            "caen_datasets": manifests(store, "caen") if caen else [],
            "status": "available" if manifests(store, "onrc") else "not_loaded",
            **({} if manifests(store, "onrc") else {"hint": "Load the prebuilt index with dataset_index_pull "
                                                          "or romania-mcp-data index pull"}),
            "note": "Choose the matching CUI and verify it with ANAF. Search uses the latest imported ONRC snapshot. "
                    "Authorized CAEN filters require its matching snapshot; specify caen_version when the revision matters."}


def procurement(store, cui=None, since=None, until=None, limit=20, offset=0, *,
                buyer=None, supplier=None, title=None, min_value=None, max_value=None, currency=None):
    if not 1 <= limit <= 200 or offset < 0:
        raise ValueError("Use limit 1..200 and a nonnegative offset")
    clauses, args = [], []
    if cui is not None:
        args.append(cui)
    if since:
        clauses.append("signed_on>=?")
        args.append(day(since))
    if until:
        clauses.append("signed_on<=?")
        args.append(day(until))
    if since and until and day(since) > day(until):
        raise ValueError("Invalid date interval")
    for field, term in (("buyer", buyer), ("supplier", supplier), ("title", title)):
        if term:
            clauses.append(f"instr(fold({field}),?)>0")
            args.append(fold(term))
    if min_value is not None and max_value is not None and Decimal(_money(min_value)) > Decimal(_money(max_value)):
        raise ValueError("Minimum value exceeds maximum")
    if min_value is not None or max_value is not None:
        currency = currency or "RON"
        for op, val in ((">=", min_value), ("<=", max_value)):
            if val is not None:
                clauses.append(f"decimal_cmp(value,?) {op} 0")
                args.append(_money(val))
    if currency:
        clauses.append("currency=?")
        args.append(currency.upper())
    with store.connect() as db:
        db.create_function("fold", 1, fold)
        db.create_function("decimal_cmp", 2, lambda a, b: int(Decimal(a).compare(Decimal(b))))
        # Restrict by supplier before ranking, but apply field filters to the latest revision only.
        query = """with ranked as (select c.*,d.published_on,
            row_number() over(partition by record_id,supplier_cui order by d.published_on desc,d.imported_at desc,d.id) rank
            from contracts c join datasets d on d.id=c.dataset_id"""
        if cui is not None:
            query += " where c.supplier_cui=?"
        query += ") select * from ranked where rank=1"
        if clauses:
            query += " and " + " and ".join(clauses)
        totals, total, rows = {}, 0, []
        digest = hashlib.sha256()
        for row in db.execute(query + " order by signed_on desc,record_id desc", args):
            unit = row["currency"]
            totals[unit] = totals.get(unit, Decimal(0)) + Decimal(row["value"])
            if cui is not None:
                digest.update(json.dumps([row[k] for k in ("record_id", "title", "signed_on", "value", "currency")]).encode())
            if offset <= total < offset + limit:
                rows.append(dict(row))
                rows[-1].pop("rank")
            total += 1
    loaded = manifests(store, "procurement")
    return {"cui": cui, "status": "available" if loaded else "not_loaded",
            "total": total, "value_by_currency": {k: str(v) for k, v in totals.items()},
            "contracts": rows, "offset": offset, "datasets": loaded,
            "next_offset": offset + limit if offset + limit < total else None,
            "records_sha256": digest.hexdigest() if cui is not None and loaded else None,
            "note": "Totals cover imported records only. No matches does not prove the company has no public contracts. "
                    "Joint bids without a single valid supplier CUI are excluded; contract values are not payments."}


DEREGISTERED = "1084"  # 'radiată' in ONRC's N_STARE_FIRMA


def registry(store, cui):
    """What the latest imported ONRC snapshot says about one company: its record, registry mentions
    (OD_STARE_FIRMA) and how many companies share its building-level address."""
    with store.connect() as db:
        latest = db.execute("select max(published_on) from datasets where kind='onrc'").fetchone()[0]
        if latest is None:
            return {"status": "not_loaded", "note": "Import an ONRC snapshot first: romania-mcp-data index pull"}
        row = db.execute("""select c.*, d.published_on, d.source_url from companies c join datasets d on d.id=c.dataset_id
            where c.cui=? and d.kind='onrc' and d.published_on=? order by d.imported_at desc limit 1""",
                         (cui, latest)).fetchone()
        if row is None:
            return {"status": "no_data", "published_on": latest,
                    "note": "This CUI is not in the latest imported ONRC snapshot. Shared indexes leave out sole traders."}
        status_set = db.execute("""select id from datasets where kind='onrc_status' and published_on=?
            order by imported_at desc limit 1""", (latest,)).fetchone()
        codes_set = db.execute("select id from datasets where kind='status_codes' order by published_on desc, imported_at desc limit 1").fetchone()
        statuses = None
        if status_set and row["registration_number"]:
            statuses = [{"code": r["code"], "label": r["label"]} for r in db.execute(
                """select s.code, coalesce(n.label, 'cod ' || s.code) label from company_status s
                left join status_codes n on n.code=s.code and n.dataset_id=?
                where s.dataset_id=? and s.registration_number=? order by s.code""",
                (codes_set["id"] if codes_set else None, status_set["id"], row["registration_number"]))]
        cluster = None
        if row["address_key"]:
            query = "select count(*) from companies c where c.dataset_id=? and c.address_key=?"
            args = [row["dataset_id"], row["address_key"]]
            if status_set:
                query += """ and not exists(select 1 from company_status s where s.dataset_id=?
                    and s.registration_number=c.registration_number and s.code=?)"""
                args += [status_set["id"], DEREGISTERED]
            cluster = {"companies": db.execute(query, args).fetchone()[0], "excludes_deregistered": bool(status_set),
                       "address_key": row["address_key"]}
    return {"status": "available", "published_on": row["published_on"], "source_url": row["source_url"],
            "name": row["name"], "registration_number": row["registration_number"], "legal_form": row["legal_form"],
            "registered_on": row["registered_on"], "address": row["address"], "statuses": statuses,
            "address_cluster": cluster,
            "note": "An export snapshot, not a live registry query. Registry mentions carry no dates in this export."}


INSOLVENCY_WORDS = ("insolvent", "faliment", "reorganizare judiciara", "legii nr. 85/2014")


def neighbours(store, cui, include_deregistered=False, limit=50, offset=0):
    """Other companies registered at the same building (locality, street and number) in the latest ONRC snapshot,
    with their registry mentions. Counts cover every company there; the page lists active ones unless asked."""
    if not 1 <= limit <= 200 or offset < 0:
        raise ValueError("Use limit 1..200 and a non-negative offset")
    base = registry(store, cui)
    if base["status"] != "available":
        return {"cui": cui, **base}
    cluster = base.get("address_cluster")
    if not cluster:
        return {"cui": cui, "status": "no_address", "address": base["address"], "published_on": base["published_on"],
                "note": "The registered address has no street number, so a building-level match is not possible."}
    with store.connect() as db:
        dataset = db.execute("""select id from datasets where kind='onrc' and published_on=?
            order by imported_at desc limit 1""", (base["published_on"],)).fetchone()["id"]
        status_set = db.execute("""select id from datasets where kind='onrc_status' and published_on=?
            order by imported_at desc limit 1""", (base["published_on"],)).fetchone()
        codes_set = db.execute("""select id from datasets where kind='status_codes'
            order by published_on desc, imported_at desc limit 1""").fetchone()
        rows = [dict(r) for r in db.execute("""select cui, name, legal_form, registered_on, registration_number
            from companies where dataset_id=? and address_key=? and cui<>? order by name, cui""",
                                            (dataset, cluster["address_key"], cui))]
        labels = {}
        if status_set:
            numbers = [r["registration_number"] for r in rows if r["registration_number"]]
            for chunk in range(0, len(numbers), 500):
                part = numbers[chunk:chunk + 500]
                for r in db.execute(f"""select s.registration_number, s.code, coalesce(n.label, 'cod ' || s.code) label
                        from company_status s left join status_codes n on n.code=s.code and n.dataset_id=?
                        where s.dataset_id=? and s.registration_number in ({",".join("?" * len(part))})""",
                                    (codes_set["id"] if codes_set else None, status_set["id"], *part)):
                    labels.setdefault(r["registration_number"], []).append({"code": r["code"], "label": r["label"]})
    counts = {"companies": len(rows), "deregistered": 0, "insolvency": 0}
    listed = []
    for row in rows:
        statuses = labels.get(row.pop("registration_number"), []) if status_set else None
        gone = any(s["code"] == DEREGISTERED for s in statuses or [])
        troubled = any(any(w in fold(s["label"]) for w in INSOLVENCY_WORDS) for s in statuses or [])
        counts["deregistered"] += gone
        counts["insolvency"] += troubled and not gone
        if gone and not include_deregistered:
            continue
        listed.append({**row, "deregistered": gone, "insolvency": troubled, "statuses": statuses})
    counts["active"] = counts["companies"] - counts["deregistered"]
    return {"cui": cui, "status": "available", "name": base["name"], "address": base["address"],
            "address_key": cluster["address_key"], "published_on": base["published_on"],
            "statuses_loaded": bool(status_set), "counts": counts, "total_listed": len(listed),
            "companies": listed[offset:offset + limit], "offset": offset,
            "next_offset": offset + limit if offset + limit < len(listed) else None,
            "note": "Matched on locality, street and number; blocks, floors and offices are ignored, so a large office "
                    "building groups unrelated companies. Sole traders are not in the shared index."}
