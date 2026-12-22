"""Freeze an AVH-108 L0 plan and report on its completed replay attempts."""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from av_eval import report
from eval_contract import digest, encode, freeze, loads
from l0_replay import RECORDING_TIMEOUT_S, Recording, Tree

_VERSION = "l0-1"
_CRITERION = "l0-decision"
_SUCCESS_RATE = {"direction": "higher", "unit": "fraction"}


@dataclass(frozen=True)
class Recordings:
    by_control: dict[str, list[Recording]]
    instructions_sha256: str


@dataclass(frozen=True)
class Run:
    arm: str
    control: dict
    replay: dict
    started_at: str
    ended_at: str
    elapsed_s: float

    @property
    def attempt_id(self) -> str:
        return f"{self.arm}.{self.control['id']}"

    def evidence_paths(self) -> dict[str, str]:
        paths = {"input": f"{self.control['id']}.input.json", "execution": f"{self.attempt_id}.execution.json"}
        if self.replay["status"] != "gap":
            for key in ("output", "judgment"):
                paths[key] = f"{self.attempt_id}.{key}.json"
        return paths


def stamp() -> str:
    return datetime.now(UTC).isoformat()


def _save(root: Path, name: str, data: object) -> dict:
    body = encode(data)
    (root / name).write_bytes(body)
    return {"root": "l0", "path": name, "sha256": hashlib.sha256(body).hexdigest()}


def _arm(tree: Tree, harness_version: str, instructions_sha256: str) -> dict:
    return {
        "edition": "omp", "harness_version": harness_version, "revision": tree.revision,
        "plugins": {"av-marketplace": {"version": tree.revision[:12], "sha256": tree.sha256}},
        "instructions_sha256": instructions_sha256, "config_sha256": digest({}),
        "test_version": _VERSION, "grader_version": _VERSION, "uses_model": False, "roles": [],
    }


def prepare(out: Path, base: Tree, candidate: Tree, controls: list[dict], recordings: Recordings,
            harness_version: str) -> dict:
    """Save the selected cases and freeze their input hashes before any replay."""
    root = out / "evidence"
    root.mkdir(parents=True)
    cases = []
    for control in controls:
        cid = control["id"]
        rows = recordings.by_control[cid]
        proof = _save(root, f"{cid}.input.json", [
            {"recording": row.label, "variant": row.variant, "sha256": row.sha256, "consent": row.consent}
            for row in rows
        ])
        cases.append({
            "case_id": cid, "case_version": "1", "task_id": cid, "task_version": "1",
            "family_id": cid, "family_version": "1", "source_id": "l0",
            "consent": "local_only" if any(row.consent == "local_only" for row in rows) else "public",
            "initial_state_sha256": digest({"workspace": "empty"}), "input_sha256": proof["sha256"],
            "tools": [], "limits": {"seconds": RECORDING_TIMEOUT_S},
            "expected": control["criterion"], "does_not_prove": control["does_not_prove"],
        })
    catalog = {"kind": "catalog", "schema_version": 1, "catalog_version": "1", "cases": cases,
               "families": [{"family_id": case["family_id"], "split": "work"} for case in cases]}
    quality_baseline_id = f"l0-{base.revision[:12]}"
    profile = {
        "kind": "profile", "schema_version": 1, "approved": True, "profile_version": "1",
        "quality_baseline_id": quality_baseline_id,
        "baseline": _arm(base, harness_version, recordings.instructions_sha256),
        "metric_profiles": {"l0": {
            "version": "1", "work_unit": "control", "start_event": "started_at", "end_event": "visible_at",
            "criterion_id": _CRITERION, "aggregation": "ratio", "p95_min_n": 20,
            "metrics": {"success_rate": dict(_SUCCESS_RATE, category="quality"),
                        "wait_s": {"direction": "lower", "unit": "s", "category": "time",
                                   "aggregation": "distribution"}},
        }},
    }
    plan = {
        "kind": "plan", "schema_version": 1, "series_id": f"{quality_baseline_id}-{candidate.id}",
        "goal": "Replay recorded controls without a model.", "level": "L0", "split": "work",
        "variable": {"kind": "plugin", "name": "av-marketplace"}, "quality_baseline_id": quality_baseline_id,
        "git_base_sha": base.revision, "candidate_id": candidate.id, "candidate_sha": candidate.revision,
        "candidate": _arm(candidate, harness_version, recordings.instructions_sha256), "metric_profile_id": "l0",
        "cases": [{"case_id": case["case_id"], "case_version": "1", "repetition_ids": ["1"], "scope": "required"}
                  for case in cases],
        "stop": {"max_attempts_per_repetition": 1, "time": None, "cost": None},
        "rules": [dict(_SUCCESS_RATE, metric="success_rate", scope="required", max_regression=0,
                       source={"edition": "omp", "quality_baseline_id": quality_baseline_id,
                               "metric_profile_id": "l0"})],
    }
    frozen = freeze(catalog, profile, plan, stamp())
    _save(root, "catalog.json", catalog)
    _save(root, "profile.json", profile)
    _save(root, "frozen-plan.json", frozen)
    return frozen


