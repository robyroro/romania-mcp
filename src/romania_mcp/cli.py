"""Local imports and scheduled checks. The MCP stdio entry point stays unchanged."""

import argparse
import asyncio
import json
import sys

from . import datasets, exports, imports, index, market, reports, timeline, tracking
from .anaf import clean_cui
from .common import make_client
from .storage import Store


def parser():
    root = argparse.ArgumentParser(prog="romania-mcp-data", description="Company reports, imports and local monitoring")
    root.add_argument("--data-path", help="SQLite database path; otherwise ROMANIA_MCP_DATA_PATH is used")
    commands = root.add_subparsers(dest="command", required=True)
    report = commands.add_parser("report", help="Read a company report")
    report.add_argument("cui")
    report.add_argument("--years", type=int, choices=range(1, 11), default=5)
    report.add_argument("--refresh", action="store_true")
    report.add_argument("--save", action="store_true", help="Save a fresh snapshot")
    search = commands.add_parser("search", help="Search the imported ONRC index")
    search.add_argument("name")
    search.add_argument("--county")
    search.add_argument("--caen")
    search.add_argument("--caen-version", choices=("2", "3"))
    search.add_argument("--limit", type=int, default=20)
    catalog = commands.add_parser("catalog", help="Find data.gov.ro resource IDs")
    catalog.add_argument("query")
    for name in ("import", "sync"):
        command = commands.add_parser(name, help="Import a local export" if name == "import" else "Download a data.gov.ro resource")
        command.add_argument("file" if name == "import" else "resource_id")
        command.add_argument("--kind", choices=tuple(datasets.KINDS), required=True)
        command.add_argument("--published-on", required=True)
        command.add_argument("--period-start")
        command.add_argument("--period-end")
        if name == "import":
            command.add_argument("--source-url", required=True)
    prebuilt = commands.add_parser("index", help="Pull or build the prebuilt ONRC index")
    actions = prebuilt.add_subparsers(dest="action", required=True)
    pull = actions.add_parser("pull", help="Download the latest published index and load it")
    pull.add_argument("--url", help="manifest.json URL of a mirror; otherwise the GitHub release is used")
    pull.add_argument("--force", action="store_true", help="Load it even if the same snapshot is present")
    pull.add_argument("--with-caen", action="store_true",
                      help="Also load authorized CAEN activities (larger; needed only for search --caen)")
    build = actions.add_parser("build", help="Build an index from the latest data.gov.ro ONRC snapshot")
    build.add_argument("--out", required=True, help="Folder for the .sqlite3.xz file and manifest.json")
    build.add_argument("--include-natural-persons", action="store_true",
                       help="Keep PF, II and IF records. Do not publish an index built this way.")
    funds = commands.add_parser("funds", help="EU-funded projects from Kohesio")
    funds_actions = funds.add_subparsers(dest="action", required=True)
    funds_actions.add_parser("pull", help="Download Romania's Kohesio project files and load them")
    show = funds_actions.add_parser("show", help="Projects where a CUI is a beneficiary")
    show.add_argument("cui")
    show.add_argument("--limit", type=int, default=20)
    neighbours = commands.add_parser("neighbours", help="Companies registered at the same building")
    neighbours.add_argument("cui")
    neighbours.add_argument("--all", action="store_true", help="Also list deregistered companies")
    neighbours.add_argument("--limit", type=int, default=50)
    watch = commands.add_parser("watch", help="Add, update or pause a company watch")
    watch.add_argument("cui")
    watch.add_argument("--interval-hours", type=int, default=24)
    watch.add_argument("--disable", action="store_true")
    monitor = commands.add_parser("monitor", help="Check due watches; stdout contains events only")
    monitor.add_argument("--loop", action="store_true", help="Keep checking until stopped")
    monitor.add_argument("--poll-seconds", type=int, default=60)
    monitor.add_argument("--limit", type=int, default=5)
    suppliers = commands.add_parser("suppliers", help="Start or resume supplier checks")
    suppliers.add_argument("cuis", nargs="*")
    suppliers.add_argument("--job-id")
    suppliers.add_argument("--limit", type=int, default=3)
    suppliers.add_argument("--years", type=int, default=3)
    export = commands.add_parser("export", help="Read or export a supplier check")
    export.add_argument("job_id")
    export.add_argument("--format", choices=("json", "csv"), default="json")
    monitor.add_argument("--notify", action="store_true", help="Deliver event summaries to configured HTTPS channels")
    finance = commands.add_parser("finance", help="Load or build the financial index")
    finance.add_argument("action", choices=["pull", "build"])
    finance.add_argument("--years", type=int, nargs="+")
    finance.add_argument("--out", help="Output folder for build")
    finance.add_argument("--official", action="store_true", help="Use data.gov.ro directly")
    finance.add_argument("--force", action="store_true")
    seap = commands.add_parser("seap", help="Import quarterly SEAP exports")
    seap.add_argument("year", type=int)
    seap.add_argument("--quarter", type=int, choices=range(1, 5))
    seap.add_argument("--kind", choices=("contracts", "direct", "both"), default="contracts")
    seap.add_argument("--force", action="store_true")
    for action in ("discover", "watch-search", "searches", "compare", "benchmark", "peers", "industry",
                   "new", "timeline", "contracts", "company-export"):
        cmd = commands.add_parser(action)
        if action in ("benchmark", "peers", "timeline"):
            cmd.add_argument("cui")
        if action in ("compare", "company-export"):
            cmd.add_argument("cuis", nargs="+")
        if action == "company-export":
            cmd.add_argument("--format", choices=("xlsx", "pdf"), default="xlsx")
        if action in ("compare", "company-export", "benchmark", "peers", "industry"):
            cmd.add_argument("--year", type=int)
        if action in ("benchmark", "peers"):
            cmd.add_argument("--same-county", action="store_true")
        if action in ("discover", "new", "timeline", "contracts", "searches", "industry", "peers"):
            cmd.add_argument("--limit", type=int, default=20)
            if action not in ("industry", "peers"):
                cmd.add_argument("--offset", type=int, default=0)
        if action in ("discover", "watch-search"):
            for field in market.Filters.model_fields:
                cmd.add_argument("--" + field.replace("_", "-"))
        if action == "watch-search":
            cmd.add_argument("name")
            cmd.add_argument("--disable", action="store_true")
        if action == "searches":
            cmd.add_argument("name", nargs="?")
        if action == "industry":
            cmd.add_argument("caen")
            cmd.add_argument("--county")
        if action in ("new", "contracts"):
            cmd.add_argument("--since", required=action == "new")
            cmd.add_argument("--until")
        if action == "new":
            cmd.add_argument("--county")
            cmd.add_argument("--caen")
        if action == "contracts":
            for arg in ("buyer", "supplier", "cui", "title", "currency", "min-value", "max-value"):
                cmd.add_argument("--" + arg)
    web = commands.add_parser("dashboard", help="Serve the local market dashboard")
    web.add_argument("--port", type=int, default=8765)
    commands.add_parser("status", help="List imported datasets")
    return root


