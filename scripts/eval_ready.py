"""Verify readiness evidence against committed inputs; never run the proposed trials."""

import os
import re
import shlex
from dataclasses import dataclass, field
from decimal import Decimal
from functools import cached_property
from hashlib import sha256
from pathlib import Path

import eval_baseline
from eval_baseline import REVIEWERS, VARIANTS, ComparisonBaselines
from eval_contract import (
    EXECUTION_MODES, Invalid, digest, document, encode, fields, items, loads, number, positive,
    require, sha, strings, text, timestamp,
)
from eval_evidence import load_evidence
from eval_result import build_result
from eval_select import (
    MODEL_DOCS, OMP_BASELINE_REQUIRED, ROLE_TARGETS, RULES, TRIALS, Change,
    facets, has_probe, is_runtime_manifest, projected_input, recommended_models, select, target_id,
)
from l0_replay import git_bytes, git_result, load_index, resolve_revision, revision_blobs, revision_tree_sha256

SCRIPTS = Path(__file__).resolve().parent
_L0 = "l0:rules"
_DELIVERY = "delivery-scenario:delivery"
_WAIVABLE = {"code-review-eval:code-review", REVIEWERS}
_TARGETS = {
    target_id(target) for rule in RULES for target in rule.targets if "*" not in target[1]
} | {target_id(target) for group in ROLE_TARGETS.values() for target in group}
_TARGET_ROLES = {
    target: tuple(sorted(role for role, targets in ROLE_TARGETS.items() if any(target_id(t) == target for t in targets)))
    for target in _TARGETS
}
_PLAN_EXTENSION = "omp/native/plan-review/extensions/plan-review.ts"
_DELIVERY_EXTENSION = "plugins-omp/delivery/extensions/delivery.ts"
_ENTRY_RANK = {state: rank for rank, state in enumerate((
    "regression", "unverified_failure", "waived_regression", "checked", "reused", "error", "incomplete", "stale",
))}
_FILE_KEYS = ("root", "path", "sha256", "selector")
_RULE_FILES = (
    "eval_baseline.py", "eval_contract.py", "eval_experiment.py", "eval_select.py",
    "eval_ready.py", "l0_select.py", "l0_recordings/index.json",
)
_VARIANT_RANK = {state: rank for rank, state in enumerate(
    ("regression", "error", "incomplete", "stale", "missing", "reused", "checked"),
)}


@dataclass(frozen=True)
class Revision:
    repo: Path
    sha: str
    entries: dict[str, str]
    _contents: dict[str, bytes] = field(default_factory=dict, repr=False, compare=False)
    _identities: dict[str, dict[str, str]] = field(default_factory=dict, repr=False, compare=False)

    def read(self, path: str) -> bytes | None:
        entry = self.entries.get(path)
        if entry is None or entry.startswith("160000 "):
            return None
        oid = entry.split()[1]
        if oid not in self._contents:
            self._contents[oid] = git_bytes(self.repo, "cat-file", "blob", oid)
        return self._contents[oid]


@dataclass(frozen=True)
class Unit:
    head: Revision
    base: Revision
    merge_base: Revision
    waivers: dict[str, str] = field(default_factory=dict)
    target_waivers: dict[str, dict[str, str]] | None = None


@dataclass(frozen=True)
class Evidence:
    roots: dict[str, Path] = field(default_factory=dict)
    entries: list[dict] = field(default_factory=list)
    runners: list[dict] = field(default_factory=list)
    l0: dict | None = None
    estimates: list[dict] = field(default_factory=list)
    baselines: dict | None = None
    ignored: list[dict] = field(default_factory=list)

    @cached_property
    def baseline_ids(self) -> dict[str, dict[str, str]]:
        return ComparisonBaselines(self.baselines).approved_ids()


def _revision(repo: Path, commit: str) -> Revision:
    return Revision(repo, commit, {path.as_posix(): f"{mode.decode()} {oid.decode()}"
                                   for path, mode, oid in revision_blobs(repo, commit, gitlinks=True)})


def revision(repo: Path, rev: str) -> Revision:
    """Resolve a Git revision and load its tree entries without reading file contents."""
    return _revision(repo, resolve_revision(repo, rev))


def unit(repo: Path, base: str, head: str, waivers: dict[str, str] | None = None) -> Unit:
    tip = revision(repo, base)
    candidate = tip if base == head else revision(repo, head)
    common = git_bytes(repo, "merge-base", tip.sha, candidate.sha).decode().strip()
    return Unit(candidate, tip, tip if common == tip.sha else _revision(repo, common), waivers or {})


def changes(base: Revision, head: Revision) -> list[Change]:
    return [Change(path, base.read(path), head.read(path)) if has_probe(path) else Change(path, None, None)
            for path in sorted(base.entries.keys() | head.entries.keys())
            if base.entries.get(path) != head.entries.get(path)]


def identity(trial: str, tree: Revision) -> dict[str, str]:
    """Project a trial's effective Git inputs, distinguishing edits from metadata bumps."""
    if trial in tree._identities:
        return tree._identities[trial]

    result = {}
    pattern = TRIALS[trial].inputs
    if pattern is not None:
        for path, entry in tree.entries.items():
            if pattern.fullmatch(path) is None:
                continue
            if trial in ("delivery-scenario", "debug-scenario") and is_runtime_manifest(path):
                body = tree.read(path)
                result[path] = (f"{entry.split()[0]} {sha256(projected_input(trial, path, body)).hexdigest()}"
                                if body is not None else entry)
            else:
                result[path] = entry

    for path, facet in {
        "plan-review-reviewers": ((_PLAN_EXTENSION, "reviewer"),),
        "planning-scenario": ((_PLAN_EXTENSION, "planner"), (_DELIVERY_EXTENSION, "planner")),
    }.get(trial, ()):
        if fingerprint := facets(path, tree.read(path)).get(facet):
            result[path] = f"{tree.entries[path].split()[0]} {fingerprint}"

    tree._identities[trial] = result
    return result


def recommendations(tree: Revision) -> dict[str, set[str]]:
    models: dict[str, set[str]] = {}
    for path in MODEL_DOCS:
        for role, model in recommended_models(tree.read(path)).items():
            models.setdefault(role, set()).add(model)
    return models


