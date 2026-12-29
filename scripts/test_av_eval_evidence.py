import hashlib
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from eval_contract import Invalid, encode, freeze
from eval_evidence import load_evidence, native, reconcile
from test_av_eval_contract import STAMP, inputs, single_arm_inputs
from test_av_eval_experiment import proc, run, telemetry


def save(root: Path, name: str, data: object) -> dict:
    body = encode(data)
    (root / name).write_bytes(body)
    return {"root": "r", "path": name, "sha256": hashlib.sha256(body).hexdigest()}


def trial(
    root: Path,
    plan: dict,
    arm: str = "candidate",
    rep: str = "1",
    outcome: str = "success",
    name: str = "",
) -> dict:
    aid = name or f"{arm}-{rep}"
    case = plan["cases"][0]
    observed = deepcopy(
        plan["candidate"] if arm == "candidate" else plan["profile"]["baseline"]
    )
    for key in ("initial_sha", "input_sha256", "limits", "tools"):
        observed[key] = case[key]
    for role in observed["roles"]:
        role["actual_models"] = [
            {"model": role["requested_model"], "reasoning": role["reasoning"]}
        ]
    proof = {
        "input": save(root, "input", {"file": 1}),
        "execution": save(root, aid + ".run", {"run": aid}),
        "output": save(root, aid + ".out", {"answer": "same"}),
    }
    grade = {
        "attempt_id": aid,
        "outcome": outcome,
        "output_sha256": proof["output"]["sha256"],
        "criterion_id": "detect",
        "grader_version": "1",
        "metrics": {},
    }
    proof["judgment"] = save(root, aid + ".grade", grade)
    return {
        "schema_version": 1,
        "kind": "attempt",
        "attempt_id": aid,
        "series_id": plan["series_id"],
        "plan_sha256": plan["plan_sha256"],
        **({"quality_baseline_id": plan["quality_baseline_id"]} if "quality_baseline_id" in plan else {}),
        "arm": arm,
        "case_id": "test",
        "case_version": "1",
        "repetition_id": rep,
        "retry_of": None,
        "started_at": "2026-01-01T00:00:01Z",
        "ended_at": "2026-01-01T00:00:03Z",
        "visible_at": "2026-01-01T00:00:04Z",
        "queue_s": None,
        "human_wait_s": None,
        "human_active_s": None,
        "observed": observed,
        "usage": {"input": 1, "output": 2, "cache_read": 0, "cache_write": 0},
        "charges": [
            {
                "charge_id": aid,
                "amount": 1,
                "basis": "tariff",
                "unit": "USD",
                "scope": "work",
                "billing_source": "subscription",
                "evidence": "execution",
            }
        ],
        "observations": {},
        "evidence": proof,
        "execution_status": "completed",
    }


class EvidenceTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.roots = {"r": self.root}
        self.plan = freeze(*inputs(), STAMP)
        self.record = trial(self.root, self.plan)

    def test_single_arm_attempt_checks_hash_of_optional_audit_evidence(self) -> None:
        frozen = freeze(*single_arm_inputs(), STAMP)
        record = trial(self.root, frozen, name="attempt-1")
        settings = frozen["experiments"]["candidate"]["profile"]
        audit = run(settings, ["default"], telemetry(settings, proc()))
        ref = save(self.root, "audit.json", audit)
        record["evidence"]["audit"] = ref

        row = native(record, self.roots)
        self.assertNotIn("quality_baseline_id", row)
        self.assertEqual(row["functional_outcome"], "success")

        ref["sha256"] = "0" * 64
        row = native(record, self.roots)
        self.assertEqual(row["functional_outcome"], "unknown")
        self.assertIn(
            {"code": "evidence_mismatch", "field": "evidence.sha256", "proof": "audit"},
            row["issues"],
        )

    def test_bad_path_file_and_hash(self) -> None:
        (self.root / "link").symlink_to(self.root.parent)
        for path in (
            "../secret",
            "/etc/hosts",
            "link/outside",
            "https://test",
            "missing",
            "input",
        ):
            with self.subTest(path=path), self.assertRaises(Invalid):
                load_evidence(
                    {"root": "r", "path": path, "sha256": "0" * 64}, self.roots
                )

    def test_missing_output_and_stale_grades(self) -> None:
        for field in ("attempt_id", "grader_version", "output_sha256"):
            ref = self.record["evidence"]["judgment"]
            grade = {
                "attempt_id": "candidate-1",
                "output_sha256": self.record["evidence"]["output"]["sha256"],
                "grader_version": "1",
                "criterion_id": "detect",
                "outcome": "success",
                "metrics": {},
            }
            grade[field] = "foreign"
            self.record["evidence"]["judgment"] = save(self.root, ref["path"], grade)
            row = native(self.record, self.roots)
            self.assertEqual(row["functional_outcome"], "unknown")
            self.assertIn("invalid_judgment", [r["code"] for r in row["issues"]])
        (self.root / "candidate-1.out").unlink()
        self.assertIn(
            "evidence_missing",
            [r["code"] for r in native(self.record, self.roots)["issues"]],
        )

    def test_fallback_is_not_hidden_by_last_turn(self) -> None:
        self.assertEqual(
            native(self.record, self.roots)["functional_outcome"], "success"
        )
        self.record["observed"]["roles"][0]["actual_models"].insert(
            0, {"model": "c", "reasoning": "high"}
        )
        self.assertEqual(native(self.record, self.roots)["model_status"], "substituted")

    def test_no_model_history_or_end_is_not_a_success(self) -> None:
        self.record["observed"]["roles"][0]["actual_models"] = []
        self.record["ended_at"] = None
        row = native(self.record, self.roots)
        self.assertEqual(row["model_status"], "unknown")
        self.assertEqual(row["functional_outcome"], "unknown")
        self.assertEqual(
            {i["field"] for i in row["issues"]}, {"attempt.ended_at", "actual_models"}
        )

    def test_resume_from_two_on_disk_records(self) -> None:
        complete = native(self.record, self.roots)
        self.record.update(
            ended_at=None, visible_at=None, execution_status="interrupted"
        )
        for field in ("output", "judgment"):
            del self.record["evidence"][field]
        interrupted = native(self.record, self.roots)
        for i, row in enumerate((interrupted, complete)):
            row["evidence"]["record"] = save(self.root, str(i), row)
        self.assertEqual(reconcile([complete, interrupted], 2), ([complete], []))

    def test_a_grade_or_output_cannot_also_prove_execution(self) -> None:
        proof = self.record["evidence"]
        for field in ("judgment", "output"):
            proof["execution"] = proof[field]
            row = native(self.record, self.roots)
            self.assertEqual(row["functional_outcome"], "unknown")
            self.assertIn("evidence_reused", [i["code"] for i in row["issues"]])

    def test_equal_timestamps_follow_retry_links_not_attempt_names(self) -> None:
        first, middle, last = [
            native(trial(self.root, self.plan, name=name), self.roots)
            for name in ("first", "z", "a")
        ]
        for row in (first, middle):
            row.update(
                ended_at=row["started_at"],
                execution_status="error",
                functional_outcome="unknown",
            )
        middle["retry_of"], last["retry_of"] = "first", "z"
        rows, issues = reconcile([last, first, middle], 3)
        self.assertEqual(issues, [])
        self.assertEqual([r["attempt_id"] for r in rows], ["first", "z", "a"])
        last["retry_of"] = "first"
        self.assertIn(
            "invalid_retry", [r["code"] for r in reconcile([first, middle, last], 3)[1]]
        )
        first["retry_of"] = "a"
        self.assertIn(
            "invalid_retry", [r["code"] for r in reconcile([first, last], 3)[1]]
        )

    def test_retry_after_error_not_after_failure(self) -> None:
        first = native(trial(self.root, self.plan, outcome="failure"), self.roots)
        last = native(trial(self.root, self.plan, name="retry"), self.roots)
        last.update(retry_of=first["attempt_id"], started_at=first["ended_at"])
        self.assertTrue(reconcile([first, last], 2)[1])
        first.update(execution_status="error", functional_outcome="unknown")
        rows, problems = reconcile([last, first, deepcopy(first)], 2)
        self.assertEqual(problems, [])
        self.assertEqual(rows, reconcile([first, last], 2)[0])
        self.assertEqual(len(rows), 2)
        self.assertTrue(reconcile([first, last], 1)[1])

    def test_same_id_resume_or_conflict(self) -> None:
        row = native(self.record, self.roots)
        incomplete = dict(
            row,
            execution_status="interrupted",
            ended_at=None,
            visible_at=None,
            functional_outcome="unknown",
            evidence={k: row["evidence"][k] for k in ("input", "execution")},
        )
        self.assertEqual(reconcile([row, incomplete], 2), ([row], []))
        other = deepcopy(row)
        other["charges"][0]["amount"] = 7
        self.assertEqual(reconcile([row, other], 2)[1][0]["code"], "identity_conflict")

    def test_execution_identity_not_shared_input_or_identical_output(self) -> None:
        row = native(self.record, self.roots)
        other = native(trial(self.root, self.plan, rep="2"), self.roots)
        self.assertFalse(reconcile([row, other], 2)[1])
        other["evidence"]["execution"] = dict(row["evidence"]["execution"], path="copy")
        self.assertEqual(reconcile([row, other], 2)[1][0]["code"], "evidence_reused")
        other["evidence"]["execution"]["selector"] = "row:2"
        self.assertFalse(reconcile([row, other], 2)[1])
        other["charges"][0].update(charge_id=row["attempt_id"], amount=9)
        self.assertEqual(reconcile([row, other], 2)[1][0]["code"], "identity_conflict")
