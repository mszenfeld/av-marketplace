"""Build the single decision document consumed by text, HTML and readiness clients."""

from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from eval_adapters import read_source
from eval_baseline import ComparisonBaselines
from eval_contract import (
    ARMS,
    Invalid,
    arms,
    case_sha256,
    digest,
    document,
    loads,
    repetition_order,
    require,
    timestamp,
    validate_bundle,
    validate_frozen,
)
from eval_evidence import attempt_facts, load_evidence, proof_key, reconcile, unit
from eval_experiment import audited_execution, experiment_sha256, replay_audit, validate_plan
from eval_metrics import (
    cost_totals,
    duration,
    measure,
    summarize,
    unavailable,
    unit_exhausted,
    unit_unfinished,
    unit_wait,
)


def _matrix(plan: dict) -> dict:
    active_arms = arms(plan)
    return {
        (arm, case["case_id"], case["case_version"], rep): (case, scope)
        for group in ("cases", "calibration")
        for case in plan.get(group, ())
        for scope in [case["scope"] if group == "cases" else "calibration"]
        for arm in active_arms
        for rep in case["repetition_ids"]
    }


_NO_MODEL_HISTORY = {"code": "missing_field", "field": "actual_models"}


def _nobody_answered(row: dict, checked: dict) -> bool:
    """Whether the audit confirms that every role without a model history gave no answer."""
    unanswered = {d["field"] for d in checked["deviations"] if d["code"] == "missing_response"}
    return _NO_MODEL_HISTORY in row["issues"] and all(
        role["actual_models"] or f"uses.{role['role']}" in unanswered
        for role in row["observed"]["roles"]
    )


def _check_audit(
    row: dict, experiment: dict, roots: dict[str, Path], execution: dict | None,
) -> None:
    try:
        ref = row["evidence"].get("audit")
        require(ref is not None, "evidence.audit", "missing_audit")
        if any(issue.get("proof") == "audit" for issue in row["issues"]):
            return

        recorded = loads(load_evidence(ref, roots), "experiment_audit")
        document(recorded, "experiment_audit")
        # A bundle binds the audit to its attempt. Only the ledger knows the granted run ID.
        checked = replay_audit(
            experiment["profile"], experiment["uses"], recorded,
            run_id=recorded.get("run_id"), attempt_id=row["attempt_id"],
        )
    except Invalid as error:
        row["issues"].append(dict(error.issue, proof="audit"))
        return

    completed = row["execution_status"] == "completed"
    deviations = checked["deviations"]
    if not completed:
        # A timed-out process is not expected to return every requested response.
        deviations = [d for d in deviations if d["code"] not in ("missing_request", "missing_response")]
    if execution is not None:
        try:
            row["execution"] = audited_execution(
                experiment["profile"], checked, execution, completed=completed,
            )
        except Invalid as error:
            deviations = [*deviations, error.issue]

    row["audit_status"] = "disqualified" if deviations else "accepted"
    if deviations:
        row["experiment_deviations"] = deviations
        row["attempt_verdict"] = "disqualified"
        row["issues"].append({"code": "experiment_deviation", "field": "evidence.audit"})
    elif not completed and _nobody_answered(row, checked):
        row["issues"].remove(_NO_MODEL_HISTORY)


