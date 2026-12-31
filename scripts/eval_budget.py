"""Offline evaluation pricing, coverage and waiting-time forecasts."""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
from heapq import heappop, heappush
from itertools import product
from pathlib import Path
from statistics import median

from eval_adapters import read_source
from eval_contract import (
    Invalid,
    arms,
    digest,
    document,
    fields,
    items,
    normalize_arm,
    number,
    positive,
    require,
    strings,
    text,
    timestamp,
    validate_bundle,
    validate_frozen,
)
from eval_evidence import reconcile
from eval_experiment import experiment_sha256, validate_plan
from eval_metrics import cost_totals, duration
from eval_result import distinct_rows

DIMENSIONS = ("api_usd", "plan_usd", "tokens", "turns", "calls", "attempts", "seconds")
_STAGES = ("baseline", "candidate", "calibration", "judging")
_SCOPES = ("series", "case")
_ROUTE_FIELDS = ("model", "operator", "billing_source")
_RATES = ("input", "output", "cache_read", "cache_write")
_REQUEST_COUNTS = ("max_parallel_calls", "context_tokens", "output_tokens")
_RUN_COUNTS = (*_REQUEST_COUNTS, "tokens", "turns", "calls")
_RUN_NUMBERS = ("cap_usd", "timeout_s", "grace_s")
_RUN_FIELDS = (*_RUN_COUNTS, *_RUN_NUMBERS, "fallbacks", "auto_top_up")


def zero() -> dict:
    """Return a fresh zero budget vector."""
    return dict.fromkeys(DIMENSIONS, 0)


def add(left: dict, right: dict, times: int = 1) -> dict:
    """Add a multiple of one budget vector to another."""
    return {name: left[name] + times * right[name] for name in DIMENSIONS}


def _accumulate(total: dict, vector: dict) -> None:
    for name in DIMENSIONS:
        total[name] += vector[name]


def _tariff_entries(tariff: dict) -> dict:
    document(tariff, "tariff")
    fields(
        tariff,
        "tariff",
        "kind schema_version tariff_version valid_from valid_to entries",
    )
    text(tariff["tariff_version"], "tariff.tariff_version")
    entries = {}
    path = "tariff.entries"
    for entry in items(tariff["entries"], path, empty=True):
        names = " ".join(_ROUTE_FIELDS)
        fields(entry, path, f"{names} billing {' '.join(_RATES)}", "quota")
        strings(entry, path, names)
        key = entry["model"], entry["operator"], entry["billing_source"]
        if key in entries:
            raise Invalid("duplicate_id", path)
        require(entry["billing"] in ("api", "plan"), path + ".billing")
        rates = {name: number(entry[name], f"{path}.{name}") for name in _RATES}
        if "quota" in entry:
            quota_path = path + ".quota"
            quota = entry["quota"]
            fields(quota, quota_path, "window points_per_usd source")
            strings(quota, quota_path, "window source")
            number(quota["points_per_usd"], quota_path + ".points_per_usd")
        entries[key] = entry | rates
    return entries


def _validate_run(run: dict, path: str, *, uses_model: bool) -> None:
    fields(run, path, " ".join(_RUN_FIELDS))
    for name in _RUN_COUNTS:
        value = run[name]
        if value is not None:
            minimum = 1 if uses_model and name in _REQUEST_COUNTS else 0
            require(type(value) is int and value >= minimum, f"{path}.{name}")
    for name in _RUN_NUMBERS:
        if run[name] is not None:
            number(run[name], f"{path}.{name}")
    if run["fallbacks"] is not None:
        items(run["fallbacks"], path + ".fallbacks", empty=True)
    require(
        run["auto_top_up"] is None or type(run["auto_top_up"]) is bool,
        path + ".auto_top_up",
    )


