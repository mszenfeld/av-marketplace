import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Any

from av_eval_examples import generate
from eval_budget import (
    DIMENSIONS,
    add,
    build_quote,
    ceiling,
    coverage,
    forecast,
    price_history,
    read_history,
    zero,
)
from eval_contract import Invalid, digest, freeze, loads
from eval_experiment import experiment_sha256
from test_av_eval_adapters import judge_records, linked_qa_sources, save_jsonl
from test_av_eval_contract import STAMP, configured_arm, inputs, single_arm_inputs
from test_av_eval_evidence import save, trial
from test_av_eval_experiment import KIMI, NEON, PROOF, SOL, google, profile, role, route

AUTOMATION_CONSENT = dict(PROOF, date=STAMP[:10])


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


def single_arm_documents(judging_per: str | None = None) -> tuple[dict, dict, dict, dict, dict]:
    catalog, metrics, plan = single_arm_inputs()
    plan["cases"][0]["repetition_ids"] = ["1", "2"]
    _, budget, tariff = documents(judging_per=judging_per)
    del budget["arms"]["baseline"]
    if judging_per is not None:
        judge = profile()
        judge["roles"]["judge"] = role(SOL, "openai", "codex")
        uses = ["judge"]
        plan["experiments"]["judging"] = {"profile": judge, "uses": uses}
        budget["judging"]["roles"] = configured_arm(judge, uses, plan["candidate"])["roles"]
    roles = plan["candidate"]["roles"] + (budget["judging"]["roles"] if judging_per else [])
    tariff["entries"] = [
        tariff_entry(row["requested_model"], operator=row["operator"])
        for row in roles
    ]
    return catalog, metrics, plan, budget, tariff