def _strings(values: list, path: str) -> None:
    for value in items(values, path, empty=True):
        text(value, path)


def _waivers(values: dict, path: str) -> None:
    require(isinstance(values, dict), path)
    for metric, reason in values.items():
        text(metric, path)
        text(reason, path)


def _target(row: dict, path: str) -> str:
    text(row["target"], path + ".target")
    require(row["target"] in _TARGETS and row["target"] != _L0, path + ".target", "unknown_target")
    return row["target"]


def _configuration(configuration: dict, path: str) -> None:
    fields(configuration, path, "roles models harness")
    _waivers(configuration["roles"], path + ".roles")
    for key in ("models", "harness"):
        _strings(configuration[key], f"{path}.{key}")


def _file_ref(ref: dict, path: str) -> None:
    fields(ref, path, "root path sha256", "selector")
    strings(ref, path, "root path")
    sha(ref["sha256"], path + ".sha256")
    if "selector" in ref:
        text(ref["selector"], path + ".selector")
    name = ref["path"]
    require(not Path(name).is_absolute() and ".." not in Path(name).parts and ":" not in name and "\0" not in name,
            path + ".path", "unsafe_path")


def _validate_entry(entry: dict, path: str) -> None:
    fields(entry, path, "id target edition candidate_sha baseline_id configuration completed_at scope acceptance "
           "verdict blocking_failed regressions reasons files")
    strings(entry, path, "id baseline_id")
    trial = TRIALS[_target(entry, path).partition(":")[0]]
    require(entry["edition"] in ("none", "claude", "omp"), path + ".edition")
    require(entry["verdict"] in ("PASS", "FAIL", "INCOMPLETE"), path + ".verdict")
    require(type(entry["blocking_failed"]) is bool, path + ".blocking_failed")
    sha(entry["candidate_sha"], path + ".candidate_sha", 40)
    timestamp(entry["completed_at"], path + ".completed_at")
    _configuration(entry["configuration"], path + ".configuration")
    scope = entry["scope"]
    fields(scope, path + ".scope", "complete detail")
    require(type(scope["complete"]) is bool, path + ".scope.complete")
    text(scope["detail"], path + ".scope.detail")
    acceptance = entry["acceptance"]
    if trial.absolute:
        fields(acceptance, path + ".acceptance", "required passed")
        positive(acceptance["required"], path + ".acceptance.required")
        require(type(acceptance["passed"]) is int and 0 <= acceptance["passed"] <= acceptance["required"],
                path + ".acceptance.passed")
    else:
        require(acceptance is None, path + ".acceptance")
    _strings(entry["regressions"], path + ".regressions")
    _strings(entry["reasons"], path + ".reasons")
    for i, ref in enumerate(items(entry["files"], path + ".files")):
        _file_ref(ref, f"{path}.files[{i}]")


def _duration(duration: dict, path: str) -> None:
    fields(duration, path, "low expected high")
    low, middle, high = (number(duration[key], f"{path}.{key}") for key in ("low", "expected", "high"))
    require(low <= middle <= high, path)


def _validate_runner(runner: dict, path: str) -> None:
    fields(runner, path, "target command maximum_usd excludes approval_ref", "configuration duration_s duration_reason variant")
    target = _target(runner, path)
    if "variant" in runner:
        require(TRIALS[target.partition(":")[0]].edition == "omp" and runner["variant"] in VARIANTS, path + ".variant")
    text(runner["command"], path + ".command")
    _strings(runner["excludes"], path + ".excludes")
    if runner["maximum_usd"] is not None:
        number(runner["maximum_usd"], path + ".maximum_usd")
    if runner["approval_ref"] is not None:
        text(runner["approval_ref"], path + ".approval_ref")
    if (duration := runner.get("duration_s")) is None:
        text(runner.get("duration_reason"), path + ".duration_reason")
    else:
        require(runner.get("duration_reason") is None, path + ".duration_reason")
        _duration(duration, path + ".duration_s")
    if "configuration" in runner:
        _configuration(runner["configuration"], path + ".configuration")


def validate_index(doc: dict) -> None:
    """Validate the maintainer's offline evidence and runner index."""
    document(doc, "evidence_index")
    fields(doc, "evidence_index", "kind schema_version entries runners")
    seen = set()
    for i, entry in enumerate(items(doc["entries"], "entries", empty=True)):
        path = f"entries[{i}]"
        _validate_entry(entry, path)
        require(entry["id"] not in seen, path + ".id", "duplicate_id")
        seen.add(entry["id"])

    runners = set()
    for i, runner in enumerate(items(doc["runners"], "runners", empty=True)):
        path = f"runners[{i}]"
        _validate_runner(runner, path)
        slot = runner["target"], runner.get("variant", "any")
        require(slot not in runners, path + ".variant", "duplicate_id")
        runners.add(slot)


def _bundle_files(result: dict, attempts: list[dict]) -> tuple[list[dict], bool]:
    registry = result["evidence"]
    refs = {ref for row in attempts for ref in row["evidence"].values()}
    files = {}
    verified = bool(refs)
    for ref in sorted(refs):
        entry = registry[ref]
        verified &= entry["verified"] and entry.get("provenance") != "imported"
        proof = {key: entry[key] for key in _FILE_KEYS if key in entry}
        files[tuple(proof.values())] = proof
    return list(files.values()), verified


def _artifact_error(reasons: list[dict]) -> str | None:
    codes = {reason["code"] for reason in reasons}
    if "evidence_missing" in codes:
        return "evidence_missing"
    if codes & {"evidence_mismatch", "unsafe_path"}:
        return "evidence_mismatch"
    return None


