"""Explained risk signals. Each one says what was seen, where, how sure it is and why it matters.

This is not a credit score. A signal is a reason to look closer; its absence is not a guarantee.
Severity: high (act before a decision), medium (worth checking), info (context only).
"""

import re
from datetime import date

from .common import fold

ADDRESS_CLUSTER_INFO = 20
ADDRESS_CLUSTER_MEDIUM = 100

# Registry mentions, matched on the folded ONRC label. First match wins; order matters.
REGISTRY_RULES = [
    ("ignore", ("ridicare", "inchiderea procedurii", "inchidere procedura", "suspendare procedur",
                "suspendare executare", "suspendare provizorie", "suspendare dizolvare", "suspendare lichidare",
                "suspendare insolventa", "suspendare faliment", "pierdere", "microintreprindere",
                "rezervare", "functiune", "certificat de inmatriculare preschimbat", "majorare capital",
                "fuziune", "divizare", "transform", "schimbare", "transferat", "transfer de sediu", "transmitere dosar",
                "inregistrare in vederea", "denumire radiata", "denumire indisponibila", "renuntare")),
    ("high", ("insolvent", "insolvabil", "faliment", "lichidare", "lichidator", "dizolvare", "radiata",
              "radiere", "reorganizare judiciara", "redresare financiara", "sechestru", "sanctiuni internationale",
              "urmarire penala", "condamnare penala", "raspundere penala", "raspunderii patrimoniale",
              "confiscare", "interzicere", "nu functioneaza la sediul declarat", "legii nr. 85/",
              "au disparut", "nu mai are organe statutare", "a incetat activitatea", "nulitate",
              "inmatriculare suspendata", "inmatriculare perimata", "inmatriculare respinsa",
              "art. 237 alin", "art.237 alin")),
    ("medium", ("sediu", "capital neechilibrat", "capital subscris sub limita", "capital sub limita",
                "mandat administratori expirat", "nu a fost numit administrator", "suspendare activitate",
                "suspendare activitati", "intrerupere temporara", "desfiintat", "ipoteca", "nedepus",
                "nu si-a completat capitalul", "durata societatii expirata", "opozitie", "trimitere in judecata",
                "masuri asiguratorii")),
]
OLD_FILING = re.compile(r"nedepus\w* (?:la registrul comertului )?pe anul (\d{4})")


def registry_severity(label):
    text = fold(label)
    old = OLD_FILING.search(text)
    if old and int(old.group(1)) < date.today().year - 5:
        return "info"  # these mentions stay on the record for decades
    for severity, words in REGISTRY_RULES:
        if any(w in text for w in words):
            return None if severity == "ignore" else severity
    return "info"


def _signal(code, severity, message, source, certainty, evidence=None, why=None):
    item = {"code": code, "severity": severity, "message": message, "source": source, "certainty": certainty}
    if evidence is not None:
        item["evidence"] = evidence
    if why:
        item["why_it_matters"] = why
    return item


