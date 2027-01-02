#!/usr/bin/env python3
"""Generate private synthetic inputs and a publishable comparison in --out/report.

Publish only the report subdirectory. Frozen inputs and intermediate reports
retain the experiment selectors required by the evaluation contract.
"""

import argparse
import errno
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from av_eval import model_report, report
from av_eval_examples import example_experiments, save
from av_eval_report_examples import (
    ROOT_NAME,
    Repetition,
    Series,
    Trial,
    example_bundle,
    example_profile,
    example_series,
    runs,
)
from eval_contract import Invalid, encode


DATE = datetime(2026, 12, 31, tzinfo=UTC)
CASES = ("case-1", "case-2", "case-3", "case-4")
MEASURES = {"success_rate": "udane próby"}
ALFA, ALFA_MINI, BETA, GAMMA, DELTA = "alfa", "alfa-mini", "beta", "gamma", "delta"
VENDORS = (
    ("north", "Północ"), ("south", "Południe"), ("east", "Wschód"), ("west", "Zachód"),
)
MODELS = (
    (ALFA, "Alfa", "north", "anthropic/claude-opus-5-6"),
    (ALFA_MINI, "Alfa Mini", "north", None),
    (BETA, "Beta", "south", "openai-codex/gpt-6.2-sol"),
    (GAMMA, "Gamma", "east", "google-ai-ultra/gemini-4-neon"),
    (DELTA, "Delta", "west", None),
)
STAGE_TEXTS = {
    "planning": (
        "Zaplanować zapisywanie koszyka na później w sklepie internetowym.",
        "Plan obejmuje wszystkie wymagania i da się go wykonać bez dopytywania.",
        ["model"],
        "Plan pomija produkt, który zniknął z oferty po zapisaniu koszyka.",
    ),
    "plan_check": (
        "Znaleźć celowo usunięty krok w planie zapisywania koszyka.",
        "Model wskazuje brakujący krok i nie zgłasza błędów, których nie ma.",
        ["test"],
        "Model chwali plan i nie zauważa brakującego kroku.",
    ),
    "coding": (
        "Poprawić licznik koszyka, który po usunięciu produktu pokazuje starą liczbę.",
        "Ukryte testy przechodzą, a wcześniejsze nadal działają.",
        ["test"],
        None,
    ),
    "code_review": (
        "Znaleźć jeden celowo dodany błąd w zmianie formularza logowania.",
        "Model znajduje błąd i nie zgłasza fałszywych alarmów.",
        ["model", "person"],
        "Model zgłasza drobiazgi, a pomija błąd, który psuje logowanie.",
    ),
    "findings_check": (
        "Sprawdzić, czy uwaga „hasło trafia do dziennika zdarzeń” jest prawdziwa.",
        "Model poprawnie rozstrzyga, czy uwaga jest prawdziwa.",
        ["person"],
        "Model odrzuca prawdziwą uwagę, bo nie sprawdził wszystkich miejsc w kodzie.",
    ),
    "test_planning": (
        "Spisać, co sprawdzić po dodaniu kodów rabatowych do koszyka.",
        "Plan testów obejmuje wszystkie wymagania i da się go wykonać.",
        ["person"],
        "Plan testów pomija kod, który stracił ważność.",
    ),
    "app_testing": (
        "Sprawdzić, czy po wpisaniu złego hasła strona pokazuje komunikat o błędzie.",
        "Model wydaje poprawny wynik testu i pokazuje dowód.",
        ["test"],
        "Model uznaje test za zaliczony bez dowodu.",
    ),
    "coordination": (
        "Doprowadzić od zlecenia do gotowej zmiany filtr cen w katalogu produktów.",
        "Gotowa zmiana przechodzi niezależne testy bez pomocy człowieka.",
        ["test"],
        "Model kończy zadanie, choć jeden z etapów się nie udał.",
    ),
}
PILOT_PAIRS = (("t1", 1), ("t1", 2), ("t2", 1))


