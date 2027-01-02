import re
import unittest
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from html import escape, unescape
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from av_eval_examples import example_experiments
from av_eval_report_examples import ROOT_NAME, START, Series, example_bundle, example_profile, example_series, runs
from eval_contract import digest
from eval_models import build_comparison
from eval_models_page import render_comparison
from eval_result import build_result
from test_av_eval_models import CASES, EMPTY_PILOTS, MEASURES, definition


_SVG_NS = {"svg": "http://www.w3.org/2000/svg"}


@dataclass
class _Table:
    caption: str = ""
    rows: list[list[str]] = field(default_factory=list)


class _Tables(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: dict[str, list[_Table]] = {}
        self.links: list[str] = []
        self._section = ""
        self._table: _Table | None = None
        self._row: list[str] | None = None
        self._text: list[str] | None = None
        self.feed(html)

    def first(self, section: str) -> list[list[str]]:
        return self.tables[section][0].rows

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "section":
            self._section = attributes.get("id") or ""
        elif tag == "a" and (href := attributes.get("href")) is not None:
            self.links.append(href)
        elif tag == "table":
            self._table = _Table()
            self.tables.setdefault(self._section, []).append(self._table)
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in ("caption", "th", "td"):
            self._text = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("caption", "th", "td") and self._text is not None:
            text = " ".join(" ".join(self._text).split())
            if tag == "caption" and self._table is not None:
                self._table.caption = text
            elif self._row is not None:
                self._row.append(text)
            self._text = None
        elif tag == "tr" and self._row is not None and self._table is not None:
            self._table.rows.append(self._row)
            self._row = None
        elif tag == "table":
            self._table = None
        elif tag == "section":
            self._section = ""

    def handle_data(self, data: str) -> None:
        if self._text is not None:
            self._text.append(data)


def _section(page: str, anchor: str) -> str:
    return page.split(f'id="{anchor}"', 1)[1].split("</section>", 1)[0]


def _styles(css: str) -> dict[str, dict[str, str]]:
    rules: dict[str, dict[str, str]] = {}
    for group, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        declarations = dict(re.findall(r"([\w-]+)\s*:\s*([^;]+)", body))
        properties = {name: value.strip() for name, value in declarations.items()}
        for selector in group.split(","):
            rules.setdefault(selector.strip(), {}).update(properties)
    return rules


def _pilot() -> dict:
    return {"synthetic": True, "pilots": [{"name": "Próba A", "date": "2026-03-01", "sources": [
        {"name": "trials.jsonl", "sha256": "f" * 64},
    ]}], "results": [{
        "pilot": "Próba A", "stage": "planning", "verdict": "stop",
        "candidate": {"model": "demo/pi", "reasoning": "high"},
        "baseline": {"model": "demo-a", "reasoning": "high"},
        "pairs": 10, "complete_pairs": 5, "attempts": 12, "unfinished": 2, "reliability_failures": 1,
        "measures": [
            {"label": "ocena planu w skali 1–5", "unit": "count", "candidate": 3, "baseline": 4, "holds": False},
            {"label": "poważne błędy na plan", "unit": "count", "candidate": 2, "baseline": 1, "holds": False},
        ],
        "cost_usd": {"baseline": Decimal("0.42"), "candidate": Decimal("0.56")},
        "wall_s": {"baseline": 60, "candidate": 80},
    }]}


class ModelComparisonPageTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.definition = definition()
        self.definition["vendors"].reverse()
        self.definition["vendors"].append({"id": "east", "name": "Wschód", "producer": "Firma Wschód"})
        self.definition["models"][0]["selectors"].append("demo-a")
        self.definition["models"].extend(
            {"id": mid, "name": name, "vendor": vendor, "selectors": [selector]}
            for mid, name, vendor, selector in (
                ("gamma", "Gamma", "north", "demo-c"), ("delta", "Delta", "east", "demo-d"),
                ("epsilon", "Epsilon", "south", "demo-e"), ("pi", "Pi", "south", "demo/pi"),
            )
        )
        self.definition["models"][1]["selectors"].append("demo-b")
        self.results: dict[str, dict] = {}

    def add_series(
        self, part: dict, series: Series, baseline_id: str = "example-omp", *, baseline_model: str = "demo-a",
    ) -> None:
        index = len(self.results)
        sid, name = f"series-{index}", f"input-{index}"
        profile = example_profile(series, baseline_id=baseline_id, baseline_model=baseline_model,
                                  experiment=series.experiments[0] if series.experiments else None)
        bundle = example_bundle([example_series(self.root, sid, series, profile, START + timedelta(days=index))])
        self.results[name] = build_result(bundle, {ROOT_NAME: self.root}, profile)
        part["series"].append({"result": name, "series_id": sid})

    def report(self, pilots: dict = EMPTY_PILOTS) -> dict:
        return build_comparison(self.definition, self.results, pilots,
                                result_sha256={name: digest(doc) for name, doc in self.results.items()})

    def planning_report(self, pilots: dict = EMPTY_PILOTS, *, beta_outcomes: str = "++++++++") -> dict:
        stage = self.definition["stages"][0]
        stage["checked_by"] = ["test", "person", "model"]
        stage["lineup"].extend({"model": mid, "note": None} for mid in ("beta", "gamma", "epsilon"))
        stage["lineup"].extend([{"model": "delta", "note": "Porównanie pomocnicze."},
                                {"model": "pi", "note": "Czekamy na pełny wynik."}])
        main = {"name": "Plany zmian", "gap": None, "measures": MEASURES, "series": []}
        stage["parts"] = [main, {"name": "Plany migracji", "gap": None, "measures": {}, "series": []}]
        for model, outcomes, baseline_cost, baseline_id in (
            ("demo-b", beta_outcomes, 3, "example-omp"), ("demo-c", "++------", 4, "example-omp"),
            ("demo-e", "++++++--", 5, "example-omp"), ("demo-d", "++++++++", 3, "older-base"),
        ):
            series = Series(runs("+++++---", baseline_cost, 600), runs(outcomes, 2, 480),
                            work="plan", cases=CASES, candidate_model=model)
            self.add_series(main, series, baseline_id)
        main["series"][-1]["label"] = "Test pomocniczy"
        return self.report(pilots)

    def test_overview_places_each_model_in_its_vendor_column_with_a_status(self) -> None:
        page, _ = render_comparison(self.planning_report(_pilot()))
        tables = _Tables(page)
        headings, main, separate, empty_part, *_ = tables.first("start")
        self.assertEqual(headings, ["Etap", "Południe", "Północ", "Wschód"])
        self.assertIn("Plany zmian", main[0])
        self.assertIn("Wynik: udane próby", main[0])
        self.assertIn("Koszt: za gotowy plan", main[0])
        self.assertIn("Beta lepiej 100% (8/8)", main[1])
        self.assertIn("2,00 USD · 8 min 0 s", main[1].split("Epsilon", 1)[0])
        self.assertIn("Epsilon podobnie", main[1])
        self.assertIn("Pi nie testowano", main[1])
        self.assertIn("Czekamy na pełny wynik.", main[1])
        self.assertIn("wstępny pilot: nie warto dalej testować", main[1])
        self.assertIn("Alfa używany dziś", main[2])
        self.assertIn("4,80–8,00 USD · 10 min 0 s", main[2].split("Gamma", 1)[0])
        self.assertIn("Gamma gorzej", main[2])
        self.assertEqual(" ".join(main).count("używany dziś"), 1)
        self.assertIn("Delta w osobnej serii", main[3])
        self.assertIn("Porównanie pomocnicze.", main[3])
        self.assertIn("Test pomocniczy", main[3])
        self.assertNotIn("nie testowano", main[3])
        self.assertIn("nie w tej serii", separate[1])
        self.assertIn("Alfa punkt odniesienia", separate[2])
        self.assertNotIn("używany dziś", separate[2])
        self.assertIn("Plany migracji", empty_part[0])
        self.assertNotIn("Wynik:", empty_part[0])
        self.assertNotIn("Koszt:", empty_part[0])
        self.assertIn("Alfa używany dziś · nie testowano", empty_part[2])
        self.assertIn("nie wybrano modelu", tables.first("start")[-1][1])

        overview = _section(page, "start")
        self.assertIn("Wybierz etap w wierszu", overview)
        self.assertIn("nie porównuj ocen z osobnych serii.", overview)
        self.assertIn('<th scope="row"><a href="#etap-planning">Planowanie</a>', overview)
        self.assertRegex(overview, r"<strong>Beta</strong>\s*<span[^>]*>lepiej</span>")
        self.assertRegex(overview, r"<strong>Epsilon</strong>\s*<span[^>]*>podobnie</span>")
        self.assertIn('href="#pilot">wstępny pilot: nie warto dalej testować</a>', overview)
        self.assertIn('href="#etap-planning">w osobnej serii</a>', overview)

    def test_every_stage_part_explains_its_comparison(self) -> None:
        self.definition["stages"][0].update(
            example="Plan zmiany formularza.", typical_error="Brak kroku sprawdzającego zapis.",
        )
        self.definition["stages"][1]["success"] = None
        page, _ = render_comparison(self.planning_report())
        planning = _section(page, "etap-planning")
        questions = ("Kto wypadł najlepiej?", "Kto wypadł najgorzej?",
                     "Ile kosztowała różnica?", "Czego jeszcze nie wiemy?")
        answers = (
            ("Beta jako jedyny wypadł lepiej", "Gamma jako jedyny wypadł gorzej",
             "Beta: 2,00 USD, Gamma: 8,00 USD", "<ul><li>Przewagę Beta trzeba potwierdzić drugą serią"),
            ("Nie wiadomo: na tym etapie", "Nie wiadomo: na tym etapie",
             "Nie ma dwóch wyników", "<ul><li>Na tym etapie nie było jeszcze pełnej serii"),
        )
        descriptions, main, empty = planning.split("<article>")
        for name, part, expected in zip(("Plany zmian", "Plany migracji"), (main, empty), answers, strict=True):
            self.assertIn(f"<h3>{name}</h3>", part)
            self.assertIn("W skrócie", part)
            for question, answer in zip(questions, expected, strict=True):
                self.assertIn(f"<dt>{question}</dt><dd>{answer}", part)

        for label, value in (
            ("Co robi model?", "Model czyta zlecenie i kod"),
            ("Przykład", "Plan zmiany formularza."),
            ("Co uznajemy za sukces?", "Działa zgodnie z opisem."),
            ("Kto to sprawdził?", "test automatyczny, człowiek, inny model"),
            ("Typowy błąd", "Brak kroku sprawdzającego zapis."),
        ):
            self.assertIn(f"<dt>{label}</dt><dd>{value}", descriptions)
        plan_check = _section(page, "etap-plan_check")
        self.assertIn("<dt>Przykład</dt><dd>jeszcze nie opisano</dd>", plan_check)
        self.assertIn("<dt>Co uznajemy za sukces?</dt><dd>jeszcze nie opisano</dd>", plan_check)
        self.assertIn("<dt>Typowy błąd</dt><dd>jeszcze nie opisano</dd>", plan_check)
        self.assertIn("<dt>Kto to sprawdził?</dt><dd>jeszcze nie ustalono</dd>", plan_check)
        self.assertIn("Osobne serie", main)
        self.assertIn("<p>Różnice względem serii głównej: inna baza porównania.</p>", main)

        tables = _Tables(page)
        separate, = (table for table in tables.tables["etap-planning"] if table.caption == "Test pomocniczy")
        separate_headings, reference, _ = separate.rows
        self.assertEqual((reference[0], reference[separate_headings.index("Ocena")]), ("Alfa", "punkt odniesienia"))

        headings, *rows = tables.first("etap-planning")
        self.assertEqual(headings, ["Model", "Dostawca", "Ocena", "Wynik", "Koszt", "Czas", "Próby", "Uwagi"])
        by_model = {row[0]: dict(zip(headings, row, strict=True)) for row in rows}
        self.assertEqual({name: row["Ocena"] for name, row in by_model.items()},
                         {"Alfa": "używany dziś", "Beta": "lepiej", "Gamma": "gorzej", "Epsilon": "podobnie"})
        beta = by_model["Beta"]
        self.assertEqual((beta["Dostawca"], beta["Wynik"], beta["Koszt"], beta["Czas"]),
                         ("Południe", "100% (8/8)", "2,00 USD", "8 min 0 s"))
        self.assertEqual(beta["Próby"], "zadania: 4 oceniono: 8 z 8 uruchomienia: 8 nieukończone: 0")
        self.assertIn("Zadania, które obecny model zawsze kończył poprawnie, a ten nie: 1", by_model["Gamma"]["Uwagi"])

    def test_incomplete_series_explains_its_rating_without_public_gap_codes(self) -> None:
        page, charts = render_comparison(self.planning_report(beta_outcomes="++++"))
        tables = _Tables(page)
        self.assertIn("Beta za mało danych", tables.first("start")[1][1])
        headings, *rows = tables.first("etap-planning")
        beta = dict(zip(headings, next(row for row in rows if row[0] == "Beta"), strict=True))
        self.assertEqual(beta["Ocena"], "za mało danych")
        self.assertIn("seria jest niepełna", beta["Uwagi"])
        self.assertEqual(beta["Próby"], "zadania: 4 oceniono: 4 z 8 uruchomienia: 4 nieukończone: 0")

        public, technical = page.split('id="dane-techniczne"', 1)
        self.assertNotIn("missing_repetition", public)
        self.assertNotIn("missing_repetition", charts["planning-1"])
        self.assertRegex(unescape(technical), r'<dt>Kody braków</dt><dd>[^<]*"missing_repetition"')

    def test_direct_comparison_appears_in_the_stage_but_not_the_overview_or_chart(self) -> None:
        self.planning_report()
        part = self.definition["stages"][0]["parts"][0]
        direct = Series(runs("++------", 3, 600), runs("++++++++", 2, 480), work="plan", cases=CASES)
        self.add_series(part, direct, "gamma-base", baseline_model="demo-c")
        part["series"][-1]["label"] = "Próba Beta z Gamma"
        page, charts = render_comparison(self.report())

        planning = _section(page, "etap-planning")
        self.assertIn("Bezpośrednie porównania", planning)
        tables = _Tables(page)
        direct_table, = (table for table in tables.tables["etap-planning"] if table.caption == "Próba Beta z Gamma")
        headings, reference, _ = direct_table.rows
        self.assertEqual((reference[0], reference[headings.index("Ocena")]), ("Gamma", "punkt odniesienia"))
        self.assertNotIn("Próba Beta z Gamma", _section(page, "start"))
        self.assertEqual(set(charts), {"planning-1"})
        chart = ET.fromstring(charts["planning-1"])
        labels = ["".join(label.itertext()) for label in chart.findall(".//svg:text", _SVG_NS)]
        self.assertEqual(labels.count("Beta"), 1)

    def test_pilot_keeps_averages_and_trial_counts_distinct(self) -> None:
        page, _ = render_comparison(self.planning_report(_pilot()))
        pilot = _section(page, "pilot")
        tables = _Tables(page)
        overview, measurements = tables.tables["pilot"]
        self.assertEqual(overview.rows[0], tables.first("start")[0])
        self.assertIn("Pi nie warto dalej testować ocena planu w skali 1–5: 3 0,56 USD · 1 min 20 s",
                      overview.rows[1][1])
        self.assertIn("Alfa używany dziś ocena planu w skali 1–5: 4 0,42 USD · 1 min 0 s", overview.rows[1][2])
        self.assertEqual(measurements.caption, "Pomiary obu stron")
        self.assertEqual(measurements.rows, [
            ["Miara", "Pi", "Alfa"],
            ["ocena planu w skali 1–5", "3", "4"],
            ["poważne błędy na plan", "2", "1"],
            ["średni koszt próby", "0,56 USD", "0,42 USD"],
            ["średni czas próby", "1 min 20 s", "1 min 0 s"],
        ])

        self.assertIn("To wyniki wstępne. Pilot odpowiada tylko na pytanie, czy model warto dalej testować. "
                      "Nie łączymy go z późniejszymi seriami.", pilot)
        for label, value in (("Etap", "Planowanie"), ("Pilot", "Próba A"), ("Model", "Pi"), ("Porównano z", "Alfa"),
                             ("Werdykt", "nie warto dalej testować"), ("Przyczyna", "nie spełniono progu")):
            self.assertIn(f"<dt>{label}</dt><dd>{value}", pilot)
        for value in ("pary zadanie–powtórka: 10", "pełne zestawy: 5", "próby: 12", "nieukończone próby: 2"):
            self.assertIn(f"<li>{value}</li>", pilot)

    def test_pilot_continue_has_no_reason_row(self) -> None:
        pilots = _pilot()
        pilots["results"][0]["verdict"] = "continue"
        page, _ = render_comparison(self.report(pilots))
        pilot = _section(page, "pilot")
        self.assertIn("<dt>Werdykt</dt><dd>warto dalej testować</dd>", pilot)
        self.assertNotIn("<dt>Przyczyna</dt>", pilot)

    def test_pilot_without_comparison_does_not_claim_complete_sets(self) -> None:
        pilots = _pilot()
        pilots["results"][0].update(
            baseline=None, verdict="insufficient", pairs=0, complete_pairs=None, reliability_failures=0, measures=[],
            cost_usd={"candidate": None, "baseline": None}, wall_s={"candidate": None, "baseline": None},
        )
        page, _ = render_comparison(self.report(pilots))
        pilot = _section(page, "pilot")
        self.assertIn("<dt>Porównano z</dt><dd>jeszcze nie ustalono</dd>", pilot)
        self.assertIn("<li>pary zadanie–powtórka: 0</li>", pilot)
        self.assertNotIn("pełne zestawy:", pilot)

    def test_raw_technical_names_and_hashes_stay_out_of_public_sections(self) -> None:
        approval_ref = "TEST-APPROVAL-REF"
        self.definition["approval"] = {"date": "2026-03-01", "ref": approval_ref}
        doc = self.planning_report(_pilot())
        page, charts = render_comparison(doc)
        self.assertNotIn("Wersja robocza", page)
        public, technical = page.split('id="dane-techniczne"', 1)
        entry = doc["stages"][0]["parts"][0]["groups"][0]["entries"][0]["technical"]
        for identifier in (entry["candidate_sha"], entry["plan_sha256"], entry["result_sha256"],
                           "older-base", "success_rate", "&quot;max_regression&quot;:0.25", "f" * 64, approval_ref):
            with self.subTest(identifier=identifier):
                self.assertIn(identifier, technical)
                self.assertNotIn(identifier, public)
                self.assertTrue(all(identifier not in svg for svg in charts.values()))
        inputs = next(table for table in _Tables(page).tables["dane-techniczne"] if table.caption == "Pliki wejściowe")
        self.assertIn(["input-0", "Wynik serii", entry["result_sha256"]], inputs.rows)
        self.assertIn(["trials.jsonl", "Pilot: Próba A", "f" * 64], inputs.rows)

        self.definition["synthetic"] = False
        real = build_comparison(self.definition | {"stages": definition()["stages"]}, {}, EMPTY_PILOTS,
                                result_sha256={})
        page, _ = render_comparison(real)
        self.assertNotIn("Dane przykładowe", page)
        public, technical = page.split('id="dane-techniczne"', 1)
        self.assertNotIn("demo/alpha", public)
        self.assertIn("demo/alpha", technical)

    def test_document_escaping_and_offline_output(self) -> None:
        self.definition["title"] = "<script>alert(1)</script>"
        self.definition["models"][1]["name"] = "Be\u202eta <B>"
        doc = self.planning_report()
        doc["overview"][0]["cells"]["south"][0]["measure"]["display"] = "8/8 <prób>"
        page, charts = render_comparison(doc)
        escaped = "&lt;script&gt;alert(1)&lt;/script&gt;"
        self.assertIn(f"<h1>{escaped}</h1>", page)
        self.assertIn(f"<title>{escaped}</title>", page)
        self.assertIn(escaped, charts["planning-1"])
        self.assertIn("Beta &lt;B&gt;", charts["planning-1"])
        self.assertNotIn("\u202e", page)
        self.assertIn("8/8 &lt;prób&gt;", _section(page, "start"))
        self.assertNotIn("8/8 <prób>", page)

        header = page.split("<header>", 1)[1].split("</header>", 1)[0]
        self.assertIn(f"2028-02-29 · {doc['report_id']}", header)
        self.assertIn("Aby zapisać PDF, wydrukuj stronę i wybierz zapis do PDF.", header)
        nav = header.split("<nav ", 1)[1].split("</nav>", 1)[0]
        self.assertEqual(_Tables(nav).links, [
            "#start", "#etap-planning", "#etap-plan_check", "#etap-coding", "#etap-code_review",
            "#etap-findings_check", "#etap-test_planning", "#etap-app_testing", "#etap-coordination",
            "#konfiguracje", "#pilot", "#slowniczek", "#dane-techniczne",
        ])
        self.assertIn('lang="pl"', page)
        self.assertIn("default-src 'none'; style-src 'unsafe-inline'", page)
        self.assertIn("Dane przykładowe. Nie opisują prawdziwych modeli.", page)
        self.assertIn("Wersja robocza: opisy zadań czekają na zgodę właściciela.", page)
        offline = page.replace('xmlns="http://www.w3.org/2000/svg"', "").lower()
        for forbidden in ("http:", "https:", "src=", "<script", "<details", "url("):
            self.assertNotIn(forbidden, offline)
        self.assertTrue(all(href.startswith("#") for href in _Tables(page).links))

    def test_svg_scales_each_panel_and_draws_the_reference_range(self) -> None:
        report = self.planning_report(beta_outcomes="++++++--")
        page, charts = render_comparison(report)
        self.assertEqual(set(charts), {"planning-1"})
        svg = charts["planning-1"]
        self.assertIn(f"<figure>{svg}<figcaption>", page)
        root = ET.fromstring(svg)
        self.assertEqual(root.attrib["role"], "img")
        self.assertEqual(root.attrib["viewBox"], "0 0 960 232")
        self.assertIsNotNone(root.find("svg:title", _SVG_NS))
        labels = root.findall("svg:text", _SVG_NS)
        headings = sorted((label for label in labels if label.text in ("Wynik", "Koszt", "Czas")),
                          key=lambda label: int(label.attrib["x"]))
        self.assertEqual([label.text for label in headings], ["Wynik", "Koszt", "Czas"])

        panels: dict[float, list[ET.Element]] = {}
        for bar in root.findall(".//svg:rect", _SVG_NS):
            panels.setdefault(float(bar.attrib["x"]), []).append(bar)
        measure, cost, seconds = [sorted(panels[x], key=lambda bar: float(bar.attrib["y"])) for x in sorted(panels)]
        full_width = max(float(bar.attrib["width"]) for bar in seconds)
        fractions = [float(bar.attrib["width"]) / full_width for bar in measure]
        for actual, expected in zip(fractions, (0.625, 0.75, 0.25, 0.75), strict=True):
            self.assertAlmostEqual(actual, expected, places=5)
        group = report["stages"][0]["parts"][0]["groups"][0]
        cost_x = float(cost[0].attrib["x"])
        cost_ranges = [line for line in root.findall(".//svg:line", _SVG_NS)
                       if cost_x <= float(line.attrib["x1"]) < float(seconds[0].attrib["x"])]
        self.assertEqual(len(cost_ranges), 1)
        line = cost_ranges[0]
        self.assertAlmostEqual(float(line.attrib["x1"]) - cost_x, float(cost[0].attrib["width"]))
        self.assertAlmostEqual(float(line.attrib["x2"]) - cost_x, full_width)
        self.assertAlmostEqual(float(cost[0].attrib["width"]) / full_width,
                               float(group["reference"]["cost"]["min"] / group["reference"]["cost"]["max"]), places=5)
        self.assertAlmostEqual(float(seconds[1].attrib["width"]) / float(seconds[0].attrib["width"]), 0.8)
        for bars, display in ((measure, "75% (6/8)"), (cost, "2,67 USD"), (seconds, "8 min 0 s")):
            bar = bars[1].attrib
            x, y = float(bar["x"]), float(bar["y"])
            self.assertTrue(any(label.text == display and y <= float(label.attrib["y"]) <= y + float(bar["height"])
                                and x + float(bar["width"]) <= float(label.attrib["x"])
                                for label in labels),
                            f"Missing reading next to Beta's bar: {display}")

    def test_svg_rating_is_closer_to_its_model_than_to_the_next(self) -> None:
        _, charts = render_comparison(self.planning_report())
        root = ET.fromstring(charts["planning-1"])
        model_labels = [label for label in root.findall("svg:text", _SVG_NS) if label.attrib.get("x") == "12"]
        self.assertEqual([label.text for label in model_labels],
                         ["Alfa", "używany dziś", "Beta", "lepiej", "Gamma", "gorzej", "Epsilon", "podobnie"])
        baselines = {label.text: int(label.attrib["y"]) for label in model_labels}
        self.assertGreater(baselines["gorzej"], baselines["Gamma"])
        self.assertLess(baselines["gorzej"] - baselines["Gamma"], baselines["Epsilon"] - baselines["gorzej"])

    def test_svg_draws_zero_width_for_zero_and_only_text_for_missing_cost(self) -> None:
        stage = self.definition["stages"][0]
        stage["lineup"].append({"model": "beta", "note": None})
        part = stage["parts"][0]
        part["measures"] = MEASURES
        series = Series(runs("++++++++", 0, 600), runs("--------", 0, 480), work="plan", cases=CASES)
        self.add_series(part, series)
        _, charts = render_comparison(self.report())
        root = ET.fromstring(charts["planning"])
        bars = root.findall(".//svg:rect", _SVG_NS)
        by_panel: dict[float, list[ET.Element]] = {}
        for bar in bars:
            by_panel.setdefault(float(bar.attrib["x"]), []).append(bar)

        _, costs, _ = sorted(by_panel)
        cost_bar, = by_panel[costs]
        self.assertEqual(float(cost_bar.attrib["width"]), 0)
        self.assertIn("brak udanych prób", "".join(root.itertext()))

    def test_tested_and_untested_configurations_share_one_section(self) -> None:
        experiments = example_experiments()
        before, after = experiments["experiment.json"], experiments["experiment-candidate.json"]
        selectors = dict.fromkeys(role["model"] for profile in (before, after) for role in profile["roles"].values())
        self.definition["models"].extend(
            {"id": f"profile-model-{i}", "name": f"Model {i}", "vendor": "north", "selectors": [selector]}
            for i, selector in enumerate(selectors)
        )
        name = "Zestaw A <test> z rozszerzonym doborem modeli do planowania i przeglądu zmian"
        tested = {"id": "tested", "name": name, "description": "Opis zestawu A.", "series": []}
        untested = {"id": "untested", "name": "Zestaw B", "description": "Opis zestawu B.", "series": []}
        self.definition["configurations"].update(items=[tested, untested], measures=MEASURES)
        series = Series(runs("+++++---", 3, 600), runs("++++++++", 2, 480), work="card", cases=CASES,
                        comparison="configuration", experiments=(before, after))
        self.add_series(tested, series)
        page, charts = render_comparison(self.report())
        configs = _section(page, "konfiguracje")
        self.assertIn("Wynik dotyczy całego zestawu, a nie pojedynczego modelu.", configs)
        self.assertIn(f"<dt>{escape(name)}</dt><dd>Opis zestawu A.</dd>", configs)
        self.assertIn("<dt>Zestaw B</dt><dd>Opis zestawu B.</dd>", configs)
        self.assertIn("W skrócie", configs)
        self.assertIn("<dt>Kto wypadł najlepiej?</dt><dd>Zestaw A", configs)
        headings, *rows = _Tables(page).first("konfiguracje")
        self.assertEqual(headings[:2], ["Konfiguracja", "Ocena"])
        self.assertEqual([row[:2] for row in rows],
                         [["Obecny zestaw", "używany dziś"], [name, "lepiej"], ["Zestaw B", "nie testowano"]])
        self.assertIn(charts["configurations"], configs)
        chart = ET.fromstring(charts["configurations"])
        label, = (text for text in chart.findall("svg:text", _SVG_NS) if text.get("aria-label") == name)
        first, second = label.findall("svg:tspan", _SVG_NS)
        self.assertTrue(first.text.startswith("Zestaw A <test>"))
        self.assertTrue(second.text.endswith("…"))
        self.assertTrue(all(selector not in page for selector in selectors))

    def test_stage_without_series_still_identifies_the_current_model(self) -> None:
        stage = next(stage for stage in self.definition["stages"] if stage["id"] == "coding")
        stage["lineup"].append({"model": "beta", "note": None})
        page, _ = render_comparison(self.report())
        _, *rows = _Tables(page).first("etap-coding")
        statuses = {row[0]: row[2] for row in rows}
        self.assertEqual(statuses, {"Alfa": "używany dziś · nie testowano", "Beta": "nie testowano"})

    def test_renders_definition_without_series_configurations_or_pilots(self) -> None:
        gap = "Całe konfiguracje sprawdzimy po porównaniu pojedynczych etapów."
        self.definition["configurations"]["gap"] = gap
        page, charts = render_comparison(self.report())
        self.assertFalse(charts)
        configs = _section(page, "konfiguracje")
        self.assertIn("Nie testowano jeszcze całych konfiguracji.", configs)
        self.assertIn(gap, configs)
        self.assertIn("Nie ma jeszcze wyników pilota.", _section(page, "pilot"))
        self.assertIn("<dt>Dostawca</dt><dd>firma, od której pochodzi model.</dd>", _section(page, "slowniczek"))
        headings, *models = _Tables(page).first("slowniczek")
        self.assertEqual(headings, ["Model", "Dostawca", "Producent"])
        self.assertIn(["Alfa", "Północ", "Firma Północ"], models)
        self.assertIn(["Beta", "Południe", "Firma Południe"], models)
        self.assertNotIn("<figure", page)

    def test_screen_styles_keep_the_comparison_matrix_readable(self) -> None:
        page, _ = render_comparison(self.report())
        css = page.split("<style>", 1)[1].split("</style>", 1)[0]
        common, screen, _ = re.split(r"@media\s+(?:screen|print)\s*\{", css)
        base = _styles(common)
        self.assertEqual(base[".nowrap"]["white-space"], "nowrap")
        self.assertEqual(base[".trial-counts li"]["white-space"], "nowrap")
        self.assertEqual(base["html"]["font-size"].replace(" ", ""), "clamp(18px,1.15vw,24px)")
        self.assertEqual(base["main"]["max-width"], "100rem")
        self.assertEqual(base[".matrix"]["table-layout"], "fixed")
        self.assertIn("border-top", base[".model+.model"])
        self.assertIn(base[".status"]["background"], ("#fff", "#ffffff", "white"))
        self.assertEqual([base[f".{rating}"]["color"] for rating in
                          ("better", "same", "worse", "insufficient", "untested")],
                         ["#006750", "#3d4f63", "#a62315", "#805100", "#5b6675"])

        rules = _styles(screen)
        self.assertEqual(rules[".matrix th:first-child"]["position"], "sticky")
        self.assertEqual(rules[".matrix th:first-child"]["left"], "0")
        self.assertEqual(rules[".table-wrap"]["overflow-x"], "auto")

    def test_print_styles_keep_report_content_together(self) -> None:
        page, _ = render_comparison(self.report())
        css = page.split("<style>", 1)[1].split("</style>", 1)[0]
        printing = re.split(r"@media\s+print\s*\{", css)[1]
        self.assertEqual(_styles(css)["@page"], {"size": "A4 landscape", "margin": "10mm"})

        rules = _styles(printing)
        self.assertEqual(rules["*"]["print-color-adjust"], "exact")
        self.assertEqual(rules["main>section+section"]["break-before"], "page")
        self.assertEqual(rules["nav"]["display"], "none")
        self.assertEqual(rules[".table-wrap"]["overflow"], "visible")
        self.assertEqual(rules["table"]["font-size"], "9pt")
        self.assertEqual(rules["table"]["min-width"], "0")
        self.assertEqual(rules["thead"]["display"], "table-header-group")
        self.assertEqual(rules["thead"]["break-after"], "avoid")
        for selector in ("tr", "figure", ".summary"):
            self.assertEqual(rules.get(selector, {}).get("break-inside"), "avoid", selector)
        self.assertEqual(rules.get("dt", {}).get("break-after"), "avoid")
