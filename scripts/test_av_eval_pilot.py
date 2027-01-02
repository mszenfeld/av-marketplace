import hashlib
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from eval_contract import Invalid, encode
from eval_pilot import read_pilots


def trial(
    arm: str,
    task: str = "private-task",
    rep: int = 1,
    *,
    role: str = "impl",
    **changes: object,
) -> dict:
    return {
        "role": role,
        "arm": arm,
        "task": task,
        "rep": rep,
        "attempt": 1,
        "model": f"demo/{arm}:high",
        "outcome": "completed",
        "finished": "2026-12-29T08:47:02+00:00",
        "cost_list_usd": Decimal("0.2"),
        "wall_s": 100,
    } | changes


def decision(
    candidate: str = "new", *, role: str = "impl", **changes: object
) -> dict:
    return {
        "role": role,
        "candidate": candidate,
        "baseline": "current",
        "verdict": "warto dalej testować",
        "pairs": [["private-task", 1]],
        "reliability_failures": [],
        "conditions": {},
    } | changes


class PilotTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.roots = {"eval": self.root}

    def write_pilot(
        self, name: str, decisions: list[dict], trials: list[dict], *shared: str
    ) -> dict:
        folder = self.root / name
        folder.mkdir(exist_ok=True)
        (folder / "decisions.json").write_text(json.dumps(decisions), encoding="utf-8")
        (folder / "trials.jsonl").write_bytes(
            b"\n \n" + b"\n".join(map(encode, trials)) + b"\n"
        )
        return {
            "name": name,
            "root": "eval",
            "decisions": f"{name}/decisions.json",
            "trials": [f"{name}/trials.jsonl", *shared],
        }

    def assert_invalid(self, refs: list[dict], code: str, field: str) -> None:
        with self.assertRaises(Invalid) as caught:
            read_pilots(refs, self.roots)
        self.assertEqual(caught.exception.issue, {"code": code, "field": field})

    def test_paired_averages_weight_tasks_equally_and_report_used_dates(self) -> None:
        pairs = [["t1", 1], ["t1", 2], ["t2", 1]]
        baseline = [
            trial("current", "t1", 1, cost_list_usd=Decimal("0.2"), wall_s=100),
            trial("current", "t1", 2, cost_list_usd=Decimal("0.4"), wall_s=200),
            trial("current", "t2", 1, cost_list_usd=Decimal("0.6"), wall_s=300),
        ]
        candidate = [
            trial("new", "t1", 1, model="route:demo/new:low", wall_s=10),
            trial("new", "t1", 2, model="route:demo/new:low", wall_s=20),
            trial(
                "new", "t2", 1, model="route:demo/new:low", wall_s=35,
                finished="2026-12-30T00:01:00Z",
            ),
            trial(
                "new", "unpaired", model="route:demo/new:low", wall_s=999,
                finished="2026-12-31T00:01:00Z",
            ),
        ]
        ref = self.write_pilot("first", [decision(pairs=pairs)], baseline + candidate)
        report = read_pilots([ref], self.roots)
        result, = report["results"]

        self.assertEqual(result["wall_s"], {"baseline": Decimal(225), "candidate": Decimal(25)})
        self.assertEqual(result["cost_usd"], {"baseline": Decimal("0.45"), "candidate": Decimal("0.2")})
        self.assertIsInstance(result["wall_s"]["baseline"], Decimal)
        self.assertEqual(result["candidate"], {"model": "route:demo/new", "reasoning": "low"})
        self.assertEqual((result["pairs"], result["attempts"]), (3, 4))
        self.assertIs(report["synthetic"], False)
        self.assertEqual(report["pilots"], [{
            "name": "first",
            "date": "2026-12-30",
            "sources": [
                {"name": Path(path).name, "sha256": hashlib.sha256((self.root / path).read_bytes()).hexdigest()}
                for path in [ref["decisions"], *ref["trials"]]
            ],
        }])

    def test_three_candidates_have_distinct_results_with_recorded_measures(self) -> None:
        conditions = {
            "recall": None,
            "n_invalid": {"candidate": 1, "baseline": 0, "holds": False},
        }
        refs = [self.write_pilot(
            "first",
            [
                decision("one", role="review"),
                decision("two", role="review", verdict="odpada", conditions=conditions),
                decision("three", role="review", verdict="za mało danych"),
            ],
            [trial(arm, role="review") for arm in ("current", "one", "two", "three")],
        )]
        results = read_pilots(refs, self.roots)["results"]

        self.assertEqual(
            [(r["stage"], r["candidate"]["model"], r["verdict"]) for r in results],
            [
                ("code_review", "demo/one", "continue"),
                ("code_review", "demo/two", "stop"),
                ("code_review", "demo/three", "insufficient"),
            ],
        )
        self.assertEqual(results[1]["measures"], [
            {"label": "wykryte znane błędy", "unit": "fraction", "candidate": None, "baseline": None, "holds": None},
            {"label": "błędne uwagi na przegląd", "unit": "count", "candidate": 1, "baseline": 0, "holds": False},
        ])

    def test_supplement_needs_a_reference_to_the_earlier_trials(self) -> None:
        first = self.write_pilot("first", [decision()], [trial("current"), trial("new")])
        second = self.write_pilot("second", [decision("other")], [trial("other")], *first["trials"])
        report = read_pilots([first, second], self.roots)
        supplemented = report["results"][1]
        self.assertEqual(supplemented["baseline"]["model"], "demo/current")
        self.assertEqual(supplemented["wall_s"]["baseline"], Decimal(100))
        self.assertEqual(report["pilots"][1]["sources"][-1], report["pilots"][0]["sources"][-1])

        second["trials"].pop()
        self.assert_invalid([first, second], "identity_conflict", "pilots[1].pairs")

    def test_later_decision_removes_orphan_by_model_and_role(self) -> None:
        first = self.write_pilot("first", [decision()], [
            trial("current"), trial("new"), trial("carbon"), trial("carbon", role="plan"),
        ])
        second = self.write_pilot("second", [decision("carbon-alias")], [
            trial("carbon-alias", model="demo/carbon:high"),
        ], *first["trials"])
        results = read_pilots([first, second], self.roots)["results"]
        carbon = [r for r in results if r["candidate"]["model"] == "demo/carbon"]
        self.assertEqual(
            [(r["pilot"], r["stage"], r["verdict"]) for r in carbon],
            [("second", "coding", "continue"), ("first", "planning", "insufficient")],
        )
        self.assertIsNone(carbon[1]["baseline"])
        self.assertEqual(carbon[1]["attempts"], 1)

    def test_orphan_counts_each_arm_once_when_a_trial_file_is_shared(self) -> None:
        first = self.write_pilot("first", [], [
            trial("orphan"),
            trial("alias", model="demo/orphan:high", outcome="model_failure"),
        ])
        second = self.write_pilot("second", [], [], *first["trials"])
        report = read_pilots([first, second], self.roots)
        result, = report["results"]
        self.assertEqual((result["pilot"], result["verdict"], result["pairs"]), ("first", "insufficient", 0))
        self.assertEqual((result["attempts"], result["unfinished"]), (2, 1))
        self.assertEqual(result["wall_s"], {"candidate": None, "baseline": None})
        self.assertIsNone(report["pilots"][0]["date"])

    def test_orphan_counts_new_attempts_but_not_copied_records_in_later_pilots(self) -> None:
        completed = trial("orphan")
        first = self.write_pilot("first", [], [completed])
        second = self.write_pilot("second", [], [
            completed,
            trial("alias", model="demo/orphan:high", outcome="model_failure"),
        ])
        result, = read_pilots([first, second], self.roots)["results"]
        self.assertEqual((result["attempts"], result["unfinished"]), (2, 1))

    def test_control_attempt_does_not_change_results_or_synthetic_status(self) -> None:
        attempts = [trial("current"), trial("new")]
        control = trial("current", rep=0, wall_s=999)
        ref = self.write_pilot("first", [decision()], attempts)
        original_report = read_pilots([ref], self.roots)
        self.write_pilot("first", [decision()], [*attempts, control | {"synthetic": True}])
        controlled_report = read_pilots([ref], self.roots)
        self.assertIs(controlled_report["synthetic"], False)
        self.assertEqual(controlled_report["results"], original_report["results"])

        self.write_pilot("first", [decision()], [*attempts, control | {"rep": 1}])
        self.assert_invalid([ref], "identity_conflict", "pilots[0].trials")

    def test_supplement_skips_stage_control_attempts(self) -> None:
        first = self.write_pilot("first", [decision()], [
            trial("current", result={"points": 4}), trial("new"),
        ])
        attempts = [trial("other", stage="kimi")]
        second = self.write_pilot("second", [decision("other")], attempts, *first["trials"])
        original = read_pilots([first, second], self.roots)

        self.write_pilot("second", [decision("other")], [
            *attempts,
            trial(
                "current", stage="control", cost_list_usd=Decimal("3.5"), wall_s=999,
                finished="2026-12-31", result={"points": 1},
            ),
            trial("other", stage="control", attempt=2, outcome="harness_failure"),
            trial("control-only", stage="control"),
        ], *first["trials"])
        controlled = read_pilots([first, second], self.roots)

        self.assertEqual(controlled["results"], original["results"])
        self.assertEqual([pilot["date"] for pilot in controlled["pilots"]],
                         [pilot["date"] for pilot in original["pilots"]])

    def test_control_attempts_require_only_a_valid_rep(self) -> None:
        ref = self.write_pilot("first", [], [{"rep": 0}, {"rep": 1, "stage": "control"}])
        self.assertEqual(read_pilots([ref], self.roots)["results"], [])

        for row, code in (
            ({"stage": "control"}, "missing_field"),
            ({"rep": -1, "stage": "control"}, "invalid_field"),
            ({"rep": True, "stage": "control"}, "invalid_field"),
        ):
            with self.subTest(row=row):
                self.write_pilot("first", [], [row])
                self.assert_invalid([ref], code, "pilots[0].rep")

    def test_identical_copies_count_once_and_retries_use_latest_non_harness_attempt(self) -> None:
        picked = trial("new", attempt=3, cost_list_usd=Decimal("0.7"), wall_s=40)
        copies = self.write_pilot("copies", [], [picked])
        ref = self.write_pilot("first", [decision()], [
            picked,
            trial("new", attempt=1, outcome="harness_failure", wall_s=999),
            trial("new", attempt=2, wall_s=200),
            trial("current"),
        ], *copies["trials"])
        result, = read_pilots([ref], self.roots)["results"]
        self.assertEqual((result["attempts"], result["unfinished"]), (3, 1))
        self.assertEqual((result["wall_s"]["candidate"], result["cost_usd"]["candidate"]), (Decimal(40), Decimal("0.7")))

    def test_later_harness_failure_does_not_displace_eligible_attempt(self) -> None:
        ref = self.write_pilot("first", [decision()], [
            trial("current"), trial("new"),
            trial("new", attempt=2, outcome="harness_failure", wall_s=999, finished="2026-12-31"),
        ])
        report = read_pilots([ref], self.roots)
        self.assertEqual(report["results"][0]["wall_s"]["candidate"], Decimal(100))
        self.assertEqual(report["pilots"][0]["date"], "2026-12-29")

    def test_qa_counts_full_sets_and_reliability_separately(self) -> None:
        pairs = [[task, rep] for task in ("be", "fe") for rep in range(1, 6)]
        ref = self.write_pilot("qa", [decision(
            role="qa", pairs=pairs, complete_pairs=list(range(1, 6)),
            verdict="nie warto", reliability_failures=["private-task r5: wrong report format"],
        )], [
            trial(arm, task, rep, role="qa")
            for task, rep in pairs for arm in ("current", "new")
        ])
        report = read_pilots([ref], self.roots)
        result, = report["results"]
        self.assertEqual((result["stage"], result["verdict"]), ("app_testing", "stop"))
        self.assertEqual((result["pairs"], result["complete_pairs"]), (10, 5))
        self.assertEqual((result["attempts"], result["unfinished"], result["reliability_failures"]), (10, 0, 1))
        self.assertNotIn(b"wrong report format", encode(report))

    def test_each_average_requires_a_value_from_every_pair(self) -> None:
        first = trial("new", cost_list_usd=None)
        second = trial("new", rep=2, cost_list_usd=0, wall_s=0)
        missing_wall = trial("current", rep=2)
        del missing_wall["wall_s"]
        ref = self.write_pilot("first", [decision(pairs=[["private-task", 1], ["private-task", 2]])], [
            first, second, trial("current"), missing_wall,
        ])
        result, = read_pilots([ref], self.roots)["results"]
        self.assertEqual(result["cost_usd"], {"candidate": None, "baseline": Decimal("0.2")})
        self.assertEqual(result["wall_s"], {"candidate": Decimal(50), "baseline": None})

    def test_decision_without_pairs_has_no_averages(self) -> None:
        ref = self.write_pilot("first", [decision(pairs=[], verdict="za mało danych")], [
            trial("new", "t1"), trial("current", "t2"),
        ])
        report = read_pilots([ref], self.roots)
        result, = report["results"]
        self.assertEqual((result["pairs"], result["complete_pairs"], result["verdict"]), (0, None, "insufficient"))
        self.assertEqual(result["cost_usd"], {"candidate": None, "baseline": None})
        self.assertIsNone(report["pilots"][0]["date"])

    def test_missing_duplicate_and_invalid_decision_fields(self) -> None:
        no_verdict = decision()
        del no_verdict["verdict"]
        for decisions, code, field in (
            ([no_verdict], "missing_field", "verdict"),
            ([decision(), decision()], "duplicate_id", "candidate"),
            ([decision(verdict="nieznany")], "invalid_field", "verdict"),
            ([decision(role="other")], "invalid_field", "role"),
            ([decision(conditions={"other": None})], "invalid_field", "conditions"),
            ([decision(pairs=[["private-task", True]])], "invalid_field", "pairs"),
        ):
            with self.subTest(code=code, field=field):
                ref = self.write_pilot("first", decisions, [trial("new"), trial("current")])
                self.assert_invalid([ref], code, f"pilots[0].{field}")

    def test_copies_in_different_files_cannot_disagree_on_result_types(self) -> None:
        first = self.write_pilot("first", [], [
            trial("new", result={"hidden_test_passed": True}),
        ])
        second = self.write_pilot("second", [], [
            trial("new", result={"hidden_test_passed": 1}),
        ], *first["trials"])
        self.assert_invalid([first, second], "identity_conflict", "pilots[1].trials")

    def test_trials_cannot_disagree_on_an_arms_model(self) -> None:
        ref = self.write_pilot("first", [decision()], [
            trial("new"), trial("new", rep=2, model="demo/other:high"), trial("current"),
        ])
        self.assert_invalid([ref], "identity_conflict", "pilots[0].model")

    def test_decision_cannot_pair_only_a_harness_failure(self) -> None:
        ref = self.write_pilot("first", [decision()], [trial("new", outcome="harness_failure"), trial("current")])
        self.assert_invalid([ref], "identity_conflict", "pilots[0].pairs")

    def test_missing_file_uses_evidence_error(self) -> None:
        ref = self.write_pilot("first", [], [])
        ref["trials"].append("missing.jsonl")
        self.assert_invalid([ref], "evidence_missing", "pilots[0].trials")

    def test_synthetic_status_spans_trials_and_pilots(self) -> None:
        first = self.write_pilot("first", [], [trial("new", synthetic=True)])
        self.assertIs(read_pilots([first], self.roots)["synthetic"], True)
        second = self.write_pilot("second", [], [trial("current")])
        self.assert_invalid([first, second], "mixed_synthetic", "pilots[1].synthetic")
        self.assert_invalid([second, first], "mixed_synthetic", "pilots[1].synthetic")
        mixed = self.write_pilot("mixed", [], [trial("new", synthetic=True), trial("current")])
        self.assert_invalid([mixed], "mixed_synthetic", "pilots[0].synthetic")

    def test_no_pilots_have_no_synthetic_status(self) -> None:
        self.assertEqual(read_pilots([], self.roots), {"synthetic": None, "pilots": [], "results": []})
