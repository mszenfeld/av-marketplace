#!/usr/bin/env python3
"""Generate synthetic offline examples of the evaluation report's four answers."""

import argparse
import errno
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

import eval_experiment
import eval_select
from av_eval import report
from av_eval_examples import budget_examples, example_telemetry, save
from eval_budget import build_quote, coverage, forecast, zero
from eval_contract import ARMS, Invalid, digest, freeze, loads
from eval_result import build_result


START = datetime(2026, 1, 5, tzinfo=UTC)
CANDIDATE_SHA = "a" * 40
CASE_NAMES = ("case-1", "case-2")
ROOT_NAME = "demo"
EXPERIMENT_USES = ("default", "plan", "executor")


@dataclass(frozen=True)
class Trial:
    outcome: str
    usd: Decimal | int | None
    end_s: int
    visible: bool = True


Repetition = tuple[Trial, ...]


def runs(outcomes: str, usd: Decimal | int | None, seconds: int, *, visible: bool = True) -> tuple[Repetition, ...]:
    return tuple((Trial(outcome, usd, seconds, visible),) for outcome in outcomes)


@dataclass(frozen=True)
class Series:
    baseline: tuple[Repetition, ...]
    candidate: tuple[Repetition, ...]
    work: str = "review"
    cases: tuple[str, ...] = CASE_NAMES
    repetitions: int = 2
    candidate_case_version: str = "1"
    reported_fail_case: str | None = None
    stop: str | None = None
    candidate_model: str = "demo-b"
    comparison: Literal["model", "role", "configuration"] = "model"
    experiments: tuple[dict, dict] | None = None
    important_hits: tuple[int, int] | None = None


BASELINE = runs("++++", 4, 600)
IMPROVEMENT = Series(runs("+---", 4, 600), runs("++++", 3, 480))
CHEAPER_WORSE = Series(BASELINE, runs("++--", 2, 600))
CLAUDE_CONTROL = Series(BASELINE, runs("++++", 3, 480))
PACKAGE = {
    "pr-61": Series(BASELINE, BASELINE, work="decision"),
    "pr-62": CHEAPER_WORSE,
    "pr-63": Series(BASELINE, BASELINE, work="scenario"),
}
EXAMPLES = {
    "improvement": IMPROVEMENT,
    "within-noise": Series(runs("++++++--", 4, 600), runs("+++++++-", Decimal("4.1"), 610),
                           cases=(*CASE_NAMES, "case-3", "case-4")),
    "cheaper-worse": CHEAPER_WORSE,
    "incomplete": Series(BASELINE, runs("+t", 3, 480), stop="interrupted"),
    "claude-only-pass": replace(IMPROVEMENT, baseline=()),
    "package-one-blocker": PACKAGE,
    "cheaper-slower": Series(BASELINE, runs("++++", 2, 900)),
    "qa-correct-fail": Series(runs("++++", 2, 300), runs("++++", Decimal("1.2"), 200),
                              work="scenario", cases=("login-works", "broken-checkout"),
                              reported_fail_case="broken-checkout"),
    "delivery-no-success": Series(runs("++", 10, 3600), runs("--", 7, 3000), work="card", cases=CASE_NAMES[:1]),
    "different-scope": Series(BASELINE, runs("++++", 2, 300), candidate_case_version="2"),
    "no-measurement": Series(BASELINE, runs("++++", None, 480, visible=False)),
    "more-timeouts": Series(runs("++", 4, 600), ((Trial("t", 1, 60), Trial("+", 2, 300)), *runs("+", 3, 300)),
                            cases=CASE_NAMES[:1]),
    "history": IMPROVEMENT,
}


