"""Compare model and configuration results without running new trials."""

import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from itertools import combinations

from eval_assess import assess
from eval_contract import ARMS, Invalid, digest, document, fields, items, require, sha, strings, text, timestamp
from eval_page import amount, elapsed, metric_value
from eval_result import required_summaries, validate_required_coverage
from eval_scope import required_cases, required_quality, validate_history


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
    "separate": "w osobnej serii",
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


REASONS = {
    "unplanned": "próba nie miała zapisanych wcześniej zasad",
    "baseline": "brakuje zatwierdzonego punktu odniesienia",
    "conditions": "warunki próby były inne niż w planie",
    "evidence": "brakuje zapisów z próby",
    "format": "zapis próby ma błąd",
    "interrupted": "próbę przerwano",
    "unfinished": "seria jest niepełna",
    "sample_too_small": "za mało powtórzeń",
}
_DIFFERENCES = {
    "role": "inna rola",
    "baseline": "inna baza porównania",
    "cases": "inne zadania testowe",
    "repetitions": "inna liczba powtórzeń",
    "retries": "inne zasady ponawiania prób",
    "assessment": "inny sposób oceny",
    "thresholds": "inne progi",
    "trial": "inny rodzaj próby",
}
_MISSING = {
    "no_successes": "brak udanych prób",
    "no_model": "bez kosztu modelu",
}
_NOT_MEASURED = "nie zmierzono"
_DECISIVE = ("better", "same", "worse")
_DIRECT_DIFFERENCES = {"baseline", "repetitions", "thresholds"}
_CURRENT_CONFIGURATION = {"model": None, "reasoning": None, "name": "Obecny zestaw"}
_COST_UNAVAILABLE = "Nie ma dwóch wyników, których koszt można porównać."
_COST_INCOMPATIBLE = "Kosztu nie da się porównać: brakuje pomiaru albo użyto innego cennika."
_PILOT_MEASURES = (
    "wykryte znane błędy",
    "błędne uwagi na przegląd",
    "ocena planu w skali 1–5",
    "poważne błędy na plan",
    "zaliczone ukryte testy",
    "punkty za testy strony i API",
)


def _arm(plan: dict, side: str) -> dict:
    return plan["profile"]["baseline"] if side == "baseline" else plan["candidate"]


def _experiment(plan: dict, side: str) -> dict | None:
    policy = plan.get("experiments", {}).get(side)
    if policy is None:
        return None
    profile = {key: value for key, value in policy["profile"].items() if key != "experiment_id"}
    return {"profile": profile, "uses": policy["uses"]}


def _fingerprint(plan: dict, side: str) -> tuple[str, str | None]:
    experiment = _experiment(plan, side)
    return plan["arm_sha256"][side], digest(experiment) if experiment is not None else None


def _assessment_conditions(plan: dict) -> tuple:
    versions = tuple(
        _arm(plan, side)[key] for side in ARMS for key in ("test_version", "grader_version")
    )
    return plan["metric_profile"], versions, _experiment(plan, "judging")


def _rules(plan: dict) -> list[dict]:
    return [{key: value for key, value in rule.items() if key != "source"} for rule in plan["rules"]]


def row_differences(left: dict, right: dict) -> list[str]:
    """Explain why two frozen plans cannot share the same report row."""
    left_cases, right_cases = required_cases(left), required_cases(right)

    def partition(cases: dict) -> tuple[dict, dict]:
        repetitions = {key: info.pop("repetition_ids") for key, info in cases.items()}
        return cases, repetitions

    left_cases, left_reps = partition(left_cases)
    right_cases, right_reps = partition(right_cases)
    changes = (
        left["variable"]["name"] != right["variable"]["name"],
        left["quality_baseline_id"] != right["quality_baseline_id"]
        or digest(_arm(left, "baseline")) != digest(_arm(right, "baseline"))
        or _experiment(left, "baseline") != _experiment(right, "baseline"),
        left_cases != right_cases,
        any(left_reps[key] != right_reps[key] for key in left_reps.keys() & right_reps.keys()),
        left["stop"]["max_attempts_per_repetition"] != right["stop"]["max_attempts_per_repetition"],
        _assessment_conditions(left) != _assessment_conditions(right),
        _rules(left) != _rules(right),
        any(left.get(key) != right.get(key) for key in ("level", "split", "execution")),
    )
    return [code for code, changed in zip(_DIFFERENCES, changes, strict=True) if changed]


def difference_label(codes: list[str]) -> str:
    return ", ".join(_DIFFERENCES[code] for code in codes)


