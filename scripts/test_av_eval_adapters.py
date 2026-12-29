import hashlib
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from eval_adapters import read_source
from eval_contract import Invalid, encode, freeze
from eval_result import build_result
from test_av_eval_contract import STAMP, inputs
from test_av_eval_evidence import save, trial


def save_jsonl(root: Path, name: str, records: list[dict]) -> dict:
    body = b"\n".join(map(encode, records))
    (root / name).write_bytes(body)
    return {"root": "r", "path": name, "sha256": hashlib.sha256(body).hexdigest()}


def judge_records(*, provider: str = "p", model: str = "j") -> list[dict]:
    first = {
        "type": "message",
        "id": "m",
        "timestamp": "2026-01-01T00:00:25Z",
        "message": {
            "role": "assistant",
            "provider": provider,
            "model": model,
            "content": [{"type": "text", "text": "PRIVATE"}],
            "stopReason": "toolUse",
            "usage": {
                "input": 1,
                "output": 2,
                "cacheRead": 3,
                "cacheWrite": 4,
                "cost": {"total": Decimal("0.12")},
            },
        },
    }
    last = {
        **first,
        "id": "m2",
        "timestamp": "2026-01-01T00:00:40Z",
        "message": {
            **first["message"],
            "stopReason": "stop",
            "usage": {
                "input": 2,
                "output": 1,
                "cacheRead": 2,
                "cacheWrite": 0,
                "cost": {"total": Decimal("0.23")},
            },
        },
    }
    extra = {
        "type": "model_usage",
        "id": "m",
        "timestamp": "2026-01-01T00:00:50Z",
        "provider": provider,
        "model": model,
        "usage": {
            "input": 4,
            "output": 5,
            "cacheRead": 6,
            "cacheWrite": 7,
            "cost": {"total": Decimal("0.05")},
        },
    }
    return [
        {"type": "title", "title": "PRIVATE"},
        {"type": "session", "id": "judge-id", "timestamp": STAMP},
        {"type": "message", "message": {"role": "user", "content": "PRIVATE"}},
        first,
        last,
        extra,
        first,
        extra,
    ]


def linked_qa_sources(root: Path, frozen: dict, *, accepted: bool = True) -> list[dict]:
    data = [
        {
            "agent": "be",
            "selector": model,
            "resolved_model": model,
            "n": 1,
            "k": 1,
            "cost_usd": 1,
            "accepted": selected,
            "model_ok": True,
            "timeout": False,
        }
        for model, selected in (("a", True), ("b", accepted))
    ]
    ref = save_jsonl(root, "both", data)
    sources = []
    for i, arm in enumerate(("baseline", "candidate"), 1):
        record = trial(root, frozen, arm)
        record["evidence"]["execution"] = dict(ref, selector=f"line:{i}")
        sources.append(
            {
                "adapter": "qa",
                "root": "r",
                "path": "both",
                "consent": "public",
                "attempt_ref": save(root, arm, record),
            }
        )
    return sources


class ArchiveTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for path in ("cases", "results/a", "results/b", "results/c", "results/d"):
            (self.root / path).mkdir(parents=True)

    def read(self, adapter: str, path: str, **extra: object) -> list[dict]:
        source = dict(
            adapter=adapter, path=path, root="r", consent="local_only", **extra
        )
        return read_source(source, {"r": self.root})

    def meta(self, run: str = "a", **extra: object) -> None:
        save(
            self.root,
            f"results/{run}/meta.json",
            dict(
                {
                    "run_id": run,
                    "case": "test",
                    "rep": 1,
                    "arm": {"sha": "b" * 40, "plugin_version": "1"},
                    "cost_usd": 1,
                    "wall_s": 7,
                    "started": STAMP,
                },
                **extra,
            ),
        )

    def test_old_review_and_ungraded_omp(self) -> None:
        save(
            self.root,
            "cases/test.json",
            {"id": "test", "base": "a" * 40, "request": "PRIVATE"},
        )
        self.meta(claude="1", is_error=False)
        save(
            self.root,
            "results/a/judged.json",
            {"run_id": "a", "important_found": ["x"], "important_total": 2},
        )
        (row,) = self.read("review", "results/a")
        self.assertEqual(row["observed"]["edition"], "claude")
        self.assertEqual(row["observations"]["important_found"], 1)
        self.assertNotIn(b"PRIVATE", encode(row))
        self.meta("b", harness={"name": "omp", "version": "1"})
        (other,) = self.read("review", "results/b")
        self.assertTrue(other["issues"])
        self.assertEqual(other["functional_outcome"], "unknown")

    def test_plan_and_pilot(self) -> None:
        save(
            self.root,
            "cases/test.json",
            {"id": "test", "plan_sha256": "e" * 64, "plans": {"b" * 40: "c" * 64}},
        )
        self.meta(review={"kind": "timeout"}, facts={"harness": {"name": "omp"}})
        save(
            self.root,
            "results/a/judged.json",
            {"run_id": "a", "defect_found": ["d"], "defect_refs": 2},
        )
        (row,) = self.read("plan_reviewer", "results/a")
        self.assertEqual(
            (row["execution_status"], row["observations"]["defect_found"]),
            ("timeout", 1),
        )
        self.meta(
            "b",
            run_kind="completed",
            delivery_completed=False,
            tasks_missing=[1],
            summary={"verification": {"fail": 1}},
        )
        (pilot,) = self.read("delivery", "results/b")
        self.assertEqual(pilot["observed"]["input_sha256"], "c" * 64)
        self.assertFalse(pilot["observations"]["delivery_completed"])
        self.assertEqual(pilot["functional_outcome"], "unknown")

    def test_replay_pairs_segments_without_copying_text(self) -> None:
        save(
            self.root,
            "replay",
            {
                "arms": [{"name": "base", "sha": "a"}, {"name": "head", "sha": "b"}],
                "verdict": "PASS",
                "results": {
                    arm: [
                        {
                            "id": "s",
                            "rounds": [{"outcome": "approve", "text": "PRIVATE"}],
                        }
                    ]
                    for arm in ("head", "base")
                },
            },
        )
        rows = self.read("plan_replay", "replay")
        self.assertEqual([r["case_id"] for r in rows], ["s", "s"])
        self.assertNotIn(b"PRIVATE", encode(rows))
        self.assertEqual(rows[0]["observations"]["rounds"], 1)
        self.assertTrue(rows[0]["issues"])

    def test_replay_pairs_by_segment_id_not_position(self) -> None:
        save(
            self.root,
            "replay",
            {
                "arms": [{"name": "base", "sha": "a"}, {"name": "head", "sha": "b"}],
                "results": {
                    "base": [{"id": "x", "rounds": []}, {"id": "y", "rounds": []}],
                    "head": [{"id": "y", "rounds": []}, {"id": "z", "rounds": []}],
                },
            },
        )
        rows = self.read("plan_replay", "replay")
        self.assertEqual(
            [
                r["case_id"]
                for r in rows
                if any(i["code"] == "unpaired_segment" for i in r["issues"])
            ],
            ["x", "z"],
        )

    def test_debug_includes_non_selected_ledger_attempts(self) -> None:
        events = []
        for key in "abcd":
            self.meta(
                key,
                scenario="debug",
                rep=1 if key == "a" else 2,
                run_kind="completed" if key in "ad" else "harness-error",
            )
            events.extend(
                [
                    {"run_id": key, "event": "start", "at": STAMP},
                    {"run_id": key, "event": "end", "cost_usd": 1},
                ]
            )
        (self.root / "ledger").write_bytes(b"\n".join(map(encode, events)))
        fp = {"inputs_sha256": "i", "brief_sha256": "b", "packet_sha256": "p"}
        save(
            self.root,
            "results/scenario",
            {
                "sha": "b" * 40,
                "scenario": "debug",
                "delivery_version": "1",
                "reps": 2,
                "runs": [
                    dict(
                        run_id=key,
                        rep=1 if key == "a" else 2,
                        passed=False,
                        criteria={},
                        **fp,
                    )
                    for key in "ad"
                ],
            },
        )
        for key in "ad":
            save(self.root, f"results/{key}/judge.json", dict(cost_usd=0.25, **fp))
        rows = self.read("debug", "results/scenario", ledger="ledger")
        self.assertEqual(len(rows), 4)
        self.assertEqual(
            sum(c["amount"] for r in rows for c in r["charges"]), Decimal("4.5")
        )
        self.assertEqual(sum(r["execution_status"] == "error" for r in rows), 2)

    def test_missing_retry_directory_uses_only_unambiguous_ledger_identity(
        self,
    ) -> None:
        events = []
        for i, prefix in enumerate(("unknown", "debug__arm__r2", "debug__arm__r2"), 1):
            run = f"{prefix}__20260101-00000{i}"
            events.extend(
                [
                    {"run_id": run, "event": "start", "at": STAMP},
                    {"run_id": run, "event": "end", "cost_usd": 1},
                ]
            )
        (self.root / "ledger").write_bytes(b"\n".join(map(encode, events)))
        run = events[-1]["run_id"]
        (self.root / "results" / run).mkdir()
        self.meta(run, scenario="debug", rep=2, run_kind="completed")
        save(
            self.root,
            "results/scenario",
            {"sha": "b" * 40, "scenario": "debug", "reps": [2], "runs": []},
        )
        source = {
            "adapter": "debug",
            "path": "results/scenario",
            "root": "r",
            "ledger": "ledger",
            "consent": "local_only",
        }
        bundle = {
            "kind": "bundle",
            "schema_version": 1,
            "series": [{"series_id": "archive", "sources": [source]}],
        }
        (entry,) = build_result(bundle, {"r": self.root}, None)["series"]
        group = entry["variants"]["b" * 40]
        self.assertEqual(group["counts"]["retries"], 1)
        self.assertEqual(group["counts"]["unfinished_units"], 0)
        self.assertEqual(group["costs"][0]["per_unit"]["value"], 2)
        self.assertEqual(entry["variants"]["unassigned"]["counts"]["units"], 0)
        self.assertEqual(entry["totals"][0]["total"], 3)
        self.assertIn("debug.meta.json", [i.get("field") for i in entry["reasons"]])

    def test_archived_points_use_selected_attempts_by_agent(self) -> None:
        data = [
            {
                "agent": agent,
                "selector": "model",
                "n": 1,
                "k": k,
                "accepted": selected,
                "points": points,
                "cost_usd": 1,
            }
            for agent, k, selected, points in [
                ("be", 2, True, 10),
                ("fe", 1, True, 20),
                ("be", 1, False, 4),
            ]
        ]
        (self.root / "attempts").write_bytes(b"\n".join(map(encode, data)))
        source = {"adapter": "qa", "path": "attempts", "root": "r", "consent": "public"}
        bundle = {
            "kind": "bundle",
            "schema_version": 1,
            "series": [{"series_id": "qa", "sources": [source]}],
        }
        (entry,) = build_result(bundle, {"r": self.root}, None)["series"]
        variant = entry["variants"]["model"]
        self.assertEqual(variant["points"]["be"]["value"], 10)
        self.assertEqual(variant["points"]["fe"]["value"], 20)
        self.assertEqual(variant["counts"]["successes"], 0)
        self.assertEqual(variant["costs"][0]["total"], 3)

    def test_qa_attempt_and_linked_native_pair(self) -> None:
        plan = freeze(*inputs(), STAMP)
        for arm, model in [("baseline", "a"), ("candidate", "b")]:
            row = {
                "agent": "be",
                "selector": model,
                "n": 1,
                "k": 1,
                "model_ok": True,
                "resolved_model": model,
                "points": 16,
                "cost_usd": 1,
                "accepted": True,
                "invalid": None,
                "timeout": False,
                "format_ok": True,
                "disqualified": False,
            }
            ref = save(self.root, arm + ".jsonl", row)
            record = trial(self.root, plan, arm)
            record["evidence"]["execution"] = dict(ref, selector="line:1")
            link = save(self.root, arm, record)
            (linked,) = self.read("qa", ref["path"], attempt_ref=link)
            self.assertEqual(linked["attempt_id"], arm + "-1")
            self.assertEqual(linked["functional_outcome"], "success")
            ref = save(self.root, arm + ".jsonl", dict(row, resolved_model="other"))
            record["evidence"]["execution"] = dict(ref, selector="line:1")
            with self.assertRaisesRegex(Invalid, "source_mismatch"):
                self.read("qa", ref["path"], attempt_ref=save(self.root, arm, record))
        save(
            self.root,
            "invalid",
            dict(row, model_ok=False, invalid="model fallback to PRIVATE mid-run"),
        )
        (bad,) = self.read("qa", "invalid")
        self.assertEqual(bad["model_status"], "substituted")
        self.assertNotIn(b"PRIVATE", encode(bad))
        self.assertIn("qa.wall_s", [i["field"] for i in bad["issues"]])

    def test_two_linked_rows_in_one_file_do_not_create_extra_attempts(self) -> None:
        catalog, profile, plan = inputs()
        frozen = freeze(catalog, profile, plan, STAMP)
        series = {
            "series_id": plan["series_id"],
            "frozen_plan": save(self.root, "lock", frozen),
            "started_at": STAMP,
            "ended_at": "2026-01-01T00:00:10Z",
            "git_base_sha": plan["git_base_sha"],
            "candidate_sha": plan["candidate_sha"],
        }
        bundle = {"kind": "bundle", "schema_version": 1, "series": [series], "synthetic": True}

        for accepted in (True, False):
            series["sources"] = linked_qa_sources(self.root, frozen, accepted=accepted)
            (result,) = build_result(bundle, {"r": self.root}, profile)["series"]
            self.assertEqual(result["verdict"], "PASS" if accepted else "INCOMPLETE")
            self.assertEqual(result["totals"][0]["total"], 2)
            self.assertEqual(len(result["execution"]["attempts"]), 2)

    def test_judge_session_prices_unique_usage_events_without_message_text(
        self,
    ) -> None:
        save_jsonl(self.root, "judge", judge_records())
        (row,) = self.read("judge_session", "judge")
        self.assertIsNone(row["repetition_id"])
        self.assertEqual(row["observed"], {"edition": "omp"})
        self.assertEqual(row["started_at"], STAMP)
        self.assertEqual(row["ended_at"], "2026-01-01T00:00:50Z")
        self.assertEqual(row["execution_status"], "completed")
        self.assertEqual(
            row["usage"],
            {"p/j": {"input": 7, "output": 8, "cacheRead": 11, "cacheWrite": 11}},
        )
        self.assertNotIn(b"PRIVATE", encode(row))

        bundle = {
            "kind": "bundle",
            "schema_version": 1,
            "series": [
                {
                    "series_id": "archive",
                    "sources": [
                        {
                            "adapter": "judge_session",
                            "path": "judge",
                            "root": "r",
                            "consent": "local_only",
                        }
                    ],
                }
            ],
        }
        (total,) = build_result(bundle, {"r": self.root}, None)["totals"]
        self.assertEqual(total["scopes"], {"judging": Decimal("0.40")})

    def test_judge_session_does_not_report_a_partial_cost(self) -> None:
        records = judge_records()
        del records[5]["usage"]["cost"]
        save_jsonl(self.root, "judge", records)
        (row,) = self.read("judge_session", "judge")
        self.assertFalse(row["charges"])
        self.assertIn(
            {"code": "missing_field", "field": "judge_session.usage.cost.total"},
            row["issues"],
        )

    def test_judge_session_uses_last_assistant_stop_reason(self) -> None:
        for reason, status in (
            ("error", "error"),
            ("aborted", "error"),
            ("length", "interrupted"),
        ):
            with self.subTest(reason=reason):
                records = judge_records()
                records[4]["message"]["stopReason"] = reason
                save_jsonl(self.root, "judge", records)
                (row,) = self.read("judge_session", "judge")
                self.assertEqual(row["execution_status"], status)

    def test_judge_session_requires_an_assistant_response(self) -> None:
        records = judge_records()
        save_jsonl(self.root, "judge", records[:3] + [records[5]])
        with self.assertRaises(Invalid) as error:
            self.read("judge_session", "judge")
        self.assertEqual(
            error.exception.issue,
            {"code": "missing_field", "field": "judge_session.usage"},
        )
        self.assertNotIn("PRIVATE", str(error.exception))

    def test_judge_session_error_does_not_retain_a_malformed_message(self) -> None:
        (self.root / "judge").write_bytes(b'{"message":{"content":"PRIVATE"')
        with self.assertRaises(Invalid) as error:
            self.read("judge_session", "judge")
        self.assertNotIn("PRIVATE", str(error.exception))
        self.assertIsNone(error.exception.__cause__)
        self.assertIsNone(error.exception.__context__)

    def test_bench_minutes_and_card_cost(self) -> None:
        (self.root / "csv").write_text(
            "task,arm,rep,attempt,valid,cost_total_usd,wall_min,planted_found,accepted\n"
            "fixture,arm,1,1,True,0.07,1.5,2,False\n"
        )
        for adapter in ("plan_bench", "slow_bench"):
            (row,) = self.read(adapter, "csv")
            self.assertEqual(row["wall_s"], 90)
            self.assertEqual(row["charges"][0]["amount"], Decimal("0.07"))
            self.assertTrue(row["issues"])
        save(
            self.root,
            "plan_cost.json",
            [
                {
                    "card": "a",
                    "plan": {"cost": 1},
                    "impl": {"cost": 2},
                    "raw_cost": 9,
                    "dup_cost": 6,
                    "review_wall_min": 2,
                }
            ],
        )
        save(
            self.root,
            "timeline.json",
            [{"card": "a", "wall_total_min": 3}, {"card": "b"}],
        )
        card, orphan = self.read("cards", ".")
        self.assertEqual(card["wall_s"], 180)
        self.assertEqual([c["amount"] for c in card["charges"]], [3, Decimal("1.02")])
        self.assertTrue(orphan["issues"])

    def test_consent_before_path_resolution(self) -> None:
        with self.assertRaisesRegex(Invalid, "consent_denied"):
            read_source(
                {"adapter": "qa", "path": "missing", "root": "r", "consent": "denied"},
                {},
            )
