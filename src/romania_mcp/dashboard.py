"""Read-only local dashboard. No remote assets, scripts or background imports."""

import os
from html import escape
from pathlib import Path
from urllib.parse import urlencode

from starlette.applications import Starlette
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import HTMLResponse, Response
from starlette.routing import Route

from . import exports, market

CSS = Path(__file__).with_name("dashboard.css").read_text(encoding="utf-8")
HEADERS = {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'",
           "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
           "Cross-Origin-Resource-Policy": "same-origin"}
PAGE = 20


def safe(value):
    return escape(str(value if value is not None else ""))


def number(value, suffix=""):
    if value is None:
        return "–"
    return f"{value:,}".translate(str.maketrans(",.", ".,")).replace("-", "−") + suffix


def page(body, code=200):
    return HTMLResponse(f"""<!doctype html><html lang="ro"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Companii | România MCP</title><style>{CSS}</style><body>
    <header><nav><a class="brand" href="/"><i></i> România <b>MCP</b></a>
    <span class="local">Date locale</span></nav></header>
    <main>{body}</main></body></html>""", status_code=code, headers=HEADERS)


def controls(ctx, params):
    fields = [("caen", "Cod CAEN", "Toate"), ("county", "Județ", "Toate"),
              ("min_revenue", "Vânzări min. · lei", "Oricare"), ("min_profit", "Profit minim · lei", "Oricare"),
              ("min_growth", "Creștere minimă · %", "Oricare"), ("min_employees", "Min. salariați", "Oricâți")]
    options = "".join(f'<option {"selected" if yr == ctx["year"] else ""}>{yr}</option>' for yr in ctx["years"])
    form = f'<form><label>An fiscal<select name="year">{options}</select></label>'
    for key, title, placeholder in fields:
        form += (f'<label>{title}<input name="{key}" value="{safe(params.get(key))}" '
                 f'placeholder="{placeholder}" maxlength="80"></label>')
    return form + '<button>Caută</button></form>'


def table(rows, year, params):
    order = {"revenue": "Cifră de afaceri", "net_result": "Rezultat net", "growth": "Creștere",
             "margin": "Marjă", "employees": "Salariați"}
    cells = ""
    for key, title in order.items():
        url = safe(urlencode({**params, "sort": key, "offset": 0}))
        mark = " ↓" if key == params.get("sort", "revenue") else ""
        cells += f'<th><a href="/?{url}">{title}{mark}</a></th>'
    result = f'<div class="scroll"><table><thead><tr><th>Companie</th>{cells}</tr></thead><tbody>'
    for row in rows:
        result += (f'<tr><td><a href="/company/{row["cui"]}?year={year}">'
                   f'{safe(row.get("name") or "CUI " + str(row["cui"]))}</a>'
                   f'<small>{row["cui"]} · {safe(row.get("county") or "Fără județ")} · CAEN {safe(row.get("caen"))}</small></td>')
        for key in order:
            value = row[key]
            tone = "loss" if (value or 0) < 0 else "gain" if key == "growth" and value else ""
            result += f'<td class="{tone}">{number(value, "%" if key in ("margin","growth") else "")}</td>'
        result += "</tr>"
    return result + "</tbody></table></div>"


def downloads(rows, year):
    ids = ",".join(str(r["cui"]) for r in rows)
    return "".join(f'<a class="download" href="/export/{fmt}?year={year}&amp;cuis={ids}">↓ {name}</a>'
                   for fmt, name in (("xlsx", "Excel"), ("pdf", "PDF")))


def chart(items, key, title):
    maximum = max([abs(r[key]) for r in items if r[key] is not None] or [1]) or 1
    panel = f'<section><h2>{title} <small>RON</small></h2>'
    for row in items:
        value = row[key]
        name = row.get("label") or row.get("name") or row["cui"]
        width = round(100 * abs(value or 0) / maximum, 2)
        color = "neg" if (value or 0) < 0 else ""
        panel += (f'<div class="bar"><span title="{safe(name)}">{safe(name)}</span>'
                  f'<div><i class="{color}" style="width:{width}%"></i></div><b>{number(value)}</b></div>')
    return panel + "</section>"


