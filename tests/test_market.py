import asyncio
import csv
import hashlib
import io
import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from conftest import mock_client
from openpyxl import load_workbook

from romania_mcp import (
    dashboard,
    datasets,
    exports,
    imports,
    market,
    reports,
    timeline,
    tracking,
)
from romania_mcp.server import mcp
from romania_mcp.storage import Store


def year_file(path, year, entries):
    with path.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["CUI", "CAEN", *(f"I{i}" for i in range(1, 21))])
        for cui, caen, revenue, profit, employees in entries:
            values = [None] * 22
            values[0:2] = cui, caen
            values[14] = revenue
            if profit is not None:
                values[19:21] = max(profit, 0), max(-profit, 0)
            values[21] = employees
            writer.writerow(values)
    return ("uu", path, "https://data.gov.ro/" + path.name, f"{year+1}-07-01",
            hashlib.sha256(path.read_bytes()).hexdigest(), "CC BY 4.0")


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "market.db")
    for year, entries in [
        (2024, [(19, 7311, 100, -1, 1), (27, 7311, 0, 0, 1), (35, 111, 200, 30, 2)]),
        (2025, [(19, 7311, 120, 10, 4), (27, 7311, 0, -50, 1), (35, 7311, 300, 30, 2), (43, 111, None, None, None)])]:
        imports.load_year(s, year, [year_file(tmp_path / f"{year}.txt", year, entries)])
    onrc = tmp_path / "onrc.csv"
    onrc.write_text("cui,name,county,registered_on\n19,=Test <script>,Cluj,2021-01-03\n27,XYZ SRL,Cluj,2025-03-20\n"
                    "35,TEST SRL,Timiș,2025-03-20\n", encoding="utf-8")
    datasets.import_file(s, onrc, "onrc", "https://data.gov.ro/onrc.csv", "2026-02-01")
    return s


def test_discovery_and_comparison(store):
    result = market.discover(store, market.Filters(caen="7311", min_growth=20, min_profit=1, county="cluj"))
    assert [r["cui"] for r in result["companies"]] == [19]
    assert result["companies"][0]["margin"] == 8.33
    assert market.discover(store, market.Filters(registered_since="2025-01-01", max_revenue=10))["total"] == 1
    assert market.discover(store, market.Filters(min_employees=2), 1)["next_offset"] == 1
    rows = market.compare(store, ["RO19", "27", "35", "43", "14399840"])
    assert rows["missing"] == [14399840]
    assert rows["companies"][1]["net_result"] == -50
    assert rows["companies"][1]["margin"] is None
    assert rows["companies"][2]["growth"] is None
    assert rows["companies"][3]["caen"] == "0111"
    assert rows["companies"][3]["net_result"] is None
    assert market.new_companies(store, "2025-01-01", county="timis")["companies"][0]["cui"] == 35


def test_sector_and_peers(store):
    summary = market.overview(store, "7311")
    assert summary["history"][0]["revenue"] == {"observed": 3, "median": 120, "total": 420}
    assert summary["history"][1]["count"] == 2
    assert summary["by_county"]["Cluj"] == 2
    benchmark = market.peers(store, "19", benchmark=True)
    assert benchmark["metrics"]["margin"]["observed"] == 2
    assert benchmark["metrics"]["revenue"]["percentile"] == 66.67
    assert [r["cui"] for r in market.peers(store, "19", same_county=True)["companies"]] == [27]


def test_missing_sources_and_invalid_ranges(store, tmp_path):
    with pytest.raises(ValueError, match="financial years"):
        market.discover(Store(tmp_path / "empty.db"), market.Filters())
    with pytest.raises(ValueError, match="financial years"):
        market.discover(store, market.Filters(year=2024, min_growth=1))
    with pytest.raises(ValueError, match="Lower bound"):
        market.discover(store, market.Filters(max_employees=0, min_employees=1))
    with pytest.raises(ValueError):
        market.Filters(sort="name; delete from financials")
    with pytest.raises(ValueError, match="with_caen"):
        market.new_companies(store, "2024-01-01", caen="0111")


