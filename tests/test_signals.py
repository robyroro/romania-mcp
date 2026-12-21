import asyncio
import json
from datetime import date, timedelta

import httpx
import pytest
from conftest import anaf_item, bilant_body, mock_client
from test_index import FIRME, STARE, built, exports, serve  # noqa: F401 (fixtures)

from romania_mcp import index, reports, signals
from romania_mcp.storage import Store


def codes(found):
    return [s["code"] for s in found]


@pytest.mark.parametrize("label,severity", [
    ("insolvență", "high"),
    ("faliment", "high"),
    ("radiată", "high"),
    ("dizolvare de drept, cf art.30 din Legea nr. 359/2004", "high"),
    ("nu funcționează la sediul declarat", "high"),
    ("sancțiuni internaționale", "high"),
    ("valabilitate sediu expirată", "medium"),
    ("capital neechilibrat", "medium"),
    ("mandat administratori expirat", "medium"),
    ("funcțiune", None),
    ("suspendare procedură faliment", None),
    ("Ridicare sechestru instituit asupra tuturor bunurilor mobile si imobile", None),
    ("pierdere calitate de microîntreprindere aparținând întreprinzătorului debutant", None),
    ("schimbare sediu în alt județ", None),
    ("bilanțul anual nedepus la registrul comerțului pe anul 2004", "info"),
    ("este menționat un apel", "info"),
])
def test_registry_labels_map_to_severity(label, severity):
    assert signals.registry_severity(label) == severity


def year(y, revenue=1000, net=100, employees=10, equity=500, debts=100, assets=900, capital=200, filed=True):
    if not filed:
        return {"year": y, "filed": False}
    return {"year": y, "revenue": revenue, "net_result": net, "employees": employees, "equity": equity,
            "debts": debts, "fixed_assets": assets, "current_assets": 0, "share_capital": capital}


def financial(*years):
    data = list(years)
    return signals.financial_signals(reports.metrics(data), data)


def test_healthy_company_has_no_financial_signals():
    latest = date.today().year - 1
    assert financial(year(latest), year(latest - 1), year(latest - 2)) == []


def test_losses_low_equity_employee_drop_and_debts_are_explained():
    latest = date.today().year - 1
    found = financial(year(latest, net=-50, employees=4, equity=50, debts=2000, revenue=600),
                      year(latest - 1, net=-10, employees=12))
    assert set(codes(found)) == {"consecutive_losses", "equity_below_half_capital", "employee_drop",
                                 "debts_exceed_assets", "revenue_drop"}
    assert all(s["message"] and s["source"] and s["certainty"] for s in found)


def test_a_loss_after_a_gap_year_is_not_consecutive():
    latest = date.today().year - 1
    found = financial(year(latest, net=-5), year(latest - 2, net=-5))
    assert "consecutive_losses" not in codes(found)


def test_no_filing_for_both_due_years_but_not_before_the_deadline():
    first, second = signals.filing_due_years()
    found = financial(year(first, filed=False), year(second, filed=False))
    assert codes(found) == ["no_recent_filing"]
    assert codes(financial(year(first, filed=False), year(second))) == []
    # Before July, last year's statement may simply not be due yet.
    assert signals.filing_due_years(date(2027, 3, 1)) == (2025, 2024)
    assert signals.filing_due_years(date(2027, 7, 2)) == (2026, 2025)


def test_new_company_is_not_blamed_for_years_before_it_existed():
    first, second = signals.filing_due_years()
    data = [year(first, filed=False), year(second, filed=False)]
    found = signals.financial_signals(reports.metrics(data), data, registered_on=f"{first}-03-01")
    assert codes(found) == ["no_recent_filing"] and found[0]["evidence"]["years"] == [first]


def test_company_status_signals():
    company = {"deregistered": False, "fiscally_inactive": True, "inactive_since": "2026-01-01", "status": "INREGISTRAT",
               "vat_registered": False, "vat_periods": [{"from": "2010-01-01", "to": "2025-06-30", "note": None}],
               "registered_on": (date.today() - timedelta(days=100)).isoformat()}
    found = signals.company_signals(company)
    assert codes(found) == ["fiscally_inactive", "vat_cancelled", "young_company"]
    assert [s["severity"] for s in found] == ["high", "medium", "info"]


def test_court_roles_need_volume_and_stay_candidates():
    few = signals.court_signals({"by_role": {"Pârât": 3, "Reclamant": 40}})
    many = signals.court_signals({"by_role": {"Pârât": 25, "Debitor": 10}})
    assert few == []
    assert many[0]["code"] == "many_cases_as_defendant" and many[0]["severity"] == "medium"
    assert many[0]["certainty"] == "candidate"


def test_shared_address_thresholds():
    def cluster(n):
        return signals.registry_signals({"status": "available", "statuses": [], "address_cluster": {"companies": n}})
    assert cluster(5) == []
    assert cluster(25)[0]["severity"] == "info"
    assert cluster(150)[0]["severity"] == "medium"


def test_young_company_with_large_public_contracts():
    company = {"registered_on": (date.today() - timedelta(days=200)).isoformat()}
    contracts = {"status": "available", "total": 3, "value_by_currency": {"RON": "2500000"}}
    found = signals.contract_signals(contracts, company, [{"revenue": 100000}])
    assert codes(found) == ["young_company_large_contracts", "contracts_exceed_revenue"]


def test_report_uses_registry_mentions_from_the_loaded_index(tmp_path, built):  # noqa: F811
    store = Store(tmp_path / "data.sqlite3")

    async def load():
        async with mock_client(serve(tmp_path, built)) as client:
            await index.pull(client, store)
    asyncio.run(load())

    def handler(request):
        url = str(request.url)
        if "PlatitorTvaRest" in url:
            cuis = [r["cui"] for r in json.loads(request.content)]
            return httpx.Response(200, json={"found": [anaf_item(cui=c, name="VECIN SRL") for c in cuis], "notFound": []})
        if "bilant" in url:
            return httpx.Response(200, json=bilant_body(year=int(request.url.params["an"]), cui=18547290,
                                                        net_profit=100, net_loss=0))
        return httpx.Response(200, text='<Envelope xmlns="portalquery.just.ro"><CautareDosareResponse>'
                                        '<CautareDosareResult/></CautareDosareResponse></Envelope>')

    async def report():
        async with mock_client(handler) as client:
            return await reports.company_report(client, "18547290", 2, store=store)
    result = asyncio.run(report())
    mention = [f for f in result["findings"] if f["code"] == "registry_mention"]
    assert mention and mention[0]["severity"] == "high" and "insolvență" in mention[0]["message"]
    assert result["assessment"] == "attention" and result["signal_counts"]["high"] >= 1
    assert result["registry"]["status"] == "available"
    assert result["coverage"] == "complete"  # the local index never makes live coverage partial


def test_registry_mention_change_is_reported_between_snapshots():
    base = {"cui": 1, "coverage": "complete", "sources": {}, "financials": [],
            "registry": {"status": "available", "legal_form": "SRL", "statuses": [{"code": "1048", "label": "funcțiune"}]}}
    after = json.loads(json.dumps(base))
    after["registry"]["statuses"].append({"code": "1107", "label": "insolvență"})
    delta = reports.changes(base, after)
    assert delta["changes"] == [{"field": "registry.statuses.1107", "before": None, "after": "insolvență"}]


def test_fixture_rows_are_consistent():
    assert len(FIRME[0]) == len(FIRME[1]) and STARE[0] == ["COD_INMATRICULARE", "COD"]