def _series_entry(result: dict, series: dict, contract: eval_baseline.TrialContract, *, superseded: bool) -> dict:
    plan, execution = series["plan"], series["execution"]
    sid, target = series["series_id"], plan["metric_profile_id"]
    required = {(case["case_id"], case["case_version"], rep)
                for case in plan["cases"] if case["scope"] == "required" for rep in case["repetition_ids"]}
    passed = {(row["case_id"], row["case_version"], row["repetition_id"]) for row in execution["attempts"]
              if row["arm"] == "candidate" and row["functional_outcome"] == "success" and not row["issues"]}
    acceptance = {"required": len(required), "passed": len(required & passed)} if TRIALS[target.partition(":")[0]].absolute else None
    files, verified = _bundle_files(result, execution["attempts"])
    fits = contract.matches(plan) and (superseded or not any(
        reason.get("field", "").startswith("plan.") for reason in series["reasons"]
    ))
    enough_reps = all(len(case["repetition_ids"]) >= 2 for case in plan["cases"] if case["scope"] == "required")
    complete = (fits and plan["split"] == "holdout" and series["release"] != "not_applicable"
                and enough_reps and verified
                and (not execution["missing_required"] or series["verdict"] == "FAIL"))
    regressions = [rule["metric"] for rule in series["rule_results"] if rule["decision"] == "fail"]
    arm = plan["candidate"]
    roles = {role["role"]: f"{role['requested_model']}:{role['reasoning']}" for role in arm["roles"]}
    entry = {
        "id": sid, "series_id": sid, "target": target, "edition": "omp", "candidate_sha": plan["candidate_sha"],
        "baseline_id": plan["quality_baseline_id"], "profile_sha256": plan["profile_sha256"], "plan_sha256": plan["plan_sha256"],
        "configuration": {"roles": roles, "models": sorted({role["requested_model"] for role in arm["roles"]}),
                          "harness": [arm["harness_version"]]},
        "completed_at": execution["ended_at"],
        "scope": {"complete": complete, "detail": (f"{plan['split']}: {len(required)} required case/repetition pairs"
                                                    if fits else "The frozen plan does not match the trusted trial contract.")},
        "acceptance": acceptance, "verdict": series["verdict"], "blocking_failed": bool(contract.blocking_metrics.intersection(regressions)),
        "regressions": regressions, "reasons": [reason["code"] for reason in series["reasons"]], "files": files,
        "missing_required": execution["missing_required"], "artifact_error": _artifact_error(series["reasons"]),
        "resumable": fits and plan["split"] == "holdout" and enough_reps,
    }
    if superseded and _acceptance_failed(entry):
        entry["verdict"] = "FAIL"
    return entry


def bundle_evidence(
    bundle: dict, roots: dict[str, Path], registry: dict | None,
) -> tuple[list[dict], list[dict]]:
    """Rebuild each series against the registry before considering it as evidence."""
    result = build_result(bundle, roots, None, registry=registry)
    approved = {entry["baseline_id"]: entry for entry in registry["baselines"]} if registry is not None else {}
    entries, ignored = [], []
    for series in result["series"]:
        plan = series["plan"]
        target = plan["metric_profile_id"] if plan else None
        trial = TRIALS[target.partition(":")[0]] if target in _TARGETS else None
        baseline = series["baseline"]
        if bundle.get("synthetic") is True:
            reason = "synthetic_bundle"
        elif plan is None:
            reason = "no_plan"
        elif plan["purpose"] == "claude_control":
            reason = "claude_control"
        elif trial is None:
            reason = "unknown_target"
        elif not trial.bundle:
            reason = "bundle_not_allowed"
        else:
            reasons = series["reasons"]
            superseded = (baseline is None and trial.absolute and len(reasons) == 1
                          and reasons[0]["code"] == "superseded_baseline")
            if baseline is not None or superseded:
                trusted = eval_baseline.contract(approved[plan["quality_baseline_id"]], "holdout")
                entry = _series_entry(result, series, trusted, superseded=superseded)
                if not superseded or entry["verdict"] == "FAIL":
                    entries.append(entry)
                    continue
            reason = "no_trial_contract"
        ignored.append({"id": series["series_id"], "target": target, "reason": reason})
    return entries, ignored


def _object(data: bytes, path: str) -> dict:
    obj = loads(data, path)
    require(isinstance(obj, dict), path)
    return obj


def _l0_controls(result: dict, series: dict, roots: dict[str, Path]) -> tuple[dict[str, str], str]:
    execution = series["execution"]
    states = {case["case_id"]: "incomplete" for case in series["plan"]["cases"]}
    any_gap = False
    for row in execution["attempts"]:
        ref = result["evidence"][row["evidence"]["execution"]]
        proof = _object(load_evidence({key: ref[key] for key in _FILE_KEYS if key in ref}, roots), "l0 execution")
        require(isinstance(proof.get("gaps"), list) and proof.get("attempt_id") == row["attempt_id"]
                and proof.get("arm") == row["arm"] and proof.get("control") == row["case_id"], "l0 execution")
        has_gap = bool(proof["gaps"]) or row["execution_status"] != "completed"
        any_gap |= has_gap
        if row["arm"] == "candidate" and row["scope"] == "required" and not row["issues"]:
            if row["functional_outcome"] == "failure":
                states[row["case_id"]] = "regression"
            elif row["functional_outcome"] == "success" and not has_gap:
                states[row["case_id"]] = "checked"
    if "regression" in states.values():
        return states, "FAIL"
    return states, "INCOMPLETE" if any_gap or series["verdict"] == "INCOMPLETE" else "PASS"


def _l0_tree(repo: Path, row: dict, revision_sha: str, arm: dict, index_sha: str) -> None:
    require(row["revision"] == arm["revision"] == revision_sha and row["dirty"] is False
            and arm["instructions_sha256"] == index_sha and not arm["uses_model"], "l0 arm identity")
    tree = revision_tree_sha256(repo, resolve_revision(repo, revision_sha))
    require(tree == row["tree_sha256"] == arm["plugins"]["av-marketplace"]["sha256"], "l0 tree identity")