def test_partial_replacement_rolls_back(store, tmp_path):
    good = year_file(tmp_path / "good.txt", 2025, [(43, 111, 42, 0, 0)])
    broken = tmp_path / "broken.txt"
    broken.write_text("unrecognized")
    with pytest.raises(ValueError, match="columns"):
        imports.load_year(store, 2025, [good, ("ir", broken, *good[2:])])
    assert market.discover(store, market.Filters())["total"] == 4


def test_pack_merge_checksum_and_row_counts(store, tmp_path):
    destination = Store(tmp_path / "other.db")
    manifest = imports.pack(store, tmp_path)
    archive = tmp_path / manifest["file"]
    imports.merge(destination, archive, manifest, [2025])
    with sqlite3.connect(archive.with_suffix("")) as db:
        assert db.execute("select name from sqlite_master where type='table'").fetchall() == [("financials",)]
    assert market.discover(destination, market.Filters())["total"] == 4
    assert not market.context(destination)["onrc"]
    manifest["datasets"][0]["row_count"] = 1
    with pytest.raises(ValueError, match="row count"):
        imports.merge(destination, archive, manifest, [2025])
    assert market.discover(destination, market.Filters())["total"] == 4

    async def go():
        async with mock_client(lambda r: httpx.Response(200, content=b"broken")) as client:
            return await imports.pull_prebuilt(client, destination, {manifest["file"]: "https://example.org/part"},
                                               manifest, [2025], True)
    with pytest.raises(ValueError, match="SHA-256"):
        asyncio.run(go())


def test_ckan_import_checks_publisher_and_headers(tmp_path):
    store = Store(tmp_path / "new.db")
    info = year_file(tmp_path / "WEB_UU_AN2025.txt", 2025, [(19, 7311, 121, 10, 3)])
    resource = {"url": info[2], "created": info[3]}
    assert imports.financial_sources([{"organization": {"name": "other"}, "resources": [resource]}]) == {}

    def handler(request):
        if "package_search" in request.url.path:
            package = {"organization": {"name": "mfp"}, "resources": [resource]}
            return httpx.Response(200, json={"success": True, "result": {"results": [package]}})
        return httpx.Response(200, content=info[1].read_bytes())

    async def go():
        async with mock_client(handler) as client:
            return await imports.pull_finance(client, store, official_only=True)
    assert asyncio.run(go())["files"][0]["rows"] == 1
    assert asyncio.run(go())["files"][0]["status"] == "up_to_date"


def test_watch_uses_all_rows_and_preserves_baseline(store, tmp_path):
    tracking.watch(store, "local", market.Filters(min_revenue=100))
    assert tracking.monitor_searches(store) == []
    tracking.watch(store, "local", enabled=False)
    imports.load_year(store, 2025, [year_file(tmp_path / "revision.txt", 2025, [(27, 7311, 500, 20, 1)])])
    assert tracking.monitor_searches(store) == []
    tracking.watch(store, "local", enabled=True)
    assert asyncio.run(reports.monitor(None, store))["events"][0]["new_cuis"] == [27]
    assert tracking.monitor_searches(store) == []
    assert tracking.searches(store, "local")["new_cuis"] == [27]


