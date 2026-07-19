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

    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
