#!/usr/bin/env python3
"""Freeze, price and report on evaluations, and manage shared budget reservations."""

import argparse
import hashlib
import os
import sqlite3
import sys
import tempfile
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePath
from typing import cast

from eval_budget import build_quote, coverage, forecast, price_history, read_history
from eval_contract import (
    ARMS, Invalid, digest, document, encode, freeze, loads, number, require, validate_frozen,
)
from eval_evidence import local_path
from eval_experiment import audit, check, single_change, validate_plan
from eval_ledger import Ledger
from eval_page import render_page
from eval_result import build_candidate, build_result
from eval_scope import index_estimates, validate_history, validate_scope
from eval_views import render, render_estimate, render_status


def _freeze(args: argparse.Namespace) -> None:
    docs = [
        read_object(getattr(args, name), name)
        for name in ("catalog", "profile", "plan")
    ]
    frozen = freeze(*docs, _now())
    if "experiments" in frozen:
        validate_plan(frozen)
    _write_new_document(args.out, frozen)


def _experiment_check(args: argparse.Namespace) -> None:
    profile = check(read_object(args.profile, "experiment"), unattended=args.unattended)
    print(encode({key: profile[key] for key in ("roles", "agents", "routes")}).decode())


def _experiment_compare(args: argparse.Namespace) -> None:
    change = single_change(
        read_object(args.base, "base"), read_object(args.candidate, "candidate")
    )
    print(encode(change).decode())


def _experiment_audit(args: argparse.Namespace) -> int:
    frozen = read_object(args.plan, "frozen_plan")
    validate_frozen(frozen)
    validate_plan(frozen)
    entry = frozen.get("experiments", {}).get(args.arm)
    require(entry is not None, f"plan.experiments.{args.arm}", "missing_experiment")
    result = audit(
        entry["profile"], entry["uses"], read_object(args.telemetry, "telemetry"),
        run_id=args.run_id, attempt_id=args.attempt_id,
    )
    _write_new_document(args.out, result)
    return 3 if result["deviations"] else 0


def _calibrate(args: argparse.Namespace) -> None:
    candidate = build_candidate(read_object(args.bundle, "bundle"), parse_roots(args.root))
    _write_new_document(args.out, candidate)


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


def _write_new_document(path: Path, doc: dict) -> None:
    with _stage_write(path, encode(doc)) as staged:
        # Publish only a fully written file, without replacing an existing entry.
        os.link(staged, path)


def _approved_profile(path: Path | None) -> dict | None:
    if path is None:
        return None
    try:
        # Keep profile validation in the result builder so it can report the issue.
        return cast(dict | None, loads(path.read_bytes(), "profile"))
    except (Invalid, OSError):
        return None


def _history_skip_name(path: PurePath, directory: PurePath) -> str:
    name = path.relative_to(directory).as_posix()
    # POSIX filenames can carry undecodable bytes as surrogate code points.
    return name.encode("utf-8", "backslashreplace").decode("utf-8")


def _report_history(
    directory: Path | None, result_sha: str, out: Path,
) -> tuple[list[tuple[str, dict]], list[tuple[str, str, str | None]], list[Path]]:
    previous, skipped, inputs = [], [], []
    if directory is None:
        return previous, skipped, inputs
    require(directory.is_dir(), "history", "invalid_directory")

    seen = {result_sha}
    output_dir = out.resolve()
    for path in sorted(directory.glob("*/result.json")):
        if path.parent.resolve() == output_dir:
            continue
        try:
            body = path.read_bytes()
        except OSError:
            skipped.append((_history_skip_name(path, directory), "unreadable", None))
            inputs.append(path)
            continue
        sha = hashlib.sha256(body).hexdigest()
        if sha in seen:
            continue
        try:
            doc = loads(body, "result")
            validate_history(doc)
            encode(doc)
        except Invalid as error:
            skipped.append((_history_skip_name(path, directory), error.issue["code"], sha))
        except (ArithmeticError, RecursionError, UnicodeError):
            skipped.append((_history_skip_name(path, directory), "invalid_value", sha))
        else:
            previous.append((sha, doc))
            seen.add(sha)
        inputs.append(path)
    previous.sort(key=lambda row: row[0])
    return previous, skipped, inputs


