"""Append-only approvals and rollbacks for OMP quality baselines."""

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime

from eval_contract import (
    BLOCKING_METRICS, EXECUTION_MODES, case_sha256, digest, document, fields, items, normalize_arm,
    number, positive, require, sha, strings, text, timestamp, validate_execution,
    validate_metric_profile, validate_stop,
)

VARIANTS = ("any", *EXECUTION_MODES)
REVIEWERS = "plan-review-reviewers:reviewer"
_CASE_GROUPS = {"calibration": "calibration_cases", "holdout": "holdout_cases"}
_Slot = tuple[str, str]


def _check_proposal(proposal: dict, path: str) -> None:
    document(proposal, "baseline_proposal")
    require(proposal.get("status") == "ready", path + ".status", "proposal_not_ready")
    strings(proposal, path, "target variant")
    require(proposal["variant"] in VARIANTS, path + ".variant")
    require(type(proposal.get("synthetic")) is bool, path + ".synthetic")
    arm = proposal.get("arm")
    normalize_arm(arm, path + ".arm", "omp")
    require(arm["uses_model"], path + ".arm.uses_model")
    validate_execution(proposal.get("execution"), proposal["target"], path + ".execution")
    require(proposal["variant"] in ("any", proposal["execution"]["mode"]),
            path + ".execution.mode", "variant_mismatch")
    validate_stop(proposal.get("stop"), path + ".stop")
    experiment = proposal.get("experiment")
    fields(experiment, path + ".experiment", "profile uses experiment_sha256")
    document(experiment["profile"], "experiment")
    require(experiment["experiment_sha256"] == digest(experiment["profile"]),
            path + ".experiment", "experiment_mismatch")
    positive(proposal.get("repetitions"), path + ".repetitions")
    for key in ("calibration_cases", "holdout_cases"):
        case_path = f"{path}.{key}"
        for case in items(proposal.get(key), case_path):
            fields(case, case_path, "case_id case_version family_id input_sha256 case_sha256")
            strings(case, case_path, "case_id case_version family_id")
            for name in ("input_sha256", "case_sha256"):
                sha(case[name], f"{case_path}.{name}")

    profile = proposal.get("metric_profile")
    validate_metric_profile(profile, path + ".metric_profile")
    seen = set()
    rule_path = path + ".rules"
    for rule in items(proposal.get("rules"), rule_path):
        fields(rule, rule_path, "metric scope direction unit max_regression")
        metric = rule["metric"]
        text(metric, rule_path + ".metric")
        require(metric in BLOCKING_METRICS and metric in profile["metrics"] and metric not in seen,
                rule_path + ".metric")
        require(rule["scope"] == "required" and rule["direction"] == BLOCKING_METRICS[metric]
                and rule["unit"] == "fraction", rule_path)
        number(rule["max_regression"], rule_path + ".max_regression")
        seen.add(metric)
    require(seen == BLOCKING_METRICS.keys(), rule_path, "missing_metric")


def _slot(entry: dict) -> _Slot:
    return entry["target"], entry["variant"]


def _id(proposal: dict, fingerprint: str) -> str:
    return f"{proposal['target']}/{proposal['variant']}/{fingerprint[:12]}"


def _case_identity(case: dict) -> tuple[str, str]:
    return case["case_id"], case["case_version"]


def _boundary(previous: dict | None, proposal: dict) -> tuple[list[str], bool]:
    if previous is None:
        return [], False
    before = previous["proposal"]
    changed = [key for key in ("arm", "experiment") if before[key] != proposal[key]]
    new_series = [key for key in ("grader_version", "test_version") if before["arm"][key] != proposal["arm"][key]]
    if before["metric_profile"] != proposal["metric_profile"]:
        new_series.append("metric_profile")
    if any(
        before[key] != proposal[key]
        and sorted(before[key], key=_case_identity) != sorted(proposal[key], key=_case_identity)
        for key in ("calibration_cases", "holdout_cases")
    ):
        new_series.append("cases")
    for key in ("repetitions", "stop"):
        if before[key] != proposal[key]:
            new_series.append(key)
    changed.extend(new_series)
    if before["rules"] != proposal["rules"]:
        changed.append("rules")
    return changed, bool(new_series)