def emit(value):
    print(json.dumps(value, ensure_ascii=False, indent=2), flush=True)


async def run(args):
    store = Store(args.data_path)
    async with make_client() as client:
        if args.command == "finance":
            if args.action == "build":
                if not args.out:
                    raise ValueError("Choose an output directory with --out")
                result = await imports.build_finance(client, args.out, args.years)
            else:
                result = await imports.pull_finance(client, store, args.years, args.official, args.force)
        elif args.command == "seap":
            result = await imports.pull_seap(client, store, args.year, args.quarter, args.kind, args.force)
        elif args.command in ("discover", "watch-search"):
            values = {k: getattr(args, k) for k in market.Filters.model_fields if getattr(args, k) is not None}
            if args.command == "discover":
                result = market.discover(store, market.Filters(**values), args.limit, args.offset)
            else:
                result = tracking.watch(store, args.name, market.Filters(**values) if values else None, not args.disable)
        elif args.command == "searches":
            result = tracking.searches(store, args.name, args.limit, args.offset)
        elif args.command == "company-export":
            result = exports.save(store, args.cuis, args.year, args.format)
        elif args.command == "compare":
            result = market.compare(store, args.cuis, args.year)
        elif args.command in ("benchmark", "peers"):
            result = market.peers(store, args.cui, args.year, args.same_county, getattr(args, "limit", 10),
                                  args.command == "benchmark")
        elif args.command == "industry":
            result = market.overview(store, args.caen, args.year, args.county, args.limit)
        elif args.command == "new":
            result = market.new_companies(store, args.since, args.until, args.county, args.caen, args.limit, args.offset)
        elif args.command == "timeline":
            result = timeline.timeline(store, args.cui, args.limit, args.offset)
        elif args.command == "contracts":
            result = datasets.procurement(store, clean_cui(args.cui) if args.cui else None,
                                          args.since, args.until, args.limit, args.offset, buyer=args.buyer,
                                          supplier=args.supplier, title=args.title, min_value=args.min_value,
                                          max_value=args.max_value, currency=args.currency)
        elif args.command == "report":
            result = await reports.company_report(client, args.cui, args.years, args.refresh or args.save, store)
            if args.save:
                result = {"snapshot_id": store.save(result), "report": result}
        elif args.command == "search":
            result = datasets.search(store, args.name, args.county, args.caen, args.limit, caen_version=args.caen_version)
        elif args.command == "catalog":
            result = await datasets.catalog(client, args.query)
        elif args.command == "import":
            result = await asyncio.to_thread(datasets.import_file, store, args.file, args.kind, args.source_url,
                                             args.published_on, args.period_start, args.period_end)
        elif args.command == "sync":
            result = await datasets.sync_resource(client, store, args.resource_id, args.kind,
                                                  args.published_on, args.period_start, args.period_end)
        elif args.command == "index":
            if args.action == "pull":
                result = await index.pull(client, store, args.url, args.force, args.with_caen)
            else:
                result = await index.build(client, args.out, args.include_natural_persons)
        elif args.command == "funds":
            if args.action == "pull":
                result = await datasets.pull_eu_funds(client, store)
            else:
                result = datasets.eu_funds(store, clean_cui(args.cui), args.limit)
        elif args.command == "neighbours":
            result = datasets.neighbours(store, clean_cui(args.cui), args.all, args.limit)
        elif args.command == "watch":
            result = store.watch(clean_cui(args.cui), args.interval_hours, not args.disable)
        elif args.command == "monitor":
            if not 1 <= args.limit <= 50 or args.poll_seconds < 60:
                raise ValueError("Use limit 1..50 and poll-seconds of at least 60")
            urls = tracking.channels() if args.notify else {}
            while True:
                result = await reports.monitor(client, store, args.limit)
                for event in result["events"]:
                    print(json.dumps(event, ensure_ascii=False), flush=True)
                if urls:
                    await tracking.notify(client, urls, result["events"])
                if not args.loop:
                    return
                await asyncio.sleep(args.poll_seconds)
        elif args.command == "suppliers":
            result = await reports.supplier_check(client, store, args.cuis or None, args.job_id, args.limit, args.years)
        elif args.command == "export":
            result = reports.supplier_results(store, args.job_id, args.format, limit=500)
            if args.format == "csv":
                print(result["csv"], end="")
                return
        else:
            result = {"datasets": datasets.manifests(store)}
    emit(result)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parser().parse_args()
    try:
        if args.command == "dashboard":
            from .dashboard import serve
            serve(Store(args.data_path), args.port)
        else:
            asyncio.run(run(args))
    except KeyboardInterrupt:
        raise SystemExit(130)
    except Exception as exc:
        # Operational errors belong on stderr; scheduled output stays machine-readable.
        print(f"romania-mcp: {exc}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