def _trial(root: Path, frozen: dict, case: dict, run: Run) -> dict:
    paths = run.evidence_paths()
    status = run.replay["status"]
    if status == "gap":
        status = "timeout" if any(row["code"] == "timeout" for row in run.replay["gaps"]) else "error"
    else:
        status = "completed"
    visible_at = run.ended_at if status == "completed" else None
    times = {"started_at": run.started_at, "ended_at": run.ended_at, "visible_at": visible_at}
    execution = {"attempt_id": run.attempt_id, "arm": run.arm, "control": case["case_id"],
                 "driver": run.control["driver"], "entrypoint": run.control["entrypoint"],
                 **times, "gaps": run.replay["gaps"]}
    if "error" in run.replay:
        execution["error"] = run.replay["error"]
    evidence = {"input": {"root": "l0", "path": paths["input"], "sha256": case["input_sha256"]},
                "execution": _save(root, paths["execution"], execution)}
    if status == "completed":
        evidence["output"] = _save(root, paths["output"], {"observations": run.replay["observations"]})
        evidence["judgment"] = _save(root, paths["judgment"], {
            "attempt_id": run.attempt_id, "output_sha256": evidence["output"]["sha256"],
            "grader_version": _VERSION, "criterion_id": _CRITERION,
            "outcome": "success" if run.replay["status"] == "pass" else "failure", "metrics": {},
        })
    observed = frozen["profile"]["baseline"] if run.arm == "baseline" else frozen["candidate"]
    return {
        "kind": "attempt", "schema_version": 1, "attempt_id": run.attempt_id, "arm": run.arm,
        **{key: frozen[key] for key in ("series_id", "plan_sha256", "quality_baseline_id")},
        "case_id": case["case_id"], "case_version": case["case_version"], "repetition_id": "1", "retry_of": None,
        **times, "queue_s": None, "human_wait_s": None, "human_active_s": None,
        "observed": observed | {key: case[key] for key in ("initial_state_sha256", "input_sha256", "limits", "tools")},
        "usage": None, "charges": [], "observations": {}, "evidence": evidence, "execution_status": status,
    }


def finish(out: Path, frozen: dict, runs: list[Run], started_at: str, ended_at: str) -> dict:
    """Write local evidence and return the sole series produced by AVH-108."""
    root = out / "evidence"
    cases = {case["case_id"]: case for case in frozen["cases"]}
    sources = []
    for run in runs:
        case = cases[run.control["id"]]
        proof = _save(root, f"{run.attempt_id}.attempt.json", _trial(root, frozen, case, run))
        sources.append(dict(proof, adapter="native", consent=case["consent"]))
    series = {key: frozen[key] for key in ("series_id", "git_base_sha", "candidate_sha")}
    series.update(started_at=started_at, ended_at=ended_at, sources=sources, frozen_plan={
        "root": "l0", "path": "frozen-plan.json", "sha256": digest(frozen),
    })
    bundle = out / "bundle.json"
    _save(out, bundle.name, {"kind": "bundle", "schema_version": 1, "series": [series]})
    report(bundle, root / "profile.json", {"l0": root}, out)
    result, = loads((out / "result.json").read_bytes(), "result")["series"]
    return result