@dataclass(frozen=True)
class Candidate:
    model: str
    trials: tuple[Repetition, ...]
    stop: str | None = None


@dataclass(frozen=True)
class Baseline:
    model: str
    trials: tuple[Repetition, ...]
    candidates: tuple[Candidate, ...]
    baseline_id: str | None = None
    suffix: str = ""


def _selector(model: str) -> str:
    return f"demo-{model}"


def _write_series(directory: Path, specs: dict[str, Series], profile: dict) -> Path:
    save(directory, "profile.json", profile)
    series = [example_series(directory, sid, spec, profile, DATE) for sid, spec in specs.items()]
    save(directory, "bundle.json", example_bundle(series))
    out = directory / "report"
    report(directory / "bundle.json", directory / "profile.json", {ROOT_NAME: directory}, out)

    return out / "result.json"


def _model_part(
    root: Path, results: dict[str, Path], part_id: str, work: str, role: str, *baselines: Baseline,
    name: str | None = None,
) -> dict:
    refs = []
    for baseline in baselines:
        result_name = part_id + baseline.suffix
        specs = {
            f"{part_id}-{candidate.model}{baseline.suffix}": Series(
                baseline.trials, candidate.trials, work=work, cases=CASES,
                stop=candidate.stop, candidate_model=_selector(candidate.model),
            )
            for candidate in baseline.candidates
        }
        profile = example_profile(
            *specs.values(), baseline_id=baseline.baseline_id or f"{part_id}-omp",
            baseline_model=_selector(baseline.model), role=role,
        )
        results[result_name] = _write_series(root / result_name, specs, profile)
        refs.extend({"result": result_name, "series_id": sid} for sid in specs)

    return {"name": name, "gap": None, "measures": MEASURES, "series": refs}


def _stage(stage_id: str, current: str, *parts: dict) -> dict:
    example, success, checked_by, typical_error = STAGE_TEXTS[stage_id]
    lineup = [
        {"model": mid, "note": "wejdzie do porównania, jeśli spełni progi pilota"
         if stage_id == "test_planning" and mid == ALFA_MINI else None}
        for mid, *_ in MODELS
    ]
    return {
        "id": stage_id, "example": example, "success": success, "checked_by": checked_by, "typical_error": typical_error,
        "current": current, "lineup": lineup, "parts": list(parts),
    }


