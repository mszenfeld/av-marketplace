"""Exercise the synthetic reports against the underlying trial records."""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from html import unescape
from pathlib import Path
from statistics import median

from av_eval_examples import example_experiments
from av_eval_report_examples import (
    BASELINE,
    ROOT_NAME,
    START,
    Series,
    example_bundle,
    example_profile,
    example_series,
)
from eval_result import build_result


GENERATOR = Path(__file__).with_name("av_eval_report_examples.py")
QUESTIONS = (
    "Czy jest OK?",
    "Czy jest lepiej niż w bazie OMP?",
    "Ile kosztuje i jak długo trwa ta praca?",
    "Co dalej?",
)
OK = "W tym zakresie nic nie blokuje."
FIX = (
    "Popraw wskazaną rolę lub wtyczkę, sprawdź pogorszone przypadki (case-2) "
    "i powtórz serię na tych samych wejściach."
)
NOT_COMPARABLE = "Nie da się porównać"
NO_EFFICIENCY_COMPARISON = "Kosztu nie porównujemy; czasu nie porównujemy"
SAME = "Bez istotnej zmiany"
FASTER_AND_CHEAPER = "Taniej i szybciej"
ANSWERS = {
    "improvement": ("OK", "Lepiej", FASTER_AND_CHEAPER, OK),
    "within-noise": (
        "OK", SAME, "Koszt bez istotnej zmiany; czas bez istotnej zmiany", OK,
    ),
    "cheaper-worse": ("Do poprawy", "Gorzej", "Taniej; czas bez istotnej zmiany", FIX),
    "incomplete": (
        "Brak danych", NOT_COMPARABLE, NO_EFFICIENCY_COMPARISON,
        "Dokończ serię: brakuje 3 prób.",
    ),
    "claude-only-pass": (
        "Brak danych", NOT_COMPARABLE, "Pomiary jednej wersji",
        "Uruchom zatwierdzoną bazę OMP na tych samych przypadkach albo podaj jej profil.",
    ),
    "package-one-blocker": ("Do poprawy", "Gorzej", "Koszt i czas sprawdzenia paczki", FIX),
    "cheaper-slower": ("OK", SAME, "Taniej, ale wolniej", OK),
    "qa-correct-fail": ("OK", SAME, FASTER_AND_CHEAPER, OK),
    "delivery-no-success": (
        "Do poprawy", "Gorzej", "Brak sukcesów; czasu nie liczymy jako przyspieszenia",
        FIX.replace("case-2", "case-1"),
    ),
    "different-scope": (
        "Brak danych", NOT_COMPARABLE, NO_EFFICIENCY_COMPARISON,
        "Uruchom serię ponownie na wersji i warunkach z planu.",
    ),
    "no-measurement": (
        "OK", SAME, "Brak pomiaru kosztu; brak pomiaru czasu", "Uzupełnij pomiar kosztu i czasu.",
    ),
    "more-timeouts": (
        "OK", SAME, "Taniej; czasu nie liczymy jako przyspieszenia",
        "Sprawdź nieukończone próby badanej wersji.",
    ),
    "history": ("OK", "Lepiej", FASTER_AND_CHEAPER, OK),
}

# Per arm: successes, assessed units, work cost per unit (or success), median wait.
MEASUREMENTS = {
    "improvement": ((1, 4, 4, 600), (4, 4, 3, 480)),
    "within-noise": ((6, 8, 4, 600), (7, 8, Decimal("4.1"), 610)),
    "cheaper-worse": ((4, 4, 4, 600), (2, 4, 2, 600)),
    "incomplete": ((4, 4, 4, 600), (1, 1, 3, 480)),
    "claude-only-pass": (None, (4, 4, 3, 480)),
    "cheaper-slower": ((4, 4, 4, 600), (4, 4, 2, 900)),
    "qa-correct-fail": ((4, 4, 2, 300), (4, 4, Decimal("1.2"), 200)),
    "delivery-no-success": ((2, 2, 10, 3600), (0, 2, None, 3000)),
    "different-scope": ((4, 4, 4, 600), (4, 4, 2, 300)),
    "no-measurement": ((4, 4, 4, 600), (4, 4, None, None)),
    "more-timeouts": ((2, 2, 4, 600), (2, 2, 3, 300)),
    "history": ((1, 4, 4, 600), (4, 4, 3, 480)),
}