def _time(date: datetime, seconds: int = 0) -> str:
    return (date + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def _cost_metric(work: str) -> str:
    return eval_select.WORK_KINDS.get(work, "cost_per_unit")


def _metrics(spec: Series) -> dict:
    metrics = {
        "success_rate": {"direction": "higher", "unit": "fraction", "category": "quality"},
        _cost_metric(spec.work): {"direction": "lower", "unit": "USD", "category": "cost", "basis": "tariff"},
        "wait_s": {"direction": "lower", "unit": "s", "category": "time", "aggregation": "distribution"},
    }
    if spec.important_hits is not None:
        metrics["important_hits"] = {
            "direction": "higher", "unit": "count", "category": "quality", "aggregation": "distribution",
        }
    if spec.reported_fail_case:
        metrics["reported_fail"] = {"direction": "neutral", "unit": "count", "category": "quality", "aggregation": "sum"}
    return {
        "work_unit": spec.work,
        "version": "1",
        "criterion_id": "correct-result",
        "start_event": "started_at",
        "end_event": "visible_at",
        "aggregation": "ratio",
        "p95_min_n": 20,
        "metrics": metrics,
    }


def _experiment_arm(experiment: dict) -> dict:
    return eval_experiment.to_arm(
        experiment, list(EXPERIMENT_USES), revision=CANDIDATE_SHA, plugins={},
        instructions_sha256=digest("synthetic instructions"), test_version="demo-1", grader_version="demo-1",
    )


def example_profile(
    *series: Series, edition: str = "omp", baseline_id: str = "example-omp",
    baseline_model: str = "demo-a", role: str = "reviewer", experiment: dict | None = None,
) -> dict:
    """Build an approved baseline and the metric profiles for the synthetic series."""

    baseline = _experiment_arm(experiment) if experiment is not None else {
        "edition": edition,
        "harness_version": "demo-1",
        "revision": CANDIDATE_SHA,
        "uses_model": True,
        "plugins": {},
        "test_version": "demo-1",
        "grader_version": "demo-1",
        "instructions_sha256": digest("synthetic instructions"),
        "config_sha256": digest("synthetic settings"),
        "roles": [{
            "role": role,
            "requested_model": baseline_model,
            "producer": "example",
            "operator": "offline",
            "billing_source": "subscription",
            "reasoning": "high",
        }],
    }
    return {
        "kind": "profile",
        "schema_version": 1,
        "approved": True,
        "profile_version": "1",
        "quality_baseline_id": baseline_id,
        "baseline": baseline,
        "metric_profiles": {spec.work: _metrics(spec) for spec in series},
    }


def _catalog(root: Path, sid: str, spec: Series) -> tuple[dict, dict]:
    cases, materials = [], {}
    for case in spec.cases:
        for version in dict.fromkeys(("1", spec.candidate_case_version)):
            fixture = {"work": spec.work, "case": case, "version": version}
            if spec.reported_fail_case:
                fixture["expected_verdict"] = "FAIL" if case == spec.reported_fail_case else "PASS"
            material = save(root, f"{sid}/inputs/{case}-{version}.json", fixture)
            materials[case, version] = material
            cases.append({
                "case_id": case,
                "case_version": version,
                "family_id": "example",
                "family_version": "1",
                "task_id": spec.work,
                "task_version": "1",
                "source_id": "synthetic",
                "consent": "public",
                "initial_sha": "c" * 40,
                "input_sha256": material["sha256"],
                "tools": ["read"],
                "limits": {"seconds": 7200},
                "expected": "Return the correct result on the synthetic input",
                "does_not_prove": "Real release quality",
            })
    return {
        "kind": "catalog",
        "schema_version": 1,
        "catalog_version": "1",
        "families": [{"family_id": "example", "split": "holdout"}],
        "cases": cases,
    }, materials


def _plan(profile: dict, sid: str, spec: Series) -> dict:
    baseline = profile["baseline"]
    edition = baseline["edition"]
    if spec.experiments is None:
        if spec.comparison != "model":
            raise Invalid("missing_experiment", "plan.experiments")
        roles = baseline["roles"]
        variable = {"kind": "model", "name": roles[0]["role"]}
        candidate = dict(baseline, roles=[
            dict(role, requested_model=spec.candidate_model) if index == 0 else role
            for index, role in enumerate(roles)
        ])
    else:
        candidate = _experiment_arm(spec.experiments[1])
        if spec.comparison == "role":
            variable = {"kind": "role", "name": eval_experiment.single_change(*spec.experiments)["name"]}
        else:
            variable = {"kind": "configuration", "name": "roles"}

    baseline_id = profile["quality_baseline_id"]
    source = {"quality_baseline_id": baseline_id, "edition": edition, "metric_profile_id": spec.work}
    metrics = profile["metric_profiles"][spec.work]["metrics"]
    thresholds: dict[str, Decimal | int] = {"success_rate": Decimal("0.25")}
    if spec.important_hits is not None:
        thresholds["important_hits"] = 0
    thresholds.update({_cost_metric(spec.work): Decimal("0.5"), "wait_s": 60})
    plan = {
        "kind": "plan",
        "schema_version": 1,
        "series_id": sid,
        "purpose": "claude_control" if edition == "claude" else "omp_quality",
        "level": "L2",
        "goal": "Compare model performance on synthetic evidence",
        "variable": variable,
        "quality_baseline_id": baseline_id,
        "git_base_sha": "b" * 40,
        "candidate_id": spec.candidate_model,
        "candidate_sha": CANDIDATE_SHA,
        "candidate": candidate,
        "split": "holdout",
        "metric_profile_id": spec.work,
        "cases": [{"case_id": case, "case_version": "1", "scope": "required",
                   "repetition_ids": [str(rep) for rep in range(1, spec.repetitions + 1)]}
                  for case in spec.cases],
        "rules": [{
            "metric": metric,
            "scope": "required" if metric in ("success_rate", "important_hits") else "informational",
            "direction": metrics[metric]["direction"],
            "unit": metrics[metric]["unit"],
            "max_regression": threshold,
            "source": source,
        } for metric, threshold in thresholds.items()],
        "stop": {"max_attempts_per_repetition": 2, "cost": None, "time": None},
    }
    if spec.experiments is not None:
        plan["experiments"] = {
            arm: {"profile": experiment, "uses": list(EXPERIMENT_USES)}
            for arm, experiment in zip(ARMS, spec.experiments, strict=True)
        }

    return plan


def _charge(aid: str, scope: str, usd: Decimal | int, billing: str, proof: str) -> dict:
    return {
        "charge_id": f"{aid}:{scope}", "scope": scope, "amount": usd,
        "billing_source": billing, "basis": "tariff", "tariff_version": "example",
        "unit": "USD", "evidence": proof,
    }


def _attempt(
    root: Path, lock: dict, spec: Series, case: dict, material: dict, arm: str, rep: str,
    trial: Trial, date: datetime, start_s: int, previous: str | None, *, priced: bool,
) -> dict:
    sid = lock["series_id"]
    case_id = case["case_id"]
    aid = f"{sid}/attempts/{arm}-{case_id}-{rep}" + ("-retry" if previous else "")
    start, end = _time(date, start_s), _time(date, trial.end_s)
    config = lock["profile"]["baseline"] if arm == "baseline" else lock["candidate"]
    observed = dict(
        config,
        roles=[
            dict(role, actual_models=[{"model": role["requested_model"], "reasoning": role["reasoning"]}])
            for role in config["roles"]
        ],
        **{key: case[key] for key in ("initial_sha", "input_sha256", "tools", "limits")},
    )
    completed = trial.outcome != "t"
    execution = save(root, aid + ".run.json", {"attempt_id": aid, "started_at": start, "ended_at": end})
    proof, observations = {"input": material, "execution": execution}, {}
    charges = []
    if trial.usd is not None:
        charges.append(_charge(aid, "work", trial.usd, config["roles"][0]["billing_source"], "execution"))
    if completed:
        outcome = "success" if trial.outcome == "+" else "failure"
        output = {"attempt_id": aid, "result": "correct" if outcome == "success" else "incorrect"}
        if spec.reported_fail_case:
            failed = case_id == spec.reported_fail_case
            output["reported_verdict"] = "FAIL" if failed else "PASS"
            observations["reported_fail"] = int(failed)
        if spec.important_hits is not None:
            observations["important_hits"] = spec.important_hits[ARMS.index(arm)]
        if experiments := lock.get("experiments"):
            policy = experiments[arm]
            telemetry = example_telemetry(policy["profile"], policy["uses"])
            proof["audit"] = save(root, aid + ".audit.json", eval_experiment.audit(
                policy["profile"], policy["uses"], telemetry, run_id="synthetic-" + aid, attempt_id=aid,
            ))
        proof["output"] = save(root, aid + ".out.json", output)
        proof["judgment"] = save(root, aid + ".grade.json", {
            "attempt_id": aid,
            "output_sha256": proof["output"]["sha256"],
            "grader_version": observed["grader_version"],
            "criterion_id": lock["metric_profile"]["criterion_id"],
            "outcome": outcome,
            "metrics": observations,
        })
        if priced:
            charges.append(_charge(aid, "judging", Decimal("0.1"), "api", "judgment"))
    return {
        "kind": "attempt", "schema_version": 1,
        "series_id": sid, "plan_sha256": lock["plan_sha256"],
        "quality_baseline_id": lock["quality_baseline_id"], "arm": arm,
        "case_id": case_id, "case_version": case["case_version"], "repetition_id": rep,
        "attempt_id": aid, "retry_of": previous,
        "started_at": start, "ended_at": end,
        "visible_at": end if completed and trial.visible else None,
        "queue_s": 0, "human_wait_s": 0, "human_active_s": 0,
        "observed": observed, "usage": {"input": 100, "output": 20, "cache_read": 0, "cache_write": 0},
        "charges": charges, "observations": observations, "evidence": proof,
        "execution_status": "completed" if completed else "timeout",
    }


def _estimate(root: Path, lock: dict, attempts: list[dict]) -> None:
    budget_examples(root, lock)
    budget = loads((root / "budget.json").read_bytes())
    tariff = loads((root / "tariff.json").read_bytes())
    quote = build_quote(lock, budget, tariff, _time(START))
    by_cell = defaultdict(list)
    for attempt in attempts:
        by_cell[attempt["arm"], attempt["case_id"], attempt["case_version"], attempt["repetition_id"]].append(attempt)

    records = []
    for trial in quote["trials"]:
        rep, = trial["repetition_ids"]
        judging = trial["stage"] == "judging"
        for attempt in by_cell.get((trial["arm"], trial["case_id"], trial["case_version"], rep), ()):
            completed = attempt["execution_status"] == "completed"
            if judging and "judgment" not in attempt["evidence"]:
                continue
            scope = "judging" if judging else "work"
            charged = dict(zero(), attempts=1)
            for charge in attempt["charges"]:
                if charge["scope"] == scope:
                    billing = "api_usd" if charge["billing_source"] == "api" else "plan_usd"
                    charged[billing] += charge["amount"]
            records.append({
                "series_id": lock["series_id"], "trial_id": trial["trial_id"],
                "state": "completed" if completed else "failed", "evidence_ok": completed,
                "charged": charged,
            })

    snapshot = coverage(quote, records)
    done = {trial_id for trial_id, state in snapshot["states"].items() if state == "completed"}
    save(root, "estimate.json", {
        "kind": "estimate", "schema_version": 1,
        "quote": quote, "coverage": snapshot, "forecast": forecast(quote, done, []),
    })


def example_series(
    root: Path, sid: str, spec: Series, profile: dict, date: datetime, *, priced: bool = False,
) -> dict:
    """Write the frozen plan and native trial evidence for one synthetic series."""

    catalog, materials = _catalog(root, sid, spec)
    plan = _plan(profile, sid, spec)
    lock = freeze(catalog, profile, plan, _time(date - timedelta(days=1)))
    save(root, f"{sid}/catalog.json", catalog)
    save(root, f"{sid}/plan.json", plan)
    ref = save(root, f"{sid}/lock.json", lock)
    cases = {(case["case_id"], case["case_version"]): case for case in catalog["cases"]}
    pairs = [(case, rep) for case in plan["cases"] for rep in case["repetition_ids"]]
    sources, attempts = [], []
    ended_s = 0
    for arm, repetitions in zip(ARMS, (spec.baseline, spec.candidate), strict=True):
        version = "1" if arm == "baseline" else spec.candidate_case_version
        for (case, rep), trials in zip(pairs, repetitions):
            key = case["case_id"], version
            previous, start_s = None, 0
            for trial in trials:
                record = _attempt(root, lock, spec, cases[key], materials[key], arm, rep,
                                  trial, date, start_s, previous, priced=priced)
                previous, start_s = record["attempt_id"], trial.end_s
                source = save(root, previous + ".json", record)
                sources.append(dict(source, adapter="native", consent="public"))
                if priced:
                    attempts.append(record)
                ended_s = max(ended_s, trial.end_s)
    if priced:
        _estimate(root, lock, attempts)
    return {
        "series_id": sid, "frozen_plan": ref, "sources": sources,
        "git_base_sha": lock["git_base_sha"], "candidate_sha": lock["candidate_sha"],
        "started_at": _time(date), "ended_at": _time(date, ended_s), "stop_reason": spec.stop,
    }


def _scope(root: Path) -> Path:
    pulls = [
        {"number": number, "title": title, "candidate_sha": CANDIDATE_SHA, "series": [f"pr-{number}"]}
        for number, title in ((61, "Decision prompt"), (62, "Shorter review prompt"), (63, "QA workflow"))
    ]
    pulls.append({"number": 64, "title": "Document the <script> tag", "candidate_sha": CANDIDATE_SHA,
                  "series": [], "exempt": "Documentation only"})
    save(root, "scope.json", {
        "kind": "scope", "schema_version": 1, "package": {"name": "AV Harness", "version": "1.0.0"},
        "started_at": _time(START), "reported_at": _time(START, 3600), "pull_requests": pulls,
        "requirements": [{"name": "CI", "state": "met", "detail": "All checks passed"}],
    })
    return root / "scope.json"


def example_bundle(series: list[dict]) -> dict:
    """Collect generated series into a synthetic bundle."""
    return {"kind": "bundle", "schema_version": 1, "synthetic": True, "series": series}


def _history(directory: Path, profile: dict) -> Path:
    examples = (
        ("same-baseline", replace(IMPROVEMENT, candidate=runs("+++-", 3, 480)), profile),
        ("different-baseline", replace(IMPROVEMENT, baseline=runs("++--", 4, 600)),
         example_profile(IMPROVEMENT, baseline_id="older-omp", baseline_model="demo-older")),
        ("other-cases", replace(IMPROVEMENT, cases=("case-1", "case-3")), profile),
    )
    for offset, (sid, spec, past_profile) in enumerate(examples, 1):
        root = directory / sid
        series = example_series(root, sid, spec, past_profile, START - timedelta(days=4 - offset))
        bundle = example_bundle([series])
        save(root, "profile.json", past_profile)
        save(root, "bundle.json", bundle)
        save(root, "result.json", build_result(bundle, {ROOT_NAME: root}, past_profile))
    return directory


def generate(root: Path) -> None:
    """Write each example into a new directory without replacing existing inputs."""
    for name in EXAMPLES:
        destination = root / name
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(errno.EEXIST, "Example output already exists", destination)
    root.mkdir(parents=True, exist_ok=True)
    for name, example in EXAMPLES.items():
        destination = root / name
        destination.mkdir()
        specs = example if isinstance(example, dict) else {name: example}
        profile = example_profile(*specs.values())
        save(destination, "profile.json", profile)
        priced = name == "incomplete"
        series = [example_series(destination, sid, spec, profile, START, priced=priced) for sid, spec in specs.items()]
        control_path = None
        if name == "claude-only-pass":
            control = example_profile(CLAUDE_CONTROL, edition="claude", baseline_id="example-claude")
            control_path = destination / "control-profile.json"
            save(destination, control_path.name, control)
            series.append(example_series(destination, "claude-control", CLAUDE_CONTROL, control, START))
        save(destination, "bundle.json", example_bundle(series))
        report(
            destination / "bundle.json", destination / "profile.json", {ROOT_NAME: destination}, destination / "report",
            control_profile_path=control_path,
            scope_path=_scope(destination) if name == "package-one-blocker" else None,
            estimate_paths=(destination / "estimate.json",) if priced else (),
            history_dir=_history(destination / "previous", profile) if name == "history" else None,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    try:
        generate(parser.parse_args().out)
    except (OSError, Invalid) as error:
        parser.error(str(error))
