"""One accounting pass over distinct attempts, one quality observation per logical unit."""

from collections import defaultdict
from decimal import Decimal
from statistics import median

from eval_contract import number, require, timestamp
from eval_evidence import unit


def duration(start: str | None, end: str | None) -> Decimal | None:
    if start is None or end is None:
        return None
    delta = timestamp(end, "end") - timestamp(start, "start")
    require(delta.days >= 0, "time", "reversed_interval")
    return (
        Decimal(delta.days * 86400 + delta.seconds)
        + Decimal(delta.microseconds) / 1000000
    )


def measure(
    value: object, n: int, expected: int, reason: str = "missing_observation"
) -> dict:
    state = "missing" if not n else "partial" if n < expected else "measured"
    result = {
        "state": state,
        "value": value if n else None,
        "n": n,
        "expected": expected,
    }
    if state != "measured":
        result["reason"] = reason
    return result


def unavailable(reason: str, expected: int = 0) -> dict:
    return {
        "state": "not_applicable",
        "reason": reason,
        "value": None,
        "n": 0,
        "expected": expected,
    }


def distribution(values: list, expected: int, p95_min_n: int) -> dict:
    ordered = sorted(number(x, "observation") for x in values)
    n = len(ordered)
    if not n:
        return measure(None, 0, expected)
    result = measure(median(ordered), n, expected)
    result.update(min=ordered[0], max=ordered[-1])
    if n > 1:
        result["p50"] = result["value"]
    if n >= p95_min_n:
        result["p95"] = ordered[(95 * n - 1) // 100]
    else:
        result["p95_reason"] = "insufficient_sample"
    return result


def _ratio(total: Decimal, count: int, n: int, expected: int, zero: str) -> dict:
    if n < expected or not n:
        result = measure(None, n, expected)
    elif not count:
        result = unavailable(zero, expected)
    else:
        result = measure(total / count, n, expected)
    return dict(result, numerator=total, denominator=count)


def unit_wait(group: list[dict]) -> Decimal | None:
    if group and group[-1]["execution_status"] == "completed":
        return duration(group[0].get("started_at"), group[-1].get("visible_at"))

    return None


def unit_unfinished(group: list[dict]) -> bool:
    return not group or any(row["execution_status"] != "completed" for row in group)


def unit_exhausted(group: list[dict], maximum: int) -> bool:
    return (
        bool(group) and len(group) == maximum
        and group[-1]["execution_status"] != "completed" and group[-1]["ended_at"] is not None
    )


def _bucket(charge: dict) -> tuple:
    return charge["basis"], charge["unit"], charge.get("window", "")


def cost_totals(attempts: list[dict]) -> list[dict]:
    """Keep disjoint bases separate even when all are denominated in USD."""
    charges = {}
    disputed = set()
    for row in attempts:
        for charge in row["charges"]:
            cid = charge["charge_id"]
            if charges.setdefault(cid, charge) != charge:
                disputed.add(cid)
    totals = defaultdict(lambda: defaultdict(Decimal))
    for cid, charge in charges.items():
        if cid not in disputed:
            totals[_bucket(charge)][charge["scope"]] += number(
                charge["amount"], "charges.amount"
            )
    return [
        {
            "basis": basis,
            "unit": currency,
            "window": window,
            "scopes": dict(scopes),
            "total": sum(scopes.values()),
        }
        for (basis, currency, window), scopes in sorted(totals.items())
    ]


def _expenses(attempts: list[dict], work: list[dict], counts: dict) -> list[dict]:
    totals = cost_totals(attempts)
    covered = defaultdict(int)
    for row in work:
        for bucket in {_bucket(c) for c in row["charges"] if c["scope"] == "work"}:
            covered[bucket] += 1
    for cost in totals:
        n = covered[_bucket(cost)]
        amount = cost["scopes"].get("work")
        cost["work"] = measure(amount, n, len(work), "missing_cost")
        cost["per_unit"] = _ratio(amount, counts["units"], n, len(work), "no_units")
        cost["per_success"] = _ratio(
            amount, counts["successes"], n, len(work), "no_successes"
        )
        if counts["assessed"] < counts["units"] and n == len(work):
            cost["per_success"] = dict(
                measure(None, counts["assessed"], counts["units"], "unknown_outcome"),
                numerator=amount,
                denominator=counts["successes"],
            )
    return totals


def _custom(key: str, rows: list[dict], aggregation: str, minimum: int) -> dict:
    values = [
        r["observations"][key]
        for r in rows
        if r["functional_outcome"] != "unknown"
        and r["observations"].get(key) is not None
    ]
    if aggregation == "ratio":
        require(all(isinstance(v, dict) for v in values), "metrics.ratio")
        numerator = sum((number(v["numerator"], key) for v in values), Decimal(0))
        denominator = sum(number(v["denominator"], key) for v in values)
        return _ratio(
            numerator, denominator, len(values), len(rows), "zero_denominator"
        )
    if aggregation == "sum":
        return measure(sum(number(v, key) for v in values), len(values), len(rows))
    return distribution(values, len(rows), minimum)


def summarize(attempts: list[dict], metric_profile: dict) -> dict:
    work = [
        row
        for row in attempts
        if not row.get("preflight")
        and row.get("repetition_id") is not None
        and row.get("scope") != "calibration"
    ]
    groups = defaultdict(list)
    for row in work:
        groups[unit(row)].append(row)
    final = [group[-1] for group in groups.values()]
    assessed = sum(row["functional_outcome"] != "unknown" for row in final)
    successes = sum(row["functional_outcome"] == "success" for row in final)
    counts = {
        "attempts": len(attempts),
        "units": len(groups),
        "retries": len(work) - len(groups),
        "successes": successes,
        "assessed": assessed,
        "unfinished_attempts": sum(
            r["execution_status"] != "completed" for r in attempts
        ),
        "unfinished_units": sum(r["execution_status"] != "completed" for r in final),
    }
    minimum = metric_profile.get("p95_min_n", 20)
    waits = [unit_wait(group) for group in groups.values()]
    elapsed = [duration(row.get("started_at"), row.get("ended_at")) for row in work]
    times = {
        "wait_s": distribution(
            [v for v in waits if v is not None], len(final), minimum
        ),
        "attempt_s": distribution(
            [v for v in elapsed if v is not None], len(work), minimum
        ),
    }
    for key in ("queue_s", "human_wait_s", "human_active_s", "wall_s", "elapsed_s"):
        times[key] = distribution(
            [row[key] for row in work if row.get(key) is not None], len(work), minimum
        )
    costs = _expenses(attempts, work, counts)
    metrics = dict(
        success_rate=_ratio(
            Decimal(successes), assessed, assessed, len(final), "no_assessment"
        ),
        unfinished_rate=_ratio(
            Decimal(sum(unit_unfinished(group) for group in groups.values())),
            len(groups), len(groups), len(groups), "no_units",
        ),
        **times,
    )
    specs = metric_profile.get("metrics", {})
    for key in specs.keys() | {"cost"}:
        spec = specs.get(key, {})
        if key in ("cost", "cost_per_unit", "cost_per_success"):
            field = {
                "cost": "work",
                "cost_per_unit": "per_unit",
                "cost_per_success": "per_success",
            }[key]
            basis = spec.get("basis", "tariff")
            currency = spec.get("unit", "USD").split("/")[0]
            matches = [
                c for c in costs if c["basis"] == basis and c["unit"] == currency
            ]
            if len(matches) == 1:
                metrics[key] = matches[0][field]
            elif work and all(r.get("model_status") == "not_applicable" for r in work):
                metrics[key] = unavailable("no_model", len(work))
            else:
                metrics[key] = measure(
                    None,
                    0,
                    len(work),
                    "missing_tariff" if basis == "tariff" else "missing_cost",
                )
        elif key == "wait_p95_s":
            wait = times["wait_s"]
            metrics[key] = (
                dict(wait, value=wait["p95"])
                if "p95" in wait
                else unavailable("insufficient_sample", len(work))
            )
        elif key not in metrics:
            agg = spec.get(
                "aggregation", metric_profile.get("aggregation", "distribution")
            )
            metrics[key] = _custom(key, final, agg, minimum)
    summary = {
        "counts": counts,
        "times": times,
        "costs": costs,
        "metrics": metrics,
        "attempt_ids": [r["attempt_id"] for r in attempts],
    }
    if any(row.get("adapter") == "qa" for row in work):
        summary["points"] = {}
        for agent in ("be", "fe"):
            selected = [
                r
                for r in final
                if r["case_id"] == agent and r["observations"].get("accepted")
            ]
            points = [
                r["observations"]["points"]
                for r in selected
                if "points" in r["observations"]
            ]
            summary["points"][agent] = distribution(points, len(selected), minimum)
    return summary
