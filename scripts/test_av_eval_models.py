import unittest
from collections.abc import Callable
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from av_eval_examples import example_experiments, save
from av_eval_report_examples import (
    CLAUDE_CONTROL,
    ROOT_NAME,
    START,
    Series,
    example_bundle,
    example_profile,
    example_series,
    runs,
)
from eval_baseline import approve, comparison_profile, comparison_rules
from eval_contract import Invalid, digest, encode, freeze, loads
from eval_models import COST_UNITS, build_comparison, row_differences, validate_definition
from eval_result import build_result
from eval_select import WORK_KINDS
from test_av_eval_baseline import REPLACED, comparison_bundle, registered_comparison
from test_av_eval_contract import STAMP, configured_arm


FieldPath = tuple[str | int, ...]


def definition() -> dict:
    return {
        "kind": "model_report",
        "schema_version": 1,
        "title": "Porównanie modeli",
        "date": "2028-02-29",
        "synthetic": True,
        "approval": None,
        "vendors": [
            {"id": "north", "name": "Północ", "producer": "Firma Północ"},
            {"id": "south", "name": "Południe", "producer": "Firma Południe"},
        ],
        "models": [
            {"id": "alpha", "name": "Alfa", "vendor": "north", "selectors": ["demo/alpha"]},
            {"id": "beta", "name": "Beta", "vendor": "south", "selectors": ["demo/beta"]},
        ],
        "stages": [
            {
                "id": stage,
                "example": None,
                "success": "Działa zgodnie z opisem.",
                "checked_by": [],
                "typical_error": None,
                "current": "alpha",
                "lineup": [{"model": "alpha", "note": None}],
                "parts": [{"name": None, "gap": None, "measures": {}, "series": []}],
            }
            for stage in (
                "planning", "plan_check", "coding", "code_review", "findings_check",
                "test_planning", "app_testing", "coordination",
            )
        ],
        "configurations": {"gap": None, "measures": {}, "items": []},
        "pilots": [],
    }


def with_sources() -> dict:
    doc = definition()
    doc["approval"] = {"date": "2028-02-28", "ref": "AVH-128"}
    doc["stages"][0]["checked_by"] = ["test", "person", "model"]
    doc["stages"][0]["parts"][0]["series"] = [{"result": "demo", "series_id": "plan-a"}]
    doc["configurations"]["items"] = [
        {
            "id": "config-a",
            "name": "Zestaw A",
            "description": "Jeden dostawca.",
            "series": [{"result": "demo", "series_id": "config-a"}],
        }
    ]
    doc["pilots"] = [
        {
            "name": "Pilot",
            "root": "eval",
            "decisions": "pilot/decisions.json",
            "trials": ["pilot/trials.jsonl"],
        }
    ]
    return doc


def field_name(path: FieldPath) -> str:
    return "model_report" + "".join(f"[{key}]" if isinstance(key, int) else f".{key}" for key in path)


def at(doc: dict, path: FieldPath) -> dict | list:
    node: dict | list = doc
    for key in path:
        if isinstance(key, int):
            assert isinstance(node, list)
            node = node[key]
        else:
            assert isinstance(node, dict)
            node = node[key]
    return node


