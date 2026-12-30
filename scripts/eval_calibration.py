"""Derive and confirm blocking OMP comparison rules from single-arm trials."""

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from math import comb, exp, fsum, log, log1p, sqrt
from statistics import median

from eval_contract import (
    BASES,
    BLOCKING_METRICS,
    EXECUTION_MODES,
    digest,
    document,
    fields,
    items,
    normalize_arm,
    number,
    repetition_order,
    require,
    sha,
    strings,
    text,
    timestamp,
    validate_execution,
    validate_metric_profile,
    validate_stop,
)

_Z95 = 1.6448536269514722
_TRUE_RATES = (0.01, 0.02, 0.05, 0.10)
_CASE_NAMES = "case_id case_version"
_CASE_FIELDS = (*_CASE_NAMES.split(), "family_id", "input_sha256", "case_sha256")
_Case = tuple[str, str]


def upper_rate(bad: int, total: int) -> float:
    """One-sided 95% Wilson upper confidence bound for a bad-outcome rate."""
    require(0 <= bad <= total and total > 0, "rate.counts")
    rate = bad / total
    z2 = _Z95**2
    return (rate + z2 / (2 * total) + _Z95 * sqrt(
        rate * (1 - rate) / total + z2 / (4 * total**2)
    )) / (1 + z2 / total)


def _binomial(n: int, rate: float) -> list[float]:
    if rate in (0, 1):
        masses = [0.0] * (n + 1)
        masses[n if rate else 0] = 1.0
        return masses

    success, failure = log(rate), log1p(-rate)
    return [exp(log(comb(n, k)) + k * success + (n - k) * failure) for k in range(n + 1)]


def _alarm_distribution(n: int, base: float, candidate: float) -> Callable[[int], float]:
    baseline = _binomial(n, base)
    observed = baseline if base == candidate else _binomial(n, candidate)
    tails = [0.0] * (n + 2)
    for i in range(n, -1, -1):
        tails[i] = tails[i + 1] + observed[i]

    def exceeds(extra: int) -> float:
        return min(1.0, fsum(
            mass * tails[max(0, i + extra + 1)]
            for i, mass in enumerate(baseline) if i + extra < n
        ))

    return exceeds


def alarm_rate(n: int, extra: int, base: float, candidate: float) -> float:
    """P(candidate count − baseline count > extra) for independent binomials."""
    require(n >= 0 and 0 <= base <= 1 and 0 <= candidate <= 1, "alarm_rate")
    return _alarm_distribution(n, base, candidate)(extra)


def _cutoff(n: int, rate: float, alpha: float) -> tuple[int, float]:
    alarm = _alarm_distribution(n, rate, rate)
    low, high = 0, n
    while low < high:
        mid = (low + high) // 2
        if alarm(mid) <= alpha:
            high = mid
        else:
            low = mid + 1

    return low, alarm(low)


def _policy(policy: dict) -> datetime:
    path = "calibration_policy"
    document(policy, path)
    names = "target variant broken_plugin decided_at approval_ref"
    probabilities = "alpha reliability_alpha effect power"
    bounds = {"min_disjoint_pairs": 3, "max_repetitions": 2, "max_calibrations": 1}
    fields(policy, path, f"kind schema_version {names} {probabilities} " + " ".join(bounds))
    strings(policy, path, names)
    require(policy["variant"] in ("any", *EXECUTION_MODES), path + ".variant")
    for key in probabilities.split():
        require(0 < number(policy[key], f"{path}.{key}") < 1, f"{path}.{key}")
    require(policy["reliability_alpha"] < policy["alpha"], path + ".reliability_alpha")
    for key, minimum in bounds.items():
        require(type(policy[key]) is int and policy[key] >= minimum, f"{path}.{key}")

    return timestamp(policy["decided_at"], path + ".decided_at")


def _identity(row: dict) -> _Case:
    return row["case_id"], row["case_version"]


def _case_snapshot(cases: Iterable[dict]) -> dict[_Case, dict]:
    return {_identity(case): {key: case[key] for key in _CASE_FIELDS} for case in cases}


def _dates(data: dict, path: str) -> tuple[datetime, datetime | None, datetime | None]:
    locked = timestamp(data.get("frozen_at"), path + ".frozen_at")
    start = end = None
    if data.get("started_at") is not None:
        start = timestamp(data["started_at"], path + ".started_at")
        require(locked <= start, path + ".started_at", "plan_mismatch")
    if data.get("ended_at") is not None:
        end = timestamp(data["ended_at"], path + ".ended_at")
        require(start is not None and start <= end, path + ".ended_at", "reversed_interval")

    return locked, start, end


