"""Join report assessments to pull requests, coverage snapshots and past runs."""

from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal

from eval_assess import assess
from eval_budget import DIMENSIONS
from eval_contract import (
    ARMS,
    Invalid,
    arms,
    digest,
    document,
    fields,
    items,
    number,
    require,
    sha,
    strings,
    text,
    timestamp,
    validate_frozen,
)
from eval_evidence import unit
from eval_metrics import duration

_AMOUNT_NAMES = ("to_finish", "spent", "avoided")
_STAGES = (*ARMS, "calibration", "judging")
_UNRESOLVED = {"running", "ambiguous", "invalid"}
_COVERAGE_STATES = _UNRESOLVED | {"completed", "reused", "failed", "missing"}


def validate_scope(doc: dict) -> None:
    """Check the report's explicit pull request and release scope."""
    document(doc, "scope")
    fields(
        doc,
        "scope",
        "kind schema_version package started_at reported_at pull_requests requirements",
    )
    if (package := doc["package"]) is not None:
        fields(package, "scope.package", "name version")
        strings(package, "scope.package", "name version")

    start, end = (
        timestamp(doc[key], f"scope.{key}") if doc[key] is not None else None
        for key in ("started_at", "reported_at")
    )
    require(
        start is None or end is None or start <= end,
        "scope.reported_at",
        "reversed_interval",
    )

    seen = set()
    for i, pr in enumerate(items(doc["pull_requests"], "scope.pull_requests")):
        path = f"scope.pull_requests[{i}]"
        fields(pr, path, "number title candidate_sha series", "exempt")
        strings(pr, path, "title")
        sha(pr["candidate_sha"], path + ".candidate_sha", 40)
        pr_number = pr["number"]
        require(type(pr_number) is int and pr_number > 0, path + ".number")
        require(pr_number not in seen, path + ".number", "duplicate_id")
        seen.add(pr_number)
        series = set()
        for j, sid in enumerate(items(pr["series"], path + ".series", empty=True)):
            field = f"{path}.series[{j}]"
            text(sid, field)
            require(sid not in series, field, "duplicate_id")
            series.add(sid)
        if "exempt" in pr:
            strings(pr, path, "exempt")
            require(not series, path + ".exempt")

    requirements = items(doc["requirements"], "scope.requirements", empty=True)
    for i, requirement in enumerate(requirements):
        path = f"scope.requirements[{i}]"
        fields(requirement, path, "name state detail")
        strings(requirement, path, "name detail")
        require(requirement["state"] in ("met", "unmet", "unknown"), path + ".state")


def _needs(obj: dict, path: str, keys: str) -> None:
    # Readers validate their projection, not unrelated data owned by the producer.
    require(isinstance(obj, dict), path)
    for key in keys.split():
        require(key in obj, f"{path}.{key}", "missing_field")


def _validate_vector(vector: dict | None, path: str) -> None:
    if vector is not None:
        fields(vector, path, " ".join(DIMENSIONS))
        for key in DIMENSIONS:
            number(vector[key], f"{path}.{key}")
        require(type(vector["attempts"]) is int, path + ".attempts")