def _measurement_validation(entry: dict, path: str) -> None:
    plan = entry["plan"]
    rules = {rule["metric"]: rule for rule in plan["rules"]}
    for index, row in enumerate(entry["rule_results"]):
        metric = row["metric"]
        rule = rules.get(metric, {})
        require(
            row["scope"] == rule.get("scope", "informational")
            and row.get("max_regression") == rule.get("max_regression"),
            f"{path}.rule_results[{index}]",
            "threshold_mismatch",
        )

    validate_required_coverage(entry, path)
    summaries = required_summaries(plan, entry["execution"]["attempts"])
    for index, row in enumerate(entry["metrics"]):
        for side in ARMS:
            require(
                row[side] == summaries[side]["metrics"][row["metric"]],
                f"{path}.metrics[{index}].{side}",
                "measurement_mismatch",
            )


def _subject(model: dict, reasoning: str | None = None) -> dict:
    return {"model": model["id"], "reasoning": reasoning, "name": model["name"]}


def _variant(subject: dict) -> tuple[str, str | None]:
    return subject["model"], subject["reasoning"]


def _name_variants(subjects: Iterable[dict]) -> None:
    subjects = list(subjects)
    levels = defaultdict(set)
    for subject in subjects:
        levels[subject["model"]].add(subject["reasoning"])
    for subject in subjects:
        reasoning = subject["reasoning"]
        if len(levels[subject["model"]]) > 1 and reasoning is not None:
            subject["name"] = f"{subject['name']} ({reasoning})"


def _rating(item: dict, quality: list[dict]) -> tuple[str, str | None]:
    blocker = item["blocker"]
    statuses = {row["status"] for row in quality}
    if blocker is None and "worse" in statuses:
        return "worse", None
    if blocker is None and statuses and statuses <= {"better", "same"}:
        return ("better" if "better" in statuses else "same"), None
    gap = item["gap"]
    if blocker == "not_comparable":
        return "insufficient", gap["group"] if gap else "unfinished"
    return "insufficient", blocker or "unfinished"


def _reading(
    row: dict, side: str, formatter: Callable[[Decimal | int], str], *,
    incomplete: str | None = None,
) -> dict:
    measured = row["values"].get(side, {})
    value = measured.get("value")
    state = measured.get("state", "missing")
    reason = measured.get("reason")
    if row["reason"] == "no_model":
        reason = "no_model"
    elif state != "measured" and reason is None:
        reason = row["reason"]
    partial = row["partial"].get(side, False)
    if incomplete is not None and state != "measured":
        value, display = None, incomplete
    elif value is None:
        display = _MISSING.get(reason, _NOT_MEASURED)
    else:
        display = formatter(value)

    if incomplete is None and partial:
        display += " (niepełna seria)"
    elif incomplete is None and state == "partial" and value is not None:
        display += f" (pomiar {measured['n']} z {measured['expected']})"
    return {
        **measured, "value": value, "state": state, "unit": row["unit"],
        "basis": row["basis"], "reason": reason, "partial": partial, "display": display,
    }


def _quality_values(row: dict, sample: dict) -> dict[str, dict]:
    return {
        side: _reading(
            row, side, lambda _: metric_value(row["values"][side], row["unit"]),
            incomplete=f"brak pełnego wyniku (oceniono {sample['assessed'][side]} z {sample['pairs']} prób)",
        )
        for side in ARMS
    }


def _notes(quality: list[dict], main_metric: str, rating: str, labels: dict, runs: dict) -> list[str]:
    notes = []
    for row in quality:
        metric, status = row["metric"], row["status"]
        if status not in ("better", "worse") or (metric == main_metric and status == rating):
            continue
        before, after = (metric_value(row["values"][side], row["unit"]) for side in ARMS)
        notes.append(f"{RATINGS[status]}: {labels[metric]}: {before} → {after}")
    if runs["unfinished"]:
        notes.append(f"Nieukończone uruchomienia: {runs['unfinished']}")
    return notes


@dataclass(frozen=True)
class _Series:
    plan: dict
    path: str
    label: str | None
    result: dict
    work: str
    preliminary: bool
    baseline: dict
    entry: dict
    readings: dict[str, dict]
    quality_statuses: frozenset[str]
    regression_count: int
    evidence: dict

    @property
    def subject(self) -> dict:
        return self.entry["subject"]

    def key(self, side: str) -> tuple[str, str | None]:
        return _variant(self.baseline if side == "baseline" else self.subject)

    def tariff_versions(self, side: str) -> set[str | None]:
        return {
            charge.get("tariff_version")
            for row in self.result["execution"]["attempts"]
            if row["scope"] == "required" and row["arm"] == side
            for charge in row["charges"]
            if charge["scope"] == "work" and charge["basis"] == "tariff"
        }

    def candidate_proofs(self) -> set[tuple[str, str, str]] | None:
        proofs = set()
        for row in self.result["execution"]["attempts"]:
            if row["scope"] != "required" or row["arm"] != "candidate":
                continue
            for role in ("execution", "judgment"):
                if ref := row["evidence"].get(role):
                    # An unknown proof could be shared, so the set cannot establish independence.
                    proof = self.evidence.get(ref)
                    if proof is None:
                        return None
                    checksum = proof.get("sha256")
                    try:
                        sha(checksum, "evidence.sha256")
                    except Invalid:
                        return None
                    proofs.add((role, checksum, proof.get("selector", "")))
        return proofs