def _budget_limits(budget: dict, arm_configs: dict) -> dict:
    document(budget, "budget")
    fields(budget, "budget", "kind schema_version parallel arms judging limits human_s")
    positive(budget["parallel"], "budget.parallel")
    arm_limits = budget["arms"]
    fields(arm_limits, "budget.arms", " ".join(arm_configs))
    for arm, config in arm_configs.items():
        _validate_run(
            arm_limits[arm], f"budget.arms.{arm}", uses_model=config["uses_model"]
        )
    judging = budget["judging"]
    if judging is not None:
        fields(judging, "budget.judging", "roles per run")
        require(judging["per"] in ("trial", "case"), "budget.judging.per")
        items(judging["roles"], "budget.judging.roles")
        candidate = arm_configs["candidate"]
        normalize_arm(
            dict(candidate, roles=judging["roles"], uses_model=True),
            "budget.judging",
            candidate["edition"],
        )
        _validate_run(judging["run"], "budget.judging.run", uses_model=True)
    human = budget["human_s"]
    fields(human, "budget.human_s", "trial judging")
    for name in human:
        number(human[name], f"budget.human_s.{name}")
    limits = budget["limits"]
    fields(limits, "budget.limits", " ".join(_SCOPES))
    result = {}
    for scope in _SCOPES:
        path = f"budget.limits.{scope}"
        vector = limits[scope]
        fields(vector, path, "", " ".join(DIMENSIONS))
        result[scope] = {
            name: (
                None
                if vector.get(name) is None
                else number(vector[name], f"{path}.{name}")
            )
            for name in DIMENSIONS
        }
    return result


def _route(role: dict) -> tuple[str, str, str]:
    # Model selectors are opaque; older frozen plans contain unqualified names.
    return role["requested_model"], role["operator"], role["billing_source"]


def ceiling(
    roles: list[dict], run: dict, entries: dict
) -> tuple[dict | None, list[dict]]:
    """Bound one run using tariff entries indexed by (model, operator, billing source)."""
    refuse = [
        {"code": "unbounded", "field": name}
        for name in _RUN_FIELDS
        if name != "cap_usd" and run[name] is None
    ]
    priced = []
    for role in roles:
        entry = entries.get(_route(role))
        if entry is None:
            refuse.append({"code": "missing_tariff", "field": role["requested_model"]})
        else:
            priced.append(entry)
    unknown = bool(refuse)
    if run["fallbacks"]:
        refuse.append({"code": "auto_switch", "field": "fallbacks"})
    if run["auto_top_up"] is not False:
        refuse.append({"code": "auto_switch", "field": "auto_top_up"})
    if unknown:
        return None, refuse

    parallel = run["max_parallel_calls"]
    context, output = run["context_tokens"], run["output_tokens"]
    per_call = max(
        (
            (
                context
                * max(
                    number(entry[key], key)
                    for key in ("input", "cache_read", "cache_write")
                )
                + output * number(entry["output"], "output")
            )
            / 1_000_000
            for entry in priced
        ),
        default=0,
    )
    calls = run["calls"] + parallel
    usd = calls * per_call
    if run["cap_usd"] is not None and usd:
        usd = min(usd, number(run["cap_usd"], "cap_usd") + parallel * per_call)
    billings = {entry["billing"] for entry in priced}
    return {
        "api_usd": usd if "api" in billings else 0,
        "plan_usd": usd if "plan" in billings else 0,
        "tokens": run["tokens"] + parallel * (context + output),
        "turns": run["turns"] + parallel,
        "calls": calls,
        "attempts": 1,
        "seconds": number(run["timeout_s"], "timeout_s")
        + number(run["grace_s"], "grace_s"),
    }, refuse


