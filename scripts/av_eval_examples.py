#!/usr/bin/env python3
"""Generate synthetic offline inputs and the same result used by every consumer."""

import argparse
import hashlib
from copy import deepcopy
from pathlib import Path

from av_eval import report
from eval_budget import DIMENSIONS
from eval_contract import ARMS, digest, encode, freeze
from eval_experiment import audit, to_arm, validate_plan


def _time(seconds: int) -> str:
    return f"2026-01-02T00:00:{seconds:02d}Z"


def save(root: Path, name: str, data: object) -> dict:
    """Save canonical JSON once and return its evidence reference."""
    body = encode(data)
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(body)
    return {"root": "demo", "path": name, "sha256": hashlib.sha256(body).hexdigest()}


def _profile() -> dict:
    baseline = {
        "edition": "omp",
        "harness_version": "demo-1",
        "revision": "a" * 40,
        "uses_model": True,
        "plugins": {"inspector": {"version": "1", "sha256": digest("inspector")}},
        "test_version": "demo-1",
        "grader_version": "demo-1",
        "instructions_sha256": digest("instructions"),
        "config_sha256": digest("settings"),
        "roles": [
            {
                "role": "reviewer",
                "requested_model": "demo-a",
                "producer": "example",
                "operator": "offline",
                "billing_source": "subscription",
                "reasoning": "high",
            }
        ],
    }
    quality = {
        "work_unit": "review",
        "version": "1",
        "criterion_id": "detect",
        "start_event": "started_at",
        "end_event": "visible_at",
        "aggregation": "ratio",
        "p95_min_n": 20,
        "metrics": {
            "success_rate": {
                "direction": "higher",
                "unit": "fraction",
                "category": "quality",
            },
            "cost": {
                "direction": "lower",
                "unit": "USD",
                "basis": "tariff",
                "category": "cost",
                "aggregation": "sum",
            },
            "wait_s": {
                "direction": "lower",
                "unit": "s",
                "category": "time",
                "aggregation": "distribution",
            },
        },
    }
    return {
        "kind": "profile",
        "schema_version": 1,
        "approved": True,
        "profile_version": "1",
        "quality_baseline_id": "demo-only",
        "baseline": baseline,
        "metric_profiles": {"review": quality},
    }


def _plan(profile: dict, name: str, count: int) -> dict:
    candidate = deepcopy(profile["baseline"])
    candidate["roles"][0]["requested_model"] = "demo-b"
    source = {
        "quality_baseline_id": "demo-only",
        "edition": "omp",
        "metric_profile_id": "review",
    }
    return {
        "kind": "plan",
        "schema_version": 1,
        "series_id": name,
        "purpose": "omp_quality",
        "level": "L0",
        "goal": "Compare detection on synthetic evidence",
        "variable": {"kind": "model", "name": "reviewer"},
        "quality_baseline_id": "demo-only",
        "git_base_sha": "b" * 40,
        "candidate_id": "demo-b",
        "candidate_sha": candidate["revision"],
        "candidate": candidate,
        "split": "holdout",
        "metric_profile_id": "review",
        "cases": [
            {
                "case_id": "example",
                "case_version": "1",
                "scope": "required",
                "repetition_ids": [str(i + 1) for i in range(count)],
            }
        ],
        "rules": [
            {
                "metric": "success_rate",
                "scope": "required",
                "direction": "higher",
                "unit": "fraction",
                "max_regression": 0,
                "source": source,
            }
        ],
        "stop": {"max_attempts_per_repetition": 2, "time": None, "cost": None},
    }


