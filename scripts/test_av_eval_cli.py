import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from eval_contract import encode, freeze
from test_av_eval_adapters import judge_records, save_jsonl
from test_av_eval_contract import CLI
from test_av_eval_ledger import settlement


class Tables(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows = []
        self.links = []
        self.cell = None

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag == "tr":
            self.rows.append([])
        if tag == "td":
            self.cell = ""
        if tag == "a":
            self.links.append(dict(attrs)["href"])

    def handle_data(self, data: str) -> None:
        if self.cell is not None:
            self.cell += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "td":
            self.rows[-1].append(self.cell)
            self.cell = None


class ConsumerTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "offline demo"
        self.out = self.root / "report"
        self.bundle = self.root / "bundle.json"
        subprocess.run(
            [sys.executable, CLI.with_name("av_eval_examples.py"), "--out", self.root],
            check=True,
            capture_output=True,
        )

    def report(self, *args: str, code: int = 0) -> str:
        proc = subprocess.run(
            [
                sys.executable,
                CLI,
                "report",
                "--bundle",
                self.bundle,
                "--root",
                f"demo={self.root}",
                "--out",
                self.out,
                *args,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, code, proc.stderr)
        self.assertNotIn("PRIVATE", proc.stderr)
        return proc.stdout

    def test_examples_are_reproducible_and_agree_in_both_views(self) -> None:
        path = self.out / "result.json"
        before = path.read_bytes()
        cli = self.report("--profile", str(self.root / "profile.json"))
        self.assertEqual(before, path.read_bytes())
        result = json.loads(before)
        self.assertIs(result["synthetic"], True)
        series = {s["series_id"]: s for s in result["series"]}
        parsed = Tables()
        parsed.feed((self.out / "report.html").read_text())
        for name, verdict, trend, release in [
            ("improvement", "PASS", "improved", "eligible"),
            ("cheaper-regression", "FAIL", "regressed", "blocked"),
        ]:
            row = series[name]
            self.assertEqual(
                [row[k] for k in ("verdict", "change", "release")],
                [verdict, trend, release],
            )
            self.assertIn([name, verdict, trend, release, "complete"], parsed.rows)
            self.assertIn(f"{name}\t{verdict}\t{trend}\t{release}\tcomplete", cli)
        for name, reason in [
            ("missing-baseline", "missing_baseline"),
            ("interrupted", "stopped"),
            ("stale-sha", "stale_sha"),
            ("incompatible-version", "unsupported_version"),
            ("reused-evidence", "evidence_reused"),
            ("extra-repetition", "unexpected_repetition"),
        ]:
            self.assertEqual(series[name]["verdict"], "INCOMPLETE")
            self.assertIn(reason, [r["code"] for r in series[name]["reasons"]])
            self.assertIn(reason, cli)
            self.assertTrue(any(reason in r for r in parsed.rows))
        expected = [
            [
                "candidate",
                "tariff",
                "USD",
                "12",
                "6",
                "1",
                "2",
                "3",
                "6 / 2 = 3",
                "6 / 1 = 6",
            ],
            [
                "candidate",
                "wait_s",
                "s",
                "8",
                "2/2",
                "6",
                "10",
                "8",
                "insufficient_sample",
            ],
            ["candidate", "wait_s", "s", "10.5", "20/20", "1", "20", "10.5", "19"],
            ["candidate", "3", "2", "1", "1", "1", "0"],
            [
                "cost",
                "lower",
                "USD",
                "8",
                "4",
                "-4",
                "-50",
                "improved",
                "informational",
            ],
        ]
        for cells in expected:
            self.assertIn("\t".join(cells), cli)
            self.assertTrue(cells in parsed.rows, cells)
        for message in (
            "No successes",
            "zero_baseline",
            "missing_tariff",
            "missing_observation",
        ):
            self.assertIn(message, cli)
            self.assertTrue(any(message in cell for r in parsed.rows for cell in r))
        self.assertEqual(series["improvement"]["execution"]["duration_s"]["value"], 10)
        self.assertEqual(series["interrupted"]["completeness"], "partial")
        self.assertTrue(parsed.links)
        for url in parsed.links:
            link = urlsplit(url)
            self.assertIn(link.scheme, ("file", ""))
            self.assertTrue((self.out / unquote(link.path)).is_file())
        for ref in result["evidence"].values():
            if ref["verified"]:
                self.assertEqual(
                    hashlib.sha256((self.root / ref["path"]).read_bytes()).hexdigest(),
                    ref["sha256"],
                )

    def test_missing_profile_and_non_destructive_error(self) -> None:
        self.report("--profile", str(self.root / "absent"))
        data = json.loads((self.out / "result.json").read_bytes())
        self.assertTrue(all(s["verdict"] == "INCOMPLETE" for s in data["series"]))
        self.bundle.write_text("{PRIVATE")
        self.report(code=2)
        self.assertEqual(self.bundle.read_text(), "{PRIVATE")

    def test_archive_import_privacy_escaping_and_diagnostics(self) -> None:
        source = {
            "adapter": "qa",
            "root": "demo",
            "path": "old.jsonl",
            "consent": "local_only",
        }
        raw = {
            "selector": "model",
            "n": 1,
            "k": 1,
            "agent": "fe",
            "session": "PRIVATE",
            "error": "PRIVATE",
            "cost_usd": 1,
        }
        (self.root / "old.jsonl").write_text(json.dumps(raw))
        self.bundle.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "kind": "bundle",
                    "series": [
                        {"series_id": "<script>&", "sources": [source]},
                        {
                            "series_id": "missing",
                            "sources": [dict(source, path="no-file")],
                        },
                    ],
                }
            )
        )
        cli = self.report()
        html = (self.out / "report.html").read_text()
        data = (self.out / "result.json").read_text()
        self.assertIn("&lt;script&gt;&amp;", html)
        self.assertNotIn("<script>", html)
        self.assertNotIn("PRIVATE", cli + html + data)
        self.assertIn("qa.wall_s", cli)
        self.assertIn("evidence_missing", html)
        self.assertNotIn("no-file", html)
        self.assertEqual(len(json.loads(data)["series"]), 2)

    def test_invalid_proof_is_not_clickable(self) -> None:
        (self.root / "improvement/baseline-1.out.json").write_text("PRIVATE")
        self.report("--profile", str(self.root / "profile.json"))
        tables = Tables()
        tables.feed((self.out / "report.html").read_text())
        self.assertFalse(
            any("improvement/baseline-1.out.json" in url for url in tables.links)
        )
        self.assertTrue(any("evidence_mismatch" in row for row in tables.rows))

    def test_output_must_not_replace_input(self) -> None:
        self.bundle = self.out / "result.json"
        body = json.dumps(
            {
                "kind": "bundle",
                "schema_version": 1,
                "series": [{"series_id": "x", "sources": []}],
            }
        )
        self.bundle.write_text(body)
        self.report(code=2)
        self.assertEqual(self.bundle.read_text(), body)


class BudgetCliTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "offline demo"
        self.ledger = self.root / "state" / "budget.sqlite3"
        self.estimate_path = self.root / "estimate.json"
        self.status_path = self.root / "status.json"
        self.quote_args = (
            "--plan",
            self.root / "improvement/lock.json",
            "--budget",
            self.root / "budget.json",
            "--tariff",
            self.root / "tariff.json",
        )
        subprocess.run(
            [sys.executable, CLI.with_name("av_eval_examples.py"), "--out", self.root],
            check=True,
            capture_output=True,
        )

    def command(self, name: str, *args: str | Path) -> list[str | Path]:
        return [sys.executable, CLI, name, "--ledger", self.ledger, *args]

    def cli(
        self, name: str, *args: str | Path, code: int = 0, error: str | None = None
    ) -> str:
        proc = subprocess.run(
            self.command(name, *args), capture_output=True, text=True, check=False
        )
        self.assertEqual(proc.returncode, code, proc.stderr)
        self.assertNotIn("PRIVATE", proc.stderr)
        if code == 2:
            self.assertTrue(proc.stderr)
        if error is not None:
            self.assertIn(error, proc.stderr)
        return proc.stdout

    def load(self, path: Path) -> dict:
        return json.loads(path.read_bytes(), parse_float=Decimal)

    def estimate(self, *args: str | Path) -> tuple[dict, str]:
        output = self.cli(
            "estimate", *self.quote_args, "--out", self.estimate_path, *args
        )
        return self.load(self.estimate_path), output

    def approve_args(self, quote: dict) -> tuple[str | Path, ...]:
        maximum = quote["totals"]["maximum"]
        return (
            *self.quote_args,
            "--api-usd",
            str(maximum["api_usd"]),
            "--plan-usd",
            str(maximum["plan_usd"]),
            "--approval-ref",
            "synthetic approval",
        )

    def set_period(self) -> None:
        self.cli("period", "--period", self.root / "period.json")

    def approve(self, quote: dict) -> None:
        self.cli("approve", *self.approve_args(quote))

    def work_trial(self, quote: dict, stage: str = "candidate") -> dict:
        return next(t for t in quote["trials"] if t["stage"] == stage)

    def claim_args(
        self, trial_id: str, stage: str = "candidate"
    ) -> tuple[str | Path, ...]:
        return (
            "--series",
            "improvement",
            "--trial",
            trial_id,
            "--config",
            self.root / (stage + ".json"),
            "--input-tokens",
            "1000",
        )

    def grant(self, trial: dict) -> dict:
        return json.loads(
            self.cli(
                "claim",
                *self.claim_args(trial["trial_id"], trial["stage"]),
                "--requester",
                "cli",
            )
        )

    def proof(self, arm: str = "candidate") -> dict:
        attempt = self.load(self.root / f"improvement/{arm}-1.json")
        return {"attempt_id": attempt["attempt_id"]} | {
            key: {"path": str(self.root / ref["path"]), "sha256": ref["sha256"]}
            for key, ref in attempt["evidence"].items()
            if key in ("execution", "output")
        }

    def settle(
        self,
        grant: dict,
        stage: str = "candidate",
        *,
        status: str,
        cost: int | None = 1,
        error: str | None = None,
        result: dict | None = None,
    ) -> dict:
        config = self.load(self.root / (stage + ".json"))
        routes = [
            {
                key: role[key]
                for key in ("role", "reasoning", "operator", "billing_source")
            }
            | {"model": role["requested_model"]}
            for role in config["roles"]
        ]
        path = self.root / "settlement.json"
        path.write_bytes(
            encode(
                settlement(
                    grant, routes, cost=cost, status=status, error=error, result=result
                )
            )
        )
        return json.loads(self.cli("settle", "--settlement", path))

    def status(self) -> tuple[dict, str]:
        output = self.cli(
            "status", "--series", "improvement", "--out", self.status_path
        )
        return self.load(self.status_path), output

    def test_estimate_shows_costs_before_approval(self) -> None:
        _, text = self.estimate()

        rows = text.splitlines()
        for row in (
            "improvement\tyes",
            "1\t2\t2\tdemo-a, demo-b, demo/judge\t4\t4",
            "Stage or total\tAPI USD\tSubscription USD",
            "Baseline refresh\t0\t11.2",
            "Judging\t5.2\t0",
            "first_pass\t5.2\t22.4",
            "with_retries\t10.4\t44.8",
            "maximum\t10.4\t44.8",
            "demo window\t448\tsynthetic example",
            "Total\tspent\t0\t0",
            "Total\treserved\t0\t0",
            "Total\tavoided\t0\t0",
            "Total\tto_finish\t5.2\t22.4",
            "Candidate\tto_finish\t0\t11.2",
            "Waiting forecast: No estimate (no_history)",
            "Time limits are not a forecast.",
        ):
            with self.subTest(row=row):
                self.assertIn(row, rows)
        self.assertIn("Human time\nActive seconds\n60\n", text)

    def test_estimate_shows_refusal_and_unknown_costs_for_unbounded_work(self) -> None:
        budget_path = self.root / "budget.json"
        budget = self.load(budget_path)
        budget["arms"]["candidate"]["calls"] = None
        budget_path.write_bytes(encode(budget))

        _, text = self.estimate()

        rows = text.splitlines()
        for row in (
            "improvement\tno",
            "unbounded\tcalls",
            "Candidate\tunknown\tunknown",
            "maximum\tunknown\tunknown",
            "demo window\tunknown\tsynthetic example",
        ):
            with self.subTest(row=row):
                self.assertIn(row, rows)

    def test_estimate_shows_no_subscription_quota_for_api_only_tariff(self) -> None:
        tariff_path = self.root / "tariff.json"
        tariff = self.load(tariff_path)
        for entry in tariff["entries"]:
            entry["billing"] = "api"
            entry.pop("quota", None)
        tariff_path.write_bytes(encode(tariff))

        _, text = self.estimate()

        self.assertIn("Subscription quota: none", text.splitlines())

    def test_estimate_approve_claim_settle_and_status(self) -> None:
        estimate, _ = self.estimate()
        quote = estimate["quote"]
        self.set_period()
        self.cli("approve", *self.approve_args(quote), "--plan-usd", "0", code=2)
        self.approve(quote)
        item = self.work_trial(quote)
        grant = self.grant(item)
        self.assertEqual(grant["decision"], "granted")

        settled = self.settle(grant, status="completed", result=self.proof())
        self.assertEqual(settled["state"], "completed")
        status, text = self.status()
        self.assertEqual(status["kind"], "budget_status")
        self.assertEqual(status["coverage"]["states"][item["trial_id"]], "completed")
        self.assertEqual(status["coverage"]["costs"]["spent"]["plan_usd"], 1)
        self.assertIn(grant["run_id"], text)
        self.assertIn("completed", text)
        rows = text.splitlines()
        started, ended = status["started_at"], status["ended_at"]
        for row in (
            f"improvement\tapproved\t—\t—\tincomplete\t{started}\t{ended}",
            "Series left\t10.4\t43.8\t99999997\t99999999\t99999999\t99999999\t99999998",
            "Period left\t20\t59\t99999997\t99999999\t99999999\t99999999\t99999998",
            "Held for judging\t5.2\t0\t4440000\t204\t44\t4\t2520",
        ):
            with self.subTest(row=row):
                self.assertIn(row, rows)

        judge = next(t for t in quote["trials"] if item["trial_id"] in t["depends_on"])
        grant = json.loads(
            self.cli(
                "claim",
                *self.claim_args(judge["trial_id"], "judge"),
                "--requester",
                "cli",
            )
        )
        self.assertEqual(grant["decision"], "granted")

    def test_reconcile_resume_and_close(self) -> None:
        estimate, _ = self.estimate()
        quote = estimate["quote"]
        self.set_period()
        self.approve(quote)
        item = self.work_trial(quote)
        grant = self.grant(item)
        settled = self.settle(grant, status="error", cost=None, error="rate_limited")
        self.assertEqual(settled["state"], "ambiguous")

        settlement_path = self.root / "settlement.json"
        bill = self.load(settlement_path)
        bill["usage"]["plan_usd"] = 1
        settlement_path.write_bytes(encode(bill))
        evidence = self.root / "bill.txt"
        reconcile_args = ("--settlement", settlement_path, "--evidence", evidence)
        self.cli("reconcile", *reconcile_args, code=2, error="evidence_missing")
        evidence.write_text("Subscription usage: 1 USD")
        resolved = json.loads(self.cli("reconcile", *reconcile_args))
        self.assertEqual(
            (resolved["state"], resolved["charged"]["plan_usd"]), ("failed", 1)
        )

        other = self.work_trial(quote, "baseline")
        args = (*self.claim_args(other["trial_id"], "baseline"), "--requester", "cli")
        denied = json.loads(self.cli("claim", *args, code=3))
        self.assertEqual(
            (denied["reason"], denied["stop_reason"]), ("stopped", "rate_limited")
        )

        self.cli("resume", "--series", "improvement", "--reason", "provider recovered")
        retry = self.grant(item)
        self.assertEqual(retry["retry_of"], grant["run_id"])
        self.settle(retry, status="completed", result=self.proof())

        self.cli("close", "--series", "improvement", "--reason", "evaluation ended")
        denied = json.loads(self.cli("claim", *args, code=3))
        self.assertEqual(denied["reason"], "closed")

    def test_concurrent_claims_share_one_reservation(self) -> None:
        estimate, _ = self.estimate()
        self.set_period()
        self.approve(estimate["quote"])
        trial = self.work_trial(estimate["quote"])
        args = self.claim_args(trial["trial_id"])

        with (
            subprocess.Popen(
                self.command("claim", *args, "--requester", "cli"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            ) as cli,
            subprocess.Popen(
                self.command("claim", *args, "--requester", "pantheon"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            ) as pantheon,
        ):
            results = {}
            for requester, proc in (("cli", cli), ("pantheon", pantheon)):
                output, error = proc.communicate(timeout=10)
                self.assertIn(proc.returncode, (0, 3), error)
                results[proc.returncode] = (requester, json.loads(output))

        requester, granted = results[0]
        self.assertEqual(granted["decision"], "granted")
        self.assertEqual(results[3][1]["decision"], "busy")
        self.assertEqual(results[3][1]["run_id"], granted["run_id"])
        status, text = self.status()
        (run,) = status["runs"]
        self.assertEqual(
            (run["run_id"], run["requester"]), (granted["run_id"], requester)
        )
        self.assertIn(requester, text)

    def test_read_only_commands_and_unapproved_claim_never_create_ledger(self) -> None:
        estimate, _ = self.estimate()
        args = self.claim_args(self.work_trial(estimate["quote"])["trial_id"])
        self.assertFalse(self.ledger.exists())
        self.cli("status", "--series", "improvement", code=2)
        denial = json.loads(self.cli("claim", *args, "--requester", "cli", code=3))
        self.assertEqual(denial["reason"], "no_approval")
        self.assertFalse(self.ledger.parent.exists())

        self.set_period()
        before = self.ledger.read_bytes()
        self.estimate()
        self.assertEqual(self.ledger.read_bytes(), before)
        self.approve(estimate["quote"])
        before = self.ledger.read_bytes()
        self.estimate()
        self.status()
        self.assertEqual(self.ledger.read_bytes(), before)

    def history_bundle(self, case_id: str = "example") -> Path:
        sources = []
        cases = self.root / "cases"
        cases.mkdir()
        (cases / f"{case_id}.json").write_bytes(encode({"id": case_id}))
        for arm, rep in (("baseline", 1), ("baseline", 2), ("candidate", 1)):
            run_id = f"{arm}-{rep}"
            folder = self.root / "results" / run_id
            folder.mkdir(parents=True)
            model = "demo-a" if arm == "baseline" else "demo-b"
            (folder / "meta.json").write_bytes(
                encode(
                    {
                        "run_id": run_id,
                        "case": case_id,
                        "rep": rep,
                        "arm_name": arm,
                        "arm": {"sha": "b" * 40, "plugin_version": "1"},
                        "cost_usd": 2,
                        "wall_s": 10 * rep,
                        "started": "2026-01-02T00:00:00Z",
                        "series": "previous",
                        "is_error": False,
                        "facts": {
                            "harness": {"name": "omp", "version": "1"},
                            "model_usage": {model: {"input": 1}},
                        },
                    }
                )
            )
            (folder / "judged.json").write_bytes(
                encode(
                    {
                        "run_id": run_id,
                        "important_found": [],
                        "important_total": 0,
                        "km_found": 0,
                        "km_total": 0,
                        "false_alarms": 0,
                        "harmful_fix": False,
                    }
                )
            )
            sources.append(
                {
                    "adapter": "review",
                    "root": "r",
                    "path": str(folder.relative_to(self.root)),
                    "consent": "public",
                }
            )
        ref = save_jsonl(
            self.root, "judge.jsonl", judge_records(provider="demo", model="judge")
        )
        sources.append(dict(ref, adapter="judge_session", consent="public"))
        path = self.root / "history.json"
        path.write_bytes(
            encode(
                {
                    "kind": "bundle",
                    "schema_version": 1,
                    "series": [{"series_id": "previous", "sources": sources}],
                }
            )
        )
        return path

    def test_history_separates_costs_and_reports_missing_repetition(self) -> None:
        path = self.history_bundle()
        text = self.cli(
            "estimate",
            "--history",
            path,
            "--root",
            f"r={self.root}",
            "--out",
            self.estimate_path,
        )
        doc = self.load(self.estimate_path)
        self.assertIsNone(doc["quote"])
        (price,) = doc["history"]
        self.assertEqual(price["state"], "incomplete")
        self.assertEqual(
            price["missing"], [[["review", "example", None], "candidate", "2"]]
        )
        self.assertEqual(
            {key: val for c in price["costs"] for key, val in c["scopes"].items()},
            {"work": 6, "judging": Decimal("0.40")},
        )
        self.assertIn("Work", text)
        self.assertIn("Judging", text)
        self.assertIn("\t6\t", text)
        self.assertIn("\t0.4", text)
        self.assertIn("incomplete", text)
        self.assertIn("previous\treview\texample\t—\tcandidate\t2", text)
        self.assertNotIn("PRIVATE", text)

    def test_history_case_controls_are_replaced_in_estimate_text_only(self) -> None:
        case_id = "example\x1b[0m\x7f\x9fé"
        path = self.history_bundle(case_id)
        text = self.cli(
            "estimate",
            "--history",
            path,
            "--root",
            f"r={self.root}",
            "--out",
            self.estimate_path,
        )

        (history,) = self.load(self.estimate_path)["history"]
        self.assertEqual(
            history["missing"], [[["review", case_id, None], "candidate", "2"]]
        )
        self.assertIn(
            "previous\treview\texample [0m  é\t—\tcandidate\t2", text.splitlines()
        )
        self.assertNotRegex(text, r"[\x1b\x7f\x9f]")

    def test_history_explains_partial_costs_and_shows_other_scopes(self) -> None:
        path = self.history_bundle()
        meta_path = self.root / "results/candidate-1/meta.json"
        meta = self.load(meta_path)
        del meta["cost_usd"]
        meta_path.write_bytes(encode(meta))
        bundle = self.load(path)
        examples = {
            s["series_id"]: s for s in self.load(self.root / "bundle.json")["series"]
        }
        retry = examples["retry"]
        source = next(
            s for s in retry["sources"] if s["path"] == "retry/candidate-1-retry.json"
        )
        attempt_path = self.root / source["path"]
        attempt = self.load(attempt_path)
        judging = next(c for c in attempt["charges"] if c["scope"] == "judging")
        judging.update(basis="paid", billing_source="api")
        del judging["tariff_version"]
        body = encode(attempt)
        attempt_path.write_bytes(body)
        source["sha256"] = hashlib.sha256(body).hexdigest()

        bundle["series"].extend((retry, examples["missing-tariff"]))
        path.write_bytes(encode(bundle))

        text = self.cli(
            "estimate",
            "--history",
            path,
            "--root",
            f"r={self.root}",
            "--root",
            f"demo={self.root}",
            "--out",
            self.estimate_path,
        )

        self.assertIn("\tmissing_field\treview.execution.cost_usd\treview:", text)
        self.assertIn("Work\tSetup\tCalibration\tJudging", text)
        rows = text.splitlines()
        self.assertIn("retry\ttariff\tUSD\t\t12\t1\t2\t—", rows)
        self.assertIn("retry\tpaid\tUSD\t\t—\t—\t—\t3", rows)
        self.assertIn("missing-tariff\t—\t—\t—\tunknown\t—\t—\tnot recorded", rows)

    def test_history_names_native_attempts_with_missing_costs(self) -> None:
        bundle = self.load(self.root / "bundle.json")
        bundle["series"] = [
            series
            for series in bundle["series"]
            if series["series_id"] == "partial-cost"
        ]
        path = self.root / "history.json"
        path.write_bytes(encode(bundle))

        text = self.cli(
            "estimate",
            "--history",
            path,
            "--root",
            f"demo={self.root}",
            "--out",
            self.estimate_path,
        )

        (price,) = self.load(self.estimate_path)["history"]
        self.assertEqual((price["state"], price["completed"]), ("incomplete", 4))
        rows = text.splitlines()
        self.assertIn("partial-cost\ttariff\tUSD\t\t6\t—\t—\tnot recorded", rows)
        attempts = ("partial-cost/baseline-2", "partial-cost/candidate-2")
        self.assertCountEqual(
            price["issues"],
            [
                {"code": "missing_field", "field": "charges", "attempt_id": attempt}
                for attempt in attempts
            ],
        )
        for attempt in attempts:
            self.assertIn(f"partial-cost\tmissing_field\tcharges\t{attempt}\t—", rows)

    def test_forecast_accounts_for_baseline_evidence(self) -> None:
        path = self.history_bundle()
        history_args = ("--history", path, "--root", f"r={self.root}")
        estimate, text = self.estimate(*history_args)
        self.assertEqual(
            (estimate["forecast"]["state"], estimate["forecast"]["trials"]),
            ("estimated", 8),
        )
        self.assertIn("judge_session", text)
        self.assertIn(
            "120\t125\t130\t2\t8\t4\t2026-01-01T00:00:00Z\t2026-01-02T00:00:00Z",
            text.splitlines(),
        )
        self.set_period()
        self.approve(estimate["quote"])
        item = self.work_trial(estimate["quote"], "baseline")
        proof = self.proof("baseline")
        self.settle(self.grant(item), "baseline", status="completed", result=proof)
        estimate, _ = self.estimate(*history_args)
        self.assertEqual(
            (estimate["forecast"]["state"], estimate["forecast"]["trials"]),
            ("estimated", 7),
        )

        second_lock = self.root / "follow-up.json"
        second_plan = self.load(self.root / "plan.json") | {"series_id": "follow-up"}
        second_lock.write_bytes(
            encode(
                freeze(
                    self.load(self.root / "catalog.json"),
                    self.load(self.root / "profile.json"),
                    second_plan,
                    "2026-01-01T00:00:00Z",
                )
            )
        )
        follow_up, _ = self.estimate(*history_args, "--plan", second_lock)
        self.assertEqual(follow_up["coverage"]["states"][item["trial_id"]], "reused")
        self.assertEqual(
            (follow_up["forecast"]["state"], follow_up["forecast"]["trials"]),
            ("estimated", 7),
        )

        Path(proof["output"]["path"]).unlink()

        estimate, text = self.estimate(*history_args)
        self.assertEqual(estimate["coverage"]["states"][item["trial_id"]], "invalid")
        self.assertEqual(estimate["forecast"]["state"], "blocked")
        self.assertEqual(estimate["forecast"]["reason"], "evidence_missing")
        self.assertNotIn("expected_s", estimate["forecast"])
        self.assertIn("evidence_missing", text)

    def test_stop_reason_flows_to_existing_result(self) -> None:
        estimate, _ = self.estimate()
        self.set_period()
        self.approve(estimate["quote"])
        item = self.work_trial(estimate["quote"])
        self.settle(self.grant(item), status="error", error="payment_required")
        status, _ = self.status()
        self.assertEqual(status["bundle_stop_reason"], "payment_required")

        bundle = self.root / "bundle.json"
        result = self.root / "report/result.json"
        doc = self.load(bundle)
        series = next(s for s in doc["series"] if s["series_id"] == "improvement")
        before = next(
            s for s in self.load(result)["series"] if s["series_id"] == "improvement"
        )
        self.assertEqual(before["verdict"], "PASS")
        series["stop_reason"] = status["bundle_stop_reason"]
        bundle.write_bytes(encode(doc))
        subprocess.run(
            [
                sys.executable,
                CLI,
                "report",
                "--bundle",
                bundle,
                "--profile",
                self.root / "profile.json",
                "--root",
                f"demo={self.root}",
                "--out",
                result.parent,
            ],
            check=True,
            capture_output=True,
        )
        after = next(
            s for s in self.load(result)["series"] if s["series_id"] == "improvement"
        )
        self.assertEqual(after["verdict"], "INCOMPLETE")

    def test_approval_refusal_does_not_expose_the_model(self) -> None:
        estimate, _ = self.estimate()
        self.set_period()
        plan = self.load(self.root / "plan.json")
        plan["candidate"]["roles"][0]["requested_model"] = "PRIVATE"
        frozen = freeze(
            self.load(self.root / "catalog.json"),
            self.load(self.root / "profile.json"),
            plan,
            "2026-01-01T00:00:00Z",
        )
        (self.root / "improvement/lock.json").write_bytes(encode(frozen))

        self.cli(
            "approve",
            *self.approve_args(estimate["quote"]),
            code=2,
            error="missing_tariff",
        )

    def test_overflowing_tariff_returns_input_error(self) -> None:
        tariff_path = self.root / "tariff.json"
        tariff = self.load(tariff_path)
        tariff["entries"][0]["input"] = Decimal("9e999999")
        tariff_path.write_bytes(encode(tariff))

        self.cli(
            "estimate",
            *self.quote_args,
            "--out",
            self.estimate_path,
            code=2,
            error="Invalid input value",
        )
        self.assertFalse(self.estimate_path.exists())

    def test_unencodable_claim_config_returns_input_error(self) -> None:
        estimate, _ = self.estimate()
        self.set_period()
        self.approve(estimate["quote"])
        args = self.claim_args(self.work_trial(estimate["quote"])["trial_id"])
        configs = {
            "lone surrogate": rb'{"requested_model":"\ud800"}',
            "deeply nested": b'{"value":' * 750 + b'"PRIVATE"' + b"}" * 750,
        }

        for case, config in configs.items():
            with self.subTest(case=case):
                (self.root / "candidate.json").write_bytes(config)
                self.assertEqual(
                    self.cli(
                        "claim",
                        *args,
                        "--requester",
                        "cli",
                        code=2,
                        error="Invalid input value",
                    ),
                    "",
                )
        status, _ = self.status()
        self.assertEqual(status["runs"], [])

    def test_invalid_inputs_and_occupied_outputs_are_non_destructive(self) -> None:
        bad_file = self.root / "PRIVATE.json"
        bad_file.write_text("{PRIVATE")
        self.cli(
            "estimate",
            "--history",
            bad_file,
            "--root",
            f"demo={self.root}",
            "--out",
            self.estimate_path,
            code=2,
        )
        self.cli(
            "estimate",
            "--plan",
            self.quote_args[1],
            "--out",
            self.estimate_path,
            code=2,
        )
        self.assertEqual(bad_file.read_text(), "{PRIVATE")
        self.assertFalse(self.estimate_path.exists())

        estimate, _ = self.estimate()
        self.set_period()
        for value in ("PRIVATE", "NaN", "-1"):
            with self.subTest(value=value):
                self.cli(
                    "approve",
                    *self.approve_args(estimate["quote"]),
                    "--api-usd",
                    value,
                    code=2,
                )
        self.approve(estimate["quote"])
        before = self.ledger.read_bytes()
        for body in (
            b'{"kind":"bundle","schema_version":1,"private":"PRIVATE"}',
            b"{PRIVATE",
        ):
            with self.subTest(body=body):
                self.estimate_path.write_bytes(body)
                self.cli(
                    "estimate", *self.quote_args, "--out", self.estimate_path, code=2
                )
                self.cli(
                    "status",
                    "--series",
                    "improvement",
                    "--out",
                    self.estimate_path,
                    code=2,
                )
                self.assertEqual(self.estimate_path.read_bytes(), body)
        self.assertEqual(self.ledger.read_bytes(), before)

        self.ledger.write_text("PRIVATE")
        args = self.claim_args(self.work_trial(estimate["quote"])["trial_id"])
        self.assertEqual(self.cli("claim", *args, "--requester", "cli", code=2), "")
        self.assertEqual(self.ledger.read_text(), "PRIVATE")