def _trials(
    frozen: dict, executions: dict, judging: dict | None
) -> tuple[list[dict], int]:
    work, judges = [], []
    active_arms = arms(frozen)
    grading_input = {
        "metric_profile": frozen["metric_profile"],
        "grader_version": frozen["candidate"]["grader_version"],
    }
    if frozen["purpose"] == "single_arm":
        grading_input["purpose"] = "single_arm"
    else:
        grading_input["quality_baseline_id"] = frozen["quality_baseline_id"]
    if "execution" in frozen:
        grading_input["execution"] = frozen["execution"]
    grading = digest(grading_input)
    for group in ("calibration", "cases"):
        for case in frozen.get(group, ()):
            case_input = {
                k: v for k, v in case.items() if k not in ("scope", "repetition_ids")
            }
            case_work = []
            for rep in case["repetition_ids"]:
                for arm in active_arms:
                    execution = executions[arm]
                    trial_id = digest(
                        {
                            "stage": "work",
                            "config_sha256": execution["config_sha256"],
                            "case": case_input,
                            "repetition_id": rep,
                            "run": execution["run"],
                        }
                    )
                    case_work.append(
                        {
                            "trial_id": trial_id,
                            "stage": "calibration" if group == "calibration" else arm,
                            "arm": arm,
                            "case_id": case["case_id"],
                            "case_version": case["case_version"],
                            "repetition_ids": [rep],
                            "depends_on": [],
                            "assessment_sha256": grading,
                            **execution,
                        }
                    )
            work.extend(case_work)
            if judging is None:
                continue
            groups: Iterable[Sequence[dict]]
            if judging["per"] == "trial":
                groups = ((trial,) for trial in case_work)
            else:
                groups = (case_work[i :: len(active_arms)] for i in range(len(active_arms)))
            execution = executions["judging"]
            for group_work in groups:
                deps = sorted(trial["trial_id"] for trial in group_work)
                trial_id = digest(
                    {
                        "stage": "judging",
                        "config_sha256": execution["config_sha256"],
                        "depends_on": deps,
                        "run": execution["run"],
                    }
                )
                # Execution IDs can match even when the reusable assessments cannot.
                assessment = digest({"grading": grading, "judging_trial_id": trial_id})
                for trial in group_work:
                    trial["assessment_sha256"] = assessment
                judges.append(
                    {
                        "trial_id": trial_id,
                        "stage": "judging",
                        "arm": group_work[0]["arm"],
                        "case_id": case["case_id"],
                        "case_version": case["case_version"],
                        "repetition_ids": [
                            trial["repetition_ids"][0] for trial in group_work
                        ],
                        "depends_on": deps,
                        "assessment_sha256": assessment,
                        **execution,
                    }
                )
    work_count = len(work)
    work.extend(judges)
    return work, work_count


def _sum_ceilings(trials: Iterable[dict]) -> dict | None:
    total = zero()
    for trial in trials:
        vector = trial["ceiling"]
        if vector is None:
            return None
        _accumulate(total, vector)
    return total


def _totals(trials: list[dict], max_attempts: int, limit: dict) -> dict:
    groups = defaultdict(list)
    for trial in trials:
        groups[trial["stage"]].append(trial)
    by_stage = {
        stage: {"trials": len(groups[stage]), "ceiling": _sum_ceilings(groups[stage])}
        for stage in _STAGES
    }
    first = _sum_ceilings(by_stage.values())
    retries = maximum = None
    if first is not None:
        retries = add(zero(), first, max_attempts)
        maximum = {
            name: None if limit[name] is None else min(retries[name], limit[name])
            for name in DIMENSIONS
        }
    return {
        "by_stage": by_stage,
        "first_pass": first,
        "with_retries": retries,
        "maximum": maximum,
    }


def _required_floor(trials: list[dict]) -> dict:
    largest, judges = zero(), zero()
    for trial in trials:
        vector = trial["ceiling"]
        if vector is None:
            # Unknown ceilings already refuse the quote. Still flag provably short limits.
            continue
        if trial["stage"] == "judging":
            _accumulate(judges, vector)
        else:
            for name in DIMENSIONS:
                largest[name] = max(largest[name], vector[name])
    return add(largest, judges)


def _limit_refusals(trials: list[dict], limits: dict, cost: dict | None) -> list[dict]:
    refuse: list[dict] = []
    for scope, limit in limits.items():
        refuse.extend(
            {"code": "missing_limit", "field": f"limits.{scope}.{name}"}
            for name in DIMENSIONS
            if limit[name] is None
        )
    groups = defaultdict(list)
    for trial in trials:
        groups[trial["case_id"], trial["case_version"]].append(trial)
    for scope, slots in (("series", [trials]), ("case", groups.values())):
        for subset in slots:
            minimum = _required_floor(subset)
            refuse.extend(
                {"code": "limit_too_small", "field": f"limits.{scope}.{name}"}
                for name, limit in limits[scope].items()
                if limit is not None and limit < minimum[name]
            )
    if cost is not None:
        basis = cost["basis"]
        series = limits["series"]
        amount = series["api_usd"] or 0
        if basis == "tariff":
            amount += series["plan_usd"] or 0
        if (
            cost["unit"] != "USD"
            or basis not in ("paid", "tariff")
            or amount > number(cost["amount"], "stop.cost.amount")
        ):
            refuse.append({"code": "limit_conflict", "field": "stop.cost"})
    return refuse


