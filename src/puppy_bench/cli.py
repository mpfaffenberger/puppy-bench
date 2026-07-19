"""puppy-bench CLI: operational entry points.

Thin wiring only (Zen: there should be one obvious way to run the thing) -
all real logic lives in the library modules.
"""

from __future__ import annotations

import argparse
import sys

from puppy_bench import __version__


def _cmd_solvers(_: argparse.Namespace) -> int:
    from puppy_bench.solver.adapter import load_solver_configs

    for config in load_solver_configs():
        marker = " [anchor]" if config.anchor else ""
        print(f"{config.id}: {' '.join(config.command)}"
              f" (fidelity={config.telemetry_fidelity.value}){marker}")
    return 0


def _cmd_ledger(args: argparse.Namespace) -> int:
    from puppy_bench.evolution.ledger import BudgetLedger

    ledger = BudgetLedger()
    if args.audit:
        print(ledger.audit_dump())
    else:
        print(f"balance: {ledger.balance()} chars over {len(ledger.entries)} entries")
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    from puppy_bench.analysis.export import export_batch

    path = export_batch(args.batch_id)
    print(f"exported spans for batch {args.batch_id} -> {path}")
    return 0


def _parse_when(raw: str | None):
    from datetime import UTC, datetime

    if raw is None:
        return None
    parsed = datetime.fromisoformat(raw)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def _cmd_close_window(args: argparse.Namespace) -> int:
    from puppy_bench.publish.disclosure import record_window

    closes_at = _parse_when(args.closes_at)
    record_window(args.batch_id, closes_at)
    print(f"eval window for {args.batch_id} closes at {closes_at.isoformat()}")
    return 0


def _cmd_disclose(args: argparse.Namespace) -> int:
    from puppy_bench.publish.disclosure import disclose_batch, disclose_due

    now = _parse_when(args.now)
    paths = (
        [disclose_batch(args.batch_id, now=now)]
        if args.batch_id
        else disclose_due(now)
    )
    if not paths:
        print("no eval windows due for disclosure")
    for path in paths:
        print(f"disclosed -> {path}")
    return 0


def _cmd_site(args: argparse.Namespace) -> int:
    from pathlib import Path

    from puppy_bench.publish.site import build_site

    out = build_site(out_dir=Path(args.out) if args.out else None)
    print(f"site built -> {out}")
    return 0


def _cmd_proxy(args: argparse.Namespace) -> int:
    import uvicorn

    uvicorn.run("puppy_bench.llm_proxy:app", host=args.host, port=args.port)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="puppy-bench")
    parser.add_argument("--version", action="version", version=f"puppy-bench {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("solvers", help="list configured solver harnesses").set_defaults(
        fn=_cmd_solvers
    )
    ledger = sub.add_parser("ledger", help="show self-mod budget ledger state")
    ledger.add_argument("--audit", action="store_true", help="dump full audit trail")
    ledger.set_defaults(fn=_cmd_ledger)
    export = sub.add_parser("export-batch", help="export a batch's spans to parquet")
    export.add_argument("batch_id")
    export.set_defaults(fn=_cmd_export)

    close = sub.add_parser("close-window", help="record when a batch's eval window closes")
    close.add_argument("batch_id")
    close.add_argument("closes_at", help="ISO timestamp (UTC assumed if naive)")
    close.set_defaults(fn=_cmd_close_window)
    disclose = sub.add_parser(
        "disclose", help="publish instance provenance for closed eval windows"
    )
    disclose.add_argument("batch_id", nargs="?", help="specific batch (default: all due)")
    disclose.add_argument("--now", help="override current time (ISO, for testing)")
    disclose.set_defaults(fn=_cmd_disclose)
    site = sub.add_parser("publish-site", help="build the static leaderboard site")
    site.add_argument("--out", help="output directory (default: <data>/site)")
    site.set_defaults(fn=_cmd_site)
    proxy = sub.add_parser("proxy", help="run the harness-neutral LLM telemetry proxy")
    proxy.add_argument("--host", default="0.0.0.0")
    proxy.add_argument("--port", type=int, default=8080)
    proxy.set_defaults(fn=_cmd_proxy)

    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