def _validate_unit(row: dict, data: dict, path: str) -> None:
    fields(
        row, path, _CASE_NAMES + " repetition_id outcome unfinished disqualified attempt_count "
        "exhausted execution wait_s work_cost",
    )
    strings(row, path, _CASE_NAMES + " repetition_id")
    require(row["outcome"] in ("success", "failure", "unknown"), path + ".outcome")
    for key in ("unfinished", "disqualified", "exhausted"):
        require(type(row[key]) is bool, f"{path}.{key}")
    attempts = row["attempt_count"]
    require(type(attempts) is int and attempts >= 0, path + ".attempt_count")
    if attempts == 0:
        require(
            row["outcome"] == "unknown" and row["unfinished"] and row["execution"] is None
            and row["wait_s"] is None and not row["work_cost"],
            path + ".attempt_count",
        )
    if row["exhausted"]:
        require(
            attempts == data["stop"]["max_attempts_per_repetition"]
            and row["outcome"] == "unknown" and row["unfinished"],
            path + ".exhausted",
        )
    if row["outcome"] != "unknown":
        require(row["unfinished"] == (attempts > 1), path + ".unfinished")
    observed = row["execution"]
    expected = data["execution"]
    if not row["disqualified"]:
        if row["outcome"] != "unknown":
            require(observed == expected, path + ".execution", "execution_mismatch")
        elif observed is not None:
            fields(observed, path + ".execution", "agent mode")
            require(
                observed["mode"] == expected["mode"]
                and observed["agent"] in (None, expected["agent"]),
                path + ".execution", "execution_mismatch",
            )
    if row["wait_s"] is not None:
        number(row["wait_s"], path + ".wait_s")
    cost_path = path + ".work_cost"
    for cost in items(row["work_cost"], cost_path, empty=True):
        fields(cost, cost_path, "basis unit amount", "window")
        strings(cost, cost_path, "basis unit")
        require(cost["basis"] in BASES, cost_path + ".basis")
        number(cost["amount"], cost_path + ".amount")
        if "window" in cost:
            text(cost["window"], cost_path + ".window")


def _candidate(data: dict, policy: dict, split: str, path: str) -> None:
    document(data, "baseline_candidate")
    require(data.get("approved") is False, path + ".approved")
    require(data.get("split") == split, path + ".split", "split_conflict")
    arm = data.get("candidate")
    normalize_arm(arm, path + ".candidate", "omp")
    require(arm["uses_model"] is True, path + ".candidate.uses_model")
    experiment = data.get("experiment")
    require(experiment is not None, path + ".experiment", "missing_experiment")
    fields(experiment, path + ".experiment", "profile uses experiment_sha256")
    document(experiment["profile"], "experiment")
    require(experiment["experiment_sha256"] == digest(experiment["profile"]),
            path + ".experiment", "experiment_mismatch")
    require(data.get("metric_profile_id") == policy["target"],
            path + ".metric_profile_id", "target_mismatch")
    profile = data.get("metric_profile")
    validate_metric_profile(profile, path + ".metric_profile")
    require(BLOCKING_METRICS.keys() <= profile["metrics"].keys(),
            path + ".metric_profile", "missing_metric")
    validate_stop(data.get("stop"), path + ".stop")
    validate_execution(data.get("execution"), policy["target"], path + ".execution")
    require(policy["variant"] in ("any", data["execution"]["mode"]),
            path + ".execution.mode", "variant_mismatch")
    require(type(data.get("synthetic")) is bool, path + ".synthetic")
    for gap in items(data.get("gaps"), path + ".gaps", empty=True):
        require(isinstance(gap, dict), path + ".gaps")
        strings(gap, path + ".gaps", "code")

    cases = set()
    planned = set()
    for case in items(data.get("cases"), path + ".cases"):
        field = path + ".cases"
        fields(case, field, " ".join(_CASE_FIELDS) + " repetition_ids")
        strings(case, field, _CASE_NAMES + " family_id")
        sha(case["input_sha256"], field + ".input_sha256")
        sha(case["case_sha256"], field + ".case_sha256")
        identity = _identity(case)
        require(identity not in cases, field, "duplicate_id")
        cases.add(identity)
        for rep in items(case["repetition_ids"], field + ".repetition_ids"):
            require(
                isinstance(rep, str) and rep.isascii() and rep.isdigit() and not rep.startswith("0"),
                field + ".repetition_ids",
            )
            key = *identity, rep
            require(key not in planned, field + ".repetition_ids", "duplicate_id")
            planned.add(key)
    for row in items(data.get("units"), path + ".units", empty=True):
        _validate_unit(row, data, path + ".units")
        key = *_identity(row), row["repetition_id"]
        require(key in planned, path + ".units", "unexpected_repetition")
        planned.remove(key)
    require(not planned, path + ".units", "missing_repetition")


