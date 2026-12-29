import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from eval_assess import assess
from eval_budget import build_quote, coverage, forecast, zero
from eval_contract import Invalid, digest, freeze, loads
from eval_ledger import Ledger
from eval_result import build_result
from eval_scope import (
    history,
    index_estimates,
    overview,
    price,
    validate_history,
    validate_scope,
)
from test_av_eval_adapters import save_jsonl
from test_av_eval_budget import documents
from test_av_eval_contract import STAMP, inputs
from test_av_eval_evidence import save, trial
from test_av_eval_ledger import (
    actual_routes,
    audit_bundle,
    audited_record,
    experiment_comparison,
    file_result,
    period,
    settings,
    settlement,
    stamp,
    work,
)

END = "2026-01-02T00:00:00Z"
SHA = "b" * 40


def pull(number: int, *series: str, **changes: object) -> dict:
    return {
        "number": number,
        "title": f"Change {number}",
        "candidate_sha": SHA,
        "series": list(series),
        **changes,
    }


def scope(*pulls: dict, state: str = "met", **changes: object) -> dict:
    return {
        "kind": "scope",
        "schema_version": 1,
        "package": {"name": "code-review", "version": "2.10.0"},
        "started_at": STAMP,
        "reported_at": END,
        "pull_requests": list(pulls),
        "requirements": [{"name": "CI", "state": state, "detail": "12 of 12 checks"}],
        **changes,
    }


class ScopeTests(unittest.TestCase):
    def test_optional_context_and_shared_series_are_accepted(self) -> None:
        validate_scope(scope(pull(62, "shared"), pull(63, "shared")))
        validate_scope(
            scope(
                pull(62, exempt="Documentation only"),
                package=None,
                started_at=None,
                reported_at=None,
                requirements=[],
            )
        )

    def test_invalid_scope_reports_the_offending_field(self) -> None:
        valid = pull(62, "run")
        for doc, code, field in (
            (scope(valid, kind="result"), "invalid_field", "scope.kind"),
            (
                scope(valid, schema_version=2),
                "unsupported_version",
                "scope.schema_version",
            ),
            (scope(valid, typo="unexpected"), "unexpected_field", "scope"),
            (
                scope(valid, package={"name": "review"}),
                "missing_field",
                "scope.package.version",
            ),
            (
                scope(valid, package={"name": "review", "version": " "}),
                "invalid_field",
                "scope.package.version",
            ),
            (
                scope(valid, started_at="2026-01-03T00:00:00Z"),
                "reversed_interval",
                "scope.reported_at",
            ),
            (
                scope(valid, started_at="2026-01-01"),
                "invalid_field",
                "scope.started_at",
            ),
            (
                scope(valid, reported_at="invalid"),
                "invalid_timestamp",
                "scope.reported_at",
            ),
            (scope(), "invalid_field", "scope.pull_requests"),
            (scope(pull(True)), "invalid_field", "scope.pull_requests[0].number"),
            (scope(pull(0)), "invalid_field", "scope.pull_requests[0].number"),
            (
                scope(pull(62, title="")),
                "invalid_field",
                "scope.pull_requests[0].title",
            ),
            (
                scope(pull(62, candidate_sha="a" * 64)),
                "invalid_field",
                "scope.pull_requests[0].candidate_sha",
            ),
            (scope(pull(62, "")), "invalid_field", "scope.pull_requests[0].series[0]"),
            (
                scope(pull(62, series="run")),
                "invalid_field",
                "scope.pull_requests[0].series",
            ),
            (
                scope(pull(62, "run", "run")),
                "duplicate_id",
                "scope.pull_requests[0].series[1]",
            ),
            (scope(valid, pull(62)), "duplicate_id", "scope.pull_requests[1].number"),
            (
                scope(pull(62, exempt="")),
                "invalid_field",
                "scope.pull_requests[0].exempt",
            ),
            (
                scope(pull(62, "run", exempt="Docs")),
                "invalid_field",
                "scope.pull_requests[0].exempt",
            ),
            (
                scope(valid, state="passed"),
                "invalid_field",
                "scope.requirements[0].state",
            ),
            (
                scope(
                    valid,
                    requirements=[
                        {"name": "", "state": "unknown", "detail": "pending"}
                    ],
                ),
                "invalid_field",
                "scope.requirements[0].name",
            ),
            (
                scope(valid, requirements=[{"name": "CI", "state": "met"}]),
                "missing_field",
                "scope.requirements[0].detail",
            ),
        ):
            with self.subTest(field=field, doc=doc), self.assertRaises(Invalid) as bad:
                validate_scope(doc)
            self.assertEqual(bad.exception.issue, {"code": code, "field": field})


class ResultFixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.catalog, self.profile, self.plan = inputs()
        self.plan.update(level="L2")
        self.plan["cases"][0]["repetition_ids"] = ["1", "2"]

    def result(
        self,
        locked: dict,
        baseline: str,
        candidate: str,
        end: str = END,
        *,
        extra_sources: tuple[dict, ...] = (),
        substitute: str | None = None,
        observations: dict[str, dict[str, int]] | None = None,
        billing_switch: str | None = None,
        input_data: dict | None = None,
    ) -> dict:
        sources = []
        input_ref = (
            save(self.root, "alternate-input", input_data)
            if input_data is not None
            else None
        )
        for arm, outcomes in (("baseline", baseline), ("candidate", candidate)):
            for i, outcome in enumerate(outcomes, 1):
                attempt = trial(
                    self.root,
                    locked,
                    arm,
                    str(i),
                    "success" if outcome == "+" else "failure",
                    f"{arm}-{i}",
                )
                attempt["case_version"] = locked["cases"][0]["case_version"]
                attempt["quality_baseline_id"] = locked["quality_baseline_id"]
                attempt["charges"][0]["tariff_version"] = "test-1"
                if input_ref is not None:
                    attempt["evidence"]["input"] = input_ref
                if attempt["attempt_id"] == billing_switch:
                    attempt["observed"]["roles"][0]["billing_source"] = "api"
                    attempt["charges"][0]["billing_source"] = "api"
                grader = locked["candidate"]["grader_version"]
                if observations is not None or grader != "1":
                    metrics = observations[arm] if observations is not None else {}
                    attempt["observations"] = metrics
                    path = attempt["evidence"]["judgment"]["path"]
                    grade = loads((self.root / path).read_bytes())
                    attempt["evidence"]["judgment"] = save(
                        self.root,
                        path,
                        dict(grade, metrics=metrics, grader_version=grader),
                    )
                if attempt["attempt_id"] == substitute:
                    attempt["observed"]["roles"][0]["actual_models"].append(
                        {"model": "fallback", "reasoning": "high"}
                    )
                sources.append(
                    dict(
                        save(self.root, f"{arm}-{i}.json", attempt),
                        adapter="native",
                        consent="public",
                    )
                )
        series = {
            key: locked[key] for key in ("series_id", "candidate_sha", "git_base_sha")
        } | dict(
            frozen_plan=save(self.root, "frozen.json", locked),
            started_at=STAMP,
            ended_at=end,
            sources=[*sources, *extra_sources],
        )
        control = locked["purpose"] == "claude_control"
        return build_result(
            {"kind": "bundle", "schema_version": 1, "series": [series], "synthetic": True},
            {"r": self.root},
            None if control else locked["profile"],
            control_profile=locked["profile"] if control else None,
        )

    def run_result(
        self, name: str, baseline: str = "++", candidate: str = "++", *, end: str = END
    ) -> dict:
        return self.result(
            freeze(self.catalog, self.profile, dict(self.plan, series_id=name), STAMP),
            baseline,
            candidate,
            end,
        )

    def answer(self, name: str, baseline: str = "++", candidate: str = "++") -> dict:
        return assess(self.run_result(name, baseline, candidate)["series"][0])

    def control_result(self) -> dict:
        self.plan.update(purpose="claude_control")
        for arm in (self.plan["candidate"], self.profile["baseline"]):
            arm.update(edition="claude")
        self.plan["rules"][0]["source"]["edition"] = "claude"
        return self.run_result("control")


