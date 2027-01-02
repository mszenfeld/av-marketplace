"""Read recorded preliminary verdicts without treating pilots as frozen series."""

import hashlib
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from itertools import chain
from pathlib import Path

import eval_evidence
from eval_contract import (
    Invalid,
    encode,
    fields,
    items,
    loads,
    number,
    positive,
    require,
    text,
    timestamp,
)

_STAGES = {"plan": "planning", "impl": "coding", "review": "code_review", "qa": "app_testing"}
_VERDICTS = {
    "warto dalej testować": "continue",
    "nie warto": "stop",
    "odpada": "stop",
    "za mało danych": "insufficient",
}
_MEASURES = {
    "recall": ("wykryte znane błędy", "fraction"),
    "n_invalid": ("błędne uwagi na przegląd", "count"),
    "rubric_mean": ("ocena planu w skali 1–5", "count"),
    "blockers": ("poważne błędy na plan", "count"),
    "hidden_test_passed": ("zaliczone ukryte testy", "fraction"),
    "points": ("punkty za testy strony i API", "count"),
}

_Pair = tuple[str, int]
_ArmKey = tuple[str, str]
_Model = tuple[str, str]
_StageModel = tuple[str, str, str]
_TrialKey = tuple[str, str, str, int, int]


@dataclass(frozen=True)
class _Trial:
    role: str
    arm: str
    pair: _Pair
    attempt: int
    model: _Model
    outcome: str
    finished: date
    cost: Decimal | None
    wall: Decimal | None
    synthetic: bool
    record: dict

    @property
    def key(self) -> _TrialKey:
        return (self.role, self.arm, *self.pair, self.attempt)


@dataclass
class _Arm:
    model: _Model
    attempts: int = 0
    unfinished: int = 0
    latest: dict[_Pair, _Trial] = field(default_factory=dict)


@dataclass
class _Source:
    data: bytes
    sha256: str
    trials: list[_Trial] | None = None
    decisions: list | None = None


def _record(value: object, path: str, required: str = "") -> dict:
    if not isinstance(value, dict):
        raise Invalid("invalid_field", path)
    for key in required.split():
        require(key in value, f"{path}.{key}", "missing_field")
    return value