def _trial(
    root: Path,
    plan: dict,
    material: dict,
    arm: str,
    rep: int,
    status: str,
    amount: int | None,
    start: int,
    end: int,
    previous: str | None = None,
    *,
    telemetry: dict | None = None,
) -> dict:
    name = plan["series_id"]
    aid = f"{name}/{arm}-{rep}" + ("-retry" if previous else "")
    observed = deepcopy(
        plan["candidate"] if arm == "candidate" else plan["profile"]["baseline"]
    )
    case = plan["cases"][0]
    for key in ("initial_sha", "tools", "input_sha256", "limits"):
        observed[key] = case[key]
    for role in observed["roles"]:
        role["actual_models"] = [
            {"model": role["requested_model"], "reasoning": role["reasoning"]}
        ]
    run = {
        "attempt_id": aid,
        "started_at": _time(start),
        "ended_at": _time(end),
        "amount": amount,
    }
    execution = save(root, aid + ".run.json", run)
    if name == "reused-evidence" and arm == "candidate" and rep == 2:
        original = f"{name}/candidate-1.run.json"
        execution = {
            "root": "demo",
            "path": original,
            "sha256": hashlib.sha256((root / original).read_bytes()).hexdigest(),
        }
    proof = {"input": material, "execution": execution}
    completed = status in ("success", "failure")
    if completed:
        if telemetry is not None:
            policy = plan["experiments"][arm]
            checked = audit(
                policy["profile"], policy["uses"], telemetry,
                run_id=f"synthetic-{aid}", attempt_id=aid,
            )
            proof["audit"] = save(root, aid + ".audit.json", checked)
        proof["output"] = save(
            root, aid + ".out.json", {"detected": status == "success"}
        )
        proof["judgment"] = save(
            root,
            aid + ".grade.json",
            {
                "attempt_id": aid,
                "output_sha256": proof["output"]["sha256"],
                "criterion_id": "detect",
                "grader_version": "demo-1",
                "outcome": status,
                "metrics": {},
            },
        )
    charges = []
    amounts = {"work": amount}
    if previous:
        amounts.update(setup=1, calibration=2, judging=3)
    for scope, value in amounts.items():
        if value is not None:
            charges.append(
                {
                    "charge_id": aid + ":" + scope,
                    "amount": value,
                    "unit": "USD",
                    "billing_source": "subscription",
                    "scope": scope,
                    "basis": "tariff",
                    "tariff_version": "example",
                    "evidence": "execution",
                }
            )
    version = (
        2 if name == "incompatible-version" and arm == "candidate" and rep == 2 else 1
    )
    attempt = {
        "kind": "attempt",
        "schema_version": version,
        "series_id": name,
        "plan_sha256": plan["plan_sha256"],
        "arm": arm,
        "case_id": case["case_id"],
        "case_version": case["case_version"],
        "repetition_id": str(rep),
        "attempt_id": aid,
        "retry_of": previous,
        "started_at": _time(start),
        "ended_at": _time(end),
        "visible_at": _time(end) if completed and name != "missing-time" else None,
        "queue_s": 1,
        "human_wait_s": 2,
        "human_active_s": 0,
        "observed": observed,
        "usage": {"input": 100, "output": 8, "cache_read": 50, "cache_write": 0},
        "charges": charges,
        "observations": {},
        "evidence": proof,
        "execution_status": "completed" if completed else status,
    }
    if "quality_baseline_id" in plan:
        attempt["quality_baseline_id"] = plan["quality_baseline_id"]
    return dict(
        adapter="native", consent="public", **save(root, aid + ".json", attempt)
    )


def budget_examples(root: Path, lock: dict) -> None:
    """Write synthetic pricing inputs for the models in the frozen plan."""
    baseline, candidate = lock["profile"]["baseline"], lock["candidate"]
    judge = {
        "grader_version": candidate["grader_version"],
        "roles": [
            {
                **candidate["roles"][0],
                "role": "judge",
                "requested_model": "demo/judge",
                "billing_source": "api",
            }
        ],
    }
    configs = {"baseline": baseline, "candidate": candidate, "judge": judge}
    for name, config in configs.items():
        save(root, name + ".json", config)

    start, end = "2000-01-01T00:00:00Z", "2100-01-01T00:00:00Z"
    entries = []
    for config in configs.values():
        for role in config["roles"]:
            entry = {
                "model": role["requested_model"],
                "operator": role["operator"],
                "billing_source": role["billing_source"],
                "input": 1,
                "output": 10,
                "cache_read": 1,
                "cache_write": 2,
                "billing": "api" if role["billing_source"] == "api" else "plan",
            }
            if entry["billing"] == "plan":
                entry["quota"] = {
                    "window": "demo window",
                    "points_per_usd": 10,
                    "source": "synthetic example",
                }
            entries.append(entry)
    save(
        root,
        "tariff.json",
        {
            "kind": "tariff",
            "schema_version": 1,
            "tariff_version": "example",
            "valid_from": start,
            "valid_to": end,
            "entries": entries,
        },
    )

    work = {
        "cap_usd": 5,
        "max_parallel_calls": 2,
        "context_tokens": 100_000,
        "output_tokens": 10_000,
        "tokens": 1_000_000,
        "turns": 50,
        "calls": 60,
        "timeout_s": 600,
        "grace_s": 30,
        "fallbacks": [],
        "auto_top_up": False,
    }
    limits = dict.fromkeys(DIMENSIONS, 100_000_000) | {"api_usd": 20, "plan_usd": 60}
    save(
        root,
        "budget.json",
        {
            "kind": "budget",
            "schema_version": 1,
            "parallel": 2,
            "arms": dict.fromkeys(ARMS, work),
            "judging": {
                "roles": judge["roles"],
                "per": "trial",
                "run": dict(work, cap_usd=1, max_parallel_calls=1, calls=10),
            },
            "limits": {"case": limits, "series": limits},
            "human_s": {"trial": 10, "judging": 5},
        },
    )
    save(
        root,
        "period.json",
        {
            "kind": "period",
            "schema_version": 1,
            "period_id": "demo",
            "starts_at": start,
            "ends_at": end,
            "limits": limits,
            "approved": True,
            "approval_ref": "synthetic example",
        },
    )


