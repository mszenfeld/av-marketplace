"""Definitions and shared labels for reports comparing models by work stage."""

import re
from datetime import date

from eval_contract import Invalid, document, fields, items, require, strings, text


STAGES = {
    "planning": {
        "name": "Planowanie",
        "task": "Model czyta zlecenie i kod, a potem pisze plan zmiany krok po kroku.",
    },
    "plan_check": {
        "name": "Sprawdzenie planu",
        "task": "Drugi model szuka błędów i braków w planie, zanim zacznie się pisanie kodu.",
    },
    "coding": {
        "name": "Pisanie kodu",
        "task": "Model wprowadza zmianę w kodzie według gotowego planu.",
    },
    "code_review": {
        "name": "Przegląd kodu",
        "task": "Model czyta gotową zmianę i wskazuje błędy.",
    },
    "findings_check": {
        "name": "Weryfikacja uwag",
        "task": "Kolejny model sprawdza, które uwagi z przeglądu są prawdziwe.",
    },
    "test_planning": {
        "name": "Planowanie testów",
        "task": "Model spisuje, co trzeba sprawdzić w działającej aplikacji po zmianie.",
    },
    "app_testing": {
        "name": "Testowanie aplikacji",
        "task": "Model uruchamia aplikację i sprawdza, czy działa zgodnie z opisem.",
    },
    "coordination": {
        "name": "Prowadzenie całego zadania",
        "task": "Model prowadzi zadanie od planu do gotowej zmiany i rozdziela pracę innym modelom.",
    },
}

RATINGS = {
    "better": "lepiej",
    "same": "podobnie",
    "worse": "gorzej",
    "insufficient": "za mało danych",
    "untested": "nie testowano",
}

COST_UNITS = {
    "review": "za jeden przegląd",
    "plan": "za gotowy plan",
    "plan_review": "za sprawdzenie planu",
    "decision": "za trafną decyzję",
    "card": "za ukończone zadanie",
    "scenario": "za poprawnie wykonany test",
    "diagnosis": "za potwierdzoną przyczynę błędu",
    "control": "za kontrolę",
    "unknown": "za jedną próbę",
}

GLOSSARY = [
    {"term": "Dostawca", "meaning": "firma, od której pochodzi model."},
    {
        "term": "Używany dziś",
        "meaning": "model, którego obecnie używamy na danym etapie. Z nim porównujemy pozostałe.",
    },
    {"term": "Próba", "meaning": "jedno uruchomienie modelu na jednym zadaniu."},
    {"term": "Seria", "meaning": "zestaw prób, w którym dwa modele dostają te same zadania tyle samo razy."},
    {
        "term": "Podobnie",
        "meaning": "różnica mieści się w granicy ustalonej przed próbą, więc mogła wyjść przypadkiem.",
    },
    {"term": "Za mało danych", "meaning": "seria jest niepełna, przerwana albo za mała, żeby ocenić model."},
    {"term": "Pilot", "meaning": "mała próba wstępna. Mówi tylko, czy model warto dalej testować."},
    {
        "term": "Koszt",
        "meaning": "wartość pracy. Przy abonamencie to wycena według cennika dostawcy, a nie rachunek.",
    },
    {
        "term": "Czas",
        "meaning": "w pełnych seriach mediana, czyli połowa prób trwała krócej, a połowa dłużej. W pilocie średnia.",
    },
    {"term": "Konfiguracja", "meaning": "zestaw modeli przypisanych do wszystkich etapów naraz."},
]

_ID = re.compile(r"[a-z0-9-]+")


def _validate_date(value: str, path: str) -> None:
    text(value, path)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as error:
        raise Invalid("invalid_field", path) from error
    require(parsed.isoformat() == value, path)


def _unique(value: str, seen: set[str], path: str) -> None:
    require(value not in seen, path, "duplicate_id")
    seen.add(value)


def _validate_id(value: str, seen: set[str], path: str) -> None:
    require(isinstance(value, str) and _ID.fullmatch(value), path)
    _unique(value, seen, path)


def _nullable_text(value: object, path: str) -> None:
    if value is not None:
        text(value, path)


def _validate_catalog(doc: dict, path: str) -> set[str]:
    vendors: set[str] = set()
    for i, vendor in enumerate(items(doc["vendors"], path + ".vendors")):
        row = f"{path}.vendors[{i}]"
        fields(vendor, row, "id name producer")
        _validate_id(vendor["id"], vendors, row + ".id")
        strings(vendor, row, "name producer")

    models: set[str] = set()
    selectors: set[str] = set()
    for i, model in enumerate(items(doc["models"], path + ".models")):
        row = f"{path}.models[{i}]"
        fields(model, row, "id name vendor selectors")
        _validate_id(model["id"], models, row + ".id")
        strings(model, row, "name vendor")
        require(len(model["name"]) <= 24, row + ".name")
        require(model["vendor"] in vendors, row + ".vendor")
        for j, selector in enumerate(items(model["selectors"], row + ".selectors")):
            field = f"{row}.selectors[{j}]"
            text(selector, field)
            _unique(selector, selectors, field)

    return models