def _quota(routes: dict, entries: dict, plan_usd: Decimal | int | None) -> list[dict]:
    windows: dict[tuple[str, str], Decimal] = {}
    no_conversion = set()
    for key in routes:
        entry = entries.get(key)
        if entry is None or entry["billing"] != "plan":
            continue
        quota = entry.get("quota")
        if quota is None:
            no_conversion.add(entry["model"])
        else:
            window = quota["window"], quota["source"]
            rate = number(
                quota["points_per_usd"], "tariff.entries.quota.points_per_usd"
            )
            # A window can be used by multiple models. Reserve at its highest rate.
            windows[window] = max(windows.get(window, rate), rate)
    return [
        {
            "window": window,
            "points": None if plan_usd is None else plan_usd * rate,
            "source": source,
        }
        for (window, source), rate in sorted(windows.items())
    ] + [
        {"window": None, "points": None, "reason": "no_conversion", "model": model}
        for model in sorted(no_conversion)
    ]


def build_quote(frozen: dict, budget: dict, tariff: dict, at: str) -> dict:
    """Validate documents and quote all planned trials without external state."""
    validate_frozen(frozen)
    arm_configs = {
        arm: frozen["profile"]["baseline"] if arm == "baseline" else frozen[arm]
        for arm in arms(frozen)
    }
    limits = _budget_limits(budget, arm_configs)
    judging = budget["judging"]
    now = timestamp(at, "at")
    validate_plan(
        frozen, as_of=now.astimezone(UTC).date(),
        judging_roles=judging["roles"] if judging is not None else None,
    )
    entries = _tariff_entries(tariff)
    valid_from = timestamp(tariff["valid_from"], "tariff.valid_from")
    valid_to = timestamp(tariff["valid_to"], "tariff.valid_to")
    require(valid_from < valid_to, "tariff.valid_to")
    refuse = []
    if not valid_from <= now <= valid_to:
        refuse.append({"code": "stale_tariff", "field": "tariff"})

    configs = {
        arm: (config, budget["arms"][arm]) for arm, config in arm_configs.items()
    }
    if judging is not None:
        configs["judging"] = (
            {"grader_version": frozen["candidate"]["grader_version"], "roles": judging["roles"]},
            judging["run"],
        )
    experiments = frozen.get("experiments", {})
    executions, routes = {}, {}
    for name, (config, run) in configs.items():
        experiment = experiments.get(name)
        if experiment is not None:
            identity = {
                "experiment_sha256": experiment_sha256(experiment["profile"]),
                "uses": list(experiment["uses"]),
            }
            config_hash = digest(config | identity)
        else:
            identity = {}
            config_hash = frozen["arm_sha256"].get(name) or digest(config)
        bound, issues = ceiling(config["roles"], run, entries)
        run_routes = dict.fromkeys(map(_route, config["roles"]))
        routes.update(run_routes)
        executions[name] = {
            "config_sha256": config_hash,
            "run": deepcopy(run),
            "routes": [dict(zip(_ROUTE_FIELDS, route)) for route in run_routes],
            "ceiling": bound,
            **identity,
        }
        refuse.extend(issues)

    trials, work_count = _trials(frozen, executions, judging)
    judge_count = len(trials) - work_count
    stop = frozen["stop"]
    max_attempts = stop["max_attempts_per_repetition"]
    totals = _totals(trials, max_attempts, limits["series"])
    maximum = totals["maximum"]
    refuse.extend(_limit_refusals(trials, limits, stop["cost"]))
    refusals = [
        {"code": code, "field": field}
        for code, field in dict.fromkeys(
            (issue["code"], issue["field"]) for issue in refuse
        )
    ]
    human = budget["human_s"]
    repetitions = {
        rep
        for group in ("calibration", "cases")
        for case in frozen.get(group, ())
        for rep in case["repetition_ids"]
    }
    quote = {
        "kind": "quote",
        "schema_version": 1,
        "series_id": frozen["series_id"],
        "plan_sha256": frozen["plan_sha256"],
        "frozen_at": frozen["frozen_at"],
        "budget_sha256": digest(budget),
        "tariff_sha256": digest(tariff),
        "tariff_version": tariff["tariff_version"],
        "tariff_valid_from": tariff["valid_from"],
        "tariff_valid_to": tariff["valid_to"],
        "max_attempts": max_attempts,
        "stop_time_s": (
            number(stop["time"]["amount"], "stop.time.amount")
            if stop["time"] is not None
            else None
        ),
        "parallel": budget["parallel"],
        "limits": limits,
        "trials": trials,
        "refusals": refusals,
        "startable": not refusals,
        "counts": {
            "cases": len(frozen.get("calibration", ())) + len(frozen["cases"]),
            "arms": len(arm_configs),
            "models": sorted({model for model, _, _ in routes}),
            "repetitions": len(repetitions),
            "work": work_count,
            "judging": judge_count,
        },
        "totals": totals,
        "quota": _quota(
            routes, entries, maximum["plan_usd"] if maximum is not None else None
        ),
        "human_s": (
            work_count * number(human["trial"], "budget.human_s.trial")
            + judge_count * number(human["judging"], "budget.human_s.judging")
        ),
    }
    return dict(quote, quote_sha256=digest(quote))


