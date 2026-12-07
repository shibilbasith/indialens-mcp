"""Command line: `indialens serve` runs the MCP server; other commands feed and inspect the data."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys

from .server import build_app, create_server, http_security


def serve_main() -> None:
    """Entry point for the `indialens-mcp` command, so `uvx indialens-mcp` starts the server.

    Extra flags pass through: `indialens-mcp --http --port 8000`.
    """
    main(["serve", *sys.argv[1:]])


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="indialens", description="IndiaLens MCP server and data jobs")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the MCP server (stdio by default)")
    serve.add_argument("--http", action="store_true", help="serve Streamable HTTP instead of stdio")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--allowed-host", action="append", default=[], metavar="HOST",
                       help="public hostname of a tunnel/proxy in front of --http, e.g. abc.trycloudflare.com "
                            "(repeatable; also read from INDIALENS_ALLOWED_HOSTS, comma-separated)")

    ingest = sub.add_parser("ingest-mandi", help="fetch the latest mandi prices from data.gov.in")
    ingest.add_argument("--state", help="only this state, e.g. Kerala")
    ingest.add_argument("--commodity", help="only this Agmarknet commodity, e.g. Tomato")
    ingest.add_argument("--max-records", type=int)

    locate = sub.add_parser("locate-markets", help="geocode mandis that have no coordinates yet")
    locate.add_argument("--limit", type=int, default=200)

    sub.add_parser("snapshot-metals", help="store today's gold/silver rates (run daily for history)")
    sub.add_parser("seed-demo", help="load SYNTHETIC demo prices (clearly labelled) to try the tools")
    sub.add_parser("status", help="show data freshness and recent ingestion runs")

    args = parser.parse_args(argv)
    # stdout is the MCP channel in stdio mode: all logging goes to stderr.
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s")
    app = build_app()

    if args.command == "serve":
        server = create_server(app)
        if args.http:
            hosts = args.allowed_host + os.environ.get("INDIALENS_ALLOWED_HOSTS", "").split(",")
            server.run("streamable-http", host=args.host, port=args.port, transport_security=http_security(hosts))
        else:
            server.run()
        return

    if args.command == "ingest-mandi":
        result = app.mandi.ingest(args.state, args.commodity, args.max_records)
    elif args.command == "locate-markets":
        result = app.mandi.geocoder.locate_markets(args.limit)  # type: ignore[union-attr]
    elif args.command == "snapshot-metals":
        rates = app.metals.rates()
        result = {"gold_22k_per_gram": rates["gold_inr_estimate"]["22K"]["per_gram"],
                  "silver_per_kg": rates["silver_inr_estimate"]["per_kg"]}
    elif args.command == "seed-demo":
        from .demo import seed_demo
        live = app.store.scalar("SELECT COUNT(*) FROM prices WHERE source != 'demo-synthetic'")
        if live:
            sys.exit("Refusing to mix demo rows into a database with real prices. Set INDIALENS_DB_PATH "
                     "to a separate file for the demo.")
        result = seed_demo(app.store)
    else:
        result = app.mandi.status()
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