class DefinitionTests(unittest.TestCase):
    def assert_invalid(self, doc: dict, code: str, field: FieldPath) -> None:
        with self.assertRaises(Invalid) as failure:
            validate_definition(doc)
        self.assertEqual(failure.exception.issue, {"code": code, "field": field_name(field)})

    def test_valid_definition_preserves_catalog_and_stage_order(self) -> None:
        for doc in (definition(), with_sources() | {"synthetic": False}):
            with self.subTest(has_sources=bool(doc["pilots"])):
                before = deepcopy(doc)
                validate_definition(doc)
                self.assertEqual(doc, before)

    def test_two_models_from_one_vendor_can_share_a_lineup(self) -> None:
        doc = definition()
        doc["models"][1].update(vendor="north", name="B" * 24)
        doc["models"][1]["selectors"].append("alt/beta")
        lineup = doc["stages"][0]["lineup"]
        lineup.insert(0, {"model": "beta", "note": "Czeka na wynik pilota."})
        validate_definition(doc)
        self.assertEqual([entry["model"] for entry in lineup], ["beta", "alpha"])

    def test_two_parts_can_reference_independent_series(self) -> None:
        doc = definition()
        parts = doc["stages"][6]["parts"]
        parts[:] = [
            {
                "name": name,
                "gap": None,
                "measures": {"success_rate": measure},
                "series": [{"result": result, "series_id": "run-1", "label": "Seria główna"}],
            }
            for name, measure, result in (
                ("Testy API", "udane próby API", "api"),
                ("Testy strony", "udane próby strony", "web"),
            )
        ]
        before = deepcopy(parts)
        validate_definition(doc)
        self.assertEqual(doc["stages"][6]["parts"], before)

    def test_missing_fields_have_precise_paths(self) -> None:
        for path in (
            ("kind",), ("schema_version",), ("approval",), ("approval", "ref"),
            ("vendors", 0, "producer"), ("models", 0, "selectors"),
            ("stages", 0, "typical_error"), ("stages", 0, "checked_by"),
            ("stages", 0, "lineup", 0, "note"), ("stages", 0, "parts", 0, "name"),
            ("stages", 0, "parts", 0, "series", 0, "series_id"),
            ("configurations", "items", 0, "description"),
            ("pilots", 0, "root"), ("pilots", 0, "trials"),
        ):
            with self.subTest(path=path):
                doc = with_sources()
                record = at(doc, path[:-1])
                assert isinstance(record, dict)
                del record[path[-1]]
                self.assert_invalid(doc, "missing_field", path)

    def test_unknown_fields_are_rejected_at_each_record(self) -> None:
        for path in (
            (), ("approval",), ("vendors", 0), ("models", 0), ("stages", 0),
            ("stages", 0, "lineup", 0), ("stages", 0, "parts", 0),
            ("stages", 0, "parts", 0, "series", 0),
            ("configurations",), ("configurations", "items", 0), ("pilots", 0),
        ):
            with self.subTest(path=path):
                doc = with_sources()
                record = at(doc, path)
                assert isinstance(record, dict)
                record["unexpected"] = True
                self.assert_invalid(doc, "unexpected_field", path)

    def test_missing_stages_are_distinct_from_wrong_type(self) -> None:
        for size in (0, 7):
            with self.subTest(size=size):
                doc = definition()
                del doc["stages"][size:]
                self.assert_invalid(doc, "missing_field", ("stages",))

    def test_invalid_values_report_the_field(self) -> None:
        for path, value in (
            (("kind",), "model_comparison"),
            (("title",), "  "),
            (("synthetic",), 1),
            (("date",), "2028-02-30"),
            (("date",), "20280229"),
            (("approval", "date"), "2028-02-28T00:00:00Z"),
            (("approval", "ref"), None),
            (("vendors",), []),
            (("vendors", 0, "id"), "North"),
            (("models",), []),
            (("models", 0, "id"), "alpha_v1"),
            (("models", 0, "name"), "X" * 25),
            (("models", 0, "vendor"), "absent"),
            (("models", 0, "selectors"), []),
            (("models", 0, "selectors", 0), " "),
            (("stages",), {}),
            (("stages", 0, "id"), "unknown"),
            (("stages", 0, "example"), 42),
            (("stages", 0, "success"), ""),
            (("stages", 0, "typical_error"), []),
            (("stages", 0, "checked_by", 0), "agent"),
            (("stages", 0, "current"), "beta"),
            (("stages", 0, "lineup"), []),
            (("stages", 0, "lineup", 0, "model"), "absent"),
            (("stages", 0, "lineup", 0, "note"), True),
            (("stages", 0, "parts"), []),
            (("stages", 0, "parts", 0, "gap"), {}),
            (("stages", 0, "parts", 0, "measures"), []),
            (("stages", 0, "parts", 0, "series", 0, "result"), ""),
            (("configurations", "gap"), 42),
            (("configurations", "items", 0, "id"), "config/a"),
            (("configurations", "items", 0, "series"), None),
            (("pilots",), {}),
            (("pilots", 0, "trials"), []),
            (("pilots", 0, "trials", 0), None),
        ):
            with self.subTest(path=path, value=value):
                doc = with_sources()
                parent = at(doc, path[:-1])
                key = path[-1]
                if isinstance(parent, list):
                    assert isinstance(key, int)
                    parent[key] = value
                else:
                    parent[key] = value
                self.assert_invalid(doc, "invalid_field", path)

    def test_schema_version_must_be_integer_one(self) -> None:
        for version in (True, 2):
            with self.subTest(version=version):
                doc = definition() | {"schema_version": version}
                self.assert_invalid(doc, "unsupported_version", ("schema_version",))

    def test_measure_labels_and_present_series_labels_must_be_text(self) -> None:
        doc = with_sources()
        part = doc["stages"][0]["parts"][0]
        part["measures"] = {"success_rate": None}
        self.assert_invalid(doc, "invalid_field", ("stages", 0, "parts", 0, "measures", "success_rate"))
        part["measures"] = {"success_rate": "udane próby"}
        part["series"][0]["label"] = None
        self.assert_invalid(doc, "invalid_field", ("stages", 0, "parts", 0, "series", 0, "label"))

    def test_each_part_must_be_named_in_a_multi_part_stage(self) -> None:
        doc = definition()
        parts = doc["stages"][0]["parts"]
        parts.append(parts[0] | {"name": "Druga część"})
        self.assert_invalid(doc, "invalid_field", ("stages", 0, "parts", 0, "name"))

    def test_repeated_ids_are_reported_where_reused(self) -> None:
        for path, key in (
            (("vendors",), "id"), (("models",), "id"), (("stages",), "id"),
            (("stages", 0, "lineup"), "model"), (("configurations", "items"), "id"),
        ):
            with self.subTest(path=path):
                doc = with_sources()
                entries = at(doc, path)
                assert isinstance(entries, list)
                entries.append(deepcopy(entries[0]))
                self.assert_invalid(doc, "duplicate_id", (*path, len(entries) - 1, key))

    def test_duplicate_selectors_within_and_across_models(self) -> None:
        for index in (0, 1):
            with self.subTest(index=index):
                doc = definition()
                doc["models"][index]["selectors"].append("demo/alpha")
                self.assert_invalid(doc, "duplicate_id", ("models", index, "selectors", 1))

    def test_stage_rejects_duplicate_checkers_and_part_names(self) -> None:
        doc = with_sources()
        stage = doc["stages"][0]
        stage["checked_by"].append("test")
        self.assert_invalid(doc, "duplicate_id", ("stages", 0, "checked_by", 3))
        stage["checked_by"].pop()
        stage["parts"][0]["name"] = "Testy API"
        stage["parts"].append(deepcopy(stage["parts"][0]))
        self.assert_invalid(doc, "duplicate_id", ("stages", 0, "parts", 1, "name"))

    def test_cost_labels_cover_every_work_kind(self) -> None:
        self.assertEqual(COST_UNITS.keys(), WORK_KINDS.keys() | {"unknown"})


EMPTY_PILOTS = {"synthetic": None, "pilots": [], "results": []}
CASES = ("private-case-1", "private-case-2", "private-case-3", "private-case-4")
MEASURES = {
    "success_rate": "udane próby",
    "important_hits": "ważne trafienia",
    "unfinished_rate": "nieukończone próby",
}


class ComparisonTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.doc = definition()
        self.doc["models"][0]["selectors"].append("demo-a")
        self.add_models(("beta", "Beta", "south", "demo-b"), ("gamma", "Gamma", "north", "demo-c"),
                        ("delta", "Delta", "south", "demo-d"))
        self.stage = self.doc["stages"][0]
        self.stage["lineup"] = [{"model": model, "note": None} for model in ("alpha", "beta", "gamma", "delta")]
        self.part = self.stage["parts"][0]
        self.part["measures"] = MEASURES.copy()
        self.results: dict[str, dict] = {}
        self.sequence = 0

    def add_models(self, *models: tuple[str, str, str, str]) -> None:
        known = {model["id"]: model for model in self.doc["models"]}
        for mid, name, vendor, selector in models:
            if mid in known:
                known[mid]["selectors"].append(selector)
            else:
                self.doc["models"].append({"id": mid, "name": name, "vendor": vendor, "selectors": [selector]})

    def add_result(self, result: dict, part: dict | None = None) -> dict:
        entry = result["series"][0]
        name = f"result-{len(self.results)}"
        self.results[name] = loads(encode(result))
        section = self.part if part is None else part
        section["series"].append({"result": name, "series_id": entry["series_id"]})
        return self.results[name]["series"][0]

    def series(
        self, candidate: str = "demo-b", outcomes: str = "++++++++", *,
        before: str = "+++++---", cost: int = 6, baseline_cost: int = 4,
        baseline: str = "demo-a", baseline_id: str = "example-omp",
        part: dict | None = None, cases: tuple[str, ...] = CASES,
        transform: Callable[[dict, dict], None] | None = None, **kwargs: object,
    ) -> dict:
        settings = Series(runs(before, baseline_cost, 600), runs(outcomes, cost, 480), work="plan",
                          cases=cases, candidate_model=candidate, **kwargs)
        profile = example_profile(settings, baseline_model=baseline, baseline_id=baseline_id,
                                  experiment=settings.experiments[0] if settings.experiments else None)
        index = self.sequence
        self.sequence += 1
        sid = f"private-series-{index}"
        example = example_series(self.root, sid, settings, profile, START + timedelta(days=index))
        if transform is not None:
            draft = loads((self.root / sid / "plan.json").read_bytes())
            catalog = loads((self.root / sid / "catalog.json").read_bytes())
            original = loads((self.root / sid / "lock.json").read_bytes())
            transform(draft, profile)
            locked = freeze(catalog, profile, draft, original["frozen_at"])
            example["frozen_plan"] = save(self.root, sid + "/updated.lock.json", locked)
            for i, source in enumerate(example["sources"]):
                record = loads((self.root / source["path"]).read_bytes())
                record["plan_sha256"] = locked["plan_sha256"]
                arm = profile["baseline"] if record["arm"] == "baseline" else draft["candidate"]
                record["observed"].update(arm)
                record["observed"]["roles"] = [
                    dict(role, actual_models=[{"model": role["requested_model"], "reasoning": role["reasoning"]}])
                    for role in arm["roles"]
                ]
                source.update(save(self.root, f"{sid}/updated-attempt-{i}.json", record))
        return self.add_result(build_result(example_bundle([example]), {ROOT_NAME: self.root}, profile), part)

    def report(self, pilots: dict = EMPTY_PILOTS) -> dict:
        return build_comparison(self.doc, self.results, pilots,
                                result_sha256={name: digest(doc) for name, doc in self.results.items()})

    def compare_part(self) -> dict:
        return self.report()["stages"][0]["parts"][0]

    def assert_rejected(self, code: str, *, pilots: dict = EMPTY_PILOTS, field: str | None = None) -> None:
        with self.assertRaises(Invalid) as failure:
            self.report(pilots)
        self.assertEqual(failure.exception.issue["code"], code)
        if field is not None:
            self.assertTrue(failure.exception.issue["field"].endswith(field), failure.exception.issue)

    def test_ratings_vendor_cells_cost_and_confirmation(self) -> None:
        self.series()
        self.series("demo-c", "++------", cost=1)
        self.series("demo-d", "++++++--", cost=4)
        report = self.report()
        part = report["stages"][0]["parts"][0]
        summary = part["summary"]
        beta, gamma, _ = part["groups"][0]["entries"]
        self.assertEqual(beta["notes"], [])
        self.assertEqual(gamma["notes"], ["Zadania, które obecny model zawsze kończył poprawnie, a ten nie: 1"])
        self.assertEqual(summary["best"]["subject"]["model"], "beta")
        self.assertEqual(summary["worst"]["subject"]["model"], "gamma")
        self.assertEqual(summary["cost"]["delta"], Decimal(2))
        self.assertIn("o 2,00 USD więcej", summary["cost"]["text"])
        self.assertIn("Przewagę Beta trzeba potwierdzić drugą serią", " ".join(summary["unknown"]))
        cells = report["overview"][0]["cells"]
        self.assertEqual([(b["model"], b["rating"], b["current"]) for b in cells["north"]],
                         [("alpha", None, True), ("gamma", "worse", False)])
        self.assertEqual([(b["model"], b["rating"]) for b in cells["south"]], [("beta", "better"), ("delta", "same")])
        serialized = encode(report)
        for private in (*CASES, "private-series", "series_id", "synthetic instructions", "demo-b"):
            self.assertNotIn(private.encode(), serialized)

    def test_two_assessed_candidates_do_not_trigger_confirmation_warning(self) -> None:
        self.stage["lineup"].pop()
        self.series()
        self.series("demo-c", "++------")

        summary = self.compare_part()["summary"]
        self.assertEqual(summary["best"]["subject"]["model"], "beta")
        self.assertEqual(summary["unknown"], ["Wszystkie zaplanowane modele mają tu pełny wynik."])

    def test_reference_range_and_paired_cost_follow_latest_decisive_series(self) -> None:
        self.series(cost=6, baseline_cost=4, before="++++----")
        self.series(cost=9, baseline_cost=3, before="++++----")
        self.series(outcomes="+++t", cost=20, baseline_cost=8, before="++++----", stop="interrupted")
        part = self.compare_part()
        self.assertEqual([entry["rating"] for entry in part["groups"][0]["entries"]],
                         ["better", "better", "insufficient"])
        self.assertEqual(part["groups"][0]["reference"]["cost"]["min"], Decimal(6))
        self.assertEqual(part["groups"][0]["reference"]["cost"]["max"], Decimal(16))
        self.assertEqual(part["summary"]["cost"]["delta"], Decimal(3))
        self.assertIn("(z najnowszej serii)", part["summary"]["cost"]["text"])

    def test_reference_cost_does_not_mix_partial_and_complete_readings(self) -> None:
        self.series(before="+++", outcomes="+++t", baseline_cost=1, stop="interrupted")
        partial = self.compare_part()["groups"][0]["reference"]["cost"]
        self.assertIn("niepełna seria", partial["display"])

        self.series(before="++++----", baseline_cost=4)
        cost = self.compare_part()["groups"][0]["reference"]["cost"]
        self.assertEqual((cost["min"], cost["max"], cost["display"]), (Decimal(8), Decimal(8), "8,00 USD"))

    def test_partial_wait_samples_are_shown_in_entries_and_reference_ranges(self) -> None:
        def add_series(index: int, seconds: int, measured: int) -> None:
            settings = Series(
                runs("+" * measured, 4, seconds) + runs("+" * (8 - measured), 4, seconds, visible=False),
                runs("++", 6, 480) + runs("++++++", 6, 480, visible=False),
                work="plan", cases=CASES,
            )
            profile = example_profile(settings)
            example = example_series(self.root, f"waits-{index}", settings, profile, START + timedelta(days=index))
            self.add_result(build_result(example_bundle([example]), {ROOT_NAME: self.root}, profile))

        add_series(0, 600, 2)
        group = self.compare_part()["groups"][0]
        self.assertEqual(group["entries"][0]["time"]["display"], "8 min 0 s (pomiar 2 z 8)")
        self.assertEqual(group["reference"]["time"]["display"], "10 min 0 s (pomiar 2 z 8)")

        add_series(1, 780, 4)
        reference = self.compare_part()["groups"][0]["reference"]["time"]
        self.assertEqual(reference["display"], "10 min 0 s (pomiar 2 z 8)–13 min 0 s (pomiar 4 z 8)")

    def test_a_reused_execution_is_not_independent_confirmation(self) -> None:
        original = self.series()
        self.series("demo-c", "++------")
        self.series("demo-d", "++++++--")
        repeat = self.series()
        first = next(row for row in original["execution"]["attempts"] if row["arm"] == "candidate")
        copied = next(row for row in repeat["execution"]["attempts"] if row["arm"] == "candidate")
        evidence = self.results["result-0"]["evidence"]
        self.results["result-3"]["evidence"].update({ref: evidence[ref] for ref in first["evidence"].values()})
        copied["evidence"] = first["evidence"]
        self.assertIn("potwierdzić drugą serią", " ".join(self.compare_part()["summary"]["unknown"]))

    def test_incomplete_evidence_cannot_confirm_a_win(self) -> None:
        self.series()
        self.series("demo-c", "++------")
        self.series("demo-d", "++++++--")
        repeat = self.series()
        evidence = self.results["result-3"]["evidence"]
        attempt = next(row for row in repeat["execution"]["attempts"] if row["arm"] == "candidate")
        ref = attempt["evidence"]["execution"]
        warning = "Przewagę Beta trzeba potwierdzić drugą serią"
        self.assertNotIn(warning, " ".join(self.compare_part()["summary"]["unknown"]))

        proof = evidence.pop(ref)
        with self.subTest(evidence="missing entry"):
            self.assertIn(warning, " ".join(self.compare_part()["summary"]["unknown"]))
        for checksum in (None, "abcd", "z" * 64):
            with self.subTest(sha256=checksum):
                evidence[ref] = dict(proof, sha256=checksum)
                self.assertIn(warning, " ".join(self.compare_part()["summary"]["unknown"]))

    def test_insufficient_series_can_have_incomplete_evidence(self) -> None:
        self.series(outcomes="+++t", stop="interrupted")
        self.results["result-0"]["evidence"].clear()

        entry, = self.compare_part()["groups"][0]["entries"]
        self.assertEqual(entry["rating"], "insufficient")

    def test_interruption_does_not_confirm_a_win_or_replace_its_cost(self) -> None:
        self.series()
        self.series("demo-c", "++------", cost=1)
        self.series("demo-d", "++++++--")
        self.series(outcomes="+++t", cost=20, stop="interrupted")
        part = self.compare_part()
        interrupted = part["groups"][0]["entries"][-1]
        self.assertEqual(interrupted["reason"], "interrupted")
        self.assertEqual(interrupted["runs"]["unfinished"], 1)
        self.assertEqual(interrupted["notes"], ["Nieukończone uruchomienia: 1"])
        self.assertIn("oceniono 3 z 8 prób", interrupted["measure"]["display"])
        self.assertEqual(part["summary"]["cost"]["delta"], Decimal(2))
        self.assertIn("potwierdzić drugą serią", " ".join(part["summary"]["unknown"]))

    def test_mixed_rating_blocks_the_relevant_extreme(self) -> None:
        self.series()
        self.series(outcomes="++++++--")
        part = self.compare_part()
        self.assertIsNone(part["summary"]["best"]["subject"])
        self.assertIn("różne wyniki: lepiej, podobnie", " ".join(part["summary"]["unknown"]))
        self.series("demo-c", "++------")
        summary = self.compare_part()["summary"]
        self.assertIsNone(summary["best"]["subject"])
        self.assertEqual(summary["worst"]["subject"]["model"], "gamma")

    def test_all_insufficient_does_not_reward_the_current_model(self) -> None:
        self.series(outcomes="+++t", stop="interrupted")
        summary = self.compare_part()["summary"]
        self.assertIsNone(summary["best"]["subject"])
        self.assertIn("próbę przerwano", " ".join(summary["unknown"]))

    def test_one_assessed_pair_is_not_enough_to_rate_a_model(self) -> None:
        self.series(before="-", outcomes="+", cases=CASES[:1], repetitions=1)

        entry, = self.compare_part()["groups"][0]["entries"]
        self.assertEqual((entry["rating"], entry["reason"]), ("insufficient", "sample_too_small"))

    def test_unknown_when_a_part_has_no_series(self) -> None:
        for gap, first_note in (
            ("Czekamy na ustalenie zadań.", "Czekamy na ustalenie zadań."),
            (None, "Na tym etapie nie było jeszcze pełnej serii."),
        ):
            with self.subTest(gap=gap):
                self.part["gap"] = gap
                self.assertEqual(
                    self.compare_part()["summary"]["unknown"],
                    [first_note, "Nie testowano: Alfa, Beta, Gamma i Delta."],
                )

    def test_separate_series_is_not_marked_untested_in_the_overview(self) -> None:
        self.stage["lineup"][-1]["note"] = "wejdzie do porównania, jeśli spełni progi pilota"
        self.series()
        self.series("demo-d", baseline_id="older")
        report = self.report()
        main, separate = report["overview"][:2]
        self.assertEqual(separate["differences"], ["baseline"])
        self.assertEqual([(block["model"], block["rating"], block["current"]) for block in separate["cells"]["north"]],
                         [("alpha", None, True)])
        delta = next(block for block in main["cells"]["south"] if block["model"] == "delta")
        self.assertEqual(delta["rating"], "separate")
        used_ratings = {
            block["rating"]
            for row in report["overview"]
            for blocks in row["cells"].values()
            for block in blocks
            if block["rating"] is not None
        }
        self.assertLessEqual(used_ratings, report["ratings"].keys())
        self.assertEqual(report["ratings"]["separate"], "w osobnej serii")
        self.assertEqual(delta["note"],
                         f"wejdzie do porównania, jeśli spełni progi pilota · Tylko w osobnej serii: {separate['label']}.")
        part = report["stages"][0]["parts"][0]
        self.assertEqual(part["untested"], ["gamma"])
        self.assertEqual(part["summary"]["unknown"], [
            "Delta: porównano go w osobnej serii (inna baza porównania), "
            "więc nie wiadomo, jak wypada na tle pozostałych.",
            "Nie testowano: Gamma.",
        ])

    def test_regression_note_names_the_reference_in_non_main_groups(self) -> None:
        self.series()
        self.series("demo-c")
        self.series(outcomes="++------", before="+++++---", baseline="demo-c", baseline_id="gamma-base")
        self.series(outcomes="++------", before="+++++---", baseline="demo-d", baseline_id="delta-base")

        _, direct, separate = self.compare_part()["groups"]
        for group, kind, reference in ((direct, "direct", "Gamma"), (separate, "separate", "Delta")):
            with self.subTest(kind=kind):
                self.assertEqual(group["kind"], kind)
                self.assertEqual(group["reference"]["subject"]["name"], reference)
                self.assertEqual(group["entries"][0]["notes"], [
                    "Zadania, które punkt odniesienia zawsze kończył poprawnie, a ten nie: 1",
                ])

    def test_only_preliminary_series_used_in_the_summary_trigger_the_note(self) -> None:
        def preliminary(draft: dict, profile: dict) -> None:
            draft["level"] = "L1"

        note = "To wynik wstępny, sprzed próby końcowej."
        self.series(transform=preliminary)
        part = self.compare_part()
        self.assertTrue(part["groups"][0]["preliminary"])
        self.assertIn(note, part["summary"]["unknown"])

        earlier = self.part["series"].pop()
        self.series("demo-c")
        self.part["series"].append(earlier)
        part = self.compare_part()
        self.assertEqual([(group["kind"], group["preliminary"]) for group in part["groups"]],
                         [("main", False), ("separate", True)])
        self.assertNotIn(note, part["summary"]["unknown"])

    def test_stage_parts_are_independent(self) -> None:
        self.part["name"] = "Przeglądy"
        second = {"name": "Plany", "gap": None, "series": [], "measures": MEASURES.copy()}
        self.stage["parts"].append(second)
        self.series()
        self.series(outcomes="--------", part=second)
        one, two = self.report()["stages"][0]["parts"]
        self.assertEqual((one["id"], two["id"]), ("planning-1", "planning-2"))
        self.assertEqual(one["summary"]["best"]["subject"]["model"], "beta")
        self.assertEqual(two["summary"]["worst"]["subject"]["model"], "beta")

    def test_each_group_difference_is_reported_in_order(self) -> None:
        base = self.series()["plan"]
        differences = [
            ("role", ("variable", "name"), "different-role"),
            ("baseline", ("quality_baseline_id",), "different-base"),
            ("cases", ("cases", 0, "input_sha256"), "3" * 64),
            ("repetitions", ("cases", 0, "repetition_ids"), ["1"]),
            ("retries", ("stop", "max_attempts_per_repetition"), 3),
            ("assessment", ("metric_profile", "criterion_id"), "different-check"),
            ("thresholds", ("rules", 0, "max_regression"), 0),
            ("trial", ("level",), "L1"),
        ]
        all_changed = deepcopy(base)
        for code, path, value in differences:
            with self.subTest(code=code):
                changed = deepcopy(base)
                at(changed, path[:-1])[path[-1]] = value
                at(all_changed, path[:-1])[path[-1]] = value
                self.assertEqual(row_differences(base, changed), [code])
        self.assertEqual(row_differences(base, all_changed), [code for code, *_ in differences])
        baseline_changed = deepcopy(base)
        baseline_changed["profile"]["baseline"]["instructions_sha256"] = "0" * 64
        self.assertEqual(row_differences(base, baseline_changed), ["baseline"])

    def test_judging_profile_changes_assessment_even_when_arms_do_not_change(self) -> None:
        base = self.series()["plan"]
        experiment = example_experiments()["experiment.json"]
        left = dict(base, experiments={"judging": {"profile": experiment, "uses": ["plan"]}})
        right = deepcopy(left)
        right["experiments"]["judging"]["profile"]["experiment_id"] += "-renamed"
        self.assertEqual(row_differences(left, right), [])
        right["experiments"]["judging"]["profile"]["roles"]["plan"]["reasoning"] = "low"
        self.assertEqual(row_differences(left, right), ["assessment"])

    def test_direct_comparison_resolves_only_the_matching_pair(self) -> None:
        for cases, repetitions, before, kind in (
            (CASES, 2, "+++++---", "direct"),
            (CASES, 1, "++--", "direct"),
            (("a", "b", "c", "d"), 2, "+++++---", "separate"),
        ):
            with self.subTest(cases=cases, repetitions=repetitions):
                self.part["series"].clear()
                self.results.clear()
                self.series(before="++------")
                self.series("demo-c", "+++++---", before="++------")
                self.assertIsNone(self.compare_part()["summary"]["best"]["subject"])
                self.series(before=before, outcomes="+" * len(before), baseline="demo-c", baseline_id="gamma-base",
                            cases=cases, repetitions=repetitions)
                part = self.compare_part()
                self.assertEqual(part["groups"][1]["kind"], kind)
                best = part["summary"]["best"]["subject"]
                if kind == "direct":
                    self.assertEqual(best["model"], "beta")
                else:
                    self.assertIsNone(best)

    def test_direct_comparison_identifies_the_worst_in_either_orientation(self) -> None:
        outcomes = {"demo-b": "++++----", "demo-c": "+-------"}
        for candidate, after in outcomes.items():
            self.series(candidate, after, before="++++++++")

        self.assertIsNone(self.compare_part()["summary"]["worst"]["subject"])
        for candidate, baseline in (("demo-b", "demo-c"), ("demo-c", "demo-b")):
            with self.subTest(candidate=candidate, baseline=baseline):
                self.series(candidate, outcomes[candidate], before=outcomes[baseline],
                            baseline=baseline, baseline_id="direct-base")
                part = self.compare_part()
                del self.results[self.part["series"].pop()["result"]]

                self.assertEqual(part["summary"]["worst"]["subject"]["model"], "gamma")

    def test_direct_comparison_cannot_change_retries_or_arm_settings(self) -> None:
        self.series(before="++------")
        self.series("demo-c", "+++++---", before="++------")

        def extra_retry(draft: dict, profile: dict) -> None:
            draft["stop"]["max_attempts_per_repetition"] += 1

        def reasoning(draft: dict, profile: dict) -> None:
            for arm in (draft["candidate"], profile["baseline"]):
                for role in arm["roles"]:
                    role["reasoning"] = "medium"

        def version(draft: dict, profile: dict) -> None:
            for arm in (draft["candidate"], profile["baseline"]):
                arm["harness_version"] = "demo-2"

        def instructions(draft: dict, profile: dict) -> None:
            for arm in (draft["candidate"], profile["baseline"]):
                arm["instructions_sha256"] = digest("different instructions")

        for transform in (extra_retry, reasoning, version, instructions):
            with self.subTest(transform=transform.__name__):
                row = self.series(before="+++++---", baseline="demo-c", baseline_id="different-base",
                                  transform=transform)
                self.assertTrue(row["comparable"], row["reasons"])
                part = self.compare_part()
                self.assertEqual(part["groups"][1]["kind"], "separate")
                self.assertIsNone(part["summary"]["best"]["subject"])
                del self.results[self.part["series"].pop()["result"]]

    def test_direct_tradeoffs_cannot_select_a_winner_in_either_orientation(self) -> None:
        self.series(before="++------", important_hits=(1, 2))
        self.series("demo-c", "+++++---", before="++------", important_hits=(1, 3))
        for candidate, baseline, before, after, hits in (
            ("demo-b", "demo-c", "+++++---", "++++++++", (3, 2)),
            ("demo-c", "demo-b", "++++++++", "+++++---", (2, 3)),
        ):
            with self.subTest(candidate=candidate):
                self.series(candidate, after, before=before, baseline=baseline, baseline_id="direct-base", important_hits=hits)
                part = self.compare_part()
                self.assertEqual(part["groups"][1]["entries"][0]["rating"], "worse")
                self.assertIsNone(part["summary"]["best"]["subject"])
                self.assertIn("nie rozstrzygnęło", part["summary"]["best"]["text"])
                del self.results[self.part["series"].pop()["result"]]

    def test_quality_note_retains_improvement_when_another_gate_fails(self) -> None:
        self.series(before="++------", important_hits=(2, 1))
        self.series("demo-c", "++------", before="++++++++", important_hits=(1, 2))
        first, second = self.compare_part()["groups"][0]["entries"]
        self.assertEqual((first["rating"], second["rating"]), ("worse", "worse"))
        self.assertIn("lepiej: udane próby:", " ".join(first["notes"]))
        self.assertIn("lepiej: ważne trafienia:", " ".join(second["notes"]))

    def test_incompatible_tariff_versions_have_no_cost_delta(self) -> None:
        self.series()
        worse = self.series("demo-c", "++------", cost=1)
        for attempt in worse["execution"]["attempts"]:
            for charge in attempt["charges"]:
                charge["tariff_version"] = "new-tariff"
        self.assertIsNone(self.compare_part()["summary"]["cost"]["delta"])

    def test_cost_and_quality_checks_use_frozen_values(self) -> None:
        entry = self.series()
        rule = next(row for row in entry["rule_results"] if row["metric"] == "success_rate")
        rule["max_regression"] = 0
        self.assert_rejected("threshold_mismatch")
        rule["max_regression"] = Decimal("0.25")
        row = next(row for row in entry["metrics"] if row["metric"] == "success_rate")
        row["candidate"]["value"] = Decimal("0.75")
        self.assert_rejected("measurement_mismatch")

    def test_attempt_cannot_be_substituted_without_changing_the_aggregates(self) -> None:
        entry = self.series()
        attempt = next(row for row in entry["execution"]["attempts"] if row["arm"] == "candidate")
        for key in ("case_id", "repetition_id"):
            with self.subTest(key=key):
                original = attempt[key]
                attempt[key] = "not-in-plan"
                self.assert_rejected("measurement_mismatch")
                attempt[key] = original

    def test_null_plan_from_a_real_unplanned_result(self) -> None:
        bundle_entry = example_series(
            self.root, "private-unplanned",
            Series(runs("++++", 4, 600), runs("++++", 6, 480)),
            example_profile(Series(runs("++++", 4, 600), runs("++++", 6, 480))), START,
        )
        del bundle_entry["frozen_plan"]
        unplanned = build_result(example_bundle([bundle_entry]), {ROOT_NAME: self.root})
        self.assertIsNone(unplanned["series"][0]["plan"])
        self.part["series"].clear()
        self.results.clear()
        self.add_result(unplanned)
        self.assert_rejected("missing_field", field=".plan")

    def test_result_synthetic_flag_must_match_definition(self) -> None:
        self.series()
        for synthetic in (True, False):
            with self.subTest(result_synthetic=synthetic):
                self.results["result-0"]["synthetic"] = synthetic
                self.doc["synthetic"] = not synthetic
                self.assert_rejected("mixed_synthetic", field=".synthetic")

    def test_first_series_baseline_must_be_the_current_model(self) -> None:
        self.series(baseline="demo-c")
        self.assert_rejected("lineup_mismatch", field=".plan.baseline")

    def test_series_references_must_be_exhaustive_and_have_labels(self) -> None:
        self.series()
        ref = self.part["series"].pop()
        self.assert_rejected("unlisted_series")
        self.part["series"] = [ref | {"series_id": "unavailable"}]
        self.assert_rejected("missing_series")
        self.part["series"] = [ref, ref]
        self.assert_rejected("duplicate_id")
        self.part["series"] = [ref]
        label = self.part["measures"].pop("success_rate")
        self.assert_rejected("missing_label", field="model_report.stages[0].parts[0].measures.success_rate")
        self.part["measures"]["success_rate"] = label
        self.stage["lineup"].pop(1)
        self.assert_rejected("lineup_mismatch")

    def test_listed_claude_control_is_rejected(self) -> None:
        control = example_profile(CLAUDE_CONTROL, edition="claude", baseline_id="example-claude")
        trial = example_series(self.root, "claude-control", CLAUDE_CONTROL, control, START)
        result = build_result(example_bundle([trial]), {ROOT_NAME: self.root}, control_profile=control)
        self.add_result(result)

        self.assert_rejected("invalid_field", field=".plan.purpose")

    def test_model_and_configuration_series_cannot_be_interchanged(self) -> None:
        self.series()
        self.doc["configurations"]["items"] = [{"id": "set-b", "name": "Zestaw B", "description": "Opis",
                                               "series": self.part["series"][:]}]
        self.part["series"].clear()
        self.assert_rejected("invalid_field")
        self.doc["configurations"]["items"].clear()
        experiments = example_experiments()
        self.series(comparison="configuration", experiments=(experiments["experiment.json"],
                                                              experiments["experiment-candidate.json"]))
        self.assert_rejected("invalid_field")

    def test_configuration_summary_without_series_describes_the_comparison(self) -> None:
        summary = self.report()["configurations"]["summary"]
        self.assertIn("w porównaniu konfiguracji nie ma jeszcze pełnego wyniku", summary["best"]["text"])
        self.assertEqual(summary["unknown"], ["Nie ma jeszcze pełnej serii porównań konfiguracji."])

    def test_configurations_are_compared_as_sets_and_do_not_leak_selectors(self) -> None:
        experiments = example_experiments()
        baseline = experiments["experiment.json"]
        candidate = experiments["experiment-candidate.json"]
        selectors = dict.fromkeys(
            setting["model"] for experiment in (baseline, candidate)
            for section in ("roles", "agents") for setting in experiment[section].values()
        )
        self.add_models(*((f"config-model-{i}", f"Model {i}", "north", selector)
                          for i, selector in enumerate(selectors)))
        configured = {"id": "set-b", "name": "Zestaw B", "description": "Opis", "series": []}
        untested = {"id": "set-a", "name": "Zestaw A", "description": "Opis", "series": []}
        measures = MEASURES.copy()
        label = measures.pop("success_rate")
        self.doc["configurations"].update(items=[configured, untested], measures=measures)
        self.series(outcomes="++------", part=configured, comparison="configuration", experiments=(baseline, candidate))
        self.assert_rejected("missing_label", field="model_report.configurations.measures.success_rate")
        measures["success_rate"] = label
        doc = self.report()
        config = doc["configurations"]
        self.assertEqual(config["untested"], ["set-a"])
        self.assertEqual(config["summary"]["worst"]["subject"]["model"], "set-b")
        main = config["groups"][0]
        self.assertEqual(main["reference"]["subject"]["name"], "Obecny zestaw")
        self.assertEqual(main["entries"][0]["notes"], [
            "Zadania, które obecny zestaw zawsze kończył poprawnie, a ten nie: 1",
        ])
        self.assertTrue(all(selector.encode() not in encode(doc) for selector in selectors))

        changed = deepcopy(candidate)
        changed["roles"]["default"]["reasoning"] = "medium"
        self.series(part=configured, comparison="configuration", experiments=(baseline, changed))
        self.assert_rejected("identity_conflict")

    def test_first_configuration_series_cannot_use_a_listed_configuration_as_its_baseline(self) -> None:
        experiments = example_experiments()
        current = experiments["experiment.json"]
        set_b = experiments["experiment-candidate.json"]
        set_c = deepcopy(current)
        set_c["roles"]["default"]["reasoning"] = "medium"
        selectors = dict.fromkeys(
            role["model"] for experiment in (current, set_b, set_c) for role in experiment["roles"].values()
        )
        self.add_models(*((f"config-model-{i}", f"Model {i}", "north", selector)
                          for i, selector in enumerate(selectors)))
        config_b = {"id": "set-b", "name": "Zestaw B", "description": "Opis B", "series": []}
        config_c = {"id": "set-c", "name": "Zestaw C", "description": "Opis C", "series": []}
        self.doc["configurations"].update(items=[config_c, config_b], measures=MEASURES)

        self.series(baseline_id="set-b-base", part=config_c, comparison="configuration", experiments=(set_b, set_c))
        self.series(part=config_b, comparison="configuration", experiments=(current, set_b))

        self.assert_rejected("lineup_mismatch", field=".configurations.items[0].series[0].plan.baseline")

    def test_direct_configuration_comparison_uses_the_named_reference_and_breaks_the_tie(self) -> None:
        experiments = example_experiments()
        current = experiments["experiment.json"]
        set_b = experiments["experiment-candidate.json"]
        set_c = deepcopy(current)
        set_c["roles"]["default"]["reasoning"] = "medium"
        selectors = dict.fromkeys(
            role["model"] for experiment in (current, set_b, set_c) for role in experiment["roles"].values()
        )
        self.add_models(*((f"config-model-{i}", f"Model {i}", "north", selector)
                          for i, selector in enumerate(selectors)))
        config_b = {"id": "set-b", "name": "Zestaw B", "description": "Opis B", "series": []}
        config_c = {"id": "set-c", "name": "Zestaw C", "description": "Opis C", "series": []}
        self.doc["configurations"].update(items=[config_c, config_b], measures=MEASURES)

        self.series(before="++------", part=config_c, comparison="configuration", experiments=(current, set_c))
        self.series(outcomes="+++++---", before="++------", part=config_b,
                    comparison="configuration", experiments=(current, set_b))
        self.assertIsNone(self.report()["configurations"]["summary"]["best"]["subject"])

        self.series(before="+++++---", baseline_id="set-b-base", part=config_c,
                    comparison="configuration", experiments=(set_b, set_c))
        configurations = self.report()["configurations"]
        main, direct = configurations["groups"]
        self.assertEqual(main["reference"]["subject"]["name"], "Obecny zestaw")
        self.assertEqual(direct["kind"], "direct")
        self.assertEqual(direct["reference"]["subject"]["name"], "Zestaw B")
        self.assertEqual(configurations["summary"]["best"]["subject"]["model"], "set-c")
        self.assertEqual(configurations["summary"]["unknown"], [
            "Wszystkie zaplanowane konfiguracje mają tu pełny wynik.",
        ])

    def test_aliases_do_not_merge_distinct_effective_arms(self) -> None:
        self.doc["models"][1]["selectors"].append("demo-c-alias")
        self.series()
        self.series("demo-c-alias")
        self.assert_rejected("identity_conflict")
        del self.results[self.part["series"].pop()["result"]]
        self.doc["models"][0]["selectors"].append("demo-a-alias")
        self.series("demo-a-alias")
        self.assert_rejected("identity_conflict")

    def test_unknown_model_selector(self) -> None:
        self.series("demo-unknown")
        self.assert_rejected("unknown_model")

    def test_real_registry_direct_comparison_uses_the_second_baselines_thresholds(self) -> None:
        self.doc["synthetic"] = False
        registry, catalog, profile, plan = registered_comparison(repetitions=4)
        approved = registry["baselines"][-1]
        uses = plan["experiments"]["baseline"]["uses"]
        role = uses[1]
        model = next(setting["requested_model"] for setting in profile["baseline"]["roles"] if setting["role"] == role)
        other = next(setting["requested_model"] for setting in profile["baseline"]["roles"] if setting["role"] == "default")
        self.add_models(("alpha", "Alfa", "north", model), ("beta", "Beta", "south", other))
        arms = {}
        for tag, reasoning in (("low", "medium"), ("high", "high")):
            experiment = deepcopy(plan["experiments"]["baseline"])
            experiment["profile"]["roles"][role]["reasoning"] = reasoning
            candidate = configured_arm(experiment["profile"], uses, deepcopy(profile["baseline"]))
            arms[tag] = candidate, experiment
            draft = dict(plan, series_id=f"registry-{tag}", candidate=candidate, variable={"kind": "role", "name": role},
                         experiments={"baseline": plan["experiments"]["baseline"], "candidate": experiment})
            frozen = freeze(catalog, profile, draft, STAMP)
            self.add_result(build_result(comparison_bundle(self.root, frozen, baseline="failure"), {"r": self.root},
                                         registry=registry))
        report = self.report()
        self.assertEqual({row["id"]: row.get("selectors") for row in report["models"]},
                         {row["id"]: row["selectors"] for row in self.doc["models"]})
        before = report["stages"][0]["parts"][0]
        self.assertIsNone(before["summary"]["best"]["subject"])
        self.assertEqual([entry["subject"]["name"] for entry in before["groups"][0]["entries"]],
                         ["Alfa (medium)", "Alfa (high)"])

        base_arm, base_experiment = arms["low"]
        proposal = deepcopy(approved["proposal"])
        proposal["arm"] = base_arm
        proposal["experiment"] = dict(base_experiment, experiment_sha256=digest(base_experiment["profile"]))
        next(rule for rule in proposal["rules"] if rule["metric"] == "unfinished_rate")["max_regression"] = Decimal("0.1")
        registry = approve(registry, proposal, approval_ref="replace", at=REPLACED)
        approved = registry["baselines"][-1]
        candidate, experiment = arms["high"]
        draft = dict(plan, series_id="registry-direct", quality_baseline_id=approved["baseline_id"],
                     candidate=candidate, variable={"kind": "role", "name": role},
                     experiments={"baseline": base_experiment, "candidate": experiment}, rules=comparison_rules(approved))
        frozen = freeze(catalog, comparison_profile(approved), draft, STAMP)
        self.add_result(build_result(comparison_bundle(self.root, frozen, baseline="failure"), {"r": self.root},
                                     registry=registry))
        self.assertEqual(self.compare_part()["summary"]["best"]["subject"]["reasoning"], "high")
        del self.results[self.part["series"].pop()["result"]]

        judged = dict(draft, series_id="registry-other-judge",
                      experiments=dict(draft["experiments"], judging={"profile": experiment["profile"], "uses": ["default"]}))
        frozen = freeze(catalog, comparison_profile(approved), judged, STAMP)
        row = self.add_result(build_result(comparison_bundle(self.root, frozen, baseline="failure"), {"r": self.root},
                                           registry=registry))
        self.assertTrue(row["comparable"], row["reasons"])
        part = self.compare_part()
        self.assertIsNone(part["summary"]["best"]["subject"])
        self.assertIn("assessment", part["groups"][1]["differences"])

    def test_exhausted_retries_can_be_a_comparable_loss(self) -> None:
        self.doc["synthetic"] = False
        registry, catalog, profile, plan = registered_comparison(repetitions=4, max_attempts=2, unfinished_threshold=0.25)
        experiment = deepcopy(plan["experiments"]["baseline"])
        role = experiment["uses"][1]
        experiment["profile"]["roles"][role]["reasoning"] = "high"
        candidate = configured_arm(experiment["profile"], experiment["uses"], deepcopy(profile["baseline"]))
        for setting in profile["baseline"]["roles"]:
            model = "alpha" if setting["role"] == role else "beta"
            self.add_models((model, model, "north", setting["requested_model"]))
        draft = dict(plan, candidate=candidate, variable={"kind": "role", "name": role},
                     experiments={"baseline": plan["experiments"]["baseline"], "candidate": experiment})
        frozen = freeze(catalog, profile, draft, STAMP)
        bundle = comparison_bundle(self.root, frozen, candidate_timeouts={"1": 2, "2": 2})
        entry = self.add_result(build_result(bundle, {"r": self.root}, registry=registry))
        self.assertTrue(entry["comparable"], entry["reasons"])
        row = self.compare_part()["groups"][0]["entries"][0]
        self.assertEqual(row["rating"], "worse")
        self.assertEqual(row["runs"]["unfinished"], 4)
        self.assertIsNone(row["measure"]["value"])

    def test_reasoning_variants_can_be_best_and_worst_for_the_same_model(self) -> None:
        self.doc["synthetic"] = False
        registry, catalog, profile, plan = registered_comparison(repetitions=4)
        role = plan["experiments"]["baseline"]["uses"][1]
        for setting in profile["baseline"]["roles"]:
            model = "alpha" if setting["role"] == role else "beta"
            self.add_models((model, model, "north", setting["requested_model"]))
        for reasoning, before, after in (
            ("medium", "failure", "success"), ("high", "success", "failure"),
        ):
            experiment = deepcopy(plan["experiments"]["baseline"])
            experiment["profile"]["roles"][role]["reasoning"] = reasoning
            candidate = configured_arm(experiment["profile"], experiment["uses"], deepcopy(profile["baseline"]))
            draft = dict(plan, series_id=f"registry-{reasoning}", candidate=candidate,
                         variable={"kind": "role", "name": role},
                         experiments={"baseline": plan["experiments"]["baseline"], "candidate": experiment})
            frozen = freeze(catalog, profile, draft, STAMP)
            self.add_result(build_result(comparison_bundle(self.root, frozen, baseline=before, candidate_outcome=after),
                                         {"r": self.root}, registry=registry))
        part = self.compare_part()
        self.assertEqual(part["summary"]["best"]["subject"]["name"], "Alfa (medium)")
        self.assertEqual(part["summary"]["worst"]["subject"]["name"], "Alfa (high)")
        self.assertEqual([row["rating"] for row in part["groups"][0]["entries"]], ["better", "worse"])

    def test_pilots_only_include_all_candidates_and_use_headline_order(self) -> None:
        self.stage["lineup"].pop()
        common = {"pilot": "Pierwszy", "stage": "planning", "baseline": {"model": "demo-a", "reasoning": "high"},
                  "pairs": 4, "complete_pairs": 2, "attempts": 5, "unfinished": 1, "reliability_failures": 1,
                  "measures": [{"label": "poważne błędy na plan", "unit": "count", "candidate": 2, "baseline": 0, "holds": False},
                               {"label": "ocena planu w skali 1–5", "unit": "count", "candidate": 3, "baseline": 4, "holds": True}],
                  "cost_usd": {"baseline": Decimal("0.4"), "candidate": Decimal("0.5")},
                  "wall_s": {"baseline": 60, "candidate": 70}}
        pilots = {"synthetic": True, "pilots": [], "results": [
            dict(common, verdict="stop", candidate={"model": "demo-d", "reasoning": "high"}),
            dict(common, verdict="continue", candidate={"model": "demo-b", "reasoning": "high"},
                 cost_usd={"baseline": Decimal("0.2"), "candidate": Decimal("0.3")}),
            dict(common, verdict="continue", candidate={"model": "demo-a", "reasoning": "high"},
                 baseline={"model": "demo-b", "reasoning": "high"}),
        ]}
        report = self.report(pilots)
        self.assertTrue(report["synthetic"])
        cells = report["pilot"]["rows"][0]["cells"]
        self.assertEqual([(block["model"], block["rating"], block["current"]) for block in cells["north"]],
                         [("alpha", None, True), ("alpha", "continue", True)])
        beta_reference = next(block for block in cells["south"] if block["rating"] is None)
        self.assertEqual((beta_reference["model"], beta_reference["current"]), ("beta", False))
        self.assertEqual(cells["north"][0]["cost"]["min"], Decimal("0.2"))
        delta = next(block for block in cells["south"] if block["model"] == "delta")
        self.assertEqual(delta["measure"]["value"], 3)
        self.assertIn("poważne błędy na plan", delta["note"])
        self.assertEqual(len(report["pilot"]["results"][0]["measures"]), 2)
        beta = next(block for block in report["overview"][0]["cells"]["south"] if block["model"] == "beta")
        self.assertEqual(beta["pilot"], ["continue"])

        unknown = dict(pilots["results"][0], candidate={"model": "demo-unknown", "reasoning": "high"})
        self.assert_rejected("unknown_model", pilots=pilots | {"results": [unknown]},
                             field="pilot.results[0].candidate.model")
        self.assert_rejected("mixed_synthetic", pilots=pilots | {"synthetic": False})
        self.doc["synthetic"] = False
        self.assert_rejected("mixed_synthetic", pilots=pilots)