@dataclass
class _History:
    entries: dict[str, dict] = field(default_factory=dict)
    active: dict[_Slot, dict] = field(default_factory=dict)
    last_in_force: dict[str, dict[str, dict]] = field(default_factory=dict)
    approved: set[str] = field(default_factory=set)
    last: datetime | None = None

    def previous(self, slot: _Slot) -> dict | None:
        target, variant = slot
        prior = self.last_in_force.get(target)
        if prior is None:
            return None

        covering = VARIANTS if variant == "any" else (variant, "any")
        for name, entry in reversed(prior.items()):
            if name in covering:
                return entry
        return None

    def apply(self, event: dict, path: str) -> None:
        fields(event, path, "action baseline_id at approval_ref", "reason")
        strings(event, path, "action baseline_id approval_ref")
        action, ident = event["action"], event["baseline_id"]
        at = timestamp(event["at"], path + ".at")
        require(self.last is None or at >= self.last, path + ".at", "reversed_interval")
        require(ident in self.entries, path + ".baseline_id", "unknown_baseline")
        entry = self.entries[ident]
        slot = _slot(entry)
        if action == "approve":
            require(ident not in self.approved, path + ".baseline_id", "duplicate_id")
            require("reason" not in event, path + ".reason", "unexpected_field")
            require(entry["approved_at"] == event["at"] and entry["approval_ref"] == event["approval_ref"],
                    path, "approval_mismatch")
            changed, new_series = _boundary(self.previous(slot), entry["proposal"])
            require(entry["boundary"] == changed and entry["new_series"] is new_series,
                    path + ".baseline_id", "boundary_mismatch")
            self.approved.add(ident)
        else:
            require(action in ("restore", "withdraw"), path + ".action")
            text(event.get("reason"), path + ".reason")
            require(ident in self.approved, path + ".baseline_id", "unknown_baseline")
            active = self.active.get(slot)
            if action == "withdraw":
                require(active is entry, path + ".baseline_id", "missing_baseline")
                del self.active[slot]
                self.last = at
                return
            require(active is not entry, path + ".baseline_id", "already_current")

        target, variant = slot
        conflicts = EXECUTION_MODES if variant == "any" else ("any",)
        require(not any((target, other) in self.active for other in conflicts),
                path + ".baseline_id", "variant_conflict")
        self.active[slot] = entry
        prior = self.last_in_force.get(target)
        if prior is None:
            self.last_in_force[target] = {variant: entry}
        else:
            # Keep replay order even when activation timestamps tie.
            prior.pop(variant, None)
            prior[variant] = entry
        self.last = at


def _replay(registry: dict) -> _History:
    path = "baseline_registry"
    document(registry, path)
    fields(registry, path, "kind schema_version synthetic baselines events")
    require(type(registry["synthetic"]) is bool, path + ".synthetic")
    history = _History()
    for index, entry in enumerate(items(registry["baselines"], path + ".baselines", empty=True)):
        row = f"{path}.baselines.{index}"
        fields(entry, row, "baseline_id target variant proposal_sha256 proposal approved_at approval_ref boundary new_series")
        strings(entry, row, "baseline_id target variant approved_at approval_ref")
        ident = entry["baseline_id"]
        require(ident not in history.entries, row + ".baseline_id", "duplicate_id")
        fingerprint = entry["proposal_sha256"]
        sha(fingerprint, row + ".proposal_sha256")
        proposal = entry["proposal"]
        require(digest(proposal) == fingerprint, row + ".proposal_sha256", "proposal_mismatch")
        _check_proposal(proposal, row + ".proposal")
        require(_slot(entry) == _slot(proposal) and ident == _id(proposal, fingerprint),
                row + ".baseline_id", "baseline_mismatch")
        require(proposal["synthetic"] == registry["synthetic"], row + ".proposal.synthetic", "synthetic_mismatch")
        history.entries[ident] = entry
    for index, event in enumerate(items(registry["events"], path + ".events", empty=True)):
        history.apply(event, f"{path}.events.{index}")
    require(len(history.approved) == len(history.entries), path + ".baselines", "missing_approval")
    return history


def validate(registry: dict) -> None:
    """Check every stored proposal and replay the recorded approval history."""
    _replay(registry)


def approve(registry: dict | None, proposal: dict, *, approval_ref: str, at: str) -> dict:
    """Append a ready proposal and activate it for its target and variant."""
    _check_proposal(proposal, "baseline_proposal")
    if registry is None:
        registry = {"kind": "baseline_registry", "schema_version": 1,
                    "synthetic": proposal["synthetic"], "baselines": [], "events": []}
    history = _replay(registry)
    require(proposal["synthetic"] == registry["synthetic"], "baseline_proposal.synthetic", "synthetic_mismatch")
    fingerprint = digest(proposal)
    ident = _id(proposal, fingerprint)
    require(ident not in history.entries, "baseline_id", "duplicate_id")
    target, variant = _slot(proposal)
    changed, new_series = _boundary(history.previous((target, variant)), proposal)
    entry = {
        "baseline_id": ident, "target": target, "variant": variant, "proposal_sha256": fingerprint,
        "proposal": proposal, "approved_at": at, "approval_ref": approval_ref,
        "boundary": changed, "new_series": new_series,
    }
    event = {"action": "approve", "baseline_id": ident, "at": at, "approval_ref": approval_ref}
    history.entries[ident] = entry
    history.apply(event, "approval")
    return deepcopy(registry | {"baselines": [*registry["baselines"], entry], "events": [*registry["events"], event]})