def report(
    bundle_path: Path,
    profile_path: Path | None,
    roots: dict[str, Path],
    out: Path,
    *,
    control_profile_path: Path | None = None,
    scope_path: Path | None = None,
    estimate_paths: Sequence[Path] = (),
    history_dir: Path | None = None,
) -> str:
    bundle = loads(bundle_path.read_bytes(), "bundle")
    result = build_result(
        bundle,
        roots,
        _approved_profile(profile_path),
        control_profile=_approved_profile(control_profile_path),
    )
    scope = read_object(scope_path, "scope") if scope_path is not None else None
    if scope is not None:
        validate_scope(scope)
    estimates = index_estimates([read_object(path, "estimate") for path in estimate_paths])
    result_bytes = encode(result)
    result_sha = hashlib.sha256(result_bytes).hexdigest()
    previous, skipped, history_paths = _report_history(history_dir, result_sha, out)
    report_id = "AVR-" + digest({
        "result": result_sha,
        "scope": scope,
        "estimates": [estimates[sid] for sid in sorted(estimates)],
        "history": [
            *(sha for sha, _ in previous),
            *({"path": path, "code": code, "sha256": sha} for path, code, sha in skipped),
        ],
    })[:12]
    table, source_html = render(result, roots, out)
    summary, html = render_page(
        result,
        scope=scope,
        estimates=estimates,
        previous=[doc for _, doc in previous],
        skipped=[(path, code) for path, code, _ in skipped],
        report_id=report_id,
        result_sha=result_sha,
        source_html=source_html,
    )
    outputs = {
        "result.json": result_bytes,
        "report.html": html.encode("utf-8"),
        "summary.txt": summary.encode("utf-8"),
    }
    outputs["report.sha256"] = "".join(
        f"{hashlib.sha256(body).hexdigest()}  {name}\n"
        for name, body in outputs.items()
    ).encode("ascii")
    protected = {
        path.resolve()
        for path in (
            bundle_path, profile_path, control_profile_path, scope_path, history_dir,
            *estimate_paths, *history_paths,
        )
        if path is not None
    }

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
    missing = []
    for name, body in outputs.items():
        path = out / name
        require(not path.is_symlink(), "out", "occupied_output")
        require(path.resolve() not in protected, "out", "protected_input")
        if path.exists():
            require(path.is_file() and path.read_bytes() == body, "out", "occupied_output")
        else:
            missing.append((path, body))

    if missing:
        out.mkdir(parents=True, exist_ok=True)
        for path, body in missing:
            with _stage_write(path, body) as staged:
                os.link(staged, path)

    return summary + "\n" + table


def parse_roots(values: list[str]) -> dict[str, Path]:
    """Parse evidence root arguments without consulting the candidate repository."""
    roots = {}
    for value in values:
        alias, _, path = value.partition("=")
        require(alias and path and alias not in roots, "root")
        roots[alias] = Path(path)
    return roots


def _report(args: argparse.Namespace) -> None:
    sys.stdout.write(
        report(
            args.bundle,
            args.profile,
            parse_roots(args.root),
            args.out,
            control_profile_path=args.control_profile,
            scope_path=args.scope,
            estimate_paths=args.estimate,
            history_dir=args.history,
        )
    )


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
    experiment = commands.add_parser("experiment").add_subparsers(required=True)

    check_profile = experiment.add_parser("check")
    check_profile.set_defaults(action=_experiment_check)
    check_profile.add_argument("--profile", type=Path, required=True)
    check_profile.add_argument("--unattended", action="store_true")

    compare = experiment.add_parser("compare")
    compare.set_defaults(action=_experiment_compare)
    for name in ("base", "candidate"):
        compare.add_argument("--" + name, type=Path, required=True)

    audit_run = experiment.add_parser("audit")
    audit_run.set_defaults(action=_experiment_audit)
    audit_run.add_argument("--arm", choices=(*ARMS, "judging"), required=True)
    for name in ("run-id", "attempt-id"):
        audit_run.add_argument("--" + name, required=True)
    for name in ("plan", "telemetry", "out"):
        audit_run.add_argument("--" + name, type=Path, required=True)

    calibrate = commands.add_parser("calibrate")
    calibrate.set_defaults(action=_calibrate)
    calibrate.add_argument("--bundle", type=Path, required=True)
    calibrate.add_argument("--root", action="append", required=True, metavar="NAME=DIR")
    calibrate.add_argument("--out", type=Path, required=True)

    view = commands.add_parser("report")
    view.set_defaults(action=_report)
    view.add_argument("--bundle", type=Path, required=True)
    view.add_argument("--profile", type=Path)
    view.add_argument("--control-profile", type=Path, metavar="FILE")
    view.add_argument("--scope", type=Path, metavar="FILE")
    view.add_argument("--estimate", action="append", type=Path, default=[], metavar="FILE")
    view.add_argument("--history", type=Path, metavar="DIR")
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
