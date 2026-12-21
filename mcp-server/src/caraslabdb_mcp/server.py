"""CarasLabDB MCP server -- read-only tools over the `lab` Postgres schema.

Launched over stdio by an MCP client (Claude Code/Desktop, or a desktop
agent on a workstation). Connection settings come from the standard libpq
environment variables (see db.py) and `--conninfo`; `--require-read-only-role`
refuses a login that can write. All tools are SELECT-only and say so in their
annotations (tools.READ_ONLY): there is no insert/update/delete surface, and
db.py's read-only session + transaction wrapper is the backstop if one is
ever introduced by mistake.
"""

import argparse

from mcp.server.fastmcp import FastMCP

from . import __version__, db
from .tools import (
    artifacts, breeding, dimensions, events, health, protocols, provenance, reference, scans,
    summary, tags, variables,
)

# Sent to the client at initialization; the rules an answer built on these
# tools has to keep.
INSTRUCTIONS = (
    "Read-only tools over the Caras Lab's `lab` database. Every list tool returns "
    "{row_count, limit, truncated, rows}: when truncated is true, more rows matched "
    "than were returned. A numeric value arrives as text with every digit the "
    "database stores (\"1.50\"), and a json/jsonb column (attributes, "
    "hardware_config, parameters, details, ...) as its JSON text: quote values as "
    "given, never rounded, converted or reformatted."
)

app = FastMCP("caraslabdb", instructions=INSTRUCTIONS)

reference.register(app)
dimensions.register(app)
events.register(app)
artifacts.register(app)
provenance.register(app)
tags.register(app)
variables.register(app)
summary.register(app)
health.register(app)
scans.register(app)
breeding.register(app)
protocols.register(app)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="caraslabdb-mcp",
        description="Read-only MCP server over the lab schema, on stdio. The connection "
                    "comes from the libpq environment (PGHOST, PGDATABASE, PGUSER, "
                    "~/.pgpass, PGSERVICE, ...) and --conninfo.")
    parser.add_argument(
        "--version", action="version", version="caraslabdb-mcp " + __version__,
        help="print the code version and exit")
    parser.add_argument(
        "--conninfo", default="", metavar="STRING",
        help="a libpq connection string or URI, e.g. 'service=lab_chat' or "
             "'host=labserver dbname=lab user=lab_chat'; it wins over the environment. "
             "Never a password: it goes in the password file.")
    parser.add_argument(
        "--require-read-only-role", action="store_true",
        help="refuse to answer any tool when the login can write to the lab schema, "
             "instead of only warning (design_docs/mcp-server.md §5)")
    args = parser.parse_args(argv)
    try:
        db.configure(conninfo=args.conninfo,
                     require_read_only_role=args.require_read_only_role)
    except ValueError as exc:
        parser.error(str(exc))
    app.run()


if __name__ == "__main__":
    main()