def _series(
    result: dict, path: str, ref: dict, checksum: str, selectors: dict[str, dict],
    labels: dict, config: dict | None, evidence: dict, *, section_path: str,
) -> _Series:
    plan = result["plan"]
    quality = required_quality(plan)
    for metric in quality:
        require(metric in labels, f"{section_path}.measures.{metric}", "missing_label")
    main_metric = next((metric for metric in quality if metric != "unfinished_rate"), "unfinished_rate")
    roles = {}
    subjects = {}
    for side in ARMS:
        roles[side] = []
        for role in _arm(plan, side)["roles"]:
            model = selectors.get(role["requested_model"])
            require(model is not None, f"{path}.plan.{side}.roles", "unknown_model")
            subject = _subject(model, role["reasoning"])
            roles[side].append({"role": role["role"], "model": model["id"], "reasoning": role["reasoning"]})
            if role["role"] == plan["variable"]["name"]:
                subjects[side] = subject
    if config is not None:
        subjects = {"baseline": _CURRENT_CONFIGURATION.copy(), "candidate": _subject(config)}

    item = assess(result)
    rows = [row for row in item["quality"]["metrics"] if row["scope"] == "required"]
    rating, reason = _rating(item, rows)
    primary = next(row for row in rows if row["metric"] == main_metric)
    sample = item["sample"]
    count = item["reliability"]["arms"].get("candidate", {})
    runs = {"cases": sample["cases"], "planned": sample["pairs"], "assessed": sample["assessed"]["candidate"],
            "attempts": count.get("attempts", 0), "unfinished": count.get("unfinished", 0)}
    values = _quality_values(primary, sample)
    readings = {
        side: {
            "measure": dict(values[side], label=labels[main_metric]),
            "cost": _reading(item["cost"], side, lambda value: amount(value, item["cost"]["unit"])),
            "time": _reading(item["time"], side, elapsed),
        }
        for side in ARMS
    }
    entry = {
        "subject": subjects["candidate"], "rating": rating, "reason": reason,
        **readings["candidate"],
        "runs": runs, "notes": _notes(rows, main_metric, rating, labels, runs),
        "technical": {
            "roles": roles, "baseline_id": item["baseline_id"], "candidate_sha": item["candidate_sha"],
            "plan_sha256": plan["plan_sha256"], "result_sha256": checksum,
            "level": plan["level"], "split": plan["split"],
            "thresholds": _rules(plan),
            "gaps": list(dict.fromkeys(row["code"] for row in result["reasons"])),
        },
    }
    return _Series(plan, path, ref.get("label"), result, item["kind"], item["preliminary"],
                   subjects["baseline"], entry, readings, frozenset(row["status"] for row in rows),
                   len(item["regressions"]), evidence)


@dataclass
class _Inputs:
    selectors: dict[str, dict]
    records: dict[str, dict[str, tuple[dict, str]]]
    checksums: dict[str, str]
    evidence: dict[str, dict]
    used: set[tuple[str, str]] = field(default_factory=set)
    identities: set[str] = field(default_factory=set)
    plans: set[str] = field(default_factory=set)

    def series(
        self, ref: dict, path: str, labels: dict, config: dict | None = None, *, section_path: str,
    ) -> _Series:
        name, sid = ref["result"], ref["series_id"]
        source = self.records.get(name, {})
        require(sid in source, path, "missing_series")
        result, record_path = source[sid]
        plan = result["plan"]
        require(sid not in self.identities and plan["plan_sha256"] not in self.plans, path, "duplicate_id")
        kind = plan["variable"]["kind"]
        kinds = {"configuration"} if config is not None else {"model", "role"}
        require(plan["purpose"] == "omp_quality", path + ".plan.purpose")
        require(kind in kinds, path + ".plan.variable.kind")
        _measurement_validation(result, record_path)
        self.used.add((name, sid))
        self.identities.add(sid)
        self.plans.add(plan["plan_sha256"])
        return _series(
            result, path, ref, self.checksums[name], self.selectors, labels, config, self.evidence[name],
            section_path=section_path,
        )


def _inputs(
    results: dict[str, dict], result_sha256: dict[str, str], synthetic: bool, selectors: dict[str, dict],
) -> _Inputs:
    records, checksums, evidence = {}, {}, {}
    for name, result in results.items():
        validate_history(result)
        path = f"results[{name}]"
        require(result.get("synthetic", False) is synthetic, path + ".synthetic", "mixed_synthetic")
        require(name in result_sha256, path + ".sha256", "missing_field")
        checksum = result_sha256[name]
        sha(checksum, path + ".sha256")
        checksums[name] = checksum
        source = {}
        for index, entry in enumerate(result["series"]):
            row = f"{path}.series[{index}]"
            require(entry["plan"] is not None, row + ".plan", "missing_field")
            sid = entry["series_id"]
            require(sid not in source, row, "duplicate_id")
            source[sid] = entry, row
        records[name] = source
        evidence_index = result.get("evidence")
        require(isinstance(evidence_index, dict), path + ".evidence")
        for ref, proof in evidence_index.items():
            require(isinstance(proof, dict), f"{path}.evidence[{ref}]")
        evidence[name] = evidence_index

    return _Inputs(selectors, records, checksums, evidence)