def _named(value: object, choices: dict, path: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise Invalid("invalid_field", path)
    return value


def _finish_day(value: str, path: str) -> date:
    text(value, path)
    try:
        return date.fromisoformat(value) if len(value) == 10 else timestamp(value, path).date()
    except ValueError as error:
        raise Invalid("invalid_field", path) from error


def _read_trial(value: object, path: str) -> _Trial | None:
    row = _record(value, path, "rep")
    rep = row["rep"]
    require(type(rep) is int and rep >= 0, path + ".rep")
    if rep == 0 or row.get("stage") == "control":
        return None

    _record(row, path, "role arm task attempt model outcome finished")
    role = _named(row["role"], _STAGES, path + ".role")
    for key in ("arm", "task", "model", "outcome"):
        text(row[key], f"{path}.{key}")
    positive(row["attempt"], path + ".attempt")
    model, _, reasoning = row["model"].rpartition(":")
    text(model, path + ".model")
    text(reasoning, path + ".model")
    require(row.get("synthetic", True) is True, path + ".synthetic")

    cost, wall = row.get("cost_list_usd"), row.get("wall_s")
    return _Trial(
        role=role,
        arm=row["arm"],
        pair=(row["task"], rep),
        attempt=row["attempt"],
        model=(model, reasoning),
        outcome=row["outcome"],
        finished=_finish_day(row["finished"], path + ".finished"),
        cost=None if cost is None else number(cost, path + ".cost_list_usd"),
        wall=None if wall is None else number(wall, path + ".wall_s"),
        synthetic="synthetic" in row,
        record=row,
    )


def _source(
    root: str, name: str, roots: dict[str, Path], cache: dict[Path, _Source], path: str
) -> tuple[Path, _Source]:
    ref = {"root": root, "path": name}
    try:
        local = eval_evidence.local_path(ref, roots)
        if local not in cache:
            data = eval_evidence.read_local(ref, roots)
            cache[local] = _Source(data, hashlib.sha256(data).hexdigest())
    except Invalid as error:
        raise Invalid(error.issue["code"], path) from error
    return local, cache[local]


def _trials(source: _Source, path: str) -> list[_Trial]:
    if source.trials is None:
        source.trials = [
            trial
            for line in source.data.splitlines()
            if line.strip()
            and (trial := _read_trial(loads(line, path + ".trials"), path)) is not None
        ]
    return source.trials


def _same_record(left: dict, right: dict) -> bool:
    # Dict equality would also equate different JSON types such as true and 1.
    return left is right or encode(left) == encode(right)


def _pool(
    trials: Iterable[_Trial], path: str, synthetic: bool | None
) -> tuple[dict[_ArmKey, _Arm], bool | None]:
    seen: dict[_TrialKey, dict] = {}
    arms: dict[_ArmKey, _Arm] = {}
    for trial in trials:
        require(
            synthetic is None or synthetic == trial.synthetic,
            path + ".synthetic",
            "mixed_synthetic",
        )
        synthetic = trial.synthetic
        key = trial.key
        copy = seen.get(key)
        if copy is not None:
            require(_same_record(copy, trial.record), path + ".trials", "identity_conflict")
            continue
        seen[key] = trial.record

        arm_key = (trial.role, trial.arm)
        if arm_key not in arms:
            arms[arm_key] = _Arm(trial.model)
        arm = arms[arm_key]
        require(arm.model == trial.model, path + ".model", "identity_conflict")
        arm.attempts += 1
        arm.unfinished += trial.outcome != "completed"
        previous = arm.latest.get(trial.pair)
        if trial.outcome != "harness_failure" and (
            previous is None or previous.attempt < trial.attempt
        ):
            arm.latest[trial.pair] = trial

    return arms, synthetic


def _pairs(value: list, path: str) -> list[_Pair]:
    pairs: list[_Pair] = []
    seen: set[_Pair] = set()
    for pair in items(value, path, empty=True):
        require(isinstance(pair, list) and len(pair) == 2, path)
        task, rep = pair
        text(task, path)
        positive(rep, path)
        key = (task, rep)
        require(key not in seen, path, "duplicate_id")
        seen.add(key)
        pairs.append(key)
    return pairs


def _measures(value: object, path: str) -> list[dict]:
    output = []
    for metric, condition in _record(value, path).items():
        require(metric in _MEASURES, path)
        label, unit = _MEASURES[metric]
        candidate = baseline = holds = None
        if condition is not None:
            at = f"{path}.{metric}"
            row = _record(condition, at, "candidate baseline holds")
            candidate = number(row["candidate"], at + ".candidate")
            baseline = number(row["baseline"], at + ".baseline")
            holds = row["holds"]
            require(type(holds) is bool, at + ".holds")
        output.append(
            dict(label=label, unit=unit, candidate=candidate, baseline=baseline, holds=holds)
        )
    return output


def _average(
    groups: dict[str, list[_Trial]], value: Callable[[_Trial], Decimal | None]
) -> Decimal | None:
    if not groups:
        return None

    total = Decimal(0)
    for group in groups.values():
        subtotal = Decimal(0)
        for trial in group:
            found = value(trial)
            if found is None:
                return None
            subtotal += found
        total += subtotal / len(group)
    return total / len(groups)


def _measurements(
    arm: _Arm, pairs: list[_Pair], path: str
) -> tuple[Decimal | None, Decimal | None, date | None]:
    groups: dict[str, list[_Trial]] = defaultdict(list)
    latest = None
    for pair in pairs:
        trial = arm.latest.get(pair)
        if trial is None:
            raise Invalid("identity_conflict", path + ".pairs")
        groups[pair[0]].append(trial)
        if latest is None or trial.finished > latest:
            latest = trial.finished

    return _average(groups, lambda t: t.cost), _average(groups, lambda t: t.wall), latest


def _model(model: _Model) -> dict[str, str]:
    return {"model": model[0], "reasoning": model[1]}


def _candidate_result(
    pilot: str, role: str, model: _Model, *, attempts: int = 0, unfinished: int = 0
) -> dict:
    return {
        "pilot": pilot,
        "stage": _STAGES[role],
        "candidate": _model(model),
        "attempts": attempts,
        "unfinished": unfinished,
    }


def _decision(
    value: object, name: str, path: str, arms: dict[_ArmKey, _Arm], seen: set[_ArmKey]
) -> tuple[dict, date | None]:
    row = _record(
        value, path, "role candidate baseline verdict pairs conditions reliability_failures"
    )
    role = _named(row["role"], _STAGES, path + ".role")
    verdict = _named(row["verdict"], _VERDICTS, path + ".verdict")
    for side in ("candidate", "baseline"):
        text(row[side], f"{path}.{side}")
    key = (role, row["candidate"])
    require(key not in seen, path + ".candidate", "duplicate_id")
    seen.add(key)

    pairs = _pairs(row["pairs"], path + ".pairs")
    measures = _measures(row["conditions"], path + ".conditions")
    failures = items(row["reliability_failures"], path + ".reliability_failures", empty=True)
    for failure in failures:
        text(failure, path + ".reliability_failures")
    complete = None
    if "complete_pairs" in row:
        complete = items(row["complete_pairs"], path + ".complete_pairs", empty=True)
        for rep in complete:
            positive(rep, path + ".complete_pairs")

    candidate = arms.get(key)
    baseline = arms.get((role, row["baseline"]))
    if candidate is None or baseline is None:
        field_name = ".pairs" if pairs else ".candidate" if candidate is None else ".baseline"
        raise Invalid("identity_conflict", path + field_name)
    mine_cost, mine_wall, mine_day = _measurements(candidate, pairs, path)
    base_cost, base_wall, base_day = _measurements(baseline, pairs, path)
    latest = max(mine_day, base_day) if mine_day is not None and base_day is not None else None

    result = _candidate_result(
        name, role, candidate.model, attempts=candidate.attempts, unfinished=candidate.unfinished
    )
    result.update(
        baseline=_model(baseline.model),
        verdict=_VERDICTS[verdict],
        pairs=len(pairs),
        complete_pairs=None if complete is None else len(complete),
        reliability_failures=len(failures),
        measures=measures,
        cost_usd={"candidate": mine_cost, "baseline": base_cost},
        wall_s={"candidate": mine_wall, "baseline": base_wall},
    )
    return result, latest


def _undecided_results(
    sources: Iterable[tuple[str, list[_Trial]]], decided: set[_StageModel]
) -> Iterable[dict]:
    observed: dict[_StageModel, dict] = {}
    records: dict[_TrialKey, list[dict]] = defaultdict(list)
    for name, trials in sources:
        for trial in trials:
            key = (_STAGES[trial.role], *trial.model)
            if key in decided:
                continue

            # Independent pilots can reuse a trial key. Only identical records are copies.
            copies = records[trial.key]
            if copies and any(_same_record(copy, trial.record) for copy in copies):
                continue
            copies.append(trial.record)

            result = observed.get(key)
            if result is None:
                result = _candidate_result(name, trial.role, trial.model)
                result.update(
                    baseline=None,
                    verdict="insufficient",
                    pairs=0,
                    complete_pairs=None,
                    reliability_failures=0,
                    measures=[],
                    cost_usd={"candidate": None, "baseline": None},
                    wall_s={"candidate": None, "baseline": None},
                )
                observed[key] = result
            result["attempts"] += 1
            result["unfinished"] += trial.outcome != "completed"

    return observed.values()


def read_pilots(refs: list[dict], roots: dict[str, Path]) -> dict:
    """Return the recorded decisions and any models still awaiting a pilot verdict."""
    cache: dict[Path, _Source] = {}
    trial_sources: dict[Path, tuple[str, list[_Trial]]] = {}
    synthetic = None
    pilots, results = [], []
    decided: set[_StageModel] = set()

    for index, ref in enumerate(items(refs, "pilots", empty=True)):
        path = f"pilots[{index}]"
        fields(ref, path, "name root decisions trials")
        for key in ("name", "root", "decisions"):
            text(ref[key], f"{path}.{key}")
        root, name = ref["root"], ref["name"]
        decision_path = path + ".decisions"
        local, source = _source(root, ref["decisions"], roots, cache, decision_path)
        sources = {local: {"name": Path(ref["decisions"]).name, "sha256": source.sha256}}
        if source.decisions is None:
            document = loads(source.data, decision_path)
            if not isinstance(document, list):
                raise Invalid("invalid_field", decision_path)
            source.decisions = document

        trial_files = {}
        for filename in items(ref["trials"], path + ".trials"):
            text(filename, path + ".trials")
            local, trials = _source(root, filename, roots, cache, path + ".trials")
            if local not in trial_files:
                trials_in_file = _trials(trials, path)
                trial_files[local] = trials_in_file
                if local not in trial_sources:
                    trial_sources[local] = (name, trials_in_file)
                if local not in sources:
                    sources[local] = {"name": Path(filename).name, "sha256": trials.sha256}
        arms, synthetic = _pool(chain.from_iterable(trial_files.values()), path, synthetic)

        latest = None
        seen: set[_ArmKey] = set()
        for decision in source.decisions:
            result, day = _decision(decision, name, path, arms, seen)
            if day is not None and (latest is None or day > latest):
                latest = day
            for side in ("candidate", "baseline"):
                model = result[side]
                decided.add((result["stage"], model["model"], model["reasoning"]))
            results.append(result)
        pilots.append(
            {
                "name": name,
                "date": latest.isoformat() if latest is not None else None,
                "sources": list(sources.values()),
            }
        )

    results.extend(_undecided_results(trial_sources.values(), decided))
    return {"synthetic": bool(synthetic) if pilots else None, "pilots": pilots, "results": results}