def _series(
    root: Path, name: str, catalog: dict, profile: dict, material: dict
) -> dict:
    count = {"percentiles": 20, "below-p95": 19, "single": 1}.get(name, 2)
    plan = _plan(profile, name, count)
    lock = freeze(catalog, profile, plan, "2026-01-01T00:00:00Z")
    if name == "improvement":
        save(root, "plan.json", plan)
        budget_examples(root, lock)
    sources = []
    series = {
        "series_id": name,
        "frozen_plan": save(root, name + "/lock.json", lock),
        "sources": sources,
        "git_base_sha": plan["git_base_sha"],
        "candidate_sha": plan["candidate_sha"],
        "started_at": _time(0),
        "ended_at": _time(max(10, count)),
    }
    if name == "stale-sha":
        series["candidate_sha"] = "0" * 40
    if name == "interrupted":
        series["stop_reason"] = "interrupted"
    for arm in ARMS:
        candidate = arm == "candidate"
        if name == "missing-baseline" and not candidate:
            continue
        for index in range(count + int(name == "extra-repetition" and candidate)):
            rep = index + 1
            start, end = (0, rep) if count > 2 else ((2, 8) if index else (0, 10))
            previous = None
            status = "success"
            price = 3
            if name == "improvement" and not candidate and index:
                status = "failure"
            elif name == "cheaper-regression":
                price = 2 if candidate else 4
                if candidate and index:
                    status = "failure"
            elif name == "interrupted" and candidate and index:
                status = "timeout"
            elif name == "retry" and candidate:
                if rep == 1:
                    sources.append(
                        _trial(root, lock, material, arm, rep, "error", 2, 0, 2)
                    )
                    previous = "retry/candidate-1"
                    start = 3
                else:
                    status, price = "failure", 1
            elif name == "no-successes" and candidate:
                status = "failure"
            elif name == "missing-tariff" or name == "partial-cost" and index:
                price = None
            elif name == "zero-baseline":
                price = int(candidate)
            sources.append(
                _trial(
                    root, lock, material, arm, rep, status, price, start, end, previous
                )
            )
    if name == "retry":
        sources.append(sources[-1])
    return series


def example_experiments() -> dict[str, dict]:
    """Build the synthetic experiment profiles without writing any files."""

    claude = {
        "provider": "anthropic",
        "hosts": ["api.anthropic.com"],
        "operator": "anthropic",
        "variant": "standard",
        "billing_source": "subscription",
        "retention": "unknown",
        "data_scope": "approved_cases",
    }
    codex = dict(claude, provider="openai-codex", hosts=["chatgpt.com"], operator="openai")
    opus = {
        "model": "anthropic/claude-opus-5-6", "producer": "anthropic",
        "route": "claude", "reasoning": "high",
    }
    sol = dict(opus, model="openai-codex/gpt-6.2-sol", producer="openai", route="codex")
    experiment = {
        "kind": "experiment",
        "schema_version": 1,
        "experiment_id": "synthetic-omp",
        "edition": "omp",
        "harness_version": "demo-1",
        "session": "default",
        "launch": {"planning": "plan", "continue": "default"},
        "roles": {
            "default": opus,
            "plan": dict(opus, reasoning="max"),
            "advisor": dict(sol, model="openai-codex/gpt-6.3-astra"),
            "executor": sol,
        },
        "agents": {},
        "frozen_predecessors": {"baseline": "b" * 40},
        "tools": {"read": True},
        "routes": {"claude": claude, "codex": codex},
    }
    candidate = experiment | {
        "roles": experiment["roles"] | {
            "plan": dict(opus, model="google-ai-ultra/gemini-4-neon", producer="google", route="google"),
        },
        "routes": experiment["routes"] | {
            "google": dict(
                claude, provider="google-ai-ultra", operator="google",
                hosts=["generativelanguage.googleapis.com"], data_scope="public_only",
            ),
        },
    }
    same_producer = experiment | {"roles": experiment["roles"] | {"plan": sol}}
    no_consent = experiment | {
        "roles": experiment["roles"] | {
            "plan": dict(opus, model="kimi-code/k3.1-pro", producer="moonshot", route="kimi"),
        },
        "routes": experiment["routes"] | {
            "kimi": dict(
                claude, provider="kimi-code", operator="moonshot",
                hosts=["api.kimi.com"], data_scope="public_only",
            ),
        },
    }

    return {
        "experiment.json": experiment,
        "experiment-candidate.json": candidate,
        "experiment-sol-astra.json": same_producer,
        "experiment-kimi-no-consent.json": no_consent,
    }