@dataclass
class _Group:
    kind: str
    series: list[_Series] = field(default_factory=list)
    differences: list[str] = field(default_factory=list)
    fingerprints: dict[tuple[str, str | None], tuple[str, str | None]] = field(default_factory=dict)

    def append(self, series: _Series) -> None:
        for side in ARMS:
            key = series.key(side)
            fingerprint = _fingerprint(series.plan, side)
            require(
                self.fingerprints.setdefault(key, fingerprint) == fingerprint,
                series.path + f".plan.{side}", "identity_conflict",
            )
        self.series.append(series)

    @property
    def label(self) -> str:
        if self.series and (label := self.series[0].label):
            return label
        if self.differences:
            return difference_label(self.differences)
        return "Seria główna"


def _groups(series: list[_Series]) -> list[_Group]:
    main = _Group("main")
    groups = [main]
    if not series:
        return groups

    first = series[0].plan
    other = []
    for row in series:
        if differences := row_differences(first, row.plan):
            other.append((row, differences))
        else:
            main.append(row)

    candidates = {_fingerprint(row.plan, "candidate") for row in main.series}
    for row, differences in other:
        direct = (
            "baseline" in differences and set(differences) <= _DIRECT_DIFFERENCES
            and all(_fingerprint(row.plan, side) in candidates for side in ARMS)
        )
        kind = "direct" if direct else "separate"
        group = next(
            (value for value in groups[1:] if value.kind == kind
             and not row_differences(value.series[0].plan, row.plan)),
            None,
        )
        if group is None:
            group = _Group(kind, differences=differences)
            groups.append(group)
        group.append(row)

    return groups


def _range(readings: Iterable[dict], key: str) -> dict:
    readings = list(readings)
    values = [row for row in readings if row["value"] is not None]
    if not values:
        return {"min": None, "max": None, "unit": readings[0]["unit"] if readings else None,
                "display": readings[0]["display"] if readings else _NOT_MEASURED}
    if any(row.get("partial") for row in values):
        values = [row for row in values if not row.get("partial")] or values
    if len({(row["unit"], row.get("basis"), row.get("label")) for row in values}) > 1:
        return {"min": None, "max": None, "unit": None, "display": _NOT_MEASURED}

    low = min(values, key=lambda row: row["value"])
    high = max(values, key=lambda row: row["value"])
    minimum, maximum = low["value"], high["value"]
    unit = low["unit"]
    display = low["display"]
    if minimum != maximum:
        partial = low.get("partial", False)
        if key == "cost":
            display = f"{amount(minimum, unit).removesuffix(f' {unit}')}–{amount(maximum, unit)}"
        elif key == "time":
            display = (
                f"{elapsed(minimum)}–{elapsed(maximum)}" if partial
                else f"{low['display']}–{high['display']}"
            )
        else:
            display = "–".join(metric_value({"value": value}, unit) for value in (minimum, maximum))
        if partial:
            display += " (niepełna seria)"
    return {"min": minimum, "max": maximum, "unit": unit, "display": display}


def _group_doc(group: _Group) -> dict:
    reference, measure_label, cost_per = None, None, None
    entries = []
    if group.series:
        first = group.series[0]
        measure_label = first.readings["baseline"]["measure"]["label"]
        cost_per = COST_UNITS[first.work]
        reference = {"subject": first.baseline, **{
            key: _range((series.readings["baseline"][key] for series in group.series), key)
            for key in ("measure", "cost", "time")
        }}
        reference_label = "punkt odniesienia"
        if group.kind == "main":
            reference_label = "obecny zestaw" if first.baseline["model"] is None else "obecny model"
        for row in group.series:
            entry = row.entry
            if row.regression_count:
                note = (f"Zadania, które {reference_label} zawsze kończył poprawnie, "
                        f"a ten nie: {row.regression_count}")
                entry = dict(entry, notes=[*entry["notes"], note])
            entries.append(entry)
    return {
        "label": group.label, "kind": group.kind, "differences": group.differences,
        "preliminary": any(row.preliminary for row in group.series),
        "cost_per": cost_per, "measure_label": measure_label, "reference": reference,
        "entries": entries,
    }


@dataclass
class _Variant:
    series: list[_Series] = field(default_factory=list)

    @property
    def subject(self) -> dict:
        return self.series[0].subject

    @property
    def ratings(self) -> set[str]:
        return {row.entry["rating"] for row in self.series if row.entry["rating"] in _DECISIVE}

    def supporting(self, rating: str) -> list[_Series]:
        return [row for row in self.series if row.entry["rating"] == rating]