def _stages(root: Path, results: dict[str, Path]) -> list[dict]:
    retry = ((Trial("t", 3, 1800), Trial("-", 7, 5400)),)
    gamma_api = runs("+++++---", 1, 180)
    delta_api = runs("++++++++", 1, 160)
    return [
        _stage("planning", ALFA, _model_part(root, results, "planning", "plan", "plan",
            Baseline(ALFA, runs("+++++---", 4, 600), (
                Candidate(BETA, runs("++++++++", 6, 480)),
                Candidate(GAMMA, runs("++------", 1, 300)),
                Candidate(DELTA, runs("++++++--", 4, 600)),
            )),
        )),
        _stage("plan_check", BETA, _model_part(root, results, "plan_check", "plan_review", "advisor",
            Baseline(BETA, runs("++++----", 2, 300), (
                Candidate(ALFA, runs("+++++++-", 3, 360)),
                Candidate(GAMMA, runs("+++++++-", 1, 240)),
            )),
        )),
        _stage("coding", BETA, {
            "name": None,
            "gap": "Nie było jeszcze serii, która porównuje modele piszące kod. Są tylko wstępne piloty.",
            "measures": MEASURES,
            "series": [],
        }),
        _stage("code_review", ALFA, _model_part(root, results, "code_review", "review", "code_review",
            Baseline(ALFA, runs("++++++--", 2, 400), (
                Candidate(BETA, runs("+++", 2, 400) + runs("t", 1, 900), stop="interrupted"),
                Candidate(GAMMA, runs("++++++--", 1, 300)),
            )),
        )),
        _stage("findings_check", BETA, _model_part(root, results, "findings_check", "decision", "challenger",
            Baseline(BETA, runs("++++++--", 1, 60), (Candidate(ALFA_MINI, runs("+++-----", 2, 90)),)),
            Baseline(BETA, runs("++++----", 1, 60), (Candidate(DELTA, runs("++++++++", 1, 60)),),
                     baseline_id="older-omp", suffix="-older"),
        )),
        _stage("test_planning", ALFA, _model_part(root, results, "test_planning", "plan", "qa:test-planner",
            Baseline(ALFA, runs("+++++++-", 3, 500), (
                Candidate(BETA, runs("++++++--", 2, 450)),
                Candidate(GAMMA, runs("+++-----", 1, 300)),
            )),
        )),
        _stage("app_testing", BETA,
            _model_part(root, results, "app_testing-1", "scenario", "qa:be-tester",
                Baseline(BETA, runs("++------", 1, 200), (Candidate(GAMMA, gamma_api), Candidate(DELTA, delta_api))),
                Baseline(GAMMA, gamma_api, (Candidate(DELTA, delta_api),), baseline_id="gamma-omp", suffix="-direct"),
                name="Testy API",
            ),
            _model_part(root, results, "app_testing-2", "scenario", "qa:fe-tester",
                Baseline(BETA, runs("++++----", 2, 300), (
                    Candidate(ALFA_MINI, runs("+++++---", 2, 280)),
                    Candidate(DELTA, runs("+-------", 1, 240)),
                )),
                name="Testy strony",
            ),
        ),
        _stage("coordination", ALFA, _model_part(root, results, "coordination", "card", "default",
            Baseline(ALFA, runs("+++++++-", 10, 3600), (
                Candidate(ALFA_MINI, retry + runs("+++----", 7, 3000)),
                Candidate(BETA, runs("++++++--", 9, 3300)),
            )),
        )),
    ]


def _configurations(root: Path, results: dict[str, Path]) -> dict:
    experiments = example_experiments()
    base, candidate_b = (experiments[key] for key in ("experiment.json", "experiment-candidate.json"))
    candidate_c = dict(candidate_b, roles=dict(candidate_b["roles"], default=candidate_b["roles"]["executor"]))
    baseline = runs("++++++--", 12, 4000)
    specs = {
        f"configuration-{name}": Series(
            baseline, candidate, work="card", cases=CASES, candidate_model=f"set-{name}",
            comparison="configuration", experiments=(base, experiment),
        )
        for name, candidate, experiment in (
            ("b", runs("++++++--", 8, 3600), candidate_b),
            ("c", runs("+++-----", 6, 3000), candidate_c),
        )
    }
    result_name = "configurations"
    profile = example_profile(*specs.values(), baseline_id="configurations-omp", experiment=base)
    results[result_name] = _write_series(root / result_name, specs, profile)
    descriptions = {
        "a": "Wszystkie etapy obsługuje jeden producent.",
        "b": "Planowanie przejmuje model innego producenta, reszta bez zmian.",
        "c": "Planowanie i prowadzenie zadania przejmują modele innych producentów.",
    }
    items = []
    for name, description in descriptions.items():
        sid = f"configuration-{name}"
        refs = [{"result": result_name, "series_id": sid}] if sid in specs else []
        items.append({"id": f"set-{name}", "name": f"Zestaw {name.upper()}", "description": description, "series": refs})

    return {"gap": None, "measures": MEASURES, "items": items}


def _pilot_trial(model: str, pair: tuple[str, int], seconds: int, usd: str, finished: datetime) -> dict:
    task, rep = pair
    return {
        "role": "impl", "arm": model, "model": f"{_selector(model)}:high", "task": task, "rep": rep,
        "attempt": 1, "outcome": "completed", "finished": finished.isoformat(),
        "cost_list_usd": Decimal(usd), "wall_s": seconds, "synthetic": True,
    }


