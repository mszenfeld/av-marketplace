#!/usr/bin/env python3
"""Freeze, price and report on evaluations, and manage shared budget reservations."""

import argparse
import os
import sqlite3
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from eval_budget import build_quote, coverage, forecast, price_history, read_history
from eval_contract import Invalid, document, encode, freeze, loads, number, require
from eval_evidence import local_path
from eval_ledger import Ledger
from eval_result import build_result
from eval_views import render, render_estimate, render_status


def _freeze(args: argparse.Namespace) -> None:
    docs = [
        loads(getattr(args, name).read_bytes(), name)
        for name in ("catalog", "profile", "plan")
    ]
    data = encode(freeze(*docs, datetime.now(UTC).isoformat()))
    # Link only a fully written file, and never replace an existing plan.
    with tempfile.NamedTemporaryFile(dir=args.out.parent) as tmp:
        tmp.write(data)
        tmp.flush()
        os.link(tmp.name, args.out)


@contextmanager
def _stage_write(path: Path, data: bytes) -> Iterator[Path]:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        staged = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.close()
            yield staged
        finally:
            staged.unlink(missing_ok=True)


def _write(path: Path, data: bytes) -> None:
    with _stage_write(path, data) as staged:
        os.replace(staged, path)


def report(
    bundle_path: Path, profile_path: Path | None, roots: dict[str, Path], out: Path
) -> str:
    bundle = loads(bundle_path.read_bytes(), "bundle")
    profile = None
    if profile_path is not None:
        try:
            profile = loads(profile_path.read_bytes(), "profile")
        except (Invalid, OSError):
            profile = None
    result = build_result(bundle, roots, profile)
    paths = (out / "result.json", out / "report.html")
    protected = {bundle_path.resolve()}
    if profile_path:
        protected.add(profile_path.resolve())

    def protect(ref: object) -> None:
        if not isinstance(ref, dict):
            return
        try:
            protected.add(local_path(ref, roots))
        except Invalid:
            # Unknown or unsafe roots cannot be used to address a local output.
            return

    for series in bundle["series"]:
        protect(series.get("frozen_plan"))
        for source in series["sources"]:
            protect(source)
            if isinstance(source, dict):
                protect(source.get("attempt_ref"))
                if "ledger" in source:
                    protect({"root": source.get("root"), "path": source["ledger"]})
    for ref in result["evidence"].values():
        protect(ref)
    for path in paths:
        require(
            not path.is_symlink() and path.resolve() not in protected,
            "out",
            "protected_input",
        )
    if any(p.exists() for p in paths):
        require(all(p.is_file() for p in paths), "out", "occupied_output")
        previous = loads(paths[0].read_bytes(), "out")
        require(
            isinstance(previous, dict) and previous.get("kind") == "result",
            "out",
            "occupied_output",
        )
        with paths[1].open("rb") as previous_page:
            require(
                b"<title>AV Harness evaluation</title>" in previous_page.read(256),
                "out",
                "occupied_output",
            )
    out.mkdir(parents=True, exist_ok=True)
    table, html = render(result, roots, out)
    _write(paths[0], encode(result))
    _write(paths[1], html.encode("utf-8"))
    return table


def parse_roots(values: list[str]) -> dict[str, Path]:
    """Parse evidence root arguments without consulting the candidate repository."""
    roots = {}
    for value in values:
        alias, _, path = value.partition("=")
        require(alias and path and alias not in roots, "root")
        roots[alias] = Path(path)
    return roots


def _report(args: argparse.Namespace) -> None:
    sys.stdout.write(report(args.bundle, args.profile, parse_roots(args.root), args.out))


def read_object(path: Path, field: str) -> dict:
    """Read a JSON document with an object at the top level."""
    obj = loads(path.read_bytes(), field)
    if not isinstance(obj, dict):
        raise Invalid("invalid_field", field)
    return obj


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _quote_inputs(args: argparse.Namespace) -> tuple[dict, dict, dict]:
    return (
        read_object(args.plan, "plan"),
        read_object(args.budget, "budget"),
        read_object(args.tariff, "tariff"),
    )


def write_document(path: Path, doc: dict, *additional: tuple[Path, dict]) -> None:
    """Stage all outputs before publishing; replace only documents of the same kind."""
    outputs = ((path, doc), *additional)
    if additional:
        require(len({target.resolve() for target, _ in outputs}) == len(outputs), "out", "occupied_output")

    with ExitStack() as stack:
        stages = []
        for target, output in outputs:
            require(not target.is_symlink(), "out", "occupied_output")
            if target.exists():
                require(target.is_file(), "out", "occupied_output")
                try:
                    document(read_object(target, "out"), output["kind"])
                except Invalid as error:
                    raise Invalid("occupied_output", "out") from error
            stages.append((stack.enter_context(_stage_write(target, encode(output))), target))

        for staged, target in stages:
            os.replace(staged, target)


