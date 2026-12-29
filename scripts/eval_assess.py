"""Derive report answers without changing the source verdict or evidence."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from eval_contract import ARMS
from eval_metrics import measure, summarize
from eval_select import WORK_KINDS

ADAPTER_KINDS = {
    "review": "review",
    "slow_bench": "review",
    "plan_replay": "control",
    "plan_reviewer": "plan_review",
    "plan_bench": "plan",
    "delivery": "card",
    "cards": "card",
    "debug": "diagnosis",
    "qa": "scenario",
}
_COST_FIELDS = {
    "cost": "work",
    "cost_per_unit": "per_unit",
    "cost_per_success": "per_success",
}
_COST_BASES = ("tariff", "paid", "quota", "forecast")
_STATUS = {"PASS": "ok", "FAIL": "fix", "INCOMPLETE": "no_data"}
_GAP_CODES = {
    "baseline": (
        "missing_baseline",
        "superseded_baseline",
        "grader_changed",
        "metric_profile_changed",
        "experiment_changed",
        "missing_experiment",
        "baseline_mismatch",
        "cases_changed",
        "insufficient_data",
        "unapproved",
        "threshold_mismatch",
    ),
    "conditions": (
        "stale_sha",
        "model_substituted",
        "experiment_deviation",
        "plan_mismatch",
        "edition_mismatch",
        "split_conflict",
        "second_variable",
        "no_change",
        "source_mismatch",
        "unexpected_repetition",
        "unpaired_segment",
        "consent_denied",
    ),
    "evidence": (
        "evidence_missing",
        "missing_audit",
        "evidence_mismatch",
        "evidence_reused",
        "identity_conflict",
        "invalid_judgment",
        "invalid_retry",
        "unsafe_path",
        "duplicate_id",
    ),
    "format": (),
    "interrupted": (
        "stopped",
        "time_limit",
        "cost_limit",
        "after_stop",
        "attempt_limit",
    ),
    "unfinished": (
        "missing_repetition",
        "missing_metric",
        "missing_time",
        "missing_cost",
        "ambiguous_window",
    ),
}
_GAP_GROUP = {code: group for group, codes in _GAP_CODES.items() for code in codes}
_GAP_PRIORITY = {group: priority for priority, group in enumerate(_GAP_CODES)}


def _gap(plan: dict | None, reasons: list[dict]) -> dict | None:
    if not reasons:
        return None
    if plan is None:
        group, issue = "unplanned", reasons[0]
    else:
        group, issue = min(
            ((_GAP_GROUP.get(issue["code"], "format"), issue) for issue in reasons),
            key=lambda item: _GAP_PRIORITY[item[0]],
        )
    return {"group": group, "code": issue["code"], "field": issue.get("field")}


def _subject(series_id: str, plan: dict | None) -> dict:
    if plan is None:
        return {"type": "series", "name": series_id, "before": None, "after": None}

    variable = plan["variable"]
    kind, name = variable["kind"], variable["name"]
    arms = (plan["profile"]["baseline"], plan["candidate"])
    subject = kind
    if kind in ("model", "role"):
        subject = "role"
        settings = (next(role for role in arm["roles"] if role["role"] == name) for arm in arms)
        if kind == "role":
            before, after = (f"{role['requested_model']} {role['reasoning']}" for role in settings)
        else:
            before, after = (role["requested_model"] for role in settings)
    elif kind == "harness":
        before, after = (arm["harness_version"] for arm in arms)
    elif kind == "configuration":
        before = after = None
    else:
        before, after = (arm["plugins"][name]["version"] for arm in arms)
    return {"type": subject, "name": name, "before": before, "after": after}


def _missing(reason: str, expected: int) -> dict:
    return measure(None, 0, expected, reason)


@dataclass(frozen=True)
class _Comparison:
    rules: dict[str, dict]
    counts: dict[str, dict]
    partial: dict[str, bool]
    blocker: str | None
    no_model: bool

    def row(
        self,
        metric: str,
        spec: dict,
        values: dict[str, dict],
        *,
        totals: dict | None = None,
        tariff_versions: set[str | None] | None = None,
    ) -> dict:
        rule = self.rules.get(metric, {})
        threshold = rule.get("max_regression")
        category = spec["category"]
        direction = spec["direction"]
        result = {
            "metric": metric,
            "category": category,
            "unit": spec["unit"],
            "basis": spec.get("basis"),
            "direction": direction,
            "scope": rule.get("scope", "informational"),
            "values": values,
            "totals": totals if totals is not None else {},
            "partial": self.partial,
            "delta": None,
            "delta_pct": None,
            "pct_reason": None,
            "threshold": threshold,
            "reason": None,
        }
        status, reason = self._unavailable(category, values, tariff_versions)
        if status is not None:
            result.update(status=status, reason=reason)
            return result

        before, after = (values[arm]["value"] for arm in ARMS)
        delta = after - before
        result.update(delta=delta)
        if before:
            result["delta_pct"] = Decimal(100) * delta / abs(before)
        else:
            result["pct_reason"] = "zero_baseline"

        if category == "time" and delta < 0:
            base_count, candidate_count = (self.counts[arm] for arm in ARMS)
            if (
                candidate_count["unfinished_attempts"]
                > base_count["unfinished_attempts"]
            ):
                result.update(status="not_faster", reason="more_unfinished")
                return result
            if not candidate_count["successes"]:
                result.update(status="not_faster", reason="no_successes")
                return result

        if threshold is None or direction == "neutral":
            status = "unassessed"
        elif abs(delta) <= threshold:
            status = "same"
        else:
            status = "better" if (delta > 0) == (direction == "higher") else "worse"
        result["status"] = status
        return result

    def _unavailable(
        self,
        category: str,
        values: dict[str, dict],
        tariff_versions: set[str | None] | None,
    ) -> tuple[str | None, str | None]:
        if category == "cost" and self.no_model:
            return "not_applicable", "no_model"
        if self.blocker is not None:
            return "not_comparable", self.blocker
        if category == "cost" and any(
            v.get("reason") == "no_successes" for v in values.values()
        ):
            return "no_successes", "no_successes"

        missing = {
            "cost": "missing_cost",
            "time": "missing_time",
            "quality": "missing_metric",
        }[category]
        for arm in ARMS:
            value = values.get(arm)
            if value is None:
                return "missing", missing
            if value["state"] != "measured":
                reason = value["reason"]
                return "missing", missing if reason == "missing_observation" else reason

        if tariff_versions is not None:
            if not tariff_versions or None in tariff_versions:
                return "not_comparable", "tariff_unknown"
            if len(tariff_versions) > 1:
                return "not_comparable", "tariff_mismatch"
        return None, None


def _cost_basis(
    metric: str, specs: dict, summaries: dict[str, dict]
) -> tuple[str | None, str | None]:
    for key in (metric, "cost_per_success", "cost_per_unit", "cost"):
        if key in specs:
            spec = specs[key]
            return spec["basis"], spec["unit"].split("/", 1)[0]

    for basis in _COST_BASES:
        currency = min(
            (
                cost["unit"]
                for summary in summaries.values()
                for cost in summary["costs"]
                if cost["basis"] == basis and "work" in cost["scopes"]
            ),
            default=None,
        )
        if currency is not None:
            return basis, currency
    return None, None


def _cost_row(
    comparison: _Comparison,
    metric: str,
    direction: str,
    basis: str | None,
    currency: str | None,
    summaries: dict[str, dict],
    rows: dict[str, list[dict]],
    observations: dict[str, dict] | None = None,
) -> dict:
    values, totals = {}, {}
    for arm, summary in summaries.items():
        if observations is not None:
            values[arm] = observations[arm]

        matching = [
            cost
            for cost in summary["costs"]
            if cost["basis"] == basis
            and cost["unit"] == currency
            and "work" in cost["scopes"]
        ]
        if len(matching) == 1:
            cost = matching[0]
            totals[arm] = cost["scopes"]["work"]
            if observations is None:
                value = cost[_COST_FIELDS[metric]]
                values[arm] = _with_missing_reason(value, "missing_cost")
        elif observations is None:
            reason = "ambiguous_window" if matching else "missing_cost"
            values[arm] = _missing(reason, summary["counts"]["units"])

    versions = None
    if basis == "tariff":
        versions = {
            charge.get("tariff_version")
            for arm in ARMS
            for row in rows.get(arm, ())
            for charge in row["charges"]
            if charge["scope"] == "work"
            and charge["basis"] == basis
            and charge["unit"] == currency
        }
    spec = {
        "category": "cost",
        "direction": direction,
        "basis": basis,
        "unit": currency,
    }
    return comparison.row(metric, spec, values, totals=totals, tariff_versions=versions)


def _with_missing_reason(value: dict, reason: str) -> dict:
    if value.get("reason") == "missing_observation":
        return dict(value, reason=reason)
    return value


def _work_groups(
    attempts: list[dict],
    planned: bool,
) -> tuple[dict[str, list[dict]], dict[str, list[dict]]]:
    required, unplanned = defaultdict(list), defaultdict(list)
    for row in attempts:
        if not planned or row["scope"] == "required":
            required[row["arm"]].append(row)
        elif row["scope"] == "unplanned":
            unplanned[row["arm"]].append(row)
    # Unexpected repetitions may explain a bill, but do not count as planned work.
    return required, (unplanned | required) if unplanned else required


def _reliability(
    rows: dict[str, list[dict]],
    counts: dict[str, dict],
) -> dict:
    arms = {
        arm: {
            "attempts": counts[arm]["attempts"],
            "unfinished": counts[arm]["unfinished_attempts"],
            "timeouts": sum(row["execution_status"] == "timeout" for row in group),
            "retries": counts[arm]["retries"],
        }
        for arm, group in rows.items()
    }
    worse = None
    if all(arm in arms for arm in ARMS):
        worse = arms["candidate"]["unfinished"] > arms["baseline"]["unfinished"]
    return {"arms": arms, "worse": worse}


def _case_counts(planned: int, rows: Sequence[dict]) -> dict:
    final = {row["repetition_id"]: row for row in rows}.values()
    evidence = dict.fromkeys(
        ref
        for row in rows
        if (ref := row["evidence"].get("judgment") or row["evidence"].get("execution"))
    )
    return {
        "planned": planned,
        "successes": sum(row["functional_outcome"] == "success" for row in final),
        "failures": sum(row["functional_outcome"] == "failure" for row in final),
        "disputed": sum(
            row["execution_status"] == "completed"
            and row["functional_outcome"] == "unknown"
            for row in final
        ),
        "timeouts": sum(row["execution_status"] == "timeout" for row in rows),
        "unfinished": sum(row["execution_status"] != "completed" for row in rows),
        "missing": planned - len(final),
        "evidence": list(evidence),
    }


def _cases(plan: dict | None, attempts: list[dict]) -> list[dict]:
    if plan is None:
        return []
    groups = defaultdict(list)
    for row in attempts:
        if row["scope"] != "unplanned":
            groups[row["case_id"], row["case_version"], row["arm"]].append(row)

    return [
        {
            "case_id": case["case_id"],
            "case_version": case["case_version"],
            "scope": case["scope"] if section == "cases" else "calibration",
            "arms": {
                arm: _case_counts(
                    len(case["repetition_ids"]),
                    groups.get((case["case_id"], case["case_version"], arm), ()),
                )
                for arm in ARMS
            },
        }
        for section in ("cases", "calibration")
        for case in plan[section]
    ]


def _quality_status(rows: list[dict], blocker: str | None) -> str:
    if blocker is not None:
        return "not_comparable"
    statuses = {row["status"] for row in rows if row["threshold"] is not None}
    if "worse" in statuses:
        return "mixed" if "better" in statuses else "worse"
    return "better" if "better" in statuses else "same"


def _failure_priority(rule: dict, specs: dict) -> tuple[bool, Decimal, str]:
    metric = rule["metric"]
    threshold = rule["max_regression"]
    severity = (
        Decimal(str(rule["adverse_delta"])) / Decimal(str(threshold))
        if threshold
        else Decimal("Infinity")
    )
    return specs[metric]["category"] != "quality", -severity, metric


def _per_finding(profile: dict, summaries: dict[str, dict], cost: dict) -> dict:
    spec = profile["metrics"].get("confirmed_findings")
    uses_sum = (
        spec is not None and spec.get("aggregation", profile["aggregation"]) == "sum"
    )
    result = {}
    for arm, summary in summaries.items():
        expected = summary["counts"]["units"]
        findings = summary["metrics"]["confirmed_findings"] if uses_sum else None
        if findings is None or findings["state"] != "measured":
            result[arm] = _missing("missing_metric", expected)
        elif not findings["value"]:
            result[arm] = _missing("no_findings", expected)
        elif arm not in cost["totals"]:
            result[arm] = _missing(cost["values"][arm]["reason"], expected)
        else:
            work = cost["values"][arm]
            if work["state"] != "measured":
                result[arm] = measure(None, work["n"], work["expected"], work["reason"])
            else:
                result[arm] = measure(
                    cost["totals"][arm] / findings["value"],
                    work["n"],
                    work["expected"],
                )
    return result


def assess(entry: dict) -> dict:
    """Answer the report's comparison questions from one result series."""

    plan, execution = entry["plan"], entry["execution"]
    attempts = execution["attempts"]
    profile = plan["metric_profile"] if plan else {}
    specs = profile.get("metrics", {})
    work_unit = profile.get("work_unit")
    if plan:
        kind = work_unit if work_unit in WORK_KINDS else "unknown"
    else:
        adapters = {row.get("adapter") for row in attempts}
        kind = (
            ADAPTER_KINDS.get(next(iter(adapters)), "unknown")
            if len(adapters) == 1
            else "unknown"
        )

    required, rows = _work_groups(attempts, plan is not None)
    if plan:
        required_cases = [case for case in plan["cases"] if case["scope"] == "required"]
        cases = len(required_cases)
        pairs = sum(len(case["repetition_ids"]) for case in required_cases)
    else:
        observed = {
            (row["case_id"], row["case_version"], row["repetition_id"])
            for row in attempts
            if not row.get("preflight") and row["repetition_id"] is not None
        }
        cases, pairs = len({identity[:2] for identity in observed}), len(observed)

    blocker = None
    if not entry["comparable"]:
        blocker = "not_comparable"
    elif (
        plan
        and pairs < 2
        and (
            plan["candidate"]["uses_model"] or plan["profile"]["baseline"]["uses_model"]
        )
    ):
        blocker = "sample_too_small"

    summaries = {arm: summarize(group, profile) for arm, group in rows.items()}
    counts = {arm: summary["counts"] for arm, summary in summaries.items()}
    rules = {rule["metric"]: rule for rule in entry["rule_results"]}
    arm_ids = dict.fromkeys((*ARMS, *rows)) if plan else rows
    comparison = _Comparison(
        rules,
        counts,
        {
            arm: arm not in required
            or counts[arm]["units"] < pairs
            or bool(counts[arm]["unfinished_units"])
            for arm in arm_ids
        },
        blocker,
        bool(attempts)
        and all(row["model_status"] == "not_applicable" for row in attempts),
    )
    measurements = {row["metric"]: row for row in entry["metrics"]}
    quality = [
        comparison.row(
            metric, specs[metric], {arm: measured[arm] for arm in ARMS if arm in rows}
        )
        for metric, measured in measurements.items()
        if specs[metric]["category"] == "quality"
    ]
    cost_metric = WORK_KINDS.get(kind, "cost_per_unit")
    basis, currency = _cost_basis(cost_metric, specs, summaries)
    cost = _cost_row(
        comparison,
        cost_metric,
        specs.get(cost_metric, {}).get("direction", "lower"),
        basis,
        currency,
        summaries,
        rows,
    )
    time_spec = {"category": "time", "direction": "lower", "unit": "s"} | specs.get(
        "wait_s", {}
    )
    time = comparison.row(
        "wait_s",
        time_spec,
        {
            arm: _with_missing_reason(summary["times"]["wait_s"], "missing_time")
            for arm, summary in summaries.items()
        },
    )

    rule = min(
        (rule for rule in rules.values() if rule["decision"] == "fail"),
        key=lambda rule: _failure_priority(rule, specs),
        default=None,
    )
    failed_rule = None
    if rule:
        metric = rule["metric"]
        spec = specs[metric]
        if spec["category"] == "quality":
            failed_rule = next(row for row in quality if row["metric"] == metric)
        elif metric == "wait_s":
            failed_rule = time
        elif metric == cost_metric:
            failed_rule = cost
        elif spec["category"] == "cost":
            failed_rule = _cost_row(
                comparison,
                metric,
                spec["direction"],
                spec["basis"],
                spec["unit"].split("/", 1)[0],
                summaries,
                rows,
                None if metric in _COST_FIELDS else measurements[metric],
            )
        else:
            failed_rule = comparison.row(
                metric,
                spec,
                {arm: measurements[metric][arm] for arm in ARMS if arm in rows},
            )

    by_case = _cases(plan, attempts)
    regressions = (
        [
            case["case_id"]
            for case in by_case
            if case["scope"] == "required"
            and case["arms"]["baseline"]["successes"]
            == case["arms"]["baseline"]["planned"]
            and case["arms"]["candidate"]["failures"]
        ]
        if blocker is None
        else []
    )
    control_failures = (
        list(
            dict.fromkeys(
                row["case_id"]
                for row in required.get("candidate", ())
                if row["functional_outcome"] == "failure" and not row["issues"]
            )
        )
        if kind == "control"
        else []
    )

    series_id = entry["series_id"]
    return {
        "series_id": series_id,
        "control": bool(plan and plan["purpose"] == "claude_control"),
        "kind": kind,
        "work_unit": work_unit,
        "release": entry["release"],
        "baseline_id": plan["quality_baseline_id"] if plan else None,
        "baseline": entry.get("baseline"),
        "candidate_id": plan["candidate_id"] if plan else None,
        "candidate_sha": plan["candidate_sha"] if plan else None,
        "date": execution["ended_at"] or (plan["frozen_at"] if plan else None),
        "status": "fix" if control_failures else _STATUS[entry["verdict"]],
        "control_failures": control_failures,
        "preliminary": not plan
        or plan["level"] in ("L0", "L1")
        or plan["split"] != "holdout",
        "subject": _subject(series_id, plan),
        "sample": {
            "cases": cases,
            "pairs": pairs,
            "assessed": {
                arm: counts[arm]["assessed"] if arm in required else 0
                for arm in arm_ids
            },
            "missing": len(execution["missing_required"]),
        },
        "blocker": blocker,
        "gap": _gap(plan, entry["reasons"]),
        "quality": {"status": _quality_status(quality, blocker), "metrics": quality},
        "cost": cost,
        "time": time,
        "reliability": _reliability(required, counts),
        "cases": by_case,
        "regressions": regressions,
        "failed_rule": failed_rule,
        "experiment": {
            "totals": entry["totals"],
            "duration_s": execution["duration_s"],
            "per_finding": _per_finding(profile, summaries, cost)
            if kind == "review" and plan
            else {},
        },
    }