def test_seap_direct_quarter_filters_and_monitoring(store):
    resource = {"name": "Achizitii directe TIII 2026", "url": "https://data.gov.ro/direct.csv", "created": "2026-10-06"}
    text = ("Numar achizitie directa;CUI ofertant castigator;Autoritate contractanta;Denumire achizitie;"
            "Ofertant castigator;Valoare achizitie (RON);Data finalizare\n"
            "DA1;19;Primăria;Servicii;Test;123,45;2026-09-10\n"
            "DA2;19;Primăria;Servicii;Test;123,46;2026-09-10\n")

    def handler(request):
        if "package_show" in request.url.path:
            return httpx.Response(200, json={"success": True, "result": {"resources": [resource]}})
        return httpx.Response(200, content=text.encode())

    async def go():
        async with mock_client(handler) as client:
            return await imports.pull_seap(client, store, 2026, 3, "direct")
    assert asyncio.run(go())["files"][0]["rows"] == 2
    assert asyncio.run(go())["files"][0]["status"] == "up_to_date"
    assert datasets.procurement(store, buyer="primaria", title="serv", supplier="TEST", min_value=123.46)["total"] == 1
    old = datasets.procurement(store, 19, limit=1)
    assert old["datasets"][0]["period_end"] == "2026-09-30"
    assert old["value_by_currency"] == {"RON": "246.91"}
    with store.connect() as db:
        db.execute("update contracts set title='Corectat' where record_id<>?", (old["contracts"][0]["record_id"],))
    new = datasets.procurement(store, 19, limit=1)
    assert new["contracts"] == old["contracts"]
    report = {"coverage": "complete", "cui": 19, "public_contracts": new}
    delta = reports.changes({"public_contracts": old}, report)
    assert delta["changes"][0]["field"] == "public_contracts.records_sha256"
    assert "public_contracts" in reports.changes({}, report)["not_comparable"]
    assert timeline.timeline(store, 19)["events"][0]["type"] == "contract"


def test_notifications_exclude_sensitive_fields(monkeypatch):
    for key in ("ROMANIA_MCP_WEBHOOK", "ROMANIA_MCP_DISCORD_WEBHOOK", "ROMANIA_MCP_TELEGRAM_TOKEN", "ROMANIA_MCP_TELEGRAM_CHAT_ID"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(ValueError, match="Configure"):
        tracking.channels()
    monkeypatch.setenv("ROMANIA_MCP_WEBHOOK", "https://example.com/alerts")
    monkeypatch.setenv("ROMANIA_MCP_DISCORD_WEBHOOK", "https://discord.com/mock")
    monkeypatch.setenv("ROMANIA_MCP_TELEGRAM_TOKEN", "fake")
    monkeypatch.setenv("ROMANIA_MCP_TELEGRAM_CHAT_ID", "mock")
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200)

    async def go():
        async with mock_client(handler) as client:
            await tracking.notify(client, tracking.channels(), [{"type": "changed", "cui": 19, "changes": [
                {"field": "company.address", "before": "private", "after": "private"}]}])
    asyncio.run(go())
    assert len(bodies) == 3 and "private" not in repr(bodies)
    assert bodies[1]["allowed_mentions"] == {"parse": []}


def test_exports_and_timeline(store):
    path = Path(exports.save(store, [19, 27])["path"])
    book = load_workbook(path)
    assert book.active["A2"].data_type == "s" and len(book.active._charts) == 1
    assert book.active["F3"].value == -50
    assert Path(exports.save(store, [19], fmt="pdf")["path"]).read_bytes().startswith(b"%PDF")
    assert [r["type"] for r in timeline.timeline(store, 19)["events"]] == ["fiscal_year_end", "fiscal_year_end", "registration"]


def test_dashboard_escapes_text_and_serves_downloads(store):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=dashboard.app(store)), base_url="http://localhost") as client:
            home = await client.get("/?caen=7311")
            assert "&lt;script&gt;" in home.text and "<script>" not in home.text
            assert "default-src 'none'" in home.headers["Content-Security-Policy"]
            assert (await client.get("/", headers={"host": "other.example"})).status_code == 400
            assert (await client.get("/?caen=abc")).status_code == 400
            assert (await client.get("/company/19?year=2025")).status_code == 200
            download = await client.get("/export/xlsx?year=2025&cuis=19")
            assert load_workbook(io.BytesIO(download.content)).active["B2"].value == 19
    asyncio.run(go())


def test_market_tool_roundtrip(store, monkeypatch):
    monkeypatch.setenv("ROMANIA_MCP_DATA_PATH", store.path)
    result = asyncio.run(mcp.call_tool("company_discover", {"filters": {"caen": "7311", "min_growth": 20}}))
    assert json.loads(result.content[0].text)["total"] == 1
