import unittest
from decimal import Decimal
from typing import Any

from eval_budget import DIMENSIONS, add, build_quote, ceiling, coverage, zero
from eval_contract import Invalid, digest, freeze
from test_av_eval_contract import STAMP, inputs


def tariff_entry(model: str, **changes: Any) -> dict:
    return {
        "model": model,
        "operator": "o",
        "billing_source": "subscription",
        "billing": "plan",
        "input": 1,
        "output": 10,
        "cache_read": Decimal("0.1"),
        "cache_write": 2,
        **changes,
    }


def documents(
    *,
    series_id: str = "run",
    frozen_at: str = STAMP,
    repetitions: tuple[str, ...] = ("1", "2"),
    calibration: bool = False,
    baseline_model: str = "a",
    candidate_model: str = "b",
    criterion_id: str = "detect",
    max_attempts: int = 2,
    stop_cost: dict | None = None,
    stop_time: dict | None = None,
    parallel: int = 2,
    baseline_run: dict | None = None,
    candidate_run: dict | None = None,
    judging_per: str | None = "trial",
    judging_run: dict | None = None,
    series_limits: dict | None = None,
    case_limits: dict | None = None,
) -> tuple[dict, dict, dict]:
    catalog, profile, plan = inputs()
    plan["series_id"] = series_id
    plan["cases"][0]["repetition_ids"] = list(repetitions)
    plan["stop"].update(
        max_attempts_per_repetition=max_attempts, cost=stop_cost, time=stop_time
    )
    profile["baseline"]["roles"][0]["requested_model"] = baseline_model
    plan["candidate"]["roles"][0]["requested_model"] = candidate_model
    profile["metric_profiles"]["quality"]["criterion_id"] = criterion_id
    if calibration:
        catalog["families"].append({"family_id": "cal", "split": "calibration"})
        catalog["cases"].append(
            dict(
                catalog["cases"][0],
                case_id="cal",
                family_id="cal",
                input_sha256=digest("cal"),
            )
        )
        plan["calibration"] = [
            dict(plan["cases"][0], case_id="cal", scope="informational")
        ]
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
    judge = dict(
        work,
        cap_usd=1,
        max_parallel_calls=1,
        tokens=200_000,
        turns=10,
        calls=10,
        timeout_s=300,
    )
    room = dict.fromkeys(DIMENSIONS, 100_000_000)
    budget = {
        "kind": "budget",
        "schema_version": 1,
        "parallel": parallel,
        "arms": {
            "baseline": work | (baseline_run or {}),
            "candidate": work | (candidate_run or {}),
        },
        "judging": {
            "roles": [
                dict(
                    profile["baseline"]["roles"][0], role="judge", requested_model="p/j"
                )
            ],
            "per": judging_per,
            "run": judge | (judging_run or {}),
        }
        if judging_per is not None
        else None,
        "limits": {
            "case": room | (case_limits or {}),
            "series": dict(room, api_usd=0, plan_usd=30) | (series_limits or {}),
        },
        "human_s": {"trial": 10, "judging": 5},
    }
    tariff = {
        "kind": "tariff",
        "schema_version": 1,
        "tariff_version": "test-1",
        "valid_from": "2025-01-01T00:00:00Z",
        "valid_to": "2027-01-01T00:00:00Z",
        "entries": [
            tariff_entry(model)
            for model in dict.fromkeys((baseline_model, candidate_model, "p/j"))
        ],
    }
    return freeze(catalog, profile, plan, frozen_at), budget, tariff


def offer(*, at: str = STAMP, **changes: Any) -> dict:
    return build_quote(*documents(**changes), at)


