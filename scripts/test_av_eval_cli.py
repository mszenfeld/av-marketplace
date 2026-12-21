import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from test_av_eval_contract import CLI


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
