import hashlib
import json
import re
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from av_eval import _history_skip_name, update_registry
from eval_baseline import approve, current
from eval_calibration import propose
from eval_contract import Invalid, digest, encode, freeze, loads
from test_av_eval_adapters import judge_records, save_jsonl
from test_av_eval_baseline import (
    APPROVED, FE_TARGET, REPLACED, comparison_bundle, registered_comparison, role_evidence,
)
from test_av_eval_budget import single_arm_documents
from test_av_eval_calibration import END, TARGET
from test_av_eval_contract import CLI, STAMP, inputs, single_arm_inputs
from test_av_eval_evidence import save, trial
from test_av_eval_experiment import KIMI, proc, telemetry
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


class HistorySkipNameTests(unittest.TestCase):
    def test_surrogate_in_relative_history_name_is_escaped(self) -> None:
        directory = PurePosixPath("/previous")
        path = directory / "café-\udcff" / "result.json"

        self.assertEqual(_history_skip_name(path, directory), r"café-\udcff/result.json")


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

    def report(self, *args: str | Path, code: int = 0, error: str | None = None) -> str:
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
        if error is not None:
            self.assertIn(error, proc.stderr)
        return proc.stdout

    def keep_series(self, series_id: str) -> dict:
        bundle = loads(self.bundle.read_bytes())
        series, = [entry for entry in bundle["series"] if entry["series_id"] == series_id]
        bundle["series"] = [series]
        self.bundle.write_bytes(encode(bundle))
        return series

    def test_examples_are_reproducible_and_agree_in_both_views(self) -> None:
        path = self.out / "result.json"
        before = path.read_bytes()
        cli = self.report("--profile", str(self.root / "profile.json"))
        self.assertEqual(before, path.read_bytes())
        result = json.loads(before)
        self.assertIs(result["synthetic"], True)
        series = {s["series_id"]: s for s in result["series"]}
        parsed = Tables()
        html = (self.out / "report.html").read_text()
        parsed.feed(html)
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
            if re.fullmatch(r"#s-\d+", url):
                self.assertIn(f'id="{url[1:]}"', html)
                continue
            link = urlsplit(url)
            self.assertIn(link.scheme, ("file", ""))
            self.assertTrue((self.out / unquote(link.path)).is_file())
        for ref in result["evidence"].values():
            if ref["verified"]:
                self.assertEqual(
                    hashlib.sha256((self.root / ref["path"]).read_bytes()).hexdigest(),
                    ref["sha256"],
                )

    def test_report_uses_and_protects_the_registry_and_displays_approval(self) -> None:
        self.out = self.root / "registry-report"
        registry, catalog, profile, plan = registered_comparison()
        frozen = freeze(catalog, profile, plan, STAMP)
        self.bundle.write_bytes(encode(comparison_bundle(self.root, frozen)))
        path = self.root / "baselines.json"
        path.write_bytes(encode(registry))
        self.report("--root", f"r={self.root}", "--baselines", path)

        result = loads((self.out / "result.json").read_bytes())
        row, = result["series"]
        self.assertEqual(row["verdict"], "PASS")
        baseline = row["baseline"]
        self.assertEqual(baseline["approved_at"], APPROVED)
        label = f"baza {baseline['baseline_id']} zatwierdzona 2026-01-07"
        summary = (self.out / "summary.txt").read_text()
        quality = summary.split("Czy jest lepiej niż w bazie OMP?\n", 1)[1].split("\n\n", 1)[0]
        self.assertIn(f"{label} →", quality)
        page = (self.out / "report.html").read_text()
        header = page.split("<h2>Czy jest lepiej niż w bazie OMP?</h2>", 1)[1].split("</article>", 1)[0]
        self.assertIn(f"{label} →", header)

        self.out = self.root / "protected"
        self.out.mkdir()
        protected = self.out / "result.json"
        protected.write_bytes(path.read_bytes())
        self.report("--root", f"r={self.root}", "--baselines", protected, code=2, error="protected_input")
        self.assertEqual(protected.read_bytes(), path.read_bytes())
        self.out = self.root / "invalid"
        for body in (b"{}", b"{broken"):
            with self.subTest(body=body):
                path.write_bytes(body)
                self.report("--root", f"r={self.root}", "--baselines", path, code=2)
                self.assertFalse(self.out.exists())
        self.report("--root", f"r={self.root}", "--baselines", self.root / "absent", code=2)
        self.assertFalse(self.out.exists())

    def test_missing_profile_and_non_destructive_error(self) -> None:
        self.out = self.root / "report-no-profile"
        self.report("--profile", self.root / "absent")
        data = json.loads((self.out / "result.json").read_bytes())
        self.assertTrue(all(s["verdict"] == "INCOMPLETE" for s in data["series"]))
        self.bundle.write_text("{PRIVATE")
        self.report(code=2)
        self.assertEqual(self.bundle.read_text(), "{PRIVATE")

    def test_report_with_malformed_series_end_time_has_no_data(self) -> None:
        self.keep_series("improvement")
        bundle = loads(self.bundle.read_bytes())
        for label, ended_at in (("number", 1767571200), ("string", "not-a-date")):
            with self.subTest(ended_at=ended_at):
                bundle["series"][0]["ended_at"] = ended_at
                self.bundle.write_bytes(encode(bundle))
                self.out = self.root / f"report-bad-date-{label}"
                self.report("--profile", self.root / "profile.json")
                summary = (self.out / "summary.txt").read_text()
                page = (self.out / "report.html").read_text()
                self.assertIn("Czy jest OK?\nBrak danych", summary)
                self.assertIn('<h2>Czy jest OK?</h2><p class="answer">Brak danych', page)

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
                        {"series_id": "<script>&\u202e", "sources": [source]},
                        {
                            "series_id": "missing",
                            "sources": [dict(source, path="no-file")],
                        },
                    ],
                }
            )
        )
        self.out = self.root / "report-archive"
        cli = self.report()
        html = (self.out / "report.html").read_text()
        data = (self.out / "result.json").read_text()
        cli_card = cli.split("Co dalej?\n", 1)[1].split("\n\n", 1)[0]
        html_card = html.split("<h2>Co dalej?</h2>", 1)[1].split("</article>", 1)[0]
        self.assertEqual(cli_card.count("Seria <script>&"), 1)
        self.assertEqual(html_card.count("Seria &lt;script&gt;&amp;"), 1)
        self.assertIn("&lt;script&gt;&amp;", html)
        self.assertNotIn("<script>", html)
        self.assertNotIn("\u202e", cli + html)
        self.assertNotIn("PRIVATE", cli + html + data)
        self.assertIn("qa.wall_s", cli)
        self.assertIn("evidence_missing", html)
        self.assertNotIn("no-file", html)
        self.assertEqual(len(json.loads(data)["series"]), 2)

    def test_archive_work_cost_is_visible_in_summary_and_details(self) -> None:
        (self.root / "archive.csv").write_text(
            "task,arm,rep,attempt,valid,cost_total_usd,wall_min\n"
            "fixture,old-model,1,1,True,4.5,1.5\n"
        )
        self.bundle.write_bytes(encode({
            "kind": "bundle", "schema_version": 1,
            "series": [{
                "series_id": "archive",
                "sources": [{
                    "adapter": "slow_bench", "consent": "local_only",
                    "root": "demo", "path": "archive.csv",
                }],
            }],
        }))
        self.out = self.root / "report-archived-cost"
        self.report()
        summary = (self.out / "summary.txt").read_text()
        self.assertIn("Pomiary jednej wersji\nKoszt za przegląd PR-a: old-model: 4,50 USD", summary)
        page = (self.out / "report.html").read_text()
        work = page.split("<summary>Koszt i czas pracy</summary>", 1)[1].split("</details>", 1)[0]
        self.assertIn('<th scope="col">old-model</th>', work)
        self.assertIn("<td>4,50 USD</td>", work)

    def test_invalid_proof_is_not_clickable(self) -> None:
        self.out = self.root / "report-invalid-proof"
        (self.root / "improvement/baseline-1.out.json").write_text("PRIVATE")
        self.report("--profile", str(self.root / "profile.json"))
        tables = Tables()
        tables.feed((self.out / "report.html").read_text())
        self.assertFalse(
            any("improvement/baseline-1.out.json" in url for url in tables.links)
        )
        self.assertTrue(any("evidence_mismatch" in row for row in tables.rows))

    def scope(self, series_ids: list[str], sha: str) -> Path:
        path = self.root / "scope.json"
        path.write_bytes(encode({
            "kind": "scope",
            "schema_version": 1,
            "package": None,
            "started_at": None,
            "reported_at": None,
            "pull_requests": [{
                "number": 62,
                "title": "<script>&\u202e",
                "candidate_sha": sha,
                "series": series_ids,
            }],
            "requirements": [],
        }))
        return path

    def test_package_next_step_shows_failed_wait_rule_values(self) -> None:
        catalog, profile, plan = inputs()
        profile["metric_profiles"]["quality"]["metrics"]["wait_s"] = {
            "category": "time", "direction": "lower", "unit": "s", "aggregation": "distribution",
        }
        plan["rules"].append(dict(
            plan["rules"][0], metric="wait_s", direction="lower", unit="s", max_regression=60,
        ))
        plan["cases"][0]["repetition_ids"] = ["1", "2"]
        series = []
        for sid, candidate_visible in (("pr-61", "00:10:01"), ("pr-62", "00:25:01")):
            lock = freeze(catalog, profile, dict(plan, series_id=sid), STAMP)
            sources = []
            for arm, visible in (("baseline", "00:10:01"), ("candidate", candidate_visible)):
                for rep in ("1", "2"):
                    name = f"{sid}-{arm}-{rep}"
                    record = trial(self.root, lock, arm, rep=rep, name=name)
                    record["visible_at"] = f"2026-01-01T{visible}Z"
                    sources.append(dict(save(self.root, name, record), adapter="native", consent="public"))
            series.append({
                "series_id": sid, "candidate_sha": lock["candidate_sha"],
                "git_base_sha": lock["git_base_sha"], "frozen_plan": save(self.root, sid, lock),
                "started_at": STAMP, "ended_at": "2026-01-01T00:26:00Z", "sources": sources,
            })
        self.bundle.write_bytes(encode({"kind": "bundle", "schema_version": 1, "series": series, "synthetic": True}))
        profile_path = self.root / "package-profile.json"
        profile_path.write_bytes(encode(profile))
        scope = self.scope(["pr-62"], plan["candidate_sha"])
        scope_doc = loads(scope.read_bytes())
        scope_doc["package"] = {"name": "review", "version": "2"}
        scope_doc["pull_requests"].insert(0, {
            "number": 61, "title": "Passing prompt", "candidate_sha": plan["candidate_sha"],
            "series": ["pr-61"],
        })
        scope.write_bytes(encode(scope_doc))

        self.out = self.root / "report-package-time-regression"
        self.report("--profile", profile_path, "--scope", scope, "--root", f"r={self.root}")
        summary = (self.out / "summary.txt").read_text()
        page = (self.out / "report.html").read_text()
        reason = (
            "Niespełniona reguła wait_s: 10 min 0 s → 25 min 0 s (+15 min 0 s); "
            "dozwolone pogorszenie: 1 min 0 s"
        )
        self.assertIn(reason, summary.split("Co dalej?\n", 1)[1].split("\n\n", 1)[0])
        self.assertIn(reason, page.split("<h2>Co dalej?</h2>", 1)[1].split("</article>", 1)[0])

    def test_stale_sha_preserves_failure_but_disables_passing_comparison(self) -> None:
        original = self.bundle.read_bytes()
        for series_id, status, quality, efficiency, measurements in (
            (
                "cheaper-regression", "Do poprawy", "Gorzej", "Taniej (bez progu)",
                "4,00 USD → 2,00 USD (−2,00 USD, −50%)",
            ),
            (
                "zero-baseline", "Brak danych", "Nie da się porównać",
                "Kosztu nie porównujemy; czasu nie porównujemy", "0,00 USD → 1,00 USD",
            ),
        ):
            with self.subTest(series=series_id):
                self.bundle.write_bytes(original)
                self.keep_series(series_id)
                scope = self.scope([series_id], "0" * 40)
                self.out = self.root / f"report-stale-{series_id}"
                self.report("--profile", self.root / "profile.json", "--scope", scope)
                summary = (self.out / "summary.txt").read_text()
                self.assertIn(f"Czy jest OK?\n{status}", summary)
                self.assertIn(f"Czy jest lepiej niż w bazie OMP?\n{quality}", summary)
                cost_card = summary.split("ta praca?\n", 1)[1].split("\n\n", 1)[0]
                self.assertTrue(cost_card.startswith(efficiency))
                self.assertIn(f"Koszt za przegląd PR-a: {measurements}\n", cost_card)
                self.assertIn("inne SHA niż wskazane w zakresie", summary.split("Co dalej?\n", 1)[1])
                tables = Tables()
                tables.feed((self.out / "report.html").read_text())
                row, = [row for row in tables.rows if row and row[0].startswith("PR #62:")]
                self.assertTrue(row[2].startswith(status))
                self.assertEqual(row[3], quality)
                self.assertTrue(row[4].startswith(efficiency))
                self.assertIn(measurements, row[5])
                self.assertIn("inne SHA niż wskazane w zakresie", row[5])

    def test_missing_pr_series_does_not_borrow_another_prs_measurements(self) -> None:
        series = self.keep_series("improvement")
        scope = self.scope(["improvement"], series["candidate_sha"])
        doc = loads(scope.read_bytes())
        doc["pull_requests"].append({
            "number": 63, "title": "Missing", "candidate_sha": series["candidate_sha"],
            "series": ["not-run"],
        })
        scope.write_bytes(encode(doc))
        self.out = self.root / "report-missing-one-pr"
        self.report("--profile", self.root / "profile.json", "--scope", scope)
        summary = (self.out / "summary.txt").read_text()
        self.assertIn("Czy jest lepiej niż w bazie OMP?\nNie da się porównać\nPR #63:", summary)
        self.assertIn(
            "Ile kosztuje i jak długo trwa ta praca?\nBrak pomiaru kosztu; brak pomiaru czasu\n\n",
            summary,
        )
        self.assertIn("Uruchom próbę OMP dla tego PR-a.\nPR #63:", summary)

    def test_report_outputs_are_immutable_and_checksummed(self) -> None:
        names = ("result.json", "report.html", "summary.txt", "report.sha256")
        before = {name: (self.out / name).read_bytes() for name in names}
        manifest = {
            name: sha
            for line in before["report.sha256"].decode().splitlines()
            for sha, name in (line.split("  ", 1),)
        }
        self.assertEqual(manifest, {
            name: hashlib.sha256(before[name]).hexdigest() for name in names[:-1]
        })
        profile = self.root / "profile.json"
        cli = self.report("--profile", profile)
        self.assertTrue(cli.startswith(before["summary.txt"].decode() + "\n"))
        (self.out / "summary.txt").unlink()
        series, *_ = json.loads(before["result.json"])["series"]
        scope = self.scope([series["series_id"]], series["plan"]["candidate_sha"])
        self.report("--profile", profile, "--scope", scope, code=2, error="occupied_output")
        self.assertFalse((self.out / "summary.txt").exists())
        self.report("--profile", profile)
        self.report("--profile", profile, "--scope", scope, code=2, error="occupied_output")
        self.assertEqual(before, {name: (self.out / name).read_bytes() for name in names})

        self.out = self.root / "report-with-scope"
        self.report("--profile", profile, "--scope", scope)
        page = (self.out / "report.html").read_text()
        self.assertIn("&lt;script&gt;&amp;", page)
        for token in ("\u202e", "<script", "http:", "https:", "src=", "@import"):
            self.assertNotIn(token, page)
        identifier = r"AVR-[0-9a-f]{12}"
        self.assertNotEqual(
            re.findall(identifier, page), re.findall(identifier, before["report.html"].decode())
        )
        self.assertRegex(page, identifier)

    def test_changed_result_in_history_directory_is_occupied_output(self) -> None:
        names = ("result.json", "report.html", "summary.txt", "report.sha256")
        before = {name: (self.out / name).read_bytes() for name in names}
        self.keep_series("improvement")
        self.report("--profile", self.root / "profile.json", "--history", self.root,
                    code=2, error="occupied_output")
        self.assertEqual(before, {name: (self.out / name).read_bytes() for name in names})

    def test_history_skips_invalid_entries_and_excludes_current_result(self) -> None:
        no_history_id = (self.out / "summary.txt").read_text().splitlines()[1].split()[0]
        history_dir = self.root / "previous"
        for label, content in (
            ("broken", b"{"),
            ("bad-header", b'{"kind":"plan","schema_version":1}'),
            ("bad-body", b'{"kind":"result","schema_version":1,"series":[{}]}'),
            ("current", (self.out / "result.json").read_bytes()),
        ):
            path = history_dir / label / "result.json"
            path.parent.mkdir(parents=True)
            path.write_bytes(content)
        unreadable = history_dir / "unreadable" / "result.json"
        unreadable.mkdir(parents=True)
        self.out = self.root / "report-history"
        options = ("--profile", self.root / "profile.json", "--history", history_dir)
        self.report(*options)
        page = (self.out / "report.html").read_text()
        self.assertIn("Pominięte pliki historii", page)
        for label in ("broken", "bad-header", "bad-body", "unreadable"):
            self.assertIn(f"{label}/result.json", page)
        self.assertNotIn("current/result.json", page)
        self.assertNotIn(str(history_dir), page)
        with_history_id = (self.out / "summary.txt").read_text().splitlines()[1].split()[0]
        self.assertNotEqual(no_history_id, with_history_id)

        (history_dir / "broken" / "result.json").write_bytes(b"{{")
        self.out = self.root / "report-changed-history"
        self.report(*options)
        changed_id = (self.out / "summary.txt").read_text().splitlines()[1].split()[0]
        self.assertNotEqual(with_history_id, changed_id)

        unreadable.parent.rename(history_dir / "renamed")
        self.out = self.root / "report-renamed-history"
        self.report(*options)
        renamed_id = (self.out / "summary.txt").read_text().splitlines()[1].split()[0]
        self.assertNotEqual(changed_id, renamed_id)

    def test_history_skips_invalid_measurements(self) -> None:
        body = (self.out / "result.json").read_bytes()
        self.keep_series("improvement")
        for label, arm, changes, missing in (
            ("missing-denominator", "baseline", {}, "denominator"),
            ("invalid-numerator", "candidate", {"numerator": "x"}, None),
            ("partial-without-sample", "candidate",
             {"state": "partial", "reason": "missing_observation"}, "n"),
            ("partial-without-total", "candidate",
             {"state": "partial", "reason": "missing_observation"}, "expected"),
        ):
            with self.subTest(label=label):
                doc = loads(body)
                prior, = [entry for entry in doc["series"] if entry["series_id"] == "improvement"]
                doc["series"] = [prior]
                success_rate, = [row for row in prior["metrics"] if row["metric"] == "success_rate"]
                measure = success_rate[arm]
                measure.update(changes)
                if missing:
                    del measure[missing]
                history_dir = self.root / f"previous-{label}"
                path = history_dir / label / "result.json"
                path.parent.mkdir(parents=True)
                path.write_bytes(encode(doc))

                self.out = self.root / f"report-{label}"
                self.report("--profile", self.root / "profile.json", "--history", history_dir)
                summary = (self.out / "summary.txt").read_text()
                page = (self.out / "report.html").read_text()
                self.assertIn(f"Pominięte pliki historii:\n{label}/result.json", summary)
                self.assertIn(f"<h2>Pominięte pliki historii</h2><ul><li>{label}/result.json", page)

    def test_history_skips_values_that_cannot_be_rendered(self) -> None:
        body = (self.out / "result.json").read_bytes()
        self.keep_series("improvement")
        history_dir = self.root / "previous"
        for label, amount in (
            ("lone-surrogate", None),
            ("oversized-amount", Decimal("1E+30")),
            ("undersized-amount", Decimal("1E-30")),
        ):
            with self.subTest(label=label):
                doc = loads(body)
                prior, = [entry for entry in doc["series"] if entry["series_id"] == "improvement"]
                doc["series"] = [prior]
                if amount is None:
                    prior["series_id"] = label
                    content = encode(doc).replace(encode(label), br'"\ud800"')
                else:
                    for attempt in prior["execution"]["attempts"]:
                        if attempt["arm"] == "baseline":
                            attempt["charges"][0]["amount"] = amount
                    content = encode(doc)
                path = history_dir / label / "result.json"
                path.parent.mkdir(parents=True)
                path.write_bytes(content)

                self.out = self.root / f"report-{label}"
                self.report("--profile", self.root / "profile.json", "--history", history_dir)
                diagnostic = f"{label}/result.json (invalid_value)"
                self.assertIn(diagnostic, (self.out / "summary.txt").read_text().splitlines())
                self.assertIn(f"<li>{diagnostic}</li>", (self.out / "report.html").read_text())

    def test_history_keeps_one_row_for_identical_results(self) -> None:
        doc = loads((self.out / "result.json").read_bytes())
        earlier, = [entry for entry in doc["series"] if entry["series_id"] == "improvement"]
        earlier["execution"]["ended_at"] = "2026-01-01T01:00:00Z"
        doc["series"] = [earlier]
        history_dir = self.root / "previous"
        for label in ("first", "copy"):
            path = history_dir / label / "result.json"
            path.parent.mkdir(parents=True)
            path.write_bytes(encode(doc))
        self.out = self.root / "report-one-past-result"
        self.keep_series("improvement")
        self.report("--profile", self.root / "profile.json", "--history", history_dir)
        page = (self.out / "report.html").read_text()
        history = page.split("<summary>Historia</summary>", 1)[1].split("</details>", 1)[0]
        self.assertEqual(history.count("<td>2026-01-01T01:00:00Z</td>"), 1)
        self.assertIn("<td>2026-01-02T00:00:10Z</td>", history)

    def test_malformed_explicit_estimate_is_rejected(self) -> None:
        self.out = self.root / "report-invalid-estimate"
        estimate = self.root / "estimate.json"
        estimate.write_bytes(encode({
            "kind": "estimate", "schema_version": 1, "quote": {"series_id": "improvement"},
            "coverage": {}, "forecast": {},
        }))
        self.report("--estimate", estimate, code=2, error="missing_field")
        self.assertFalse(self.out.exists())

    def test_only_claude_control_and_missing_scoped_series(self) -> None:
        catalog, profile, plan = inputs()
        catalog["cases"][0]["expected"] = "Text from expected must stay in the source JSON"
        profile["baseline"]["edition"] = plan["candidate"]["edition"] = "claude"
        plan["purpose"] = "claude_control"
        plan["rules"][0]["source"]["edition"] = "claude"
        plan["cases"][0]["repetition_ids"] = ["1", "2"]
        lock = freeze(catalog, profile, plan, STAMP)
        sources = []
        for arm in ("baseline", "candidate"):
            for rep in ("1", "2"):
                name = f"control-{arm}-{rep}"
                record = trial(self.root, lock, arm, rep=rep, name=name)
                sources.append(dict(
                    adapter="native", consent="public",
                    **save(self.root, name, record),
                ))
        self.bundle.write_bytes(encode({
            "kind": "bundle", "schema_version": 1,
            "series": [{
                **{key: plan[key] for key in ("series_id", "candidate_sha", "git_base_sha")},
                "frozen_plan": save(self.root, "control-plan", lock),
                "started_at": STAMP, "ended_at": "2026-01-01T00:00:10Z", "sources": sources,
            }],
        }))
        control_profile = self.root / "claude.json"
        control_profile.write_bytes(encode(profile))
        scope = self.scope(["absent-series"], plan["candidate_sha"])
        for name, options, action in (
            ("claude-only", [], "Uruchom serię OMP."),
            ("missing-pr-series", ["--scope", scope], "Uruchom próbę OMP dla tego PR-a."),
        ):
            with self.subTest(name=name):
                self.out = self.root / name
                cli = self.report(
                    "--control-profile", control_profile, "--root", f"r={self.root}", *options
                )
                page = (self.out / "report.html").read_text()
                summary = (self.out / "summary.txt").read_text()
                result, = loads((self.out / "result.json").read_bytes())["series"]
                self.assertEqual(result["verdict"], "PASS")
                for text in (summary, page):
                    for answer in (
                        "Brak danych", "Nie da się porównać",
                        "Brak pomiaru kosztu; brak pomiaru czasu", action,
                    ):
                        self.assertIn(answer, text)
                self.assertIn("Zgodność z Claude Code", page)
                self.assertNotIn("Pomiary jednej wersji", summary)
                if options:
                    self.assertIn("Brak wskazanej serii OMP.", summary)
                self.assertNotIn(catalog["cases"][0]["expected"], page + summary + cli)

        self.out = self.root / "missing-control-profile"
        self.report("--root", f"r={self.root}")
        page = (self.out / "report.html").read_text()
        controls = page.split("<h2>Zgodność z Claude Code</h2>", 1)[1].split("</section>", 1)[0]
        self.assertIn("Brak pasującego, zatwierdzonego profilu Claude Code (missing_baseline)", controls)
        self.assertNotIn("zatwierdzonej bazy OMP", controls)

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


class ExperimentCliTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "offline demo"
        subprocess.run(
            [sys.executable, CLI.with_name("av_eval_examples.py"), "--out", self.root],
            check=True,
            capture_output=True,
        )

    def cli(self, *args: str | Path, code: int = 0, error: str | None = None) -> str:
        proc = subprocess.run(
            [sys.executable, CLI, *args], capture_output=True, text=True, check=False
        )
        self.assertEqual(proc.returncode, code, proc.stderr)
        if error is not None:
            self.assertIn(error, proc.stderr)
        return proc.stdout

    def load(self, name: str) -> dict:
        return loads((self.root / name).read_bytes())

    def test_check_reports_roles_producers_and_routes(self) -> None:
        output = self.cli(
            "experiment", "check", "--profile", self.root / "experiment.json",
            "--unattended",
        )
        checked = loads(output)
        self.assertEqual(checked["roles"]["default"]["producer"], "anthropic")
        self.assertEqual(checked["roles"]["executor"]["producer"], "openai")
        self.assertEqual(checked["routes"]["codex"]["hosts"], ["chatgpt.com"])

    def test_check_rejects_unsafe_experiment_profiles(self) -> None:
        baseline = self.load("experiment.json")
        for field, value, error in (
            ("model", "unknown", "unknown_model"),
            ("route", "codex", "provider_mismatch"),
        ):
            with self.subTest(field=field):
                path = self.root / f"bad-{field}.json"
                roles = baseline["roles"] | {"default": baseline["roles"]["default"] | {field: value}}
                path.write_bytes(encode(baseline | {"roles": roles}))
                self.cli("experiment", "check", "--profile", path, code=2, error=error)

        baseline["routes"]["claude"]["hosts"] = ["foreign.example"]
        path = self.root / "bad-host.json"
        path.write_bytes(encode(baseline))
        for filename, flags, error in (
            (path.name, (), "host_not_allowed"),
            ("experiment-sol-astra.json", (), "same_producer"),
            ("experiment-kimi-no-consent.json", ("--unattended",), "automation_not_permitted"),
        ):
            with self.subTest(filename=filename):
                self.cli(
                    "experiment", "check", "--profile", self.root / filename, *flags,
                    code=2, error=error,
                )

        self.cli("experiment", "check", "--profile", self.root / "experiment-kimi-no-consent.json")

    def test_compare_identifies_the_changed_role(self) -> None:
        base = self.root / "experiment.json"
        command = ("experiment", "compare", "--base", base, "--candidate")
        changed = loads(self.cli(*command, self.root / "experiment-candidate.json"))
        self.assertEqual((changed["group"], changed["name"]), ("roles", "plan"))
        self.assertIn("roles.plan.model", {change["path"] for change in changed["changes"]})
        self.cli(*command, base, code=2, error="no_change")

    def test_audit_writes_replayable_evidence_and_distinguishes_invalid_input(self) -> None:
        plan = self.root / "calibration/lock.json"
        uses = self.load("calibration/lock.json")["experiments"]["candidate"]["uses"]
        telemetry_path = self.root / "experiment-telemetry.json"
        raw = self.load(telemetry_path.name)
        command = (
            "experiment", "audit", "--plan", plan, "--run-id", "granted-run",
            "--attempt-id", "attempt-7",
        )
        original, child = raw["responses"]
        substituted = child | {"model": "openai-codex/gpt-6.3-astra"}
        for name, responses, code, error in (
            ("clean", [original, child], 0, None),
            ("substituted", [original, substituted], 3, "model_mismatch"),
            ("missing", [original], 3, "missing_response"),
            ("malformed", [original, {"request_id": 17}], 2, "invalid_field"),
        ):
            with self.subTest(name=name):
                input_path = self.root / f"{name}.telemetry"
                evidence = raw | {"responses": responses}
                input_path.write_bytes(encode(evidence))
                out = self.root / f"{name}.audit"
                self.cli(
                    *command, "--arm", "candidate", "--telemetry", input_path, "--out", out,
                    code=code, error=error if code == 2 else None,
                )
                if code == 2:
                    self.assertFalse(out.exists())
                    continue
                recorded = self.load(out.name)
                self.assertEqual((recorded["kind"], recorded["run_id"], recorded["attempt_id"]),
                                 ("experiment_audit", "granted-run", "attempt-7"))
                self.assertEqual(recorded["uses"], uses)
                self.assertEqual(recorded["experiment_sha256"], digest(self.load("experiment.json")))
                self.assertEqual({key: recorded[key] for key in evidence}, evidence)
                self.assertEqual(recorded["quality"], "accepted" if code == 0 else "disqualified")
                if error is not None:
                    self.assertIn(error, {entry["code"] for entry in recorded["deviations"]})

        out = self.root / "wrong-arm.audit"
        self.cli(
            *command, "--arm", "baseline", "--telemetry", telemetry_path, "--out", out,
            code=2, error="missing_experiment",
        )
        self.assertFalse(out.exists())

    def test_audit_refuses_to_replace_another_runs_evidence(self) -> None:
        out = self.root / "run.audit"
        command = (
            "experiment", "audit", "--plan", self.root / "calibration/lock.json",
            "--arm", "candidate", "--telemetry", self.root / "experiment-telemetry.json",
            "--out", out,
        )
        self.cli(*command, "--run-id", "r1", "--attempt-id", "a1")
        original = out.read_bytes()

        self.cli(*command, "--run-id", "r2", "--attempt-id", "a2", code=2)
        self.assertEqual(out.read_bytes(), original)

    def test_audit_uses_the_independent_judging_policy(self) -> None:
        catalog, metrics, plan, _, _ = single_arm_documents("trial")
        judging = plan["experiments"]["judging"]
        frozen = self.root / "judging.lock"
        frozen.write_bytes(encode(freeze(catalog, metrics, plan, STAMP)))
        raw = self.root / "judge.telemetry"
        raw.write_bytes(encode(telemetry(judging["profile"], proc(agent="judge"))))
        out = self.root / "judge.audit"
        self.cli(
            "experiment", "audit", "--plan", frozen, "--arm", "judging",
            "--run-id", "judge-run", "--attempt-id", "judgment-7",
            "--telemetry", raw, "--out", out,
        )
        recorded = self.load(out.name)
        self.assertEqual(recorded["uses"], ["judge"])
        self.assertEqual(recorded["experiment_sha256"], digest(judging["profile"]))
        self.assertEqual(recorded["quality"], "accepted")

    def test_freeze_validates_experiment_before_writing(self) -> None:
        plan = self.root / "calibration-plan.json"
        out = self.root / "lock.json"
        command = (
            "freeze", "--catalog", self.root / "calibration-catalog.json",
            "--profile", self.root / "calibration-profile.json", "--out", out,
        )
        invalid = self.load(plan.name)
        invalid["experiments"]["candidate"]["profile"] = self.load("experiment-kimi-no-consent.json")
        invalid_path = self.root / "no-consent-plan.json"
        invalid_path.write_bytes(encode(invalid))
        self.cli(*command, "--plan", invalid_path, code=2, error="automation_not_permitted")
        self.assertFalse(out.exists())
        self.cli(*command, "--plan", plan)
        self.assertEqual(self.load(out.name)["purpose"], "single_arm")

    def test_freeze_requires_experiments_for_restricted_claude_single_arm(self) -> None:
        catalog, profile, plan = single_arm_inputs("claude")
        catalog["cases"][0]["consent"] = "local_only"
        plan["candidate"]["roles"][0]["requested_model"] = KIMI
        catalog_path = self.root / "claude-catalog.json"
        profile_path = self.root / "claude-profile.json"
        plan_path = self.root / "claude-plan.json"
        out = self.root / "claude.lock"
        for path, doc in ((catalog_path, catalog), (profile_path, profile), (plan_path, plan)):
            path.write_bytes(encode(doc))

        self.cli(
            "freeze", "--catalog", catalog_path, "--profile", profile_path,
            "--plan", plan_path, "--out", out, code=2, error="missing_experiment",
        )
        self.assertFalse(out.exists())

    def test_calibrate_writes_an_unapproved_candidate_and_never_replaces_files(self) -> None:
        out = self.root / "baseline-candidate.json"
        command = (
            "calibrate", "--bundle", self.root / "calibration-bundle.json",
            "--root", f"demo={self.root}", "--out",
        )
        self.cli(*command, out)
        candidate = self.load(out.name)
        self.assertEqual((candidate["kind"], candidate["approved"], candidate["release"]),
                         ("baseline_candidate", False, "not_applicable"))
        self.assertEqual(candidate["coverage"], {"expected": 2, "completed": 2, "missing_required": []})
        self.assertEqual(candidate["metrics"]["success_rate"]["value"], Decimal("0.5"))
        self.assertEqual(candidate["experiment"]["profile"], self.load("experiment.json"))
        original = out.read_bytes()
        occupied = self.root / "occupied.json"
        occupied.write_bytes(b"keep this")
        link = self.root / "dangling.json"
        target = self.root / "absent.json"
        link.symlink_to(target)
        for path in (out, occupied, link):
            with self.subTest(path=path):
                self.cli(*command, path, code=2)
        self.assertEqual(out.read_bytes(), original)
        self.assertEqual(occupied.read_bytes(), b"keep this")
        self.assertEqual(link.readlink(), target)
        self.assertFalse(target.exists())


class BaselineCliTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.registry = self.root / "registry.json"

    def cli(self, *args: str | Path, code: int = 0, error: str | None = None) -> str:
        proc = subprocess.run(
            [sys.executable, CLI, "baseline", *args], capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, code, proc.stderr)
        if error is not None:
            self.assertIn(error, proc.stderr)
        return proc.stdout

    def files(
        self, name: str, evidence: tuple[dict, dict, list[dict], dict, dict],
    ) -> list[str | Path]:
        decision, frozen, calibrations, holdout, broken = evidence
        documents = [("policy", decision), ("gates", frozen)]
        documents.extend(("calibration", calibration) for calibration in calibrations)
        documents.extend((("holdout", holdout), ("broken", broken)))
        args: list[str | Path] = []
        for i, (flag, doc) in enumerate(documents):
            path = self.root / f"{name}-{i}-{flag}.json"
            path.write_bytes(encode(doc))
            args.extend(("--" + flag, path))
        return args

    def approval_args(self, name: str, target: str) -> list[str | Path]:
        evidence = role_evidence(target=target)
        path = self.root / f"{name}-proposal.json"
        path.write_bytes(encode(propose(*evidence)))
        return [
            "approve", *self.files(name, evidence), "--proposal", path,
            "--registry", self.registry, "--approval-ref", name,
        ]

    def test_gates_and_propose_write_results_without_replacing_files(self) -> None:
        for name, evidence, status, code in (
            ("ready", role_evidence(), "ready", 0),
            ("short", role_evidence(repetitions=12), "insufficient_data", 3),
            ("undetected", role_evidence(broken_fails=False), "not_confirmed", 3),
        ):
            with self.subTest(status=status):
                args = self.files(name, evidence)
                proposal_path = self.root / f"{name}-proposal.json"
                self.cli("propose", *args, "--out", proposal_path, code=code)
                original = proposal_path.read_bytes()
                self.assertEqual(loads(original)["status"], status)
                self.cli("propose", *args, "--out", proposal_path, code=2)
                self.assertEqual(proposal_path.read_bytes(), original)
                if name == "undetected":
                    continue
                gates_path = self.root / f"{name}-gates.json"
                policy_and_calibration = args[:2] + args[4:6]
                self.cli("gates", *policy_and_calibration, "--out", gates_path, code=code)
                original = gates_path.read_bytes()
                self.assertEqual(loads(original)["status"], status)
                self.cli("gates", *policy_and_calibration, "--out", gates_path, code=2)
                self.assertEqual(gates_path.read_bytes(), original)
        invalid_path = self.root / "invalid.json"
        invalid_path.write_bytes(b"not JSON")
        absent = self.root / "not written.json"
        self.cli("gates", "--policy", invalid_path, "--calibration", invalid_path,
                 "--out", absent, code=2, error="invalid_json")
        self.assertFalse(absent.exists())

    def test_unapproved_proposal_does_not_replace_the_current_baseline(self) -> None:
        self.cli(*self.approval_args("initial", TARGET))
        first = loads(self.cli("show", "--registry", self.registry))["current"][0]["baseline_id"]

        evidence = role_evidence(grader_version="2")
        proposal_path = self.root / "new.json"
        args = self.files("new", evidence)
        self.cli("propose", *args, "--out", proposal_path)
        profile = self.root / "profile.json"
        shown = loads(self.cli("show", "--registry", self.registry, "--target", TARGET,
                               "--variant", "manual", "--out", profile))
        self.assertEqual([entry["baseline_id"] for entry in shown["current"]], [first])
        self.assertEqual(loads(profile.read_bytes())["quality_baseline_id"], first)
        self.cli("show", "--registry", self.registry, "--out", profile, code=2)

        self.cli("approve", *args, "--proposal", proposal_path, "--registry", self.registry,
                 "--approval-ref", "reviewed")
        self.cli("switch", "--registry", self.registry, "--target", TARGET, "--variant", "manual",
                 "--to", first, "--approval-ref", "rollback", "--reason", "use known baseline")
        shown = loads(self.cli("show", "--registry", self.registry))
        self.assertEqual([entry["baseline_id"] for entry in shown["current"]], [first])
        self.assertEqual(shown["history"][0]["proposal"]["arm"]["grader_version"], "2")
        self.cli("switch", "--registry", self.registry, "--target", TARGET, "--variant", "manual",
                 "--withdraw", "--approval-ref", "pause", "--reason", "no active trial")
        shown = loads(self.cli("show", "--registry", self.registry))
        self.assertEqual(shown["current"], [])
        self.assertEqual([entry["approved_at"] for entry in shown["history"]],
                         [event["at"] for event in shown["events"][:2]])

    def test_approval_recomputes_status_and_evidence_bindings(self) -> None:
        not_confirmed = role_evidence(broken_fails=False)
        correct = propose(*not_confirmed)
        ready = role_evidence()
        verified = propose(*ready)
        calibration = ready[2][0]
        relabeled_agent = dict(
            calibration, metric_profile_id=FE_TARGET,
            execution=dict(calibration["execution"], agent="qa:fe-tester"),
        )
        relabeled_mode = dict(calibration, execution=dict(calibration["execution"], mode="automated"))
        proposal_path = self.root / "proposal.json"
        changed_inputs = (
            ("not-ready", not_confirmed, correct, "proposal_not_ready"),
            ("forged", not_confirmed, dict(correct, status="ready"), "proposal_mismatch"),
            ("backdated", (ready[0], dict(ready[1], computed_at="2026-01-02T00:00:00Z"), *ready[2:]),
             verified, "gates_before_calibration_end"),
            ("replaced-gates", (ready[0], dict(ready[1], computed_at=END), *ready[2:]),
             verified, "gates_mismatch"),
            ("relabeled-agent", (dict(ready[0], target=FE_TARGET), ready[1], [relabeled_agent], *ready[3:]),
             verified, "execution_mismatch"),
            ("relabeled-mode", (dict(ready[0], variant="automated"), ready[1], [relabeled_mode], *ready[3:]),
             verified, "execution_mismatch"),
            ("changed-stop", (*ready[:4],
                             dict(ready[4], stop=dict(ready[4]["stop"], max_attempts_per_repetition=3))),
             verified, "second_variable"),
        )
        for name, evidence, supplied, error in changed_inputs:
            with self.subTest(name=name):
                proposal_path.write_bytes(encode(supplied))
                self.cli("approve", *self.files(name, evidence), "--proposal", proposal_path,
                         "--registry", self.registry, "--approval-ref", "ticket",
                         code=2, error=error)
                self.assertFalse(self.registry.exists())

    def test_concurrent_processes_approve_two_roles_without_losing_an_event(self) -> None:
        commands = ([sys.executable, CLI, "baseline", *self.approval_args(name, target)]
                    for name, target in (("be", TARGET), ("fe", FE_TARGET)))
        with (
            subprocess.Popen(next(commands), stdout=subprocess.PIPE, stderr=subprocess.PIPE) as be,
            subprocess.Popen(next(commands), stdout=subprocess.PIPE, stderr=subprocess.PIPE) as fe,
        ):
            for proc in (be, fe):
                _, stderr = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 0, stderr.decode())
        registry = loads(self.registry.read_bytes())
        self.assertEqual({entry["target"] for entry in registry["baselines"]}, {TARGET, FE_TARGET})
        self.assertEqual(len(registry["events"]), 2)
        for target in (TARGET, FE_TARGET):
            self.assertEqual(len(current(registry, target)), 1)

    def test_switch_refuses_a_symlinked_registry_lock(self) -> None:
        self.cli(*self.approval_args("initial", TARGET))
        original = self.registry.read_bytes()
        lock = self.registry.with_name(self.registry.name + ".lock")
        lock.unlink()
        lock.symlink_to(self.registry)

        self.cli("switch", "--registry", self.registry, "--target", TARGET, "--variant", "manual",
                 "--withdraw", "--approval-ref", "pause", "--reason", "no active trial",
                 code=2, error="occupied_output: registry")
        self.assertEqual(self.registry.read_bytes(), original)

    def test_registry_update_detects_a_writer_ignoring_the_lock(self) -> None:
        proposal = propose(*role_evidence())
        initial = approve(None, proposal, approval_ref="initial", at=APPROVED)
        external = encode(initial) + b"\n"
        self.registry.write_bytes(encode(initial))
        replacement = propose(*role_evidence(grader_version="2"))

        def bypass_lock(previous: dict | None) -> dict:
            self.registry.write_bytes(external)
            return approve(previous, replacement, approval_ref="replacement", at=REPLACED)

        with self.assertRaisesRegex(Invalid, "stale_registry"):
            update_registry(self.registry, bypass_lock)
        self.assertEqual(self.registry.read_bytes(), external)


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

    def test_report_does_not_price_unsettled_or_outdated_coverage(self) -> None:
        estimate, _ = self.estimate()
        bundle = self.root / "bundle.json"
        doc = self.load(bundle)
        series = next(row for row in doc["series"] if row["series_id"] == "improvement")
        doc["series"] = [series]
        bundle.write_bytes(encode(doc))
        scope = self.root / "scope.json"
        scope.write_bytes(encode({
            "kind": "scope", "schema_version": 1,
            "package": {"name": "review", "version": "2"},
            "started_at": None, "reported_at": None,
            "pull_requests": [{
                "number": 62, "title": "Review", "series": ["improvement"],
                "candidate_sha": series["candidate_sha"],
            }],
            "requirements": [],
        }))
        for label, explanation in (
            ("stale", "wycena nie odzwierciedla wykonanych prób"),
            ("ambiguous", "próby lub opłaty nie zostały rozliczone"),
        ):
            with self.subTest(label=label):
                if label == "ambiguous":
                    states = estimate["coverage"]["states"]
                    states[next(iter(states))] = "ambiguous"
                    self.estimate_path.write_bytes(encode(estimate))
                out = self.root / f"report-{label}"
                subprocess.run([
                    sys.executable, CLI, "report", "--bundle", bundle,
                    "--profile", self.root / "profile.json", "--root", f"demo={self.root}",
                    "--scope", scope, "--estimate", self.estimate_path, "--out", out,
                ], check=True, capture_output=True)
                self.assertIn(
                    "Nowy koszt sprawdzenia: brak pełnych danych: 0 z 1 serii",
                    (out / "summary.txt").read_text(),
                )
                self.assertIn(explanation, (out / "report.html").read_text())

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
        doc["series"] = [series]
        bundle.write_bytes(encode(doc))
        result = self.root / "report-stopped" / "result.json"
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
        self.assertFalse(after["execution"]["missing_required"])
        for name in ("summary.txt", "report.html"):
            view = (result.parent / name).read_text()
            self.assertIn("payment_required", view)
            self.assertIn("przyczynę zatrzymania", view)
            self.assertNotIn("brakuje 0 prób", view)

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