def _variants(group: _Group) -> dict[tuple, _Variant]:
    variants = defaultdict(_Variant)
    for row in group.series:
        variants[row.key("candidate")].series.append(row)
    return variants


def _joined(names: Iterable[str]) -> str:
    values = list(names)
    if len(values) < 2:
        return "".join(values)
    return ", ".join(values[:-1]) + " i " + values[-1]


@dataclass(frozen=True)
class _Extreme:
    subject: dict | None
    text: str
    unresolved: bool = False
    series: tuple[_Series, ...] = ()

    def public(self) -> dict:
        return {"subject": self.subject, "text": self.text}


def _dominance(direct: list[_Series]) -> dict[frozenset, set[tuple | None]]:
    pairs = defaultdict(set)
    for row in direct:
        candidate, baseline = row.key("candidate"), row.key("baseline")
        pair = pairs[frozenset((candidate, baseline))]
        if row.entry["rating"] == "insufficient":
            continue
        statuses = row.quality_statuses
        if "better" in statuses and statuses <= {"better", "same"}:
            pair.add((candidate, baseline))
        elif "worse" in statuses and statuses <= {"worse", "same"}:
            pair.add((baseline, candidate))
        else:
            pair.add(None)
    return pairs


def _extreme(
    variants: dict[tuple, _Variant], rating: str, reference: dict, pairs: dict[frozenset, set[tuple | None]],
) -> _Extreme:
    best = rating == "better"
    adjective = "najlepszy" if best else "najgorszy"
    opening = f"Nie wiadomo, który jest {adjective}: "
    trend = RATINGS[rating]
    mixed = [value.subject["name"] for value in variants.values() if len(value.ratings) > 1 and rating in value.ratings]
    if mixed:
        return _Extreme(None, f"{opening}serie dla {_joined(mixed)} dały różne wyniki.", unresolved=True)

    eligible = {key: value for key, value in variants.items() if value.ratings == {rating}}
    reference_name = reference["name"]
    comparison = f"niż obecny model ({reference_name})" if reference["model"] is not None else "niż obecny zestaw"
    if len(eligible) == 1:
        value = next(iter(eligible.values()))
        return _Extreme(value.subject, f"{value.subject['name']} jako jedyny wypadł {trend} {comparison}.",
                        series=tuple(value.supporting(rating)))

    if eligible:
        for key, value in eligible.items():
            if all(pairs.get(frozenset((key, rival))) == {((key, rival) if best else (rival, key))}
                   for rival in eligible if rival != key):
                text = f"{value.subject['name']} wypadł {trend} w bezpośrednim porównaniu z każdym z pozostałych."
                return _Extreme(value.subject, text, series=tuple(value.supporting(rating)))
        names = _joined(value.subject["name"] for value in eligible.values())
        tested = all(frozenset(pair) in pairs for pair in combinations(eligible, 2))
        tail = ("bezpośrednie porównanie tego nie rozstrzygnęło" if tested
                else "nie porównano ich bezpośrednio na tych samych zadaniach")
        return _Extreme(None, f"{opening}{names} wypadły {trend} {comparison}, ale {tail}.", unresolved=True)

    if not any(len(value.ratings) == 1 for value in variants.values()):
        scope = "w porównaniu konfiguracji" if reference["model"] is None else "na tym etapie"
        return _Extreme(None, f"Nie wiadomo: {scope} nie ma jeszcze pełnego wyniku.", unresolved=True)
    label = "model" if reference["model"] is not None else "zestaw"
    return _Extreme(reference if best else None, f"Żaden sprawdzony {label} nie wypadł {trend} niż obecny.")


def _latest(extreme: _Extreme) -> _Series | None:
    return max(
        extreme.series,
        key=lambda row: timestamp(row.result["execution"]["ended_at"], row.path) if row.result["execution"]["ended_at"]
        else timestamp(row.plan["frozen_at"], row.path),
        default=None,
    )


def _cost(best: _Extreme, worst: _Extreme) -> dict:
    if best.unresolved or worst.unresolved:
        return {"delta": None, "text": _COST_UNAVAILABLE}
    first, second = _latest(best), _latest(worst)
    left, right = first or second, second or first
    if left is None or right is None:
        return {"delta": None, "text": _COST_UNAVAILABLE}
    left_side, right_side = ("candidate" if first else "baseline"), ("candidate" if second else "baseline")
    if left.key(left_side) == right.key(right_side):
        return {"delta": None, "text": _COST_UNAVAILABLE}

    before, after = left.readings[left_side]["cost"], right.readings[right_side]["cost"]
    unit, basis = before["unit"], before["basis"]
    compatible = (
        before["state"] == after["state"] == "measured"
        and unit == after["unit"] and basis == after["basis"]
    )
    if compatible and basis == "tariff":
        versions = left.tariff_versions(left_side) | right.tariff_versions(right_side)
        compatible = len(versions) == 1 and None not in versions
    if not compatible:
        return {"delta": None, "text": _COST_INCOMPATIBLE}

    def name(row: _Series, side: str, extreme: _Extreme, other: _Extreme) -> str:
        subject = row.subject if side == "candidate" else row.baseline
        support = extreme.series if side == "candidate" else other.series
        return subject["name"] + (" (z najnowszej serii)" if len(support) > 1 else "")

    a, b = before["value"], after["value"]
    delta = a - b
    change = (
        f"Lepszy wynik kosztował o {amount(abs(delta), unit)} {'więcej' if delta > 0 else 'mniej'}."
        if delta else "Koszt był taki sam."
    )
    left_name = name(left, left_side, best, worst)
    right_name = name(right, right_side, worst, best)
    return {"delta": delta, "unit": unit, "basis": basis,
            "text": f"{left_name}: {amount(a, unit)}, {right_name}: {amount(b, unit)} {COST_UNITS[left.work]}. {change}"}