class QuoteTests(unittest.TestCase):
    def test_prices_work_and_judging_in_separate_stages(self) -> None:
        frozen, budget, tariff = documents()
        quote = build_quote(frozen, budget, tariff, STAMP)
        self.assertTrue(quote["startable"], quote["refusals"])
        self.assertEqual(
            quote["counts"],
            {
                "cases": 1,
                "arms": 2,
                "models": ["a", "b", "p/j"],
                "repetitions": 2,
                "work": 4,
                "judging": 4,
            },
        )
        work, judge = quote["trials"][0], quote["trials"][4]
        self.assertEqual(
            work["ceiling"],
            {
                "api_usd": 0,
                "plan_usd": Decimal("5.6"),
                "tokens": 1_220_000,
                "turns": 52,
                "calls": 62,
                "attempts": 1,
                "seconds": 630,
            },
        )
        self.assertEqual(judge["ceiling"]["plan_usd"], Decimal("1.3"))
        self.assertEqual(judge["depends_on"], [work["trial_id"]])
        self.assertEqual(
            judge["config_sha256"],
            digest(
                {
                    "grader_version": frozen["candidate"]["grader_version"],
                    "roles": budget["judging"]["roles"],
                }
            ),
        )
        totals = quote["totals"]
        self.assertEqual(
            totals["by_stage"]["baseline"],
            {
                "trials": 2,
                "ceiling": add(zero(), work["ceiling"], 2),
            },
        )
        self.assertEqual(totals["first_pass"]["plan_usd"], Decimal("27.6"))
        self.assertEqual(totals["with_retries"]["plan_usd"], Decimal("55.2"))
        self.assertEqual(totals["maximum"]["plan_usd"], 30)
        self.assertEqual(totals["maximum"]["api_usd"], 0)
        self.assertEqual(quote["human_s"], 60)
        self.assertEqual(
            quote["quote_sha256"],
            digest({k: v for k, v in quote.items() if k != "quote_sha256"}),
        )

    def test_calibration_precedes_paired_work_and_case_judging(self) -> None:
        quote = offer(judging_per="case", calibration=True)
        self.assertEqual(
            {
                key: quote["counts"][key]
                for key in ("cases", "arms", "repetitions", "work")
            },
            {"cases": 2, "arms": 2, "repetitions": 2, "work": 8},
        )
        work, judging = quote["trials"][:8], quote["trials"][8:]
        self.assertEqual(
            [(t["stage"], t["arm"], t["repetition_ids"][0]) for t in work],
            [
                ("calibration", arm, rep)
                for rep in ("1", "2")
                for arm in ("baseline", "candidate")
            ]
            + [
                (arm, arm, rep)
                for rep in ("1", "2")
                for arm in ("baseline", "candidate")
            ],
        )
        self.assertEqual(
            [(t["case_id"], t["arm"]) for t in judging],
            [
                ("cal", "baseline"),
                ("cal", "candidate"),
                ("test", "baseline"),
                ("test", "candidate"),
            ],
        )
        self.assertEqual(judging[2]["repetition_ids"], ["1", "2"])
        self.assertEqual(
            judging[2]["depends_on"], sorted(work[i]["trial_id"] for i in (4, 6))
        )
        self.assertEqual(offer(judging_per="case")["counts"]["judging"], 2)

    def test_missing_tariff_stays_unknown_in_the_affected_totals(self) -> None:
        frozen, budget, tariff = documents()
        tariff["entries"].pop(0)
        quote = build_quote(frozen, budget, tariff, STAMP)
        self.assertFalse(quote["startable"])
        self.assertIn({"code": "missing_tariff", "field": "a"}, quote["refusals"])
        self.assertIsNone(quote["trials"][0]["ceiling"])
        self.assertIsNone(quote["totals"]["by_stage"]["baseline"]["ceiling"])
        self.assertEqual(
            quote["totals"]["by_stage"]["candidate"]["ceiling"]["plan_usd"],
            Decimal("11.2"),
        )
        for name in ("first_pass", "with_retries", "maximum"):
            self.assertIsNone(quote["totals"][name])
        self.assertIsNone(coverage(quote, [])["costs"]["to_finish"])

    def test_safety_refusals_do_not_look_startable(self) -> None:
        examples = [
            (offer(at="2027-01-01T00:00:01Z"), "stale_tariff", None),
            (offer(baseline_run={"calls": None}), "unbounded", "calls"),
            (offer(candidate_run={"fallbacks": ["p/api"]}), "auto_switch", "fallbacks"),
            (offer(candidate_run={"auto_top_up": True}), "auto_switch", "auto_top_up"),
            (
                offer(series_limits={"seconds": None}),
                "missing_limit",
                "limits.series.seconds",
            ),
            (offer(at="2024-12-31T23:59:59Z"), "stale_tariff", "tariff"),
        ]
        frozen, budget, tariff = documents()
        del budget["limits"]["case"]["calls"]
        examples.append(
            (
                build_quote(frozen, budget, tariff, STAMP),
                "missing_limit",
                "limits.case.calls",
            )
        )
        for quote, code, field in examples:
            with self.subTest(code=code, field=field):
                self.assertFalse(quote["startable"])
                if field is None:
                    self.assertIn(code, {r["code"] for r in quote["refusals"]})
                else:
                    self.assertIn({"code": code, "field": field}, quote["refusals"])
        self.assertIsNone(examples[1][0]["trials"][0]["ceiling"])

    def test_object_key_order_does_not_change_a_refused_quote(self) -> None:
        frozen, budget, tariff = documents(
            baseline_run={"calls": None}, candidate_run={"auto_top_up": True}
        )
        original = build_quote(frozen, budget, tariff, STAMP)
        budget["arms"] = dict(reversed(budget["arms"].items()))
        self.assertEqual(original, build_quote(frozen, budget, tariff, STAMP))

    def test_limit_must_cover_all_judges_and_one_work_run_per_scope(self) -> None:
        minimum = Decimal("10.8")
        self.assertTrue(
            offer(
                series_limits={"plan_usd": minimum},
                case_limits={"plan_usd": minimum},
            )["startable"]
        )
        quote = offer(
            series_limits={"plan_usd": minimum - Decimal("0.01")},
            case_limits={"plan_usd": minimum - Decimal("0.01")},
        )
        self.assertCountEqual(
            quote["refusals"],
            [
                {"code": "limit_too_small", "field": "limits.series.plan_usd"},
                {"code": "limit_too_small", "field": "limits.case.plan_usd"},
            ],
        )

    def test_carries_frozen_time_limit_in_seconds(self) -> None:
        quote = offer(stop_time={"amount": 60, "unit": "s"})
        self.assertEqual(quote["stop_time_s"], 60)

    def test_plan_cost_limit_uses_its_own_basis_and_unit(self) -> None:
        for basis, unit, amount, startable in [
            ("paid", "USD", 1, True),
            ("paid", "USD", 0, False),
            ("tariff", "USD", 31, True),
            ("tariff", "USD", 30, False),
            ("quota", "USD", 100, False),
            ("paid", "EUR", 100, False),
        ]:
            with self.subTest(basis=basis, unit=unit, amount=amount):
                quote = offer(
                    series_limits={"api_usd": 1},
                    stop_cost={"basis": basis, "unit": unit, "amount": amount},
                )
                self.assertEqual(quote["startable"], startable)
                if not startable:
                    self.assertIn(
                        "limit_conflict", {r["code"] for r in quote["refusals"]}
                    )

    def test_selectors_are_opaque_and_match_the_full_route(self) -> None:
        frozen, budget, tariff = documents()
        tariff["entries"][0]["model"] = "p/a"
        tariff["entries"].append(tariff_entry("a", operator="other"))
        quote = build_quote(frozen, budget, tariff, STAMP)
        self.assertIn({"code": "missing_tariff", "field": "a"}, quote["refusals"])

    def test_malformed_documents_raise_invalid_instead_of_quoting(self) -> None:
        mutations = [
            (lambda f, b, t: f.update(series_id="tampered"), "plan_mismatch"),
            (lambda f, b, t: b.update(parallel=True), "invalid_field"),
            (lambda f, b, t: t["entries"].append(t["entries"][0]), "duplicate_id"),
            (lambda f, b, t: t["entries"][0].update(output=-1), "invalid_field"),
        ]
        for edit, code in mutations:
            docs = documents()
            edit(*docs)
            with self.subTest(code=code):
                with self.assertRaises(Invalid) as error:
                    build_quote(*docs, STAMP)
                self.assertEqual(error.exception.issue["code"], code)

    def test_model_runs_require_capacity_for_an_in_flight_call(self) -> None:
        for name, path in (
            ("baseline", "arms.baseline"),
            ("candidate", "arms.candidate"),
            ("judging", "judging.run"),
        ):
            with self.subTest(run=name):
                with self.assertRaises(Invalid) as error:
                    offer(**{f"{name}_run": {"max_parallel_calls": 0}})
                self.assertEqual(
                    error.exception.issue,
                    {
                        "code": "invalid_field",
                        "field": f"budget.{path}.max_parallel_calls",
                    },
                )

    def test_model_free_work_allows_zero_parallel_calls(self) -> None:
        catalog, profile, plan = inputs()
        for arm in (profile["baseline"], plan["candidate"]):
            arm.update(uses_model=False, roles=[])
        plan["variable"] = {"kind": "plugin", "name": "review"}
        plan["candidate"]["plugins"]["review"]["version"] = "2"
        frozen = freeze(catalog, profile, plan, STAMP)
        _, budget, tariff = documents(
            baseline_run={"max_parallel_calls": 0},
            candidate_run={"max_parallel_calls": 0},
            judging_per=None,
        )

        quote = build_quote(frozen, budget, tariff, STAMP)
        self.assertTrue(quote["startable"], quote["refusals"])
        self.assertEqual(quote["totals"]["first_pass"]["plan_usd"], 0)

    def test_work_identity_changes_with_execution_not_series_or_series_limit(
        self,
    ) -> None:
        frozen, budget, tariff = documents()
        work = build_quote(frozen, budget, tariff, STAMP)["trials"][0]
        case = {
            key: value
            for key, value in frozen["cases"][0].items()
            if key not in ("scope", "repetition_ids")
        }
        self.assertEqual(
            work["trial_id"],
            digest(
                {
                    "stage": "work",
                    "config_sha256": frozen["arm_sha256"]["baseline"],
                    "case": case,
                    "repetition_id": "1",
                    "run": budget["arms"]["baseline"],
                }
            ),
        )
        for changes in (
            {"baseline_model": "p/a"},
            {"baseline_run": {"cap_usd": 4}},
            {"repetitions": ("different", "2")},
        ):
            with self.subTest(changes=changes):
                self.assertNotEqual(
                    work["trial_id"], offer(**changes)["trials"][0]["trial_id"]
                )
        self.assertEqual(
            work["trial_id"],
            offer(series_id="other", series_limits={"plan_usd": 20})["trials"][0][
                "trial_id"
            ],
        )

    def test_assessment_compatibility_binds_criteria_judges_and_case_inputs(
        self,
    ) -> None:
        original = offer(judging_per="case")["trials"]
        baseline, judge = original[0], original[4]
        self.assertEqual(baseline["assessment_sha256"], judge["assessment_sha256"])
        self.assertEqual(
            baseline["assessment_sha256"],
            offer(
                series_id="other", judging_per="case", series_limits={"plan_usd": 20}
            )["trials"][0]["assessment_sha256"],
        )
        for changes in (
            {"criterion_id": "different"},
            {"judging_run": {"output_tokens": 100}},
            {"repetitions": ("1", "3")},
        ):
            with self.subTest(changes=changes):
                other = offer(judging_per="case", **changes)["trials"][0]
                self.assertEqual(baseline["trial_id"], other["trial_id"])
                self.assertNotEqual(
                    baseline["assessment_sha256"], other["assessment_sha256"]
                )
        frozen, budget, tariff = documents(judging_per="case")
        budget["judging"]["roles"][0]["reasoning"] = "low"
        other = build_quote(frozen, budget, tariff, STAMP)["trials"][0]
        self.assertNotEqual(baseline["assessment_sha256"], other["assessment_sha256"])

    def test_reserves_each_billing_class_and_caps_by_all_possible_calls(self) -> None:
        frozen, budget, _ = documents()
        roles = frozen["profile"]["baseline"]["roles"] + [
            dict(frozen["candidate"]["roles"][0], role="subagent", billing_source="key")
        ]
        entries = {
            ("a", "o", "subscription"): tariff_entry("a"),
            ("b", "o", "key"): tariff_entry(
                "b", billing="api", billing_source="key", cache_read=3
            ),
        }
        run = dict(budget["arms"]["baseline"], calls=2)
        for cap in (5, None):
            with self.subTest(cap=cap):
                vector, refusals = ceiling(roles, dict(run, cap_usd=cap), entries)
                self.assertFalse(refusals)
                self.assertEqual(vector["api_usd"], Decimal("1.6"))
                self.assertEqual(vector["plan_usd"], Decimal("1.6"))
        model_free, _ = ceiling([], run, {})
        self.assertEqual(model_free["api_usd"], 0)
        self.assertEqual(model_free["plan_usd"], 0)
        self.assertEqual(model_free["calls"], 4)

    def test_quota_uses_the_most_expensive_conversion_for_a_shared_window(self) -> None:
        frozen, budget, tariff = documents()
        for entry, rate in zip(tariff["entries"], (10, 20)):
            entry["quota"] = {
                "window": "weekly",
                "source": "operator",
                "points_per_usd": rate,
            }
        tariff["entries"].append(
            tariff_entry(
                "unused",
                quota={
                    "window": "weekly",
                    "source": "operator",
                    "points_per_usd": 999,
                },
            )
        )
        quote = build_quote(frozen, budget, tariff, STAMP)
        self.assertCountEqual(
            quote["quota"],
            [
                {"window": "weekly", "source": "operator", "points": 600},
                {
                    "window": None,
                    "points": None,
                    "reason": "no_conversion",
                    "model": "p/j",
                },
            ],
        )