def _pilot_trials(model: str, seconds: tuple[int, ...], costs: tuple[str, ...], finished: datetime) -> list[dict]:
    return [_pilot_trial(model, pair, duration, cost, finished)
            for pair, duration, cost in zip(PILOT_PAIRS, seconds, costs, strict=True)]


def _pilot_decision(model: str, successes: str, *, holds: bool) -> dict:
    return {
        "role": "impl", "candidate": model, "baseline": BETA, "pairs": PILOT_PAIRS,
        "verdict": "warto dalej testować" if holds else "nie warto",
        "reliability_failures": [],
        "conditions": {"hidden_test_passed": {"candidate": Decimal(successes), "baseline": Decimal("1.0"), "holds": holds}},
    }


def _write_pilot(root: Path, folder: str, name: str, decisions: list[dict], trials: list[dict], *shared: str) -> dict:
    decision_file = f"{folder}/decisions.json"
    trial_file = f"{folder}/trials.jsonl"
    save(root, decision_file, decisions)
    (root / trial_file).write_bytes(b"".join(encode(trial) + b"\n" for trial in trials))
    return {"name": name, "root": ROOT_NAME, "decisions": decision_file, "trials": [trial_file, *shared]}


def _pilots(root: Path) -> list[dict]:
    first_date = DATE - timedelta(days=1)
    beta = _pilot_trials(BETA, (100, 200, 300), ("0.2", "0.4", "0.6"), first_date)
    gamma = _pilot_trials(GAMMA, (200, 400, 600), ("0.1", "0.3", "0.4"), first_date)
    failed = dict(gamma[0], outcome="harness_failure", wall_s=1000, cost_list_usd=Decimal("1.5"))
    gamma[0]["attempt"] = 2
    alfa = _pilot_trial(ALFA, PILOT_PAIRS[0], 200, "0.2", first_date)
    first = _write_pilot(root, "pilot-1", "Pierwszy pilot", [_pilot_decision(GAMMA, "1.0", holds=True)],
                         [*beta, failed, *gamma, alfa])

    mini = _pilot_trials(ALFA_MINI, (150, 150, 300), ("0.3", "0.3", "0.5"), DATE)
    delta = _pilot_trials(DELTA, (100, 100, 100), ("0.1", "0.1", "0.1"), DATE)
    control = _pilot_trial(BETA, ("t1", 0), 900, "9.0", DATE)
    second = _write_pilot(root, "pilot-2", "Uzupełnienie pilota",
                          [_pilot_decision(ALFA_MINI, "1.0", holds=True), _pilot_decision(DELTA, "0.5", holds=False)],
                          [*mini, *delta, control], *first["trials"])
    return [first, second]


def generate(root: Path) -> None:
    """Write the synthetic model comparison without replacing existing inputs."""
    root.mkdir(parents=True, exist_ok=True)
    if root.is_symlink() or any(root.iterdir()):
        raise FileExistsError(errno.EEXIST, "Example output already exists", root)

    date = DATE.date().isoformat()
    results: dict[str, Path] = {}
    definition = {
        "kind": "model_report", "schema_version": 1, "synthetic": True,
        "title": "Porównanie modeli na etapach pracy", "date": date, "approval": {"date": date, "ref": "AVH-128"},
        "vendors": [{"id": vid, "name": name, "producer": f"Firma {name}"} for vid, name in VENDORS],
        "models": [{"id": mid, "name": name, "vendor": vendor, "selectors": [_selector(mid), *([real] if real else [])]}
                   for mid, name, vendor, real in MODELS],
        "stages": _stages(root, results),
        "configurations": _configurations(root, results),
        "pilots": _pilots(root),
    }
    save(root, "definition.json", definition)
    model_report(root / "definition.json", results, {ROOT_NAME: root}, root / "report")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    try:
        generate(parser.parse_args().out)
    except (OSError, Invalid) as error:
        parser.error(str(error))