def switch(
    registry: dict, *, target: str, variant: str, to: str | None, approval_ref: str, reason: str, at: str,
) -> dict:
    """Restore a previously approved baseline, or withdraw the current one."""
    history = _replay(registry)
    slot = (target, variant)
    if to is None:
        entry = history.active.get(slot)
        require(entry is not None, "variant", "missing_baseline")
        action, ident = "withdraw", entry["baseline_id"]
    else:
        entry = history.entries.get(to)
        require(entry is not None, "to", "unknown_baseline")
        require(_slot(entry) == slot, "to", "baseline_mismatch")
        action, ident = "restore", to
    event = {"action": action, "baseline_id": ident, "at": at, "approval_ref": approval_ref, "reason": reason}
    history.apply(event, "switch")
    return deepcopy(registry | {"events": [*registry["events"], event]})


def current(registry: dict, target: str | None) -> list[dict]:
    """Return active entries for one target, or all targets when unspecified."""
    active = _replay(registry).active
    return deepcopy([entry for (role, _), entry in active.items() if target is None or role == target])


def _profile(entry: dict) -> dict:
    ident = entry["baseline_id"]
    proposal = entry["proposal"]
    return {
        "kind": "profile", "schema_version": 1, "approved": True,
        "profile_version": ident, "quality_baseline_id": ident,
        "baseline": proposal["arm"], "metric_profiles": {entry["target"]: proposal["metric_profile"]},
    }


def comparison_profile(entry: dict) -> dict:
    """Export the approved baseline arm and its metric profile for freeze."""
    return deepcopy(_profile(entry))


def comparison_rules(entry: dict) -> list[dict]:
    """Attach the approval identity that freeze requires for each threshold."""
    return [dict(rule, source={
        "edition": entry["proposal"]["arm"]["edition"], "quality_baseline_id": entry["baseline_id"],
        "metric_profile_id": entry["target"],
    }) for rule in entry["proposal"]["rules"]]


def _required_cases(plan: dict) -> dict[tuple[str, str], dict]:
    return {_case_identity(case): case for case in plan["cases"] if case["scope"] == "required"}


def _rules_by_metric(rules: list[dict] | tuple[dict, ...]) -> dict[str, dict]:
    return {rule["metric"]: rule for rule in rules}


@dataclass(frozen=True)
class TrialContract:
    """The approved cohort and comparison rules, independent of the trial plan."""

    profile_sha256: str
    split: str
    cases: Mapping[tuple[str, str], tuple[str, ...]]
    case_sha256: Mapping[tuple[str, str], str]
    stop: dict
    criterion_id: str
    rules: tuple[dict, ...]
    blocking_metrics: frozenset[str]

    def matches(self, plan: dict) -> bool:
        cases = _required_cases(plan)
        rules = _rules_by_metric(plan["rules"])
        return (
            self.profile_sha256 == plan["profile_sha256"]
            and self.split == plan["split"]
            and self.stop == plan["stop"]
            and self.criterion_id == plan["metric_profile"]["criterion_id"]
            and self.cases.keys() == cases.keys()
            and all(set(reps) == set(cases[key]["repetition_ids"])
                    and self.case_sha256[key] == case_sha256(cases[key]) for key, reps in self.cases.items())
            and self.blocking_metrics <= rules.keys()
            and _rules_by_metric(self.rules) == rules
        )


def contract(entry: dict, split: str) -> TrialContract:
    """Build the comparison contract for an approved calibration or holdout cohort."""
    proposal = entry["proposal"]
    fingerprints = {_case_identity(case): case["case_sha256"] for case in proposal[_CASE_GROUPS[split]]}
    reps = tuple(str(i) for i in range(1, proposal["repetitions"] + 1))
    return TrialContract(
        digest(_profile(entry)), split, dict.fromkeys(fingerprints, reps), fingerprints,
        proposal["stop"], proposal["metric_profile"]["criterion_id"], tuple(comparison_rules(entry)),
        frozenset(BLOCKING_METRICS),
    )


