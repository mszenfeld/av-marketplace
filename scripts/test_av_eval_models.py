import unittest
from copy import deepcopy

from eval_contract import Invalid
from eval_models import COST_UNITS, validate_definition
from eval_select import WORK_KINDS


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
