import re
import tempfile
import unittest
from copy import deepcopy
from decimal import Decimal
from html import unescape
from pathlib import Path

from av_eval_examples import generate
from eval_contract import freeze, loads
from eval_page import amount, elapsed, metric_value, render_page
from eval_result import build_result
from test_av_eval_baseline import comparison_bundle, registered_comparison
from test_av_eval_budget import offer
from test_av_eval_cli import Tables
from test_av_eval_contract import STAMP
from test_av_eval_scope import estimate, host_deviation, pull, scope


def _example_result(*series_ids: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        generate(root)
        result = loads((root / "report/result.json").read_bytes())
    by_id = {entry["series_id"]: entry for entry in result["series"]}
    return dict(result, series=[by_id[sid] for sid in series_ids])


def _render(
    result: dict, scope: dict | None = None, *, estimates: dict[str, dict] | None = None,
    previous: list[dict] | None = None,
) -> tuple[str, str]:
    return render_page(
        result, scope=scope, estimates=estimates or {}, previous=previous or [], skipped=[],
        report_id="AVR-example", result_sha="a" * 64, source_html="",
    )


class NumberTests(unittest.TestCase):
    def test_rounding_and_units(self) -> None:
        for actual, expected in (
            (amount(Decimal("0.00415")), "0,0042 USD"),
            (amount(Decimal("1234.495")), "1\u00a0234,50 USD"),
            (amount(Decimal("-2.125")), "−2,13 USD"),
            (elapsed(Decimal("59.96")), "1 min 0 s"),
            (elapsed(Decimal("3599.6")), "1 h 00 min"),
            (metric_value({"value": Decimal("0.75"), "numerator": 6, "denominator": 8}, "fraction"),
             "75% (6/8)"),
            (metric_value({"value": Decimal("0.75"), "numerator": Decimal("1.5"), "denominator": 2}, "fraction"),
             "75% (1,5/2)"),
            (metric_value({"value": Decimal("0.75"), "numerator": 1500, "denominator": 2000}, "fraction"),
             "75% (1\u00a0500/2\u00a0000)"),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(actual, expected)


class PageTests(unittest.TestCase):
    def real_result(self) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            registry, catalog, profile, plan = registered_comparison()
            frozen = freeze(catalog, profile, dict(plan, level="L2", series_id="improvement"), STAMP)
            return build_result(comparison_bundle(root, frozen), {"r": root}, None, registry=registry)

    def test_baseline_gaps_explain_what_changed_and_how_to_continue(self) -> None:
        result = _example_result("improvement")
        entry, = result["series"]
        for code, reason, action in (
            ("missing_baseline", "Brak zatwierdzonej bazy", "Zatwierdź bazę dla tej roli"),
            (
                "superseded_baseline", "Ta baza już nie obowiązuje",
                "Porównaj z obowiązującą bazą dla tej roli, a jeśli jej nie ma, zatwierdź nową",
            ),
            ("grader_changed", "Zmienił się oceniający lub wersja testów", "Zatwierdź nową bazę dla tego oceniającego"),
            ("metric_profile_changed", "Zmienił się profil metryk", "Użyj profilu metryk z bazy"),
            ("experiment_changed", "Zmienił się profil eksperymentu bazy", "Przywróć ustawienia eksperymentu z bazy"),
            ("missing_experiment", "W planie brakuje profili eksperymentu", "Zamroź plan z profilami obu wariantów"),
            ("baseline_mismatch", "Warunki planu nie zgadzają się z bazą", "Zamroź plan na warunkach z bazy"),
            ("cases_changed", "Zestaw przypadków lub powtórek nie zgadza się z bazą", "Użyj przypadków i powtórek z bazy"),
            ("insufficient_data", "Za mało powtórek wobec zatwierdzonej bazy", "Uruchom brakujące powtórki z planu bazy"),
            ("threshold_mismatch", "Reguły lub progi nie zgadzają się z bazą", "Użyj reguł i progów z zatwierdzonej bazy"),
        ):
            with self.subTest(code=code):
                series = dict(entry, verdict="INCOMPLETE", comparable=False, release="undetermined",
                              reasons=[{"code": code, "field": "plan"}], rule_results=[])
                summary, page = _render(dict(result, series=[series]))
                for text in (summary, page):
                    self.assertIn(f"{reason} ({code})", text)
                    self.assertIn(action, text)

    def test_synthetic_series_without_profile_points_to_profile_not_registry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            registry, catalog, profile, plan = registered_comparison()
            bundle = comparison_bundle(root, freeze(catalog, profile, plan, STAMP))
            bundle["synthetic"] = True
            result = build_result(bundle, {"r": root}, registry=registry)

        summary, page = _render(result)
        for report in (summary, page):
            self.assertIn("albo podaj jej profil.", report)
            self.assertNotIn("Zatwierdź bazę dla tej roli", report)

    def test_approved_baseline_with_no_attempts_explains_which_runs_are_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            registry, catalog, profile, plan = registered_comparison()
            bundle = comparison_bundle(root, freeze(catalog, profile, plan, STAMP))
            series, = bundle["series"]
            series["sources"] = [
                ref for ref in series["sources"]
                if loads((root / ref["path"]).read_bytes())["arm"] == "candidate"
            ]
            result = build_result(bundle, {"r": root}, None, registry=registry)

        entry, = result["series"]
        self.assertEqual(entry["verdict"], "INCOMPLETE")
        self.assertIsNotNone(entry["baseline"])
        summary, page = _render(result)
        for report in (summary, page):
            self.assertIn("Brakuje pomiarów wariantu bazowego (missing_baseline)", report)
            self.assertIn("Uruchom brakujące powtórki wariantu bazowego.", report)

    def test_quality_header_and_detail_agree_on_an_approved_unfinished_rate_threshold(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            registry, catalog, profile, plan = registered_comparison(max_attempts=3, unfinished_threshold=0.5)
            bundle = comparison_bundle(root, freeze(catalog, profile, plan, STAMP), retry_candidate=True)
            result = build_result(bundle, {"r": root}, None, registry=registry)

        entry, = result["series"]
        self.assertEqual(entry["verdict"], "PASS")
        summary, page = _render(result)
        header = page.split('<section id="s-1">', 1)[0]
        for report in (summary, header):
            self.assertIn("nieukończone próby 0 → 1", report)
            self.assertNotIn("bez ustalonego progu", report)
        self.assertIn("Próg nieukończonych powtórek jest w tabeli metryk.", page)
        self.assertNotIn("Niezawodność pokazujemy bez ustalonego progu.", page)

    def test_first_screen_and_summary_share_four_complete_answers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            generate(root)
            page = (root / "report/report.html").read_text()
            summary = (root / "report/summary.txt").read_text()
        cards = re.findall(r'<article class="card">(.*?)</article>', page, re.S)
        blocks = [
            [unescape(line) for line in re.findall(r'<(?:h2|p|li)(?: [^>]*)?>(.*?)</(?:h2|p|li)>', card)]
            for card in cards
        ]
        questions = [
            "Czy jest OK?", "Czy jest lepiej niż w bazie OMP?",
            "Ile kosztuje i jak długo trwa ta praca?", "Co dalej?",
        ]
        self.assertEqual([block[0] for block in blocks], questions)
        for block in blocks:
            self.assertLessEqual(len(block), 5)
            self.assertIn("\n".join(block), summary)

    def test_first_screen_keeps_failure_reason_and_combines_missing_forecasts(self) -> None:
        summary, page = _render(_example_result("cheaper-regression"))
        _, status, quality, _, next_step = summary.strip().split("\n\n")
        self.assertIn("Niespełniona reguła success_rate", status)
        self.assertIn("dozwolone pogorszenie:", status)
        self.assertNotIn("Niespełniona reguła", next_step)
        self.assertNotIn("Pogorszone przypadki:", next_step)
        self.assertIn("Brak wyceny i prognozy czasu.", next_step.splitlines())
        self.assertIn("<li>Brak wyceny i prognozy czasu.</li>", page)
        timestamp = "2026-01-02T00:00:10Z"
        self.assertIn(" · 2026-01-02 · ", quality)
        self.assertNotIn(timestamp, quality)
        self.assertIn(timestamp, page.split('<section id="s-1">', 1)[1])

    def test_harness_regression_names_versions_and_checks_compatibility(self) -> None:
        result = _example_result("cheaper-regression")
        plan = result["series"][0]["plan"]
        plan["variable"] = {"kind": "harness", "name": "omp"}
        plan["profile"]["baseline"]["harness_version"] = "19.4.0"
        plan["candidate"]["harness_version"] = "19.5.0"

        summary, page = _render(result)
        for report in (summary, page):
            self.assertIn("Wersja omp: 19.4.0 → 19.5.0", report)
            self.assertIn("Sprawdź zgodność z nową wersją OMP", report)

    def test_configuration_regression_does_not_blame_any_single_role(self) -> None:
        result = _example_result("cheaper-regression")
        result["series"][0]["plan"]["variable"] = {"kind": "configuration", "name": "roles"}

        summary, page = _render(result)
        for report in (summary, page):
            self.assertIn("Cała konfiguracja ról", report)
            self.assertIn("Popraw konfigurację ról jako całość", report)
            self.assertNotIn("Rola reviewer", report)
            self.assertNotIn("Popraw wskazaną rolę lub wtyczkę", report)
        detail = page.split('<section id="s-1">', 1)[1]
        self.assertIn("Wynik dotyczy całej konfiguracji, a nie pojedynczej roli.", detail)

    def test_decision_work_has_a_neutral_label_for_configuration_series(self) -> None:
        result = _example_result("cheaper-regression", "improvement")
        configuration, role = result["series"]
        configuration["plan"]["variable"] = {"kind": "configuration", "name": "roles"}
        for entry in (configuration, role):
            entry["plan"]["metric_profile"]["work_unit"] = "decision"

        _, page = _render(result)

        for series_id, label in (
            ("cheaper-regression", "Pojedyncza decyzja"),
            ("improvement", "Pojedyncza rola"),
        ):
            with self.subTest(series_id=series_id):
                self.assertIn(f"<h2>{series_id} · {label}</h2>", page)
                self.assertIn(f"<tr><td>{series_id}</td><td>{label}</td>", page)

    def test_terminal_stops_require_a_new_series(self) -> None:
        result = _example_result("interrupted", "stale-sha")
        interrupted, completed = result["series"]
        reasons = [reason for reason in interrupted["reasons"] if reason["code"] != "stopped"]
        stopped = [{"code": "stopped", "field": "stop_reason"}, *reasons]
        timed_out = [{"code": "time_limit", "field": "stop.time"}, *reasons]
        substituted = [{"code": "model_substituted", "field": "actual_models"}]
        terminal_detail = "tej próby nie można ponowić w tej serii"
        time_detail = "w tej serii nie da się przedłużyć limitu czasu"

        # The stale-SHA example already has a completed execution that cannot be compared.
        for entry, stop, issues, detail in (
            (interrupted, "model_substituted", stopped, terminal_detail),
            (interrupted, "billing_switched", stopped, terminal_detail),
            (interrupted, "time_limit", stopped, time_detail),
            (interrupted, None, timed_out, time_detail),
            (completed, None, substituted, terminal_detail),
        ):
            with self.subTest(stop=stop, reason=issues[0]["code"]):
                series = dict(entry, execution=dict(entry["execution"], stop_reason=stop), reasons=issues)
                summary, page = _render(dict(result, series=[series]))
                summary_card = summary.split("Co dalej?\n", 1)[1].split("\n\n", 1)[0]
                html_card = page.split("<h2>Co dalej?</h2>", 1)[1].split("</article>", 1)[0]
                for card in (summary_card, html_card):
                    self.assertIn("Zacznij nową serię", card)
                    self.assertIn(detail, card)
                    self.assertNotIn("wznowieniem serii", card)

    def test_host_deviation_requires_a_new_series_in_the_rendered_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result, snapshot = host_deviation(Path(tmp))
        entry, = result["series"]
        for stop in ("experiment_deviation", None):
            with self.subTest(stop=stop):
                entry["execution"]["stop_reason"] = stop
                summary, page = _render(result, estimates={"run": snapshot})
                step = summary.split("Co dalej?\n", 1)[1]
                reason = "Odpowiedzi modeli odbiegają od profilu eksperymentu (experiment_deviation)"
                self.assertIn(reason, summary.splitlines())
                self.assertIn(reason, page)
                self.assertIn("Zacznij nową serię", step)
                self.assertIn("tej próby nie można ponowić w tej serii", page)
                self.assertNotIn("przed wznowieniem serii", step)

    def test_package_readiness_requires_non_synthetic_evidence(self) -> None:
        result = self.real_result()
        entry, = result["series"]
        scope = {
            "package": {"name": "review", "version": "2"},
            "started_at": None, "reported_at": None,
            "pull_requests": [{
                "number": 62, "title": "Review prompt",
                "candidate_sha": entry["plan"]["candidate_sha"],
                "series": [entry["series_id"]],
            }],
            "requirements": [{"name": "CI", "state": "met", "detail": "OK"}],
        }
        readiness = "Gotowość do wydania: gotowa"
        for synthetic in (True, False):
            with self.subTest(synthetic=synthetic):
                summary, page = _render(dict(result, synthetic=synthetic), scope)
                if synthetic:
                    self.assertNotIn(readiness, summary)
                    self.assertNotIn(readiness, page)
                else:
                    self.assertIn(readiness, summary.splitlines())
                    self.assertIn(f"<p>{readiness}</p>", page)

    def test_package_focuses_the_failing_series_not_the_first_series(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            generate(root)
            result = loads((root / "report/result.json").read_bytes())
        passing, failing, *_ = result["series"]
        result["series"] = [passing, failing]
        pull = {
            "number": 62, "title": "Review prompt",
            "candidate_sha": failing["plan"]["candidate_sha"],
            "series": [passing["series_id"], failing["series_id"]],
        }
        scope = {
            "package": {"name": "review", "version": "2"},
            "started_at": None, "reported_at": None,
            "pull_requests": [pull],
            "requirements": [{"name": "CI", "state": "met", "detail": "OK"}],
        }
        for series_ids, blocker in (
            (pull["series"], "PR #62"),
            ([passing["series_id"]], failing["series_id"]),
        ):
            with self.subTest(blocker=blocker):
                pull["series"] = series_ids
                summary, page = render_page(
                    result, scope=scope, estimates={}, previous=[], skipped=[],
                    report_id="AVR-example", result_sha="a" * 64, source_html="",
                )
                quality = summary.split("Czy jest lepiej niż w bazie OMP?\n", 1)[1]
                self.assertIn("100% (2/2) → 50% (1/2) (−50 pkt proc.)", quality.split("\n\n")[0])
                self.assertIn("Gotowość do wydania: zablokowana", page)
                self.assertIn(blocker, summary.split("Co dalej?\n", 1)[1])

    def test_later_one_pair_series_needs_action_even_when_first_pr_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            generate(root)
            result = loads((root / "report/result.json").read_bytes())
        by_id = {entry["series_id"]: entry for entry in result["series"]}
        eligible, single = (by_id[sid] for sid in ("improvement", "single"))
        for entry in (eligible, single):
            entry["plan"]["level"] = "L2"
        result["series"] = [eligible, single]
        pulls = [
            {
                "number": number, "title": entry["series_id"],
                "candidate_sha": entry["plan"]["candidate_sha"],
                "series": [entry["series_id"]],
            }
            for number, entry in enumerate(result["series"], 1)
        ]
        for prs, readiness in (
            (pulls, "PR #2"),
            ([dict(pulls[0], series=["improvement", "single"])], "PR #1"),
            (pulls[:1], "seria spoza zakresu „single”"),
            (None, None),
        ):
            with self.subTest(readiness=readiness):
                scope = {
                    "package": {"name": "review", "version": "2"},
                    "started_at": None, "reported_at": None, "pull_requests": prs,
                    "requirements": [{"name": "CI", "state": "met", "detail": "OK"}],
                } if prs is not None else None
                summary, page = render_page(
                    result, scope=scope, estimates={}, previous=[], skipped=[],
                    report_id="AVR-example", result_sha="a" * 64, source_html="",
                )
                if readiness:
                    self.assertIn(f"Gotowość do wydania: zablokowana: {readiness}", summary)
                self.assertIn("Co dalej?\nZaplanuj co najmniej 2 pary.", summary)
                self.assertIn(">Zaplanuj co najmniej 2 pary.</p>", page)
                quality = summary.split("Czy jest lepiej niż w bazie OMP?\n", 1)[1].split("\n\n", 1)[0]
                self.assertIn("Seria single · ", quality)

    def test_unblocked_focus_uses_its_own_pr_or_outside_series(self) -> None:
        result = _example_result("improvement", "single")
        first, single = result["series"]
        first["plan"].update(candidate_id="cand-first", candidate_sha="a" * 40, level="L2")
        single["plan"].update(candidate_id="cand-single", candidate_sha="b" * 40, level="L2")
        first_pr = {
            "number": 1, "title": "First", "series": ["improvement"], "candidate_sha": "a" * 40,
        }
        second_pr = {
            "number": 2, "title": "Second", "series": ["single"], "candidate_sha": "b" * 40,
        }
        for entries, pulls, label in (
            ([first, single], [first_pr, second_pr], "PR #2: Second"),
            ([first, single], [first_pr], "Seria single"),
            ([single], [dict(first_pr, series=[], exempt="Docs"), second_pr], "PR #2: Second"),
        ):
            with self.subTest(pulls=pulls):
                summary, page = _render(dict(result, series=entries), {
                    "package": None, "pull_requests": pulls, "requirements": [],
                })
                candidate_line = f"{label} · cand-single · bbbbbbbbbbbb"
                action_line = f"{label} · Rola reviewer"
                self.assertIn(candidate_line, summary.split("\n\n")[1])
                self.assertIn(f"Co dalej?\nZaplanuj co najmniej 2 pary.\n{action_line}", summary)
                self.assertIn(f"<li>{candidate_line}</li>", page)
                self.assertIn(f"<li>{action_line}</li>", page)

    def test_scope_table_shows_missing_unassigned_and_outside_series(self) -> None:
        result = _example_result("improvement", "cheaper-regression")
        passing, failing = result["series"]
        failing["plan"]["level"] = "L2"
        priced = estimate(offer(series_id="planned-review", judging_per=None), [])
        priced["forecast"] = {"state": "estimated", "low_s": 60, "expected_s": 90, "high_s": 120}

        _, page = _render(result, scope(
            pull(62, "improvement", "planned-review", title="Review prompt",
                 candidate_sha=passing["plan"]["candidate_sha"]),
            pull(63, title="Permissions"),
        ), estimates={"planned-review": priced})

        section = page.split("<h2>Zakres</h2>", 1)[1].split("</section>", 1)[0]
        table = Tables()
        table.feed(section)
        headings = re.findall(r'<th scope="col">([^<]+)</th>', section)
        rows = {row[0]: dict(zip(headings, row)) for row in table.rows if row}
        missing = rows["PR #62: Review prompt · planned-review"]
        self.assertEqual(missing["Czy jest OK?"], "Brak danych")
        self.assertEqual(missing["Pomiary lub powód"], "brak wskazanej serii OMP")
        self.assertEqual(
            missing["Koszt brakujących prób"], "do 0,00 USD z API i 22,40 USD abonamentu według cennika",
        )
        self.assertEqual(missing["Prognoza czasu"], "oczekiwany czas: 1 min 30 s (1 min 0 s–2 min 0 s)")
        unassigned = rows["PR #63: Permissions"]
        self.assertEqual(unassigned["Czy jest OK?"], "Brak danych")
        self.assertEqual(unassigned["Pomiary lub powód"], "brak serii OMP")
        outside = rows["Poza zakresem · cheaper-regression"]
        self.assertEqual(outside["Czy jest OK?"], "Do poprawy")
        self.assertEqual(outside["Jakość"], "Gorzej")
        card = page.split("<h2>Co dalej?</h2>", 1)[1].split("</article>", 1)[0]
        self.assertIn("Popraw wskazaną rolę lub wtyczkę", card)
        self.assertIn("Seria cheaper-regression", card)

    def test_scope_requirements_drive_readiness_and_next_action(self) -> None:
        result = self.real_result()
        entry, = result["series"]
        pr = pull(62, "improvement", candidate_sha=entry["plan"]["candidate_sha"])
        for state, label, detail, readiness, action in (
            (
                "unmet", "niespełnione", "Brakuje jednego sprawdzenia.",
                "Gotowość do wydania: zablokowana: wymaganie „CI”",
                "Spełnij wymaganie „CI” i zbuduj raport ponownie.",
            ),
            (
                "unknown", "nie sprawdzono", "Nie ma wyniku CI.", None,
                "Sprawdź wymaganie „CI” i zapisz wynik w zakresie.",
            ),
        ):
            with self.subTest(state=state):
                summary, page = _render(result, scope(
                    pr, requirements=[{"name": "CI", "state": state, "detail": detail}],
                ))
                header = page.split("<header>", 1)[1].split("</header>", 1)[0]
                if readiness is None:
                    self.assertNotIn("Gotowość do wydania:", header)
                    self.assertNotIn("Gotowość do wydania:", summary)
                else:
                    self.assertIn(f"<p>{readiness}</p>", header)
                    self.assertIn(readiness, summary.splitlines())
                section = page.split("<h2>Zakres</h2>", 1)[1].split("</section>", 1)[0]
                self.assertIn(f"<li>CI: {label} · {detail}</li>", section)
                card = page.split("<h2>Co dalej?</h2>", 1)[1].split("</article>", 1)[0]
                self.assertIn(f">{action}</p>", card)
                self.assertIn(f"<li>{detail}</li>", card)

    def test_stale_passing_series_is_not_counted_as_a_comparison(self) -> None:
        result = _example_result("improvement", "zero-baseline")
        stale, unchanged = result["series"]
        for entry in (stale, unchanged):
            entry["rule_results"].append({
                "metric": "wait_s", "decision": "pass", "scope": "informational",
                "max_regression": 1,
            })
        summary, page = _render(result, {
            "package": None,
            "pull_requests": [
                {"number": 1, "title": "Stale", "series": ["improvement"], "candidate_sha": "0" * 40},
                {"number": 2, "title": "Current", "series": ["zero-baseline"],
                 "candidate_sha": unchanged["plan"]["candidate_sha"]},
            ],
            "requirements": [],
        })
        tables = Tables()
        tables.feed(page)
        stale_row, = [row for row in tables.rows if row and row[0].startswith("PR #1:")]
        self.assertEqual(stale_row[3:5], [
            "Nie da się porównać", "Kosztu nie porównujemy; czasu nie porównujemy",
        ])
        self.assertIn(
            "Czy jest lepiej niż w bazie OMP?\nNie da się porównać\n"
            "Bez istotnej zmiany 1 · Nie da się porównać 1\n",
            summary,
        )
        self.assertIn("szybciej 0 · wolniej 0 · bez istotnej zmiany 1 · bez porównania 1", summary)
        anchor = tables.links[0].removeprefix("#")
        detail = page.split(f'<section id="{anchor}">', 1)[1]
        self.assertIn(
            f"<p>{stale_row[2]} · {stale_row[3]}: seria sprawdzała inne SHA niż wskazane w zakresie.</p>",
            detail.split("<details>", 1)[0],
        )
        quality = detail.split("<summary>Jakość i niezawodność</summary>", 1)[1].split("</details>", 1)[0]
        work = detail.split("<summary>Koszt i czas pracy</summary>", 1)[1].split("</details>", 1)[0]
        self.assertIn("<td>50% (1/2)</td><td>100% (2/2)</td>", quality)
        self.assertIn("<td>3,00 USD</td><td>3,00 USD</td>", work)
        self.assertIn("<td>8,0 s</td><td>8,0 s</td>", work)
        self.assertNotIn("<th scope=\"col\">Zmiana</th>", quality + work)

    def test_stale_series_history_withholds_only_the_current_changes(self) -> None:
        result = _example_result("improvement")
        previous = deepcopy(result)
        previous["series"][0].update(series_id="earlier")
        _, page = _render(result, {
            "package": None, "requirements": [],
            "pull_requests": [{
                "number": 1, "title": "A newer revision", "series": ["improvement"],
                "candidate_sha": "0" * 40,
            }],
        }, previous=[previous])
        detail = page.split("<summary>Historia</summary>", 1)[1].split("</details>", 1)[0]
        table = Tables()
        table.feed(detail)
        earlier, current = [row for row in table.rows if row]
        self.assertIn("50% (1/2) → 100% (2/2) (+50 pkt proc.)", earlier[4])
        self.assertIn("50% (1/2) → 100% (2/2)", current[4])
        self.assertNotIn("pkt proc.", current[4])
        self.assertIn("3,00 USD → 3,00 USD", current)
        self.assertIn("8,0 s → 8,0 s", current)
        self.assertIn("seria sprawdzała inne SHA niż wskazane w zakresie (stale_sha)", current)

    def test_shorter_review_without_successes_explains_why_not_counted_as_faster(self) -> None:
        result = _example_result("no-successes")
        for attempt in result["series"][0]["execution"]["attempts"]:
            if attempt["arm"] == "candidate":
                end = "04" if attempt["repetition_id"] == "1" else "06"
                attempt["ended_at"] = attempt["visible_at"] = f"2026-01-02T00:00:{end}Z"
        summary, page = _render(result)
        cost_card = "Ile kosztuje i jak długo trwa ta praca?"
        summary = summary.split(cost_card, 1)[1].split("\n\n", 1)[0]
        page = page.split(cost_card, 1)[1].split("</article>", 1)[0]
        for view in (summary, page):
            self.assertIn("czasu nie liczymy jako przyspieszenia", view)
            self.assertIn("8,0 s → 4,0 s (−4,0 s, −50%)", view)
        self.assertIn("brak sukcesów", summary.splitlines())
        self.assertIn("<li>brak sukcesów</li>", page)

    def test_no_model_cost_is_not_shown_as_a_missing_measurement(self) -> None:
        result = _example_result("improvement")
        entry, = result["series"]
        for attempt in entry["execution"]["attempts"]:
            attempt.update(model_status="not_applicable", charges=[])
        summary, page = _render(result, {
            "package": None, "requirements": [],
            "pull_requests": [{
                "number": 1, "title": "Offline review", "series": ["improvement"],
                "candidate_sha": entry["plan"]["candidate_sha"],
            }],
        })

        label = "Koszt za przegląd PR-a"
        self.assertIn("\nBez kosztu modelu; ", summary)
        self.assertIn(f"{label}: bez kosztu modelu\n", summary)
        scope = page.split("<h2>Zakres</h2>", 1)[1].split("</section>", 1)[0]
        self.assertIn(f"{label}: bez kosztu modelu", scope)
        detail = page.split("<summary>Koszt i czas pracy</summary>", 1)[1].split("</details>", 1)[0]
        table = Tables()
        table.feed(detail)
        cost_row, = [row for row in table.rows if row and row[0] == label]
        self.assertIn("bez kosztu modelu", cost_row)
        self.assertNotIn("brak pomiaru kosztu", cost_row)

    def test_model_free_history_does_not_report_missing_cost(self) -> None:
        result = _example_result("improvement")
        for attempt in result["series"][0]["execution"]["attempts"]:
            attempt.update(model_status="not_applicable", charges=[])
        previous = deepcopy(result)
        previous["series"][0]["series_id"] = "earlier"
        _, page = _render(result, previous=[previous])

        detail = page.split("<summary>Historia</summary>", 1)[1].split("</details>", 1)[0]
        table = Tables()
        table.feed(detail)
        self.assertEqual([row[5] for row in table.rows if row], ["bez kosztu modelu"] * 2)

    def test_unassessed_differences_count_as_measured_comparisons(self) -> None:
        summary, _ = _render(_example_result("cheaper-regression", "zero-baseline"))
        self.assertIn(
            "Osobno dla każdej roli\n"
            "taniej 0 · drożej 0 · bez istotnej zmiany 0 · bez progu 2 · bez porównania 0\n"
            "szybciej 0 · wolniej 0 · bez istotnej zmiany 0 · bez progu 2 · bez porównania 0",
            summary,
        )

    def test_efficiency_summary_groups_by_series_for_configuration_comparison(self) -> None:
        result = _example_result("cheaper-regression", "zero-baseline")
        result["series"][0]["plan"]["variable"] = {"kind": "configuration", "name": "roles"}

        summary, _ = _render(result)
        self.assertIn("Osobno dla każdej serii", summary)
        self.assertNotIn("Osobno dla każdej roli", summary)

    def test_partial_time_measurement_displays_sample_coverage(self) -> None:
        result = _example_result("improvement")
        attempts = result["series"][0]["execution"]["attempts"]
        second, = [row for row in attempts if row["arm"] == "candidate" and row["repetition_id"] == "2"]
        second["visible_at"] = None
        summary, page = _render(result)
        self.assertIn("brak pomiaru czasu", summary)
        self.assertIn("Czas od zlecenia do raportu: 8,0 s → 10,0 s (pomiar 1 z 2)", summary)
        self.assertIn("<td>10,0 s (pomiar 1 z 2)</td>", page)