def _confirmed(series: tuple[_Series, ...]) -> bool:
    if len(series) < 2:
        return False
    trials = [proofs for row in series if (proofs := row.candidate_proofs())]
    return any(left.isdisjoint(right) for left, right in combinations(trials, 2))


def _separate_subjects(groups: list[_Group]) -> dict[str, tuple[dict, _Group]]:
    main = {value["model"] for row in groups[0].series for value in (row.subject, row.baseline)}
    separate = {}
    for group in groups:
        if group.kind == "separate":
            for row in group.series:
                for subject in (row.subject, row.baseline):
                    if subject["model"] is not None and subject["model"] not in main:
                        separate.setdefault(subject["model"], (subject, group))
    return separate


def _summary(
    groups: list[_Group], reference: dict, gap: str | None, untested: list[str], names: dict,
    separate: dict[str, tuple[dict, _Group]],
) -> dict:
    variants = _variants(groups[0])
    direct = [row for group in groups if group.kind == "direct" for row in group.series]
    pairs = _dominance(direct)
    best = _extreme(variants, "better", reference, pairs)
    worst = _extreme(variants, "worse", reference, pairs)
    configurations = reference["model"] is None
    unknown = [gap] if gap is not None else []
    for value in variants.values():
        if not value.ratings:
            reasons = dict.fromkeys(REASONS[row.entry["reason"]] for row in value.series)
            unknown.append(f"{value.subject['name']}: {', '.join(reasons)}.")
    for value in variants.values():
        ratings = value.ratings
        if len(ratings) > 1:
            labels = ", ".join(RATINGS[rating] for rating in _DECISIVE if rating in ratings)
            unknown.append(f"Serie dla {value.subject['name']} dały różne wyniki: {labels}.")

    if groups[0].series:
        unknown.extend(dict.fromkeys(value.text for value in (best, worst) if value.unresolved))
    elif gap is None:
        unknown.append("Nie ma jeszcze pełnej serii porównań konfiguracji." if configurations
                       else "Na tym etapie nie było jeszcze pełnej serii.")
    if best.series and sum(len(value.ratings) == 1 for value in variants.values()) >= 3 and not _confirmed(best.series):
        unknown.append(f"Przewagę {best.subject['name']} trzeba potwierdzić drugą serią, "
                       "bo przy kilku porównywanych modelach łatwiej o przypadkowy wynik.")
    for subject, group in separate.values():
        unknown.append(f"{subject['name']}: porównano go w osobnej serii ({difference_label(group.differences)}), "
                       "więc nie wiadomo, jak wypada na tle pozostałych.")
    if untested:
        unknown.append(f"Nie testowano: {_joined(names[key]['name'] for key in untested)}.")
    if any(row.preliminary for group in groups if group.kind != "separate" for row in group.series):
        unknown.append("To wynik wstępny, sprzed próby końcowej.")
    subjects = "konfiguracje" if configurations else "modele"
    return {"best": best.public(), "worst": worst.public(), "cost": _cost(best, worst),
            "unknown": unknown or [f"Wszystkie zaplanowane {subjects} mają tu pełny wynik."]}


def _part(
    part: dict, series: list[_Series], current: dict, lineup: list[str], models: dict[str, dict],
) -> tuple[dict, dict]:
    _name_variants(subject for row in series for subject in (row.baseline, row.subject))
    groups = _groups(series)
    tested = {subject["model"] for row in series for subject in (row.baseline, row.subject)}
    untested = [model for model in lineup if model not in tested]
    reference = series[0].baseline if series else current
    separate = _separate_subjects(groups)
    return {
        "groups": [_group_doc(group) for group in groups],
        "summary": _summary(groups, reference, part["gap"], untested, models, separate),
        "untested": untested,
    }, {mid: group.label for mid, (_, group) in separate.items()}


