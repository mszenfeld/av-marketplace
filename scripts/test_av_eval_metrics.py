import unittest
from decimal import Decimal

from eval_contract import Invalid
from eval_metrics import cost_totals, distribution, summarize


def row(key: str, rep: int, outcome: str, price: int, start: int, end: int) -> dict:
    def stamp(second: int) -> str:
        return f"2026-01-01T00:00:{second:02d}Z"

    return {
        "attempt_id": key,
        "arm": "candidate",
        "repetition_id": str(rep),
        "case_id": "c",
        "case_version": "1",
        "execution_status": "timeout" if outcome == "unknown" else "completed",
        "functional_outcome": outcome,
        "started_at": stamp(start),
        "ended_at": stamp(end),
        "visible_at": stamp(end) if outcome != "unknown" else None,
        "charges": [
            {
                "charge_id": key,
                "scope": "work",
                "basis": "tariff",
                "unit": "USD",
                "amount": price,
            }
        ],
        "observations": {},
        "usage": {},
    }


class MetricsTests(unittest.TestCase):
    def test_retry_expense_and_work_denominators(self) -> None:
        a, b, c = (
            row("a", 1, "unknown", 2, 0, 2),
            row("b", 1, "success", 3, 3, 10),
            row("c", 2, "failure", 1, 2, 8),
        )
        for n, scope in enumerate(("setup", "calibration", "judging"), 1):
            c["charges"].append(
                dict(c["charges"][0], charge_id=scope, scope=scope, amount=n)
            )
        data = summarize([a, b, c], {"p95_min_n": 20})
        self.assertEqual(
            data["counts"],
            {
                "attempts": 3,
                "units": 2,
                "retries": 1,
                "successes": 1,
                "assessed": 2,
                "unfinished_attempts": 1,
                "unfinished_units": 0,
            },
        )
        (cost,) = data["costs"]
        self.assertEqual((cost["total"], cost["scopes"]["work"]), (12, 6))
        self.assertEqual(cost["per_unit"]["value"], 3)
        self.assertEqual(cost["per_success"]["value"], 6)
        self.assertEqual(cost["per_success"]["denominator"], 1)
        self.assertEqual(data["times"]["wait_s"]["p50"], 8)
        self.assertEqual(data["times"]["attempt_s"]["min"], 2)
        self.assertEqual(data["metrics"]["success_rate"]["value"], Decimal("0.5"))
        unfinished = data["metrics"]["unfinished_rate"]
        self.assertEqual((unfinished["numerator"], unfinished["denominator"], unfinished["value"]),
                         (1, 2, Decimal("0.5")))

    def test_distinct_bases_windows_and_no_synthetic_zero(self) -> None:
        a = row("a", 1, "failure", 6, 0, 1)
        charge = a["charges"][0]
        a["charges"] += [
            dict(charge, charge_id=k, basis="quota", window=k, unit="tokens")
            for k in ("day", "week")
        ]
        a["charges"].append(dict(charge, charge_id="forecast", basis="forecast"))
        costs = cost_totals([a, a])
        self.assertEqual(len(costs), 4)
        self.assertTrue(all(c["total"] == 6 for c in costs))
        self.assertEqual(
            summarize([a], {})["costs"][0]["per_success"]["reason"], "no_successes"
        )
        b = row("b", 2, "success", 1, 0, 1)
        b.update(charges=[], usage={"input": 123}, visible_at=None)
        self.assertEqual(
            summarize([b], {})["metrics"]["cost"]["reason"], "missing_tariff"
        )
        self.assertEqual(summarize([b], {})["times"]["wait_s"]["state"], "missing")
        partial = summarize([a, b], {})["metrics"]["cost"]
        self.assertEqual((partial["state"], partial["value"]), ("partial", 6))

    def test_time_samples_and_percentile_boundary(self) -> None:
        self.assertEqual(distribution([0], 1, 20)["value"], 0)
        self.assertEqual(distribution([], 2, 20)["state"], "missing")
        sample = distribution(list(range(1, 20)), 19, 20)
        self.assertEqual(sample["p95_reason"], "insufficient_sample")
        sample = distribution(list(range(1, 21)), 20, 20)
        self.assertEqual(
            (sample["p50"], sample["p95"], sample["n"]), (Decimal("10.5"), 19, 20)
        )
        single = row("a", 1, "success", 0, 0, 5)
        single.update(queue_s=1, human_wait_s=2, human_active_s=0)
        times = summarize([single], {})["times"]
        self.assertEqual(
            [
                times[k]["value"]
                for k in ("queue_s", "human_wait_s", "human_active_s", "wait_s")
            ],
            [1, 2, 0, 5],
        )
        with self.assertRaises(Invalid):
            summarize([row("a", 1, "success", 1, 4, 0)], {})
        with self.assertRaises(Invalid):
            summarize([row("a", 1, "success", -1, 0, 4)], {})

    def test_ratio_is_not_average_of_ratios(self) -> None:
        rows = [row("a", 1, "success", 1, 0, 2), row("b", 2, "success", 1, 0, 2)]
        for entry, denominator in zip(rows, (1, 9)):
            entry["observations"]["recall"] = {
                "numerator": 1,
                "denominator": denominator,
            }
        data = summarize(rows, {"metrics": {"recall": {"aggregation": "ratio"}}})
        self.assertEqual(data["metrics"]["recall"]["value"], Decimal("0.2"))