def l0_evidence(path: Path, scripts: Path, *, repo: Path | None = None) -> dict:
    """Read and verify a local L0 result and both exported tree fingerprints."""
    info = {"reason": None}
    try:
        summary = _object((path / "l0.json").read_bytes(), "l0.json")
        document(summary, "l0")
        for arm in ("base", "candidate"):
            row = summary[arm]
            sha(row["revision"], f"l0.{arm}.revision", 40)
            info[arm] = row["revision"]

        roots = {"l0": path / "evidence"}
        bundle = _object((path / "bundle.json").read_bytes(), "bundle.json")
        profile = _object((roots["l0"] / "profile.json").read_bytes(), "profile.json")
        recorded_result = (path / "result.json").read_bytes()
        result = build_result(bundle, roots, profile)
        require(len(result["series"]) == 1, "l0 series")
        series = result["series"][0]
        if reason := _artifact_error(series["reasons"]):
            raise Invalid(reason, "l0 evidence")
        require(encode(result) == recorded_result, "l0 result")
        plan = series["plan"]
        require(plan and plan["level"] == "L0" and plan["metric_profile_id"] == "l0"
                and plan["variable"] == {"kind": "plugin", "name": "av-marketplace"}, "l0 plan")
        controls, _, index_sha = load_index(scripts / "l0_recordings", {})
        modules = {control["id"]: control["module"] for control in controls}
        repo = repo if repo is not None else scripts.parent
        _l0_tree(repo, summary["base"], plan["git_base_sha"], profile["baseline"], index_sha)
        _l0_tree(repo, summary["candidate"], plan["candidate_sha"], plan["candidate"], index_sha)
        states, outcome = _l0_controls(result, series, roots)
        require(summary["outcome"] == outcome and states.keys() <= modules.keys(), "l0 outcome")
        files, _ = _bundle_files(result, series["execution"]["attempts"])
        info.update(controls=states, modules=modules, basis={
            "id": series["series_id"], "candidate_sha": info["candidate"], "baseline_id": plan["quality_baseline_id"],
            "completed_at": series["execution"]["ended_at"], "scope": {"detail": f"{len(states)} controls",
            "complete": outcome != "INCOMPLETE"}, "files": files,
        })
    except FileNotFoundError:
        info["reason"] = "evidence_missing"
    except Invalid as error:
        info["reason"] = "evidence_missing" if error.issue["code"] == "evidence_missing" else "evidence_mismatch"
    except (ValueError, KeyError, TypeError, OSError):
        info["reason"] = "evidence_mismatch"
    return info


def _role_matches(expected: str, observed: str) -> bool:
    return expected == (observed if ":" in expected else observed.partition(":")[0])


def _role_recommendations(target: str, tree: Revision) -> dict[str, set[str]]:
    models = recommendations(tree)
    return {role: models[role] for role in _TARGET_ROLES[target] if role in models}


def _role_check(target: str, head: Revision, observed: dict[str, str]) -> tuple[str, str] | None:
    try:
        relevant = _role_recommendations(target, head)
    except ValueError:
        return "error", "recommendation_conflict"
    if any(len(configs) > 1 for configs in relevant.values()):
        return "error", "recommendation_conflict"
    if relevant.keys() - observed.keys():
        return "stale", "configuration_unknown"
    if any(not _role_matches(next(iter(configs)), observed[role]) for role, configs in relevant.items()):
        return "stale", "configuration_changed"
    return None


def _acceptance_failed(entry: dict) -> bool:
    acceptance = entry["acceptance"]
    return acceptance is not None and acceptance["passed"] < acceptance["required"]


def _entry_state(entry: dict, requirement: dict, subject: Unit, evidence: Evidence,
                 revisions: dict[str, Revision | None]) -> tuple[str, str | None, list[str]]:
    trial = requirement["trial"]
    if entry["edition"] != TRIALS[trial].edition:
        return "error", "wrong_edition", []
    candidate = entry["candidate_sha"]
    if candidate not in revisions:
        try:
            revisions[candidate] = revision(subject.head.repo, candidate)
        except ValueError:
            revisions[candidate] = None
    tree = revisions[candidate]
    if tree is None:
        return "error", "unknown_revision", []

    current, tested = identity(trial, subject.head), identity(trial, tree)
    if not tested or current != tested:
        affected = sorted(path for path in current.keys() | tested.keys() if current.get(path) != tested.get(path))
        return "stale", "inputs_changed", affected[:20]
    if identity(trial, subject.base) != identity(trial, subject.merge_base):
        return "stale", "base_moved", []
    if entry["edition"] == "omp":
        target = requirement["id"]
        if any(subject.base.entries.get(path) != subject.merge_base.entries.get(path) for path in MODEL_DOCS):
            try:
                base_roles = _role_recommendations(target, subject.base)
                merge_base_roles = _role_recommendations(target, subject.merge_base)
            except ValueError:
                return "error", "recommendation_conflict", []
            if base_roles != merge_base_roles:
                return "stale", "base_moved", []
        if mismatch := _role_check(target, subject.head, entry["configuration"]["roles"]):
            return mismatch[0], mismatch[1], []

    for ref in entry["files"]:
        if ref["root"] not in evidence.roots:
            return "error", "evidence_missing", []
        try:
            load_evidence(ref, evidence.roots)
        except Invalid as error:
            reason = error.issue["code"]
            return "error", reason if reason == "evidence_missing" else "evidence_mismatch", []
    if entry.get("artifact_error"):
        return "error", entry["artifact_error"], []
    if not entry["scope"]["complete"]:
        return "incomplete", "partial_scope", []
    if entry["verdict"] == "INCOMPLETE":
        return "incomplete", "verdict_incomplete", []
    if entry["blocking_failed"]:
        return "regression", "blocking_rule", []
    if _acceptance_failed(entry):
        return "regression", "acceptance_failed", []
    if entry["verdict"] == "FAIL":
        regressions = entry["regressions"]
        if not regressions:
            return "regression", "unidentified", []
        if entry["reasons"] and not set(regressions).issuperset(entry["reasons"]):
            return "regression", "other_reasons", []
        return "regression", "metrics", []
    return ("checked" if tree.sha == subject.head.sha else "reused"), None, []


def _l0_state(requirement: dict, subject: Unit, evidence: dict) -> tuple[str, str | None]:
    if ("base" in evidence and evidence["base"] != subject.merge_base.sha
        or "candidate" in evidence and evidence["candidate"] != subject.head.sha):
        return "stale", "other_revision"
    if reason := evidence["reason"]:
        return "error", reason
    modules = set(requirement["modules"])
    index = evidence["modules"]
    required = {control for control, module in index.items() if module in modules}
    controls = evidence["controls"]
    if any(controls.get(control) == "regression" for control in required):
        return "regression", "blocking_rule"
    if required - controls.keys() or modules.difference(index.values()):
        return "incomplete", "controls_missing"
    if any(controls[control] == "incomplete" for control in required):
        return "incomplete", "verdict_incomplete"
    return "checked", None