def _estimate(args: argparse.Namespace) -> None:
    plan_inputs = (args.plan, args.budget, args.tariff)
    require(
        not any(plan_inputs) or all(plan_inputs),
        "--plan, --budget and --tariff must be supplied together",
    )
    require(args.plan or args.history, "--plan or --history is required")
    require(
        bool(args.root) == (args.history is not None),
        "--history and --root must be supplied together",
    )
    history = (
        read_history(read_object(args.history, "history"), parse_roots(args.root))
        if args.history is not None
        else []
    )
    quote = snapshot = prediction = None
    if args.plan is not None:
        quote = build_quote(*_quote_inputs(args), _now())
        snapshot = coverage(quote, Ledger(args.ledger).runs(quote))
        states = snapshot["states"]
        invalid = [trial for trial, state in states.items() if state == "invalid"]
        if invalid:
            # Lost evidence cannot satisfy a judge or be regenerated by another claim.
            prediction = {
                "state": "blocked",
                "reason": "evidence_missing",
                "uncovered": invalid,
            }
        else:
            done = {
                trial
                for trial, state in states.items()
                if state in ("completed", "reused")
            }
            prediction = forecast(quote, done, history)
    doc = {
        "kind": "estimate",
        "schema_version": 1,
        "quote": quote,
        "coverage": snapshot,
        "forecast": prediction,
        "history": [price_history(entry) for entry in history],
    }
    write_document(args.out, doc)
    sys.stdout.write(render_estimate(doc))


def _period(args: argparse.Namespace) -> None:
    Ledger(args.ledger).set_period(read_object(args.period, "period"), _now())


def _approve(args: argparse.Namespace) -> None:
    try:
        Ledger(args.ledger).approve(
            *_quote_inputs(args),
            number(loads(args.api_usd, "api_usd"), "api_usd"),
            number(loads(args.plan_usd, "plan_usd"), "plan_usd"),
            args.approval_ref,
            _now(),
        )
    except Invalid as error:
        if error.issue["code"] == "missing_tariff":
            raise Invalid("missing_tariff", "tariff.entries") from error
        raise


def _claim(args: argparse.Namespace) -> int:
    tokens = loads(args.input_tokens, "input_tokens")
    if type(tokens) is not int or tokens < 0:
        raise Invalid("invalid_field", "input_tokens")
    decision = Ledger(args.ledger).claim(
        args.series,
        args.trial,
        read_object(args.config, "config"),
        tokens,
        args.requester,
        _now(),
    )
    print(encode(decision).decode())
    return 0 if decision["decision"] == "granted" else 3


def _settle(args: argparse.Namespace) -> None:
    ledger = Ledger(args.ledger)
    settlement = read_object(args.settlement, "settlement")
    at = _now()
    run = (
        ledger.settle(settlement, at)
        if args.evidence is None
        else ledger.reconcile(settlement, args.evidence, at)
    )
    print(encode(run).decode())


def _resume(args: argparse.Namespace) -> None:
    Ledger(args.ledger).resume(args.series, args.reason, _now())


def _close(args: argparse.Namespace) -> None:
    Ledger(args.ledger).close(args.series, args.reason, _now())


def _status(args: argparse.Namespace) -> None:
    doc = Ledger(args.ledger).status(args.series, _now())
    if args.out is not None:
        write_document(args.out, doc)
    sys.stdout.write(render_status(doc))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    lock = commands.add_parser("freeze")
    lock.set_defaults(action=_freeze)
    for name in ("catalog", "profile", "plan", "out"):
        lock.add_argument("--" + name, type=Path, required=True)
    view = commands.add_parser("report")
    view.set_defaults(action=_report)
    view.add_argument("--bundle", type=Path, required=True)
    view.add_argument("--profile", type=Path)
    view.add_argument("--root", action="append", required=True, metavar="NAME=DIR")
    view.add_argument("--out", type=Path, required=True)
    default_ledger = Path.home() / ".local/state/av-eval/budget.sqlite3"

    def ledger_command(
        name: str, action: Callable[[argparse.Namespace], int | None]
    ) -> argparse.ArgumentParser:
        command = commands.add_parser(name)
        command.set_defaults(action=action)
        command.add_argument("--ledger", type=Path, default=default_ledger)
        return command

    estimate = ledger_command("estimate", _estimate)
    approve = ledger_command("approve", _approve)
    for name in ("plan", "budget", "tariff"):
        estimate.add_argument("--" + name, type=Path)
        approve.add_argument("--" + name, type=Path, required=True)
    estimate.add_argument("--history", type=Path)
    estimate.add_argument("--root", action="append", default=[], metavar="NAME=DIR")
    estimate.add_argument("--out", type=Path, required=True)
    for name in ("api-usd", "plan-usd", "approval-ref"):
        approve.add_argument("--" + name, required=True)

    ledger_command("period", _period).add_argument("--period", type=Path, required=True)

    claim = ledger_command("claim", _claim)
    claim.add_argument("--config", type=Path, required=True)
    for name in ("series", "trial", "input-tokens", "requester"):
        claim.add_argument("--" + name, required=True)

    settle = ledger_command("settle", _settle)
    settle.set_defaults(evidence=None)
    reconcile = ledger_command("reconcile", _settle)
    for command in (settle, reconcile):
        command.add_argument("--settlement", type=Path, required=True)
    reconcile.add_argument("--evidence", type=Path, required=True)

    for command in (ledger_command("resume", _resume), ledger_command("close", _close)):
        command.add_argument("--series", required=True)
        command.add_argument("--reason", required=True)
    status = ledger_command("status", _status)
    status.add_argument("--series", required=True)
    status.add_argument("--out", type=Path)

    args = parser.parse_args(argv)
    try:
        return args.action(args) or 0
    except Invalid as error:
        print(error, file=sys.stderr)
        return 2
    except (ArithmeticError, UnicodeError, RecursionError):
        print("Invalid input value", file=sys.stderr)
        return 2
    except OSError as error:
        print(f"File operation failed: {error.strerror}", file=sys.stderr)
        return 2
    except sqlite3.Error:
        print("Budget ledger operation failed", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