def _coverage_section() -> dict:
    return {
        "trials": dict.fromkeys(
            (
                "planned",
                "completed",
                "reused",
                "running",
                "ambiguous",
                "failed",
                "invalid",
                "missing",
            ),
            0,
        ),
        "costs": {
            name: zero() for name in ("spent", "reserved", "avoided", "to_finish")
        },
    }


def _merge_cost(costs: dict, name: str, vector: dict | None) -> None:
    if vector is None:
        costs[name] = None
    elif costs[name] is not None:
        _accumulate(costs[name], vector)


def _record_coverage(run_group: Iterable[dict], series_id: str, costs: dict) -> str:
    own_result = foreign_result = None
    pending = None
    failed = False
    for run in run_group:
        state = run["state"]
        own = run["series_id"] == series_id
        if state == "completed":
            if own:
                own_result = run
            else:
                foreign_result = run
        elif state in ("running", "ambiguous"):
            pending = state
        elif state == "failed":
            failed = True
        if own:
            bucket = "spent" if state in ("completed", "failed") else "reserved"
            _accumulate(costs[bucket], run["charged"])
    result = own_result or foreign_result
    if result is not None:
        if not result["evidence_ok"]:
            return "invalid"
        if own_result is not None:
            return "completed"
        _accumulate(costs["avoided"], result["charged"])
        return "reused"
    return pending or ("failed" if failed else "missing")


def coverage(quote: dict, runs: list[dict]) -> dict:
    """Summarize supplied run facts; the ledger decides which foreign results qualify."""
    by_trial = defaultdict(list)
    for run in runs:
        by_trial[run["trial_id"]].append(run)
    by_stage = {stage: _coverage_section() for stage in _STAGES}
    states, missing = {}, []
    summary = _coverage_section()
    for trial in quote["trials"]:
        trial_id = trial["trial_id"]
        section = by_stage[trial["stage"]]
        counts, costs = section["trials"], section["costs"]
        state = _record_coverage(by_trial.get(trial_id, ()), quote["series_id"], costs)
        states[trial_id] = state
        counts["planned"] += 1
        counts[state] += 1
        if state in ("failed", "missing"):
            missing.append(trial_id)
            if state == "failed":
                counts["missing"] += 1
            _merge_cost(costs, "to_finish", trial["ceiling"])
    for section in by_stage.values():
        for name, count in section["trials"].items():
            summary["trials"][name] += count
        for name, vector in section["costs"].items():
            _merge_cost(summary["costs"], name, vector)
    return dict(
        summary,
        by_stage=by_stage,
        states=states,
        missing=missing,
        complete=all(state in ("completed", "reused") for state in states.values()),
    )


def read_history(bundle: dict, roots: dict[str, Path]) -> list[dict]:
    """Read comparable attempts without attributing disputed rows or charges."""
    validate_bundle(bundle)
    history = []
    for series in bundle["series"]:
        sid = series["series_id"]
        issues, imports = [], []
        for index, source in enumerate(series["sources"]):
            try:
                imports.extend(read_source(source, roots))
            except Invalid as error:
                issues.append(dict(error.issue, source=index))

        rows, source_issues = distinct_rows(imports)
        issues.extend(source_issues)
        accepted = []
        for row in rows:
            aid = row["attempt_id"]
            issues.extend(dict(issue, attempt_id=aid) for issue in row["issues"])
            if "adapter" in row:
                row["series_id"] = sid
            elif row["series_id"] != sid:
                issues.append(
                    {
                        "code": "source_mismatch",
                        "field": "attempt.series_id",
                        "attempt_id": aid,
                    }
                )
                continue

            if any(
                issue["code"] == "source_mismatch" and issue.get("proof") != "judgment"
                for issue in row["issues"]
            ):
                continue

            # Keep the recorded execution, but withhold charges that rely on a failed proof.
            invalid_proofs = {
                issue["proof"] for issue in row["issues"] if "proof" in issue
            }
            if invalid_proofs and any(
                charge["evidence"] in invalid_proofs for charge in row["charges"]
            ):
                row["charges"] = [
                    charge
                    for charge in row["charges"]
                    if charge["evidence"] not in invalid_proofs
                ]
            accepted.append(row)

        rows, conflicts = reconcile(accepted, None)
        issues.extend(conflicts)
        history.append({"series_id": sid, "rows": rows, "issues": issues})
    return history