def _basis(entry: dict) -> dict:
    return {key: entry[key] for key in ("id", "candidate_sha", "baseline_id", "completed_at", "scope", "files",
                                        "series_id", "profile_sha256", "regressions", "reasons") if key in entry}


def _accepted(entry: dict, reason: str | None, subject: Unit) -> dict[str, str]:
    if entry["target"] not in _WAIVABLE or reason != "metrics":
        return {}
    waivers = subject.waivers if subject.target_waivers is None else subject.target_waivers.get(entry["target"], {})
    metrics = entry["regressions"]
    return {metric: waivers[metric] for metric in sorted(set(metrics))} if all(waivers.get(m, "").strip() for m in metrics) else {}


def _estimate(entry: dict, estimates: list[dict]) -> tuple[Decimal, dict | None, str | None] | None:
    missing = {tuple(pair) for pair in entry.get("missing_required", ())}
    if not missing or entry.get("resumable") is False:
        return None
    for estimate in estimates:
        if estimate.get("kind") != "estimate" or estimate.get("schema_version") != 1:
            continue
        quote, coverage, forecast = (estimate.get(key) for key in ("quote", "coverage", "forecast"))
        if not all(isinstance(part, dict) for part in (quote, coverage, forecast)):
            continue
        if quote.get("plan_sha256") != entry.get("plan_sha256") or quote.get("series_id") != entry.get("series_id"):
            continue
        try:
            states, trials, costs = coverage["states"], quote["trials"], coverage["costs"]["to_finish"]
            if not isinstance(states, dict) or not isinstance(trials, list) or not isinstance(costs, dict):
                continue
            if any(state not in ("completed", "reused", "failed", "missing") for state in states.values()):
                continue
            outstanding = {key for key, state in states.items() if state in ("failed", "missing")}
            quoted = {work["trial_id"]: work for work in trials}
            if states.keys() != quoted.keys() or not outstanding:
                continue
            covered = {(work["arm"], work["case_id"], work["case_version"], rep)
                       for key in outstanding for work in (quoted[key],) for rep in work["repetition_ids"]}
            if not missing <= covered:
                continue
            usd = number(costs.get("api_usd"), "estimate.api_usd") + number(costs.get("plan_usd"), "estimate.plan_usd")
            if forecast.get("state") == "estimated":
                duration = {key: forecast.get(key + "_s") for key in ("low", "expected", "high")}
                _duration(duration, "estimate.forecast")
                return usd, duration, None
            reason = forecast.get("reason")
            text(reason, "estimate.forecast.reason")
            return usd, None, reason
        except (Invalid, KeyError, TypeError):
            continue
    return None


def _runner_command(target: str, subject: Unit, runner: dict) -> str | None:
    command = runner["command"]
    configuration = runner.get("configuration")
    if target == _DELIVERY and (configuration is None or "executor" not in configuration["roles"]):
        return None
    if configuration is not None and TRIALS[target.partition(":")[0]].edition == "omp":
        if _role_check(target, subject.head, configuration["roles"]):
            return None
    if target == REVIEWERS:
        try:
            advisors = recommendations(subject.head).get("advisor", set())
        except ValueError:
            return None
        if len(advisors) != 1 or "{advisor}" not in command:
            return None
        advisor = next(iter(advisors))
        if not re.fullmatch(r"[A-Za-z0-9._:/@+-]+", advisor):
            return None
        command = command.replace("{advisor}", advisor)

    for key in ("head", "base", "merge_base"):
        command = command.replace("{" + key + "}", getattr(subject, key).sha)
    return command


def _next(target: str, subject: Unit, evidence: Evidence, entry: dict | None, *, variant: str | None) -> dict:
    if target == _L0:
        repo = subject.head.repo
        repo_arg = "" if repo == SCRIPTS.parent else f" --repo {shlex.quote(str(repo))}"
        command = f"python3 scripts/av_l0.py run{repo_arg} --base {subject.merge_base.sha} --head {subject.head.sha} --out DIR"
        return {"command": command,
                "maximum_usd": 0, "cost_reason": None, "duration_s": None, "duration_reason": "no_history", "approval": "not_needed"}

    runner = next(
        (row for row in evidence.runners if row["target"] == target and row.get("variant", "any") == (variant or "any")),
        None,
    )
    command = _runner_command(target, subject, runner) if runner is not None else None
    if runner is not None and command is None:
        return {"command": None, "maximum_usd": None, "cost_reason": "runner_incompatible", "duration_s": None,
                "duration_reason": "runner_incompatible", "approval": "required"}
    if entry is not None and (estimate := _estimate(entry, evidence.estimates)) is not None:
        usd, duration, duration_reason = estimate
        cost_reason = None
    elif runner is not None:
        usd, duration, duration_reason = runner["maximum_usd"], runner.get("duration_s"), runner.get("duration_reason")
        cost_reason = "unknown_cost" if usd is None else None
    else:
        usd, duration, duration_reason, cost_reason = None, None, "no_runner", "no_runner"
    approval_ref = runner.get("approval_ref") if runner is not None else None
    return {"command": command, "maximum_usd": usd, "cost_reason": cost_reason, "duration_s": duration,
            "duration_reason": duration_reason, "approval": "not_needed" if usd == 0 else "approved" if approval_ref else "required"}


def _entry_rank(status: str, reason: str | None, entry: dict, *, waived: bool) -> int:
    if waived:
        return _ENTRY_RANK["waived_regression"]
    # These errors occur only after the trial inputs match. Do not treat
    # unverified evidence as proof of failure, but do not let a pass hide it.
    if (status == "error" and reason in ("evidence_missing", "evidence_mismatch")
        and (entry["verdict"] == "FAIL" or entry["blocking_failed"] or _acceptance_failed(entry))):
        return _ENTRY_RANK["unverified_failure"]
    return _ENTRY_RANK[status]