def _check_attempt(
    row: dict, case: dict, plan: dict, series: dict, roots: dict[str, Path],
) -> None:
    if plan["purpose"] != "single_arm":
        require(
            "quality_baseline_id" in row, "attempt.quality_baseline_id", "missing_field"
        )
        require(
            row["quality_baseline_id"] == plan["quality_baseline_id"],
            "quality_baseline_id",
            "baseline_mismatch",
        )
    require(
        row["series_id"] == plan["series_id"]
        and row["plan_sha256"] == plan["plan_sha256"],
        "plan_sha256",
        "plan_mismatch",
    )
    experiment = plan.get("experiments", {}).get(row["arm"])
    execution = plan.get("execution")
    if experiment is not None and (row["execution_status"] == "completed" or execution is not None):
        _check_audit(row, experiment, roots, execution)
        if row["issues"]:
            row["functional_outcome"] = "unknown"

    start = timestamp(row["started_at"], "started_at")
    require(
        start >= timestamp(plan["frozen_at"], "frozen_at")
        and start >= timestamp(series["started_at"], "started_at"),
        "started_at",
        "plan_mismatch",
    )
    if series.get("ended_at"):
        end = timestamp(series["ended_at"], "ended_at")
        for key in ("started_at", "ended_at", "visible_at"):
            if row[key]:
                require(timestamp(row[key], key) <= end, key, "plan_mismatch")
    expected = (
        plan["candidate"] if row["arm"] == "candidate" else plan["profile"]["baseline"]
    )
    observed = dict(row["observed"])
    for key in (
        "initial_sha",
        "initial_state_sha256",
        "tools",
        "limits",
        "input_sha256",
    ):
        require(observed.pop(key, None) == case.get(key), key, "plan_mismatch")
    observed["roles"] = [
        {k: v for k, v in role.items() if k != "actual_models"}
        for role in observed["roles"]
    ]
    require(row["model_status"] != "substituted", "actual_models", "model_substituted")
    require(observed["revision"] == expected["revision"], "revision", "stale_sha")
    require(
        digest(observed) == plan["arm_sha256"][row["arm"]], "observed", "plan_mismatch"
    )
    if row["execution_status"] == "completed" and not row["issues"]:
        profile = plan["metric_profile"]
        require(
            row.get("criterion_id") == profile["criterion_id"],
            "criterion_id",
            "invalid_judgment",
        )
        for metric, value in row["observations"].items():
            spec = profile["metrics"].get(metric)
            if spec:
                ratio = spec.get("aggregation", profile["aggregation"]) == "ratio"
                require(
                    ratio == isinstance(value, dict), "observations", "invalid_metric"
                )
    if row["scope"] == "calibration":
        require(
            all(c["scope"] == "calibration" for c in row["charges"]),
            "charges.scope",
            "plan_mismatch",
        )


def _limits(
    plan: dict, series: dict, attempts: list[dict], elapsed: Decimal | None
) -> list[dict]:
    limits = plan["stop"]
    problems = []
    if limits["time"] is not None:
        limit = limits["time"]["amount"]
        if elapsed is None or elapsed > limit:
            problems.append(
                {
                    "code": "time_limit" if elapsed is not None else "missing_time",
                    "field": "stop.time",
                }
            )
        for row in attempts:
            if (duration(series.get("started_at"), row.get("started_at")) or 0) > limit:
                problems.append({"code": "after_stop", "attempt_id": row["attempt_id"]})
    cost = limits["cost"]
    if cost is not None:
        # A concurrent start cannot see charges that settle later.
        windows, seen = set(), set()
        settled = []
        spent = Decimal(0)
        for row in attempts:
            charges = [
                c
                for c in row["charges"]
                if (c["basis"], c["unit"]) == (cost["basis"], cost["unit"])
            ]
            if not charges:
                problems.append(
                    {"code": "missing_cost", "attempt_id": row["attempt_id"]}
                )
            for charge in charges:
                if charge["charge_id"] in seen:
                    continue
                seen.add(charge["charge_id"])
                windows.add(charge.get("window"))
                spent += charge["amount"]
                if row.get("ended_at"):
                    settled.append(
                        (
                            timestamp(row["ended_at"], "ended_at"),
                            charge["amount"],
                            row["attempt_id"],
                        )
                    )
        if len(windows) > 1:
            problems.append({"code": "ambiguous_window", "field": "stop.cost"})
            return problems
        if spent > cost["amount"]:
            problems.append({"code": "cost_limit", "field": "stop.cost"})
        paid = Decimal(0)
        for end, amount, owner in sorted(settled):
            paid += amount
            if paid >= cost["amount"]:
                for row in attempts:
                    if (
                        row["attempt_id"] != owner
                        and row.get("started_at")
                        and timestamp(row["started_at"], "started_at") >= end
                    ):
                        problems.append(
                            {"code": "after_stop", "attempt_id": row["attempt_id"]}
                        )
                break
    return problems