def _validate_estimate(doc: dict) -> None:
    document(doc, "estimate")
    _needs(doc, "estimate", "quote coverage forecast")
    quote = doc["quote"]
    _needs(quote, "estimate.quote", "series_id plan_sha256 trials")
    strings(quote, "estimate.quote", "series_id")
    sha(quote["plan_sha256"], "estimate.quote.plan_sha256")

    snapshot = doc["coverage"]
    _needs(snapshot, "estimate.coverage", "costs states by_stage")
    states = snapshot["states"]
    require(isinstance(states, dict), "estimate.coverage.states")
    seen = set()
    for i, trial in enumerate(items(quote["trials"], "estimate.quote.trials")):
        path = f"estimate.quote.trials[{i}]"
        _needs(trial, path, "trial_id stage arm case_id case_version repetition_ids")
        strings(trial, path, "trial_id case_id case_version")
        tid = trial["trial_id"]
        require(tid not in seen, path + ".trial_id", "duplicate_id")
        seen.add(tid)
        require(
            trial["stage"] in (trial["arm"], "calibration", "judging")
            and trial["arm"] in ARMS,
            path + ".stage",
        )
        reps = items(trial["repetition_ids"], path + ".repetition_ids")
        require(trial["stage"] == "judging" or len(reps) == 1, path + ".repetition_ids")
        for rep in reps:
            text(rep, path + ".repetition_ids")
        state = states.get(tid)
        require(
            isinstance(state, str) and state in _COVERAGE_STATES,
            "estimate.coverage.states",
        )
    require(seen == states.keys(), "estimate.coverage.states")

    costs = snapshot["costs"]
    _needs(costs, "estimate.coverage.costs", "to_finish spent avoided reserved")
    for key in (*_AMOUNT_NAMES, "reserved"):
        _validate_vector(costs[key], f"estimate.coverage.costs.{key}")
    require(costs["reserved"] is not None, "estimate.coverage.costs.reserved")
    stages = snapshot["by_stage"]
    _needs(stages, "estimate.coverage.by_stage", " ".join(_STAGES))
    for stage in _STAGES:
        path = f"estimate.coverage.by_stage.{stage}"
        _needs(stages[stage], path, "costs")
        stage_costs = stages[stage]["costs"]
        _needs(stage_costs, path + ".costs", "spent")
        require(stage_costs["spent"] is not None, path + ".costs.spent")
        _validate_vector(stage_costs["spent"], path + ".costs.spent")
    if costs["spent"] is not None:
        stage_spend = [stages[stage]["costs"]["spent"] for stage in _STAGES]
        require(
            all(
                costs["spent"][key] == sum(s[key] for s in stage_spend)
                for key in DIMENSIONS
            ),
            "estimate.coverage.costs.spent",
        )

    prediction = doc["forecast"]
    _needs(prediction, "estimate.forecast", "state")
    if prediction["state"] == "estimated":
        keys = ("low_s", "expected_s", "high_s")
        _needs(prediction, "estimate.forecast", " ".join(keys))
        low, expected, high = (
            number(prediction[key], f"estimate.forecast.{key}") for key in keys
        )
        require(low <= expected <= high, "estimate.forecast")
    else:
        require(
            prediction["state"] in ("no_estimate", "blocked"), "estimate.forecast.state"
        )
        strings(prediction, "estimate.forecast", "reason")


def index_estimates(docs: list[dict]) -> dict[str, dict]:
    """Validate explicit estimate inputs and index one snapshot per series."""
    indexed = {}
    for doc in docs:
        _validate_estimate(doc)
        sid = doc["quote"]["series_id"]
        require(sid not in indexed, "estimate.quote.series_id", "duplicate_id")
        indexed[sid] = doc
    return indexed


def _cell(row: dict, rep: str | None) -> tuple:
    return row["arm"], row["case_id"], row["case_version"], rep


def _matches_execution(
    quote: dict, snapshot: dict, plan: dict, execution: dict
) -> bool:
    # Coverage records dispositions and settled counts, not per-attempt provenance.
    planned_routes = {
        arm: {
            role["role"]: (role["operator"], role["billing_source"])
            for role in config["roles"]
        }
        for arm in arms(plan)
        for config in [plan["profile"]["baseline"] if arm == "baseline" else plan[arm]]
    }
    attempts: Counter[tuple] = Counter()
    completed, assessed, charged_for_judging = set(), set(), set()
    experiments = plan.get("experiments", {})
    for row in execution["attempts"]:
        if (
            row.get("plan_sha256") != quote["plan_sha256"]
            or row["series_id"] != quote["series_id"]
            or row["arm"] not in planned_routes
        ):
            return False
        cell = _cell(row, row["repetition_id"])
        attempts[cell] += 1
        if (
            row["execution_status"] == "completed"
            and row["model_status"] != "substituted"
            and (row["arm"] not in experiments or row.get("audit_status") == "accepted")
            and all(
                (role["operator"], role["billing_source"])
                == planned_routes[row["arm"]].get(role["role"])
                for role in row["observed"]["roles"]
            )
        ):
            completed.add(cell)
        if row["functional_outcome"] != "unknown":
            assessed.add(cell)
        if any(charge["scope"] == "judging" for charge in row["charges"]):
            charged_for_judging.add(cell)

    own: Counter[str] = Counter()
    for trial in quote["trials"]:
        stage = trial["stage"]
        state = snapshot["states"][trial["trial_id"]]
        repetitions = trial["repetition_ids"]
        if stage == "judging":
            if state not in ("completed", "reused") and all(
                _cell(trial, rep) in assessed for rep in repetitions
            ):
                return False
            if state == "missing" and any(
                _cell(trial, rep) in charged_for_judging for rep in repetitions
            ):
                return False
            continue
        cell = _cell(trial, repetitions[0])
        count = attempts.pop(cell, 0)
        observed = (
            "completed" if cell in completed else "failed" if count else "missing"
        )
        if observed != ("completed" if state == "reused" else state):
            return False
        own[stage] += count - (state == "reused")

    return not attempts and all(
        own[stage] == snapshot["by_stage"][stage]["costs"]["spent"]["attempts"]
        for stage in _STAGES
        if stage != "judging"
    )