def price_history(entry: dict) -> dict:
    """Price the observed case/arm/repetition grid, not a quality verdict."""
    rows, issues = entry["rows"], entry["issues"].copy()
    # Prefer the source's diagnosis to a generic missing-charge issue.
    cost_fields = {"charge_id", "charges", "cost", "cost_usd"}
    cost_issue_attempts = {
        issue["attempt_id"]
        for issue in issues
        if "attempt_id" in issue
        and (
            issue.get("proof") in ("execution", "billing")
            or cost_fields.intersection(issue["field"].split("."))
        )
    }
    cases, arms, reps, completed = set(), set(), set(), set()
    judged = False
    transcripts = 0
    for row in rows:
        charges = row["charges"]
        if any(c["scope"] == "judging" for c in charges):
            judged = True
            transcripts += row.get("adapter") == "judge_session"
        rep = row["repetition_id"]
        in_grid = rep is not None and not row.get("preflight")
        recorded = (
            any(c["scope"] != "judging" for c in charges) if in_grid else bool(charges)
        )
        if not recorded and row["attempt_id"] not in cost_issue_attempts:
            issues.append(
                {
                    "code": "missing_field",
                    "field": "charges",
                    "attempt_id": row["attempt_id"],
                }
            )
        if not in_grid:
            continue
        source_id = row.get("source_id", "")
        case = (source_id, row["case_id"], row["case_version"])
        arm = row["arm"]
        cases.add(case)
        arms.add(arm)
        reps.add(rep)
        if row["execution_status"] == "completed":
            completed.add((case, arm, rep))

    grid = product(
        sorted(cases, key=lambda case: (*case[:2], case[2] or "")),
        sorted(arms),
        sorted(reps),
    )
    missing = [cell for cell in grid if cell not in completed]
    judging = (
        {"state": "measured", "transcripts": transcripts}
        if judged
        else {"state": "not_recorded"}
    )
    return {
        "series_id": entry["series_id"],
        "basis": "observed_grid",
        "cases": len(cases),
        "arms": len(arms),
        "repetitions": len(reps),
        "expected": len(cases) * len(arms) * len(reps),
        "completed": len(completed),
        "missing": missing,
        "costs": cost_totals(rows),
        "judging": judging,
        "issues": issues,
        "state": "incomplete" if not cases or missing or issues else "complete",
    }


_SampleGroup = tuple[str, frozenset[str], str | None]


def _sample_duration(row: dict) -> Decimal | None:
    try:
        elapsed = duration(row.get("started_at"), row.get("ended_at"))
        if elapsed is not None:
            return elapsed
        for name in ("wall_s", "elapsed_s"):
            if row.get(name) is not None:
                return number(row[name], name)
    except Invalid:
        return None
    return None


def _samples(
    history: list[dict],
) -> tuple[list[tuple[Decimal, dict]], dict[_SampleGroup, list[int]]]:
    samples: list[tuple[Decimal, dict]] = []
    groups: dict[_SampleGroup, list[int]] = defaultdict(list)
    for entry in history:
        for row in entry["rows"]:
            if (
                row["execution_status"] != "completed"
                or row.get("model_status") == "substituted"
                or row.get("preflight")
                or ("adapter" in row and not row["usage"])
            ):
                continue
            judge = row.get("adapter") == "judge_session"
            if not judge and row["observed"].get("edition") != "omp":
                continue
            seconds = _sample_duration(row)
            if seconds is None:
                continue
            models = (
                frozenset(row["usage"])
                if "adapter" in row
                else frozenset(r["requested_model"] for r in row["observed"]["roles"])
            )
            index = len(samples)
            samples.append((seconds, row))
            if judge:
                groups["judging", models, None].append(index)
            else:
                groups["same_case", models, row["case_id"]].append(index)
                groups["other_cases", models, None].append(index)
    return samples, groups


