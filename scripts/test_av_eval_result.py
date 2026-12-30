import json
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

from eval_baseline import approve, switch
from eval_budget import build_quote
from eval_contract import Invalid, case_sha256, digest, freeze
from eval_ledger import Ledger
from eval_result import build_candidate, build_result
from test_av_eval_baseline import (
    APPROVED, FE_TARGET, WITHDRAWN, comparison_bundle, registered_comparison,
)
from test_av_eval_calibration import TARGET
from test_av_eval_budget import single_arm_documents, tariff_entry
from test_av_eval_contract import (
    CLI,
    STAMP,
    configured_arm,
    inputs,
    role_comparison_inputs,
    single_arm_inputs,
    tester_execution_inputs,
)
from test_av_eval_evidence import save, trial
from test_av_eval_experiment import KIMI, proc, role, route, telemetry
from test_av_eval_ledger import (
    actual_routes,
    audit_bundle,
    audited_record,
    file_result,
    period,
    settings,
    settlement,
    stamp,
    work,
)


class BaselineCandidateTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.roots = {"r": self.root}

    def test_calibration_replays_audits_and_preserves_a_failed_attempts_cost(self) -> None:
        catalog, metrics, plan, budget, tariff = single_arm_documents()
        plan["cases"][0]["repetition_ids"] = ["1", "2", "3"]
        frozen = freeze(catalog, metrics, plan, STAMP)
        parts = (frozen, budget, tariff)
        quote = build_quote(*parts, STAMP)
        ledger = Ledger(self.root / "ledger.sqlite3")
        ledger.set_period(period(), STAMP)
        cap = quote["totals"]["maximum"]
        ledger.approve(*parts, cap["api_usd"], cap["plan_usd"], "approved", STAMP)

        def settle_rep(rep: str, outcome: str, response: dict | None = None) -> dict:
            item = work(quote, rep=rep)
            start = 1 + (int(rep) - 1) * 3
            grant = ledger.claim(
                "run", item["trial_id"], settings(parts, item), 100, "test", stamp(start)
            )
            record = audited_record(
                self.root, frozen, item, grant, outcome=outcome,
                response=response, forged=True, start=start,
            )
            self.assertNotIn("quality_baseline_id", record)
            reply = ledger.settle(
                settlement(grant, actual_routes(parts, item), status="completed",
                           result=file_result(self.root, record)),
                stamp(start + 2),
            )
            self.assertEqual(reply["state"], "failed" if response else "completed")
            return record

        records = [settle_rep("1", "success"), settle_rep("2", "failure")]
        without_third = build_candidate(audit_bundle(self.root, frozen, records), self.roots)
        records.append(settle_rep("3", "success", {"fallback": True}))
        stop = ledger.status("run", stamp(10))["bundle_stop_reason"]
        bundle = audit_bundle(self.root, frozen, records, stop)
        result = build_candidate(bundle, self.roots)
        self.assertEqual((result["kind"], result["approved"], result["release"]),
                         ("baseline_candidate", False, "not_applicable"))
        self.assertEqual(result["profile"], metrics)
        self.assertEqual(result["attempts"], 3)
        self.assertEqual(result["reliability"]["disqualified"], 1)
        for calibration in (result, without_third):
            with self.subTest(disqualified=calibration["reliability"]["disqualified"]):
                metric = calibration["metrics"]["success_rate"]
                self.assertEqual((metric["state"], metric["expected"]), ("partial", 3))
                self.assertEqual(metric["reason"], "missing_repetition")
                self.assertEqual((metric["value"], metric["denominator"]), (Decimal("0.5"), 2))
                self.assertEqual(calibration["coverage"], {
                    "expected": 3, "completed": 2,
                    "missing_required": [("candidate", "test", "1", "3")],
                })
        self.assertEqual(result["candidate"], frozen["candidate"])
        self.assertEqual(result["experiment"], {
            **frozen["experiments"]["candidate"],
            "experiment_sha256": work(quote)["experiment_sha256"],
        })
        self.assertEqual(result["costs"][0]["total"], 3)
        with self.assertRaisesRegex(Invalid, "single_arm"):
            build_result(bundle, self.roots, None)

    def test_candidate_work_cost_keeps_quota_windows_separate(self) -> None:
        frozen = freeze(*single_arm_inputs(), STAMP)
        record = audited_record(
            self.root, frozen, {"stage": "candidate", "arm": "candidate", "repetition_ids": ["1"]},
            {"run_id": "quota"},
        )
        charge, = record["charges"]
        record["charges"] = [
            dict(charge, charge_id=f"quota-{window}", basis="quota", unit="percent", window=window, amount=amount)
            for window, amount in (("5h", 10), ("week", 2))
        ]

        result = build_candidate(audit_bundle(self.root, frozen, [record]), self.roots)
        self.assertEqual(result["units"][0]["work_cost"], [
            {"basis": "quota", "unit": "percent", "window": "5h", "amount": 10},
            {"basis": "quota", "unit": "percent", "window": "week", "amount": 2},
        ])

    def test_candidate_keeps_retry_exhaustion_and_unattempted_repetitions_separate(self) -> None:
        catalog, profile, plan, _, _ = single_arm_documents()
        catalog["families"][0]["split"] = plan["split"] = "holdout"
        plan["baseline_gates_sha256"] = digest("gates")
        plan["cases"][0]["repetition_ids"] = ["12", "1", "3", "2"]
        frozen = freeze(catalog, profile, plan, STAMP)
        records = []
        for rep, starts, statuses in (
            ("1", (1, 4), ("timeout", "completed")),
            ("2", (1, 4), ("timeout", "timeout")),
            ("3", (1,), ("timeout",)),
        ):
            previous = None
            for index, (start, status) in enumerate(zip(starts, statuses), 1):
                key = f"{rep}-{index}"
                record = audited_record(
                    self.root, frozen, {"stage": "candidate", "arm": "candidate",
                                        "repetition_ids": [rep]},
                    {"run_id": key}, start=start,
                )
                record.update(execution_status=status, retry_of=previous)
                if status != "completed":
                    record["visible_at"] = None
                    for proof in ("output", "judgment"):
                        del record["evidence"][proof]
                records.append(record)
                previous = record["attempt_id"]

        result = build_candidate(audit_bundle(self.root, frozen, records), self.roots)
        self.assertEqual(result["metric_profile_id"], frozen["metric_profile_id"])
        self.assertEqual(result["metric_profile"], frozen["metric_profile"])
        self.assertEqual(result["stop"], frozen["stop"])
        self.assertEqual(result["baseline_gates_sha256"], plan["baseline_gates_sha256"])
        self.assertEqual(result["cases"][0]["case_sha256"], case_sha256(frozen["cases"][0]))
        self.assertEqual((result["split"], result["started_at"], result["ended_at"]),
                         ("holdout", STAMP, stamp(10)))
        self.assertEqual([
            (u["repetition_id"], u["outcome"], u["unfinished"], u["attempt_count"], u["exhausted"])
            for u in result["units"]
        ], [
            ("1", "success", True, 2, False), ("2", "unknown", True, 2, True),
            ("3", "unknown", True, 1, False), ("12", "unknown", True, 0, False),
        ])
        self.assertEqual(result["units"][0]["wait_s"], 5)
        self.assertEqual(result["units"][0]["work_cost"], [
            {"basis": "tariff", "unit": "USD", "amount": 2},
        ])

    def test_calibration_candidate_does_not_treat_exhausted_losses_as_a_stop_gap(self) -> None:
        catalog, profile, plan = single_arm_inputs()
        plan["stop"]["max_attempts_per_repetition"] = 1
        frozen = freeze(catalog, profile, plan, STAMP)
        record = trial(self.root, frozen)
        record.update(execution_status="timeout", visible_at=None)
        for proof in ("output", "judgment"):
            del record["evidence"][proof]

        bundle = audit_bundle(self.root, frozen, [record], "incomplete")
        candidate = build_candidate(bundle, self.roots)

        self.assertEqual({gap["code"] for gap in candidate["gaps"]}, {"missing_repetition"})
        self.assertTrue(candidate["units"][0]["exhausted"])

    def test_candidate_does_not_count_an_open_attempt_at_the_limit_as_exhausted(self) -> None:
        catalog, profile, plan = single_arm_inputs()
        plan["stop"]["max_attempts_per_repetition"] = 1
        frozen = freeze(catalog, profile, plan, STAMP)
        record = trial(self.root, frozen)
        record.update(execution_status="interrupted", ended_at=None, visible_at=None)
        for proof in ("output", "judgment"):
            del record["evidence"][proof]
        bundle = audit_bundle(self.root, frozen, [record])
        bundle["series"][0]["ended_at"] = None

        unit, = build_candidate(bundle, self.roots)["units"]

        self.assertEqual(
            (unit["attempt_count"], unit["outcome"], unit["unfinished"], unit["exhausted"]),
            (1, "unknown", True, False),
        )

    def _execution_candidate(
        self, frozen: dict, raw: dict, *, run_id: str = "tester", status: str = "completed",
    ) -> dict:
        record = audited_record(
            self.root, frozen, {"stage": "candidate", "arm": "candidate",
                                "repetition_ids": ["1"]},
            {"run_id": run_id}, raw=raw,
        )
        if status != "completed":
            record.update(execution_status=status, visible_at=None)
            for proof in ("output", "judgment"):
                del record["evidence"][proof]

        result = build_candidate(audit_bundle(self.root, frozen, [record]), self.roots)
        unit, = result["units"]
        return unit

    def test_candidate_uses_exact_audited_agent_and_launch_mode(self) -> None:
        catalog, profile, plan = tester_execution_inputs()
        settings = plan["experiments"]["candidate"]["profile"]
        frozen = freeze(catalog, profile, plan, STAMP)
        for agent, mode, outcome in (
            ("qa:fe-tester", "automated", "success"),
            ("qa:be-tester", "automated", "unknown"),
            ("qa:fe-tester", "manual", "unknown"),
        ):
            with self.subTest(agent=agent, mode=mode):
                raw = telemetry(settings, proc(agent="tester"))
                raw["processes"][0]["agent"] = agent
                raw["execution_mode"] = mode
                del raw["responses"][0]["error"]
                run_id = f"{agent}-{mode}".replace(":", "-")
                unit = self._execution_candidate(frozen, raw, run_id=run_id)
                self.assertEqual(unit["outcome"], outcome)
                self.assertEqual(unit["disqualified"], outcome == "unknown")
                if outcome == "success":
                    self.assertEqual(unit["execution"], plan["execution"])

    def test_completed_attempt_requires_a_response_from_the_exact_agent(self) -> None:
        catalog, profile, plan = tester_execution_inputs()
        experiment = plan["experiments"]["candidate"]
        settings = experiment["profile"]
        settings["session"] = "tester"
        plan["candidate"] = configured_arm(settings, experiment["uses"], plan["candidate"])
        frozen = freeze(catalog, profile, plan, STAMP)

        # The session answers using the tester role; the target agent does not.
        raw = telemetry(settings, proc(), proc("child", "qa:fe-tester", "root", no_model=True))
        raw["execution_mode"] = "automated"
        unit = self._execution_candidate(frozen, raw)
        self.assertEqual((unit["outcome"], unit["disqualified"]), ("unknown", True))

    def test_exhausted_timeout_without_a_response_is_not_disqualified(self) -> None:
        catalog, profile, plan = tester_execution_inputs()
        plan["stop"]["max_attempts_per_repetition"] = 1
        settings = plan["experiments"]["candidate"]["profile"]
        frozen = freeze(catalog, profile, plan, STAMP)
        raw = telemetry(settings, proc(agent="tester"))
        raw["processes"][0]["agent"] = "qa:fe-tester"
        raw["execution_mode"] = "automated"
        raw["responses"].clear()

        unit = self._execution_candidate(frozen, raw, status="timeout")
        self.assertEqual((unit["outcome"], unit["exhausted"], unit["disqualified"]), ("unknown", True, False))
        self.assertEqual(unit["execution"], plan["execution"])

    def _retried_candidate(
        self, uses: list[str], *, asked: list[str], answered: list[str], known: list[str],
        status: str = "error",
    ) -> dict:
        """A failed attempt whose audit and model history (`known`) name different roles, then a good retry."""
        catalog, profile, plan = tester_execution_inputs()
        experiment = plan["experiments"]["candidate"]
        settings = experiment["profile"]
        experiment["uses"] = uses
        plan["candidate"] = configured_arm(settings, uses, plan["candidate"])
        frozen = freeze(catalog, profile, plan, STAMP)
        processes = {
            "default": proc(), "tester": proc("tester", "tester", "root" if "default" in uses else None),
        }
        records = []
        for run_id, start, requests, responses in (("first", 1, asked, answered), ("second", 4, uses, uses)):
            raw = telemetry(settings, *(dict(processes[name]) for name in requests))
            raw["responses"] = [
                response for name, response in zip(requests, raw["responses"]) if name in responses
            ]
            for process in raw["processes"]:
                if process["agent"] == "tester":
                    process["agent"] = "qa:fe-tester"
            raw["execution_mode"] = "automated"
            records.append(audited_record(
                self.root, frozen, {"stage": "candidate", "arm": "candidate", "repetition_ids": ["1"]},
                {"run_id": run_id}, start=start, raw=raw,
            ))
        first, second = records
        first.update(execution_status=status, visible_at=None)
        for role_seen in first["observed"]["roles"]:
            if role_seen["role"] not in known:
                role_seen["actual_models"] = []
        for proof in ("output", "judgment"):
            del first["evidence"][proof]
        second["retry_of"] = first["attempt_id"]
        return build_candidate(audit_bundle(self.root, frozen, records), self.roots)

    def test_an_attempt_that_ended_before_its_role_answered_leaves_no_gap_after_a_retry(self) -> None:
        for uses, asked, answered, status in (
            (["tester"], ["tester"], [], "error"),
            (["tester"], ["tester"], [], "timeout"),
            (["default", "tester"], ["default"], ["default"], "error"),
            (["default", "tester"], ["default", "tester"], ["default"], "limit"),
        ):
            with self.subTest(uses=uses, asked=asked, status=status):
                candidate = self._retried_candidate(
                    uses, asked=asked, answered=answered, known=answered, status=status,
                )
                unit, = candidate["units"]
                self.assertEqual(candidate["gaps"], [])
                self.assertEqual(
                    (unit["outcome"], unit["unfinished"], unit["attempt_count"], unit["disqualified"]),
                    ("success", True, 2, False),
                )

    def test_an_audited_answer_missing_from_the_model_history_stays_a_gap(self) -> None:
        for uses, answered in ((["tester"], ["tester"]), (["default", "tester"], ["default"])):
            with self.subTest(uses=uses):
                candidate = self._retried_candidate(uses, asked=answered, answered=answered, known=[])
                self.assertEqual(
                    [(gap["code"], gap["field"]) for gap in candidate["gaps"]],
                    [("missing_field", "actual_models")],
                )

    def test_single_arm_requires_consent_and_a_limit_before_any_grant(self) -> None:
        catalog, metrics, plan, budget, tariff = single_arm_documents()
        frozen = freeze(catalog, metrics, plan, STAMP)
        ledger = Ledger(self.root / "ledger.sqlite3")
        ledger.set_period(period(), STAMP)
        quote = build_quote(frozen, budget, tariff, STAMP)
        item = work(quote)
        claim = (
            "run", item["trial_id"], settings((frozen, budget, tariff), item),
            100, "test", stamp(1),
        )
        self.assertEqual(ledger.claim(*claim)["reason"], "no_approval")
        budget["limits"]["series"]["calls"] = None
        with self.assertRaisesRegex(Invalid, "missing_limit"):
            ledger.approve(
                frozen, budget, tariff, 0, quote["totals"]["maximum"]["plan_usd"],
                "approved", STAMP,
            )
        self.assertEqual(ledger.claim(*claim)["reason"], "no_approval")
        self.assertEqual(ledger.runs(quote), [])

    def test_paid_calibration_cannot_be_approved_without_provider_consent(self) -> None:
        catalog, metrics, plan, budget, tariff = single_arm_documents()
        policy = plan["experiments"]["candidate"]
        profile = policy["profile"]
        profile["routes"]["kimi"] = route(
            "kimi-code", "api.kimi.com", "kimi", data_scope="public_only"
        )
        profile["roles"]["default"] = role(KIMI, "moonshot", "kimi")
        plan["candidate"] = configured_arm(profile, policy["uses"], plan["candidate"])
        frozen = freeze(catalog, metrics, plan, STAMP)
        tariff["entries"] = [tariff_entry(KIMI, operator="kimi")]
        ledger = Ledger(self.root / "ledger.sqlite3")
        ledger.set_period(period(), STAMP)
        with self.assertRaisesRegex(Invalid, "automation_not_permitted"):
            ledger.approve(frozen, budget, tariff, 0, 30, "approved", STAMP)

    def test_results_semantically_validate_directly_supplied_frozen_experiments(self) -> None:
        catalog, profile, plan = role_comparison_inputs()
        plan["experiments"]["baseline"]["profile"]["routes"]["claude"]["hosts"] = ["other.example"]
        frozen = freeze(catalog, profile, plan, STAMP)
        entry, = build_result(audit_bundle(self.root, frozen, []), self.roots, profile)["series"]
        self.assertEqual(entry["verdict"], "INCOMPLETE")
        self.assertIn("host_not_allowed", {reason["code"] for reason in entry["reasons"]})

        catalog, profile, plan, _, _ = single_arm_documents()
        plan["experiments"]["candidate"]["profile"]["routes"]["claude"]["hosts"] = ["other.example"]
        frozen = freeze(catalog, profile, plan, STAMP)
        with self.assertRaisesRegex(Invalid, "host_not_allowed"):
            build_candidate(audit_bundle(self.root, frozen, []), self.roots)

    def test_results_exclude_attempts_with_missing_or_swapped_audits(self) -> None:
        catalog, profile, plan = role_comparison_inputs()
        plan["cases"][0]["repetition_ids"] = ["1", "2"]
        frozen = freeze(catalog, profile, plan, STAMP)
        records = [
            audited_record(
                self.root, frozen, {"stage": arm, "arm": arm, "repetition_ids": [rep]},
                {"run_id": f"{arm}-{rep}"},
            )
            for arm in ("baseline", "candidate") for rep in ("1", "2")
        ]
        other, target = records[-2:]
        for ref, code in ((None, "missing_audit"), (other["evidence"]["audit"], "identity_conflict")):
            with self.subTest(code=code):
                invalid = deepcopy(target)
                if ref is None:
                    del invalid["evidence"]["audit"]
                else:
                    invalid["evidence"]["audit"] = ref

                bundle = audit_bundle(self.root, frozen, [*records[:-1], invalid])
                entry, = build_result(bundle, self.roots, profile)["series"]
                execution = entry["execution"]
                row = next(r for r in execution["attempts"] if r["attempt_id"] == target["attempt_id"])
                self.assertIn(code, {issue["code"] for issue in row["issues"]})
                self.assertEqual(row["functional_outcome"], "unknown")
                self.assertEqual(execution["missing_required"], [("candidate", "test", "1", "2")])
                metric = next(m for m in entry["metrics"] if m["metric"] == "success_rate")["candidate"]
                self.assertEqual((metric["state"], metric["n"], metric["expected"]), ("partial", 1, 2))
                self.assertEqual((metric["numerator"], metric["denominator"]), (1, 1))