def price(
    estimate: dict | None, plan: dict | None, *, execution: dict | None = None
) -> dict:
    """Price a validated snapshot, verifying it against execution for a known plan."""
    answer = dict.fromkeys((*_AMOUNT_NAMES, "forecast", "reason"))
    if estimate is None:
        return dict(answer, state="missing")
    quote = estimate["quote"]
    if plan is not None and quote["plan_sha256"] != plan["plan_sha256"]:
        return dict(answer, state="mismatch")

    snapshot = estimate["coverage"]
    costs = snapshot["costs"]
    if _UNRESOLVED.intersection(snapshot["states"].values()) or any(
        costs["reserved"].values()
    ):
        reason = "unresolved_coverage"
    elif (plan is not None or execution is not None) and (
        plan is None
        or execution is None
        or not _matches_execution(quote, snapshot, plan, execution)
    ):
        reason = "stale_coverage"
    else:
        return dict(
            answer,
            state="priced",
            forecast=estimate["forecast"],
            **{key: costs[key] for key in _AMOUNT_NAMES},
        )

    return dict(
        answer,
        state="priced",
        reason=reason,
        forecast={"state": "no_estimate", "reason": reason},
    )


def _series_unit(item: dict) -> dict:
    return {
        "kind": "series",
        "series_id": item["series_id"],
        "status": item["status"],
        "reason": None,
    }


def _pr_unit(pr: dict, by_id: dict[str, dict]) -> dict:
    unit = dict(pr, kind="pull_request", series_id=None, status="exempt", reason=None)
    omp = [
        by_id[sid] for sid in pr["series"] if sid in by_id and not by_id[sid]["control"]
    ]
    unit["stale_series"] = {
        item["series_id"] for item in omp
        if item["status"] != "fix" and item["candidate_sha"] != pr["candidate_sha"]
    }
    if "exempt" in pr:
        return unit

    failure = next((item for item in omp if item["status"] == "fix"), None)
    if failure is not None:
        return dict(unit, series_id=failure["series_id"], status="fix")

    unit["status"] = "no_data"
    for sid in pr["series"]:
        if sid not in by_id:
            return dict(unit, series_id=sid, reason="missing_series")
    if not omp:
        return dict(unit, reason="no_omp")
    for item in omp:
        if item["series_id"] in unit["stale_series"]:
            return dict(unit, series_id=item["series_id"], reason="stale_sha")
    for item in omp:
        if item["status"] == "no_data":
            return dict(unit, series_id=item["series_id"])
    return dict(unit, series_id=omp[0]["series_id"], status="ok")


def _eligible(item: dict) -> bool:
    return (
        item["status"] == "ok"
        and item["release"] == "eligible"
        and not item["preliminary"]
        and item["blocker"] is None
    )


def _readiness(
    units: list[dict],
    outside: list[dict],
    by_id: dict[str, dict],
    requirements: list[dict],
) -> dict:
    pulls = [
        unit["number"]
        for unit in units
        if unit["status"] != "exempt"
        and (
            unit["status"] != "ok"
            or any(
                not _eligible(by_id[sid])
                for sid in unit["series"]
                if not by_id[sid]["control"]
            )
        )
    ]
    unmet = [r["name"] for r in requirements if r["state"] == "unmet"]
    unrelated = [
        unit["series_id"] for unit in outside if not _eligible(by_id[unit["series_id"]])
    ]
    return {
        "state": "blocked" if pulls or unmet or unrelated else "ready",
        "pull_requests": pulls,
        "requirements": unmet,
        "outside": unrelated,
    }