def _stable_numbers(result: dict) -> dict:
    """Normalize an owned document so reloading JSON cannot change its digest."""
    def normalize(value: object) -> object:
        if isinstance(value, float):
            return Decimal(repr(value))
        if isinstance(value, dict):
            for key, item in value.items():
                value[key] = normalize(item)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                value[index] = normalize(item)
        elif isinstance(value, tuple):
            return tuple(map(normalize, value))
        return value

    normalize(result)
    return result


def _issue(code: str, field: str) -> dict:
    return {"code": code, "field": field}


def _same_experiment(reference: dict, other: dict, path: str) -> None:
    require(reference["synthetic"] == other["synthetic"], path + ".synthetic", "synthetic_mismatch")
    require(reference["execution"]["mode"] == other["execution"]["mode"],
            path + ".execution.mode", "variant_mismatch")
    for key in ("execution", "metric_profile", "experiment", "stop"):
        require(reference[key] == other[key], f"{path}.{key}", "second_variable")


def _group(units: Iterable[dict]) -> dict[_Case, list[dict]]:
    grouped = defaultdict(list)
    for row in units:
        grouped[_identity(row)].append(row)
    for rows in grouped.values():
        rows.sort(key=lambda row: repetition_order(row["repetition_id"]))

    return grouped


def _blocks(groups: dict[_Case, list[dict]], repetitions: int) -> list[list[dict]]:
    size = min(map(len, groups.values()))
    return [
        [row for rows in groups.values() for row in rows[offset:offset + repetitions]]
        for offset in range(0, size - repetitions + 1, repetitions)
    ]


def _range(values: Sequence[Decimal]) -> dict:
    low, high = min(values), max(values)
    return {"min": low, "max": high, "max_difference": high - low}


def _block_statistics(blocks: list[list[dict]], extras: dict[str, int]) -> dict:
    samples = []
    waits = []
    costs = defaultdict(list)
    for block in blocks:
        samples.append({
            "success_rate": sum(row["outcome"] == "failure" for row in block),
            "unfinished_rate": sum(row["unfinished"] for row in block),
        })
        durations = [number(row["wait_s"], "wait_s") for row in block if row["wait_s"] is not None]
        if len(durations) == len(block):
            waits.append(median(durations))
        bucket_totals, coverage = defaultdict(Decimal), defaultdict(int)
        for row in block:
            seen = set()
            for charge in row["work_cost"]:
                bucket = charge["basis"], charge["unit"], charge.get("window", "")
                bucket_totals[bucket] += number(charge["amount"], "work_cost.amount")
                seen.add(bucket)
            for bucket in seen:
                coverage[bucket] += 1
        for bucket, total in bucket_totals.items():
            if coverage[bucket] == len(block):
                costs[bucket].append(total)

    n = len(blocks[0])
    comparisons = []
    for i in range(0, len(samples) - 1, 2):
        for base, trial in ((i, i + 1), (i + 1, i)):
            comparisons.append({
                "baseline_block": base + 1, "candidate_block": trial + 1,
                "alarms": [key for key, extra in extras.items() if samples[trial][key] - samples[base][key] > extra],
            })

    return {
        "blocks": [
            {"success_rate": 1 - counts["success_rate"] / n, "unfinished_rate": counts["unfinished_rate"] / n}
            for counts in samples
        ],
        "comparisons": comparisons,
        "wait_s": _range(waits) if len(waits) == len(blocks) else None,
        "work_cost": [
            {"basis": basis, "unit": unit, **({"window": window} if window else {}), **_range(totals)}
            for (basis, unit, window), totals in sorted(costs.items()) if len(totals) == len(blocks)
        ],
    }