def dashboard(store, params):
    ctx = market.context(store)
    if not ctx["years"]:
        return page("""<h1>Încarcă bilanțurile</h1><p>Rulează în terminal, apoi reîncarcă pagina.</p>
         <pre>romania-mcp-data finance pull</pre><p>Pentru denumiri și județe poți adăuga și datele ONRC.</p>
         <pre>romania-mcp-data index pull</pre><a href="/">Reîncarcă</a>""")
    offset = int(params.pop("offset", "0"))
    filters = market.Filters.model_validate({k: v for k, v in params.items() if v != ""})
    data = market.discover(store, filters, PAGE, offset)
    year, rows, total = data["year"], data["companies"], data["total"]
    source = "ONRC " + data["onrc"]["published_on"] if data["onrc"] else "Încarcă indexul ONRC pentru denumiri și județe"
    body = (f'<p class="eyebrow">MINISTERUL FINANȚELOR &nbsp; / &nbsp; {year}</p>'
            f'<div class="line"><h1>Caută companii</h1><a href="/">Șterge filtrele</a></div>'
            f'{controls(data, params)}<p class="meta">{safe(source)} · Sume în lei · Creștere față de {year - 1} pentru același CAEN</p>')
    if not rows:
        return page(body + '<section><h2>Nicio firmă pe această pagină</h2><a href="/">Reia căutarea</a></section>')
    body += (f'<div class="line"><h2>{number(total)} companii</h2><div class="actions">'
             f'<span>Pagina curentă</span>{downloads(rows, year)}</div></div>')
    body += '<div class="panels">' + chart(rows[:5], "revenue", "Cifră de afaceri") + chart(rows[:5], "net_result", "Rezultat net") + "</div>"
    body += '<p class="meta">Graficele arată primele cinci rânduri din pagină. Alege o coloană pentru sortare sau o firmă pentru istoric.</p>'
    body += table(rows, year, params)
    body += f'<footer><span>{offset+1}–{offset+len(rows)} din {number(total)}</span>'
    for target, label in ((offset - PAGE, "← Înapoi"), (data["next_offset"], "Înainte →")):
        if target is not None and target >= 0:
            body += f'<a href="/?{safe(urlencode({**params, "offset": target}))}">{label}</a>'
    return page(body + "</footer>")


def company(store, cui, year):
    data = market.compare(store, [cui], year)
    if not data["companies"]:
        return page('<h1>Bilanț indisponibil</h1><a href="/">Companii</a>', 404)
    target = data["companies"][0]
    history = []
    for period in data["years"]:
        if period <= year:
            for row in market.compare(store, [cui], period)["companies"]:
                history.append({**row, "label": str(period)})
    body = (f'<a href="/">← Toate companiile</a><h1>{safe(target.get("name") or cui)}</h1>'
            f'<div class="line"><p>CUI {cui} · CAEN {safe(target["caen"])} · {year}</p><div>{downloads([target], year)}</div></div>')
    body += '<div class="panels">' + chart(history, "revenue", "Cifră de afaceri") + chart(history, "net_result", "Rezultat net") + "</div>"
    if target["caen"]:
        metrics = market.peers(store, cui, year, benchmark=True)["metrics"]
        body += '<section><h2>Poziție în domeniu</h2>'
        for field, label in (("revenue", "cifră de afaceri"), ("net_result", "rezultat net"), ("employees", "număr de salariați")):
            stat = metrics[field]
            if stat["percentile"] is not None:
                body += f'<p>{number(stat["percentile"])}% dintre cele {number(stat["observed"])} firme cu date despre {label} au o valoare mai mică sau egală.</p>'
        body += "</section>"
    return page(body)


def app(store):
    def handle(request):
        try:
            params = dict(request.query_params)
            path = request.path_params
            if "fmt" in path:
                fmt = path["fmt"]
                payload, _ = exports.render(store, params["cuis"].split(","), int(params["year"]), fmt)
                mime = "application/pdf" if fmt == "pdf" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                return Response(payload, media_type=mime, headers={**HEADERS, "Content-Disposition": f'attachment; filename="companii.{fmt}"'})
            if "cui" in path:
                return company(store, path["cui"], int(params["year"]))
            return dashboard(store, params)
        except (ValueError, KeyError, OverflowError) as exc:
            return page(f'<h1>Verifică filtrele</h1><p>{safe(exc)}</p><a href="/">Reia căutarea</a>', 400)

    router = Starlette(routes=[Route("/", handle), Route("/company/{cui:int}", handle), Route("/export/{fmt}", handle)])
    router.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
    return router


def serve(store, port):
    import uvicorn
    host = "0.0.0.0" if os.environ.get("ROMANIA_MCP_CONTAINER") == "1" else "127.0.0.1"
    uvicorn.run(app(store), host=host, port=port, access_log=False)
