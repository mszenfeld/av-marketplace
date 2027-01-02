#!/usr/bin/env python3
"""Freeze, price and report on evaluations, and manage shared budget reservations."""

import argparse
import errno
import fcntl
import hashlib
import os
import sqlite3
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path, PurePath
from stat import S_ISLNK, S_ISREG
from typing import cast
from uuid import uuid4

import eval_baseline
import eval_calibration
from eval_budget import build_quote, coverage, forecast, price_history, read_history
from eval_contract import (
    ARMS, Invalid, digest, document, encode, freeze, loads, number, require, validate_frozen,
)
from eval_evidence import local_path
from eval_experiment import audit, check, single_change, validate_plan
from eval_ledger import Ledger
from eval_models import build_comparison, validate_definition
from eval_models_page import render_comparison
from eval_page import render_page
from eval_pilot import read_pilots
from eval_result import build_candidate, build_result
from eval_scope import index_estimates, validate_history, validate_scope
from eval_views import fmt, render, render_estimate, render_status


def _freeze(args: argparse.Namespace) -> None:
    docs = [
        read_object(getattr(args, name), name)
        for name in ("catalog", "profile", "plan")
    ]
    frozen = freeze(*docs, _now())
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


def _calibration_inputs(args: argparse.Namespace) -> tuple[dict, list[dict]]:
    return read_object(args.policy, "policy"), [read_object(path, "calibration") for path in args.calibration]


def _baseline_gates(args: argparse.Namespace) -> int:
    policy, calibrations = _calibration_inputs(args)
    result = eval_calibration.gates(policy, calibrations, _now())
    _write_new_document(args.out, result)
    return 0 if result["status"] == "ready" else 3


def _proposal_from_files(args: argparse.Namespace) -> dict:
    policy, calibrations = _calibration_inputs(args)
    return eval_calibration.propose(
        policy, read_object(args.gates, "gates"), calibrations,
        read_object(args.holdout, "holdout"), read_object(args.broken, "broken"),
    )


def _baseline_propose(args: argparse.Namespace) -> int:
    result = _proposal_from_files(args)
    _write_new_document(args.out, result)
    return 0 if result["status"] == "ready" else 3


def _baseline_approve(args: argparse.Namespace) -> None:
    supplied = read_object(args.proposal, "proposal")
    result = _proposal_from_files(args)
    require(digest(supplied) == digest(result), "proposal", "proposal_mismatch")

    def change(registry: dict | None) -> dict:
        return eval_baseline.approve(registry, result, approval_ref=args.approval_ref, at=_now())

    update_registry(args.registry, change)


def _baseline_switch(args: argparse.Namespace) -> None:
    def change(registry: dict | None) -> dict:
        require(registry is not None, "registry", "missing_baseline")
        return eval_baseline.switch(
            registry, target=args.target, variant=args.variant, to=args.to,
            approval_ref=args.approval_ref, reason=args.reason, at=_now(),
        )

    update_registry(args.registry, change)


def _baseline_show(args: argparse.Namespace) -> None:
    registry = read_object(args.registry, "registry")
    active = eval_baseline.current(registry, args.target)

    def selected(entry: dict) -> bool:
        return ((args.target is None or entry["target"] == args.target)
                and (args.variant is None or entry["variant"] == args.variant))

    entries = [entry for entry in registry["baselines"] if selected(entry)]
    selected_ids = {entry["baseline_id"] for entry in entries}
    active = [entry for entry in active if selected(entry)]
    active_ids = {entry["baseline_id"] for entry in active}
    if args.out is not None:
        require(active, "registry", "missing_baseline")
        require(len(active) == 1, "registry", "ambiguous_baseline")
        _write_new_document(args.out, eval_baseline.comparison_profile(active[0]))
    print(encode({
        "synthetic": registry["synthetic"],
        "current": active,
        "history": [entry for entry in entries if entry["baseline_id"] not in active_ids],
        "events": [event for event in registry["events"] if event["baseline_id"] in selected_ids],
    }).decode())


@contextmanager
def _stage_write(path: Path, data: bytes, *, dir_fd: int | None = None) -> Iterator[Path]:
    staged = path.with_name(f".av-eval-{uuid4().hex}")

    def opener(name: str, flags: int) -> int:
        return os.open(name, flags, 0o600, dir_fd=dir_fd)

    created = False
    try:
        with open(staged, "xb", opener=opener) as tmp:
            created = True
            tmp.write(data)
        yield staged
    finally:
        if created:
            with suppress(FileNotFoundError):
                os.unlink(staged, dir_fd=dir_fd)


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


def _checksums(outputs: dict[str, bytes]) -> bytes:
    return "".join(
        f"{hashlib.sha256(body).hexdigest()}  {name}\n"
        for name, body in outputs.items()
    ).encode("ascii")