@dataclass(frozen=True)
class _Rate:
    bad: int
    total: int

    @property
    def measured(self) -> float:
        return self.bad / self.total

    @property
    def upper(self) -> float:
        return upper_rate(self.bad, self.total)

    def statistics(self, n: int, extra: int, alpha_spent: float) -> dict:
        return {
            "bad": self.bad, "total": self.total, "rate": self.measured, "upper": self.upper,
            "extra": extra, "false_alarm": alpha_spent,
            "alarm_by_true_rate": {str(rate): alarm_rate(n, extra, rate, rate) for rate in _TRUE_RATES},
        }


def _selected(
    policy: dict, case_count: int, quality: _Rate, reliability: _Rate,
) -> tuple[int, dict] | None:
    alpha, reliability_alpha, effect, power = (
        float(policy[key]) for key in ("alpha", "reliability_alpha", "effect", "power")
    )
    q, p = quality.upper, reliability.upper
    for repetitions in range(2, policy["max_repetitions"] + 1):
        n = repetitions * case_count
        ku, false_unfinished = _cutoff(n, p, reliability_alpha)
        ks, false_quality = _cutoff(n, q, alpha - false_unfinished)
        measured = quality.measured
        sensitivity = alarm_rate(n, ks, measured, min(1.0, measured + effect))
        if sensitivity >= power:
            return repetitions, {
                "n": n,
                "success_rate": dict(quality.statistics(n, ks, false_quality), power=sensitivity, effect=effect),
                "unfinished_rate": reliability.statistics(n, ku, false_unfinished),
            }

    return None


def gates(policy: dict, calibrations: list[dict], computed_at: str) -> dict:
    """Freeze the first sufficiently powered sample size, with a calibration-only report."""
    decided = _policy(policy)
    computed = timestamp(computed_at, "baseline_gates.computed_at")
    items(calibrations, "calibrations")
    require(len(calibrations) <= policy["max_calibrations"], "calibrations", "too_many_calibrations")
    reference = calibrations[0]
    seen = set()
    gaps = []
    for i, data in enumerate(calibrations):
        path = f"calibrations.{i}"
        _candidate(data, policy, "calibration", path)
        _, start, end = _dates(data, path)
        if start is not None:
            require(start >= decided, path + ".started_at", "policy_after_data")
        if end is not None:
            require(end <= computed, "baseline_gates.computed_at", "gates_before_calibration_end")
        else:
            gaps.append(_issue("missing_field", path + ".ended_at"))
        if i:
            _same_experiment(reference, data, path)
            require(normalize_arm(reference["candidate"], "calibrations.0.candidate", "omp")
                    == normalize_arm(data["candidate"], path + ".candidate", "omp"),
                    path + ".candidate", "second_variable")
            require(_case_snapshot(reference["cases"]) == _case_snapshot(data["cases"]),
                    path + ".cases", "cases_changed")
        for row in data["units"]:
            identity = *_identity(row), row["repetition_id"]
            require(identity not in seen, path + ".repetition_id", "duplicate_id")
            seen.add(identity)
        gaps.extend(gap for gap in data["gaps"] if gap["code"] not in ("missing_repetition", "missing_metric"))
        if any(row["disqualified"] for row in data["units"]):
            gaps.append(_issue("disqualified", path + ".units"))
        if any(row["outcome"] == "unknown" and not row["exhausted"] for row in data["units"]):
            gaps.append(_issue("missing_repetition", path + ".units"))
        if any(row["exhausted"] and row["execution"] is None for row in data["units"]):
            gaps.append(_issue("missing_audit", path + ".units.execution"))

    result = {
        "kind": "baseline_gates", "schema_version": 1, "status": "insufficient_data", "gaps": gaps,
        "target": policy["target"], "variant": policy["variant"], "computed_at": computed_at,
        "synthetic": reference["synthetic"], "needed": None, "repetitions": None, "rules": [], "statistics": {},
        "inputs": {"policy": digest(policy), "calibrations": [digest(data) for data in calibrations]},
    }
    if gaps:
        return _stable_numbers(deepcopy(result))

    total = unfinished = assessed = failed = 0
    by_case = defaultdict(list)
    for data in calibrations:
        for row in data["units"]:
            total += 1
            unfinished += row["unfinished"]
            if row["outcome"] != "unknown":
                assessed += 1
                failed += row["outcome"] == "failure"
                by_case[_identity(row)].append(row)

    count = len(reference["cases"])
    if not assessed:
        gaps.append(_issue("missing_metric", "success_rate"))
        return result
    available = min(len(by_case.get(_identity(case), ())) for case in reference["cases"])
    quality = _Rate(failed, assessed)
    reliability = _Rate(unfinished, total)
    result["statistics"] = {
        "cases": count, "min_assessed_per_case": available,
        "success_rate": {"bad": quality.bad, "total": quality.total, "rate": quality.measured, "upper": quality.upper},
        "unfinished_rate": {"bad": reliability.bad, "total": reliability.total,
                            "rate": reliability.measured, "upper": reliability.upper},
    }
    if quality.upper > 0.5 or reliability.upper > 0.5:
        gaps.append(_issue("upper_rate_too_high", "statistics"))
        return _stable_numbers(result)

    selected = _selected(policy, count, quality, reliability)
    if selected is None:
        gaps.append(_issue("insufficient_data", "power"))
        return _stable_numbers(result)
    repetitions, stats = selected
    result["statistics"].update(stats)
    required = 2 * policy["min_disjoint_pairs"] * repetitions
    if available < required:
        result["needed"] = {"repetitions": repetitions, "per_case": required}
        gaps.append(_issue("insufficient_data", "calibrations.repetitions"))
        return _stable_numbers(result)

    n = stats["n"]
    extras = {key: stats[key]["extra"] for key in BLOCKING_METRICS}
    lost = total - assessed
    if lost:
        # Unstarted/open retries were excluded above; all remaining unknowns are exhausted.
        pessimistic = upper_rate(failed + lost, total)
        spare_alpha = float(policy["alpha"]) - stats["unfinished_rate"]["false_alarm"]
        if pessimistic > 0.5 or _cutoff(n, pessimistic, spare_alpha)[0] != extras["success_rate"]:
            gaps.append(_issue("timeouts_change_gate", "calibrations.units"))
            return _stable_numbers(result)

    result.update(
        status="ready", repetitions=repetitions,
        rules=[
            {"metric": key, "scope": "required", "direction": direction, "unit": "fraction",
             "max_regression": round((2 * extras[key] + 1) / (2 * n), 6)}
            for key, direction in BLOCKING_METRICS.items()
        ],
    )
    for rows in by_case.values():
        rows.sort(key=lambda row: repetition_order(row["repetition_id"]))
    aa = _block_statistics(_blocks(by_case, repetitions), extras)
    if lost:
        aa["excluded_exhausted_units"] = lost
    result["statistics"]["aa"] = aa
    return _stable_numbers(result)