def load(path: Path) -> dict:
    return json.loads(path.read_bytes(), parse_float=Decimal)


def trials(root: Path, series: dict) -> list[dict]:
    return [load(root / source["path"]) for source in series["sources"]]


def outcomes(root: Path, rows: list[dict]) -> list[tuple[dict, str]]:
    judged = [(row, row["evidence"]["judgment"]) for row in rows if "judgment" in row["evidence"]]
    return [(row, load(root / judgment["path"])["outcome"]) for row, judgment in judged]


def measure(root: Path, rows: list[dict], work: str) -> tuple | None:
    if not rows:
        return None
    units = defaultdict(list)
    for row in rows:
        units[row["case_id"], row["case_version"], row["repetition_id"]].append(row)
    last = []
    waits: list[Decimal] = []
    for attempts in units.values():
        attempts.sort(key=lambda row: row["started_at"])
        first, final = attempts[0], attempts[-1]
        last.append(final)
        if final["visible_at"] is not None:
            end = datetime.fromisoformat(final["visible_at"])
            start = datetime.fromisoformat(first["started_at"])
            waits.append(Decimal(str((end - start).total_seconds())))
    judged = outcomes(root, last)
    success = sum(outcome == "success" for _, outcome in judged)
    charges = [charge["amount"] for row in rows for charge in row["charges"] if charge["scope"] == "work"]
    denominator = len(units) if work in ("review", "plan_review") else success
    cost = sum(map(Decimal, charges)) / denominator if charges and denominator else None
    return success, len(judged), cost, median(waits) if waits else None


def usd(value: Decimal | int) -> str:
    return f"{value:.2f} USD".replace(".", ",")


def elapsed(seconds: Decimal | int) -> str:
    minutes, remainder = divmod(int(seconds), 60)
    if minutes < 60:
        return f"{minutes} min {remainder} s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes:02} min"


def signed_change(value: Decimal) -> str:
    rounded = value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    text = f"{rounded:+f}" if rounded else "0"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", ",").replace("-", "−")


class ExperimentSeriesTests(unittest.TestCase):
    def _result(self, spec: Series, experiment: dict) -> dict:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = example_profile(spec, experiment=experiment)
            series = example_series(root, "experiment-series", spec, profile, START)
            result = build_result(example_bundle([series]), {ROOT_NAME: root}, profile)
            entry, = result["series"]

        return entry

    def test_configuration_series_passes_the_contract(self) -> None:
        experiments = example_experiments()
        base = experiments["experiment.json"]
        candidate = experiments["experiment-candidate.json"]
        spec = Series(BASELINE, BASELINE, work="card", comparison="configuration", experiments=(base, candidate))

        entry = self._result(spec, base)

        self.assertEqual(entry["verdict"], "PASS")
        self.assertEqual(entry["plan"]["variable"], {"kind": "configuration", "name": "roles"})
        self.assertEqual({row["audit_status"] for row in entry["execution"]["attempts"]}, {"accepted"})

    def test_role_series_can_change_reasoning_and_gate_two_metrics(self) -> None:
        base = example_experiments()["experiment.json"]
        candidate = deepcopy(base)
        candidate["roles"]["plan"]["reasoning"] = "high"
        spec = Series(BASELINE, BASELINE, comparison="role", experiments=(base, candidate), important_hits=(2, 1))

        entry = self._result(spec, base)

        self.assertEqual(entry["plan"]["variable"], {"kind": "role", "name": "plan"})
        self.assertEqual(entry["verdict"], "FAIL")
        decisions = {rule["metric"]: rule["decision"] for rule in entry["rule_results"]}
        self.assertEqual(decisions["success_rate"], "pass")
        self.assertEqual(decisions["important_hits"], "fail")


class ReportExamplesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name) / "examples"
        subprocess.run([sys.executable, str(GENERATOR), "--out", str(cls.root)], check=True)

    def report(self, name: str) -> tuple[str, str]:
        report = self.root / name / "report"
        return (
            (report / "report.html").read_text(encoding="utf-8"),
            (report / "summary.txt").read_text(encoding="utf-8"),
        )

    def test_existing_later_example_prevents_all_writes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            existing = root / "within-noise"
            existing.mkdir()
            marker = existing / "marker.txt"
            original = b"existing example data\n"
            marker.write_bytes(original)

            result = subprocess.run(
                [sys.executable, str(GENERATOR), "--out", str(root)],
                check=False,
                capture_output=True,
            )

            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(marker.read_bytes(), original)
            self.assertCountEqual(root.rglob("*"), [existing, marker])

    def test_html_and_summary_answer_all_four_questions(self) -> None:
        self.assertEqual({path.name for path in self.root.iterdir()}, set(ANSWERS))
        for name, answers in ANSWERS.items():
            with self.subTest(example=name):
                html, summary = self.report(name)
                expected = list(zip(QUESTIONS, answers))
                cards = re.findall(r'<article class="card"><h2>(.*?)</h2><p class="answer">(.*?)</p>', html)
                self.assertEqual([(unescape(question), unescape(answer)) for question, answer in cards], expected)
                sections = summary.strip().split("\n\n")
                self.assertEqual([tuple(section.splitlines()[:2]) for section in sections[1:]], expected)
                self.assertIn("Dane syntetyczne, nie są dowodem do wydania", sections[0])

    def test_measurements_agree_with_native_attempts(self) -> None:
        for name, expected in MEASUREMENTS.items():
            with self.subTest(example=name):
                root = self.root / name
                series = load(root / "bundle.json")["series"][0]
                work = load(root / series["frozen_plan"]["path"])["metric_profile"]["work_unit"]
                records = trials(root, series)
                measured = tuple(measure(root, [row for row in records if row["arm"] == arm], work)
                                 for arm in ("baseline", "candidate"))
                self.assertEqual(measured, expected)
                html, summary = self.report(name)
                left, right = measured
                for view in (unescape(html), summary):
                    for measured_arm in (left, right):
                        if measured_arm is None:
                            continue
                        _, _, cost, wait = measured_arm
                        if cost is not None:
                            self.assertIn(usd(cost), view)
                        if wait is not None:
                            self.assertIn(elapsed(wait), view)
                if ANSWERS[name][1] == NOT_COMPARABLE:
                    continue
                fractions = [f"{100 * Decimal(good) / judged:g}% ({good}/{judged})"
                             for good, judged, _, _ in (left, right)]
                quality_delta = Decimal(100) * (Decimal(right[0]) / right[1] - Decimal(left[0]) / left[1])
                for view in (unescape(html), summary):
                    for fraction in fractions:
                        self.assertIn(fraction.replace(".", ","), view)
                    if quality_delta:
                        self.assertIn(f"{signed_change(quality_delta)} pkt proc.", view)
                    for before, after in zip(left[2:], right[2:]):
                        if before is not None and after is not None and before != after:
                            change = Decimal(100) * (after - before) / Decimal(before)
                            self.assertIn(f"{signed_change(change)}%", view)

    def test_incomplete_cost_matches_remaining_work_and_judging(self) -> None:
        root = self.root / "incomplete"
        estimate = load(root / "estimate.json")
        snapshot = estimate["coverage"]
        self.assertEqual(snapshot["by_stage"]["candidate"]["trials"]["missing"], 3)
        self.assertEqual(snapshot["by_stage"]["judging"]["trials"]["missing"], 3)
        remaining = snapshot["costs"]["to_finish"]
        self.assertEqual((remaining["api_usd"], remaining["plan_usd"]), (Decimal("3.90"), Decimal("16.80")))
        for view in self.report("incomplete"):
            self.assertIn(f"do {usd(remaining['api_usd'])} z API i {usd(remaining['plan_usd'])} abonamentu", view)
            self.assertIn("(niepełna seria)", view)
            self.assertIn("Powód zatrzymania: interrupted", view)

    def test_case_outcomes_and_reliability_explain_the_answers(self) -> None:
        for name, failed in (("within-noise", {"case-4"}), ("cheaper-worse", {"case-2"})):
            root = self.root / name
            series = load(root / "bundle.json")["series"][0]
            self.assertEqual({row["case_id"] for row, verdict in outcomes(root, trials(root, series))
                              if verdict == "failure"}, failed)
        html, _ = self.report("within-noise")
        self.assertIn("25 pkt proc. · example-omp", html)
        for view in self.report("cheaper-worse"):
            self.assertIn("Pogorszone przypadki: case-2", view)
        root = self.root / "more-timeouts"
        rows = trials(root, load(root / "bundle.json")["series"][0])
        timeout, = [row for row in rows if row["execution_status"] == "timeout"]
        retry, = [row for row in rows if row["retry_of"] == timeout["attempt_id"]]
        second, = [row for row in rows if row["arm"] == "candidate" and row["repetition_id"] == "2"]
        self.assertEqual([row["charges"][0]["amount"] for row in (timeout, retry, second)], [1, 2, 3])
        start = datetime.fromisoformat(timeout["started_at"])
        self.assertEqual(datetime.fromisoformat(timeout["ended_at"]) - start, timedelta(seconds=60))
        self.assertEqual(datetime.fromisoformat(retry["visible_at"]) - start, timedelta(seconds=300))
        self.assertEqual(
            datetime.fromisoformat(second["visible_at"]) - datetime.fromisoformat(second["started_at"]),
            timedelta(seconds=300),
        )
        for view in self.report("more-timeouts"):
            self.assertIn("nieukończone próby 0 → 1", view)

    def test_claude_control_pass_is_separate_from_omp(self) -> None:
        html, summary = self.report("claude-only-pass")
        result = load(self.root / "claude-only-pass" / "report" / "result.json")
        control, = [entry for entry in result["series"] if entry["plan"]["purpose"] == "claude_control"]
        self.assertEqual(control["verdict"], "PASS")
        controls = html.split("<h2>Zgodność z Claude Code</h2>")[1].split("</section>")[0]
        self.assertIn("<td>OK</td>", controls)
        self.assertNotIn(control["series_id"], summary)
        self.assertNotIn("<p class=\"answer\">OK</p>", html)

    def test_package_escapes_title_and_keeps_each_series_cost_unit(self) -> None:
        html, summary = self.report("package-one-blocker")
        self.assertNotIn("<script", html.lower())
        self.assertIn("&lt;script&gt;", html)
        readiness = "Gotowość do wydania: zablokowana: PR #62"
        self.assertIn(readiness, summary.splitlines())
        self.assertIn(f"{readiness}</p>", html)
        for view in (html, summary):
            self.assertIn("brak pełnych danych: 0 z 3 serii", view)
            self.assertIn("Czas od rozpoczęcia sprawdzania do raportu: 1 h 00 min", view)
        self.assertIn("\nPR #62:", summary.split("Co dalej?\n", 1)[1])
        root = self.root / "package-one-blocker"
        by_id = {series["series_id"]: series for series in load(root / "bundle.json")["series"]}
        pull_requests = load(root / "scope.json")["pull_requests"]
        units = {
            61: ("decision", "za poprawną decyzję", ((4, 4), (4, 4))),
            62: ("review", "za przegląd PR-a", ((4, 4), (2, 4))),
            63: ("scenario", "za poprawnie oceniony scenariusz, także prawidłowy FAIL", ((4, 4), (4, 4))),
        }
        for pr in pull_requests:
            if pr["number"] not in units:
                self.assertEqual(pr["number"], 64)
                self.assertTrue(pr["exempt"])
                continue
            sid, = pr["series"]
            kind, label, expected_counts = units[pr["number"]]
            series = by_id[sid]
            recorded = trials(root, series)
            row, = [unescape(row) for row in re.findall(r"<tr>.*?</tr>", html) if f" · {sid}</td>" in row]
            self.assertIn(f"Koszt {label}", row)
            for arm, counts in zip(("baseline", "candidate"), expected_counts):
                successes, judged, cost, wait = measure(root, [trial for trial in recorded if trial["arm"] == arm], kind)
                self.assertEqual((successes, judged), counts, f"PR #{pr['number']} {arm}")
                self.assertIn(usd(cost), row)
                self.assertIn(elapsed(wait), row)

    def test_qa_counts_correct_fail_as_success_and_delivery_shows_total_with_no_successes(self) -> None:
        root = self.root / "qa-correct-fail"
        series = load(root / "bundle.json")["series"][0]
        for arm in ("baseline", "candidate"):
            rows = [row for row in trials(root, series) if row["arm"] == arm]
            grades = [(row["case_id"], load(root / row["evidence"]["judgment"]["path"])) for row in rows]
            self.assertEqual({case for case, _ in grades}, {"login-works", "broken-checkout"})
            self.assertEqual(sum(grade["metrics"]["reported_fail"] for _, grade in grades), 2)
            self.assertTrue(all(grade["outcome"] == "success" for _, grade in grades))
        html, summary = self.report("qa-correct-fail")
        for view in (html, summary):
            self.assertIn(
                "Koszt za poprawnie oceniony scenariusz, także prawidłowy FAIL: 2,00 USD → 1,20 USD",
                unescape(view),
            )
        self.assertIn("<td>reported_fail</td><td>2</td><td>2</td>", html)
        root = self.root / "delivery-no-success"
        rows = trials(root, load(root / "bundle.json")["series"][0])
        spent = sum(charge["amount"] for row in rows if row["arm"] == "candidate" for charge in row["charges"])
        self.assertEqual(spent, 14)
        for view in self.report("delivery-no-success"):
            self.assertIn(f"łącznie {usd(spent)}", view)

    def test_changed_case_versions_leave_observations_visible_without_deltas(self) -> None:
        root = self.root / "different-scope"
        rows = trials(root, load(root / "bundle.json")["series"][0])
        self.assertEqual({(row["arm"], row["case_version"]) for row in rows}, {("baseline", "1"), ("candidate", "2")})
        _, summary = self.report("different-scope")
        efficiency = summary.split("\n\n")[3]
        for observation in ("4,00 USD", "2,00 USD", "10 min 0 s", "5 min 0 s"):
            self.assertIn(observation, efficiency)
        self.assertNotRegex(efficiency, r"%|−|\+")

    def test_historical_baseline_change_is_distinct_from_own_baseline_comparison(self) -> None:
        html, _ = self.report("history")
        history = html.split("<summary>Historia</summary>")[1].split("</details>")[0]
        rows = [unescape(row) for row in re.findall(r"<tr>(.*?)</tr>", history) if row.startswith("<td>")]
        same, changed, other, current = rows
        self.assertNotIn("Zmieniona baza", same)
        self.assertIn("Jakość i zmiana względem własnej bazy", history)
        self.assertRegex(changed, r"<td>success_rate: .*?\(\+50 pkt proc\.\)</td><td>Zmieniona baza: \+25 pkt proc\.</td>")
        self.assertIn("(other_cases)", other)
        self.assertNotIn("pkt proc.", other)
        self.assertIn("+75 pkt proc.", current)


if __name__ == "__main__":
    unittest.main()