def _judge_evidence(
    requirement: dict, unit: Unit, evidence: Evidence, stage: str, revisions: dict[str, Revision | None],
    *, variant: str | None = None, baseline_id: str | None = None, needs_id: bool = False,
) -> dict:
    target = requirement["id"]
    basis, rejected, waiver_reasons, delta, selected = None, [], {}, [], None
    state, reason = "missing", "no_evidence"
    if target == _L0:
        if evidence.l0 is not None:
            state, reason = _l0_state(requirement, unit, evidence.l0)
            basis = evidence.l0.get("basis")
    elif needs_id and baseline_id is None:
        reason = "no_approved_baseline"
    else:
        candidates = []
        for entry in evidence.entries:
            if entry["target"] != target or (needs_id and entry["baseline_id"] != baseline_id):
                continue
            status, why, affected = _entry_state(entry, requirement, unit, evidence, revisions)
            accepted = _accepted(entry, why, unit)
            candidates.append((status, why, affected, accepted, entry))
        if candidates:
            candidates.sort(key=lambda c: (_entry_rank(c[0], c[1], c[4], waived=bool(c[3])), c[1] == "metrics"))
            state, reason, delta, waiver_reasons, selected = candidates[0]
            basis = _basis(selected)
            rejected = [{"id": entry["id"], "state": status, "reason": why,
                         **({"changed_inputs": affected} if why == "inputs_changed" else {})}
                        for status, why, affected, _, entry in candidates[1:]]
    done = state in ("checked", "reused") or bool(waiver_reasons)
    row = dict(requirement, state=state, reason=reason, waived=bool(waiver_reasons),
               blocks=requirement["blocking"] and (requirement["stage"] == "pr" or stage == "release"),
               basis=basis, rejected=rejected, next=None if done else _next(
                   target, unit, evidence, selected if state == "incomplete" else None, variant=variant,
               ))
    if reason == "inputs_changed":
        row["changed_inputs"] = delta
    if waiver_reasons:
        row["waiver_reasons"] = waiver_reasons
    return row


def judge(requirement: dict, unit: Unit, evidence: Evidence, *, stage: str = "pr",
          revisions: dict[str, Revision | None] | None = None) -> dict:
    """Judge one target, requiring separate evidence for mode-specific baselines."""
    if revisions is None:
        revisions = {tree.sha: tree for tree in (unit.base, unit.merge_base, unit.head)}
    target = requirement["id"]
    approved = evidence.baseline_ids.get(target)
    if not approved:
        result = _judge_evidence(requirement, unit, evidence, stage, revisions, needs_id=approved is not None)
    else:
        # A mode-specific approval never covers the other mode, even if it is the only one approved.
        modes = ("any",) if "any" in approved else EXECUTION_MODES
        rows = {
            variant: _judge_evidence(
                requirement, unit, evidence, stage, revisions, variant=variant,
                baseline_id=approved.get(variant), needs_id=True,
            )
            for variant in modes
        }
        weakest = min(rows.values(), key=lambda row: (_met(row), _VARIANT_RANK[row["state"]]))
        result = dict(
            weakest,
            variants={variant: row["state"] for variant, row in rows.items()},
            variant_reasons={variant: row["reason"] for variant, row in rows.items()},
            variant_basis={variant: row["basis"] for variant, row in rows.items() if row["basis"] is not None},
            variant_next={variant: row["next"] for variant, row in rows.items() if row["next"] is not None},
            rejected=[entry for row in rows.values() for entry in row["rejected"]],
        )

    if approved is not None:
        active_ids = approved.values()
        rejected = result["rejected"]
        rank = _VARIANT_RANK[result["state"]]
        winner = None
        # An absolute failure can decide the requirement without counting as an active comparison.
        for entry in evidence.entries:
            if entry["target"] != target or entry["baseline_id"] in active_ids:
                continue
            status, reason = "stale", "other_baseline"
            if _acceptance_failed(entry):
                state, why, _ = _entry_state(entry, requirement, unit, evidence, revisions)
                if state == "regression":
                    status, reason = state, "acceptance_failed"
                elif _entry_rank(state, why, entry, waived=False) == _ENTRY_RANK["unverified_failure"]:
                    status, reason = state, why
            if status != "stale" and (entry_rank := _VARIANT_RANK[status]) < rank:
                rank, winner = entry_rank, (len(rejected), entry)
            rejected.append({"id": entry["id"], "state": status, "reason": reason})

        if winner is not None:
            index, entry = winner
            selected = rejected.pop(index)
            if (basis := result["basis"]) is not None:
                previous = {"id": basis["id"], "state": result["state"], "reason": result["reason"]}
                if (changed_inputs := result.pop("changed_inputs", None)) is not None:
                    previous["changed_inputs"] = changed_inputs
                rejected.append(previous)
            result.update(state=selected["state"], reason=selected["reason"], basis=_basis(entry))
    return result


def _met(requirement: dict) -> bool:
    return requirement["state"] in ("checked", "reused") or requirement["waived"]


def _omp_quality(requirements: list[dict]) -> dict:
    targets = {}
    for row in requirements:
        if TRIALS[row["trial"]].edition != "omp":
            continue
        variants = row.get("variants")
        confirmed = variants and all(state in ("checked", "reused", "regression") for state in variants.values())
        targets[row["id"]] = "confirmed" if confirmed else "unconfirmed" if variants else "missing"

    reasons = {"missing": "no_approved_baseline", "unconfirmed": "missing_baseline_evidence", "confirmed": None}
    states = set(targets.values())
    state = next((status for status in reasons if status in states), "not_applicable")
    return {"state": state, "reason": reasons.get(state), "targets": targets,
            "blocks": OMP_BASELINE_REQUIRED and state in ("missing", "unconfirmed")}