def _compare_control(before: dict, after: dict, plugin: str) -> None:
    left = normalize_arm(before, "holdout.candidate", "omp")
    right = normalize_arm(after, "broken.candidate", "omp")
    for key in ("revision", "instructions_sha256"):
        del left[key], right[key]
    left_plugins, right_plugins = left.pop("plugins"), right.pop("plugins")
    require(left == right, "broken.candidate", "second_variable")
    require(plugin in left_plugins and plugin in right_plugins, "policy.broken_plugin")
    require({k: v for k, v in left_plugins.items() if k != plugin} ==
            {k: v for k, v in right_plugins.items() if k != plugin},
            "broken.candidate.plugins", "second_variable")
    require(left_plugins[plugin] != right_plugins[plugin], "broken.candidate.plugins", "no_change")


def propose(
    policy: dict, frozen_gates: dict, calibrations: list[dict], holdout: dict, broken: dict,
) -> dict:
    """Confirm frozen thresholds with a held-out A/A and a single broken-plugin control."""
    document(frozen_gates, "baseline_gates")
    computed_at = frozen_gates.get("computed_at")
    calculated = gates(policy, calibrations, computed_at)
    require(digest(calculated) == digest(frozen_gates), "baseline_gates", "gates_mismatch")
    gates_hash = digest(frozen_gates)
    reference = calibrations[0]
    _candidate(holdout, policy, "holdout", "holdout")
    _candidate(broken, policy, "holdout", "broken")
    _same_experiment(reference, holdout, "holdout")
    _same_experiment(holdout, broken, "broken")
    require(normalize_arm(reference["candidate"], "calibrations.0.candidate", "omp")
            == normalize_arm(holdout["candidate"], "holdout.candidate", "omp"),
            "holdout.candidate", "second_variable")
    _compare_control(holdout["candidate"], broken["candidate"], policy["broken_plugin"])
    locked, holdout_start, holdout_end = _dates(holdout, "holdout")
    _, broken_start, broken_end = _dates(broken, "broken")
    computed = timestamp(computed_at, "baseline_gates.computed_at")
    require(locked >= computed, "holdout.frozen_at", "holdout_before_gates")
    require(holdout.get("baseline_gates_sha256") == gates_hash,
            "holdout.baseline_gates_sha256", "gates_mismatch")
    for field in ("family_id", "input_sha256"):
        require({case[field] for case in reference["cases"]}.isdisjoint(case[field] for case in holdout["cases"]),
                f"holdout.cases.{field}", "split_conflict")
    holdout_cases = _case_snapshot(holdout["cases"])
    require(holdout_cases == _case_snapshot(broken["cases"]), "broken.cases", "cases_changed")

    inputs = calculated["inputs"] | {"gates": gates_hash, "holdout": digest(holdout), "broken": digest(broken)}
    result = deepcopy({
        "kind": "baseline_proposal", "schema_version": 1, "status": "insufficient_data", "gaps": calculated["gaps"],
        "target": policy["target"], "variant": policy["variant"], "synthetic": reference["synthetic"],
        "arm": reference["candidate"], "experiment": reference["experiment"],
        "execution": reference["execution"], "stop": reference["stop"], "metric_profile": reference["metric_profile"],
        "calibration_cases": list(_case_snapshot(reference["cases"]).values()),
        "holdout_cases": list(holdout_cases.values()), "repetitions": calculated["repetitions"],
        "rules": calculated["rules"], "statistics": calculated["statistics"], "inputs": inputs,
    })
    if calculated["status"] != "ready":
        return _stable_numbers(result)

    gaps = result["gaps"]
    r = calculated["repetitions"]
    holdout_groups = _group(holdout["units"])
    if (
        holdout_start is None or holdout_end is None or holdout["gaps"]
        or len(holdout_groups) != len(reference["cases"])
        or any(len(rows) != 2 * r for rows in holdout_groups.values())
        or any(row["outcome"] == "unknown" or row["disqualified"] for row in holdout["units"])
    ):
        gaps.append(_issue("holdout_incomplete", "holdout.units"))
    broken_groups = _group(broken["units"])
    if (
        broken_start is None or broken_end is None or broken["gaps"]
        or any(len(rows) != r for rows in broken_groups.values())
        or any(row["outcome"] == "unknown" or row["disqualified"] or row["unfinished"]
               or row["attempt_count"] != 1 for row in broken["units"])
    ):
        gaps.append(_issue("control_incomplete", "broken.units"))
    if gaps:
        return _stable_numbers(result)

    stats = result["statistics"]
    extras = {key: stats[key]["extra"] for key in BLOCKING_METRICS}
    blocks = _blocks(holdout_groups, r)
    aa = _block_statistics(blocks, extras)
    stats["holdout"] = aa
    if any(entry["alarms"] for entry in aa["comparisons"]):
        gaps.append(_issue("holdout_alarm", "holdout.units"))
    n = stats["n"]
    rate = sum(row["outcome"] == "failure" for row in holdout["units"]) / (2 * n)
    ku, ks = extras["unfinished_rate"], extras["success_rate"]
    unfinished = sum(row["unfinished"] for row in holdout["units"]) / (2 * n)
    false_alarm = alarm_rate(n, ks, rate, rate)
    aa.update(
        failure_rate=rate, unfinished_rate=unfinished, false_alarm=false_alarm,
        unfinished_false_alarm=alarm_rate(n, ku, unfinished, unfinished),
    )
    if false_alarm > policy["alpha"]:
        gaps.append(_issue("holdout_rate_differs", "holdout.units"))
    failures = sum(row["outcome"] == "failure" for row in broken["units"])
    deltas = [failures - sum(row["outcome"] == "failure" for row in block) for block in blocks]
    stats["control"] = {"success_rate": 1 - failures / n, "additional_failures": deltas}
    if any(delta <= ks for delta in deltas):
        gaps.append(_issue("broken_version_passed", "broken.units"))

    result["status"] = "not_confirmed" if gaps else "ready"
    return _stable_numbers(result)