class OverviewTests(ResultFixture):
    def control_answer(self) -> dict:
        return assess(self.control_result()["series"][0])

    def test_unscoped_units_and_blockers_exclude_claude_controls(self) -> None:
        passing = self.answer("passing")
        failing = self.answer("failing", "++", "+-")
        report = overview([passing, failing, self.control_answer()], None)

        self.assertEqual(
            [
                (unit["kind"], unit["series_id"], unit["status"])
                for unit in report["units"]
            ],
            [("series", "passing", "ok"), ("series", "failing", "fix")],
        )
        self.assertEqual(report["status"], "fix")
        self.assertEqual(
            [unit["series_id"] for unit in report["blockers"]], ["failing"]
        )
        self.assertIsNone(report["readiness"])

    def test_one_series_with_opposing_quality_metrics_makes_the_overview_mixed(
        self,
    ) -> None:
        self.profile["metric_profiles"]["quality"]["metrics"]["false_alarms"] = dict(
            category="quality", direction="lower", unit="count", aggregation="sum"
        )
        self.plan["rules"].append(
            dict(
                self.plan["rules"][0],
                metric="false_alarms",
                scope="informational",
                direction="lower",
                unit="count",
            )
        )
        locked = freeze(self.catalog, self.profile, self.plan, STAMP)
        doc = self.result(
            locked,
            "+-",
            "++",
            observations={
                "baseline": {"false_alarms": 0},
                "candidate": {"false_alarms": 1},
            },
        )
        answer = assess(doc["series"][0])
        self.assertEqual(
            {row["metric"]: row["status"] for row in answer["quality"]["metrics"]},
            {"success_rate": "better", "false_alarms": "worse"},
        )
        self.assertEqual(overview([answer], None)["quality"], "mixed")

    def test_worse_quality_takes_precedence_over_incomplete_comparison(self) -> None:
        worse = self.answer("worse", "++", "+-")
        incomplete = self.answer("incomplete", "++", "+")

        self.assertEqual(overview([worse, incomplete], None)["quality"], "worse")

    def test_better_quality_takes_precedence_over_no_change(self) -> None:
        better = self.answer("better", "+-", "++")
        unchanged = self.answer("unchanged")

        self.assertEqual(overview([better, unchanged], None)["quality"], "better")

    def test_listed_claude_control_does_not_block_an_eligible_pr(self) -> None:
        passing = self.answer("omp")
        report = overview(
            [passing, self.control_answer()], scope(pull(62, "omp", "control"))
        )

        self.assertEqual(report["units"][0]["status"], "ok")
        self.assertEqual(report["readiness"]["state"], "ready")

    def test_unlisted_claude_control_does_not_block_package_readiness(self) -> None:
        passing = self.answer("omp")
        report = overview([passing, self.control_answer()], scope(pull(62, "omp")))

        self.assertEqual(report["outside"], [])
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["readiness"]["state"], "ready")

    def test_preliminary_if_any_omp_series_is_preliminary(self) -> None:
        full = self.answer("full")
        self.plan["level"] = "L1"
        for preliminary, expected in (
            (self.answer("omp-l1"), True),
            (self.control_answer(), False),
        ):
            with self.subTest(series=preliminary["series_id"]):
                self.assertEqual(
                    overview([full, preliminary], None)["preliminary"], expected
                )

    def test_package_blocker_selects_the_second_series_and_preserves_pr_order(
        self,
    ) -> None:
        passing = self.answer("passing")
        failing = self.answer("failing", "++", "+-")
        better = self.answer("better", "+-", "++")
        report = overview(
            [better, failing, passing],
            scope(
                pull(61, "passing"),
                pull(62, "passing", "failing"),
                pull(63, "better"),
                pull(64, exempt="Docs"),
            ),
        )
        self.assertEqual(
            [unit["status"] for unit in report["units"]], ["ok", "fix", "ok", "exempt"]
        )
        self.assertEqual(report["status"], "fix")
        self.assertEqual(report["quality"], "mixed")
        self.assertEqual(
            [(b["number"], b["series_id"]) for b in report["blockers"]],
            [(62, "failing")],
        )
        self.assertEqual(report["readiness"]["pull_requests"], [62])

    def test_failing_series_takes_precedence_over_missing_series_in_a_pr(self) -> None:
        failing = self.answer("failing", "++", "+-")
        report = overview([failing], scope(pull(62, "absent", "failing")))

        self.assertEqual(report["status"], "fix")
        self.assertEqual(
            [(unit["status"], unit["series_id"]) for unit in report["blockers"]],
            [("fix", "failing")],
        )

    def test_missing_stale_and_claude_only_are_not_evidence(self) -> None:
        passing = self.answer("omp")
        control = self.control_answer()
        report = overview(
            [passing, control],
            scope(
                pull(61, "absent"),
                pull(62, "omp", candidate_sha="a" * 40),
                pull(63, "control"),
            ),
        )
        self.assertEqual(report["status"], "no_data")
        self.assertEqual(
            [(b["number"], b["reason"], b["series_id"]) for b in report["blockers"]],
            [
                (61, "missing_series", "absent"),
                (62, "stale_sha", "omp"),
                (63, "no_omp", None),
            ],
        )
        self.assertEqual(report["readiness"]["pull_requests"], [61, 62, 63])
        self.assertIsNone(overview([control], None)["readiness"])
        self.assertEqual(overview([control], None)["quality"], "not_comparable")
        self.assertIsNone(overview([control], scope(pull(63, "control")))["readiness"])

    def test_outside_failure_controls_status_blockers_and_readiness(self) -> None:
        passing = self.answer("in-scope")
        failing = self.answer("out-of-scope", "++", "--")
        report = overview([passing, failing], scope(pull(61, "in-scope")))
        self.assertEqual(report["status"], "fix")
        self.assertEqual(report["quality"], "worse")
        self.assertEqual([u["series_id"] for u in report["outside"]], ["out-of-scope"])
        self.assertEqual([b["series_id"] for b in report["blockers"]], ["out-of-scope"])
        self.assertEqual(report["readiness"]["state"], "blocked")
        self.assertEqual(report["readiness"]["outside"], ["out-of-scope"])

    def test_requirements_gate_readiness(self) -> None:
        answer = self.answer("run")
        for state, expected in (
            ("met", "ready"),
            ("unmet", "blocked"),
            ("unknown", None),
        ):
            with self.subTest(state=state):
                report = overview([answer], scope(pull(62, "run"), state=state))
                if expected is None:
                    self.assertIsNone(report["readiness"])
                    self.assertEqual([r["name"] for r in report["unchecked"]], ["CI"])
                else:
                    self.assertEqual(report["readiness"]["state"], expected)
                    self.assertEqual(
                        report["readiness"]["requirements"],
                        ["CI"] if state == "unmet" else [],
                    )
        for context in ({"package": None}, {"requirements": []}):
            self.assertIsNone(
                overview([answer], scope(pull(62, "run"), **context))["readiness"]
            )

    def test_one_model_pair_cannot_make_a_package_ready(self) -> None:
        self.plan["cases"][0]["repetition_ids"] = ["1"]
        tiny = self.answer("tiny", "+", "+")
        report = overview([tiny], scope(pull(62, "tiny")))
        self.assertEqual(report["status"], "ok")
        self.assertFalse(report["preliminary"])
        self.assertEqual(report["quality"], "not_comparable")
        self.assertEqual(report["readiness"]["state"], "blocked")
        self.assertEqual(report["readiness"]["pull_requests"], [62])

    def test_passing_l1_holdout_stays_preliminary_and_blocks_release(self) -> None:
        self.plan["level"] = "L1"
        answer = self.answer("l1")
        report = overview([answer], scope(pull(62, "l1")))
        self.assertEqual(report["status"], "ok")
        self.assertTrue(report["preliminary"])
        self.assertEqual(report["readiness"]["state"], "blocked")
        self.assertEqual(report["readiness"]["pull_requests"], [62])

    def test_listed_incomplete_series_blocks_its_pr_and_comparison(self) -> None:
        incomplete = self.answer("incomplete", "++", "+")
        better = self.answer("better", "+-", "++")
        report = overview(
            [better, incomplete],
            scope(pull(62, "better", "incomplete")),
        )
        self.assertEqual(report["status"], "no_data")
        self.assertEqual(report["quality"], "not_comparable")
        self.assertEqual(
            [(unit["number"], unit["series_id"]) for unit in report["blockers"]],
            [(62, "incomplete")],
        )

    def test_exempt_scope_is_not_an_evaluation(self) -> None:
        self.assertEqual(
            overview([], scope(pull(64, exempt="Docs")))["status"], "no_data"
        )

    def test_passing_outside_series_counts_when_every_pr_is_exempt(self) -> None:
        report = overview([self.answer("outside")], scope(pull(64, exempt="Docs")))
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["readiness"]["state"], "ready")
        self.assertEqual(report["blockers"], [])


def estimate(quote: dict, runs: list[dict]) -> dict:
    snapshot = coverage(quote, runs)
    done = {
        tid
        for tid, state in snapshot["states"].items()
        if state in ("completed", "reused")
    }
    return dict(
        kind="estimate",
        schema_version=1,
        quote=quote,
        coverage=snapshot,
        forecast=forecast(quote, done, []),
    )