def _validate_measure_labels(section: dict, path: str) -> None:
    _nullable_text(section["gap"], path + ".gap")
    measures = section["measures"]
    field = path + ".measures"
    require(isinstance(measures, dict), field)
    for metric, label in measures.items():
        text(metric, field)
        text(label, f"{field}.{metric}")


def _validate_series(series: list, path: str) -> None:
    for i, ref in enumerate(items(series, path, empty=True)):
        row = f"{path}[{i}]"
        fields(ref, row, "result series_id", "label")
        strings(ref, row, "result series_id")
        if "label" in ref:
            text(ref["label"], row + ".label")


def _validate_parts(parts: list, path: str) -> None:
    parts = items(parts, path)
    names: set[str] = set()
    for i, part in enumerate(parts):
        row = f"{path}[{i}]"
        fields(part, row, "name gap measures series")
        name = part["name"]
        if name is not None or len(parts) != 1:
            text(name, row + ".name")
            _unique(name, names, row + ".name")
        _validate_measure_labels(part, row)
        _validate_series(part["series"], row + ".series")


def _validate_stage(stage: dict, path: str, models: set[str]) -> None:
    for key in ("example", "success", "typical_error"):
        _nullable_text(stage[key], f"{path}.{key}")

    checkers: set[str] = set()
    for i, checker in enumerate(items(stage["checked_by"], path + ".checked_by", empty=True)):
        field = f"{path}.checked_by[{i}]"
        require(checker in ("test", "person", "model"), field)
        _unique(checker, checkers, field)

    lineup: set[str] = set()
    for i, entry in enumerate(items(stage["lineup"], path + ".lineup")):
        row = f"{path}.lineup[{i}]"
        fields(entry, row, "model note")
        model = entry["model"]
        text(model, row + ".model")
        require(model in models, row + ".model")
        _unique(model, lineup, row + ".model")
        _nullable_text(entry["note"], row + ".note")

    current = stage["current"]
    text(current, path + ".current")
    require(current in lineup, path + ".current")
    _validate_parts(stage["parts"], path + ".parts")


def _validate_configurations(configurations: dict, path: str) -> None:
    fields(configurations, path, "gap measures items")
    _validate_measure_labels(configurations, path)

    ids: set[str] = set()
    for i, config in enumerate(items(configurations["items"], path + ".items", empty=True)):
        row = f"{path}.items[{i}]"
        fields(config, row, "id name description series")
        _validate_id(config["id"], ids, row + ".id")
        strings(config, row, "name description")
        _validate_series(config["series"], row + ".series")


def validate_definition(doc: dict) -> None:
    """Validate the versioned report definition without resolving any input files."""
    path = "model_report"
    fields(
        doc, path,
        "kind schema_version title date synthetic approval vendors models stages configurations pilots",
    )
    document(doc, path)
    text(doc["title"], path + ".title")
    _validate_date(doc["date"], path + ".date")
    require(type(doc["synthetic"]) is bool, path + ".synthetic")

    approval = doc["approval"]
    if approval is not None:
        row = path + ".approval"
        fields(approval, row, "date ref")
        _validate_date(approval["date"], row + ".date")
        text(approval["ref"], row + ".ref")

    models = _validate_catalog(doc, path)
    stages: set[str] = set()
    for i, stage in enumerate(items(doc["stages"], path + ".stages", empty=True)):
        row = f"{path}.stages[{i}]"
        fields(stage, row, "id example success checked_by typical_error current lineup parts")
        stage_id = stage["id"]
        text(stage_id, row + ".id")
        require(stage_id in STAGES, row + ".id")
        _unique(stage_id, stages, row + ".id")
        _validate_stage(stage, row, models)
    require(stages == STAGES.keys(), path + ".stages", "missing_field")

    _validate_configurations(doc["configurations"], path + ".configurations")
    for i, pilot in enumerate(items(doc["pilots"], path + ".pilots", empty=True)):
        row = f"{path}.pilots[{i}]"
        fields(pilot, row, "name root decisions trials")
        strings(pilot, row, "name root decisions")
        for j, trial in enumerate(items(pilot["trials"], row + ".trials")):
            text(trial, f"{row}.trials[{j}]")
