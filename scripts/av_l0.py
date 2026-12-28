#!/usr/bin/env python3
"""Compare a baseline and candidate using recorded controls, without a model."""

import argparse
import os
import platform
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from eval_contract import encode
from eval_select import TRIALS, Change, has_probe
from eval_select import select as select_trials
from l0_replay import (
    DRIVERS,
    MODULE_DEADLINE_S,
    MODULE_TARGET_S,
    RECORDING_TIMEOUT_S,
    ReplayWork,
    Tree,
    default_base,
    export_tree,
    git_bytes,
    harness_version,
    load_index,
    offline_prefix,
    omp_modules,
    replay,
    resolve_revision,
    snapshot_modules,
    trusted_scripts,
    verify_trusted,
)
from l0_result import Recordings, Run, finish, prepare, stamp
from l0_select import rules_changed, select

SCRIPTS = Path(__file__).resolve().parent
STATUSES = {"pass": "PASS", "fail": "FAIL", "gap": "INCOMPLETE"}


def network() -> str:
    """Report a route diagnostic; it does not authorize exposing private recordings."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))
    except OSError:
        return "blocked"
    return "open"


def _compare(repo: Path, work: Path, base_rev: str | None, head_rev: str | None) -> tuple[Tree, Tree, list[str]]:
    head = resolve_revision(repo, "HEAD" if head_rev is None else head_rev)
    base = resolve_revision(repo, base_rev) if base_rev is not None else default_base(repo, head)
    baseline = export_tree(repo, work, "baseline", base)
    candidate = export_tree(repo, work, "candidate", head, worktree=head_rev is None)
    changed = sorted(path for path in baseline.files.keys() | candidate.files.keys()
                     if baseline.files.get(path) != candidate.files.get(path))
    if not changed:
        raise ValueError("nothing to compare")
    return baseline, candidate, changed


def _changes(base: Tree, candidate: Tree, changed: list[str]) -> list[Change]:
    def blob(tree: Tree, path: str) -> bytes | None:
        if path not in tree.files:
            return None
        file = tree.root / path
        return os.fsencode(os.readlink(file)) if file.is_symlink() else file.read_bytes()

    return [
        Change(path, blob(base, path), blob(candidate, path)) if has_probe(path) else Change(path, None, None)
        for path in changed
    ]


def _run_replays(base: Tree, candidate: Tree, controls: list[dict], recordings: Recordings,
                 work: ReplayWork) -> tuple[list[Run], dict[str, float]]:
    modules: dict[str, float] = {}
    runs = []
    for arm in (base, candidate):
        for control in controls:
            module = control["module"]
            spent = modules.get(module, 0.0)
            before, t0 = stamp(), work.clock()
            result = replay(arm, control, recordings.by_control[control["id"]],
                            replace(work, remaining_s=MODULE_DEADLINE_S - spent))
            elapsed = work.clock() - t0
            modules[module] = spent + elapsed
            runs.append(Run(arm.arm, control, result, before, stamp(), elapsed))
    return runs, modules


def _control_rows(controls: list[dict], runs: list[Run]) -> tuple[list[dict], list[dict]]:
    by_id = {(row.control["id"], row.arm): row for row in runs}
    rows, not_checked = [], []
    for control in controls:
        cid = control["id"]
        base, cand = by_id[cid, "baseline"], by_id[cid, "candidate"]
        for arm in (base, cand):
            not_checked.extend(dict(gap, control=cid, arm=arm.arm) for gap in arm.replay["gaps"])
        not_checked.extend({"code": "known_gap", "detail": detail, "control": cid} for detail in control["known_gaps"])
        paths = cand.evidence_paths()
        rows.append({
            "id": cid, "module": control["module"], "baseline": STATUSES[base.replay["status"]],
            "candidate": STATUSES[cand.replay["status"]], "elapsed_s": round(base.elapsed_s + cand.elapsed_s, 3),
            "evidence": {key: f"evidence/{paths[key]}" if key in paths else None
                         for key in ("input", "execution", "output", "judgment")},
        })
    return rows, not_checked


def _tree_row(tree: Tree, dirty: bool) -> dict:
    return {"id": tree.id, "revision": tree.revision, "tree_sha256": tree.sha256, "dirty": dirty}


def _terminal(text: str) -> str:
    if text.isprintable():
        return text
    return "".join(char if char.isprintable() else ascii(char)[1:-1] for char in text)


def _print_failures(runs: list[Run]) -> None:
    failed = [run for run in runs if run.replay["status"] == "fail"]
    if not failed:
        return

    print("\nFailures:")
    for run in failed:
        label = f"{run.control['id']} ({run.arm})"
        if error := run.replay.get("error"):
            print(_terminal(f"  {label}: {error}"))
            continue

        for row in run.replay["observations"]:
            if row["match"]:
                continue
            if row["error"] is not None:
                detail = row["error"]
            elif row["expected"] is None:
                detail = "observation mismatch (details withheld)"
            else:
                expected = encode(row["expected"]).decode()
                observed = encode(row["observed"]).decode()
                detail = f"expected {expected}, observed {observed}"
            print(_terminal(f"  {label}: {row['recording']}: {detail}"))


def _print(summary: dict, out: Path, runs: list[Run]) -> None:
    hardware = summary["hardware"]
    print(_terminal(f"L0 {summary['outcome']} · baseline {summary['base']['revision']} · "
                    f"candidate {summary['candidate']['revision']} ({summary['candidate']['id']})"))
    print(_terminal(f"Model calls: 0 · inference cost: 0 · network: {summary['network']} · "
                    f"{summary['elapsed_s']:.2f} s on {hardware['platform']}, {hardware['machine']}, "
                    f"{hardware['cpu_count']} CPUs, Python {hardware['python']}"))
    print("\nModules (both arms):")
    for item in summary["modules"]:
        target = "within target" if item["within_target"] else "over target"
        print(_terminal(f"  {item['module']}: {item['elapsed_s']:.2f} s / {item['target_s']} s ({target})"))
    print("\nControls (baseline → candidate):")
    for item in summary["controls"]:
        print(_terminal(f"  {item['id']}: {item['baseline']} → {item['candidate']} ({item['elapsed_s']:.2f} s)"))
    _print_failures(runs)
    print("\nSkipped:")
    for item in summary["skipped"]:
        print(_terminal(f"  {item['control']}: {item['reason']}"))
    print("\nNot checked:")
    for item in summary["not_checked"]:
        arm = f" ({item['arm']})" if "arm" in item else ""
        print(_terminal(f"  {item['control']}{arm}: {item['code']} — {item['detail']}"))
    if summary["model_trial"]:
        print("\nNeeds a maintainer eval or a model trial (recordings do not show how a changed prompt behaves):")
        for item in summary["model_trial"]:
            trial = TRIALS[item["reason"]]
            if not trial.blocking:
                label = "informational"
            else:
                label = "required before merge" if trial.stage == "pr" else "required before release"
            print(_terminal(f"  {item['path']}: {trial.title} ({label})"))
    if summary["unknown_paths"]:
        print("\nNo rule for these paths; add one to RULES in scripts/eval_select.py:")
        for path in summary["unknown_paths"]:
            print(_terminal(f"  {path}"))
    if summary["rules_changed"]:
        print("\nChanged replay rules (this run used the trusted copy next to the script):")
        for path in summary["rules_changed"]:
            print(_terminal(f"  {path}"))
    print(f"\nResult: {_terminal(str(out / summary['result']))}\nReport: {_terminal(str(out / summary['report']))}")


def _run(args: argparse.Namespace, clock: Callable[[], float], recording_timeout_s: float | None) -> int:
    t0 = clock()
    if args.out.is_symlink() or (args.out.exists() and (not args.out.is_dir() or any(args.out.iterdir()))):
        raise ValueError("--out must not exist or must be an empty directory.")
    out = args.out.resolve()
    repo = args.repo.resolve(strict=True)
    trusted = trusted_scripts(SCRIPTS)
    controls, rows, index_sha = load_index(SCRIPTS / "l0_recordings", trusted)
    controls.sort(key=lambda row: row["id"])
    known = {row["id"] for row in controls}
    requested = set(args.control or [])
    unknown = requested - known
    if unknown:
        raise ValueError(f"Unknown control: {', '.join(sorted(unknown))}")
    if args.recordings is not None:
        _, extra, _ = load_index(args.recordings.resolve(), trusted, known)
        rows.extend(extra)
    diagnostic = network()
    private = any(row.consent == "local_only" for row in rows)
    prefix = ()
    if private:
        if diagnostic != "blocked":
            raise ValueError("local_only recordings require a blocked network and an enforced offline boundary.")
        prefix = offline_prefix()
        if prefix is None:
            raise ValueError("Cannot verify an enforced offline boundary for local_only recordings.")
    modules = omp_modules(SCRIPTS.parent)
    work = ReplayWork({name: trusted[SCRIPTS / name] for name in DRIVERS}, modules, prefix,
                      redact=private, clock=clock, recording_timeout_s=recording_timeout_s)

    with tempfile.TemporaryDirectory(prefix="av-l0-") as temp:
        base, candidate, changed = _compare(repo, Path(temp).resolve(), args.base, args.head)
        dirty = candidate.worktree and bool(git_bytes(repo, "status", "--porcelain", "--untracked-files=normal"))
        paths, affected = select(changed, controls)
        trial_scope = select_trials(_changes(base, candidate, changed))
        selected = requested or set(affected)
        chosen = [row for row in controls if row["id"] in selected]
        recordings = Recordings({cid: [row for row in rows if row.control == cid] for cid in selected}, index_sha)
        modules_before = snapshot_modules(modules) if chosen else None
        frozen = prepare(out, base, candidate, chosen, recordings, harness_version(modules))
        started_at = stamp()
        runs, timings = _run_replays(base, candidate, chosen, recordings, work)
        ended_at = stamp()
        verify_trusted(SCRIPTS, trusted, modules_before)
        series = finish(out, frozen, runs, started_at, ended_at)

    control_rows, not_checked = _control_rows(chosen, runs)
    not_checked.extend({"control": cid, "code": "not_requested", "detail": "Affected, but not selected by --control."}
                       for cid in affected if cid not in selected)
    if any(row["candidate"] == "FAIL" for row in control_rows):
        outcome = "FAIL"
    elif series["verdict"] == "INCOMPLETE" or any(run.replay["gaps"] for run in runs):
        outcome = "INCOMPLETE"
    else:
        outcome = "PASS"
    trial_paths = {
        (path, requirement["trial"])
        for requirement in trial_scope["requirements"] if requirement["trial"] != "l0"
        for path in requirement["paths"]
    }
    summary = {
        "kind": "l0", "schema_version": 1, "outcome": outcome,
        "base": _tree_row(base, False), "candidate": _tree_row(candidate, dirty),
        "mode": "requested" if requested else "changes", "paths": paths, "controls": control_rows,
        "modules": [{"module": module, "elapsed_s": round(elapsed, 3), "target_s": MODULE_TARGET_S,
                     "within_target": elapsed <= MODULE_TARGET_S} for module, elapsed in sorted(timings.items())],
        "skipped": [{"control": cid, "reason": "unaffected"} for cid in sorted(known - selected - set(affected))],
        "not_checked": not_checked,
        "model_trial": [{"path": path, "reason": trial} for path, trial in sorted(trial_paths)],
        "unknown_paths": trial_scope["unknown"],
        "rules_changed": rules_changed(changed), "network": diagnostic,
        "hardware": {"platform": platform.system(), "machine": platform.machine(), "cpu_count": os.cpu_count(),
                     "python": platform.python_version()},
        "elapsed_s": round(clock() - t0, 3), "model_calls": 0, "inference_cost": 0,
        "result": "result.json", "report": "report.html",
    }
    (out / "l0.json").write_bytes(encode(summary))
    _print(summary, out, runs)
    return 0 if outcome == "PASS" else 1


def main(
    argv: list[str] | None = None, *, clock: Callable[[], float] = time.monotonic,
    recording_timeout_s: float | None = RECORDING_TIMEOUT_S,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="list the trusted L0 controls")
    run = sub.add_parser("run", help="replay selected controls and write the result")
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--repo", type=Path, default=SCRIPTS.parent)
    run.add_argument("--base")
    run.add_argument("--head")
    run.add_argument("--control", nargs="+", action="extend", metavar="ID")
    run.add_argument("--recordings", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            return _run(args, clock, recording_timeout_s)
        controls, _, _ = load_index(SCRIPTS / "l0_recordings", {})
        fields = ("id", "module", "criterion", "does_not_prove", "known_gaps")
        print(encode({"kind": "l0_controls", "schema_version": 1,
                      "controls": [{key: row[key] for key in fields}
                                   for row in sorted(controls, key=lambda row: row["id"])]}).decode("utf-8"))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"L0: {_terminal(str(error))}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