def host_deviation(root: Path) -> tuple[dict, dict]:
    parts = experiment_comparison()
    frozen, _, _ = parts
    ledger = Ledger(root / "ledger.sqlite3")
    ledger.set_period(period(), STAMP)
    quote = build_quote(*parts, STAMP)
    cap = quote["totals"]["maximum"]
    ledger.approve(*parts, cap["api_usd"], cap["plan_usd"], "approved", STAMP)
    rows = []
    for arm, start, response in (("baseline", 1, None), ("candidate", 4, {"host": "other.example"})):
        item = work(quote, arm)
        grant = ledger.claim("run", item["trial_id"], settings(parts, item), 100, "test", stamp(start))
        row = audited_record(root, frozen, item, grant, response=response, start=start)
        ledger.settle(settlement(grant, actual_routes(parts, item), status="completed",
                                 result=file_result(root, row)), stamp(start + 2))
        rows.append(row)
    snapshot = ledger.status("run", stamp(7))
    bundle = audit_bundle(root, frozen, rows, snapshot["bundle_stop_reason"])
    result = build_result(bundle, {"r": root}, frozen["profile"])
    return result, estimate(quote, ledger.runs(quote))


class ExperimentPricingTests(unittest.TestCase):
    def test_host_deviation_is_failed_coverage_and_retains_spending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result, snapshot = host_deviation(Path(tmp))
        entry, = result["series"]
        row = next(r for r in entry["execution"]["attempts"] if r["arm"] == "candidate")
        self.assertEqual(row["audit_status"], "disqualified")
        self.assertEqual(row["functional_outcome"], "unknown")
        self.assertEqual(entry["execution"]["stop_reason"], "experiment_deviation")
        quoted = price(snapshot, entry["plan"], execution=entry["execution"])
        self.assertEqual(quoted["state"], "priced")
        self.assertEqual(quoted["spent"]["plan_usd"], 2)


def completed_runs(quote: dict) -> list[dict]:
    return [
        dict(
            series_id=quote["series_id"],
            trial_id=trial["trial_id"],
            state="completed",
            charged=dict(zero(), attempts=1, api_usd=1, plan_usd=2),
            evidence_ok=True,
        )
        for trial in quote["trials"]
    ]


