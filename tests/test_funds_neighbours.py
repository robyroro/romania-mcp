import asyncio
import csv

import httpx
import pytest
from conftest import mock_client
from test_index import CODES, FIRME, STARE

from romania_mcp import datasets, reports, signals
from romania_mcp.storage import Store

KOHESIO_HEADERS = ["Operation_Unique_Identifier", "Operation_Local_Identifier", "Operation_Name_English",
                   "Operation_Name_Programme_Language", "Country", "Operation_Start_Date", "Operation_End_Date",
                   "Cofinancing_Rate", "Total_Eligible_Expenditure_amount", "Total_Eligible_Expenditure_Currency",
                   "Project_EU_Budget", "Beneficiary_Unique_Identifier", "Beneficiary_Name",
                   "Beneficiary_Local_Identifier", "Fund_Code", "Programme_Code", "Programme_Name"]


def kohesio_row(project, cuis, name, budget, start="01/09/2023", programme="2021RO16RFPR002"):
    return ["https://linkedopendata.eu/entity/Q1", project, "Digitalisation", "Digitalizare", "Romania", start,
            "31/05/2025", "90.0", str(float(budget) * 1.1), "EUR", budget, "https://linkedopendata.eu/entity/Q2",
            name, cuis, "ERDF", programme, "North East - RO - ERDF"]


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "data.sqlite3")


def kohesio_file(tmp_path, rows, name="kohesio.csv"):
    path = tmp_path / name
    with path.open("w", encoding="utf-8", newline="") as stream:
        csv.writer(stream).writerows([KOHESIO_HEADERS, *rows])
    return path


def test_kohesio_rows_match_every_partner_and_skip_rows_without_a_cui(tmp_path, store):
    path = kohesio_file(tmp_path, [
        kohesio_row("2021RO16RFPR002_1", "14399840", "DANTE INTERNATIONAL SA", "34057.53"),
        kohesio_row("2021RO16RFPR002_2", "18547290|14399840", "VECIN SRL", "100000.0", start="15/02/2024"),
        kohesio_row("2021RO16RFPR002_3", "", "BENEFICIAR FARA CUI", "5000.0"),
        kohesio_row("116363", "RO14399840", "DANTE INTERNATIONAL SA", "10.5000000001", programme="2014RO16RFOP002"),
    ])
    result = datasets.import_file(store, path, "eu_funds", datasets.KOHESIO_FILES["2021-2027"], "2026-12-21")
    assert (result["rows"], result["skipped"]) == (4, 1)
    funds = datasets.eu_funds(store, 14399840)
    assert funds["total"] == 3
    assert funds["eu_budget_by_currency"] == {"EUR": "134068.03"}
    assert funds["projects_by_period"] == {"2021-2027": 2, "2014-2020": 1}
    assert funds["joint_projects"] == 1
    joint = funds["projects"][0]
    assert (joint["project_id"], joint["start_on"], joint["beneficiaries"]) == ("2021RO16RFPR002_2", "2024-02-15", 2)
    assert joint["listed_beneficiary"] == "VECIN SRL"
    assert datasets.eu_funds(store, 18547290)["total"] == 1


def test_kohesio_reimport_replaces_rows_instead_of_adding(tmp_path, store):
    url = datasets.KOHESIO_FILES["2021-2027"]
    first = kohesio_file(tmp_path, [kohesio_row("P1", "14399840", "DANTE", "100.0")], "a.csv")
    second = kohesio_file(tmp_path, [kohesio_row("P1", "14399840", "DANTE", "250.0")], "b.csv")
    datasets.import_file(store, first, "eu_funds", url, "2026-11-01")
    datasets.import_file(store, second, "eu_funds", url, "2026-12-21")
    funds = datasets.eu_funds(store, 14399840)
    assert (funds["total"], funds["eu_budget_by_currency"]) == (1, {"EUR": "250.00"})


def test_eu_funds_not_loaded_says_how_to_load_them(store):
    funds = datasets.eu_funds(store, 14399840)
    assert funds["status"] == "not_loaded" and "dataset_eu_funds_pull" in funds["hint"]