def _case_problems(entry: dict, plan: dict) -> list[dict]:
    group = _CASE_GROUPS.get(plan["split"])
    if group is None:
        return [{"code": "cases_changed", "field": "plan.split"}]

    proposal = entry["proposal"]
    cases = _required_cases(plan)
    expected = {_case_identity(case): case["case_sha256"] for case in proposal[group]}
    if cases.keys() != expected.keys() or any(case_sha256(cases[key]) != sha for key, sha in expected.items()):
        return [{"code": "cases_changed", "field": "plan.cases"}]

    reps = {str(i) for i in range(1, proposal["repetitions"] + 1)}
    observed = [set(case["repetition_ids"]) for case in cases.values()]
    return [
        {"code": code, "field": "plan.cases.repetition_ids"}
        for code, found in (("cases_changed", any(ids - reps for ids in observed)),
                            ("insufficient_data", any(len(ids) < len(reps) for ids in observed)))
        if found
    ]


def _comparison_problems(entry: dict, plan: dict) -> list[dict]:
    proposal = entry["proposal"]
    expected = proposal["arm"]
    actual = plan["profile"]["baseline"]
    issues = []
    for key in ("grader_version", "test_version"):
        if actual[key] != expected[key]:
            issues.append({"code": "grader_changed", "field": f"plan.profile.baseline.{key}"})
        elif plan["candidate"][key] != expected[key]:
            issues.append({"code": "grader_changed", "field": f"plan.candidate.{key}"})

    if plan["metric_profile"] != proposal["metric_profile"]:
        issues.append({"code": "metric_profile_changed", "field": "plan.metric_profile"})

    experiment = plan.get("experiments", {}).get("baseline")
    if experiment is None:
        issues.append({"code": "missing_experiment", "field": "plan.experiments"})
    elif digest(experiment["profile"]) != proposal["experiment"]["experiment_sha256"]:
        issues.append({"code": "experiment_changed", "field": "plan.experiments.baseline.profile"})
    elif experiment["uses"] != proposal["experiment"]["uses"]:
        issues.append({"code": "baseline_mismatch", "field": "plan.experiments.baseline.uses"})

    if any(actual.get(key) != expected[key] for key in expected.keys() - {"test_version", "grader_version"}):
        issues.append({"code": "baseline_mismatch", "field": "plan.profile.baseline"})
    if plan["stop"] != proposal["stop"]:
        issues.append({"code": "baseline_mismatch", "field": "plan.stop"})

    execution = plan.get("execution") or {}
    mode = execution.get("mode")
    if execution.get("agent") != proposal["execution"]["agent"]:
        issues.append({"code": "baseline_mismatch", "field": "plan.execution.agent"})
    if mode not in EXECUTION_MODES or entry["variant"] not in ("any", mode):
        issues.append({"code": "baseline_mismatch", "field": "plan.execution.mode"})

    issues.extend(_case_problems(entry, plan))
    if _rules_by_metric(plan["rules"]) != _rules_by_metric(comparison_rules(entry)):
        issues.append({"code": "threshold_mismatch", "field": "plan.rules"})
    if not issues and plan["profile_sha256"] != digest(_profile(entry)):
        issues.append({"code": "baseline_mismatch", "field": "plan.profile_sha256"})
    return issues


class ComparisonBaselines:
    """Validated registry snapshot used to check a bundle of real comparisons."""

    def __init__(self, registry: dict | None) -> None:
        history = _replay(registry) if registry is not None else _History()
        self._history = history if registry is None or not registry["synthetic"] else _History()

    def approved_ids(self) -> dict[str, dict[str, str]]:
        """Index active IDs by target and mode, retaining withdrawn targets."""
        targets: dict[str, dict[str, str]] = {entry["target"]: {} for entry in self._history.entries.values()}
        for (target, variant), entry in self._history.active.items():
            targets[target][variant] = entry["baseline_id"]
        return targets

    def check(self, plan: dict) -> tuple[dict | None, list[dict]]:
        entry = self._history.entries.get(plan["quality_baseline_id"])
        field = "plan.quality_baseline_id"
        if entry is None or entry["target"] != plan["metric_profile_id"]:
            return None, [{"code": "missing_baseline", "field": field}]
        if self._history.active.get(_slot(entry)) is not entry:
            return None, [{"code": "superseded_baseline", "field": field}]
        return entry, _comparison_problems(entry, plan)


def problems(registry: dict | None, plan: dict) -> list[dict]:
    """Explain why a frozen comparison cannot use its requested baseline."""
    return ComparisonBaselines(registry).check(plan)[1]