def _block(
    subject: dict, *, current_model: str, rating: str | None,
    values: dict | None = None, note: str | None = None, pilot: list[str] | None = None,
) -> dict:
    values = values or {}
    model = subject["model"]
    return {
        "model": model, "name": subject["name"], "current": model == current_model,
        "rating": rating, **{key: values.get(key) for key in ("measure", "cost", "time")},
        "note": note, "pilot": pilot or [],
    }


def _overview_rows(
    stage: dict, part: dict, vendors: list[str], models: dict[str, dict],
    pilots: dict[str, list[str]], separate: dict[str, str],
) -> Iterable[dict]:
    current = stage["current"]
    lineup = {row["model"]: row["note"] for row in stage["lineup"]}
    for group in part["groups"]:
        if group["kind"] == "direct":
            continue
        main = group["kind"] == "main"
        cells: dict[str, list[dict]] = {vendor: [] for vendor in vendors}

        def append(block: dict) -> None:
            cells[models[block["model"]]["vendor"]].append(block)

        reference = group["reference"]
        if reference:
            subject = reference["subject"]
            mid = subject["model"]
            append(_block(subject, current_model=current, rating=None, values=reference,
                          note=lineup.get(mid), pilot=pilots.get(mid)))
        elif main:
            append(_block(_subject(models[current]), current_model=current, rating="untested",
                          note=lineup[current], pilot=pilots.get(current)))

        by_model = defaultdict(list)
        for entry in group["entries"]:
            by_model[entry["subject"]["model"]].append(entry)
        order = lineup if main else by_model
        for mid in order:
            if mid in by_model:
                for entry in by_model[mid]:
                    note = " · ".join(filter(None, (lineup.get(mid), *entry["notes"]))) or None
                    append(_block(entry["subject"], current_model=current, rating=entry["rating"],
                                  values=entry, note=note, pilot=pilots.get(mid)))
            elif main and mid != current:
                label = separate.get(mid)
                separate_text = f"Tylko w osobnej serii: {label}." if label else None
                note = " · ".join(filter(None, (lineup[mid], separate_text))) or None
                append(_block(_subject(models[mid]), current_model=current, rating="separate" if label else "untested",
                              note=note, pilot=pilots.get(mid)))

        yield {"stage": stage["id"], "part": part["id"], "label": group["label"],
               "differences": group["differences"], "measure_label": group["measure_label"],
               "cost_per": group["cost_per"], "cells": cells}


def _pilot_values(row: dict, side: str) -> dict:
    by_label = {measure["label"]: measure for measure in row["measures"]}
    main = next((by_label[label] for label in _PILOT_MEASURES if label in by_label), {})
    measure, cost, seconds = main.get(side), row["cost_usd"][side], row["wall_s"][side]
    unit = main.get("unit")
    return {
        "measure": {"label": main.get("label"), "unit": unit, "value": measure,
                    "display": metric_value({"value": measure}, unit) if measure is not None else _NOT_MEASURED},
        "cost": {"value": cost, "unit": "USD", "display": amount(cost) if cost is not None else _NOT_MEASURED},
        "time": {"value": seconds, "unit": "s",
                 "display": elapsed(seconds) if seconds is not None else _NOT_MEASURED},
    }


def _pilot_reason(row: dict) -> str | None:
    if row["verdict"] != "stop":
        return None
    reasons = []
    failed = [measure["label"] for measure in row["measures"] if measure["holds"] is False]
    if failed:
        reasons.append(f"nie spełniono progu: {', '.join(failed)}")
    if row["reliability_failures"]:
        reasons.append(f"próby niespełniające warunków pilota: {row['reliability_failures']}")
    return "; ".join(reasons) or None


def _pilot(
    pilots: dict, selectors: dict[str, dict], models: dict[str, dict], vendors: list[str], stages: list[dict],
) -> tuple[dict, dict]:
    results = []
    by_stage = defaultdict(list)
    verdicts = defaultdict(lambda: defaultdict(list))
    for index, row in enumerate(pilots["results"]):
        public = dict(row, reason=_pilot_reason(row))
        for side in ARMS:
            variant = row[side]
            if variant is None:
                continue
            model = selectors.get(variant["model"])
            require(model is not None, f"pilot.results[{index}].{side}.model", "unknown_model")
            public[side] = _subject(model, variant["reasoning"])
        verdicts[row["stage"]][public["candidate"]["model"]].append(row["verdict"])
        by_stage[row["stage"]].append(public)
        results.append(public)

    rows = []
    for stage in stages:
        sid = stage["id"]
        stage_results = by_stage.get(sid, [])
        if not stage_results:
            continue
        current = stage["current"]
        _name_variants(row[side] for row in stage_results for side in ARMS if row[side] is not None)
        references = defaultdict(list)
        cells: dict[str, list[dict]] = {vendor: [] for vendor in vendors}

        def append(block: dict) -> None:
            cells[models[block["model"]]["vendor"]].append(block)

        for row in stage_results:
            if row["baseline"] is not None:
                references[_variant(row["baseline"])].append(row)
        for group in references.values():
            subject = group[0]["baseline"]
            values = [_pilot_values(row, "baseline") for row in group]
            ranges = {key: _range((value[key] for value in values), key) for key in ("measure", "cost", "time")}
            ranges["measure"]["label"] = values[0]["measure"]["label"]
            append(_block(subject, current_model=current, rating=None, values=ranges))
        for row in stage_results:
            append(_block(row["candidate"], current_model=current, rating=row["verdict"],
                          values=_pilot_values(row, "candidate"), note=row["reason"]))

        rows.append({"stage": sid, "cells": cells})

    return {"pilots": pilots["pilots"], "results": results, "rows": rows}, verdicts