def distinct_rows(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Remove bare copies superseded by linked attempts and report conflicting origins."""
    # A shared CSV/JSONL can be listed once per attached v1 record. Remove only
    # the corresponding bare imports; genuinely unplanned attempts must remain.
    linked = {
        (
            r["archive"]["adapter"],
            r["archive"]["source_id"],
            proof_key(r["evidence"]["execution"]),
        )
        for r in rows
        if "archive" in r
    }
    if not linked:
        return rows, []

    rows = [
        r
        for r in rows
        if "adapter" not in r
        or (r["adapter"], r["source_id"], proof_key(r["evidence"]["execution"]))
        not in linked
    ]
    issues, origins = [], {}
    for row in rows:
        if "archive" in row:
            source = row["archive"]
            origin = (source["adapter"], source["source_id"], source["case_id"])
            if (
                origins.setdefault((row["case_id"], row["case_version"]), origin)
                != origin
            ):
                issues.append({"code": "source_mismatch", "field": "archive.case_id"})
    return rows, issues


def _missing_repetitions_exhausted(rows: list[dict], missing: list[tuple], maximum: int) -> bool:
    groups: dict[tuple, list[dict]] = {key: [] for key in missing}
    for row in rows:
        group = groups.get(unit(row)[1:])
        if group is not None:
            group.append(row)

    return all(unit_exhausted(group, maximum) for group in groups.values())


def _collect(
    series: dict,
    roots: dict[str, Path],
    profile: dict | None,
    control_profile: dict | None,
    *,
    calibration: bool = False,
    baselines: ComparisonBaselines | None = None,
) -> dict:
    sid = series["series_id"]
    issues, rows = [], []
    plan = None
    if series.get("frozen_plan") is not None:
        try:
            lock = loads(load_evidence(series["frozen_plan"], roots), "frozen_plan")
            validate_frozen(lock)
            validate_plan(lock)
            plan = lock
        except Invalid as error:
            if calibration:
                raise
            issues.append(error.issue)
    else:
        require(not calibration, "series.frozen_plan", "missing_field")
        issues.append({"code": "missing_field", "field": "series.frozen_plan"})
    baseline = None
    checked_registry = False
    if calibration:
        require(plan["purpose"] == "single_arm", "plan.purpose", "not_single_arm")
        profile = plan["profile"]
    elif plan:
        require(plan["purpose"] != "single_arm", "plan.purpose", "single_arm")
        if plan["purpose"] == "claude_control":
            profile = control_profile
        elif baselines is not None and plan["candidate"]["uses_model"]:
            checked_registry = True
            approved, problems = baselines.check(plan)
            issues.extend(problems)
            if approved is not None:
                baseline = {key: approved[key] for key in ("baseline_id", "target", "variant", "approved_at")}

    if not checked_registry:
        if profile is None:
            issues.append({"code": "missing_baseline", "field": "profile"})
        elif plan:
            try:
                document(profile, "profile")
                require(
                    digest(profile) == plan["profile_sha256"],
                    "profile_sha256",
                    "baseline_mismatch",
                )
            except Invalid as error:
                issues.append(error.issue)
    if plan:
        try:
            require(
                timestamp(plan["frozen_at"], "frozen_at")
                <= timestamp(series.get("started_at"), "started_at"),
                "frozen_at",
                "plan_mismatch",
            )
        except Invalid as error:
            issues.append(error.issue)
        if plan["series_id"] != sid:
            issues.append({"code": "plan_mismatch", "field": "series_id"})
        for key in ("git_base_sha", "candidate_sha"):
            if series.get(key) != plan[key]:
                issues.append({"code": "stale_sha", "field": key})
    for index, source in enumerate(series["sources"]):
        try:
            rows.extend(read_source(source, roots))
        except Invalid as error:
            issues.append(dict(error.issue, source=index))
    rows, source_issues = distinct_rows(rows)
    issues.extend(source_issues)
    matrix = _matrix(plan) if plan else {}
    for row in rows:
        if "adapter" in row:
            row["series_id"] = sid
            row["issues"].append(
                {"code": "missing_field", "field": "attempt.plan_sha256"}
            )
        case, scope = matrix.get(unit(row)[1:], (None, "unplanned"))
        row["scope"] = scope
        if plan and not case:
            row["issues"].append(
                {"code": "unexpected_repetition", "field": "repetition_id"}
            )
            row["functional_outcome"] = "unknown"
        elif case and "adapter" not in row:
            try:
                require(series.get("started_at"), "series.started_at", "missing_field")
                _check_attempt(row, case, plan, series, roots)
            except Invalid as error:
                row["issues"].append(error.issue)
                row["functional_outcome"] = "unknown"
    rows, conflicts = reconcile(
        rows, plan["stop"]["max_attempts_per_repetition"] if plan else None
    )
    issues.extend(conflicts)
    remaining = set(matrix)
    for row in rows:
        if row["scope"] not in ("informational", "calibration"):
            issues.extend(
                dict(issue, attempt_id=row["attempt_id"]) for issue in row["issues"]
            )
        if row["functional_outcome"] != "unknown" and not row["issues"]:
            remaining.discard(unit(row)[1:])
    missing = sorted(key for key in remaining if matrix[key][1] == "required")
    if plan and "baseline" in arms(plan) and not any(r["arm"] == "baseline" for r in rows):
        issues.append({"code": "missing_baseline", "field": "execution.baseline"})
    if missing:
        issues.append(
            {"code": "missing_repetition", "field": "execution.missing_required"}
        )
    elapsed = None
    try:
        elapsed = duration(series.get("started_at"), series.get("ended_at"))
        if plan:
            if (stop := series.get("stop_reason")) and not (
                stop == "incomplete" and missing
                and _missing_repetitions_exhausted(rows, missing, plan["stop"]["max_attempts_per_repetition"])
            ):
                issues.append({"code": "stopped", "field": "stop_reason"})
            issues.extend(_limits(plan, series, rows, elapsed))
            if elapsed is None:
                issues.append({"code": "missing_field", "field": "series.duration"})
    except Invalid as error:
        issues.append(error.issue)
    execution = {
        "attempts": rows,
        "missing_required": missing,
        "expected": len(matrix),
        "missing_informational": sorted(remaining.difference(missing)),
        "duration_s": measure(elapsed, int(elapsed is not None), 1),
        "started_at": series.get("started_at"),
        "ended_at": series.get("ended_at"),
        "stop_reason": series.get("stop_reason"),
    }
    return {
        "series_id": sid,
        "plan": plan,
        "baseline": baseline,
        "differences": plan["differences"] if plan else [],
        "execution": execution,
        "reasons": issues,
        "totals": cost_totals(rows),
        "metrics": [],
        "rule_results": [],
    }


def _cross_checks(series: list[dict]) -> None:
    splits, evidence, charges, attempts = (defaultdict(list) for _ in range(4))
    for entry in series:
        plan = entry["plan"]
        if plan:
            for group in ("family_splits", "input_splits"):
                for name, split in plan[group].items():
                    splits[group, name].append((entry, split))
        for row in entry["execution"]["attempts"]:
            for cost in row["charges"]:
                charges[cost["charge_id"]].append((entry, cost))
            if not plan or "adapter" in row or row["issues"]:
                continue
            attempts[row["attempt_id"]].append((entry, row))
            for role in ("execution", "judgment"):
                if role in row["evidence"]:
                    evidence[proof_key(row["evidence"][role])].append((entry, row))

    def flag(owners: list, code: str, field: str) -> None:
        for entry, _ in owners:
            issue = {"code": code, "field": field}
            if issue not in entry["reasons"]:
                entry["reasons"].append(issue)

    for (group, _), owners in splits.items():
        if len({split for _, split in owners}) > 1:
            flag(owners, "split_conflict", group)
    for owners in charges.values():
        if any(cost != owners[0][1] for _, cost in owners[1:]):
            flag(owners, "identity_conflict", "charge_id")
    for owners in attempts.values():
        if len(owners) < 2:
            continue
        first = attempt_facts(owners[0][1], across_series=True)
        if any(
            attempt_facts(row, across_series=True) != first for _, row in owners[1:]
        ):
            flag(owners, "identity_conflict", "attempt_id")
    for owners in evidence.values():
        if len(owners) > 1 and not all(
            row["arm"] == "baseline" and row["attempt_id"] == owners[0][1]["attempt_id"]
            for _, row in owners
        ):
            flag(owners, "evidence_reused", "execution_or_judgment")


def _required_repetitions(plan: dict) -> int:
    return sum(
        len(case["repetition_ids"])
        for case in plan["cases"]
        if case["scope"] == "required"
    )


def _account_for_missing_repetitions(metric: dict, missing: int) -> None:
    if missing > 0:
        metric["expected"] += missing
        if metric["state"] == "measured":
            metric.update(state="partial", reason="missing_repetition")


def required_summaries(plan: dict, attempts: list[dict]) -> dict[str, dict]:
    """Summarize the required attempts per arm against the frozen sample size."""
    groups = {arm: [] for arm in ARMS}
    for row in attempts:
        if row["scope"] == "required":
            groups[row["arm"]].append(row)

    profile = plan["metric_profile"]
    expected = _required_repetitions(plan)
    summaries = {arm: summarize(rows, profile) for arm, rows in groups.items()}
    for summary in summaries.values():
        missing = expected - summary["counts"]["units"]
        for key in profile["metrics"]:
            _account_for_missing_repetitions(summary["metrics"][key], missing)
    return summaries


def validate_required_coverage(entry: dict, path: str) -> None:
    """Check that the result covers the required cells of its frozen plan."""
    plan, execution = entry["plan"], entry["execution"]
    matrix = _matrix(plan)
    remaining = {key for key, (_, scope) in matrix.items() if scope == "required"}
    identities = set()
    previous: dict[tuple, tuple[dict | None, int]] = {}
    maximum = plan["stop"]["max_attempts_per_repetition"]
    for i, row in enumerate(execution["attempts"]):
        identity = unit(row)
        key = identity[1:]
        _, scope = matrix.get(key, (None, "unplanned"))
        if scope != "required" and row["scope"] != "required":
            continue
        field = f"{path}.execution.attempts[{i}]"
        valid = not row["issues"] and row["functional_outcome"] != "unknown"
        require(row["scope"] == scope and row["attempt_id"] not in identities, field, "measurement_mismatch")
        if valid or entry["comparable"]:
            require(
                identity[0] == entry["series_id"] == plan["series_id"]
                and row.get("plan_sha256") == plan["plan_sha256"] and not row.get("preflight"),
                field, "measurement_mismatch",
            )
        if entry["comparable"]:
            last, count = previous.get(key, (None, 0))
            retry_of = row.get("retry_of")
            if last is None:
                valid_retry = retry_of is None
            else:
                end, start = last.get("ended_at"), row.get("started_at")
                valid_retry = (
                    retry_of == last["attempt_id"] and last["execution_status"] != "completed"
                    and end is not None and start is not None
                    and timestamp(end, field) <= timestamp(start, field)
                )
            require(not row["issues"] and count < maximum and valid_retry, field, "measurement_mismatch")
            previous[key] = row, count + 1
        identities.add(row["attempt_id"])
        if valid:
            remaining.discard(key)

    field = path + ".execution.missing_required"
    reported = execution["missing_required"]
    require(
        len(reported) == len(remaining)
        and all(isinstance(cell, (list, tuple)) and tuple(cell) == key
                for cell, key in zip(reported, sorted(remaining))),
        field, "measurement_mismatch",
    )
    if entry["comparable"] and remaining:
        require(
            entry["verdict"] == "FAIL" and execution.get("stop_reason") == "incomplete"
            and _missing_repetitions_exhausted(execution["attempts"], list(remaining), maximum),
            field, "measurement_mismatch",
        )


def _compare(entry: dict, summaries: dict) -> None:
    plan = entry["plan"]
    rules = {rule["metric"]: rule for rule in plan["rules"]}
    specs = plan["metric_profile"]["metrics"]
    for key in sorted(specs):
        if rules.get(key, {}).get("scope") == "required" and any(
            summaries[arm]["metrics"][key]["state"] != "measured" for arm in ARMS
        ):
            entry["reasons"].append({"code": "missing_metric", "field": key})
    comparable = not entry["reasons"]
    execution = entry["execution"]
    # For an incomplete stop, _collect omits "stopped" only if all missing repetitions are exhausted.
    reliability_only = (
        execution["stop_reason"] == "incomplete" and bool(execution["missing_required"])
        and all(reason["code"] in {"missing_repetition", "missing_metric"} for reason in entry["reasons"])
    )
    trends = set()
    for key in sorted(specs):
        spec = specs[key]
        rule = rules.get(key, {})
        required = rule.get("scope") == "required"
        left, right = (summaries[arm]["metrics"][key] for arm in ARMS)
        metric = {
            "metric": key,
            "unit": spec["unit"],
            "direction": spec["direction"],
            "baseline": left,
            "candidate": right,
            "delta": None,
            "delta_pct": unavailable("not_comparable"),
            "change": "unknown",
            "attempts": {arm: summaries[arm]["attempt_ids"] for arm in ARMS},
        }
        result = {
            "metric": key,
            "scope": rule.get("scope", "informational"),
            "max_regression": rule.get("max_regression"),
            "decision": "unknown" if required else "informational",
            "reason": "not_comparable" if required else "not_gated",
        }
        decidable = comparable or (reliability_only and required and key == "unfinished_rate")
        if decidable and left["state"] == right["state"] == "measured":
            base = left["value"]
            delta = right["value"] - base
            metric.update(
                delta=delta,
                delta_pct=measure(100 * delta / abs(base), 1, 1)
                if base
                else unavailable("zero_baseline"),
            )
            if spec["direction"] != "neutral":
                gain = delta if spec["direction"] == "higher" else -delta
                metric["change"] = (
                    "improved" if gain > 0 else "regressed" if gain < 0 else "unchanged"
                )
                if required:
                    if gain:
                        trends.add(metric["change"])
                    fails = -gain > rule["max_regression"]
                    result.update(
                        decision="fail" if fails else "pass",
                        reason="regression" if fails else "within_tolerance",
                        adverse_delta=-gain,
                    )
        entry["metrics"].append(metric)
        entry["rule_results"].append(result)
    if comparable:
        entry["change"] = (
            "mixed" if len(trends) > 1 else next(iter(trends), "unchanged")
        )
        entry["verdict"] = "PASS"
    if (comparable or reliability_only) and any(r["decision"] == "fail" for r in entry["rule_results"]):
        entry["verdict"] = "FAIL"


def _decide(entry: dict) -> None:
    plan, execution = entry["plan"], entry["execution"]
    rows = execution["attempts"]
    profile = plan["metric_profile"] if plan else {}
    groups = defaultdict(list)
    for row in rows:
        groups[row["arm"]].append(row)
    entry["variants"] = {
        arm: summarize(group, profile if arm in ARMS else {})
        for arm, group in sorted(groups.items())
    }
    entry.update(verdict="INCOMPLETE", change="unknown", release="undetermined")
    if plan:
        _compare(entry, required_summaries(plan, rows))
        if plan["purpose"] == "claude_control" or plan["split"] != "holdout":
            entry.update(
                release="not_applicable",
                release_reason="control"
                if plan["purpose"] == "claude_control"
                else plan["split"],
            )
        elif entry["verdict"] != "INCOMPLETE":
            entry["release"] = "eligible" if entry["verdict"] == "PASS" else "blocked"
    entry["comparable"] = entry["verdict"] != "INCOMPLETE"
    incomplete = (
        not plan
        or execution["missing_required"]
        or any(
            issue["code"]
            in (
                "missing_metric",
                "missing_field",
                "evidence_missing",
                "unsupported_version",
            )
            for issue in entry["reasons"]
        )
    )
    entry["completeness"] = (
        "missing" if not rows else "partial" if incomplete else "complete"
    )
    coverage_only = {"missing_repetition", "missing_metric", "stopped"}
    if plan and all(issue["code"] in coverage_only for issue in entry["reasons"]):
        for row in rows:
            if not row["issues"] and row["functional_outcome"] != "unknown":
                row["attempt_verdict"] = (
                    "PASS" if row["functional_outcome"] == "success" else "FAIL"
                )


def _candidate_units(plan: dict, attempts: list[dict]) -> tuple[list[dict], list[dict]]:
    groups = defaultdict(list)
    for row in attempts:
        groups[unit(row)[2:]].append(row)
    cases, units = [], []
    maximum = plan["stop"]["max_attempts_per_repetition"]
    for case in plan["cases"]:
        ids = sorted(case["repetition_ids"], key=repetition_order)
        public = {key: case[key] for key in ("case_id", "case_version", "family_id", "input_sha256")}
        cases.append(dict(public, case_sha256=case_sha256(case), repetition_ids=ids))
        for rep in ids:
            group = groups.get((case["case_id"], case["case_version"], rep), [])
            last = group[-1] if group else None
            units.append({
                "case_id": case["case_id"], "case_version": case["case_version"],
                "repetition_id": rep,
                "outcome": last["functional_outcome"] if last else "unknown",
                "unfinished": unit_unfinished(group),
                "disqualified": any(row.get("audit_status") == "disqualified" for row in group),
                "attempt_count": len(group),
                "exhausted": unit_exhausted(group, maximum),
                "execution": last.get("execution") if last else None,
                "wait_s": unit_wait(group),
                "work_cost": [
                    {
                        "basis": cost["basis"], "unit": cost["unit"], "amount": cost["scopes"]["work"],
                        **({"window": cost["window"]} if cost["window"] else {}),
                    }
                    for cost in cost_totals(group) if "work" in cost["scopes"]
                ],
            })

    return cases, units


def build_candidate(bundle: dict, roots: dict[str, Path]) -> dict:
    """Summarize one single-arm series without approving it as a baseline."""
    validate_bundle(bundle)
    require(len(bundle["series"]) == 1, "bundle.series")
    entry = _collect(bundle["series"][0], roots, None, None, calibration=True)
    plan, execution = entry["plan"], entry["execution"]
    profile = plan["metric_profile"]
    rows = execution["attempts"]
    planned = [row for row in rows if row["scope"] == "required"]
    summary = summarize(planned, profile)
    reliability = summary["counts"]
    disqualified = {unit(row) for row in planned if row.get("audit_status") == "disqualified"}
    reliability["disqualified"] = len(disqualified)
    quality = summary
    if disqualified:
        # Exclude the whole unit, including any earlier retries, from the quality sample.
        accepted = [row for row in planned if unit(row) not in disqualified]
        quality = summarize(accepted, profile)

    expected = _required_repetitions(plan)
    metrics = {}
    for key, spec in sorted(profile["metrics"].items()):
        sample = quality if spec["category"] == "quality" else summary
        metric = sample["metrics"][key]
        _account_for_missing_repetitions(metric, expected - sample["counts"]["units"])
        metrics[key] = metric

    missing = execution["missing_required"]
    cases, units = _candidate_units(plan, planned)
    candidate = {
        "kind": "baseline_candidate",
        "schema_version": 1,
        "approved": False,
        "release": "not_applicable",
        "synthetic": bundle.get("synthetic", False),
        "series_id": entry["series_id"],
        "plan_sha256": plan["plan_sha256"],
        "profile": plan["profile"],
        "candidate": plan["candidate"],
        "metric_profile_id": plan["metric_profile_id"],
        "metric_profile": profile,
        "split": plan["split"],
        "stop": plan["stop"],
        "execution": plan.get("execution"),
        "frozen_at": plan["frozen_at"],
        "started_at": execution["started_at"],
        "ended_at": execution["ended_at"],
        "baseline_gates_sha256": plan.get("baseline_gates_sha256"),
        "cases": cases,
        "units": units,
        "metrics": metrics,
        "attempts": len(rows),
        "reliability": reliability,
        "coverage": {
            "expected": execution["expected"],
            "completed": execution["expected"] - len(missing),
            "missing_required": missing,
        },
        "costs": entry["totals"],
        "gaps": entry["reasons"],
    }
    if experiment := plan.get("experiments", {}).get("candidate"):
        candidate["experiment"] = dict(
            experiment, experiment_sha256=experiment_sha256(experiment["profile"])
        )

    return candidate


def build_result(
    bundle: dict,
    roots: dict[str, Path],
    profile: dict | None = None,
    control_profile: dict | None = None,
    *,
    registry: dict | None = None,
) -> dict:
    """Build decisions against active role baselines or an exempt series' profile."""

    validate_bundle(bundle)
    checked_registry = ComparisonBaselines(registry)
    baselines = None if bundle.get("synthetic") else checked_registry

    series = [
        _collect(item, roots, profile, control_profile, baselines=baselines)
        for item in sorted(bundle["series"], key=lambda s: s["series_id"])
    ]
    _cross_checks(series)
    evidence_index, rows = {}, []
    for entry in series:
        _decide(entry)
        for row in entry["execution"]["attempts"]:
            rows.append(row)
            invalid = {issue.get("proof") for issue in row["issues"]}
            links = {}
            for key, ref in row["evidence"].items():
                if not isinstance(ref, dict):
                    continue
                evidence = {
                    k: ref[k]
                    for k in ("root", "path", "sha256", "selector", "provenance")
                    if k in ref
                }
                evidence["verified"] = key not in invalid
                identity = digest(evidence)
                evidence_index[identity] = evidence
                links[key] = identity
            row["evidence"] = links
    return {
        "kind": "result",
        "schema_version": 1,
        "synthetic": bundle.get("synthetic", False),
        "series": series,
        "totals": cost_totals(rows),
        "evidence": evidence_index,
    }