class QuoteTests(unittest.TestCase):
    def test_prices_a_single_arm_with_or_without_independent_judging(self) -> None:
        for per, expected_judges, expected_usd in (
            (None, 0, "11.2"), ("trial", 2, "13.8"), ("case", 1, "12.5")
        ):
            with self.subTest(per=per):
                catalog, metrics, plan, budget, tariff = single_arm_documents(per)
                frozen = freeze(catalog, metrics, plan, STAMP)
                quote = build_quote(frozen, budget, tariff, STAMP)
                self.assertTrue(quote["startable"], quote["refusals"])
                self.assertEqual(quote["counts"]["arms"], 1)
                self.assertEqual(quote["counts"]["work"], 2)
                self.assertEqual(quote["counts"]["judging"], expected_judges)
                self.assertEqual(quote["totals"]["first_pass"]["plan_usd"], Decimal(expected_usd))
                work, judges = quote["trials"][:2], quote["trials"][2:]
                self.assertEqual([(t["stage"], t["arm"]) for t in work], [("candidate", "candidate")] * 2)
                if per is None:
                    self.assertEqual(work[0]["assessment_sha256"], digest({
                        "purpose": "single_arm",
                        "metric_profile": frozen["metric_profile"],
                        "grader_version": plan["candidate"]["grader_version"],
                    }))
                    continue

                expected_deps = [[t["trial_id"]] for t in work]
                if per == "case":
                    expected_deps = [sorted(t["trial_id"] for t in work)]
                self.assertEqual([judge["depends_on"] for judge in judges], expected_deps)
                judge_identity = {
                    "experiment_sha256": experiment_sha256(plan["experiments"]["judging"]["profile"]),
                    "uses": ["judge"],
                }
                self.assertEqual(judges[0]["config_sha256"], digest({
                    "grader_version": plan["candidate"]["grader_version"],
                    "roles": budget["judging"]["roles"],
                    **judge_identity,
                }))
                for key, value in judge_identity.items():
                    self.assertEqual(judges[0][key], value)

    def test_work_identity_binds_experiment_variant_and_uses(self) -> None:
        catalog, metrics, plan, budget, tariff = single_arm_documents()
        first = freeze(catalog, metrics, plan, STAMP)
        first_trial = build_quote(first, budget, tariff, STAMP)["trials"][0]
        self.assertEqual(first_trial["config_sha256"], digest({
            **plan["candidate"],
            "experiment_sha256": first_trial["experiment_sha256"],
            "uses": ["default"],
        }))

        plan["series_id"] = "fast"
        entry = plan["experiments"]["candidate"]
        entry["profile"]["routes"]["claude"]["variant"] = "fast"
        second = freeze(catalog, metrics, plan, STAMP)
        second_trial = build_quote(second, budget, tariff, STAMP)["trials"][0]
        self.assertEqual(first["arm_sha256"], second["arm_sha256"])
        self.assertNotEqual(first_trial["trial_id"], second_trial["trial_id"])
        self.assertNotEqual(first_trial["config_sha256"], second_trial["config_sha256"])

        entry["uses"] = ["default", "plan"]
        plan["candidate"] = configured_arm(entry["profile"], entry["uses"], plan["candidate"])
        before = build_quote(freeze(catalog, metrics, plan, STAMP), budget, tariff, STAMP)
        entry["uses"].reverse()
        after = build_quote(freeze(catalog, metrics, plan, STAMP), budget, tariff, STAMP)
        self.assertNotEqual(before["trials"][0]["trial_id"], after["trials"][0]["trial_id"])

    def test_experiment_judging_cannot_use_unfrozen_or_mismatched_policy(self) -> None:
        catalog, metrics, plan, budget, tariff = single_arm_documents("case")
        entry = plan["experiments"].pop("judging")
        with self.assertRaisesRegex(Invalid, "missing_experiment"):
            build_quote(freeze(catalog, metrics, plan, STAMP), budget, tariff, STAMP)

        plan["experiments"]["judging"] = entry
        budget["judging"]["roles"][0]["reasoning"] = "max"
        with self.assertRaisesRegex(Invalid, "experiment_mismatch"):
            build_quote(freeze(catalog, metrics, plan, STAMP), budget, tariff, STAMP)

    def test_restricted_work_models_require_experiments_at_pricing(self) -> None:
        for baseline, candidate in ((NEON, "b"), ("a", KIMI)):
            with self.subTest(baseline=baseline, candidate=candidate):
                frozen, budget, tariff = documents(
                    baseline_model=baseline, candidate_model=candidate
                )
                with self.assertRaisesRegex(Invalid, r"missing_experiment: plan\.experiments"):
                    build_quote(frozen, budget, tariff, STAMP)

    def test_known_moonshot_judge_requires_an_experiment_even_without_provider_prefix(self) -> None:
        frozen, budget, tariff = documents()
        model = "k3.2-flash"
        budget["judging"]["roles"][0]["requested_model"] = model
        tariff["entries"].append(tariff_entry(model))

        with self.assertRaisesRegex(Invalid, r"missing_experiment: plan\.experiments"):
            build_quote(frozen, budget, tariff, STAMP)

    def test_public_only_routes_and_automation_are_checked_before_pricing(self) -> None:
        for group in ("candidate", "judging"):
            for model, producer, channel in (
                (NEON, "google", google()),
                (KIMI, "moonshot", route(
                    "kimi-code", "api.kimi.com", "moonshot", data_scope="public_only",
                    automation_consent=AUTOMATION_CONSENT,
                )),
            ):
                with self.subTest(group=group, model=model):
                    catalog, metrics, plan, budget, tariff = single_arm_documents(
                        "trial" if group == "judging" else None
                    )
                    catalog["cases"][0]["consent"] = "local_only"
                    entry = plan["experiments"][group]
                    experiment = entry["profile"]
                    experiment["routes"]["restricted"] = channel.copy()
                    experiment["roles"][entry["uses"][0]] = role(model, producer, "restricted")
                    arm = configured_arm(experiment, entry["uses"], plan["candidate"])
                    if group == "judging":
                        budget["judging"]["roles"] = arm["roles"]
                    else:
                        plan["candidate"] = arm
                    with self.assertRaisesRegex(Invalid, "private_input"):
                        build_quote(freeze(catalog, metrics, plan, STAMP), budget, tariff, STAMP)
                    if model == KIMI:
                        catalog["cases"][0]["consent"] = "public"
                        del experiment["routes"]["restricted"]["automation_consent"]
                        with self.assertRaisesRegex(Invalid, "automation_not_permitted"):
                            build_quote(freeze(catalog, metrics, plan, STAMP), budget, tariff, STAMP)

    def test_pricing_rejects_automation_consent_dated_after_quote(self) -> None:
        catalog, metrics, plan, budget, tariff = single_arm_documents()
        entry = plan["experiments"]["candidate"]
        experiment = entry["profile"]
        experiment["routes"]["kimi"] = route(
            "kimi-code", "api.kimi.com", "moonshot", data_scope="public_only",
            automation_consent=dict(AUTOMATION_CONSENT, date="2026-01-02"),
        )
        experiment["roles"]["default"] = role(KIMI, "moonshot", "kimi")
        plan["candidate"] = configured_arm(experiment, entry["uses"], plan["candidate"])
        tariff["entries"] = [tariff_entry(KIMI, operator="moonshot")]
        consent_day = "2026-01-02T00:00:00Z"
        frozen = freeze(catalog, metrics, plan, consent_day)

        with self.assertRaisesRegex(
            Invalid, r"automation_not_permitted: experiment\.routes\.kimi\.automation_consent\.date"
        ):
            build_quote(frozen, budget, tariff, STAMP)

        quote = build_quote(frozen, budget, tariff, consent_day)
        self.assertTrue(quote["startable"], quote["refusals"])

    def test_private_cases_reject_public_only_bindings_outside_uses(self) -> None:
        for group, name in (("roles", "plan"), ("agents", "qa:test-planner")):
            with self.subTest(group=group):
                catalog, metrics, plan, budget, tariff = single_arm_documents()
                catalog["cases"][0]["consent"] = "local_only"
                experiment = plan["experiments"]["candidate"]["profile"]
                experiment["routes"]["restricted"] = route(
                    "kimi-code", "api.kimi.com", "moonshot", data_scope="public_only",
                    automation_consent=AUTOMATION_CONSENT,
                )

                # A route without any binding cannot receive case input.
                quote = build_quote(freeze(catalog, metrics, plan, STAMP), budget, tariff, STAMP)
                self.assertTrue(quote["startable"], quote["refusals"])

                experiment[group][name] = role(KIMI, "moonshot", "restricted")
                with self.assertRaisesRegex(Invalid, "private_input"):
                    build_quote(freeze(catalog, metrics, plan, STAMP), budget, tariff, STAMP)

    def test_existing_synthetic_example_quote_and_trial_identities_are_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            generate(root)
            series = loads((root / "bundle.json").read_bytes())["series"][0]
            frozen = loads((root / series["frozen_plan"]["path"]).read_bytes())
            budget = loads((root / "budget.json").read_bytes())
            tariff = loads((root / "tariff.json").read_bytes())
            quote = build_quote(frozen, budget, tariff, frozen["frozen_at"])
        self.assertEqual(frozen["plan_sha256"], "3186c85741b53bd98d472563c52cfb0539f2c18c1a78b467b6dce6f95a289380")
        self.assertEqual(quote["quote_sha256"], "81ee2cfe67401977d4cb0e7bd3abda34a9d3db927a96cb815a49bce4ef70b7c8")
        self.assertEqual(quote["trials"][0]["trial_id"], "7deb59cd6e6b32cb8b14eaf4edd702fc7482679b12e7e73965517e3d95066a72")
        self.assertEqual(quote["trials"][0]["assessment_sha256"], "12b7c2a63a666047e1697c20013799859ff322d40afd43442e79ab8bcbb9d750")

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
            for field in ("max_parallel_calls", "context_tokens", "output_tokens"):
                with self.subTest(run=name, field=field):
                    with self.assertRaises(Invalid) as error:
                        offer(**{f"{name}_run": {field: 0}})
                    self.assertEqual(
                        error.exception.issue,
                        {"code": "invalid_field", "field": f"budget.{path}.{field}"},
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

    def test_single_repetition_has_same_identity_for_both_judging_modes(self) -> None:
        per_trial = offer(repetitions=("1",), judging_per="trial")["trials"]
        per_case = offer(repetitions=("1",), judging_per="case")["trials"]
        self.assertEqual(
            [(trial["trial_id"], trial["assessment_sha256"]) for trial in per_trial],
            [(trial["trial_id"], trial["assessment_sha256"]) for trial in per_case],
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

    def test_ceiling_uses_uncached_input_when_it_has_the_highest_rate(self) -> None:
        frozen, budget, _ = documents()
        roles = frozen["profile"]["baseline"]["roles"]
        entries = {("a", "o", "subscription"): tariff_entry("a", input=4)}
        vector, _ = ceiling(roles, budget["arms"]["baseline"], entries)
        self.assertEqual(vector["plan_usd"], 6)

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


def source(adapter: str, name: str, **extra: object) -> dict:
    return {"adapter": adapter, "root": "r", "path": name, "consent": "public", **extra}


def bundle(series_id: str, sources: list[dict]) -> dict:
    return {
        "kind": "bundle",
        "schema_version": 1,
        "series": [{"series_id": series_id, "sources": sources}],
    }


class HistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.frozen, _, _ = documents()

    def history(self, sources: list[dict]) -> dict:
        (entry,) = read_history(
            bundle(self.frozen["series_id"], sources), {"r": self.root}
        )
        return entry

    def native_source(self, record: dict) -> dict:
        ref = save(self.root, record["attempt_id"] + ".json", record)
        return source("native", ref["path"], sha256=ref["sha256"])

    def review_source(self, run_id: str, rep: int = 1, **facts: object) -> dict:
        folder = f"results/{run_id}"
        (self.root / folder).mkdir(parents=True)
        (self.root / "cases").mkdir(exist_ok=True)
        save(self.root, "cases/test.json", {"id": "test"})
        save(
            self.root,
            f"{folder}/meta.json",
            {
                "run_id": run_id,
                "case": "test",
                "rep": rep,
                "arm": {"sha": "b" * 40, "plugin_version": "1"},
                "cost_usd": 2,
                "wall_s": 10 * rep,
                "started": STAMP,
                "series": self.frozen["series_id"],
                "is_error": False,
                "facts": {"harness": {"name": "omp", "version": "1"}, **facts},
            },
        )
        save(
            self.root,
            f"{folder}/judged.json",
            {
                "run_id": run_id,
                "important_found": [],
                "important_total": 0,
                "km_found": 0,
                "km_total": 0,
                "false_alarms": 0,
                "harmful_fix": False,
            },
        )
        return source("review", folder)

    def test_prices_observed_grid_with_one_missing_cell(self) -> None:
        sources = []
        for case, rep in (("first", "1"), ("first", "2"), ("second", "1")):
            record = trial(self.root, self.frozen, rep=rep, name=f"{case}-{rep}")
            sources.append(self.native_source(dict(record, case_id=case)))
        price = price_history(self.history(sources))
        self.assertEqual(price["basis"], "observed_grid")
        self.assertEqual(
            [
                price[k]
                for k in ("cases", "arms", "repetitions", "completed", "expected")
            ],
            [2, 1, 2, 3, 4],
        )
        self.assertEqual(price["missing"], [(("", "second", "1"), "candidate", "2")])
        self.assertEqual(price["state"], "incomplete")
        self.assertEqual(price["judging"], {"state": "not_recorded"})

    def test_missing_proofs_keep_grid_and_only_withhold_dependent_charges(self) -> None:
        for proof, work_cost in (("input", 4), ("execution", 2)):
            with self.subTest(proof=proof):
                second_input = save(self.root, "second-input", {"file": 1})
                sources = []
                missing_files = set()
                for case in ("first", "second"):
                    for rep in ("1", "2"):
                        record = trial(
                            self.root, self.frozen, rep=rep, name=f"{case}-{rep}"
                        )
                        record["case_id"] = case
                        if case == "second":
                            record["evidence"]["input"] = second_input
                            missing_files.add(
                                self.root / record["evidence"][proof]["path"]
                            )
                        sources.append(self.native_source(record))
                for path in missing_files:
                    path.unlink()

                price = price_history(self.history(sources))
                self.assertEqual(
                    (price["cases"], price["completed"], price["expected"]), (2, 4, 4)
                )
                self.assertEqual(price["missing"], [])
                self.assertEqual(price["costs"][0]["scopes"], {"work": work_cost})
                self.assertCountEqual(
                    [(i["code"], i["proof"], i["attempt_id"]) for i in price["issues"]],
                    [
                        ("evidence_missing", proof, aid)
                        for aid in ("second-1", "second-2")
                    ],
                )
                self.assertEqual(price["state"], "incomplete")

    def test_linked_sources_count_each_attempt_and_charge_once(self) -> None:
        sources = linked_qa_sources(self.root, self.frozen)
        price = price_history(self.history(sources))
        self.assertEqual(price["expected"], 2)
        self.assertEqual(price["completed"], 2)
        self.assertEqual(price["costs"][0]["scopes"], {"work": 2})
        self.assertEqual(price["state"], "complete")

    def test_linked_and_native_arms_cover_the_same_case(self) -> None:
        baseline, _ = linked_qa_sources(self.root, self.frozen)
        archive = self.root / baseline["path"]
        first = json.loads(archive.read_bytes().splitlines()[0])
        ref = save_jsonl(self.root, baseline["path"], [first])
        record_path = baseline["attempt_ref"]["path"]
        record = json.loads((self.root / record_path).read_bytes())
        record["evidence"]["execution"]["sha256"] = ref["sha256"]
        baseline["attempt_ref"] = save(self.root, record_path, record)
        candidate = trial(self.root, self.frozen, name="native-candidate")
        price = price_history(self.history([baseline, self.native_source(candidate)]))

        self.assertEqual(
            (price["cases"], price["completed"], price["expected"]), (1, 2, 2)
        )
        self.assertEqual(price["state"], "complete")
        self.assertEqual(price["missing"], [])

    def test_conflicting_charge_is_not_priced_but_other_sources_are_read(self) -> None:
        first = trial(self.root, self.frozen, rep="1")
        second = trial(self.root, self.frozen, rep="2")
        second["charges"][0].update(
            charge_id=first["charges"][0]["charge_id"], amount=2
        )
        price = price_history(
            self.history(
                [
                    self.native_source(first),
                    source("qa", "missing"),
                    self.native_source(second),
                ]
            )
        )
        self.assertEqual(price["completed"], 2)
        self.assertFalse(price["costs"])
        self.assertCountEqual(
            [(i["code"], i["field"], i.get("attempt_id")) for i in price["issues"]],
            [
                ("identity_conflict", "charge_id", "candidate-2"),
                ("evidence_missing", "evidence.path", None),
                ("missing_field", "charges", "candidate-1"),
            ],
        )
        self.assertEqual(price["state"], "incomplete")

    def test_disputed_ledger_amount_does_not_remove_completed_run_or_time(self) -> None:
        review = self.review_source("one", model_usage={"a": {}})
        self.review_source("two", rep=2, model_usage={"a": {}})
        save_jsonl(
            self.root,
            "ledger",
            [
                {"run_id": "one", "event": "end", "cost_usd": 2},
                {"run_id": "two", "event": "end", "cost_usd": 3},
            ],
        )
        entry = self.history([dict(review, ledger="ledger")])
        price = price_history(entry)
        self.assertEqual((price["completed"], price["expected"]), (2, 2))
        self.assertEqual(price["costs"][0]["scopes"], {"work": 2})
        disputed = next(row for row in entry["rows"] if row["run_id"] == "two")
        self.assertEqual(disputed["charges"], [])
        self.assertIn(
            {
                "code": "identity_conflict",
                "field": "ledger.cost_usd",
                "attempt_id": disputed["attempt_id"],
            },
            price["issues"],
        )
        self.assertEqual(price["state"], "incomplete")

        quote = offer(judging_per=None, repetitions=("1",))
        done = {quote["trials"][1]["trial_id"]}
        self.assertEqual(forecast(quote, done, [entry])["expected_s"], 15)

    def test_foreign_archive_judgment_does_not_remove_work(self) -> None:
        review = self.review_source("one", model_usage={"a": {}})
        save(self.root, "results/one/judged.json", {"run_id": "foreign"})
        price = price_history(self.history([review]))
        self.assertEqual((price["completed"], price["expected"]), (1, 1))
        self.assertEqual(price["costs"][0]["scopes"], {"work": 2})
        self.assertEqual(price["state"], "incomplete")
        self.assertEqual(
            [
                (issue["code"], issue["field"], issue["proof"])
                for issue in price["issues"]
            ],
            [("source_mismatch", "judged.run_id", "judgment")],
        )

    def test_work_without_a_charge_is_incomplete_even_with_full_coverage(self) -> None:
        work = trial(self.root, self.frozen)
        work["charges"] = []
        entry = self.history([self.native_source(work)])
        price = price_history(entry)
        self.assertEqual(price["completed"], price["expected"])
        self.assertEqual(
            price["issues"],
            [
                {
                    "code": "missing_field",
                    "field": "charges",
                    "attempt_id": "candidate-1",
                }
            ],
        )
        self.assertEqual(entry["issues"], [])
        self.assertEqual(price["state"], "incomplete")

    def test_judging_charge_does_not_cover_work(self) -> None:
        work = trial(self.root, self.frozen)
        work["charges"][0].update(scope="judging", evidence="judgment")
        price = price_history(self.history([self.native_source(work)]))
        self.assertEqual((price["completed"], price["expected"]), (1, 1))
        self.assertEqual(
            price["issues"],
            [
                {
                    "code": "missing_field",
                    "field": "charges",
                    "attempt_id": "candidate-1",
                }
            ],
        )
        self.assertEqual(price["costs"][0]["scopes"], {"judging": 1})
        self.assertEqual(price["state"], "incomplete")

    def test_judge_only_history_is_incomplete(self) -> None:
        save_jsonl(self.root, "judge", judge_records())
        price = price_history(self.history([source("judge_session", "judge")]))

        self.assertEqual(price["expected"], 0)
        self.assertEqual(price["costs"][0]["scopes"], {"judging": Decimal("0.40")})
        self.assertEqual(price["state"], "incomplete")

    def test_qa_preflight_is_priced_separately_and_outside_the_grid(self) -> None:
        qa = {
            "agent": "be",
            "selector": "model",
            "resolved_model": "model",
            "wall_s": 1,
            "elapsed_s": 1,
            "tokens": 1,
            "n": 1,
            "k": 1,
            "accepted": True,
            "timeout": False,
            "format_ok": True,
            "disqualified": False,
            "points": 1,
            "model_ok": True,
            "cost_usd": 2,
        }
        save_jsonl(self.root, "qa", [qa, dict(qa, n=0, agent="fe", cost_usd=1)])
        save_jsonl(self.root, "judge", judge_records())
        price = price_history(
            self.history([source("qa", "qa"), source("judge_session", "judge")])
        )
        self.assertEqual(price["completed"], 1)
        self.assertEqual(price["expected"], 1)
        self.assertEqual(price["state"], "complete")
        self.assertEqual(price["judging"], {"state": "measured", "transcripts": 1})
        self.assertEqual(
            price["costs"][0]["scopes"],
            {"setup": 1, "work": 2, "judging": Decimal("0.40")},
        )

    def test_same_case_id_in_two_versions_and_two_sets_counts_separately(self) -> None:
        sources = []
        for version in ("1", "2"):
            record = trial(self.root, self.frozen, name=f"version-{version}")
            record["case_version"] = version
            sources.append(self.native_source(record))
        for name, cost in (("x", "0.07"), ("y", "0.08")):
            (self.root / name).write_text(
                "task,arm,rep,attempt,valid,cost_total_usd,wall_min,planted_found,accepted\n"
                f"test,candidate,1,1,True,{cost},1.5,2,True\n"
            )
            sources.append(source("slow_bench", name, source_id=name))
        price = price_history(self.history(sources))
        self.assertEqual(price["completed"], 4)
        self.assertEqual(price["cases"], 4)

    def test_misfiled_native_and_linked_attempts_cannot_fill_history(self) -> None:
        for linked in (False, True):
            with self.subTest(linked=linked):
                foreign = dict(self.frozen, series_id="another")
                if linked:
                    sources = linked_qa_sources(self.root, foreign)
                else:
                    sources = [self.native_source(trial(self.root, foreign))]
                entry = self.history(sources)
                self.assertFalse(entry["rows"])
                self.assertTrue(entry["issues"])
                self.assertEqual(
                    {(i["code"], i["field"]) for i in entry["issues"]},
                    {("source_mismatch", "attempt.series_id")},
                )
                self.assertEqual(price_history(entry)["state"], "incomplete")

    def test_completed_archive_with_disputed_source_contributes_no_cost_or_time(
        self,
    ) -> None:
        (self.root / "cases").mkdir()
        (self.root / "results" / "bad").mkdir(parents=True)
        save(self.root, "cases/test.json", {"id": "another"})
        save(
            self.root,
            "results/bad/meta.json",
            {
                "run_id": "bad",
                "case": "test",
                "rep": 1,
                "arm": {"sha": "b" * 40, "plugin_version": "1"},
                "cost_usd": 2,
                "wall_s": 7,
                "started": STAMP,
                "is_error": False,
                "facts": {
                    "harness": {"name": "omp", "version": "1"},
                    "model_usage": {"a": {}},
                },
            },
        )
        entry = self.history([source("review", "results/bad")])
        self.assertIn(
            ("source_mismatch", "case.id"),
            [(i["code"], i["field"]) for i in entry["issues"]],
        )
        self.assertFalse(price_history(entry)["costs"])
        quote = offer(judging_per=None, repetitions=("1",))
        done = {quote["trials"][1]["trial_id"]}
        self.assertEqual(forecast(quote, done, [entry])["reason"], "no_comparable_runs")

    def timed_history(
        self,
        seconds: tuple[int, ...] = (100, 200, 300),
        *,
        edition: str = "omp",
        case_id: str = "test",
    ) -> list[dict]:
        sources = []
        for arm in ("baseline", "candidate"):
            for rep, span in enumerate(seconds, 1):
                record = trial(self.root, self.frozen, arm, str(rep))
                record.update(
                    case_id=case_id,
                    started_at=STAMP,
                    ended_at=f"2026-01-01T00:{span // 60:02}:{span % 60:02}Z",
                    visible_at=None,
                )
                record["observed"]["edition"] = edition
                sources.append(self.native_source(record))
        save_jsonl(self.root, "judge", judge_records())
        sources.append(source("judge_session", "judge"))
        return [self.history(sources)]

    def test_forecast_schedules_measured_work_and_judging(self) -> None:
        quote = offer()
        history = self.timed_history()
        prediction = forecast(quote, set(), history)
        self.assertEqual(prediction["state"], "estimated")
        self.assertEqual(
            [prediction[k] for k in ("low_s", "expected_s", "high_s")],
            [300, 500, 700],
        )
        self.assertEqual(
            prediction["basis"], {"same_case": 4, "other_cases": 0, "judging": 4}
        )
        self.assertEqual(prediction["trials"], 8)
        self.assertEqual(prediction["samples"], 7)
        self.assertEqual(prediction["observed_from"], STAMP)
        self.assertEqual(prediction["observed_to"], "2026-01-01T00:05:00Z")
        self.assertEqual(
            {s["adapter"] for s in prediction["sources"]}, {"native", "judge_session"}
        )
        done = {t["trial_id"] for t in quote["trials"][:2]}
        self.assertEqual(forecast(quote, done, history)["expected_s"], 300)

    def test_forecast_falls_back_to_other_cases_for_the_same_model(self) -> None:
        prediction = forecast(offer(), set(), self.timed_history(case_id="other"))
        self.assertEqual(prediction["expected_s"], 500)
        self.assertEqual(
            prediction["basis"], {"same_case": 0, "other_cases": 4, "judging": 4}
        )

    def test_forecast_separates_judges_and_claude_code_from_omp_work(self) -> None:
        save_jsonl(self.root, "judge", judge_records(model="work"))
        quote = offer(baseline_model="p/work", judging_per=None)
        only_judge = [self.history([source("judge_session", "judge")])]
        baseline = [t["trial_id"] for t in quote["trials"] if t["arm"] == "baseline"]
        other = {t["trial_id"] for t in quote["trials"] if t["arm"] == "candidate"}
        self.assertEqual(
            forecast(quote, other, only_judge),
            {
                "state": "no_estimate",
                "reason": "no_comparable_runs",
                "uncovered": baseline,
            },
        )
        quote = offer()
        prediction = forecast(quote, set(), self.timed_history(edition="claude"))
        self.assertEqual(prediction["reason"], "no_comparable_runs")
        self.assertEqual(
            prediction["uncovered"], [t["trial_id"] for t in quote["trials"][:4]]
        )

    def test_forecast_without_history_lists_every_pending_trial(self) -> None:
        quote = offer()
        first, *pending = quote["trials"]
        self.assertEqual(
            forecast(quote, {first["trial_id"]}, []),
            {
                "state": "no_estimate",
                "reason": "no_history",
                "uncovered": [t["trial_id"] for t in pending],
            },
        )

    def test_forecast_distinguishes_unknown_usage_from_model_free_work(self) -> None:
        catalog, profile, plan = inputs()
        for arm in (profile["baseline"], plan["candidate"]):
            arm.update(uses_model=False, roles=[])
        plan["variable"] = {"kind": "plugin", "name": "review"}
        plan["candidate"]["plugins"]["review"]["version"] = "2"
        frozen = freeze(catalog, profile, plan, STAMP)
        _, budget, tariff = documents(judging_per=None)
        quote = build_quote(frozen, budget, tariff, STAMP)

        review = self.review_source("one")
        self.assertEqual(
            forecast(quote, set(), [self.history([review])]),
            {
                "state": "no_estimate",
                "reason": "no_comparable_runs",
                "uncovered": [t["trial_id"] for t in quote["trials"]],
            },
        )

        work = trial(self.root, frozen)
        work["usage"] = None
        work["observed"]["edition"] = "omp"
        entry = self.history([review, self.native_source(work)])
        prediction = forecast(quote, set(), [entry])
        self.assertEqual(
            (prediction["state"], prediction["expected_s"]), ("estimated", 2)
        )

    def test_forecast_uses_only_exact_routes_and_prefers_same_case_wall_time(
        self,
    ) -> None:
        quote = offer(judging_per=None)
        history = self.timed_history((100,))
        entry = history[0]
        baseline = next(row for row in entry["rows"] if row["arm"] == "baseline")
        baseline.update(ended_at=None, wall_s=70, elapsed_s=80)
        entry["rows"].extend(
            [
                dict(baseline, case_id="other", wall_s=900),
                dict(baseline, model_status="substituted", wall_s=900),
                dict(baseline, preflight=True, wall_s=900),
                dict(
                    baseline,
                    adapter="review",
                    usage={"a": {}, "helper": {}},
                    wall_s=900,
                ),
            ]
        )
        done = {t["trial_id"] for t in quote["trials"] if t["arm"] == "candidate"}
        self.assertEqual(forecast(quote, done, history)["expected_s"], 70)
        del baseline["wall_s"]
        self.assertEqual(forecast(quote, done, history)["expected_s"], 80)

    def test_case_judging_waits_for_both_repetitions(self) -> None:
        history = self.timed_history((100,))
        for row in history[0]["rows"]:
            if row["arm"] == "candidate":
                row["ended_at"] = "2026-01-01T00:05:00Z"
        quote = offer(judging_per="case")
        prediction = forecast(quote, set(), history)
        self.assertEqual(prediction["expected_s"], 550)