def _finish_time(trials: list[dict], spans: list[Decimal], parallel: int) -> Decimal:
    """Schedule in quote order among all trials ready at each completion time."""
    positions = {trial["trial_id"]: i for i, trial in enumerate(trials)}
    waiting = [0] * len(trials)
    followers: dict[int, list[int]] = defaultdict(list)
    ready = []
    for index, trial in enumerate(trials):
        for dep in trial["depends_on"]:
            if dep in positions:  # Completed dependencies are not in trials.
                waiting[index] += 1
                followers[positions[dep]].append(index)
        if not waiting[index]:
            ready.append(index)  # Already in heap order.

    clock = Decimal(0)
    running: list[tuple[Decimal, int]] = []
    while ready or running:
        while ready and len(running) < parallel:
            index = heappop(ready)
            heappush(running, (clock + spans[index], index))
        clock = running[0][0]
        while running and running[0][0] == clock:
            _, index = heappop(running)
            for follower in followers.get(index, ()):
                waiting[follower] -= 1
                if not waiting[follower]:
                    heappush(ready, follower)
    return clock


def _sample_date(value: str | None) -> tuple[datetime, str] | None:
    if value is not None:
        try:
            return timestamp(value, "sample.timestamp"), value
        except Invalid:
            pass
    return None


def _sample_provenance(samples: list[tuple[Decimal, dict]], used: set[int]) -> dict:
    sources = set()
    first = last = None
    for index in used:
        _, row = samples[index]
        origin = row.get("archive", row)
        sources.add(
            (
                row["series_id"],
                origin.get("adapter", "native"),
                origin.get("source_id", ""),
            )
        )
        start = _sample_date(row.get("started_at"))
        end = _sample_date(row.get("ended_at"))
        lower, upper = start or end, end or start
        if lower is not None and (first is None or lower < first):
            first = lower
        if upper is not None and (last is None or upper > last):
            last = upper
    return {
        "sources": [
            {"series_id": sid, "adapter": adapter, "source_id": source_id}
            for sid, adapter, source_id in sorted(sources)
        ],
        "observed_from": first[1] if first is not None else None,
        "observed_to": last[1] if last is not None else None,
    }


def forecast(quote: dict, done: set[str], history: list[dict]) -> dict:
    """Estimate three schedules from elapsed times of comparable completed runs."""
    trials = [trial for trial in quote["trials"] if trial["trial_id"] not in done]
    if trials and not history:
        return {
            "state": "no_estimate",
            "reason": "no_history",
            "uncovered": [trial["trial_id"] for trial in trials],
        }

    samples, groups = _samples(history) if trials else ([], {})
    used: set[int] = set()
    basis = dict.fromkeys(("same_case", "other_cases", "judging"), 0)
    statistics: dict[_SampleGroup, tuple[Decimal, Decimal, Decimal]] = {}
    estimates, uncovered = [], []
    for trial in trials:
        models = frozenset(route["model"] for route in trial["routes"])
        if trial["stage"] == "judging":
            key = ("judging", models, None)
        else:
            key = ("same_case", models, trial["case_id"])
            if key not in groups:
                key = ("other_cases", models, None)
        if key not in groups:
            uncovered.append(trial["trial_id"])
            continue
        if key not in statistics:
            indices = groups[key]
            used.update(indices)
            spans = [samples[index][0] for index in indices]
            statistics[key] = (min(spans), median(spans), max(spans))
        estimates.append(statistics[key])
        basis[key[0]] += 1

    if uncovered:
        return {
            "state": "no_estimate",
            "reason": "no_comparable_runs",
            "uncovered": uncovered,
        }
    parallel = quote["parallel"]
    low, expected, high = (
        _finish_time(trials, [estimate[i] for estimate in estimates], parallel)
        for i in range(3)
    )
    return {
        "state": "estimated",
        "low_s": low,
        "expected_s": expected,
        "high_s": high,
        "parallel": parallel,
        "trials": len(trials),
        "samples": len(used),
        "basis": basis,
        **_sample_provenance(samples, used),
    }