def _publish(out: Path, outputs: dict[str, bytes], protected: set[Path]) -> None:
    # Only the user-selected output root may be a symlink.
    try:
        base = out.resolve()
    except RuntimeError as error:
        raise Invalid("occupied_output", "out") from error

    with ExitStack() as stack:
        directories: dict[Path, int | None] = {}

        def directory_fd(directory: Path, *, create: bool = False) -> int | None:
            fd = directories.get(directory)
            if fd is not None or (not create and directory in directories):
                return fd

            operand: Path | str
            if directory == base:
                operand, parent_fd = base, None
            else:
                operand = directory.name
                parent_fd = directory_fd(directory.parent, create=create)
                if parent_fd is None:
                    directories[directory] = None
                    return None

            try:
                if create:
                    if parent_fd is None:
                        directory.mkdir(parents=True, exist_ok=True)
                    else:
                        with suppress(FileExistsError):
                            os.mkdir(operand, dir_fd=parent_fd)
                fd = os.open(operand, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
            except FileNotFoundError:
                if create:
                    raise
                fd = None
            except OSError as error:
                if error.errno in (errno.ENOTDIR, errno.ELOOP, errno.EEXIST):
                    raise Invalid("occupied_output", "out") from error
                raise
            if fd is not None:
                stack.callback(os.close, fd)
            directories[directory] = fd
            return fd

        require(directory_fd(base) is not None or not out.is_symlink(), "out", "occupied_output")
        missing: list[tuple[Path, str, bytes]] = []
        for name, body in outputs.items():
            relative = Path(name)
            directory, filename = base / relative.parent, relative.name
            fd = directory_fd(directory)
            mode = None
            if fd is not None:
                with suppress(FileNotFoundError):
                    mode = os.lstat(filename, dir_fd=fd).st_mode
            require(mode is None or not S_ISLNK(mode), "out", "occupied_output")
            require(directory / filename not in protected, "out", "protected_input")
            if fd is None or mode is None:
                missing.append((directory, filename, body))
            else:
                require(S_ISREG(mode), "out", "occupied_output")
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                with os.fdopen(os.open(filename, flags, dir_fd=fd), "rb") as current:
                    require(S_ISREG(os.fstat(current.fileno()).st_mode), "out", "occupied_output")
                    require(current.read(len(body) + 1) == body, "out", "occupied_output")

        # Keep the checked directories open so staging, linking and cleanup never re-resolve them.
        for directory, _, _ in missing:
            directory_fd(directory, create=True)
        for directory, filename, body in missing:
            fd = directories[directory]
            assert fd is not None
            with _stage_write(Path(filename), body, dir_fd=fd) as staged:
                os.link(staged, filename, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)


def report(
    bundle_path: Path,
    profile_path: Path | None,
    roots: dict[str, Path],
    out: Path,
    *,
    control_profile_path: Path | None = None,
    baselines_path: Path | None = None,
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
        registry=read_object(baselines_path, "baseline_registry") if baselines_path is not None else None,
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
    outputs["report.sha256"] = _checksums(outputs)
    protected = {
        path.resolve()
        for path in (
            bundle_path, profile_path, control_profile_path, baselines_path, scope_path, history_dir,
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
    _publish(out, outputs, protected)

    return summary + "\n" + table


def model_report(definition_path: Path, results: dict[str, Path], roots: dict[str, Path], out: Path) -> str:
    """Publish a model comparison from recorded results and pilots."""
    definition = read_object(definition_path, "model_report")
    validate_definition(definition)

    documents: dict[str, dict] = {}
    result_sha256: dict[str, str] = {}
    for name, path in results.items():
        body = path.read_bytes()
        field = f"results[{name}]"
        doc = loads(body, field)
        if not isinstance(doc, dict):
            raise Invalid("invalid_field", field)
        documents[name] = doc
        result_sha256[name] = hashlib.sha256(body).hexdigest()

    refs = definition["pilots"]
    pilots = read_pilots(refs, roots)
    protected = {definition_path.resolve(), *(path.resolve() for path in results.values())}
    protected.update(
        local_path({"root": pilot["root"], "path": name}, roots)
        for pilot in refs
        for name in (pilot["decisions"], *pilot["trials"])
    )

    comparison = build_comparison(definition, documents, pilots, result_sha256=result_sha256)
    html, charts = render_comparison(comparison)
    outputs = {"comparison.json": encode(comparison), "report.html": html.encode("utf-8")}
    outputs.update((f"charts/{part_id}.svg", svg.encode("utf-8")) for part_id, svg in charts.items())
    outputs["report.sha256"] = _checksums(outputs)
    _publish(out, outputs, protected)

    lines = [fmt(comparison["title"])]
    for stage in comparison["stages"]:
        for part in stage["parts"]:
            name = fmt(stage["name"])
            if part["name"] is not None:
                name += f" — {fmt(part['name'])}"
            summary = part["summary"]
            lines.extend((
                "", name,
                f"Kto wypadł najlepiej? {fmt(summary['best']['text'])}",
                f"Kto wypadł najgorzej? {fmt(summary['worst']['text'])}",
            ))

    return "\n".join(lines) + "\n"


def parse_roots(values: list[str], field: str = "root") -> dict[str, Path]:
    """Parse named paths without consulting the candidate repository."""
    roots = {}
    for value in values:
        alias, _, path = value.partition("=")
        require(alias and path and alias not in roots, field)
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
            baselines_path=args.baselines,
            scope_path=args.scope,
            estimate_paths=args.estimate,
            history_dir=args.history,
        )
    )


def _models(args: argparse.Namespace) -> None:
    sys.stdout.write(model_report(
        args.definition, parse_roots(args.result, "result"), parse_roots(args.root), args.out,
    ))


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


def write_document(
    path: Path, doc: dict, *additional: tuple[Path, dict],
    check_current: Callable[[], None] | None = None,
) -> None:
    """Stage outputs before publishing, optionally rechecking an already validated primary file."""
    outputs = ((path, doc), *additional)
    if additional:
        require(len({target.resolve() for target, _ in outputs}) == len(outputs), "out", "occupied_output")

    with ExitStack() as stack:
        stages = []
        for target, output in outputs:
            if check_current is None or target != path:
                require(not target.is_symlink(), "out", "occupied_output")
                if target.exists():
                    require(target.is_file(), "out", "occupied_output")
                    try:
                        document(read_object(target, "out"), output["kind"])
                    except Invalid as error:
                        raise Invalid("occupied_output", "out") from error
            stages.append((stack.enter_context(_stage_write(target, encode(output))), target))

        if check_current is not None:
            check_current()
        for staged, target in stages:
            os.replace(staged, target)


def _optional_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def update_registry(path: Path, change: Callable[[dict | None], dict]) -> None:
    """Hold the sidecar lock across an atomic registry read, change and replacement."""
    lock_path = path.with_name(path.name + ".lock")
    try:
        lock = os.open(lock_path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o666)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise Invalid("occupied_output", "registry") from error
        raise

    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        require(not path.is_symlink(), "registry", "occupied_output")
        before = _optional_bytes(path)
        registry = None
        expected = None
        if before is not None:
            registry = cast(dict, loads(before, "registry"))
            eval_baseline.validate(registry)
            expected = hashlib.sha256(before).digest()

        def unchanged() -> None:
            require(not path.is_symlink(), "registry", "stale_registry")
            try:
                raw = _optional_bytes(path)
            except IsADirectoryError as error:
                raise Invalid("stale_registry", "registry") from error
            actual = None if raw is None else hashlib.sha256(raw).digest()
            require(actual == expected, "registry", "stale_registry")

        updated = change(registry)
        document(updated, "baseline_registry")
        write_document(path, updated, check_current=unchanged)
    finally:
        os.close(lock)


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


def _baseline_commands(command: argparse.ArgumentParser) -> None:
    commands = command.add_subparsers(required=True)
    gates = commands.add_parser("gates")
    propose = commands.add_parser("propose")
    approve = commands.add_parser("approve")
    switch = commands.add_parser("switch")
    show = commands.add_parser("show")

    gates.set_defaults(action=_baseline_gates)
    propose.set_defaults(action=_baseline_propose)
    approve.set_defaults(action=_baseline_approve)
    switch.set_defaults(action=_baseline_switch)
    show.set_defaults(action=_baseline_show)

    for item in (gates, propose, approve):
        item.add_argument("--policy", type=Path, required=True)
        item.add_argument("--calibration", type=Path, action="append", required=True)
    for item in (propose, approve):
        for name in ("gates", "holdout", "broken"):
            item.add_argument("--" + name, type=Path, required=True)
    for item in (gates, propose):
        item.add_argument("--out", type=Path, required=True)
    for item in (approve, switch, show):
        item.add_argument("--registry", type=Path, required=True)
    for item in (approve, switch):
        item.add_argument("--approval-ref", required=True)
    for item in (switch, show):
        item.add_argument("--target", required=item is switch)
        item.add_argument("--variant", choices=eval_baseline.VARIANTS, required=item is switch)
    approve.add_argument("--proposal", type=Path, required=True)
    switch.add_argument("--reason", required=True)
    destination = switch.add_mutually_exclusive_group(required=True)
    destination.add_argument("--to")
    destination.add_argument("--withdraw", action="store_true")
    show.add_argument("--out", type=Path)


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

    _baseline_commands(commands.add_parser("baseline"))

    view = commands.add_parser("report")
    view.set_defaults(action=_report)
    view.add_argument("--bundle", type=Path, required=True)
    view.add_argument("--profile", type=Path)
    view.add_argument("--control-profile", type=Path, metavar="FILE")
    view.add_argument("--baselines", type=Path, metavar="FILE")
    view.add_argument("--scope", type=Path, metavar="FILE")
    view.add_argument("--estimate", action="append", type=Path, default=[], metavar="FILE")
    view.add_argument("--history", type=Path, metavar="DIR")
    view.add_argument("--root", action="append", required=True, metavar="NAME=DIR")
    view.add_argument("--out", type=Path, required=True)

    models = commands.add_parser("models")
    models.set_defaults(action=_models)
    models.add_argument("--definition", type=Path, required=True, metavar="FILE")
    models.add_argument("--result", action="append", default=[], metavar="NAME=FILE")
    models.add_argument("--root", action="append", default=[], metavar="NAME=DIR")
    models.add_argument("--out", type=Path, required=True, metavar="DIR")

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
