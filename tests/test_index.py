import asyncio
import csv
import json
import sqlite3

import httpx
import pytest
from conftest import mock_client

from romania_mcp import datasets, index
from romania_mcp.storage import Store

FIRME = [
    ["DENUMIRE", "CUI", "COD_INMATRICULARE", "DATA_INMATRICULARE", "FORMA_JURIDICA", "ADR_JUDET",
     "ADR_LOCALITATE", "ADR_DEN_STRADA", "ADR_NR_STRADA", "ADR_BLOC"],
    ["DANTE INTERNATIONAL SA", "14399840", "J40/372/2002", "23/01/2002", "SA", "București",
     "București Sectorul 2", "Str. GARA HERĂSTRĂU", "6", ""],
    ["VECIN SRL", "18547290", "J40/1/2006", "01/02/2006", "SRL", "București", "București Sectorul 2",
     "Strada Gara Herastrau", "6", "A"],
    ["RADIAT SRL", "19", "J40/2/2006", "01/02/2006", "SRL", "București", "București Sectorul 2",
     "Gara Herăstrău", "nr. 6", ""],
    ["POPESCU ION PF", "27", "F40/3/2010", "01/02/2010", "PF", "București", "București Sectorul 2",
     "Str. Gara Herăstrău", "6", ""],
    ["IONESCU ANA PFA", "35", "F40/4/2012", "01/02/2012", "PFA", "Cluj", "Cluj-Napoca", "Str. Lungă", "1", ""],
    ["FAMILIA POP AF", "43", "F40/5/1995", "01/02/1995", "AF", "Cluj", "Cluj-Napoca", "Str. Lungă", "2", ""],
]
STARE = [["COD_INMATRICULARE", "COD"], ["J40/372/2002", "1048"], ["J40/1/2006", "1107"],
         ["J40/2/2006", "1084"], ["J40/2/2006", "1107"], ["F40/3/2010", "1048"], ["F40/4/2012", "1048"]]
CODES = [["COD", "DENUMIRE"], ["1048", "funcțiune"], ["1107", "insolvență"], ["1084", "radiată"]]
CAEN = [["COD_INMATRICULARE", "COD_CAEN_AUTORIZAT", "VER_CAEN_AUTORIZAT"], ["J40/372/2002", "4791", "2"],
        ["F40/3/2010", "6201", "2"], ["J40/2/2006", "4120", "2"]]