class CoverageTests(unittest.TestCase):
    def test_charges_own_attempts_without_charging_reuse_or_foreign_reservations(
        self,
    ) -> None:
        quote = offer()
        trials = quote["trials"]

        def run(
            index: int, state: str, cost: int, *, other: bool = False, ok: bool = True
        ) -> dict:
            return {
                "series_id": "other" if other else quote["series_id"],
                "trial_id": trials[index]["trial_id"],
                "state": state,
                "charged": dict(zero(), plan_usd=cost, attempts=1),
                "evidence_ok": ok,
            }

        snapshot = coverage(
            quote,
            [
                run(0, "completed", 2, other=True),
                run(1, "completed", 2),
                run(1, "failed", 1),
                run(2, "running", 2, other=True),
                run(3, "ambiguous", 4),
                run(4, "completed", 1, ok=False),
                run(4, "running", 2, other=True),
                run(5, "failed", 1),
                run(5, "failed", 1),
            ],
        )
        self.assertEqual(
            snapshot["trials"],
            {
                "planned": 8,
                "completed": 1,
                "reused": 1,
                "running": 1,
                "ambiguous": 1,
                "failed": 1,
                "invalid": 1,
                "missing": 3,
            },
        )
        self.assertEqual(
            [snapshot["states"][t["trial_id"]] for t in trials],
            [
                "reused",
                "completed",
                "running",
                "ambiguous",
                "invalid",
                "failed",
                "missing",
                "missing",
            ],
        )
        self.assertEqual(
            snapshot["missing"], [trials[i]["trial_id"] for i in (5, 6, 7)]
        )
        self.assertFalse(snapshot["complete"])
        self.assertEqual(
            {kind: cost["plan_usd"] for kind, cost in snapshot["costs"].items()},
            {"spent": 6, "reserved": 4, "avoided": 2, "to_finish": Decimal("3.9")},
        )
        judging = snapshot["by_stage"]["judging"]
        self.assertEqual(judging["trials"]["missing"], 3)
        self.assertEqual(judging["costs"]["spent"]["plan_usd"], 3)

    def test_completed_and_reused_results_finish_the_quote(self) -> None:
        quote = offer(judging_per=None, repetitions=("1",))
        runs = [
            {
                "series_id": sid,
                "trial_id": trial["trial_id"],
                "state": "completed",
                "charged": trial["ceiling"],
                "evidence_ok": True,
            }
            for sid, trial in zip(("other", quote["series_id"]), quote["trials"])
        ]
        snapshot = coverage(quote, runs)
        self.assertTrue(snapshot["complete"])
        self.assertFalse(snapshot["missing"])
        self.assertEqual(snapshot["costs"]["to_finish"], zero())

        runs[0]["evidence_ok"] = False
        snapshot = coverage(quote, runs)
        self.assertEqual(snapshot["states"][runs[0]["trial_id"]], "invalid")
        self.assertEqual(snapshot["costs"]["avoided"], zero())
        self.assertFalse(snapshot["complete"])