def assess(unit: Unit, changes: list[Change], evidence: Evidence, stage: str) -> dict:
    """Assess a selected change set against the unit's final candidate tree."""
    require(stage in ("pr", "release"), "stage")
    selected = select(changes)
    revisions = {tree.sha: tree for tree in (unit.base, unit.merge_base, unit.head)}
    requirements = [judge(row, unit, evidence, stage=stage, revisions=revisions) for row in selected["requirements"]]
    blockers = [row for row in requirements if row["blocks"]]
    quality = _omp_quality(requirements)
    reason = None
    if not changes:
        outcome, reason = "INCOMPLETE", "empty_change"
    elif any(row["state"] == "regression" and not row["waived"] for row in blockers):
        outcome = "FAIL"
    elif selected["unknown"]:
        outcome, reason = "INCOMPLETE", "unknown_path"
    elif any(not _met(row) for row in blockers) or quality["blocks"]:
        outcome = "INCOMPLETE"
    elif not blockers:
        outcome = "NOT_REQUIRED"
    else:
        outcome = "PASS"
    return dict(selected, requirements=requirements, outcome=outcome, reason=reason, omp_quality=quality,
                not_needed=[dict(row, state="not_applicable") for row in selected["not_needed"]],
                unverified=[{"id": row["id"], "why_open": row["why_open"] or "Required before release."} for row in requirements
                            if not row["blocks"] and row["state"] not in ("checked", "reused", "regression")])


def rules_sha256(scripts: Path = SCRIPTS) -> str:
    """Fingerprint the trusted verifier and selector, not files under evaluation."""
    return digest({name: sha256((scripts / name).read_bytes()).hexdigest() for name in _RULE_FILES})


def _document(unit: Unit, evidence: Evidence, stage: str) -> dict:
    return {"kind": "readiness", "schema_version": 1, "rules_sha256": rules_sha256(), "stage": stage,
            "base": unit.base.sha, "merge_base": unit.merge_base.sha, "head": unit.head.sha,
            "upstream_base": None, "fork_head": None, "ignored": evidence.ignored, "model_calls": 0}


def readiness(unit: Unit, evidence: Evidence, stage: str) -> dict:
    """Produce the deterministic readiness document for one pull request."""
    row = assess(unit, changes(unit.merge_base, unit.head), evidence, stage)
    return dict(_document(unit, evidence, stage), units=[dict(row, kind="pull_request")], outcome=row["outcome"])


def _package_require(ok: object, path: str) -> None:
    require(ok, path, "package_mismatch")


def _package_sha(value: str, path: str) -> None:
    try:
        sha(value, path, 40)
    except Invalid as error:
        raise Invalid("package_mismatch", path) from error


def _commit(repo: Path, value: str, path: str) -> str:
    _package_sha(value, path)
    try:
        actual = resolve_revision(repo, value)
    except ValueError as error:
        raise Invalid("package_mismatch", path) from error
    _package_require(actual == value, path)
    return actual


def _pick_paths(repo: Path, before: str, after: str) -> set[str]:
    body = git_bytes(repo, "diff-tree", "-r", "--no-renames", "--name-only", "--no-commit-id", "-z", before, after, "--")
    return {os.fsdecode(name) for name in body.split(b"\0") if name}


def _parents(repo: Path, commit: str) -> list[str]:
    return git_bytes(repo, "rev-list", "--parents", "-n", "1", commit).decode().split()[1:]


def _tree(repo: Path, commit: str) -> bytes:
    return git_bytes(repo, "rev-parse", commit + "^{tree}").strip()


def _adaptation(repo: Path, previous: str, pick: dict, fork: str, path: str) -> dict | None:
    source = _commit(repo, pick["source_sha"], path + ".source_sha")
    parents = _parents(repo, source)
    _package_require(len(parents) == 1 and git_result(repo, "merge-base", "--is-ancestor", source, fork).returncode == 0,
                     path + ".source_sha")
    applied = pick["applied_sha"]
    adapted = pick["adapted"]
    if applied is not None:
        _package_require(_parents(repo, applied) == [previous], path + ".applied_sha")
    replay = git_result(repo, "-c", "merge.renormalize=false", "merge-tree", "--write-tree",
                        "--merge-base=" + parents[0], previous, source, repo_config_only=True)
    if replay.returncode not in (0, 1):
        raise ValueError(f"Git merge-tree failed: {os.fsdecode(replay.stderr).strip()}")
    exact = replay.returncode == 0 and replay.stdout.partition(b"\n")[0] == _tree(repo, applied or previous)
    if applied is None:
        _package_require(exact and adapted is None, path + ".applied_sha")
    elif exact:
        _package_require(adapted is None, path + ".adapted")
    else:
        _package_require(isinstance(adapted, str) and adapted.strip(), path + ".adapted")
        changed = _pick_paths(repo, previous, applied)
        _package_require(changed and changed <= _pick_paths(repo, parents[0], source), path + ".adapted")
        return {"source_sha": source, "applied_sha": applied, "paths": sorted(changed), "reason": adapted}
    return None


def _validate_package(repo: Path, doc: dict) -> tuple[Unit, list[dict]]:
    document(doc, "package")
    fields(doc, "package", "kind schema_version name version upstream_base fork_head base head pull_requests requirements")
    strings(doc, "package", "name version")
    for key in ("upstream_base", "fork_head", "base", "head"):
        _commit(repo, doc[key], key)
    upstream, base, head, fork = (doc[key] for key in ("upstream_base", "base", "head", "fork_head"))
    _package_require(git_result(repo, "merge-base", "--is-ancestor", upstream, base).returncode == 0, "base")
    expected = git_bytes(repo, "rev-list", "--reverse", "--first-parent", f"{base}..{head}").decode().splitlines()
    _package_require((bool(expected) and _parents(repo, expected[0])[:1] == [base])
                     or (not expected and base == head), "base")

    seen_pr, seen_source, applied = set(), set(), []
    pulls = items(doc["pull_requests"], "pull_requests")
    for i, pr in enumerate(pulls):
        key = f"pull_requests[{i}]"
        fields(pr, key, "number title waivers picks")
        positive(pr["number"], key + ".number")
        require(pr["number"] not in seen_pr, key + ".number", "duplicate_id")
        seen_pr.add(pr["number"])
        text(pr["title"], key + ".title")
        _waivers(pr["waivers"], key + ".waivers")
        for j, pick in enumerate(items(pr["picks"], key + ".picks")):
            path = f"{key}.picks[{j}]"
            fields(pick, path, "source_sha applied_sha adapted")
            _package_sha(pick["source_sha"], path + ".source_sha")
            _package_require(pick["source_sha"] not in seen_source, path + ".source_sha")
            seen_source.add(pick["source_sha"])
            if pick["applied_sha"] is not None:
                _package_sha(pick["applied_sha"], path + ".applied_sha")
                applied.append(pick["applied_sha"])
    for i, row in enumerate(items(doc["requirements"], "requirements", empty=True)):
        path = f"requirements[{i}]"
        fields(row, path, "name state detail")
        strings(row, path, "name detail")
        require(row["state"] in ("met", "unmet", "unknown"), path + ".state")
    _package_require(applied == expected, "pull_requests.picks.applied_sha")
    # Only repository configuration is visible to merge-tree; it must not dispatch a custom driver.
    drivers = git_result(repo, "config", "--name-only", "--get-regexp", r"^merge\..*\.driver$", repo_config_only=True)
    _package_require(drivers.returncode == 1, "git merge drivers")

    subject = unit(repo, base, head)
    previous = base
    transfers = []
    for i, pr in enumerate(pulls):
        first = previous
        adaptations = []
        for j, pick in enumerate(pr["picks"]):
            adaptation = _adaptation(repo, previous, pick, fork, f"pull_requests[{i}].picks[{j}]")
            if adaptation is not None:
                adaptations.append(adaptation)
            if pick["applied_sha"] is not None:
                previous = pick["applied_sha"]
        transfers.append(dict(pr, first=first, last=previous, transfer="adapted" if adaptations else "exact", adaptations=adaptations))
    return subject, transfers


