"""Check the public sample against the report contract and raw evidence."""

import json
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from html import unescape
from pathlib import Path
from xml.etree import ElementTree as ET

from test_av_eval_report_examples import load, measure, trials


GENERATOR = Path(__file__).with_name("av_eval_models_examples.py")
EXPECTED_MODELS = {"Alfa", "Alfa Mini", "Beta", "Gamma", "Delta"}
EXPECTED_CHECKERS = {
    "planning": "inny model",
    "plan_check": "test automatyczny",
    "coding": "test automatyczny",
    "code_review": "inny model, człowiek",
    "findings_check": "człowiek",
    "test_planning": "człowiek",
    "app_testing": "test automatyczny",
    "coordination": "test automatyczny",
}
# Part, group, model, rating, result, cost, wait. None means a reference or no full result.
READINGS = (
    ("planning", "main", "Alfa", None, "62,5% (5/8)", "6,40 USD", "10 min 0 s"),
    ("planning", "main", "Beta", "better", "100% (8/8)", "6,00 USD", "8 min 0 s"),
    ("planning", "main", "Gamma", "worse", "25% (2/8)", "4,00 USD", "5 min 0 s"),
    ("planning", "main", "Delta", "same", "75% (6/8)", "5,33 USD", "10 min 0 s"),
    ("plan_check", "main", "Alfa", "better", "87,5% (7/8)", "3,00 USD", "6 min 0 s"),
    ("plan_check", "main", "Gamma", "better", "87,5% (7/8)", "1,00 USD", "4 min 0 s"),
    ("code_review", "main", "Alfa", None, "75% (6/8)", "2,00 USD", "6 min 40 s"),
    ("code_review", "main", "Beta", "insufficient", None, "1,75 USD", "6 min 40 s"),
    ("code_review", "main", "Gamma", "same", "75% (6/8)", "1,00 USD", "5 min 0 s"),
    ("findings_check", "main", "Beta", None, "75% (6/8)", "1,33 USD", "1 min 0 s"),
    ("findings_check", "main", "Alfa Mini", "worse", "37,5% (3/8)", "5,33 USD", "1 min 30 s"),
    ("findings_check", "separate", "Delta", "better", "100% (8/8)", "1,00 USD", "1 min 0 s"),
    ("test_planning", "main", "Alfa", None, "87,5% (7/8)", "3,43 USD", "8 min 20 s"),
    ("test_planning", "main", "Beta", "same", "75% (6/8)", "2,67 USD", "7 min 30 s"),
    ("test_planning", "main", "Gamma", "worse", "37,5% (3/8)", "2,67 USD", "5 min 0 s"),
    ("app_testing-1", "main", "Beta", None, "25% (2/8)", "4,00 USD", "3 min 20 s"),
    ("app_testing-1", "main", "Gamma", "better", "62,5% (5/8)", "1,60 USD", "3 min 0 s"),
    ("app_testing-1", "main", "Delta", "better", "100% (8/8)", "1,00 USD", "2 min 40 s"),
    ("app_testing-1", "direct", "Gamma", None, "62,5% (5/8)", "1,60 USD", "3 min 0 s"),
    ("app_testing-1", "direct", "Delta", "better", "100% (8/8)", "1,00 USD", "2 min 40 s"),
    ("app_testing-2", "main", "Beta", None, "50% (4/8)", "4,00 USD", "5 min 0 s"),
    ("app_testing-2", "main", "Alfa Mini", "same", "62,5% (5/8)", "3,20 USD", "4 min 40 s"),
    ("app_testing-2", "main", "Delta", "worse", "12,5% (1/8)", "8,00 USD", "4 min 0 s"),
    ("coordination", "main", "Alfa", None, "87,5% (7/8)", "11,43 USD", "1 h 00 min"),
    ("coordination", "main", "Alfa Mini", "worse", "37,5% (3/8)", "19,67 USD", "50 min 0 s"),
    ("coordination", "main", "Beta", "same", "75% (6/8)", "12,00 USD", "55 min 0 s"),
    ("configurations", "main", "Obecny zestaw", None, "75% (6/8)", "16,00 USD", "1 h 07 min"),
    ("configurations", "main", "Zestaw B", "same", "75% (6/8)", "10,67 USD", "1 h 00 min"),
    ("configurations", "main", "Zestaw C", "worse", "37,5% (3/8)", "16,00 USD", "50 min 0 s"),
)


class ModelsExamplesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name) / "sample"
        subprocess.run([sys.executable, GENERATOR, "--out", cls.root], check=True, capture_output=True, text=True)
        cls.report = cls.root / "report"
        cls.doc = load(cls.report / "comparison.json")
        cls.html = unescape((cls.report / "report.html").read_text(encoding="utf-8"))
        cls.definition = load(cls.root / "definition.json")
        cls.parts = {part["id"]: part for stage in cls.doc["stages"] for part in stage["parts"]}
        cls.parts["configurations"] = cls.doc["configurations"]

    def section(self, part: str) -> str:
        anchor = "konfiguracje" if part == "configurations" else f"etap-{part.split('-')[0]}"
        return self.html.split(f'id="{anchor}"', 1)[1].split("</section>", 1)[0]

    def test_refuses_to_write_to_a_nonempty_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            marker = out / "keep.txt"
            marker.write_text("keep", encoding="utf-8")
            child = subprocess.run([sys.executable, GENERATOR, "--out", out], capture_output=True, text=True)

            self.assertEqual(child.returncode, 2, child.stderr)
            self.assertEqual(list(out.iterdir()), [marker])
            self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

    def test_catalog_stage_descriptions_and_summary(self) -> None:
        self.assertTrue(self.doc["synthetic"])
        self.assertEqual(self.doc["approval"], {"date": "2026-12-31", "ref": "AVH-128"})
        vendors = [(vendor["name"], vendor["producer"]) for vendor in self.doc["vendors"]]
        self.assertEqual(vendors, [(name, f"Firma {name}") for name in ("Północ", "Południe", "Wschód", "Zachód")])
        self.assertEqual({model["name"] for model in self.doc["models"]}, EXPECTED_MODELS)
        self.assertEqual({stage["id"] for stage in self.doc["stages"]}, EXPECTED_CHECKERS.keys())
        for stage in self.doc["stages"]:
            with self.subTest(stage=stage["id"]):
                self.assertEqual(len(stage["lineup"]), 5)
                section = self.section(stage["id"])
                checkers = EXPECTED_CHECKERS[stage["id"]]
                self.assertIn(f"<dt>Kto to sprawdził?</dt><dd>{checkers}</dd>", section)
                for field in ("example", "success", "typical_error"):
                    if stage[field] is not None:
                        self.assertIn(stage[field], section)
        self.assertIn("Dane przykładowe. Nie opisują prawdziwych modeli.", self.html)
        self.assertIn("wejdzie do porównania, jeśli spełni progi pilota", self.html)

        expected = (
            ("planning", "Beta", "Gamma", "o 2,00 USD więcej"),
            ("plan_check", None, None, "Nie ma dwóch wyników, których koszt można porównać."),
            ("findings_check", "Beta", "Alfa Mini", "o 4,00 USD mniej"),
            ("test_planning", "Alfa", "Gamma", "o 0,76 USD więcej"),
            ("app_testing-1", "Delta", None, "o 3,00 USD mniej"),
            ("app_testing-2", "Beta", "Delta", "o 4,00 USD mniej"),
            ("coordination", "Alfa", "Alfa Mini", "o 8,24 USD mniej"),
            ("configurations", "Obecny zestaw", "Zestaw C", "Koszt był taki sam."),
        )
        for part, best, worst, cost in expected:
            with self.subTest(part=part):
                summary = self.parts[part]["summary"]
                names = [(summary[key]["subject"] or {}).get("name") for key in ("best", "worst")]
                self.assertEqual(names, [best, worst])
                self.assertIn(cost, summary["cost"]["text"])
                for key in ("best", "worst", "cost"):
                    self.assertIn(summary[key]["text"], self.section(part))
        unknown = self.parts["planning"]["summary"]["unknown"]
        self.assertTrue(any("Przewagę Beta trzeba potwierdzić drugą serią" in line for line in unknown), unknown)
        self.assertIn("Nie testowano: Alfa Mini.", unknown)
        for line in unknown:
            self.assertIn(line, self.section("planning"))
        configs = self.parts["configurations"]
        self.assertEqual([item["name"] for item in configs["items"] if item["id"] in configs["untested"]], ["Zestaw A"])
        self.assertIn("nie testowano", self.section("configurations"))

    def test_published_series_readings_and_exceptions(self) -> None:
        for part, kind, name, rating, quality, cost, time in READINGS:
            with self.subTest(part=part, group=kind, model=name):
                group, = (group for group in self.parts[part]["groups"] if group["kind"] == kind)
                if rating is None:
                    entry = group["reference"]
                else:
                    entry, = (row for row in group["entries"] if row["subject"]["name"] == name)
                    self.assertEqual(entry["rating"], rating)
                    self.assertIn(self.doc["ratings"][rating], self.section(part))
                self.assertEqual(entry["subject"]["name"], name)
                self.assertEqual(entry["measure"]["display"], quality or "brak pełnego wyniku (oceniono 3 z 8 prób)")
                for key, text in (("cost", cost), ("time", time)):
                    suffix = " (niepełna seria)" if quality is None else ""
                    self.assertEqual(entry[key]["display"], text + suffix)
                for key in ("measure", "cost", "time"):
                    self.assertIn(entry[key]["display"], self.section(part))

        interrupted, _ = self.parts["code_review"]["groups"][0]["entries"]
        self.assertEqual(interrupted["reason"], "interrupted")
        self.assertEqual(interrupted["runs"], {"cases": 4, "planned": 8, "assessed": 3, "attempts": 4, "unfinished": 1})
        retried, _ = self.parts["coordination"]["groups"][0]["entries"]
        self.assertEqual(retried["runs"], {"cases": 4, "planned": 8, "assessed": 8, "attempts": 9, "unfinished": 1})
        self.assertIn("próbę przerwano", self.section("code_review"))
        for part in ("code_review", "coordination"):
            self.assertIn("Nieukończone uruchomienia: 1", self.section(part))

        coordination, = (row for row in self.doc["overview"] if row["stage"] == "coordination")
        northern, = (blocks for blocks in coordination["cells"].values() if len(blocks) == 2)
        self.assertEqual([(block["name"], block["current"], block["rating"]) for block in northern],
                         [("Alfa", True, None), ("Alfa Mini", False, "worse")])
        main, separate = (row for row in self.doc["overview"] if row["stage"] == "findings_check")
        delta, = (block for cell in main["cells"].values() for block in cell if block["name"] == "Delta")
        self.assertEqual(delta["rating"], "separate")
        self.assertIn("inna baza porównania", delta["note"])
        self.assertNotIn(delta["model"], self.parts["findings_check"]["untested"])
        self.assertEqual(separate["differences"], ["baseline"])
        measured_delta, = (block for cell in separate["cells"].values() for block in cell if block["name"] == "Delta")
        self.assertEqual(measured_delta["measure"]["display"], "100% (8/8)")
        self.assertIn('href="#etap-findings_check">w osobnej serii</a>', self.html)
        self.assertTrue(any("Delta: porównano go w osobnej serii (inna baza porównania)" in line
                            for line in self.parts["findings_check"]["summary"]["unknown"]))

    def test_coordination_chart_draws_medians_without_attempt_ranges(self) -> None:
        chart = self.report / "charts" / "coordination.svg"
        root = ET.fromstring(chart.read_text(encoding="utf-8"))
        ns = {"svg": "http://www.w3.org/2000/svg"}
        headings = {label.text: label.attrib["x"] for label in root.findall("svg:text", ns)
                    if label.text in ("Wynik", "Czas")}
        bars = root.findall("svg:rect", ns)

        # Alfa's result is 7/8 on a fixed 0–1 scale, so it gives the full bar width.
        alfa_result = min((bar for bar in bars if bar.attrib["x"] == headings["Wynik"]),
                          key=lambda bar: int(bar.attrib["y"]))
        full_width = float(alfa_result.attrib["width"]) / (7 / 8)
        time_x = headings["Czas"]
        time_bars = sorted((bar for bar in bars if bar.attrib["x"] == time_x), key=lambda bar: int(bar.attrib["y"]))
        for bar, median in zip(time_bars, (3600, 3000, 3300), strict=True):
            self.assertAlmostEqual(float(bar.attrib["width"]) / full_width, median / 3600, places=5)
        self.assertFalse(any(float(line.attrib["x1"]) >= float(time_x) for line in root.findall("svg:line", ns)))

    def test_readings_recompute_from_native_trials(self) -> None:
        records = {}
        for bundle in self.root.glob("*/bundle.json"):
            base = bundle.parent
            result = load(base / "report" / "result.json")
            sources = {series["series_id"]: series for series in load(bundle)["series"]}
            for series in result["series"]:
                plan = series["plan"]
                pairs = {case["case_id"]: case["repetition_ids"] for case in plan["cases"]}
                self.assertEqual(pairs, {f"case-{index}": ["1", "2"] for index in range(1, 5)})
                native = trials(base, sources[series["series_id"]])
                records[plan["plan_sha256"]] = (
                    series["series_id"],
                    {side: measure(base, [row for row in native if row["arm"] == side], plan["metric_profile_id"])
                     for side in ("baseline", "candidate")},
                )

        expected_ids = set()
        suffixes = {"main": "", "separate": "-older", "direct": "-direct"}
        for part, kind, name, rating, *_ in READINGS:
            if rating is None:
                continue
            if part == "configurations":
                expected_ids.add(f"configuration-{name[-1].lower()}")
            else:
                expected_ids.add(f"{part}-{name.lower().replace(' ', '-')}{suffixes[kind]}")
        self.assertEqual({sid for sid, _ in records.values()}, expected_ids)

        seen = set()
        for part in self.parts.values():
            for group in part["groups"]:
                baselines = []
                for entry in group["entries"]:
                    key = entry["technical"]["plan_sha256"]
                    sid, readings = records[key]
                    seen.add(key)
                    with self.subTest(series=sid):
                        success, assessed, cost, time = readings["candidate"]
                        self.assertEqual(entry["runs"]["assessed"], assessed)
                        self.assertEqual(entry["measure"]["value"], Decimal(success) / 8 if assessed == 8 else None)
                        self.assertEqual(entry["cost"]["value"], cost)
                        self.assertEqual(entry["time"]["value"], time)
                    success, assessed, cost, time = readings["baseline"]
                    self.assertEqual(assessed, 8)
                    baselines.append((Decimal(success) / assessed, cost, time))
                if baselines:
                    for key, values in zip(("measure", "cost", "time"), zip(*baselines, strict=True), strict=True):
                        reference = group["reference"][key]
                        self.assertEqual((reference["min"], reference["max"]), (min(values), max(values)))
        self.assertEqual(seen, set(records))

    def test_pilots_use_shared_beta_trials_without_counting_control_or_failed_attempt(self) -> None:
        coding, = (row for row in self.doc["overview"] if row["stage"] == "coding")
        blocks = [block for cell in coding["cells"].values() for block in cell]
        self.assertEqual({block["rating"] for block in blocks}, {"untested"})
        self.assertEqual([block["name"] for block in blocks if block["current"]], ["Beta"])
        gap = "Nie było jeszcze serii, która porównuje modele piszące kod. Są tylko wstępne piloty."
        self.assertIn(gap, self.parts["coding"]["summary"]["unknown"])
        self.assertIn(gap, self.section("coding"))
        self.assertEqual([pilot["name"] for pilot in self.doc["pilot"]["pilots"]], ["Pierwszy pilot", "Uzupełnienie pilota"])
        first, second = self.definition["pilots"]
        controls = [
            (trial["arm"], trial["task"], trial["outcome"])
            for source in second["trials"] if source not in first["trials"]
            for line in (self.root / source).read_text(encoding="utf-8").splitlines()
            if (trial := json.loads(line))["rep"] == 0
        ]
        self.assertEqual(controls, [("beta", "t1", "completed")])
        results = {row["candidate"]["name"]: row for row in self.doc["pilot"]["results"]}
        self.assertEqual({name: row["verdict"] for name, row in results.items()},
                         {"Alfa": "insufficient", "Gamma": "continue", "Alfa Mini": "continue", "Delta": "stop"})
        candidates = (("Gamma", "0.30", 450, 4, 1), ("Alfa Mini", "0.40", 225, 3, 0), ("Delta", "0.10", 100, 3, 0))
        pilot_section = self.html.split('id="pilot"', 1)[1].split("</section>", 1)[0]
        for name, cost, seconds, attempts, unfinished in candidates:
            with self.subTest(model=name):
                row = results[name]
                self.assertEqual(row["baseline"]["name"], "Beta")
                self.assertEqual(row["cost_usd"]["baseline"], Decimal("0.45"))
                self.assertEqual(row["wall_s"]["baseline"], 225)
                self.assertEqual(row["cost_usd"]["candidate"], Decimal(cost))
                self.assertEqual(row["wall_s"]["candidate"], seconds)
                self.assertEqual((row["pairs"], row["attempts"], row["unfinished"]), (3, attempts, unfinished))
                quality, = row["measures"]
                self.assertEqual(quality["baseline"], 1)
                self.assertEqual(quality["candidate"], Decimal("0.5") if name == "Delta" else 1)
                self.assertEqual(quality["holds"], name != "Delta")
        reason = "nie spełniono progu: zaliczone ukryte testy"
        self.assertEqual(results["Delta"]["reason"], reason)
        for text in (reason, "0,45 USD", "3 min 45 s", "0,30 USD", "7 min 30 s", "0,40 USD", "0,10 USD",
                     "1 min 40 s", "próby: 4", "nieukończone próby: 1", "warto dalej testować", "nie warto", "za mało danych"):
            self.assertIn(text, pilot_section)
        self.assertIn('href="#pilot">wstępny pilot: warto dalej testować</a>', self.html)

    def test_public_artifacts_contain_no_input_names_or_selectors(self) -> None:
        paths = {path.relative_to(self.root).as_posix() for path in self.root.rglob("*")
                 if path.is_file() and not path.is_relative_to(self.report)}
        ids = {ref["series_id"] for stage in self.definition["stages"]
               for part in stage["parts"] for ref in part["series"]}
        ids.update(ref["series_id"] for item in self.definition["configurations"]["items"] for ref in item["series"])
        selectors = {selector for model in self.definition["models"] for selector in model["selectors"]}
        astra = "openai-codex/gpt-6.3-astra"
        self.assertTrue(any(astra in path.read_text(encoding="utf-8") for path in self.root.glob("*/report/result.json")))
        forbidden = paths | ids | selectors | {str(self.root), astra, "case-1", "definition.json"}
        public_paths = {path.relative_to(self.report).as_posix() for path in self.report.rglob("*") if path.is_file()}
        self.assertEqual(public_paths, {"report.html", "comparison.json", "report.sha256",
                                       *(f"charts/{part}.svg" for part in self.parts if part != "coding")})
        for name in public_paths:
            with self.subTest(file=name):
                artifact = (self.report / name).read_text(encoding="utf-8")
                leaked = {fragment for fragment in forbidden if fragment in artifact}
                self.assertEqual(leaked, set())


if __name__ == "__main__":
    unittest.main()