def test_pull_downloads_both_periods_from_kohesio(tmp_path, store):
    body = kohesio_file(tmp_path, [kohesio_row("P1", "14399840", "DANTE", "100.0")]).read_bytes()
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, content=body)

    async def go():
        async with mock_client(handler) as client:
            return await datasets.pull_eu_funds(client, store)
    result = asyncio.run(go())
    assert sorted(seen) == sorted(datasets.KOHESIO_FILES.values())
    assert [d["rows"] for d in result["datasets"]] == [1, 1]
    assert all(d["license"] == datasets.KOHESIO_LICENSE for d in datasets.manifests(store, "eu_funds"))
    # Both files list the same project here, so it shows once per period file.
    assert datasets.eu_funds(store, 14399840)["total"] == 2


def test_funding_signal_is_context_only():
    found = signals.funding_signals({"status": "available", "total": 2, "eu_budget_by_currency": {"EUR": "1500000"},
                                     "projects_by_period": {"2014-2020": 2}, "joint_projects": 0})
    assert [(f["code"], f["severity"]) for f in found] == [("eu_funded_projects", "info")]
    assert "1,500,000 EUR" in found[0]["message"]
    assert signals.funding_signals({"status": "available", "total": 0}) == []
    assert signals.funding_signals({"status": "not_loaded", "total": 3}) == []


def test_eu_funds_change_is_reported_between_snapshots():
    before = {"cui": 1, "coverage": "complete", "sources": {},
              "eu_funds": {"status": "available", "total": 1, "eu_budget_by_currency": {"EUR": "100"}}}
    after = {"cui": 1, "coverage": "complete", "sources": {},
             "eu_funds": {"status": "available", "total": 2, "eu_budget_by_currency": {"EUR": "300"}}}
    delta = reports.changes(before, after)
    assert [c["field"] for c in delta["changes"]] == ["eu_funds.total", "eu_funds.eu_budget_by_currency"]
    assert "eu_funds" in reports.changes(before, {**after, "eu_funds": {"status": "not_loaded"}})["not_comparable"]


@pytest.fixture
def onrc(tmp_path, store):
    folder = tmp_path / "onrc"
    folder.mkdir()
    for kind, rows in (("onrc", FIRME), ("onrc_status", STARE), ("status_codes", CODES)):
        path = folder / f"{kind}.csv"
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            csv.writer(stream, delimiter="^").writerows(rows)
        datasets.import_file(store, path, kind, f"https://data.gov.ro/{kind}.csv", "2026-12-03",
                             exclude_forms=datasets.NATURAL_PERSON_FORMS if kind == "onrc" else ())
    return store


def test_neighbours_list_active_companies_and_count_the_rest(onrc):
    result = datasets.neighbours(onrc, 14399840)
    assert result["status"] == "available"
    assert result["counts"] == {"companies": 2, "deregistered": 1, "insolvency": 1, "active": 1}
    assert [(c["name"], c["insolvency"]) for c in result["companies"]] == [("VECIN SRL", True)]
    assert result["companies"][0]["statuses"] == [{"code": "1107", "label": "insolvență"}]
    everyone = datasets.neighbours(onrc, 14399840, include_deregistered=True)
    assert [(c["name"], c["deregistered"]) for c in everyone["companies"]] == [("RADIAT SRL", True), ("VECIN SRL", False)]
    page = datasets.neighbours(onrc, 14399840, include_deregistered=True, limit=1)
    assert (len(page["companies"]), page["next_offset"]) == (1, 1)


def test_neighbours_need_the_index_and_a_street_number(tmp_path, store):
    assert datasets.neighbours(store, 14399840)["status"] == "not_loaded"
    path = tmp_path / "f.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        csv.writer(stream, delimiter="^").writerows([FIRME[0], ["FARA NUMAR SRL", "14399840", "J40/9/2010",
                                                                "01/02/2010", "SRL", "Cluj", "Cluj-Napoca", "Str. Lungă", "", ""]])
    datasets.import_file(store, path, "onrc", "https://data.gov.ro/f.csv", "2026-12-03")
    assert datasets.neighbours(store, 14399840)["status"] == "no_address"
    with pytest.raises(ValueError):
        datasets.neighbours(store, 14399840, limit=0)