def _package_waivers(pulls: list[dict]) -> dict[str, dict[str, str]]:
    """Metric waivers apply only to affected PRs and eligible comparisons."""
    by_target: dict[str, list[dict[str, str]]] = {}
    for pr in pulls:
        for row in pr["requirements"]:
            if row["id"] in _WAIVABLE:
                by_target.setdefault(row["id"], []).append(pr["waivers"])
    result = {}
    for target, waivers in by_target.items():
        shared = set.intersection(*(set(waiver) for waiver in waivers))
        result[target] = {metric: "; ".join(dict.fromkeys(waiver[metric] for waiver in waivers)) for metric in sorted(shared)}
    return result


def package(repo: Path, doc: dict, evidence: Evidence, stage: str) -> dict:
    """Verify each pick and judge the package and its PRs on the same final head."""
    subject, transfers = _validate_package(repo, doc)
    known = {subject.base.sha: subject.base, subject.head.sha: subject.head}
    pulls = []
    for pr in transfers:
        first, last = pr.pop("first"), pr.pop("last")
        for commit in (first, last):
            if commit not in known:
                known[commit] = _revision(repo, commit)
        row = assess(Unit(subject.head, subject.base, subject.merge_base, pr["waivers"]),
                     changes(known[first], known[last]), evidence, stage)
        pulls.append(dict(row, kind="pull_request", **pr))
    together = Unit(subject.head, subject.base, subject.merge_base, target_waivers=_package_waivers(pulls))
    release = assess(together, changes(subject.base, subject.head), evidence, stage)
    reasons = [{"source": "package", "outcome": release["outcome"]}] if release["outcome"] in ("FAIL", "INCOMPLETE") else []
    reasons.extend({"source": f"Pull request #{pr['number']}", "outcome": pr["outcome"]}
                   for pr in pulls if pr["outcome"] in ("FAIL", "INCOMPLETE"))
    reasons.extend({"source": row["name"], "outcome": "FAIL" if row["state"] == "unmet" else "INCOMPLETE"}
                   for row in doc["requirements"] if row["state"] != "met")
    outcomes = {reason["outcome"] for reason in reasons}
    outcome = "FAIL" if "FAIL" in outcomes else "INCOMPLETE" if "INCOMPLETE" in outcomes else release["outcome"]
    return dict(_document(subject, evidence, stage), units=[dict(release, kind="package"), *pulls],
                package={key: doc[key] for key in ("name", "version")}, requirements=doc["requirements"],
                upstream_base=doc["upstream_base"], fork_head=doc["fork_head"], outcome=outcome, reasons=reasons)


def scope_document(result: dict, started_at: str | None, reported_at: str | None) -> dict:
    """Project package readiness into the AVH-127 report's explicit scope."""
    release, *pulls = result["units"]
    requirements = list(result["requirements"])
    for row in release["requirements"]:
        if not row["blocks"]:
            continue
        status = "met" if _met(row) else "unmet" if row["state"] == "regression" else "unknown"
        detail = "; ".join(f"{metric}: {reason}" for metric, reason in row.get("waiver_reasons", {}).items())
        requirements.append({"name": row["id"], "state": status, "detail": detail or row["reason"] or row["state"]})
    if release["unknown"]:
        requirements.append({"name": "Unknown paths", "state": "unknown", "detail": ", ".join(release["unknown"])})
    if release["omp_quality"]["blocks"]:
        requirements.append({"name": "OMP quality baseline", "state": "unknown", "detail": release["omp_quality"]["reason"]})
    if release["reason"] == "empty_change":
        requirements.append({"name": "Package change", "state": "unknown", "detail": "No changes to assess."})
    prs = []
    for pr in pulls:
        series = sorted({
            basis["series_id"] for row in pr["requirements"]
            for variant, basis in (*row.get("variant_basis", {}).items(), (None, row["basis"]))
            if row.get("variants", {}).get(variant, row["state"]) in ("checked", "reused", "regression", "incomplete")
            and basis and basis.get("series_id")
        })
        summary = {"number": pr["number"], "title": pr["title"], "candidate_sha": result["head"], "series": series}
        if not series and pr["outcome"] == "NOT_REQUIRED":
            summary["exempt"] = "; ".join(dict.fromkeys(row["why"] for row in pr["paths"]))
        if pr["outcome"] in ("FAIL", "INCOMPLETE"):
            requirements.append({"name": f"Pull request #{pr['number']}",
                                 "state": "unmet" if pr["outcome"] == "FAIL" else "unknown", "detail": pr["outcome"]})
        prs.append(summary)
    return {"kind": "scope", "schema_version": 1, "package": result["package"],
            "started_at": started_at, "reported_at": reported_at, "pull_requests": prs, "requirements": requirements}