def example_telemetry(profile: dict, uses: list[str]) -> dict:
    """Build synthetic telemetry for the session role followed by any subagents."""

    evidence: dict[str, list[dict]] = {"processes": [], "requests": [], "responses": []}
    for index, name in enumerate(uses):
        identity = str(index)
        setting = profile["roles"][name]
        route = profile["routes"][setting["route"]]
        evidence["processes"].append({
            "process_id": identity, "parent_id": "0" if index else None,
            "agent": name if index else None, "resumed": False,
        })
        evidence["requests"].append({"request_id": identity, "process_id": identity})
        evidence["responses"].append({
            "request_id": identity, "model": setting["model"], "reasoning": setting["reasoning"],
            "host": route["hosts"][0], "operator": route["operator"], "variant": route["variant"],
            "billing_source": route["billing_source"], "fallback": False,
        })

    return evidence


def _calibration_example(root: Path, catalog: dict, experiment: dict) -> None:
    material = save(root, "calibration/input.json", {"fixture": "synthetic calibration defect"})
    case = dict(
        catalog["cases"][0], case_id="calibration-example",
        family_id="demo-calibration", input_sha256=material["sha256"],
    )
    catalog = catalog | {
        "families": [{"family_id": case["family_id"], "split": "calibration"}],
        "cases": [case],
    }
    profile = _profile()
    plan = _plan(profile, "calibration", 2)
    plan["cases"][0]["case_id"] = case["case_id"]
    uses = ["default", "executor"]
    plan.update(
        purpose="single_arm", split="calibration", goal="Measure detection on synthetic evidence",
        experiments={"candidate": {"profile": experiment, "uses": uses}},
        candidate=to_arm(
            experiment, uses, **{
                key: plan["candidate"][key]
                for key in ("revision", "plugins", "instructions_sha256", "test_version", "grader_version")
            },
        ),
    )
    for key in ("quality_baseline_id", "variable", "rules"):
        del plan[key]
    del profile["quality_baseline_id"]
    profile.update(approved=False, baseline=None)
    lock = freeze(catalog, profile, plan, "2026-01-01T00:00:00Z")
    validate_plan(lock)

    save(root, "calibration-catalog.json", catalog)
    save(root, "calibration-profile.json", profile)
    save(root, "calibration-plan.json", plan)
    telemetry = example_telemetry(experiment, uses)
    save(root, "experiment-telemetry.json", telemetry)
    series = {
        "series_id": plan["series_id"],
        "frozen_plan": save(root, "calibration/lock.json", lock),
        "sources": [
            _trial(root, lock, material, "candidate", 1, "success", 3, 0, 4, telemetry=telemetry),
            _trial(root, lock, material, "candidate", 2, "failure", 3, 5, 10, telemetry=telemetry),
        ],
        "git_base_sha": plan["git_base_sha"],
        "candidate_sha": plan["candidate_sha"],
        "started_at": _time(0),
        "ended_at": _time(10),
    }
    save(root, "calibration-bundle.json", {
        "kind": "bundle", "schema_version": 1, "synthetic": True, "series": [series],
    })


def generate(root: Path) -> None:
    material = save(root, "input.json", {"fixture": "synthetic defect"})
    catalog = {
        "kind": "catalog",
        "schema_version": 1,
        "catalog_version": "1",
        "families": [{"family_id": "demo", "split": "holdout"}],
        "cases": [
            {
                "case_id": "example",
                "case_version": "1",
                "family_id": "demo",
                "family_version": "1",
                "task_id": "review",
                "task_version": "1",
                "source_id": "demo",
                "consent": "public",
                "initial_sha": "c" * 40,
                "input_sha256": material["sha256"],
                "tools": ["read"],
                "limits": {"seconds": 30},
                "expected": "Detect the synthetic defect",
                "does_not_prove": "Real release quality",
            }
        ],
    }
    profile = _profile()
    save(root, "catalog.json", catalog)
    save(root, "profile.json", profile)
    names = [
        "improvement",
        "cheaper-regression",
        "missing-baseline",
        "stale-sha",
        "interrupted",
        "incompatible-version",
        "retry",
        "no-successes",
        "missing-tariff",
        "partial-cost",
        "missing-time",
        "zero-baseline",
        "reused-evidence",
        "extra-repetition",
        "single",
        "percentiles",
        "below-p95",
    ]
    bundle = {
        "kind": "bundle",
        "schema_version": 1,
        "synthetic": True,
        "series": [_series(root, name, catalog, profile, material) for name in names],
    }
    save(root, "bundle.json", bundle)
    report(root / "bundle.json", root / "profile.json", {"demo": root}, root / "report")

    experiments = example_experiments()
    for name, experiment in experiments.items():
        save(root, name, experiment)
    _calibration_example(root, catalog, experiments["experiment.json"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    try:
        generate(parser.parse_args().out)
    except OSError as error:
        parser.error(error.strerror)