def _quality(statuses: Counter[str]) -> str:
    if "mixed" in statuses or {"better", "worse"} <= statuses.keys():
        return "mixed"
    return next(
        (
            state
            for state in ("worse", "not_comparable", "better", "same")
            if state in statuses
        ),
        "not_comparable",
    )


def overview(items: list[dict], scope: dict | None) -> dict:
    """Summarize OMP only, retaining the specific blocked PR or series."""
    omp = [item for item in items if not item["control"]]
    requirements, outside, by_id, stale_series = [], [], {}, set()
    if scope is None:
        units = [_series_unit(item) for item in omp]
    else:
        by_id = {item["series_id"]: item for item in items}
        units = [_pr_unit(pr, by_id) for pr in scope["pull_requests"]]
        assigned = {sid for unit in units for sid in unit["series"]}
        # Count a shared series once and withhold the package comparison if any PR has a different SHA.
        stale_series = {sid for unit in units for sid in unit["stale_series"]}
        outside = [
            _series_unit(item) for item in omp if item["series_id"] not in assigned
        ]
        requirements = scope["requirements"]

    ordered = units + outside if outside else units
    blockers = [unit for unit in ordered if unit["status"] == "fix"]
    if not blockers:
        blockers = [unit for unit in ordered if unit["status"] == "no_data"]
    status = "ok" if any(unit["status"] == "ok" for unit in ordered) else "no_data"
    if blockers:
        status = blockers[0]["status"]
    unchecked = [r for r in requirements if r["state"] == "unknown"]
    readiness = (
        _readiness(units, outside, by_id, requirements)
        if scope is not None
        and scope["package"] is not None
        and requirements
        and not unchecked
        and omp
        else None
    )
    quality_counts = Counter(
        "not_comparable" if item["series_id"] in stale_series else item["quality"]["status"]
        for item in omp
    )
    return {
        "status": status,
        "quality": _quality(quality_counts),
        "quality_counts": quality_counts,
        "stale_series": stale_series,
        "preliminary": any(item["preliminary"] for item in omp),
        "units": units,
        "outside": outside,
        "blockers": blockers,
        "unchecked": unchecked,
        "readiness": readiness,
    }


def _history_number(value: object, path: str) -> None:
    # Leave room for totals, percentage units and display rounding at Decimal's default precision.
    amount = number(value, path)
    require(amount == 0 or Decimal("1e-12") <= amount <= Decimal("1e12"), path, "invalid_value")


def _validate_measure(measurement: dict, path: str) -> None:
    _needs(measurement, path, "state value")
    state, value = measurement["state"], measurement["value"]
    require(
        state in ("measured", "partial", "missing", "not_applicable"), path + ".state"
    )
    if state != "measured":
        strings(measurement, path, "reason")
    if value is not None or state == "measured":
        _history_number(value, path + ".value")
    if (numerator := measurement.get("numerator")) is not None:
        _history_number(numerator, path + ".numerator")
        _history_number(measurement.get("denominator"), path + ".denominator")
    if state == "partial":
        for key in ("n", "expected"):
            _history_number(measurement.get(key), f"{path}.{key}")


def _validate_attempt(row: dict, path: str, profile: dict) -> None:
    _needs(
        row,
        path,
        "attempt_id series_id arm case_id case_version repetition_id scope model_status execution_status "
        "functional_outcome observations evidence issues charges",
    )
    strings(
        row,
        path,
        "attempt_id series_id arm case_id scope model_status execution_status functional_outcome",
    )
    for key in ("case_version", "repetition_id"):
        if row[key] is not None:
            text(row[key], f"{path}.{key}")
    for key in ("queue_s", "human_wait_s", "human_active_s", "wall_s", "elapsed_s"):
        if row.get(key) is not None:
            _history_number(row[key], f"{path}.{key}")
    require(isinstance(row["observations"], dict), path + ".observations")
    if row["functional_outcome"] != "unknown":
        for key, value in row["observations"].items():
            spec = profile["metrics"].get(key)
            if spec is None or value is None:
                continue
            field = f"{path}.observations.{key}"
            ratio = spec.get("aggregation", profile["aggregation"]) == "ratio"
            require(ratio == isinstance(value, dict), field, "invalid_metric")
            if isinstance(value, dict):
                fields(value, field, "numerator denominator")
                for part in value.values():
                    _history_number(part, field)
            else:
                _history_number(value, field)
    evidence = row["evidence"]
    require(isinstance(evidence, dict), path + ".evidence")
    for ref in evidence.values():
        text(ref, path + ".evidence")
    items(row["issues"], path + ".issues", empty=True)
    for charge in items(row["charges"], path + ".charges", empty=True):
        _needs(charge, path + ".charges", "charge_id unit basis scope amount")
        strings(charge, path + ".charges", "charge_id unit basis scope")
        _history_number(charge["amount"], path + ".charges.amount")
        if "window" in charge:
            text(charge["window"], path + ".charges.window")
        if charge.get("tariff_version") is not None:
            text(charge["tariff_version"], path + ".charges.tariff_version")