def write(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        csv.writer(stream, delimiter="^").writerows(rows)
    return path


@pytest.fixture
def exports(tmp_path):
    folder = tmp_path / "onrc"
    folder.mkdir()
    return {"od_firme.csv": write(folder / "f.csv", FIRME), "od_stare_firma.csv": write(folder / "s.csv", STARE),
            "n_stare_firma.csv": write(folder / "n.csv", CODES), "od_caen_autorizat.csv": write(folder / "c.csv", CAEN)}


@pytest.fixture
def built(tmp_path, exports):
    return index.build_from_files(exports, "2026-12-03", tmp_path / "out")


def test_valid_cuis_used_by_fixture():
    from romania_mcp.anaf import clean_cui
    for cui in ("14399840", "18547290", "19", "27", "35", "43"):
        clean_cui(cui)


def test_built_index_leaves_out_natural_persons_and_their_registry_rows(tmp_path, built):
    assert built["natural_persons"].startswith("excluded")
    assert {s["file"]: s.get("excluded_natural_persons") for s in built["sources"]}["od_firme.csv"] == 3
    packed = tmp_path / "out" / built["file"]
    import lzma
    raw = tmp_path / "raw.sqlite3"
    raw.write_bytes(lzma.decompress(packed.read_bytes()))
    db = sqlite3.connect(raw)
    names = [r[0] for r in db.execute("select name from companies order by name")]
    assert names == ["DANTE INTERNATIONAL SA", "RADIAT SRL", "VECIN SRL"]
    assert db.execute("select count(*) from company_status where registration_number like 'F%'").fetchone()[0] == 0
    assert db.execute("select count(*) from company_caen where registration_number like 'F%'").fetchone()[0] == 0
    assert db.execute("select count(*) from snapshots").fetchone()[0] == 0
    # A deregistered company keeps its record and 'radiată', not its old activities or other mentions.
    assert db.execute("select code from company_status where registration_number='J40/2/2006'").fetchall() == [("1084",)]
    assert db.execute("select count(*) from company_caen where registration_number='J40/2/2006'").fetchone()[0] == 0
    assert db.execute("select count(*) from sqlite_master where type='index' and sql is not null").fetchone()[0] == 0
    db.close()
    manifest = json.loads((tmp_path / "out" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["sha256"] == built["sha256"] and "CC BY 4.0" in manifest["attribution"]


def test_address_key_groups_a_building_not_a_street():
    one = datasets.address_key("București Sectorul 2", "Str. GARA HERĂSTRĂU", "6")
    assert one == datasets.address_key("Bucuresti Sectorul 2", "Strada Gara Herastrau", "nr. 6")
    assert one != datasets.address_key("București Sectorul 2", "Str. Gara Herăstrău", "8")
    assert datasets.address_key("București", "Str. Gara Herăstrău", "") is None
    assert datasets.address_key("București", "Str. Gara Herăstrău", "FN") is None


def serve(tmp_path, built, digest=None):
    manifest = json.loads(json.dumps(built))
    if digest:
        manifest["parts"]["core"]["sha256"] = digest
    files = {p["file"]: (tmp_path / "out" / p["file"]).read_bytes() for p in built["parts"].values()}

    def handler(request):
        url = str(request.url)
        if "api.github.com" in url:
            return httpx.Response(200, json=[
                {"tag_name": "v0.2.0", "assets": []},
                {"tag_name": built["tag"], "draft": False, "assets": [
                    {"name": "manifest.json", "browser_download_url": "https://github.com/x/manifest.json"}] + [
                    {"name": name, "browser_download_url": "https://github.com/x/" + name} for name in files]}])
        if url.endswith("manifest.json"):
            return httpx.Response(200, json=manifest)
        name = url.rsplit("/", 1)[1]
        if name in files:
            return httpx.Response(200, content=files[name])
        return httpx.Response(404)
    return handler


def pull(handler, store, **kwargs):
    async def go():
        async with mock_client(handler) as client:
            return await index.pull(client, store, **kwargs)
    return asyncio.run(go())


def test_pull_loads_index_and_enables_search_registry_and_address_counts(tmp_path, built):
    store = Store(tmp_path / "data.sqlite3")
    result = pull(serve(tmp_path, built), store)
    assert result["status"] == "imported" and result["published_on"] == "2026-12-03"
    assert datasets.search(store, "dante")["total"] == 1
    assert datasets.search(store, "popescu")["total"] == 0
    registry = datasets.registry(store, 14399840)
    assert registry["legal_form"] == "SA" and registry["registered_on"] == "2002-01-23"
    assert registry["statuses"] == [{"code": "1048", "label": "funcțiune"}]
    # Dante and Vecin share the building; the deregistered company and the excluded PFA do not count.
    assert registry["address_cluster"]["companies"] == 2
    assert registry["address_cluster"]["excludes_deregistered"] is True
    assert datasets.registry(store, 18547290)["statuses"][0]["label"] == "insolvență"
    assert pull(serve(tmp_path, built), store)["status"] == "up_to_date"


def test_pull_rejects_a_mismatched_download_and_keeps_existing_data(tmp_path, built):
    store = Store(tmp_path / "data.sqlite3")
    old = write(tmp_path / "old.csv", [["name", "cui"], ["Old SRL", "14399840"]])
    datasets.import_file(store, old, "onrc", "https://data.gov.ro/old.csv", "2026-10-01")
    with pytest.raises(ValueError, match="SHA-256"):
        pull(serve(tmp_path, built, digest="0" * 64), store)
    assert datasets.search(store, "old")["total"] == 1


def test_new_snapshot_replaces_older_onrc_snapshots_but_keeps_contracts(tmp_path, built):
    store = Store(tmp_path / "data.sqlite3")
    old = write(tmp_path / "old.csv", [["name", "cui"], ["Old SRL", "14399840"]])
    datasets.import_file(store, old, "onrc", "https://data.gov.ro/old.csv", "2026-10-01")
    contracts = write(tmp_path / "seap.csv", [["CUI furnizor", "Autoritate contractanta", "Denumire contract",
                                                "Valoare contract (RON)", "Data contract"],
                                               ["14399840", "Primaria X", "Laptopuri", "1000", "2026-05-01"]])
    datasets.import_file(store, contracts, "procurement", "https://data.gov.ro/seap.csv", "2026-06-01")
    result = pull(serve(tmp_path, built), store)
    assert len(result["removed_older_datasets"]) == 1
    kinds = sorted(d["kind"] for d in datasets.manifests(store))
    assert kinds == ["onrc", "onrc_status", "procurement", "status_codes"]
    assert datasets.procurement(store, 14399840)["total"] == 1
    assert "with_caen" in result["hint"]


def test_caen_part_is_optional_and_enables_the_caen_filter(tmp_path, built):
    store = Store(tmp_path / "data.sqlite3")
    pull(serve(tmp_path, built), store)
    assert datasets.search(store, "dante", caen="4791")["total"] == 0
    result = pull(serve(tmp_path, built), store, with_caen=True)
    assert result["parts"] == ["caen"]
    assert datasets.search(store, "dante", caen="4791")["total"] == 1
    assert pull(serve(tmp_path, built), store, with_caen=True)["status"] == "up_to_date"
    pull(serve(tmp_path, built), store, force=True)  # reloading the core keeps this snapshot's CAEN rows
    assert datasets.search(store, "dante", caen="4791")["total"] == 1


def test_core_part_carries_no_caen_rows(tmp_path, built):
    import lzma
    assert set(built["parts"]) == {"core", "caen"}
    for name, expected in (("core", 0), ("caen", 1)):
        raw = tmp_path / f"{name}.sqlite3"
        raw.write_bytes(lzma.decompress((tmp_path / "out" / built["parts"][name]["file"]).read_bytes()))
        db = sqlite3.connect(raw)
        assert db.execute("select count(*) from company_caen").fetchone()[0] == expected
        db.close()


def test_latest_sources_picks_newest_snapshot_and_matching_nomenclature():
    def package(title, files):
        return {"title": title, "license_title": "CC BY 4.0", "resources": [
            {"id": f, "url": f"https://data.gov.ro/dataset/x/resource/{f}/download/{f}"} for f in files]}

    def handler(request):
        return httpx.Response(200, json={"success": True, "result": {"count": 3, "results": [
            package("Nomenclatoare utilizate în decodificarea stării firmei - 03.12.2026", ["n_stare_firma.csv"]),
            package("Firme înregistrate la Registrul Comerțului până la data de 04.11.2026",
                    ["od_firme.csv", "od_stare_firma.csv"]),
            package("Firme înregistrate la Registrul Comerțului până la data de 03.12.2026",
                    ["od_firme.csv", "od_stare_firma.csv", "od_caen_autorizat.csv", "od_reprezentanti_legali.csv"]),
        ]}})

    async def go():
        async with mock_client(handler) as client:
            return await index.latest_sources(client)
    published_on, _, files = asyncio.run(go())
    assert published_on == "2026-12-03"
    # Legal representatives are people; that file is never part of the index.
    assert sorted(files) == ["n_stare_firma.csv", "od_caen_autorizat.csv", "od_firme.csv", "od_stare_firma.csv"]