class PricingTests(ResultFixture):
    def setUp(self) -> None:
        super().setUp()
        self.locked, budget, tariff = documents(judging_per=None)
        self.quote = build_quote(self.locked, budget, tariff, STAMP)

    def test_prices_absent_series_but_rejects_another_plan(self) -> None:
        doc = estimate(self.quote, [])
        index = index_estimates([doc])
        self.assertEqual(
            price(index["run"], None)["to_finish"]["plan_usd"], Decimal("22.4")
        )
        self.assertEqual(
            price(doc, dict(self.locked, plan_sha256=digest("other")))["state"],
            "mismatch",
        )
        self.assertIsNone(price(None, self.locked)["spent"])
        with self.assertRaises(Invalid) as bad:
            index_estimates([doc, doc])
        self.assertEqual(bad.exception.issue["code"], "duplicate_id")

    def test_prerun_snapshot_does_not_report_zero_spend_on_a_completed_series(
        self,
    ) -> None:
        execution = self.result(self.locked, "++", "++")["series"][0]["execution"]
        stale = price(estimate(self.quote, []), self.locked, execution=execution)
        self.assertEqual(stale["reason"], "stale_coverage")
        self.assertEqual(
            stale["forecast"], {"state": "no_estimate", "reason": "stale_coverage"}
        )
        self.assertIsNone(stale["spent"])
        self.assertIsNone(stale["to_finish"])

    def test_snapshot_requires_each_attempt_to_match_the_quoted_plan_and_series(
        self,
    ) -> None:
        execution = self.result(self.locked, "++", "++")["series"][0]["execution"]
        doc = estimate(self.quote, completed_runs(self.quote))
        attempts = execution["attempts"]
        unlinked = dict(attempts[-1])
        del unlinked["plan_sha256"]
        foreign = dict(attempts[-1], series_id="other-series")

        for attempt in (unlinked, foreign):
            with self.subTest(attempt=attempt["series_id"]):
                revised = dict(execution, attempts=[*attempts[:-1], attempt])
                report = price(doc, self.locked, execution=revised)
                self.assertEqual(report["reason"], "stale_coverage")
                self.assertIsNone(report["spent"])

    def test_estimate_for_known_plan_needs_execution_to_verify_its_amounts(
        self,
    ) -> None:
        report = price(estimate(self.quote, []), self.locked)
        self.assertEqual(report["reason"], "stale_coverage")
        self.assertIsNone(report["spent"])
        self.assertIsNone(report["to_finish"])

    def test_current_snapshot_keeps_api_and_subscription_spend_separate(self) -> None:
        execution = self.result(self.locked, "++", "++")["series"][0]["execution"]
        doc = estimate(self.quote, completed_runs(self.quote))
        report = price(doc, self.locked, execution=execution)
        self.assertEqual(report["forecast"], doc["forecast"])
        self.assertIsNone(report["reason"])
        self.assertEqual(report["spent"]["api_usd"], 4)
        self.assertEqual(report["spent"]["plan_usd"], 8)
        self.assertEqual(report["to_finish"], zero())

    def test_snapshot_must_account_for_observed_judging(self) -> None:
        locked, budget, tariff = documents(judging_per="trial")
        quote = build_quote(locked, budget, tariff, STAMP)
        execution = self.result(locked, "++", "++")["series"][0]["execution"]
        runs = completed_runs(quote)
        work = {
            trial["trial_id"]
            for trial in quote["trials"]
            if trial["stage"] != "judging"
        }
        before_judging = estimate(
            quote, [run for run in runs if run["trial_id"] in work]
        )

        unassessed = [
            dict(row, functional_outcome="unknown") for row in execution["attempts"]
        ]
        charged = unassessed[0]
        charged["charges"] = [
            *charged["charges"],
            dict(charged["charges"][0], scope="judging", charge_id="judge-1"),
        ]
        for observed in (execution, dict(execution, attempts=unassessed)):
            with self.subTest(outcome=observed["attempts"][0]["functional_outcome"]):
                report = price(before_judging, locked, execution=observed)
                self.assertEqual(report["reason"], "stale_coverage")
                self.assertIsNone(report["spent"])
                self.assertIsNone(report["to_finish"])

        report = price(estimate(quote, runs), locked, execution=execution)
        self.assertIsNone(report["reason"])
        self.assertEqual(report["spent"]["api_usd"], 8)
        self.assertEqual(report["spent"]["plan_usd"], 16)
        self.assertEqual(report["to_finish"], zero())

    def test_reused_baseline_is_priced_as_avoided_work(self) -> None:
        execution = self.result(self.locked, "++", "++")["series"][0]["execution"]
        runs = completed_runs(self.quote)
        for planned, run in zip(self.quote["trials"], runs, strict=True):
            if planned["stage"] == "baseline":
                run["series_id"] = "previous-run"

        report = price(estimate(self.quote, runs), self.locked, execution=execution)

        self.assertEqual(report["state"], "priced")
        self.assertIsNone(report["reason"])
        self.assertEqual(report["avoided"]["plan_usd"], 4)
        self.assertEqual(report["spent"]["plan_usd"], 4)
        self.assertEqual(report["to_finish"], zero())

    def test_snapshot_omitting_a_settled_retry_charge_is_stale(self) -> None:
        execution = self.result(self.locked, "++", "++")["series"][0]["execution"]
        final = next(row for row in execution["attempts"] if row["arm"] == "candidate")
        timeout = dict(
            final,
            attempt_id="first-attempt",
            execution_status="timeout",
            functional_outcome="unknown",
            started_at=STAMP,
            ended_at=final["started_at"],
            visible_at=None,
            charges=[dict(final["charges"][0], charge_id="first-attempt")],
        )
        final["retry_of"] = timeout["attempt_id"]
        execution["attempts"].insert(execution["attempts"].index(final), timeout)
        runs = completed_runs(self.quote)

        report = price(estimate(self.quote, runs), self.locked, execution=execution)

        self.assertEqual(report["reason"], "stale_coverage")
        self.assertIsNone(report["spent"])

        retry = next(
            run
            for trial, run in zip(self.quote["trials"], runs, strict=True)
            if trial["arm"] == final["arm"]
            and trial["repetition_ids"] == [final["repetition_id"]]
        )
        current = price(
            estimate(self.quote, [*runs, dict(retry, state="failed")]),
            self.locked,
            execution=execution,
        )
        self.assertIsNone(current["reason"])
        self.assertEqual(current["spent"]["plan_usd"], 10)

    def test_snapshot_omitting_an_unquoted_attempt_is_stale(self) -> None:
        execution = self.result(self.locked, "++", "+++")["series"][0]["execution"]
        self.assertIn("3", {row["repetition_id"] for row in execution["attempts"]})

        report = price(
            estimate(self.quote, completed_runs(self.quote)),
            self.locked,
            execution=execution,
        )

        self.assertEqual(report["reason"], "stale_coverage")

    def test_failed_judge_charge_matches_current_coverage(self) -> None:
        locked, budget, tariff = documents(judging_per="trial")
        quote = build_quote(locked, budget, tariff, STAMP)
        execution = self.result(locked, "++", "++")["series"][0]["execution"]
        attempts = execution["attempts"]
        unassessed = next(
            row
            for row in attempts
            if row["arm"] == "candidate" and row["repetition_id"] == "1"
        )
        unassessed["functional_outcome"] = "unknown"
        unassessed["charges"].append(
            dict(unassessed["charges"][0], scope="judging", charge_id="failed-judge")
        )
        runs = completed_runs(quote)
        for planned, run in zip(quote["trials"], runs, strict=True):
            if (
                planned["stage"] == "judging"
                and planned["arm"] == "candidate"
                and planned["repetition_ids"] == ["1"]
            ):
                run["state"] = "failed"

        doc = estimate(quote, runs)
        report = price(doc, locked, execution=execution)

        self.assertEqual(report["state"], "priced")
        self.assertIsNone(report["reason"])
        self.assertEqual(report["spent"]["plan_usd"], 16)
        self.assertGreater(report["to_finish"]["plan_usd"], 0)

        unassessed["functional_outcome"] = "success"
        self.assertEqual(
            price(doc, locked, execution=execution)["reason"], "stale_coverage"
        )

    def test_current_snapshot_accounts_for_a_substituted_model_as_failed_work(
        self,
    ) -> None:
        execution = self.result(self.locked, "++", "++", substitute="candidate-1")[
            "series"
        ][0]["execution"]
        runs = completed_runs(self.quote)
        failed = next(
            trial["trial_id"]
            for trial in self.quote["trials"]
            if trial["arm"] == "candidate" and trial["repetition_ids"] == ["1"]
        )
        for run in runs:
            if run["trial_id"] == failed:
                run["state"] = "failed"

        report = price(estimate(self.quote, runs), self.locked, execution=execution)
        self.assertIsNone(report["reason"])
        self.assertEqual(report["spent"]["plan_usd"], 8)
        self.assertGreater(report["to_finish"]["plan_usd"], 0)

    def test_current_snapshot_accounts_for_a_billing_switch_as_failed_work(
        self,
    ) -> None:
        doc = self.result(self.locked, "++", "++", billing_switch="candidate-1")
        execution = doc["series"][0]["execution"]
        runs = completed_runs(self.quote)
        for planned, run in zip(self.quote["trials"], runs, strict=True):
            if planned["arm"] == "candidate" and planned["repetition_ids"] == ["1"]:
                run.update(state="failed", charged=dict(zero(), attempts=1, api_usd=3))

        report = price(estimate(self.quote, runs), self.locked, execution=execution)

        self.assertEqual(report["state"], "priced")
        self.assertIsNone(report["reason"])
        self.assertEqual(report["spent"]["api_usd"], 6)
        self.assertEqual(report["spent"]["plan_usd"], 6)
        self.assertGreater(report["to_finish"]["plan_usd"], 0)

    def test_unresolved_snapshot_does_not_price_a_zero_remaining_balance(self) -> None:
        for state, evidence_ok in (
            ("running", True),
            ("ambiguous", True),
            ("completed", False),
        ):
            with self.subTest(state=state, evidence_ok=evidence_ok):
                runs = [
                    dict(
                        series_id="run",
                        trial_id=t["trial_id"],
                        state=state,
                        charged=dict(zero(), attempts=1, plan_usd=1),
                        evidence_ok=evidence_ok,
                    )
                    for t in self.quote["trials"]
                ]
                report = price(estimate(self.quote, runs), None)
                self.assertEqual(report["reason"], "unresolved_coverage")
                self.assertEqual(
                    report["forecast"],
                    {"state": "no_estimate", "reason": "unresolved_coverage"},
                )
                self.assertIsNone(report["to_finish"])
                self.assertIsNone(report["spent"])

    def test_completed_trial_with_an_ambiguous_run_does_not_price_spend(self) -> None:
        execution = self.result(self.locked, "++", "++")["series"][0]["execution"]
        runs = completed_runs(self.quote)
        doc = estimate(self.quote, [*runs, dict(runs[0], state="ambiguous")])

        report = price(doc, self.locked, execution=execution)

        self.assertEqual(report["reason"], "unresolved_coverage")
        self.assertIsNone(report["spent"])

    def test_explicit_malformed_estimates_get_controlled_diagnostics(self) -> None:
        valid = estimate(self.quote, [])
        for doc in (
            dict(valid, quote=None),
            dict(valid, quote={"series_id": "run"}),
            dict(valid, coverage={"costs": {"spent": zero()}}),
            dict(valid, forecast={"state": "estimated", "expected_s": 30}),
        ):
            with self.subTest(doc=doc), self.assertRaises(Invalid):
                index_estimates([doc])