def _validate_attempt_times(attempts: list[dict]) -> None:
    required = {row["arm"] for row in attempts if row["scope"] == "required"}
    first: dict[tuple, str | None] = {}
    last: dict[tuple, dict] = {}
    for row in attempts:
        scope = row["scope"]
        if (
            row["repetition_id"] is None
            or row.get("preflight")
            or (
                scope != "required" and (scope != "unplanned" or row["arm"] in required)
            )
        ):
            continue
        key = unit(row)
        start = row.get("started_at")
        duration(start, row.get("ended_at"))
        first.setdefault(key, start)
        last[key] = row

    # A wait can span retries. A lone timestamp is not an interval.
    for key, row in last.items():
        if row["execution_status"] == "completed":
            duration(first[key], row.get("visible_at"))


def _validate_history_entry(entry: dict, path: str) -> None:
    _needs(
        entry,
        path,
        "series_id plan comparable verdict release execution reasons totals metrics rule_results",
    )
    strings(entry, path, "series_id")
    require(type(entry["comparable"]) is bool, path + ".comparable")
    require(entry["verdict"] in ("PASS", "FAIL", "INCOMPLETE"), path + ".verdict")
    require(
        entry["release"] in ("eligible", "blocked", "undetermined", "not_applicable"),
        path + ".release",
    )
    if (plan := entry["plan"]) is not None:
        try:
            validate_frozen(plan)
        except (KeyError, TypeError) as error:
            raise Invalid("invalid_field", path + ".plan") from error
    definitions = plan["metric_profile"]["metrics"] if plan else {}

    execution = entry["execution"]
    _needs(
        execution, path + ".execution", "attempts ended_at duration_s missing_required"
    )
    # Incomplete executions can retain the end timestamp that caused an issue.
    if entry["comparable"] and execution["ended_at"] is not None:
        timestamp(execution["ended_at"], path + ".execution.ended_at")
    _validate_measure(execution["duration_s"], path + ".execution.duration_s")
    items(
        execution["missing_required"], path + ".execution.missing_required", empty=True
    )
    attempts = items(execution["attempts"], path + ".execution.attempts", empty=True)
    if plan is not None:
        for i, row in enumerate(attempts):
            _validate_attempt(row, f"{path}.execution.attempts[{i}]", plan["metric_profile"])
        _validate_attempt_times(attempts)
    for reason in items(entry["reasons"], path + ".reasons", empty=True):
        require(isinstance(reason, dict), path + ".reasons")
        strings(reason, path + ".reasons", "code")
    items(entry["totals"], path + ".totals", empty=True)

    for key in ("metrics", "rule_results"):
        field = f"{path}.{key}"
        seen = set()
        for row in items(entry[key], field, empty=True):
            require(isinstance(row, dict), field)
            strings(row, field, "metric")
            metric = row["metric"]
            require(metric in definitions and metric not in seen, field + ".metric")
            seen.add(metric)
            if key == "metrics":
                for arm in ARMS:
                    _validate_measure(row.get(arm), f"{field}.{arm}")
            else:
                require(
                    row.get("decision") in ("pass", "fail", "unknown", "informational"),
                    field + ".decision",
                )
                require(
                    row.get("scope") in ("required", "informational"), field + ".scope"
                )
                if row.get("max_regression") is not None or row["decision"] == "fail":
                    _history_number(row.get("max_regression"), field + ".max_regression")
                if row["decision"] == "fail":
                    _history_number(row.get("adverse_delta"), field + ".adverse_delta")
        require(seen == definitions.keys(), field)


def validate_history(doc: dict) -> None:
    """Reject malformed past results before a report indexes their historical series."""
    document(doc, "result")
    for i, entry in enumerate(items(doc.get("series"), "result.series")):
        _validate_history_entry(entry, f"result.series[{i}]")