def _control_inputs() -> tuple[dict, dict, dict]:
    catalog, profile, plan = inputs()
    profile["baseline"]["edition"] = plan["candidate"]["edition"] = "claude"
    plan["purpose"] = "claude_control"
    plan["rules"][0]["source"]["edition"] = "claude"
    return catalog, profile, plan


class ApprovedComparisonTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.roots = {"r": self.root}

    def test_exhausted_repetitions_above_unfinished_threshold_fail_on_reliability_alone(self) -> None:
        registry, catalog, profile, plan = registered_comparison()
        frozen = freeze(catalog, profile, plan, STAMP)
        bundle = comparison_bundle(self.root, frozen, candidate_timeouts={"1": 1, "2": 1})

        row, = build_result(bundle, self.roots, registry=registry)["series"]

        self.assertEqual((row["verdict"], row["release"], row["completeness"]), ("FAIL", "blocked", "partial"))
        self.assertEqual(row["execution"]["missing_required"], [
            ("candidate", "test", "1", "1"), ("candidate", "test", "1", "2"),
        ])
        self.assertEqual({reason["code"] for reason in row["reasons"]}, {"missing_repetition", "missing_metric"})
        self.assertEqual(
            {rule["metric"]: rule["decision"] for rule in row["rule_results"]},
            {"success_rate": "unknown", "unfinished_rate": "fail"},
        )

    def test_exhausted_repetitions_at_or_below_unfinished_threshold_stay_incomplete(self) -> None:
        for threshold in (0.5, 0.75):
            with self.subTest(threshold=threshold):
                registry, catalog, profile, plan = registered_comparison(unfinished_threshold=threshold)
                frozen = freeze(catalog, profile, plan, STAMP)
                bundle = comparison_bundle(self.root, frozen, candidate_timeouts={"1": 1})

                row, = build_result(bundle, self.roots, registry=registry)["series"]

                self.assertEqual((row["verdict"], row["release"]), ("INCOMPLETE", "undetermined"))
                self.assertEqual(
                    {rule["metric"]: rule["decision"] for rule in row["rule_results"]},
                    {"success_rate": "unknown", "unfinished_rate": "pass"},
                )

    def test_timeout_regression_cannot_decide_with_retries_left_or_another_stop_reason(self) -> None:
        for stop, timeouts in (
            ("incomplete", {"1": 2, "2": 1}),
            ("budget", {"1": 2, "2": 2}),
            (None, {"1": 2, "2": 2}),
        ):
            with self.subTest(stop=stop, timeouts=timeouts):
                registry, catalog, profile, plan = registered_comparison(max_attempts=2)
                frozen = freeze(catalog, profile, plan, STAMP)
                bundle = comparison_bundle(self.root, frozen, candidate_timeouts=timeouts)
                bundle["series"][0]["stop_reason"] = stop

                row, = build_result(bundle, self.roots, registry=registry)["series"]

                self.assertEqual(row["verdict"], "INCOMPLETE")
                self.assertEqual(
                    {rule["metric"]: rule["decision"] for rule in row["rule_results"]},
                    {"success_rate": "unknown", "unfinished_rate": "unknown"},
                )
                self.assertEqual("stopped" in {reason["code"] for reason in row["reasons"]}, stop is not None)

    def test_real_comparison_requires_current_registry_even_with_an_approved_profile(self) -> None:
        registry, catalog, profile, plan = registered_comparison()
        bundle = comparison_bundle(self.root, freeze(catalog, profile, plan, STAMP))
        entry = registry["baselines"][0]
        withdrawn = switch(registry, target=TARGET, variant="any", to=None, approval_ref="withdraw",
                           reason="pause", at=WITHDRAWN)
        for supplied, expected in ((None, "missing_baseline"), (withdrawn, "superseded_baseline")):
            with self.subTest(expected=expected):
                row, = build_result(bundle, self.roots, profile, registry=supplied)["series"]
                self.assertEqual(row["verdict"], "INCOMPLETE")
                self.assertIn(expected, [reason["code"] for reason in row["reasons"]])
                self.assertIsNone(row["baseline"])

        claude = deepcopy(profile)
        claude["baseline"]["edition"] = "claude"
        row, = build_result(bundle, self.roots, None, control_profile=claude, registry=registry)["series"]
        self.assertEqual((row["verdict"], row["baseline"]), ("PASS", {
            "baseline_id": entry["baseline_id"], "target": TARGET, "variant": "any", "approved_at": APPROVED,
        }))
        row, = build_result(bundle, self.roots, None, control_profile=claude)["series"]
        self.assertIn("missing_baseline", [reason["code"] for reason in row["reasons"]])

    def test_any_baseline_also_covers_automated_execution(self) -> None:
        registry, catalog, profile, plan = registered_comparison()
        plan["execution"]["mode"] = "automated"
        bundle = comparison_bundle(self.root, freeze(catalog, profile, plan, STAMP))
        row, = build_result(bundle, self.roots, registry=registry)["series"]
        self.assertEqual((row["verdict"], row["baseline"]["variant"]), ("PASS", "any"))

    def test_a_synthetic_registry_cannot_approve_real_series(self) -> None:
        registry, catalog, profile, plan = registered_comparison()
        proposal = dict(registry["baselines"][0]["proposal"], synthetic=True)
        demo = approve(None, proposal, approval_ref="demo", at=APPROVED)
        entry = demo["baselines"][0]
        ident = plan["quality_baseline_id"] = profile["quality_baseline_id"] = entry["baseline_id"]
        profile["profile_version"] = ident
        for rule in plan["rules"]:
            rule["source"]["quality_baseline_id"] = ident
        frozen = freeze(catalog, profile, plan, STAMP)
        bundle = comparison_bundle(self.root, frozen)
        row, = build_result(bundle, self.roots, None, registry=demo)["series"]
        self.assertEqual((row["verdict"], row["baseline"]), ("INCOMPLETE", None))
        self.assertIn("missing_baseline", [reason["code"] for reason in row["reasons"]])

    def test_one_baseline_does_not_confirm_other_roles_in_the_same_bundle(self) -> None:
        registry, catalog, profile, plan = registered_comparison()
        bundle = comparison_bundle(self.root, freeze(catalog, profile, dict(plan, series_id="be"), STAMP))
        _, catalog, profile, plan = registered_comparison(target=FE_TARGET)
        bundle["series"].extend(comparison_bundle(
            self.root, freeze(catalog, profile, dict(plan, series_id="fe"), STAMP),
        )["series"])
        be, fe = build_result(bundle, self.roots, None, registry=registry)["series"]
        self.assertEqual((be["verdict"], fe["verdict"]), ("PASS", "INCOMPLETE"))
        self.assertIn("missing_baseline", [reason["code"] for reason in fe["reasons"]])

    def test_runner_evidence_cannot_be_relabelled_as_another_agent_or_mode(self) -> None:
        for observed in ({"observed_agent": "qa:fe-tester"}, {"observed_mode": "manual"}):
            with self.subTest(observed=observed):
                registry, catalog, profile, plan = registered_comparison(variant="automated")
                bundle = comparison_bundle(self.root, freeze(catalog, profile, plan, STAMP), **observed)
                row, = build_result(bundle, self.roots, None, registry=registry)["series"]
                self.assertEqual(row["verdict"], "INCOMPLETE")
                self.assertIn("experiment_deviation", [reason["code"] for reason in row["reasons"]])


class DecisionTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.catalog, self.profile, self.plan = inputs()
        self.setup_series()

    def setup_series(self, outcomes: tuple = ("failure", "success")) -> None:
        self.lock = freeze(self.catalog, self.profile, self.plan, STAMP)
        self.records = [
            trial(self.root, self.lock, arm, outcome=result)
            for arm, result in zip(("baseline", "candidate"), outcomes)
        ]
        self.series = {
            "series_id": "run",
            "git_base_sha": self.plan["git_base_sha"],
            "candidate_sha": self.plan["candidate_sha"],
            "frozen_plan": save(self.root, "lock", self.lock),
            "started_at": STAMP,
            "ended_at": "2026-01-01T00:00:10Z",
            "sources": [],
        }

    def bundle(self) -> dict:
        self.series["sources"] = [
            dict(adapter="native", consent="public", **save(self.root, str(i), r))
            for i, r in enumerate(self.records)
        ]
        return {"kind": "bundle", "schema_version": 1, "series": [self.series], "synthetic": True}

    def result(self) -> dict:
        return build_result(self.bundle(), {"r": self.root}, self.profile)["series"][0]

    def test_change_and_zero_baseline(self) -> None:
        row = self.result()
        self.assertEqual(
            (row["verdict"], row["change"], row["release"]),
            ("PASS", "improved", "eligible"),
        )
        self.assertEqual(row["metrics"][0]["delta_pct"]["reason"], "zero_baseline")
        self.assertEqual(row["execution"]["duration_s"]["value"], 10)
        self.assertEqual(row["execution"]["attempts"][0]["attempt_verdict"], "FAIL")

    def test_negative_provenance(self) -> None:
        for reason, change in [
            ("missing_baseline", lambda: self.records.pop(0)),
            ("baseline_mismatch", lambda: self.profile.update(profile_version="2")),
            ("stale_sha", lambda: self.series.update(git_base_sha="e" * 40)),
            ("unsupported_version", lambda: self.records[1].update(schema_version=9)),
            ("missing_field", lambda: self.records[0].pop("case_version")),
            (
                "unexpected_repetition",
                lambda: self.records[1].update(repetition_id="2"),
            ),
            ("missing_repetition", lambda: self.records.pop()),
            ("stopped", lambda: self.series.update(stop_reason="budget")),
            ("evidence_missing", lambda: (self.root / "candidate-1.out").unlink()),
            (
                "model_substituted",
                lambda: self.records[1]["observed"]["roles"][0]["actual_models"][
                    0
                ].update(model="other"),
            ),
            (
                "plan_mismatch",
                lambda: self.records[1].update(started_at="2025-01-01T00:00:00Z"),
            ),
            ("plan_mismatch", lambda: self.records[1]["observed"].update(tools=[])),
        ]:
            with self.subTest(reason=reason):
                self.catalog, self.profile, self.plan = inputs()
                self.setup_series()
                change()
                result = self.result()
                self.assertIn(reason, [r["code"] for r in result["reasons"]])
                self.assertEqual(
                    (result["verdict"], result["change"], result["release"]),
                    ("INCOMPLETE", "unknown", "undetermined"),
                )

    def test_two_arm_attempt_requires_quality_baseline_id(self) -> None:
        attempt = self.records[0]
        del attempt["quality_baseline_id"]

        result = self.result()
        self.assertEqual(result["verdict"], "INCOMPLETE")
        self.assertIn(
            {
                "code": "missing_field",
                "field": "attempt.quality_baseline_id",
                "attempt_id": attempt["attempt_id"],
            },
            result["reasons"],
        )

    def test_no_external_profile_and_conflicting_split(self) -> None:
        bundle = self.bundle()
        result = build_result(bundle, {"r": self.root}, None)
        self.assertEqual(result["series"][0]["verdict"], "INCOMPLETE")
        self.catalog["families"][0]["split"] = self.plan["split"] = "work"
        self.plan["series_id"] = "other"
        lock = freeze(self.catalog, self.profile, self.plan, STAMP)
        bundle["series"].append(
            dict(
                self.series,
                series_id="other",
                frozen_plan=save(self.root, "other", lock),
                sources=[],
            )
        )
        for row in build_result(bundle, {"r": self.root}, self.profile)["series"]:
            self.assertIn("split_conflict", [r["code"] for r in row["reasons"]])

    def test_split_conflict_marks_every_catalog_not_just_the_first_pair(self) -> None:
        bundle = self.bundle()
        for name, split in [("second", "work"), ("third", "holdout")]:
            self.catalog["families"][0]["split"] = self.plan["split"] = split
            self.plan["series_id"] = name
            lock = freeze(self.catalog, self.profile, self.plan, STAMP)
            bundle["series"].append(
                dict(
                    self.series,
                    series_id=name,
                    frozen_plan=save(self.root, name, lock),
                    sources=[],
                )
            )
        entries = build_result(bundle, {"r": self.root}, self.profile)["series"]
        for entry in entries:
            self.assertEqual(
                {i["field"] for i in entry["reasons"] if i["code"] == "split_conflict"},
                {"input_splits", "family_splits"},
            )

    def test_repeated_baseline_is_one_expense_and_must_keep_its_judgment(self) -> None:
        bundle = self.bundle()
        self.plan["series_id"] = "other"
        lock = freeze(self.catalog, self.profile, self.plan, STAMP)
        shared = dict(
            self.records[0], series_id="other", plan_sha256=lock["plan_sha256"]
        )
        candidate = trial(self.root, lock, name="second-candidate")
        sources = [
            dict(adapter="native", consent="public", **save(self.root, name, record))
            for name, record in [("other-base", shared), ("other-candidate", candidate)]
        ]
        bundle["series"].append(
            dict(
                self.series,
                series_id="other",
                frozen_plan=save(self.root, "other", lock),
                sources=sources,
            )
        )
        result = build_result(bundle, {"r": self.root}, self.profile)
        self.assertEqual([s["verdict"] for s in result["series"]], ["PASS", "PASS"])
        self.assertEqual([s["totals"][0]["total"] for s in result["series"]], [2, 2])
        self.assertEqual(result["totals"][0]["total"], 3)
        shared["evidence"]["judgment"] = save(
            self.root,
            "changed-grade",
            {
                "attempt_id": shared["attempt_id"],
                "output_sha256": shared["evidence"]["output"]["sha256"],
                "grader_version": "1",
                "criterion_id": "detect",
                "outcome": "success",
                "metrics": {},
            },
        )
        sources[0].update(save(self.root, "other-base", shared))
        for entry in build_result(bundle, {"r": self.root}, self.profile)["series"]:
            self.assertEqual(entry["verdict"], "INCOMPLETE")
            self.assertIn("identity_conflict", [r["code"] for r in entry["reasons"]])

    def test_missing_pair_does_not_invalidate_a_proven_attempt(self) -> None:
        self.plan["cases"][0]["repetition_ids"].append("2")
        self.setup_series()
        entry = self.result()
        self.assertEqual(entry["verdict"], "INCOMPLETE")
        self.assertEqual(
            [a["attempt_verdict"] for a in entry["execution"]["attempts"]],
            ["FAIL", "PASS"],
        )
        rate = entry["metrics"][0]["candidate"]
        self.assertEqual(
            (rate["state"], rate["n"], rate["expected"]), ("partial", 1, 2)
        )

    def test_concurrent_work_does_not_start_after_an_unsettled_charge(self) -> None:
        self.plan["stop"]["cost"] = {"basis": "tariff", "unit": "USD", "amount": 1}
        self.setup_series()
        self.records[1]["charges"][0]["amount"] = 0
        self.records[1]["started_at"] = "2026-01-01T00:00:02Z"
        self.assertEqual(self.result()["verdict"], "PASS")
        self.records[1]["started_at"] = "2026-01-01T00:00:03Z"
        self.assertIn("after_stop", [r["code"] for r in self.result()["reasons"]])

    def test_stop_does_not_sum_independent_quota_windows(self) -> None:
        self.plan["stop"]["cost"] = {"basis": "quota", "unit": "tokens", "amount": 3}
        self.setup_series()
        for attempt in self.records:
            (charge,) = attempt["charges"]
            attempt["charges"] = [
                dict(
                    charge,
                    basis="quota",
                    unit="tokens",
                    window=k,
                    charge_id=charge["charge_id"] + k,
                )
                for k in ("day", "week")
            ]
        reasons = {i["code"] for i in self.result()["reasons"]}
        self.assertIn("ambiguous_window", reasons)
        self.assertNotIn("cost_limit", reasons)

    def test_limit_flags_are_not_numbers_and_cannot_match_one(self) -> None:
        self.catalog["cases"][0]["limits"] = {"seconds": 1}
        self.setup_series()
        self.records[0]["observed"]["limits"] = {"seconds": True}
        entry = self.result()
        self.assertEqual(entry["verdict"], "INCOMPLETE")
        self.assertIn("observed.limits", [i.get("field") for i in entry["reasons"]])

    def test_unknown_observed_settings_do_not_reach_the_report(self) -> None:
        self.records[0]["observed"]["plugins"]["review"]["session"] = "PRIVATE"
        result = self.result()
        self.assertEqual(result["verdict"], "INCOMPLETE")
        self.assertNotIn("PRIVATE", str(result))

    def test_threshold_equality_and_cheaper_regression(self) -> None:
        for tolerance, verdict in [(0, "FAIL"), (1, "PASS")]:
            self.plan["rules"][0]["max_regression"] = tolerance
            self.setup_series(("success", "failure"))
            self.records[0]["charges"][0]["amount"] = 8
            row = self.result()
            self.assertEqual(row["verdict"], verdict)
            self.assertEqual(row["change"], "regressed")

    def _control_series(self) -> tuple[dict, dict]:
        catalog, profile, plan = _control_inputs()
        plan["series_id"] = "control"
        lock = freeze(catalog, profile, plan, STAMP)
        sources = []
        for arm in ("baseline", "candidate"):
            name = f"control-{arm}"
            record = trial(self.root, lock, arm, name=name)
            ref = save(self.root, name, record)
            sources.append(dict(adapter="native", consent="public", **ref))

        series = dict(
            self.series,
            series_id=plan["series_id"],
            frozen_plan=save(self.root, "control-lock", lock),
            sources=sources,
        )
        return series, profile

    def test_quality_and_control_use_separate_profiles(self) -> None:
        bundle = self.bundle()
        control, control_profile = self._control_series()
        bundle["series"].append(control)

        result = build_result(
            bundle, {"r": self.root}, self.profile, control_profile=control_profile
        )

        series = {row["plan"]["purpose"]: row for row in result["series"]}
        self.assertEqual(series["omp_quality"]["verdict"], "PASS")
        self.assertEqual(series["claude_control"]["verdict"], "PASS")
        self.assertEqual(series["claude_control"]["release"], "not_applicable")

    def _control_report_command(
        self, out: Path, control_profile_path: Path
    ) -> list[str | Path]:
        bundle = self.bundle()
        control, control_profile = self._control_series()
        bundle["series"].append(control)
        bundle_path = self.root / "bundle.json"
        profile_path = self.root / "profile.json"
        save(bundle_path.parent, bundle_path.name, bundle)
        save(profile_path.parent, profile_path.name, self.profile)
        save(control_profile_path.parent, control_profile_path.name, control_profile)

        return [
            sys.executable,
            CLI,
            "report",
            "--bundle",
            bundle_path,
            "--profile",
            profile_path,
            "--control-profile",
            control_profile_path,
            "--root",
            f"r={self.root}",
            "--out",
            out,
        ]

    def test_cli_report_uses_separate_control_profile(self) -> None:
        out = self.root / "report"
        command = self._control_report_command(out, self.root / "control-profile.json")
        proc = subprocess.run(command, capture_output=True, text=True, check=False)

        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads((out / "result.json").read_bytes())
        verdicts = {row["series_id"]: row["verdict"] for row in result["series"]}
        self.assertEqual(verdicts, {"run": "PASS", "control": "PASS"})

    def test_cli_report_protects_control_profile_from_output(self) -> None:
        out = self.root / "report"
        out.mkdir()
        control_profile_path = out / "result.json"
        command = self._control_report_command(out, control_profile_path)
        before = control_profile_path.read_bytes()
        proc = subprocess.run(command, capture_output=True, text=True, check=False)

        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertEqual(proc.stderr.strip().partition(":")[0], "protected_input")
        self.assertEqual(control_profile_path.read_bytes(), before)

    def test_control_does_not_use_the_quality_profile(self) -> None:
        control, control_profile = self._control_series()
        bundle = {"kind": "bundle", "schema_version": 1, "series": [control]}

        for name, profile in (
            ("absent", None),
            ("omp", self.profile),
            ("claude", control_profile),
        ):
            with self.subTest(profile=name):
                (entry,) = build_result(bundle, {"r": self.root}, profile)["series"]
                self.assertEqual(entry["verdict"], "INCOMPLETE")
                self.assertIn("missing_baseline", [r["code"] for r in entry["reasons"]])

    def test_control_and_informational_scope(self) -> None:
        self.catalog, self.profile, self.plan = _control_inputs()
        self.catalog["cases"].append(dict(self.catalog["cases"][0], case_id="optional"))
        self.plan["cases"].append(
            dict(self.plan["cases"][0], case_id="optional", scope="informational")
        )
        self.setup_series()
        (result,) = build_result(
            self.bundle(), {"r": self.root}, None, control_profile=self.profile
        )["series"]
        self.assertEqual(
            (result["release"], result["verdict"]), ("not_applicable", "PASS")
        )
        self.assertEqual(len(result["execution"]["missing_informational"]), 2)

    def test_archive_alongside_planned_attempts_stays_diagnostic(self) -> None:
        bundle = self.bundle()
        save(
            self.root,
            "archive",
            {"agent": "be", "selector": "x", "n": 1, "k": 1, "cost_usd": 2},
        )
        self.series["sources"].append(
            {"adapter": "qa", "root": "r", "path": "archive", "consent": "public"}
        )
        (entry,) = build_result(bundle, {"r": self.root}, self.profile)["series"]
        self.assertEqual(entry["verdict"], "INCOMPLETE")
        self.assertEqual(entry["totals"][0]["total"], 4)

    def test_malformed_evidence_does_not_hide_other_attempts(self) -> None:
        del self.records[1]["evidence"]["output"]["sha256"]
        entry = self.result()
        self.assertEqual(entry["verdict"], "INCOMPLETE")
        self.assertIn("evidence.sha256", [r.get("field") for r in entry["reasons"]])
        self.assertEqual(entry["variants"]["baseline"]["counts"]["assessed"], 1)

    def test_unknown_profile_version_is_not_a_valid_profile(self) -> None:
        bundle = self.bundle()
        (entry,) = build_result(
            bundle, {"r": self.root}, dict(self.profile, schema_version=99)
        )["series"]
        self.assertIn("unsupported_version", [r["code"] for r in entry["reasons"]])
        self.assertEqual(entry["release"], "undetermined")

    def test_bad_metric_shape_is_local_to_one_series(self) -> None:
        self.profile["metric_profiles"][self.plan["metric_profile_id"]]["metrics"][
            "ratio"
        ] = {
            "unit": "fraction",
            "category": "quality",
            "direction": "higher",
            "aggregation": "ratio",
        }
        self.setup_series()
        candidate = self.records[-1]
        candidate["observations"]["ratio"] = 1
        candidate["evidence"]["judgment"] = save(
            self.root,
            "grade",
            {
                "attempt_id": candidate["attempt_id"],
                "output_sha256": candidate["evidence"]["output"]["sha256"],
                "grader_version": "1",
                "criterion_id": "detect",
                "outcome": "success",
                "metrics": {"ratio": 1},
            },
        )
        entry = self.result()
        self.assertIn("invalid_metric", [issue["code"] for issue in entry["reasons"]])
        self.assertEqual(entry["verdict"], "INCOMPLETE")

    def test_cost_stop_and_duplicate_import(self) -> None:
        self.plan["stop"]["cost"] = {"basis": "tariff", "unit": "USD", "amount": 1}
        self.setup_series()
        self.records.append(deepcopy(self.records[-1]))
        row = self.result()
        self.assertEqual(row["verdict"], "INCOMPLETE")
        self.assertEqual(row["totals"][0]["total"], 2)
        self.assertEqual(len(row["execution"]["attempts"]), 2)
