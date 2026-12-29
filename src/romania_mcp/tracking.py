"""Saved searches over local snapshots and explicitly requested CLI notifications."""

import json
import os
from urllib.parse import urlparse

import httpx

from . import market
from .evidence import now


def revision(ctx):
    return json.dumps([d["sha256"] for d in ctx["filings"] + [ctx["onrc"]] if d])


def matches(db, ctx, filters):
    sql, args = market.query(ctx, filters)
    return {row[0] for row in db.execute(f"select cui from ({sql})", args)}


def watch(store, name, filters=None, enabled=True):
    name = name.strip()
    if not name or len(name) > 80 or not name.isprintable():
        raise ValueError("Use a search name of 1..80 printable characters")
    with store.connect() as db:
        if filters is None:
            if not db.execute("update searches set enabled=? where name=?", (int(enabled), name)).rowcount:
                raise ValueError("Specify filters for a new search")
        else:
            ctx = market.context(store, filters.year)
            ids = matches(db, ctx, filters)
            db.execute("insert or replace into searches values(?,?,?,?,?,?,?)", (
                name, filters.model_dump_json(), int(enabled), now(), revision(ctx), json.dumps(sorted(ids)), "[]"))
    return searches(store, name)


def searches(store, name=None, limit=50, offset=0):
    market.bounds(limit, offset)
    with store.connect() as db:
        if name:
            row = db.execute("select * from searches where name=?", (name,)).fetchone()
            if not row:
                raise ValueError("Unknown search")
            entrants = json.loads(row["entrants"])
            return {"name": name, "filters": json.loads(row["criteria"]), "enabled": bool(row["enabled"]),
                    "checked_at": row["checked_at"], "total": len(json.loads(row["matches"])),
                    "new_count": len(entrants), "new_cuis": entrants[offset:offset + limit], "offset": offset}
        rows = db.execute("select name,enabled,checked_at,criteria from searches order by name limit ? offset ?",
                          (limit, offset))
        return {"searches": [{"name": r[0], "enabled": bool(r[1]), "checked_at": r[2], "filters": json.loads(r[3])}
                             for r in rows]}


def monitor_searches(store):
    events = []
    with store.connect() as db:
        rows = db.execute("select * from searches where enabled=1").fetchall()
        for row in rows:
            filters = market.Filters.model_validate_json(row["criteria"])
            ctx = market.context(store, filters.year)
            key = revision(ctx)
            if row["revision"] == key:
                continue
            try:
                current = matches(db, ctx, filters)
            except ValueError as exc:
                events.append({"type": "search_incomplete", "name": row["name"], "reason": str(exc)})
                continue
            added = sorted(current.difference(json.loads(row["matches"])))
            updated = db.execute("""update searches set matches=?,entrants=?,revision=?,checked_at=?
                                  where name=? and revision=? and checked_at=? and enabled=1""", (
                json.dumps(sorted(current)), json.dumps(added), key, now(), row["name"], row["revision"], row["checked_at"]))
            if added and updated.rowcount:
                events.append({"type": "new_matches", "name": row["name"], "new_count": len(added),
                               "new_cuis": added[:100], "total": len(current)})
    return events


def channels():
    env = os.environ
    urls = {"webhook": env.get("ROMANIA_MCP_WEBHOOK"), "discord": env.get("ROMANIA_MCP_DISCORD_WEBHOOK")}
    token, chat = env.get("ROMANIA_MCP_TELEGRAM_TOKEN"), env.get("ROMANIA_MCP_TELEGRAM_CHAT_ID")
    if token or chat:
        if not (token and chat):
            raise ValueError("Configure both Telegram token and chat ID")
        urls["telegram"] = f"https://api.telegram.org/bot{token}/sendMessage"
    urls = {k: v for k, v in urls.items() if v}
    if not urls:
        raise ValueError("Configure at least one notification channel before using --notify")
    for url in urls.values():
        u = urlparse(url)
        if u.scheme != "https" or not u.hostname or u.username or u.password:
            raise ValueError("Use HTTPS notification URLs without embedded credentials")
    return urls


async def notify(client, urls, events):
    failures = []
    for event in events:
        brief = {key: event[key] for key in ("type", "name", "cui", "new_count", "new_cuis", "missing_sources")
                 if key in event}
        if "changes" in event:
            brief["fields"] = sorted({c["field"].split(".")[0] for c in event["changes"]})
        message = "romania-mcp\n" + json.dumps(brief, ensure_ascii=False)[:1800]
        for channel, url in urls.items():
            body = brief
            if channel == "discord":
                body = {"content": message, "allowed_mentions": {"parse": []}}
            elif channel == "telegram":
                body = {"chat_id": os.environ["ROMANIA_MCP_TELEGRAM_CHAT_ID"], "text": message}
            try:
                response = await client.post(url, json=body, follow_redirects=False)
                response.raise_for_status()
            except httpx.HTTPError:
                failures.append(channel)
    if failures:
        raise ValueError("Notification delivery failed. Check event log for details. Channels: " + ", ".join(sorted(set(failures))))