def _work(plan: dict) -> tuple:
    return plan["purpose"], plan["variable"], plan["metric_profile"]["work_unit"]


def required_quality(plan: dict) -> list[str]:
    """Return required quality metrics in frozen rule order."""
    specs = plan["metric_profile"]["metrics"]
    return [
        rule["metric"]
        for rule in plan["rules"]
        if rule["scope"] == "required"
        and specs[rule["metric"]]["category"] == "quality"
    ]


def required_cases(plan: dict) -> dict:
    """Index the required cases by identity for comparisons between plans."""
    return {
        (case["case_id"], case["case_version"]): {
            key: value
            for key, value in case.items()
            if key
            not in (
                "case_id",
                "case_version",
                "repetition_ids",
                "tools",
                "does_not_prove",
                "consent",
            )
        }
        | {"repetition_ids": set(case["repetition_ids"]), "tools": set(case["tools"])}
        for case in plan["cases"]
        if case["scope"] == "required"
    }


def _date_key(entry: dict) -> tuple[datetime, str]:
    field = "result.series.date"
    if (end := entry["execution"]["ended_at"]) is not None:
        try:
            return timestamp(end, field), end
        except Invalid:
            if entry["comparable"]:
                raise

    frozen_at = entry["plan"]["frozen_at"]
    return timestamp(frozen_at, field), frozen_at


def history(entry: dict, previous: list[dict]) -> list[dict]:
    """Compare a single quality metric across validated historical inputs."""
    plan = entry["plan"]
    metric_name, current_cases = None, None
    series: Iterable[tuple[datetime | None, str | None, dict]]
    if plan is not None:
        work = _work(plan)
        metric_name = required_quality(plan)[0]
        current_cases = required_cases(plan)
        current_date = _date_key(entry)
        earlier = sorted(
            (
                (*past_date, past)
                for doc in previous
                for past in doc["series"]
                if past["plan"] is not None
                and _work(past["plan"]) == work
                and (past_date := _date_key(past))[0] <= current_date[0]
            ),
            key=lambda row: row[0],
        )
        earlier.append((*current_date, entry))
        series = earlier
    else:
        series = ((None, entry["execution"]["ended_at"], entry),)

    rows = []
    prior_baseline: tuple[str, str] | None = None
    prior_value: Decimal | None = None
    for _, date, past in series:
        assessment = assess(past)
        other = past["plan"]
        metric = next(
            (
                row
                for row in assessment["quality"]["metrics"]
                if row["metric"] == metric_name
            ),
            None,
        )
        reason = None
        if other is None or plan is None:
            reason = "not_comparable"
        elif past is not entry and (
            other["metric_profile"] != plan["metric_profile"]
            or metric_name not in required_quality(other)
        ):
            reason = "other_metrics"
        elif past is not entry and required_cases(other) != current_cases:
            reason = "other_cases"
        elif past is not entry and (
            any(other[key] != plan[key] for key in ("level", "split", "stop"))
            or any(
                other["profile"]["baseline"][key] != plan["profile"]["baseline"][key]
                for key in ("test_version", "grader_version")
            )
        ):
            reason = "other_conditions"
        elif (
            assessment["blocker"] is not None
            or metric is None
            or metric["delta"] is None
        ):
            reason = "not_comparable"

        changed, baseline_delta = False, None
        if reason is None:
            baseline = (
                digest(other["profile"]["baseline"]),
                other["quality_baseline_id"],
            )
            value = metric["values"]["baseline"]["value"]
            changed = prior_baseline is not None and baseline != prior_baseline
            if changed and prior_value is not None:
                baseline_delta = value - prior_value
            prior_baseline, prior_value = baseline, value
        elif metric is not None and metric["delta"] is not None:
            metric = dict(
                metric,
                status="not_comparable",
                reason=reason,
                delta=None,
                delta_pct=None,
                pct_reason=None,
            )

        rows.append(
            {
                "series_id": assessment["series_id"],
                "date": date,
                "candidate_id": assessment["candidate_id"],
                "baseline_id": assessment["baseline_id"],
                "metric": metric,
                "cost": assessment["cost"],
                "time": assessment["time"],
                "reason": reason,
                "baseline_changed": changed,
                "baseline_delta": baseline_delta,
            }
        )
    return rows