def _iso(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def filing_due_years(today=None):
    """Annual statements are due about five months after the year ends; give the deadline a month's slack."""
    today = today or date.today()
    latest = today.year - 1 if (today.month, today.day) >= (7, 1) else today.year - 2
    return latest, latest - 1


def company_signals(company):
    out = []
    if not company:
        return out
    if company.get("deregistered"):
        out.append(_signal("deregistered", "high", f"Firma este radiată ({company.get('status')})", "company",
                           "reported_by_source", why="O firmă radiată nu mai poate încheia contracte sau emite facturi."))
    if company.get("fiscally_inactive"):
        out.append(_signal("fiscally_inactive", "high",
                           f"Declarată inactivă fiscal din {company.get('inactive_since') or 'o dată nespecificată'}",
                           "company", "reported_by_source",
                           why="Cheltuielile și TVA de pe facturile unei firme inactive nu sunt, în general, deductibile "
                               "pentru cumpărător (Codul fiscal, art. 11)."))
    if "SUSPENDARE" in str(company.get("status") or "").upper():
        out.append(_signal("suspended", "high", f"Activitate suspendată ({company.get('status')})", "company",
                           "reported_by_source"))
    periods = company.get("vat_periods") or []
    ended = sorted((p for p in periods if p.get("to")), key=lambda p: p["to"])
    if not company.get("vat_registered") and ended:
        out.append(_signal("vat_cancelled", "medium", f"Nu mai este plătitoare de TVA din {ended[-1]['to']}",
                           "company", "reported_by_source",
                           evidence={"note": ended[-1].get("note")},
                           why="Anularea codului de TVA apare des după inactivitate sau risc fiscal; verifică motivul."))
    registered = _iso(company.get("registered_on"))
    if registered and (date.today() - registered).days < 365:
        out.append(_signal("young_company", "info", f"Firmă înregistrată recent ({registered.isoformat()})",
                           "company", "reported_by_source", why="Istoric scurt: puține bilanțuri și dosare de comparat."))
    return out


def filing_signals(financials, registered_on=None):
    by_year = {y["year"]: y for y in financials if not y.get("error")}
    registered = _iso(registered_on)
    due = [y for y in filing_due_years() if not registered or y >= registered.year]
    missing = [y for y in due if by_year.get(y, {}).get("filed") is False]
    if due and len(missing) == len(due):
        return [_signal("no_recent_filing", "medium",
                        "Niciun bilanț depus pentru " + ", ".join(map(str, sorted(missing))), "financials",
                        "reported_by_source", evidence={"years": sorted(missing)},
                        why="Nedepunerea bilanțurilor poate duce la inactivare fiscală și dizolvare.")]
    return []


def financial_signals(analysis, financials, registered_on=None):
    out = filing_signals(financials, registered_on)
    if not analysis:
        return out
    latest = analysis[0]
    source = f"financials_{latest['year']}"
    equity = latest.get("equity")
    if equity is not None and equity < 0:
        out.append(_signal("negative_equity", "high", f"Capitaluri proprii negative în {latest['year']}", source,
                           "reported_by_source", evidence={"equity": equity},
                           why="Pierderile au depășit tot capitalul; firma depinde de datorii pentru a funcționa."))
    by_year = {y["year"]: y for y in financials if not y.get("error")}
    filed = by_year.get(latest["year"], {})
    capital = filed.get("share_capital")
    if equity is not None and equity >= 0 and capital and equity < capital / 2:
        out.append(_signal("equity_below_half_capital", "medium",
                           f"Capitalurile proprii sunt sub jumătate din capitalul social în {latest['year']}", source,
                           "calculated", evidence={"equity": equity, "share_capital": capital},
                           why="Legea societăților (art. 153^24) cere măsuri când activul net scade sub jumătate "
                               "din capitalul social."))
    change = latest.get("revenue_change_percent")
    if change is not None and change <= -30:
        out.append(_signal("revenue_drop", "medium",
                           f"Cifra de afaceri a scăzut cu {abs(change)}% față de anul anterior", source, "calculated",
                           evidence={"revenue": latest.get("revenue"), "change_percent": change}))
    losses = []
    for item in analysis:
        if item.get("net_result") is None or item["net_result"] >= 0:
            break
        if losses and item["year"] != losses[-1] - 1:
            break
        losses.append(item["year"])
    if len(losses) >= 2:
        out.append(_signal("consecutive_losses", "medium", f"Pierdere netă {len(losses)} ani la rând "
                           f"({min(losses)}–{max(losses)})", source, "reported_by_source",
                           evidence={"years": sorted(losses)}))
    employees, delta = latest.get("employees"), latest.get("employees_change")
    if employees is not None and delta is not None and delta <= -5 and employees - delta > 0 \
            and -delta / (employees - delta) >= 0.5:
        out.append(_signal("employee_drop", "medium", f"Numărul mediu de angajați a scăzut de la {employees - delta} "
                           f"la {employees} în {latest['year']}", source, "calculated",
                           evidence={"before": employees - delta, "after": employees}))
    assets = (filed.get("fixed_assets") or 0) + (filed.get("current_assets") or 0)
    debts = filed.get("debts")
    if debts and assets and debts > assets:
        out.append(_signal("debts_exceed_assets", "medium", f"Datoriile depășesc activele în {latest['year']}",
                           source, "calculated", evidence={"debts": debts, "assets": assets}))
    return out


def court_signals(courts):
    out = []
    if not courts:
        return out
    if courts.get("insolvency_as_debtor"):
        out.append(_signal("possible_insolvency", "high",
                           "Dosare de insolvență în care o parte cu aceeași denumire este debitor", "courts", "candidate",
                           evidence={"cases": courts["insolvency_as_debtor"][:10]},
                           why="Verifică în dosar că este aceeași firmă: Portal Just nu are CUI."))
    defendant = sum(n for role, n in (courts.get("by_role") or {}).items()
                    if any(w in fold(role) for w in ("parat", "debitor", "intimat")))
    if defendant >= 10:
        out.append(_signal("many_cases_as_defendant", "medium" if defendant >= 30 else "info",
                           f"{defendant} roluri de pârât, debitor sau intimat în dosare", "courts", "candidate",
                           evidence={"by_role": courts.get("by_role")},
                           why="Un volum mare de litigii ca parte chemată în judecată poate indica neplata furnizorilor."))
    return out


def registry_signals(registry):
    out = []
    if not registry or registry.get("status") != "available":
        return out
    for status in registry.get("statuses") or []:
        severity = registry_severity(status["label"])
        if severity is None:
            continue
        out.append(_signal("registry_mention", severity, f"Mențiune în registrul comerțului: {status['label']}",
                           "registry", "reported_by_source", evidence={"code": status["code"],
                           "snapshot": registry.get("published_on")},
                           why="Mențiunea apare în exportul ONRC, fără data la care a fost înscrisă."))
    cluster = registry.get("address_cluster") or {}
    count = cluster.get("companies") or 0
    if count >= ADDRESS_CLUSTER_INFO:
        out.append(_signal("shared_address", "medium" if count >= ADDRESS_CLUSTER_MEDIUM else "info",
                           f"{count} firme au sediul la aceeași adresă (stradă și număr)", "registry", "calculated",
                           evidence={**cluster, "snapshot": registry.get("published_on")},
                           why="Sediile virtuale și clădirile de birouri sunt legale; un număr foarte mare de firme la "
                               "o adresă de locuință merită însă verificat."))
    return out


def contract_signals(contracts, company, analysis):
    out = []
    if not contracts or contracts.get("status") != "available" or not contracts.get("total"):
        return out
    ron = float(contracts.get("value_by_currency", {}).get("RON") or 0)
    registered = _iso((company or {}).get("registered_on"))
    if registered and (date.today() - registered).days < 730 and ron >= 1_000_000:
        out.append(_signal("young_company_large_contracts", "medium",
                           f"Firmă mai nouă de doi ani cu contracte publice de {ron:,.0f} RON", "public_contracts",
                           "calculated", evidence={"registered_on": registered.isoformat(), "value_ron": ron}))
    revenue = analysis[0].get("revenue") if analysis else None
    if revenue is not None and revenue >= 0 and ron > max(revenue, 1) * 5 and ron >= 500_000:
        out.append(_signal("contracts_exceed_revenue", "info",
                           "Valoarea contractelor publice importate depășește de cinci ori cifra de afaceri raportată",
                           "public_contracts", "calculated", evidence={"value_ron": ron, "revenue": revenue},
                           why="Valorile contractelor nu sunt plăți și pot acoperi mai mulți ani; e doar un context."))
    return out


def funding_signals(eu_funds):
    if not eu_funds or eu_funds.get("status") != "available" or not eu_funds.get("total"):
        return []
    budget = eu_funds.get("eu_budget_by_currency", {}).get("EUR")
    amount = f", buget UE total {float(budget):,.0f} EUR" if budget else ""
    return [_signal("eu_funded_projects", "info", f"{eu_funds['total']} proiecte cu fonduri europene{amount}",
                    "eu_funds", "reported_by_source",
                    evidence={"projects_by_period": eu_funds.get("projects_by_period"),
                              "joint_projects": eu_funds.get("joint_projects")},
                    why="Proiectele europene au obligații de durabilitate după finalizare; insolvența sau "
                        "închiderea firmei în această perioadă poate duce la recuperarea banilor.")]


def assess(company, analysis, financials, courts, registry=None, contracts=None, eu_funds=None):
    found = (company_signals(company) + financial_signals(analysis, financials, (company or {}).get("registered_on"))
             + court_signals(courts) + registry_signals(registry) + contract_signals(contracts, company, analysis)
             + funding_signals(eu_funds))
    order = {"high": 0, "medium": 1, "info": 2}
    return sorted(found, key=lambda s: order[s["severity"]])