class SeriesHistoryTests(ResultFixture):
    def test_history_orders_and_compares_baselines_separately_from_candidate_delta(
        self,
    ) -> None:
        old = self.run_result("same-base", "+-", "++", end="2026-01-03T00:00:00Z")
        self.profile["baseline"]["roles"][0]["requested_model"] = "older"
        changed = self.run_result(
            "changed-base", "++", "++", end="2026-01-04T00:00:00Z"
        )
        self.catalog["cases"][0]["limits"]["seconds"] = 60
        other = self.run_result(
            "changed-limits", "++", "++", end="2026-01-05T00:00:00Z"
        )
        self.catalog["cases"][0]["limits"]["seconds"] = 30
        self.plan["candidate_id"] = "current-candidate"
        current = self.run_result("now", "+-", "++", end="2026-01-06T00:00:00Z")
        previous = [other, changed, old]
        for doc in previous:
            validate_history(doc)
        rows = history(current["series"][0], previous)
        self.assertEqual(
            [r["series_id"] for r in rows],
            ["same-base", "changed-base", "changed-limits", "now"],
        )
        self.assertEqual(
            [r["baseline_changed"] for r in rows], [False, True, False, False]
        )
        self.assertEqual(rows[1]["baseline_delta"], 0.5)
        self.assertEqual(rows[1]["metric"]["delta"], 0)
        self.assertEqual(rows[2]["reason"], "other_cases")
        self.assertEqual(rows[3]["metric"]["delta"], 0.5)
        self.assertIsNone(rows[3]["baseline_delta"])
        self.assertEqual(rows[3]["candidate_id"], "current-candidate")
        self.assertEqual(rows[3]["baseline_id"], "approved")
        self.assertEqual(rows[3]["cost"]["values"]["candidate"]["value"], 1)
        self.assertEqual(rows[3]["time"]["values"]["candidate"]["value"], 3)

    def test_history_keeps_equal_end_times_but_omits_later_series(self) -> None:
        current = self.run_result("now", end="2026-01-02T00:00:00Z")
        same_time = self.run_result("same-time", end="2026-01-02T01:00:00+01:00")
        later = self.run_result("later", end="2026-01-02T00:00:01Z")

        rows = history(current["series"][0], [later, same_time])

        self.assertEqual([row["series_id"] for row in rows], ["same-time", "now"])

    def test_history_rejects_revised_cases_and_changed_instruments(self) -> None:
        current = self.run_result("now")
        for arm in (self.plan["candidate"], self.profile["baseline"]):
            arm["test_version"] = "2"
        other_conditions = self.run_result("other-conditions")
        for arm in (self.plan["candidate"], self.profile["baseline"]):
            arm["test_version"] = "1"
        self.catalog["cases"][0]["case_version"] = "2"
        self.plan["cases"][0]["case_version"] = "2"
        other_cases = self.run_result("revised-case")

        rows = history(current["series"][0], [other_conditions, other_cases])
        self.assertEqual(
            [row["reason"] for row in rows], ["other_conditions", "other_cases", None]
        )
        self.assertFalse(any(row["baseline_changed"] for row in rows))

    def test_history_rejects_changed_required_case_conditions(self) -> None:
        current = self.run_result("now")["series"][0]
        case = self.catalog["cases"][0]
        selection = self.plan["cases"][0]
        alternate_input = {"file": 2}
        for field, value in (
            ("repetition_ids", ["1", "2", "3"]),
            ("tools", ["read", "grep"]),
            ("initial_sha", "c" * 40),
            ("input_sha256", digest(alternate_input)),
        ):
            with self.subTest(field=field):
                if field == "repetition_ids":
                    self.plan["cases"][0] = dict(selection, repetition_ids=value)
                    self.catalog["cases"][0] = case
                    outcomes = "+++"
                else:
                    self.plan["cases"][0] = selection
                    self.catalog["cases"][0] = dict(case, **{field: value})
                    outcomes = "++"
                locked = freeze(
                    self.catalog, self.profile, dict(self.plan, series_id=field), STAMP
                )
                prior = self.result(
                    locked,
                    outcomes,
                    outcomes,
                    input_data=alternate_input if field == "input_sha256" else None,
                )

                self.assertTrue(prior["series"][0]["comparable"])
                rows = history(current, [prior])
                self.assertEqual(
                    [(row["series_id"], row["reason"]) for row in rows],
                    [(field, "other_cases"), ("now", None)],
                )

    def test_history_ignores_extra_informational_cases(self) -> None:
        current = self.run_result("now")["series"][0]
        self.catalog["cases"].append(
            dict(self.catalog["cases"][0], case_id="informational")
        )
        self.plan["cases"].append(
            dict(self.plan["cases"][0], case_id="informational", scope="informational")
        )
        prior = self.run_result("informational", "+-", "++")

        rows = history(current, [prior])

        self.assertEqual([row["reason"] for row in rows], [None, None])
        self.assertEqual(rows[0]["metric"]["delta"], Decimal("0.5"))

    def test_history_rejects_changed_execution_conditions(self) -> None:
        current = self.run_result("now")
        family = self.catalog["families"][0]
        baseline = self.profile["baseline"]
        candidate = self.plan["candidate"]
        for field, changes in (
            ("level", [(self.plan, "level", "L1")]),
            ("split", [(self.plan, "split", "work"), (family, "split", "work")]),
            ("stop", [(self.plan["stop"], "max_attempts_per_repetition", 3)]),
            (
                "grader_version",
                [(arm, "grader_version", "2") for arm in (baseline, candidate)],
            ),
        ):
            with self.subTest(field=field):
                original = [(obj, key, obj[key]) for obj, key, _ in changes]
                for obj, key, value in changes:
                    obj[key] = value
                try:
                    prior = self.run_result(f"other-{field}")
                finally:
                    for obj, key, value in original:
                        obj[key] = value

                self.assertTrue(prior["series"][0]["comparable"])
                rows = history(current["series"][0], [prior])
                self.assertEqual(
                    [row["reason"] for row in rows], ["other_conditions", None]
                )

    def test_same_model_pair_at_a_new_revision_reports_the_baseline_change(
        self,
    ) -> None:
        old = self.run_result("old", "+-", "++")
        revision = "c" * 40
        self.plan["candidate_sha"] = revision
        for arm in (self.plan["candidate"], self.profile["baseline"]):
            arm["revision"] = revision
        current = self.run_result("now")

        rows = history(current["series"][0], [old])
        self.assertEqual([row["reason"] for row in rows], [None, None])
        self.assertTrue(rows[1]["baseline_changed"])
        self.assertEqual(rows[1]["baseline_delta"], Decimal("0.5"))

    def test_new_quality_baseline_id_marks_a_change_with_same_arm(self) -> None:
        old = self.run_result("old", "+-", "++")
        for document in (self.profile, self.plan, self.plan["rules"][0]["source"]):
            document["quality_baseline_id"] = "reapproved"
        current = self.run_result("now", "+-", "++")

        rows = history(current["series"][0], [old])
        self.assertEqual([row["reason"] for row in rows], [None, None])
        self.assertTrue(rows[1]["baseline_changed"])
        self.assertEqual(rows[1]["baseline_delta"], 0)
        self.assertEqual(rows[1]["metric"]["delta"], Decimal("0.5"))

    def test_history_omits_other_work_units_and_variables(self) -> None:
        current = self.run_result("now")
        metrics = self.profile["metric_profiles"]["quality"]
        metrics["work_unit"] = "decision"
        other_work = self.run_result("other-work")
        metrics["work_unit"] = "review"
        self.plan["variable"]["name"] = "challenger"
        for arm in (self.plan["candidate"], self.profile["baseline"]):
            arm["roles"][0]["role"] = "challenger"
        other_variable = self.run_result("other-variable")

        rows = history(current["series"][0], [other_work, other_variable])
        self.assertEqual([row["series_id"] for row in rows], ["now"])

    def test_history_omits_comparable_claude_control_for_the_same_work(self) -> None:
        current = self.run_result("now")["series"][0]
        control = self.control_result()
        self.assertTrue(control["series"][0]["comparable"])

        rows = history(current, [control])

        self.assertEqual([row["series_id"] for row in rows], ["now"])

    def test_history_uses_the_current_plans_first_required_quality_metric(self) -> None:
        self.profile["metric_profiles"]["quality"]["metrics"].update(
            false_alarms=dict(
                category="quality", direction="lower", unit="count", aggregation="sum"
            ),
            wait_s=dict(category="time", direction="lower", unit="s"),
            confirmed_findings=dict(
                category="quality", direction="higher", unit="count", aggregation="sum"
            ),
        )
        success_rate = self.plan["rules"][0]
        informational = dict(
            success_rate,
            metric="false_alarms",
            direction="lower",
            unit="count",
            scope="informational",
        )
        wait = dict(success_rate, metric="wait_s", direction="lower", unit="s")
        findings = dict(success_rate, metric="confirmed_findings", unit="count")
        self.plan["rules"] = [informational, wait, success_rate, findings]
        prior_plan = dict(
            self.plan,
            series_id="older",
            rules=[findings, success_rate, wait, informational],
        )
        observations = {
            "baseline": {"false_alarms": 1, "confirmed_findings": 1},
            "candidate": {"false_alarms": 0, "confirmed_findings": 2},
        }
        prior = self.result(
            freeze(self.catalog, self.profile, prior_plan, STAMP),
            "+-",
            "++",
            observations=observations,
        )
        current = self.result(
            freeze(self.catalog, self.profile, self.plan, STAMP),
            "++",
            "++",
            observations=observations,
        )

        rows = history(current["series"][0], [prior])

        self.assertEqual(
            [((row["metric"] or {}).get("metric"), row["reason"]) for row in rows],
            [("success_rate", None), ("success_rate", None)],
        )

    def test_prior_row_must_require_the_current_quality_metric(self) -> None:
        self.profile["metric_profiles"]["quality"]["metrics"]["other"] = dict(
            category="quality", unit="s", direction="lower", aggregation="distribution"
        )
        current = self.run_result("current")
        source = self.plan["rules"][0]["source"]
        self.plan["rules"] = [
            dict(
                metric="other",
                scope="required",
                unit="s",
                direction="lower",
                max_regression=0,
                source=source,
            )
        ]
        incompatible = self.run_result("incompatible")
        rows = history(current["series"][0], [incompatible])
        self.assertEqual(rows[0]["reason"], "other_metrics")
        self.assertEqual(rows[1]["metric"]["metric"], "success_rate")

    def test_history_rejects_a_changed_profile_with_the_same_quality_rule(self) -> None:
        prior = self.run_result("old")
        self.profile["metric_profiles"]["quality"]["p95_min_n"] = 30
        current = self.run_result("now")

        rows = history(current["series"][0], [prior])

        self.assertEqual([row["reason"] for row in rows], ["other_metrics", None])
        self.assertIsNone(rows[0]["metric"]["delta"])

    def test_one_model_pair_stays_visible_without_a_history_delta(self) -> None:
        self.plan["cases"][0]["repetition_ids"] = ["1"]
        prior = self.run_result("old", "+", "+")
        current = self.run_result("new", "+", "+")
        rows = history(current["series"][0], [prior])
        self.assertEqual(
            [r["reason"] for r in rows], ["not_comparable", "not_comparable"]
        )
        self.assertTrue(all(r["metric"]["delta"] is None for r in rows))

    def test_history_keeps_planned_series_with_unlinked_archive_sources(self) -> None:
        qa = save_jsonl(
            self.root,
            "old.jsonl",
            [
                {
                    "selector": "model",
                    "agent": "fe",
                    "n": 1,
                    "k": 1,
                    "accepted": True,
                    "cost_usd": 4,
                }
            ],
        )
        review_path = "results/old-review"
        (self.root / review_path).mkdir(parents=True)
        save(
            self.root,
            f"{review_path}/meta.json",
            {
                "run_id": "old-review",
                "case": "test",
                "rep": 1,
                "arm": {"sha": SHA},
                "is_error": False,
                "started": "2026-01-01T00:00:01",
                "wall_s": 7,
            },
        )
        current = self.run_result("now")
        for adapter, source in (
            ("qa", qa),
            ("review", {"root": "r", "path": review_path}),
        ):
            with self.subTest(adapter=adapter):
                locked = freeze(
                    self.catalog,
                    self.profile,
                    dict(self.plan, series_id=adapter),
                    STAMP,
                )
                archived = self.result(
                    locked,
                    "++",
                    "++",
                    extra_sources=(dict(source, adapter=adapter, consent="public"),),
                )
                validate_history(archived)
                rows = history(current["series"][0], [archived])
                self.assertEqual(
                    [(row["series_id"], row["reason"]) for row in rows],
                    [(adapter, "not_comparable"), ("now", None)],
                )

    def test_history_checks_both_ends_of_a_wait_across_retries(self) -> None:
        doc = self.run_result("old")
        attempts = doc["series"][0]["execution"]["attempts"]
        final = attempts[0]
        first = dict(
            final,
            attempt_id="first-attempt",
            execution_status="timeout",
            functional_outcome="unknown",
            started_at="2026-01-01T00:00:00",
            ended_at=None,
            visible_at=None,
        )
        final.update(started_at=None, ended_at=None)
        attempts.insert(0, first)
        with self.assertRaises(Invalid):
            validate_history(doc)

    def test_history_keeps_other_series_when_an_incomplete_end_date_is_invalid(
        self,
    ) -> None:
        current = self.run_result("now", end="2026-01-04T00:00:00Z")
        previous = self.run_result("valid", end="2026-01-03T00:00:00Z")
        for end in ("2026-01-02T00:00:00", "2026-01-02", "bad"):
            with self.subTest(end=end):
                incomplete = self.run_result("incomplete", end=end)["series"][0]
                self.assertFalse(incomplete["comparable"])
                doc = dict(previous, series=[*previous["series"], incomplete])

                validate_history(doc)
                rows = history(current["series"][0], [doc])

                self.assertEqual(
                    [(row["series_id"], row["reason"]) for row in rows],
                    [("incomplete", "not_comparable"), ("valid", None), ("now", None)],
                )
                self.assertEqual(rows[0]["date"], STAMP)

    def test_history_rejects_malformed_attempt_fields_used_in_assessment(self) -> None:
        self.profile["metric_profiles"]["quality"]["metrics"]["confirmed_findings"] = {
            "category": "quality", "unit": "count", "direction": "higher", "aggregation": "sum",
        }
        for field in ("observations", "charges"):
            with self.subTest(field=field):
                doc = self.run_result(field)
                row = doc["series"][0]["execution"]["attempts"][0]
                if field == "observations":
                    row[field]["confirmed_findings"] = {"numerator": 1, "denominator": 2}
                else:
                    row[field][0]["window"] = None

                with self.assertRaises(Invalid):
                    validate_history(doc)

    def test_invalid_end_date_is_rejected_for_comparable_history(self) -> None:
        doc = self.run_result("old")
        doc["series"][0]["execution"]["ended_at"] = "bad"

        with self.assertRaises(Invalid) as bad:
            validate_history(doc)
        self.assertEqual(
            bad.exception.issue["field"], "result.series[0].execution.ended_at"
        )

    def test_missing_nested_history_fields_are_rejected(self) -> None:
        doc = self.run_result("old")
        for field in ("execution", "comparable", "verdict", "rule_results", "metrics"):
            with self.subTest(field=field), self.assertRaises(Invalid):
                validate_history(
                    dict(
                        doc,
                        series=[
                            {k: v for k, v in doc["series"][0].items() if k != field}
                        ],
                    )
                )
        with self.assertRaises(Invalid):
            validate_history(dict(kind="result", schema_version=1))
        with self.assertRaises(Invalid):
            validate_history(dict(doc, series=[dict(doc["series"][0], execution={})]))
