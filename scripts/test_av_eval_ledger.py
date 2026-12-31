import multiprocessing
import os
import random
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
from multiprocessing.connection import Connection
from pathlib import Path
from threading import Barrier
from typing import Any

from eval_budget import DIMENSIONS, build_quote, zero
from eval_contract import Invalid, freeze
from eval_experiment import audit
from eval_ledger import Ledger
from eval_result import build_result
from test_av_eval_budget import documents, offer, single_arm_documents, tariff_entry
from test_av_eval_contract import STAMP, configured_arm, inputs, role_comparison_inputs
from test_av_eval_evidence import save, trial
from test_av_eval_experiment import proc, telemetry


def stamp(seconds: int) -> str:
    return (
        (datetime.fromisoformat(STAMP) + timedelta(seconds=seconds))
        .isoformat()
        .replace("+00:00", "Z")
    )


def period(**limits: int | Decimal) -> dict:
    return {
        "kind": "period",
        "schema_version": 1,
        "period_id": "year",
        "starts_at": STAMP,
        "ends_at": "2027-01-01T00:00:00Z",
        "limits": dict.fromkeys(DIMENSIONS, 100_000_000) | limits,
        "approved": True,
        "approval_ref": "owner approval",
    }


def settings(parts: tuple[dict, dict, dict], item: dict) -> dict:
    frozen, budget, _ = parts
    if item["stage"] == "judging":
        config = {
            "grader_version": frozen["candidate"]["grader_version"],
            "roles": budget["judging"]["roles"],
        }
    else:
        config = (
            frozen["candidate"]
            if item["arm"] == "candidate"
            else frozen["profile"]["baseline"]
        )
    return config | {key: item[key] for key in ("experiment_sha256", "uses") if key in item}


def actual_routes(parts: tuple[dict, dict, dict], item: dict) -> list[dict]:
    return [
        {k: role[k] for k in ("role", "reasoning", "operator", "billing_source")}
        | {"model": role["requested_model"]}
        for role in settings(parts, item)["roles"]
    ]


def work(quote: dict, arm: str = "candidate", rep: str = "1") -> dict:
    return next(
        t for t in quote["trials"] if t["stage"] == arm and t["repetition_ids"] == [rep]
    )


def judge(quote: dict, item: dict) -> dict:
    return next(t for t in quote["trials"] if item["trial_id"] in t["depends_on"])


def settlement(
    run: dict,
    routes: list[dict],
    *,
    cost: Decimal | int | None = 1,
    api: int | None = 0,
    status: str = "timeout",
    error: str | None = None,
    result: dict | None = None,
) -> dict:
    return {
        "kind": "settlement",
        "schema_version": 1,
        "run_id": run["run_id"],
        "status": status,
        "error": error,
        "routes": routes,
        "usage": {
            "api_usd": api,
            "plan_usd": cost,
            "tokens": 3,
            "turns": 1,
            "calls": 1,
            "seconds": 2,
        },
        "result": result,
    }


def file_result(root: Path, record: dict) -> dict:
    return {"attempt_id": record["attempt_id"]} | {
        role: {"path": str(root / ref["path"]), "sha256": ref["sha256"]}
        for role, ref in record["evidence"].items()
        if role in ("execution", "output", "audit")
    }


def experiment_comparison(series_id: str = "run", variant: str = "standard") -> tuple[dict, dict, dict]:
    catalog, profile, plan = role_comparison_inputs()
    plan["series_id"] = series_id
    plan["experiments"]["baseline"]["profile"]["routes"]["claude"]["variant"] = variant
    # Keep the same route for unchanged roles; only plan switches to Google.
    plan["experiments"]["candidate"]["profile"]["routes"]["claude"]["variant"] = variant
    _, budget, tariff = documents(judging_per=None)
    tariff["entries"] = [
        tariff_entry(role["requested_model"], operator=role["operator"])
        for arm in (profile["baseline"], plan["candidate"])
        for role in arm["roles"]
    ]
    return freeze(catalog, profile, plan, STAMP), budget, tariff


def audited_record(
    root: Path, frozen: dict, item: dict, grant: dict, *,
    response: dict | None = None, omit_role: bool = False, run_id: str | None = None,
    forged: bool = False, outcome: str = "success", start: int = 1,
    raw: dict | None = None,
) -> dict:
    stage = "judging" if item["stage"] == "judging" else item["arm"]
    policy = frozen["experiments"][stage]
    aid = f"attempt-{grant['run_id']}"
    record = trial(root, frozen, item["arm"], item["repetition_ids"][0], outcome, aid)
    record.update(started_at=stamp(start), ended_at=stamp(start + 2), visible_at=stamp(start + 2))
    if raw is None:
        names = policy["uses"][:1] if omit_role else policy["uses"]
        procs = [proc(str(i), name, "0" if i else None) for i, name in enumerate(names)]
        raw = telemetry(policy["profile"], *procs)
    if response:
        raw["responses"][0].update(response)
    checked = audit(
        policy["profile"], policy["uses"], raw,
        run_id=run_id or grant["run_id"], attempt_id=aid,
    )
    if forged:
        checked.update(quality="accepted", deviations=[])
    record["evidence"]["audit"] = save(root, aid + ".audit", checked)
    return record


def audit_bundle(root: Path, frozen: dict, records: list[dict], stop: str | None = None) -> dict:
    return {"kind": "bundle", "schema_version": 1, "synthetic": True, "series": [{
        "series_id": frozen["series_id"],
        "git_base_sha": frozen["git_base_sha"],
        "candidate_sha": frozen["candidate_sha"],
        "frozen_plan": save(root, frozen["series_id"] + ".frozen", frozen),
        "started_at": STAMP, "ended_at": stamp(10), "stop_reason": stop,
        "sources": [
            dict(adapter="native", consent="public", **save(root, r["attempt_id"] + ".json", r))
            for r in records
        ],
    }]}


def claim_worker(
    path: Path,
    series: str,
    item: str,
    config: dict,
    barrier: Barrier,
    pipe: Connection,
    crash: bool,
) -> None:
    with pipe:
        barrier.wait(8)
        reply = Ledger(path).claim(series, item, config, 1000, "worker", stamp(1))
        pipe.send(reply)
        if crash and reply["decision"] == "granted":
            os._exit(1)


def settle_worker(path: Path, bill: dict, pipe: Connection) -> None:
    with pipe:
        try:
            reply = Ledger(path).settle(bill, stamp(3))
        except Invalid as error:
            reply = error.issue
        pipe.send(reply)


def interrupt_period_write(path: Path) -> None:
    with closing(sqlite3.connect(path, isolation_level=None)) as connection:
        connection.execute("PRAGMA cache_size=2")
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("UPDATE periods SET approval_ref=?", ("interrupted" * 4096,))
        os._exit(1)


class LedgerTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "db" / "budget.sqlite3"
        self.ledger = Ledger(self.path)
        self.launched = 0

    def approve(self, parts: tuple[dict, dict, dict], *, at: str = STAMP) -> dict:
        quote = build_quote(*parts, at)
        cap = quote["totals"]["maximum"]
        return self.ledger.approve(
            *parts, cap["api_usd"], cap["plan_usd"], "approved", at
        )

    def claim(
        self, parts: tuple[dict, dict, dict], item: dict, second: int = 1, **change: Any
    ) -> dict:
        args = {
            "config": settings(parts, item),
            "input_tokens": 1000,
            "requester": "cli",
            "at": stamp(second),
        }
        reply = self.ledger.claim(
            parts[0]["series_id"], item["trial_id"], **(args | change)
        )
        self.launched += reply["decision"] == "granted"
        return reply

    def parallel_claims(
        self, parts: tuple[dict, dict, dict], trials: list[dict], *, crash: bool = False
    ) -> list[dict]:
        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(len(trials))
        children = []
        replies = []
        try:
            for item in trials:
                reader, sender = ctx.Pipe(duplex=False)
                process = ctx.Process(
                    target=claim_worker,
                    args=(
                        self.path,
                        parts[0]["series_id"],
                        item["trial_id"],
                        settings(parts, item),
                        barrier,
                        sender,
                        crash,
                    ),
                )
                children.append((process, reader))
                with sender:
                    process.start()
            for process, reader in children:
                self.assertTrue(reader.poll(10), "worker did not return a decision")
                reply = reader.recv()
                replies.append(reply)
                self.launched += reply["decision"] == "granted"
                process.join(10)
                self.assertEqual(
                    process.exitcode, int(crash and reply["decision"] == "granted")
                )
        finally:
            for process, reader in children:
                reader.close()
                if process.is_alive():
                    process.terminate()
                    process.join(5)
                process.close()
        return replies

    def complete(
        self,
        parts: tuple[dict, dict, dict],
        item: dict,
        run: dict,
        second: int,
        *,
        cost: Decimal | int = 1,
        outcome: str = "success",
        record_retry: str | None = None,
    ) -> dict:
        record = trial(
            self.root,
            parts[0],
            item["arm"],
            item["repetition_ids"][0],
            outcome,
            run["run_id"],
        )
        record.update(
            started_at=stamp(second - 2),
            ended_at=stamp(second),
            visible_at=stamp(second),
            retry_of=record_retry,
        )
        record["charges"][0]["amount"] = cost
        reply = self.ledger.settle(
            settlement(
                run,
                actual_routes(parts, item),
                status="completed",
                cost=cost,
                result=file_result(self.root, record),
            ),
            stamp(second),
        )
        self.assertEqual(reply["state"], "completed")
        return record

    def assert_decision(self, reply: dict, decision: str, reason: str) -> None:
        self.assertEqual((reply["decision"], reply.get("reason")), (decision, reason))

    def report(self, *series: tuple[dict, list[dict]]) -> dict:
        bundle = []
        for plan, records in series:
            sid = plan["series_id"]
            status = self.ledger.status(sid, stamp(100))
            bundle.append(
                {
                    "series_id": sid,
                    "git_base_sha": plan["git_base_sha"],
                    "candidate_sha": plan["candidate_sha"],
                    "started_at": status["started_at"],
                    "ended_at": status["ended_at"],
                    "stop_reason": status["bundle_stop_reason"],
                    "frozen_plan": save(self.root, f"{sid}.lock", plan),
                    "sources": [
                        dict(
                            adapter="native",
                            consent="public",
                            **save(self.root, f"{sid}-{idx}.json", record),
                        )
                        for idx, record in enumerate(records)
                    ],
                }
            )
        return build_result(
            {"kind": "bundle", "schema_version": 1, "series": bundle, "synthetic": True},
            {"r": self.root},
            inputs()[1],
        )

    def test_experiment_audit_is_bound_to_the_run_and_evidence_hash(self) -> None:
        self.ledger.set_period(period(), STAMP)
        catalog, metrics, plan, budget, tariff = single_arm_documents()
        parts = (freeze(catalog, metrics, plan, STAMP), budget, tariff)
        quote = self.approve(parts)
        first, second = [work(quote, rep=rep) for rep in ("1", "2")]
        left, right = self.claim(parts, first), self.claim(parts, second)
        routes = actual_routes(parts, first)
        record = audited_record(self.root, parts[0], first, left)
        result = file_result(self.root, record)
        swapped = audited_record(self.root, parts[0], first, left, run_id=right["run_id"])
        for invalid, code, field in (
            ({k: v for k, v in result.items() if k != "audit"}, "missing_audit", "settlement.result.audit"),
            (result | {"audit": file_result(self.root, swapped)["audit"]}, "identity_conflict", "experiment_audit.run_id"),
            (result | {"audit": result["audit"] | {"sha256": "0" * 64}}, "evidence_mismatch", "settlement.result.audit.sha256"),
        ):
            with self.subTest(field=field), self.assertRaises(Invalid) as bad:
                self.ledger.settle(settlement(left, routes, status="completed", result=invalid), stamp(3))
            self.assertEqual(bad.exception.issue, {"code": code, "field": field})
            snapshot = self.ledger.status("run", stamp(3))["coverage"]
            self.assertEqual(snapshot["states"][first["trial_id"]], "running")
            self.assertEqual(snapshot["costs"]["reserved"]["attempts"], 2)

        result["audit"] = file_result(self.root, audited_record(self.root, parts[0], first, left))["audit"]
        reply = self.ledger.settle(settlement(left, routes, status="completed", result=result), stamp(3))
        self.assertEqual(reply["state"], "completed")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires FIFO support")
    def test_settlement_rejects_fifo_audit_without_blocking(self) -> None:
        self.ledger.set_period(period(), STAMP)
        catalog, metrics, plan, budget, tariff = single_arm_documents()
        parts = (freeze(catalog, metrics, plan, STAMP), budget, tariff)
        item = work(self.approve(parts))
        grant = self.claim(parts, item)
        result = file_result(self.root, audited_record(self.root, parts[0], item, grant))
        fifo = self.root / "audit.fifo"
        os.mkfifo(fifo)
        result["audit"]["path"] = str(fifo)
        bill = settlement(grant, actual_routes(parts, item), status="completed", result=result)

        ctx = multiprocessing.get_context("spawn")
        reader, sender = ctx.Pipe(duplex=False)
        child = ctx.Process(target=settle_worker, args=(self.path, bill, sender))
        with reader:
            with sender:
                child.start()
            try:
                self.assertTrue(reader.poll(5), "settlement blocked on the audit FIFO")
                self.assertEqual(
                    reader.recv(), {"code": "missing_audit", "field": "settlement.result.audit"}
                )
            finally:
                if child.is_alive():
                    child.terminate()
                child.join(5)
                child.close()

    def test_fallback_and_missing_used_role_disqualify(self) -> None:
        for response, missing, over_limit in (
            ({"fallback": True}, False, False),
            ({"fallback": True}, False, True),
            (None, True, False),
        ):
            with self.subTest(response=response, missing=missing, over_limit=over_limit):
                ledger = Ledger(self.root / f"deviation-{missing}-{over_limit}.sqlite3")
                ledger.set_period(period(), STAMP)
                catalog, metrics, plan, budget, tariff = single_arm_documents()
                policy = plan["experiments"]["candidate"]
                if missing:
                    policy["uses"].append("code_review")
                    plan["candidate"] = configured_arm(policy["profile"], policy["uses"], plan["candidate"])
                frozen = freeze(catalog, metrics, plan, STAMP)
                parts = (frozen, budget, tariff)
                quote = build_quote(*parts, STAMP)
                cap = quote["totals"]["maximum"]
                ledger.approve(*parts, cap["api_usd"], cap["plan_usd"], "approved", STAMP)
                item = work(quote)
                grant = ledger.claim("run", item["trial_id"], settings(parts, item), 1000, "test", stamp(1))
                record = audited_record(self.root, frozen, item, grant, response=response,
                                        omit_role=missing, forged=True)
                routes = actual_routes(parts, item)
                if missing:
                    routes.pop()
                cost = grant["reserved"]["plan_usd"] + 1 if over_limit else 1
                reply = ledger.settle(
                    settlement(grant, routes, status="completed", cost=cost,
                               result=file_result(self.root, record)),
                    stamp(3),
                )
                snapshot = ledger.status("run", stamp(3))
                self.assertEqual(reply["state"], "failed")
                self.assertEqual(snapshot["stop_reason"], "experiment_deviation")
                self.assertEqual(snapshot["coverage"]["costs"]["spent"]["plan_usd"], cost)
                with self.assertRaisesRegex(Invalid, "not_retryable"):
                    ledger.resume("run", "retry", stamp(4))

    def test_ambiguous_deviation_stops_and_keeps_the_reservation_until_replayed(self) -> None:
        catalog, metrics, plan, budget, tariff = single_arm_documents()
        parts = (freeze(catalog, metrics, plan, STAMP), budget, tariff)
        policy = parts[0]["experiments"]["candidate"]
        unrelated = documents(series_id="unrelated")
        proof = self.root / "receipt"
        proof.write_text("confirmed charge")
        for case in ("fallback", "orphan_response", "unknown_process", "missing_response"):
            with self.subTest(case=case):
                self.ledger = Ledger(self.root / f"{case}.sqlite3")
                self.ledger.set_period(period(), STAMP)
                item = work(self.approve(parts))
                other = work(self.approve(unrelated), "baseline")
                grant = self.claim(parts, item)
                raw = telemetry(policy["profile"], proc("0", policy["uses"][0]))
                if case == "fallback":
                    raw["responses"][0]["fallback"] = True
                elif case == "orphan_response":
                    raw["responses"].append(
                        raw["responses"][0] | {"request_id": "extra", "host": "foreign.example"}
                    )
                elif case == "unknown_process":
                    raw["requests"].append({"request_id": "extra", "process_id": "unknown"})
                    raw["responses"].append(
                        raw["responses"][0] | {"request_id": "extra", "host": "foreign.example"}
                    )
                elif case == "missing_response":
                    raw["responses"].clear()

                record = audited_record(self.root, parts[0], item, grant, raw=raw)
                result = file_result(self.root, record)
                routes = actual_routes(parts, item)
                pending = settlement(grant, routes, status="completed", cost=None, result=result)
                reply = self.ledger.settle(pending, stamp(3))
                self.assertEqual((reply["state"], reply["unbounded"]), ("ambiguous", True))
                self.assert_decision(
                    self.claim(unrelated, other, 3), "refused", "unreconciled_charge"
                )
                state = self.ledger.status("run", stamp(3))
                self.assertEqual(state["stop_reason"], "experiment_deviation")
                self.assertEqual(state["coverage"]["costs"]["reserved"], grant["reserved"])
                with self.assertRaisesRegex(Invalid, "not_retryable"):
                    self.ledger.resume("run", "retry", stamp(4))

                audited = Path(result["audit"]["path"])
                original = audited.read_bytes()
                audited.write_bytes(b"tampered")
                final = settlement(grant, routes, status="completed", result=result)
                with self.assertRaisesRegex(Invalid, "evidence_mismatch"):
                    self.ledger.reconcile(final, proof, stamp(4))
                audited.write_bytes(original)
                self.assertEqual(self.ledger.reconcile(final, proof, stamp(4))["state"], "failed")
                state = self.ledger.status("run", stamp(4))
                self.assertEqual(state["coverage"]["costs"]["reserved"], zero())
                self.assertEqual(state["coverage"]["costs"]["spent"]["plan_usd"], 1)
                self.assertEqual(state["bundle_stop_reason"], "experiment_deviation")
                self.assertEqual(self.claim(unrelated, other, 4)["decision"], "granted")

    def test_timeout_audit_route_deviations_stop_series(self) -> None:
        catalog, metrics, plan, budget, tariff = single_arm_documents()
        parts = (freeze(catalog, metrics, plan, STAMP), budget, tariff)
        unrelated = documents(series_id="unrelated")
        receipt = self.root / "receipt"
        receipt.write_text("confirmed charge")
        for field, value in (("host", "foreign.example"), ("fallback", True)):
            for cost in (1, None):
                with self.subTest(field=field, cost=cost):
                    self.ledger = Ledger(self.root / f"{field}-{cost}.sqlite3")
                    self.ledger.set_period(period(), STAMP)
                    item = work(self.approve(parts))
                    other = work(self.approve(unrelated), "baseline")
                    grant = self.claim(parts, item)
                    record = audited_record(
                        self.root, parts[0], item, grant,
                        response={"error": "timeout", field: value},
                    )
                    routes = actual_routes(parts, item)
                    result = file_result(self.root, record)
                    bill = settlement(grant, routes, cost=cost, result=result)
                    reply = self.ledger.settle(bill, stamp(3))
                    self.assertEqual(
                        (reply["state"], reply["unbounded"]),
                        ("ambiguous", True) if cost is None else ("failed", False),
                    )
                    self.assertEqual(
                        self.ledger.status("run", stamp(3))["stop_reason"],
                        "experiment_deviation",
                    )

                    if cost is None:
                        self.assert_decision(
                            self.claim(unrelated, other, 3), "refused", "unreconciled_charge"
                        )
                        Path(result["audit"]["path"]).unlink()
                        final = settlement(grant, routes, result=result)
                        reconciled = self.ledger.reconcile(final, receipt, stamp(4))
                        self.assertEqual(
                            (reconciled["state"], reconciled["charged"]["plan_usd"]),
                            ("failed", 1),
                        )

                    self.assert_decision(self.claim(parts, item, 5), "refused", "stopped")
                    self.assertEqual(self.claim(unrelated, other, 5)["decision"], "granted")

    def test_interruption_with_no_successful_response_can_retry(self) -> None:
        catalog, metrics, plan, budget, tariff = single_arm_documents()
        parts = (freeze(catalog, metrics, plan, STAMP), budget, tariff)
        receipt = self.root / "receipt"
        receipt.write_text("confirmed charge")
        for supply_audit in (True, False):
            with self.subTest(supply_audit=supply_audit):
                self.ledger = Ledger(self.root / f"interrupted-{supply_audit}.sqlite3")
                self.ledger.set_period(period(), STAMP)
                item = work(self.approve(parts))
                grant = self.claim(parts, item)
                record = audited_record(
                    self.root, parts[0], item, grant, response={"error": "interrupted"}
                )
                result = file_result(self.root, record)
                if not supply_audit:
                    result.pop("audit")
                routes = actual_routes(parts, item)
                bill = settlement(grant, routes, status="interrupted", cost=None, result=result)
                pending = self.ledger.settle(bill, stamp(3))
                self.assertEqual((pending["state"], pending["unbounded"]), ("ambiguous", False))
                self.assertIsNone(self.ledger.status("run", stamp(3))["stop_reason"])

                if supply_audit:
                    Path(result["audit"]["path"]).unlink()
                final = settlement(grant, routes, status="interrupted", result=result)
                self.assertEqual(self.ledger.reconcile(final, receipt, stamp(4))["state"], "failed")
                retry = self.claim(parts, item, 5)
                self.assertEqual(retry["decision"], "granted")
                self.assertEqual(retry["retry_of"], grant["run_id"])

    def test_reconciling_verified_result_with_lost_audit_releases_global_block(self) -> None:
        for response, state, stop in (
            (None, "completed", None),
            ({"fallback": True}, "failed", "experiment_deviation"),
        ):
            with self.subTest(state=state):
                self.ledger = Ledger(self.root / f"{state}.sqlite3")
                self.ledger.set_period(period(), STAMP)
                catalog, metrics, plan, budget, tariff = single_arm_documents()
                parts = (freeze(catalog, metrics, plan, STAMP), budget, tariff)
                unrelated = documents(series_id="unrelated")
                item = work(self.approve(parts))
                other = work(self.approve(unrelated), "baseline")
                grant = self.claim(parts, item)
                record = audited_record(self.root, parts[0], item, grant, response=response)
                result = file_result(self.root, record)
                bill = settlement(grant, [], status="completed", cost=None, result=result)
                pending = self.ledger.settle(bill, stamp(3))
                self.assertEqual((pending["state"], pending["unbounded"]), ("ambiguous", True))
                Path(result["audit"]["path"]).unlink()
                self.ledger.close("run", "finish after reconciliation", stamp(4))
                self.assert_decision(
                    self.claim(unrelated, other, 4), "refused", "unreconciled_charge"
                )

                receipt = self.root / "receipt"
                receipt.write_text("confirmed charge")
                final = settlement(grant, actual_routes(parts, item), status="completed", result=result)
                reply = self.ledger.reconcile(final, receipt, stamp(5))
                self.assertEqual((reply["state"], reply["charged"]["plan_usd"]), (state, 1))
                self.assertEqual(self.ledger.status("run", stamp(5))["stop_reason"], stop)
                self.assertEqual(self.claim(unrelated, other, 5)["decision"], "granted")

    def test_experiment_variant_is_bound_to_claim_and_baseline_reuse(self) -> None:
        self.ledger.set_period(period(), STAMP)
        source = experiment_comparison("source")
        same = experiment_comparison("same")
        changed = experiment_comparison("changed", "different")
        sq, iq, cq = (self.approve(parts) for parts in (source, same, changed))
        base, identical, variant = (work(q, "baseline") for q in (sq, iq, cq))
        grant = self.claim(source, base)
        record = audited_record(self.root, source[0], base, grant)
        result = file_result(self.root, record)
        self.assertEqual(self.ledger.settle(
            settlement(grant, actual_routes(source, base), status="completed", result=result), stamp(3)
        )["state"], "completed")
        self.assertEqual(self.claim(same, identical, 4)["decision"], "reuse")
        self.assert_decision(
            self.claim(same, identical, 4, config=settings(changed, variant)),
            "refused", "config_mismatch",
        )
        wrong = settings(source, base)
        self.assert_decision(self.claim(changed, variant, 4, config=wrong), "refused", "config_mismatch")
        self.assertEqual(self.claim(changed, variant, 4)["decision"], "granted")

        Path(result["audit"]["path"]).unlink()
        status = self.ledger.status("source", stamp(5))["coverage"]
        self.assertEqual(status["states"][base["trial_id"]], "invalid")
        self.assertNotEqual(self.claim(same, identical, 5)["decision"], "reuse")

    def test_baseline_reuse_requires_the_same_execution_mode(self) -> None:
        self.ledger.set_period(period(), STAMP)
        agent, target = "qa:be-tester", "qa-scenario:be-tester"
        catalog, profile, plan = role_comparison_inputs(agent)
        profile["metric_profiles"][target] = profile["metric_profiles"].pop("quality")
        plan["metric_profile_id"] = target
        plan["rules"][0]["source"]["metric_profile_id"] = target
        _, budget, tariff = documents(judging_per=None)
        tariff["entries"] = [
            tariff_entry(role["requested_model"], operator=role["operator"])
            for arm in (profile["baseline"], plan["candidate"])
            for role in arm["roles"]
        ]

        source, same, automated = (
            (
                freeze(catalog, profile, dict(
                    plan, series_id=series_id, execution={"agent": agent, "mode": mode},
                ), STAMP),
                budget,
                tariff,
            )
            for series_id, mode in (
                ("source", "manual"), ("same", "manual"), ("automated", "automated"),
            )
        )
        base, same_base, automated_base = (
            work(self.approve(parts), "baseline") for parts in (source, same, automated)
        )
        grant = self.claim(source, base)
        experiment = source[0]["experiments"]["baseline"]["profile"]
        raw = dict(telemetry(experiment, proc("0", agent)), execution_mode="manual")
        record = audited_record(self.root, source[0], base, grant, raw=raw)
        reply = self.ledger.settle(
            settlement(
                grant, actual_routes(source, base), status="completed",
                result=file_result(self.root, record),
            ),
            stamp(3),
        )

        self.assertEqual(reply["state"], "completed")
        self.assertEqual(self.claim(same, same_base, 4)["decision"], "reuse")
        self.assertEqual(self.claim(automated, automated_base, 4)["decision"], "granted")

    def test_single_arm_completion_does_not_transfer_to_another_series(self) -> None:
        catalog, metrics, plan, budget, tariff = single_arm_documents()
        self.ledger.set_period(period(), STAMP)
        source = (freeze(catalog, metrics, plan, STAMP), budget, tariff)
        dest = (freeze(catalog, metrics, dict(plan, series_id="dest"), STAMP), budget, tariff)
        task, dest_task = (work(self.approve(parts)) for parts in (source, dest))
        grant = self.claim(source, task)
        record = audited_record(self.root, source[0], task, grant)
        reply = self.ledger.settle(
            settlement(grant, actual_routes(source, task), status="completed",
                       result=file_result(self.root, record)),
            stamp(3),
        )
        self.assertEqual(reply["state"], "completed")
        self.assertEqual(self.claim(dest, dest_task, 4)["decision"], "granted")

    def test_experiment_judges_settle_using_their_own_profile(self) -> None:
        self.ledger.set_period(period(), STAMP)
        for per in ("trial", "case"):
            with self.subTest(per=per):
                catalog, metrics, plan, budget, tariff = single_arm_documents(per)
                plan["series_id"] = per
                parts = (freeze(catalog, metrics, plan, STAMP), budget, tariff)
                quote = self.approve(parts)
                item = work(quote)
                adjudicate = judge(quote, item)
                self.assert_decision(self.claim(parts, adjudicate), "refused", "not_ready")
                dependencies = []
                audit_paths = []
                for rep in adjudicate["repetition_ids"]:
                    work_item = work(quote, rep=rep)
                    grant = self.claim(parts, work_item)
                    record = audited_record(self.root, parts[0], work_item, grant)
                    result = file_result(self.root, record)
                    reply = self.ledger.settle(settlement(grant, actual_routes(parts, work_item),
                                                         status="completed", result=result), stamp(3))
                    self.assertEqual(reply["state"], "completed")
                    dependencies.append(grant["run_id"])
                    audit_paths.append(Path(result["audit"]["path"]))

                first_audit = audit_paths[0]
                body = first_audit.read_bytes()
                first_audit.unlink()
                self.assert_decision(self.claim(parts, adjudicate, 4), "refused", "result_missing")
                first_audit.write_bytes(body)
                grant = self.claim(parts, adjudicate, 4)
                self.assertCountEqual([row["run_id"] for row in grant["inputs"]], dependencies)
                record = audited_record(self.root, parts[0], adjudicate, grant, start=4)
                reply = self.ledger.settle(settlement(grant, actual_routes(parts, adjudicate),
                                                     status="completed", result=file_result(self.root, record)), stamp(6))
                self.assertEqual(reply["state"], "completed")
                self.assertEqual(self.claim(parts, adjudicate, 7)["decision"], "reuse")

    def test_only_approved_budget_can_launch(self) -> None:
        parts = documents()
        quote = offer()
        item = work(quote)
        self.assert_decision(self.claim(parts, item), "refused", "no_approval")
        self.assertEqual(self.ledger.runs(quote), [])
        with self.assertRaisesRegex(Invalid, "no_period"):
            self.approve(parts)
        self.assertFalse(self.path.parent.exists())
        self.ledger.set_period(period(), STAMP)
        self.assertEqual(self.path.parent.stat().st_mode & 0o777, 0o700)
        with self.assertRaisesRegex(Invalid, "amount_mismatch"):
            self.ledger.approve(*parts, Decimal(0), Decimal("29.99"), "approved", STAMP)
        with self.assertRaisesRegex(Invalid, "unbounded"):
            self.ledger.approve(
                *documents(baseline_run={"calls": None}),
                Decimal(0),
                Decimal(30),
                "approved",
                STAMP,
            )
        self.assert_decision(self.claim(parts, item), "refused", "no_approval")
        self.assertEqual(self.launched, 0)
        self.assertEqual(self.approve(parts), quote)

    def test_periods_are_half_open_and_unknown_database_versions_are_rejected(
        self,
    ) -> None:
        self.ledger.set_period(period(), STAMP)
        overlapping = dict(period(), period_id="other", starts_at=stamp(10))
        with self.assertRaisesRegex(Invalid, "overlap"):
            self.ledger.set_period(overlapping, STAMP)
        with self.assertRaisesRegex(Invalid, "no_period"):
            self.approve(documents(), at="2027-01-01T00:00:00Z")
        with closing(sqlite3.connect(self.path, isolation_level=None)) as connection:
            connection.execute("PRAGMA user_version=9")
        with self.assertRaisesRegex(Invalid, "unsupported_version"):
            self.ledger.runs(offer())
        with self.assertRaisesRegex(Invalid, "unsupported_version"):
            self.ledger.set_period(period(), STAMP)

    def test_reads_keep_database_bytes_and_recover_an_interrupted_write(self) -> None:
        self.ledger.set_period(period(), STAMP)
        quote = self.approve(documents())
        before = self.path.read_bytes()
        expected = self.ledger.status("run", STAMP)
        self.assertEqual(self.ledger.runs(quote), [])
        self.assertEqual(self.path.read_bytes(), before)

        child = multiprocessing.get_context("spawn").Process(
            target=interrupt_period_write, args=(self.path,)
        )
        child.start()
        try:
            child.join(8)
            self.assertEqual(child.exitcode, 1)
        finally:
            if child.is_alive():
                child.terminate()
                child.join(5)
            child.close()

        self.assertEqual(self.ledger.status("run", STAMP), expected)
        with closing(sqlite3.connect(self.path, isolation_level=None)) as connection:
            (ref,) = connection.execute("SELECT approval_ref FROM periods").fetchone()
        self.assertEqual(ref, "owner approval")

    def test_two_workers_wait_only_while_another_reservation_can_free_space(
        self,
    ) -> None:
        for cost, expected in (("5.6", "refused"), ("1.0", "granted")):
            with self.subTest(cost=cost):
                self.path = self.root / cost / "db.sqlite3"
                self.ledger = Ledger(self.path)
                self.ledger.set_period(period(), STAMP)
                parts = documents(series_limits={"plan_usd": Decimal("12.8")})
                quote = self.approve(parts)
                trials = [work(quote, "baseline"), work(quote)]
                replies = self.parallel_claims(parts, trials)
                self.assertCountEqual(
                    [r["decision"] for r in replies], ["granted", "wait"]
                )
                idx = next(
                    i
                    for i, reply in enumerate(replies)
                    if reply["decision"] == "granted"
                )
                self.assert_decision(replies[1 - idx], "wait", "pool")
                self.ledger.settle(
                    settlement(
                        replies[idx],
                        actual_routes(parts, trials[idx]),
                        cost=Decimal(cost),
                    ),
                    stamp(3),
                )
                reply = self.claim(parts, trials[1 - idx], 4)
                self.assertEqual(reply["decision"], expected)
                if expected == "refused":
                    self.assert_decision(reply, "refused", "limit_reached")
                    self.assertEqual(
                        self.ledger.status("run", stamp(4))["stop_scope"], "work"
                    )

    def test_case_budget_blocks_a_second_reservation_with_series_room(self) -> None:
        self.ledger.set_period(period(), STAMP)
        parts = documents(case_limits={"plan_usd": Decimal("12.8")})
        quote = self.approve(parts)

        first = self.claim(parts, work(quote, "baseline"))
        self.assertEqual(first["decision"], "granted")
        self.assert_decision(self.claim(parts, work(quote), 2), "wait", "pool")
        self.assertEqual(self.launched, 1)

    def test_eight_processes_run_one_trial_at_most_once(self) -> None:
        self.ledger.set_period(period(), STAMP)
        parts = documents()
        item = work(self.approve(parts))
        replies = self.parallel_claims(parts, [item] * 8)
        self.assertEqual(self.launched, 1)
        granted = next(r for r in replies if r["decision"] == "granted")
        self.assertEqual(granted["deadline"], stamp(631))
        for reply in replies:
            self.assertEqual(reply["run_id"], granted["run_id"])
            if reply is not granted:
                self.assertEqual(
                    (reply["decision"], reply["requester"]), ("busy", "worker")
                )

    def test_crashed_process_stays_reserved_until_reconciliation(self) -> None:
        self.ledger.set_period(period(), STAMP)
        parts = documents()
        quote = self.approve(parts)
        item = work(quote)
        (run,) = self.parallel_claims(parts, [item], crash=True)
        self.assertEqual(self.claim(parts, item, 629)["decision"], "busy")
        self.assert_decision(self.claim(parts, item, 631), "refused", "unreconciled")
        snapshot = self.ledger.status("run", stamp(631))
        self.assertTrue(snapshot["runs"][0]["overdue"])
        self.assertEqual(snapshot["left"]["series"]["plan_usd"], Decimal("24.4"))
        bill = settlement(run, actual_routes(parts, item), status="interrupted")
        proof = self.root / "bill"
        proof.write_bytes(b"reported cost")
        with self.assertRaisesRegex(Invalid, "still_running"):
            self.ledger.reconcile(bill, proof, stamp(630))
        done = self.ledger.reconcile(bill, proof, stamp(631))
        self.assertEqual(self.ledger.reconcile(bill, proof, stamp(632)), done)
        retry = self.claim(parts, item, 632)
        self.assertEqual(
            (retry["decision"], retry["attempt"], retry["retry_of"]),
            ("granted", 2, run["run_id"]),
        )
        self.ledger.settle(settlement(retry, actual_routes(parts, item)), stamp(633))
        self.assert_decision(
            self.claim(parts, item, 634), "refused", "attempts_exhausted"
        )

    def test_settle_and_retry_refuse_backdated_timestamps(self) -> None:
        self.ledger.set_period(period(), STAMP)
        parts = documents()
        item = work(self.approve(parts))
        grant = self.claim(parts, item, 2)
        bill = settlement(grant, actual_routes(parts, item))
        before = self.ledger.status("run", stamp(3))

        with self.assertRaisesRegex(Invalid, "invalid_timestamp: at"):
            self.ledger.settle(bill, stamp(1))
        self.assertEqual(self.ledger.status("run", stamp(3)), before)

        self.ledger.settle(bill, stamp(4))
        settled = self.ledger.status("run", stamp(4))
        with self.assertRaisesRegex(Invalid, "invalid_timestamp: at"):
            self.claim(parts, item, 3)
        self.assertEqual(self.ledger.status("run", stamp(4)), settled)
        self.assertEqual(self.claim(parts, item, 4)["decision"], "granted")

    def test_reconcile_refuses_changes_to_settled_run(self) -> None:
        self.ledger.set_period(period(), STAMP)
        parts = documents()
        item = work(self.approve(parts))
        grant = self.claim(parts, item)
        bill = settlement(grant, actual_routes(parts, item), cost=None)
        self.ledger.settle(bill, stamp(3))
        resolved = bill | {"usage": bill["usage"] | {"plan_usd": 1}}
        evidence = self.root / "bill"
        evidence.write_bytes(b"billing export")
        self.ledger.reconcile(resolved, evidence, stamp(4))
        before = self.ledger.status("run", stamp(5))

        changed = resolved | {"usage": resolved["usage"] | {"plan_usd": 2}}
        for case, submitted, proof, contents in (
            ("settlement", changed, evidence, b"billing export"),
            ("evidence path", resolved, self.root / "copy", b"billing export"),
            ("evidence contents", resolved, evidence, b"updated billing export"),
        ):
            with self.subTest(change=case):
                proof.write_bytes(contents)
                with self.assertRaisesRegex(Invalid, "identity_conflict: settlement"):
                    self.ledger.reconcile(submitted, proof, stamp(5))
                self.assertEqual(self.ledger.status("run", stamp(5)), before)

    def test_approval_edits_limits_without_resetting_attempts_or_charges(self) -> None:
        self.ledger.set_period(period(), STAMP)
        original = documents(series_limits={"plan_usd": Decimal("12.8")})
        item = work(self.approve(original))
        routes = actual_routes(original, item)
        first = self.claim(original, item)
        raised = documents(series_limits={"plan_usd": 30})
        with self.assertRaisesRegex(Invalid, "unreconciled"):
            self.approve(raised, at=stamp(2))
        self.ledger.settle(settlement(first, routes, cost=Decimal("5.6")), stamp(3))
        self.approve(raised, at=stamp(4))
        second = self.claim(raised, item, 4)
        self.assertEqual((second["attempt"], second["retry_of"]), (2, first["run_id"]))
        self.ledger.settle(settlement(second, routes, cost=Decimal("5.6")), stamp(6))
        with self.assertRaisesRegex(Invalid, "identity_conflict"):
            self.approve(documents(candidate_run={"cap_usd": 4}), at=stamp(7))
        for change in ("series_limits", "case_limits"):
            with (
                self.subTest(change=change),
                self.assertRaisesRegex(Invalid, "limit_reached"),
            ):
                self.approve(
                    documents(**{change: {"plan_usd": Decimal("12.8")}}), at=stamp(7)
                )
        with self.assertRaisesRegex(Invalid, "limit_reached"):
            self.ledger.set_period(period(plan_usd=Decimal("15.09")), stamp(7))
        self.ledger.set_period(period(plan_usd=Decimal("15.1")), stamp(7))
        snapshot = self.ledger.status("run", stamp(7))
        self.assertEqual(snapshot["held_for_judging"]["plan_usd"], Decimal("3.9"))
        self.assertEqual(
            snapshot["coverage"]["costs"]["spent"]["plan_usd"], Decimal("11.2")
        )
        self.assert_decision(
            self.claim(raised, item, 7), "refused", "attempts_exhausted"
        )

    def test_stops_survive_reapproval_and_closure_is_final(self) -> None:
        self.ledger.set_period(period(), STAMP)
        for error in ("payment_required", "rate_limited", "other"):
            with self.subTest(error=error):
                parts = documents(series_id=error)
                quote = self.approve(parts)
                item = work(quote)
                run = self.claim(parts, item)
                bill = settlement(
                    run, actual_routes(parts, item), status="error", error=error
                )
                settled = self.ledger.settle(bill, stamp(3))
                self.assertEqual(self.ledger.settle(bill, stamp(4)), settled)
                with self.assertRaisesRegex(Invalid, "identity_conflict"):
                    self.ledger.settle(dict(bill, error=None), stamp(4))
                self.approve(parts, at=stamp(4))
                blocked = self.claim(parts, work(quote, "baseline"), 4)
                self.assert_decision(blocked, "refused", "stopped")
                self.assertEqual(
                    blocked["stop_reason"], error if error != "other" else "run_error"
                )
                self.ledger.resume(error, "owner reviewed", stamp(5))
                retry = self.claim(parts, item, 5)
                self.assertEqual(retry["attempt"], 2)
                with self.assertRaisesRegex(Invalid, "still_running"):
                    self.ledger.close(error, "close request", stamp(6))
                self.ledger.close(error, "close after expiry", stamp(635))
                with self.assertRaisesRegex(Invalid, "closed"):
                    self.approve(parts, at=stamp(636))
                with self.assertRaisesRegex(Invalid, "closed"):
                    self.ledger.resume(error, "try reopening", stamp(636))
                self.assert_decision(
                    self.claim(parts, work(quote, "baseline"), 636), "refused", "closed"
                )
                self.ledger.settle(
                    settlement(retry, actual_routes(parts, item)), stamp(636)
                )

    def test_in_flight_settlements_preserve_the_highest_priority_stop(self) -> None:
        self.ledger.set_period(period(), STAMP)
        for billing_first in (True, False):
            with self.subTest(billing_first=billing_first):
                sid = f"stop-{billing_first}"
                parts = documents(series_id=sid)
                quote = self.approve(parts)
                baseline, candidate = work(quote, "baseline"), work(quote)
                bill = settlement(
                    self.claim(parts, baseline),
                    [dict(actual_routes(parts, baseline)[0], billing_source="api")],
                    api=1,
                )
                error = settlement(
                    self.claim(parts, candidate),
                    actual_routes(parts, candidate),
                    status="error",
                    error="other",
                )
                first, second = (bill, error) if billing_first else (error, bill)
                self.ledger.settle(first, stamp(3))
                self.ledger.settle(second, stamp(4))

                blocked = self.claim(parts, work(quote, rep="2"), 5)
                self.assert_decision(blocked, "refused", "stopped")
                self.assertEqual(blocked["stop_reason"], "billing_switched")
                snapshot = self.ledger.status(sid, stamp(5))
                self.assertEqual(snapshot["bundle_stop_reason"], "billing_switched")
                self.assertEqual(snapshot["coverage"]["costs"]["spent"]["plan_usd"], 2)

    def test_parallel_gate_and_period_expiry_do_not_issue_grants(self) -> None:
        self.ledger.set_period(dict(period(), ends_at=stamp(20)), STAMP)
        parts = documents(parallel=1)
        quote = self.approve(parts)
        first, other = work(quote), work(quote, "baseline")
        run = self.claim(parts, first)
        self.assert_decision(self.claim(parts, other, 2), "wait", "parallel")
        self.ledger.settle(settlement(run, actual_routes(parts, first)), stamp(3))
        self.assert_decision(self.claim(parts, other, 20), "refused", "no_period")
        self.assertEqual(self.launched, 1)

    def test_preflight_refusals_do_not_reserve_or_launch(self) -> None:
        self.ledger.set_period(period(), STAMP)
        parts = documents(frozen_at=stamp(10))
        parts[2].update(valid_from=stamp(12), valid_to=stamp(700))
        quote = self.approve(parts, at=stamp(12))
        item = work(quote)
        self.assert_decision(self.claim(parts, item), "refused", "not_frozen")
        self.assert_decision(self.claim(parts, item, 11), "refused", "stale_tariff")
        self.assert_decision(
            self.claim(parts, item, 12, input_tokens=100_001),
            "refused",
            "context_too_large",
        )
        self.assert_decision(
            self.claim(parts, item, 12, config={"model": "different"}),
            "refused",
            "config_mismatch",
        )
        for second in (71, 701):
            self.assert_decision(
                self.claim(parts, item, second), "refused", "stale_tariff"
            )
        self.assertEqual(self.ledger.runs(quote), [])
        self.assertEqual(self.launched, 0)

    def test_series_clock_stops_all_work_at_deadline_boundary(self) -> None:
        self.ledger.set_period(period(), STAMP)
        parts = documents(stop_time={"amount": 640, "unit": "s"})
        quote = self.approve(parts)
        item = work(quote)
        first = self.claim(parts, item)
        self.ledger.settle(settlement(first, actual_routes(parts, item)), stamp(3))
        self.assert_decision(
            self.claim(parts, work(quote, "baseline"), 12), "refused", "time_limit"
        )
        self.assertEqual(self.ledger.status("run", stamp(12))["stop_scope"], "all")

    def test_reused_baseline_counts_toward_destination_time_limit(self) -> None:
        self.ledger.set_period(period(), STAMP)
        source = documents(series_id="source", judging_per=None)
        dest = documents(
            series_id="dest", judging_per=None, stop_time={"amount": 640, "unit": "s"}
        )
        sq, dq = self.approve(source), self.approve(dest)
        base = work(sq, "baseline")
        self.complete(source, base, self.claim(source, base), 3)

        self.assertEqual(self.claim(dest, work(dq, "baseline"), 4)["decision"], "reuse")
        self.assert_decision(self.claim(dest, work(dq), 12), "refused", "time_limit")
        self.assertEqual(self.launched, 1)

    def test_reopening_reuses_only_verified_evidence_for_that_repetition(self) -> None:
        self.ledger.set_period(period(), STAMP)
        parts = documents()
        quote = self.approve(parts)
        item = work(quote)
        grade = judge(quote, item)
        self.assert_decision(self.claim(parts, grade), "refused", "not_ready")
        run = self.claim(parts, item)
        self.assert_decision(self.claim(parts, grade), "wait", "not_ready")
        record = self.complete(parts, item, run, 3)
        self.ledger = Ledger(self.path)
        result = self.claim(parts, item, 4)
        self.assertEqual(
            (result["decision"], result["repetition_ids"], result["result"]),
            ("reuse", ["1"], file_result(self.root, record)),
        )
        self.assertEqual(self.launched, 1)
        self.assertEqual(
            self.claim(parts, work(quote, rep="2"), 4)["decision"], "granted"
        )
        output = Path(result["result"]["output"]["path"])
        for unlink in (False, True):
            if unlink:
                output.unlink()
            else:
                output.write_bytes(b"changed")
            self.assert_decision(
                self.claim(parts, item, 5), "refused", "result_missing"
            )
            self.assert_decision(
                self.claim(parts, grade, 5), "refused", "result_missing"
            )
            self.assertEqual(
                self.ledger.status("run", stamp(5))["coverage"]["states"][
                    item["trial_id"]
                ],
                "invalid",
            )
        with self.assertRaisesRegex(Invalid, "identity_conflict"):
            changed = documents(candidate_run={"cap_usd": 4})
            # Settle the other running repetition so identity is the next check.
            pending = next(
                r for r in self.ledger.runs(quote) if r["state"] == "running"
            )
            self.ledger.settle(
                settlement(pending, actual_routes(parts, item)), stamp(6)
            )
            self.approve(changed, at=stamp(6))

    def test_foreign_baseline_and_judgment_require_matching_assessment_and_inputs(
        self,
    ) -> None:
        self.ledger.set_period(period(), STAMP)
        source = documents(series_id="source", repetitions=("1",))
        supplied = documents(series_id="reuse", repetitions=("1",))
        late = documents(series_id="late", frozen_at=stamp(2), repetitions=("1",))
        different = documents(
            series_id="criterion", criterion_id="another", repetitions=("1",)
        )
        other_judge = documents(series_id="grader", repetitions=("1",))
        other_judge[1]["judging"]["roles"][0]["reasoning"] = "medium"
        sq, dq, lq, cq, gq = [
            self.approve(parts)
            for parts in (source, supplied, late, different, other_judge)
        ]
        base = work(sq, "baseline")
        running = self.claim(source, base)
        self.assertEqual(
            self.ledger.status("reuse", stamp(2))["coverage"]["trials"]["running"], 1
        )
        self.assertEqual(
            [(run["series_id"], run["run_id"]) for run in self.ledger.runs(dq)],
            [("source", running["run_id"])],
        )
        baseline = self.complete(source, base, running, 3, outcome="failure")
        graded = judge(sq, base)
        grade_run = self.claim(source, graded, 3)
        self.assertEqual(
            grade_run["inputs"],
            [
                {
                    "run_id": baseline["attempt_id"],
                    "output": file_result(self.root, baseline)["output"],
                }
            ],
        )
        self.complete(source, graded, grade_run, 5)
        self.assertEqual(
            self.claim(supplied, work(dq, "baseline"), 6)["result"],
            file_result(self.root, baseline),
        )
        self.assertEqual(
            self.claim(supplied, judge(dq, work(dq, "baseline")), 6)["run_id"],
            grade_run["run_id"],
        )
        old = work(lq, "baseline")
        own = self.claim(late, old, 6)
        self.assertEqual(own["decision"], "granted")
        self.complete(late, old, own, 8, outcome="failure")
        self.assertEqual(self.claim(late, judge(lq, old), 8)["decision"], "granted")
        for parts, quote in ((different, cq), (other_judge, gq)):
            own = self.claim(parts, work(quote, "baseline"), 10)
            self.assertEqual(own["decision"], "granted")
            self.complete(parts, work(quote, "baseline"), own, 12)
        sums = self.ledger.status("reuse", stamp(12))["coverage"]["costs"]
        self.assertEqual(
            (sums["spent"]["plan_usd"], sums["avoided"]["plan_usd"]), (0, 2)
        )

    def test_standalone_baseline_is_one_result_across_two_passing_reports(self) -> None:
        self.ledger.set_period(period(), STAMP)
        source = documents(series_id="source", repetitions=("1",), judging_per=None)
        destination = documents(series_id="dest", repetitions=("1",), judging_per=None)
        sq, dq = self.approve(source), self.approve(destination)
        base = work(sq, "baseline")
        old = self.complete(
            source, base, self.claim(source, base), 3, outcome="failure"
        )
        self.assertEqual(
            self.claim(destination, work(dq, "baseline"), 4)["result"]["attempt_id"],
            old["attempt_id"],
        )
        left = self.complete(source, work(sq), self.claim(source, work(sq), 4), 6)
        right = self.complete(
            destination, work(dq), self.claim(destination, work(dq), 4), 6
        )
        shared = dict(old, series_id="dest", plan_sha256=destination[0]["plan_sha256"])
        rows = self.report((source[0], [old, left]), (destination[0], [shared, right]))[
            "series"
        ]
        self.assertEqual(
            [r["verdict"] for r in rows], ["PASS", "PASS"], [r["reasons"] for r in rows]
        )
        self.assertEqual(self.ledger.status("dest", stamp(7))["started_at"], stamp(1))

    def test_case_judging_reuses_only_whole_baseline_groups_in_reports(self) -> None:
        for mode in ("full", "source_retry", "frozen_between_runs"):
            with self.subTest(mode=mode):
                self.ledger = Ledger(self.root / f"{mode}.sqlite3")
                self.ledger.set_period(period(), STAMP)
                source = documents(series_id="source", judging_per="case")
                dest = documents(
                    series_id="dest",
                    judging_per="case",
                    frozen_at=stamp(4) if mode == "frozen_between_runs" else STAMP,
                )
                sq, dq = self.approve(source), self.approve(dest)
                baseline, grade = self.finish_case_group(
                    source, sq, "baseline", 1, retry_second=mode == "source_retry"
                )
                candidate, _ = self.finish_case_group(source, sq, "candidate", 21)

                if mode == "full":
                    dest_base = []
                    for original in baseline:
                        item = work(dq, "baseline", original["repetition_id"])
                        run = self.claim(dest, item, 41)
                        self.assertEqual(
                            (run["decision"], run["run_id"]),
                            ("reuse", original["attempt_id"]),
                        )
                        dest_base.append(
                            dict(
                                original,
                                series_id="dest",
                                plan_sha256=dest[0]["plan_sha256"],
                            )
                        )
                    reused = self.claim(dest, judge(dq, work(dq, "baseline")), 41)
                    self.assertEqual(
                        (reused["decision"], reused["run_id"]),
                        ("reuse", grade["run_id"]),
                    )
                else:
                    dest_base, _ = self.finish_case_group(dest, dq, "baseline", 41)
                dest_candidate, _ = self.finish_case_group(dest, dq, "candidate", 61)

                rows = self.report(
                    (source[0], baseline + candidate),
                    (dest[0], dest_base + dest_candidate),
                )["series"]
                self.assertEqual(
                    [r["verdict"] for r in rows],
                    ["PASS", "PASS"],
                    [r["reasons"] for r in rows],
                )

    def test_case_judging_keeps_first_completed_group_when_another_finishes(
        self,
    ) -> None:
        for reuse_judge in (False, True):
            with self.subTest(reuse_judge=reuse_judge):
                self.ledger = Ledger(self.root / f"{reuse_judge}.sqlite3")
                self.ledger.set_period(period(), STAMP)
                earlier, winner, dest = (
                    documents(series_id=sid, judging_per="case")
                    for sid in ("earlier", "winner", "dest")
                )
                for parts in (earlier, winner):
                    self.approve(parts)
                dq = self.approve(dest)
                first, sibling = sorted(
                    (work(dq, "baseline", rep) for rep in ("1", "2")),
                    key=lambda item: item["trial_id"],
                )

                # The earlier group starts the first dependency, but the other
                # group becomes reusable first.
                earlier_first = self.claim(earlier, first, 1)
                winner_sibling = self.claim(winner, sibling, 2)
                self.complete(earlier, first, earlier_first, 3)
                self.complete(winner, sibling, winner_sibling, 4)
                earlier_sibling = self.claim(earlier, sibling, 5)
                winner_first = self.claim(winner, first, 6)
                late_record = trial(
                    self.root,
                    earlier[0],
                    "baseline",
                    sibling["repetition_ids"][0],
                    name=earlier_sibling["run_id"],
                )
                late = settlement(
                    earlier_sibling,
                    actual_routes(earlier, sibling),
                    status="completed",
                    result=file_result(self.root, late_record),
                )
                if reuse_judge:
                    # Reconciliation preserves this earlier ended_at, so run
                    # timestamps cannot determine which group was reusable first.
                    ambiguous = late | {"usage": late["usage"] | {"plan_usd": None}}
                    self.ledger.settle(ambiguous, stamp(7))
                self.complete(winner, first, winner_first, 8)

                expected = {
                    item["trial_id"]: run["run_id"]
                    for item, run in ((first, winner_first), (sibling, winner_sibling))
                }
                for item in (first, sibling):
                    reply = self.claim(dest, item, 9)
                    self.assertEqual(
                        (reply["decision"], reply["run_id"]),
                        ("reuse", expected[item["trial_id"]]),
                    )
                grade = judge(dq, first)
                judge_owner = winner if reuse_judge else dest
                grade_run = self.claim(judge_owner, grade, 9)
                self.assertEqual(
                    [item["run_id"] for item in grade_run["inputs"]],
                    list(expected.values()),
                )
                self.complete(judge_owner, grade, grade_run, 11)
                expected[grade["trial_id"]] = grade_run["run_id"]
                self.finish_case_group(dest, dq, "candidate", 12)
                if reuse_judge:
                    self.ledger.close("dest", "complete", stamp(23))

                for second in (23, 24):
                    with self.subTest(second=second):
                        if second == 24:
                            if reuse_judge:
                                evidence = self.root / "receipt"
                                evidence.write_text(
                                    "confirmed charge", encoding="utf-8"
                                )
                                self.ledger.reconcile(late, evidence, stamp(second))
                            else:
                                self.ledger.settle(late, stamp(second))

                        status = self.ledger.status("dest", stamp(second))
                        for rows in (self.ledger.runs(dq), status["runs"]):
                            self.assertEqual(
                                {
                                    run["trial_id"]: run["run_id"]
                                    for run in rows
                                    if run["arm"] == "baseline"
                                    and run["state"] == "completed"
                                },
                                expected,
                            )
                        self.assertTrue(status["coverage"]["complete"])
                        self.assertIsNone(status["bundle_stop_reason"])

    def test_case_judging_own_sibling_prevents_group_reuse(self) -> None:
        self.ledger.set_period(period(), STAMP)
        source = documents(series_id="source", judging_per="case")
        dest = documents(series_id="dest", judging_per="case")
        self.approve(source)
        dq = self.approve(dest)
        first, sibling = (work(dq, "baseline", rep) for rep in ("1", "2"))
        self.complete(dest, first, self.claim(dest, first, 1), 3)
        for second, item in ((4, first), (7, sibling)):
            self.complete(source, item, self.claim(source, item, second), second + 2)

        self.assertEqual(self.claim(dest, sibling, 10)["decision"], "granted")

    def test_case_judging_cannot_reuse_repetitions_from_different_sources(self) -> None:
        self.ledger.set_period(period(), STAMP)
        sources = [
            documents(series_id=sid, judging_per="case") for sid in ("first", "second")
        ]
        for parts in sources:
            self.approve(parts)
        dest = documents(series_id="dest", judging_per="case")
        dq = self.approve(dest)
        group = [work(dq, "baseline", rep) for rep in ("1", "2")]
        for parts, item in zip(sources, group):
            self.complete(parts, item, self.claim(parts, item, 1), 3)

        self.assertEqual(
            [self.claim(dest, item, 4)["decision"] for item in group],
            ["granted", "granted"],
        )

    def finish_case_group(
        self,
        parts: tuple[dict, dict, dict],
        quote: dict,
        arm: str,
        second: int,
        *,
        retry_second: bool = False,
    ) -> tuple[list[dict], dict]:
        failed, completed = [], []
        for idx, rep in enumerate(("1", "2")):
            item = work(quote, arm, rep)
            at = second + 4 * idx
            run = self.claim(parts, item, at)
            self.assertEqual(run["decision"], "granted")
            if retry_second and rep == "2":
                record = trial(self.root, parts[0], arm, rep, name=run["run_id"])
                record.update(
                    execution_status="timeout",
                    started_at=stamp(at),
                    ended_at=stamp(at + 2),
                    visible_at=None,
                )
                self.ledger.settle(
                    settlement(
                        run,
                        actual_routes(parts, item),
                        result=file_result(self.root, record),
                    ),
                    stamp(at + 2),
                )
                failed.append(record)
                at += 2
                run = self.claim(parts, item, at)
                self.assertEqual(run["decision"], "granted")
            completed.append(
                self.complete(
                    parts,
                    item,
                    run,
                    at + 2,
                    outcome="failure" if arm == "baseline" else "success",
                    record_retry=run["retry_of"],
                )
            )

        item = judge(quote, work(quote, arm))
        grant = self.claim(parts, item, second + 8)
        self.assertEqual(grant["decision"], "granted")
        self.assertCountEqual(
            [r["run_id"] for r in grant["inputs"]], [r["attempt_id"] for r in completed]
        )
        run_id = grant["run_id"]
        result = file_result(
            self.root,
            {
                "attempt_id": run_id,
                "evidence": {
                    "execution": save(self.root, f"{run_id}.run", {"run": run_id}),
                    "output": save(
                        self.root,
                        f"{run_id}.out",
                        [r["evidence"]["judgment"] for r in completed],
                    ),
                },
            },
        )
        self.ledger.settle(
            settlement(
                grant, actual_routes(parts, item), status="completed", result=result
            ),
            stamp(second + 10),
        )
        first = completed[0]
        first["charges"].append(
            dict(
                first["charges"][0],
                charge_id=run_id,
                scope="judging",
                evidence="judgment",
            )
        )
        for record in completed:
            record["visible_at"] = stamp(second + 10)
        return failed + completed, grant

    def test_shared_baseline_keeps_one_judgment_after_either_judge_times_out(
        self,
    ) -> None:
        for retrying in ("source", "dest"):
            with self.subTest(retrying=retrying):
                self.ledger = Ledger(self.root / f"{retrying}-judge.sqlite3")
                self.ledger.set_period(period(), STAMP)
                source = documents(series_id="source", repetitions=("1",))
                dest = documents(series_id="dest", repetitions=("1",))
                sq, dq = self.approve(source), self.approve(dest)
                base = work(sq, "baseline")
                baseline = self.complete(
                    source, base, self.claim(source, base), 3, outcome="failure"
                )
                s_grade, d_grade = judge(sq, base), judge(dq, work(dq, "baseline"))
                self.assertEqual(
                    self.claim(dest, work(dq, "baseline"), 3)["run_id"],
                    baseline["attempt_id"],
                )

                parts, item = (
                    (source, s_grade) if retrying == "source" else (dest, d_grade)
                )
                failed = self.claim(parts, item, 3)
                self.assertEqual(failed["inputs"][0]["run_id"], baseline["attempt_id"])
                self.ledger.settle(
                    settlement(failed, actual_routes(parts, item)), stamp(5)
                )

                grant = self.claim(source, s_grade, 5)
                self.assertEqual(grant["inputs"][0]["run_id"], baseline["attempt_id"])
                self.assertEqual(
                    grant["retry_of"],
                    failed["run_id"] if retrying == "source" else None,
                )
                record = {
                    "attempt_id": grant["run_id"],
                    "evidence": {
                        "execution": save(
                            self.root,
                            f"{grant['run_id']}.run",
                            {"run": grant["run_id"]},
                        ),
                        "output": baseline["evidence"]["judgment"],
                    },
                }
                result = file_result(self.root, record)
                self.ledger.settle(
                    settlement(
                        grant,
                        actual_routes(source, s_grade),
                        status="completed",
                        result=result,
                    ),
                    stamp(7),
                )
                reused = self.claim(dest, d_grade, 7)
                self.assertEqual(reused["decision"], "reuse")
                self.assertEqual(
                    (reused["run_id"], reused["result"]), (grant["run_id"], result)
                )

                candidates = []
                for parts, quote, start in ((source, sq, 7), (dest, dq, 11)):
                    item = work(quote)
                    candidates.append(
                        self.complete(
                            parts, item, self.claim(parts, item, start), start + 2
                        )
                    )
                    grade = judge(quote, item)
                    self.complete(
                        parts, grade, self.claim(parts, grade, start + 2), start + 4
                    )
                baseline["visible_at"] = stamp(7)
                shared = dict(
                    baseline, series_id="dest", plan_sha256=dest[0]["plan_sha256"]
                )
                rows = self.report(
                    (source[0], [baseline, candidates[0]]),
                    (dest[0], [shared, candidates[1]]),
                )["series"]
                self.assertEqual(
                    [r["verdict"] for r in rows],
                    ["PASS", "PASS"],
                    [r["reasons"] for r in rows],
                )

    def test_foreign_retry_is_not_reused_and_destination_retries_its_own_chain(
        self,
    ) -> None:
        for retrying in ("source", "dest"):
            with self.subTest(retrying=retrying):
                self.path = self.root / retrying / "db.sqlite3"
                self.ledger = Ledger(self.path)
                self.ledger.set_period(period(), STAMP)
                parts = {
                    s: documents(series_id=s, repetitions=("1",), judging_per=None)
                    for s in ("source", "dest")
                }
                quotes = {s: self.approve(p) for s, p in parts.items()}
                bases = {s: work(q, "baseline") for s, q in quotes.items()}
                first = self.claim(parts[retrying], bases[retrying])
                failed = trial(
                    self.root, parts[retrying][0], "baseline", name=first["run_id"]
                )
                failed.update(execution_status="timeout", visible_at=None)
                self.ledger.settle(
                    settlement(
                        first,
                        actual_routes(parts[retrying], bases[retrying]),
                        result=file_result(self.root, failed),
                    ),
                    stamp(3),
                )
                records = {"source": [], "dest": []}
                records[retrying].append(failed)
                for sid, second in (("source", 4), ("dest", 7)):
                    item = bases[sid]
                    run = self.claim(parts[sid], item, second)
                    self.assertEqual(run["decision"], "granted")
                    retry_of = first["run_id"] if sid == retrying else None
                    self.assertEqual(run["retry_of"], retry_of)
                    records[sid].append(
                        self.complete(
                            parts[sid],
                            item,
                            run,
                            second + 2,
                            outcome="failure",
                            record_retry=retry_of,
                        )
                    )
                    item = work(quotes[sid])
                    records[sid].append(
                        self.complete(
                            parts[sid],
                            item,
                            self.claim(parts[sid], item, second + 2),
                            second + 4,
                        )
                    )
                rows = self.report(
                    *[(parts[sid][0], recs) for sid, recs in records.items()]
                )["series"]
                self.assertEqual(
                    [r["verdict"] for r in rows],
                    ["PASS", "PASS"],
                    [r["reasons"] for r in rows],
                )

    def test_reuse_consumes_logical_report_cost_but_not_shared_period(self) -> None:
        self.ledger.set_period(period(plan_usd=30), STAMP)
        source = documents(series_id="source", repetitions=("1",), judging_per=None)
        destination = documents(
            series_id="dest",
            repetitions=("1",),
            judging_per=None,
            series_limits={"plan_usd": 10},
            stop_cost={"amount": 10, "basis": "tariff", "unit": "USD"},
        )
        sq, dq = self.approve(source), self.approve(destination)
        base = work(sq, "baseline")
        self.complete(
            source,
            base,
            self.claim(source, base),
            3,
            cost=Decimal("5.6"),
            outcome="failure",
        )
        self.assertEqual(
            self.claim(destination, work(dq, "baseline"), 4)["decision"], "reuse"
        )
        self.assert_decision(
            self.claim(destination, work(dq), 4), "refused", "limit_reached"
        )
        snapshot = self.ledger.status("dest", stamp(4))
        self.assertEqual(snapshot["left"]["period"]["plan_usd"], Decimal("24.4"))
        self.assertEqual(snapshot["left"]["series"]["plan_usd"], 10)

    def test_late_foreign_result_keeps_an_over_budget_report_incomplete(self) -> None:
        self.ledger.set_period(period(plan_usd=30), STAMP)
        source = documents(series_id="source", repetitions=("1",), judging_per=None)
        destination = documents(
            series_id="dest",
            repetitions=("1",),
            judging_per=None,
            series_limits={"plan_usd": 10},
            stop_cost={"amount": 10, "basis": "tariff", "unit": "USD"},
        )
        sq, dq = self.approve(source), self.approve(destination)
        base, cand = work(sq, "baseline"), work(dq)
        candidate_grant = self.claim(destination, cand, 1)
        grant = self.claim(source, base, 2)
        candidate = self.complete(
            destination, cand, candidate_grant, 3, cost=Decimal("5.6")
        )
        baseline = self.complete(
            source, base, grant, 4, cost=Decimal("5.6"), outcome="failure"
        )
        shared = dict(
            baseline, series_id="dest", plan_sha256=destination[0]["plan_sha256"]
        )
        state = self.ledger.status("dest", stamp(5))
        self.assertTrue(state["coverage"]["complete"])
        self.assertEqual(state["bundle_stop_reason"], "limit_reached")
        report = self.report((destination[0], [shared, candidate]))["series"][0]
        self.assertEqual(report["verdict"], "INCOMPLETE")
        self.assertIn("cost_limit", [r["code"] for r in report["reasons"]])

    def test_judging_guarantee_survives_work_stop_and_unaffordable_retry(self) -> None:
        self.ledger.set_period(period(), STAMP)
        parts = documents(series_limits={"plan_usd": Decimal("12.8")})
        quote = self.approve(parts)
        b, c = work(quote, "baseline"), work(quote)
        self.complete(parts, b, self.claim(parts, b), 3, cost=Decimal("2.0"))
        self.complete(parts, c, self.claim(parts, c, 3), 5, cost=Decimal("5.6"))
        self.assert_decision(
            self.claim(parts, work(quote, rep="2"), 5), "refused", "limit_reached"
        )
        g1, g2 = judge(quote, b), judge(quote, c)
        grant = self.claim(parts, g1, 5)
        self.ledger.settle(
            settlement(grant, actual_routes(parts, g1), cost=Decimal("1.3")), stamp(7)
        )
        self.assert_decision(self.claim(parts, g1, 7), "refused", "limit_reached")
        self.assertEqual(self.claim(parts, g2, 7)["decision"], "granted")
        snapshot = self.ledger.status("run", stamp(7))
        self.assertEqual(
            snapshot["left"]["series"]["plan_usd"],
            snapshot["held_for_judging"]["plan_usd"],
        )
        self.assertEqual(snapshot["stop_scope"], "work")

    def test_period_pool_is_shared_and_close_releases_holds(self) -> None:
        self.ledger.set_period(period(plan_usd=Decimal("10.8")), STAMP)
        first, second = documents(series_id="one"), documents(series_id="two")
        _, sq = self.approve(first), self.approve(second)
        with self.assertRaisesRegex(Invalid, "limit_reached"):
            self.approve(documents(series_id="third"))
        with self.assertRaisesRegex(Invalid, "limit_reached"):
            self.ledger.set_period(period(plan_usd=10), stamp(1))
        self.assert_decision(
            self.claim(second, work(sq), 1), "refused", "limit_reached"
        )
        self.ledger.close("one", "cancel remaining judgments", stamp(2))
        self.ledger.resume("two", "capacity released", stamp(2))
        self.assertEqual(self.claim(second, work(sq), 2)["decision"], "granted")
        self.assertEqual(
            self.ledger.status("one", stamp(2))["held_for_judging"], zero()
        )
        self.assertEqual(
            self.ledger.status("two", stamp(2))["left"]["period"]["plan_usd"],
            Decimal("5.2"),
        )

    def test_period_limit_counts_live_reservations_from_other_series(self) -> None:
        self.ledger.set_period(period(plan_usd=6), STAMP)
        first = documents(series_id="one", judging_per=None)
        second = documents(series_id="two", judging_per=None)
        fq, sq = self.approve(first), self.approve(second)
        base, candidate = work(fq, "baseline"), work(sq)
        grant = self.claim(first, base)
        self.assert_decision(self.claim(second, candidate, 2), "wait", "pool")
        self.ledger.settle(
            settlement(grant, actual_routes(first, base), cost=Decimal("0.4")), stamp(3)
        )
        self.assertEqual(self.claim(second, candidate, 4)["decision"], "granted")
        self.assertEqual(
            self.ledger.status("two", stamp(4))["left"]["period"]["plan_usd"], 0
        )

    def test_unknown_timeout_cost_on_approved_routes_blocks_only_its_trial(
        self,
    ) -> None:
        self.ledger.set_period(period(), STAMP)
        source = documents(series_id="source")
        unrelated = documents(series_id="unrelated")
        item = work(self.approve(source))
        other = work(self.approve(unrelated), "baseline")
        grant = self.claim(source, item)
        bill = settlement(grant, actual_routes(source, item), cost=None)
        ambiguous = self.ledger.settle(bill, stamp(3))
        self.assertEqual(ambiguous["state"], "ambiguous")
        self.assertFalse(ambiguous["unbounded"])
        self.assert_decision(self.claim(source, item, 4), "refused", "unreconciled")
        self.assertEqual(self.claim(unrelated, other, 4)["decision"], "granted")

    def test_unbounded_charge_blocks_unrelated_series_until_facts_are_reconciled(
        self,
    ) -> None:
        self.ledger.set_period(period(), STAMP)
        for switched in (False, True):
            with self.subTest(switched=switched):
                source = documents(series_id=f"risk-{switched}")
                unrelated = documents(series_id=f"other-{switched}")
                s, u = self.approve(source), self.approve(unrelated)
                item = work(s)
                run = self.claim(source, item)
                routes = (
                    [dict(actual_routes(source, item)[0], billing_source="api")]
                    if switched
                    else []
                )
                bill = settlement(run, routes, cost=None, api=2 if switched else None)
                ambiguous = self.ledger.settle(bill, stamp(3))
                self.assertEqual(ambiguous["state"], "ambiguous")
                self.assertEqual(ambiguous["charged"]["api_usd"], 2 if switched else 0)
                self.assert_decision(
                    self.claim(unrelated, work(u, "baseline"), 4),
                    "refused",
                    "unreconciled_charge",
                )
                proof = self.root / "billing-proof"
                proof.write_bytes(b"billing export")
                resolved = bill | {
                    "usage": bill["usage"]
                    | {"api_usd": 2 if switched else 0, "plan_usd": 0}
                }
                if switched:
                    with self.assertRaisesRegex(Invalid, "identity_conflict"):
                        self.ledger.reconcile(
                            resolved | {"usage": resolved["usage"] | {"api_usd": 0}},
                            proof,
                            stamp(4),
                        )
                self.ledger.reconcile(resolved, proof, stamp(4))
                next_item = work(u, "baseline")
                grant = self.claim(unrelated, next_item, 5)
                self.assertEqual(grant["decision"], "granted")
                self.ledger.settle(
                    settlement(grant, actual_routes(unrelated, next_item)), stamp(7)
                )
        self.assertEqual(
            self.ledger.status("other-True", stamp(7))["left"]["period"]["api_usd"],
            99_999_998,
        )

    def test_partial_routes_block_grants_until_reconciled(self) -> None:
        self.ledger.set_period(period(api_usd=10), STAMP)
        catalog, profile, plan = inputs()
        plan["series_id"] = "source"
        for arm in (profile["baseline"], plan["candidate"]):
            arm["roles"].append(
                dict(arm["roles"][0], role="scout", requested_model="a")
            )
        _, budget, tariff = documents(judging_per=None)
        source = (freeze(catalog, profile, plan, STAMP), budget, tariff)
        unrelated = documents(series_id="unrelated", judging_per=None)
        item = work(self.approve(source))
        other = work(self.approve(unrelated), "baseline")

        grant = self.claim(source, item)
        reviewer, scout = actual_routes(source, item)
        bill = settlement(grant, [reviewer], cost=None, api=None)
        self.ledger.settle(bill, stamp(3))
        self.assert_decision(
            self.claim(unrelated, other, 4), "refused", "unreconciled_charge"
        )

        proof = self.root / "billing-proof"
        proof.write_bytes(b"billing export")
        paid_scout = dict(scout, billing_source="api")
        resolved = bill | {
            "routes": [reviewer, paid_scout],
            "usage": bill["usage"] | {"api_usd": 2, "plan_usd": 1},
        }
        changed_reviewer = dict(reviewer, reasoning="low")
        with self.assertRaisesRegex(Invalid, "identity_conflict: settlement"):
            self.ledger.reconcile(
                resolved | {"routes": [changed_reviewer, paid_scout]}, proof, stamp(4)
            )
        self.ledger.reconcile(resolved, proof, stamp(4))
        self.assertEqual(self.claim(unrelated, other, 5)["decision"], "granted")
        self.assertEqual(
            self.ledger.status("unrelated", stamp(5))["left"]["period"]["api_usd"], 8
        )

    def test_oversized_usage_leaves_run_and_shared_period_unchanged(self) -> None:
        self.ledger.set_period(period(), STAMP)
        parts = documents()
        unrelated = documents(series_id="unrelated")
        item = work(self.approve(parts))
        other = work(self.approve(unrelated), "baseline")
        grant = self.claim(parts, item)
        bill = settlement(grant, actual_routes(parts, item))
        before = self.ledger.status("run", stamp(3))

        for key in bill["usage"]:
            with self.subTest(field=key):
                oversized = bill | {"usage": bill["usage"] | {key: 10**15 + 1}}
                with self.assertRaises(Invalid) as error:
                    self.ledger.settle(oversized, stamp(3))
                self.assertEqual(
                    error.exception.issue,
                    {"code": "invalid_field", "field": f"settlement.usage.{key}"},
                )

        self.assertEqual(self.ledger.status("run", stamp(3)), before)
        self.assertEqual(self.claim(unrelated, other, 4)["decision"], "granted")

    def test_settlement_refuses_missing_or_changed_artifacts(self) -> None:
        self.ledger.set_period(period(), STAMP)
        parts = documents()
        item = work(self.approve(parts))
        grant = self.claim(parts, item)
        record = trial(self.root, parts[0], name=grant["run_id"])
        result = file_result(self.root, record)
        bill = settlement(
            grant, actual_routes(parts, item), status="completed", result=result
        )
        before = self.ledger.status("run", stamp(3))

        for role in ("execution", "output"):
            path = Path(result[role]["path"])
            original = path.read_bytes()
            for missing in (True, False):
                with self.subTest(role=role, missing=missing):
                    if missing:
                        path.unlink()
                    else:
                        path.write_bytes(b"changed")
                    with self.assertRaisesRegex(
                        Invalid, r"result_missing: settlement\.result"
                    ):
                        self.ledger.settle(bill, stamp(3))
                    self.assertEqual(self.ledger.status("run", stamp(3)), before)
                path.write_bytes(original)

        self.assertEqual(self.ledger.settle(bill, stamp(3))["state"], "completed")

    def test_completed_settlement_requires_routes_for_all_approved_roles(self) -> None:
        self.ledger.set_period(period(), STAMP)
        catalog, profile, plan = inputs()
        plan["series_id"] = "run"
        for arm in (profile["baseline"], plan["candidate"]):
            arm["roles"].append(
                dict(arm["roles"][0], role="scout", requested_model="a")
            )
        _, budget, tariff = documents(judging_per=None)
        parts = (freeze(catalog, profile, plan, STAMP), budget, tariff)
        item = work(self.approve(parts))
        grant = self.claim(parts, item)
        routes = actual_routes(parts, item)
        record = trial(self.root, parts[0], name=grant["run_id"])
        bill = settlement(
            grant, routes, status="completed", result=file_result(self.root, record)
        )

        for reported in ([], routes[:1]):
            with self.subTest(route_count=len(reported)):
                with self.assertRaises(Invalid) as error:
                    self.ledger.settle(bill | {"routes": reported}, stamp(3))
                self.assertEqual(
                    error.exception.issue,
                    {"code": "unknown_route", "field": "settlement.routes"},
                )
                snapshot = self.ledger.status("run", stamp(4))
                self.assertEqual(snapshot["runs"][0]["state"], "running")
                self.assertEqual(
                    snapshot["coverage"]["costs"]["reserved"]["plan_usd"],
                    grant["reserved"]["plan_usd"],
                )

        self.assertEqual(self.ledger.settle(bill, stamp(5))["state"], "completed")
        self.assertEqual(self.claim(parts, item, 5)["decision"], "reuse")

    def test_model_free_run_can_complete_without_routes(self) -> None:
        self.ledger.set_period(period(), STAMP)
        catalog, profile, plan = inputs()
        for arm in (profile["baseline"], plan["candidate"]):
            arm.update(uses_model=False, roles=[])
        plan["variable"] = {"kind": "plugin", "name": "review"}
        plan["candidate"]["plugins"]["review"]["version"] = "2"
        _, budget, tariff = documents(judging_per=None)
        parts = (freeze(catalog, profile, plan, STAMP), budget, tariff)
        item = work(self.approve(parts))

        self.complete(parts, item, self.claim(parts, item), 3, cost=0)
        self.assertEqual(self.claim(parts, item, 4)["decision"], "reuse")

    def test_completed_ambiguous_evidence_cannot_be_turned_into_a_retry(self) -> None:
        self.ledger.set_period(period(), STAMP)
        parts = documents()
        item = work(self.approve(parts))
        grant = self.claim(parts, item)
        record = trial(self.root, parts[0], name=grant["run_id"])
        result = file_result(self.root, record)
        bill = settlement(
            grant,
            actual_routes(parts, item),
            cost=None,
            status="completed",
            result=result,
        )
        ambiguous = self.ledger.settle(bill, stamp(3))
        self.assertEqual(ambiguous["charged"]["plan_usd"], Decimal("5.6"))
        self.assertEqual(self.ledger.settle(bill, stamp(4)), ambiguous)
        complete = bill | {"usage": bill["usage"] | {"plan_usd": 1}}
        evidence = Path(result["execution"]["path"])
        for different in (
            dict(complete, status="timeout", result=None),
            dict(complete, result=dict(result, attempt_id="other")),
        ):
            with self.assertRaisesRegex(Invalid, "identity_conflict"):
                self.ledger.reconcile(different, evidence, stamp(4))
        done = self.ledger.reconcile(complete, evidence, stamp(4))
        self.assertEqual(done["state"], "completed")
        self.assertEqual(self.ledger.reconcile(complete, evidence, stamp(5)), done)
        self.assertEqual(self.ledger.settle(bill, stamp(5)), ambiguous)
        self.assertEqual(self.claim(parts, item, 5)["decision"], "reuse")

    def test_reconciling_verified_result_with_lost_output_releases_global_block(
        self,
    ) -> None:
        self.ledger.set_period(period(), STAMP)
        parts = documents()
        unrelated = documents(series_id="unrelated")
        item = work(self.approve(parts))
        other = work(self.approve(unrelated), "baseline")
        grant = self.claim(parts, item)
        record = trial(self.root, parts[0], name=grant["run_id"])
        result = file_result(self.root, record)
        bill = settlement(grant, [], cost=None, status="completed", result=result)
        self.assertTrue(self.ledger.settle(bill, stamp(3))["unbounded"])
        Path(result["output"]["path"]).unlink()

        evidence = self.root / "billing-proof"
        evidence.write_bytes(b"billing export")
        resolved = bill | {"usage": bill["usage"] | {"plan_usd": 1}}
        with self.assertRaisesRegex(Invalid, "unknown_route: settlement.routes"):
            self.ledger.reconcile(resolved, evidence, stamp(4))
        self.assert_decision(
            self.claim(unrelated, other, 4), "refused", "unreconciled_charge"
        )

        done = self.ledger.reconcile(
            resolved | {"routes": actual_routes(parts, item)}, evidence, stamp(4)
        )
        self.assertEqual((done["state"], done["charged"]["plan_usd"]), ("completed", 1))
        self.assert_decision(self.claim(parts, item, 5), "refused", "result_missing")
        self.assertEqual(
            self.ledger.status("run", stamp(5))["coverage"]["states"][item["trial_id"]],
            "invalid",
        )
        self.assertEqual(self.claim(unrelated, other, 5)["decision"], "granted")

    def test_run_routes_check_role_model_reasoning_and_billing(self) -> None:
        self.ledger.set_period(period(), STAMP)
        for mode, reason in (
            ("model", "model_substituted"),
            ("reasoning", "model_substituted"),
            ("billing", "billing_switched"),
        ):
            with self.subTest(mode=mode):
                parts = documents(series_id=mode)
                if mode == "model":
                    catalog, profile, plan = inputs()
                    plan["series_id"] = mode
                    plan["candidate"]["roles"][0]["requested_model"] = "b"
                    for arm in (profile["baseline"], plan["candidate"]):
                        arm["roles"].append(
                            dict(arm["roles"][0], role="scout", requested_model="a")
                        )
                    parts = (freeze(catalog, profile, plan, STAMP), parts[1], parts[2])
                quote = self.approve(parts)
                item = work(quote)
                granted = self.claim(parts, item)
                held = self.ledger.status(mode, stamp(1))["held_for_judging"][
                    "plan_usd"
                ]
                routes = actual_routes(parts, item)
                if mode == "model":
                    routes[0]["model"], routes[1]["model"] = (
                        routes[1]["model"],
                        routes[0]["model"],
                    )
                elif mode == "reasoning":
                    routes[0]["reasoning"] = "low"
                else:
                    routes[0]["billing_source"] = "api"
                    routes[0]["reasoning"] = "low"
                record = trial(self.root, parts[0], name=granted["run_id"])
                bill = settlement(
                    granted,
                    routes,
                    api=int(mode == "billing"),
                    status="completed",
                    result=file_result(self.root, record),
                )
                self.assertEqual(self.ledger.settle(bill, stamp(3))["state"], "failed")
                snapshot = self.ledger.status(mode, stamp(4))
                self.assertEqual(snapshot["stop_reason"], reason)
                self.assertEqual(snapshot["coverage"]["costs"]["spent"]["plan_usd"], 1)
                self.assertEqual(
                    snapshot["held_for_judging"]["plan_usd"],
                    held - judge(quote, item)["ceiling"]["plan_usd"],
                )
                self.ledger.resume(mode, "account inspected", stamp(4))
                self.assert_decision(
                    self.claim(parts, item, 5), "refused", "not_retryable"
                )

    def test_execution_hash_cannot_be_used_as_evidence_for_a_second_trial(self) -> None:
        self.ledger.set_period(period(), STAMP)
        parts = documents()
        quote = self.approve(parts)
        item = work(quote)
        record = self.complete(parts, item, self.claim(parts, item), 3)
        other = work(quote, rep="2")
        grant = self.claim(parts, other, 4)
        bill = settlement(
            grant,
            actual_routes(parts, other),
            status="completed",
            result=file_result(self.root, record),
        )
        with self.assertRaisesRegex(Invalid, "evidence_reused"):
            self.ledger.settle(bill, stamp(6))
        self.assertEqual(self.claim(parts, other, 7)["decision"], "busy")

    def test_over_limit_stop_takes_precedence_over_complete_coverage_in_report(
        self,
    ) -> None:
        self.ledger.set_period(period(), STAMP)
        parts = documents(repetitions=("1",), judging_per=None)
        quote = self.approve(parts)
        baseline, candidate = work(quote, "baseline"), work(quote)
        first = self.complete(
            parts, baseline, self.claim(parts, baseline), 3, outcome="failure"
        )
        last = self.complete(
            parts, candidate, self.claim(parts, candidate, 3), 5, cost=6
        )
        snapshot = self.ledger.status("run", stamp(5))
        self.assertTrue(snapshot["coverage"]["complete"])
        self.assertEqual(snapshot["bundle_stop_reason"], "over_limit")
        row = self.report((parts[0], [first, last]))["series"][0]
        self.assertEqual(row["verdict"], "INCOMPLETE")
        self.assertIn("stopped", [r["code"] for r in row["reasons"]])

    def test_seeded_interleaving_never_grants_beyond_any_scope(self) -> None:
        rng = random.Random(109)
        cap = period(plan_usd=95)
        self.ledger.set_period(cap, STAMP)
        batches = [
            documents(
                series_id=f"series-{n}",
                calibration=True,
                series_limits={"plan_usd": 24},
                case_limits={"plan_usd": Decimal("12.8")},
            )
            for n in range(5)
        ]
        menu = [(parts, self.approve(parts)) for parts in batches]
        outstanding: list[tuple[tuple[dict, dict, dict], dict, dict]] = []
        for second in range(1, 301):
            if outstanding and rng.randrange(3) == 0:
                parts, item, grant = outstanding.pop(rng.randrange(len(outstanding)))
                quote = next(q for p, q in menu if p is parts)
                if rng.randrange(4):
                    self.ledger.settle(
                        settlement(
                            grant,
                            actual_routes(parts, item),
                            cost=Decimal(rng.randrange(1, 6)) / 5,
                        ),
                        stamp(second),
                    )
                else:
                    record = trial(
                        self.root, parts[0], item["arm"], name=grant["run_id"]
                    )
                    self.ledger.settle(
                        settlement(
                            grant,
                            actual_routes(parts, item),
                            status="completed",
                            result=file_result(self.root, record),
                        ),
                        stamp(second),
                    )
            else:
                parts, quote = rng.choice(menu)
                item = rng.choice(quote["trials"])
                reply = self.claim(parts, item, second)
                if reply["decision"] == "granted":
                    outstanding.append((parts, item, reply))
            sid = quote["series_id"]
            status = self.ledger.status(sid, stamp(second))
            for kind in ("series", "period"):
                self.assertTrue(
                    all(left >= 0 for left in status["left"][kind].values()),
                    (second, kind, status),
                )
            cases: dict[tuple[str, str], dict] = {}
            for run in status["runs"]:
                if run["series_id"] == sid:
                    costs = cases.setdefault(
                        (run["case_id"], run["case_version"]), zero()
                    )
                    for dim in DIMENSIONS:
                        costs[dim] += run["charged"][dim]
                        self.assertLessEqual(
                            costs[dim], quote["limits"]["case"][dim], (second, dim)
                        )
        self.assertGreater(self.launched, 15)