def build_comparison(
    definition: dict, results: dict[str, dict], pilots: dict, *, result_sha256: dict[str, str],
) -> dict:
    """Compare frozen series by work stage, keeping preliminary pilots separate."""
    validate_definition(definition)
    synthetic = definition["synthetic"]
    models = {model["id"]: model for model in definition["models"]}
    selectors = {selector: model for model in models.values() for selector in model["selectors"]}
    vendors = [vendor["id"] for vendor in definition["vendors"]]
    inputs = _inputs(results, result_sha256, synthetic, selectors)
    require(pilots["synthetic"] is None or pilots["synthetic"] is synthetic, "pilot.synthetic", "mixed_synthetic")
    pilot, pilot_verdicts = _pilot(pilots, selectors, models, vendors, definition["stages"])

    stages, overview = [], []
    for index, stage in enumerate(definition["stages"]):
        sid = stage["id"]
        lineup = [row["model"] for row in stage["lineup"]]
        current = _subject(models[stage["current"]])
        parts = []
        for j, part in enumerate(stage["parts"]):
            part_id = sid if len(stage["parts"]) == 1 else f"{sid}-{j + 1}"
            part_path = f"model_report.stages[{index}].parts[{j}]"
            series = []
            for k, ref in enumerate(part["series"]):
                row_path = f"{part_path}.series[{k}]"
                row = inputs.series(ref, row_path, part["measures"], section_path=part_path)
                require(row.subject["model"] in lineup, row_path + ".plan.candidate", "lineup_mismatch")
                if not series:
                    require(row.baseline["model"] == current["model"], row_path + ".plan.baseline", "lineup_mismatch")
                series.append(row)
            public, separate = _part(part, series, current, lineup, models)
            public.update(id=part_id, name=part["name"])
            parts.append(public)
            overview.extend(_overview_rows(stage, public, vendors, models, pilot_verdicts.get(sid, {}), separate))

        stages.append(dict(stage, **STAGES[sid], parts=parts))

    configs = definition["configurations"]
    config_path = "model_report.configurations"
    config_items, config_series = {}, []
    config_subjects: dict[tuple[str, str | None], dict] = {}
    for index, config in enumerate(configs["items"]):
        config_items[config["id"]] = {key: config[key] for key in ("id", "name", "description")}
        identity = None
        for j, ref in enumerate(config["series"]):
            path = f"{config_path}.items[{index}].series[{j}]"
            row = inputs.series(ref, path, configs["measures"], config, section_path=config_path)
            fingerprint = _fingerprint(row.plan, "candidate")
            require(identity is None or identity == fingerprint, path + ".plan.candidate", "identity_conflict")
            identity = fingerprint
            config_subjects.setdefault(fingerprint, row.subject)
            config_series.append(row)

    if config_series:
        first = config_series[0]
        current_fingerprint = _fingerprint(first.plan, "baseline")
        require(current_fingerprint not in config_subjects, first.path + ".plan.baseline", "lineup_mismatch")
        for row in config_series:
            fingerprint = _fingerprint(row.plan, "baseline")
            if fingerprint != current_fingerprint:
                if subject := config_subjects.get(fingerprint):
                    row.baseline.update(subject)
                else:
                    row.baseline["name"] = "Inny zestaw odniesienia"

    configurations, _ = _part(configs, config_series, _CURRENT_CONFIGURATION, list(config_items), config_items)
    configurations["items"] = list(config_items.values())

    for name, entries in inputs.records.items():
        for sid, (entry, path) in entries.items():
            if entry["plan"]["purpose"] == "omp_quality" and entry["plan"]["variable"]["kind"] in {
                "model", "role", "configuration",
            }:
                require((name, sid) in inputs.used, path, "unlisted_series")

    doc = {
        "kind": "model_comparison", "schema_version": 1,
        **{key: definition[key] for key in ("synthetic", "title", "date", "approval", "vendors")},
        "models": [{key: value for key, value in model.items() if not synthetic or key != "selectors"}
                   for model in models.values()],
        "ratings": RATINGS, "glossary": GLOSSARY, "overview": overview, "stages": stages,
        "configurations": configurations, "pilot": pilot,
        "results": [{"name": name, "sha256": checksum} for name, checksum in sorted(inputs.checksums.items())],
    }
    return dict(doc, report_id="AVM-" + digest(doc)[:12])
