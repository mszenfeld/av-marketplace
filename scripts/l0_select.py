"""Select model-free replay controls and flag paths for model evaluation."""

import re
from typing import Literal

MODULES: dict[str, tuple[str, ...]] = {
    name: (
        f"plugins/{name}/",
        f"plugins-omp/{name}/",
        f"omp/native/{name}/",
        f"omp/overlay/{name}.json",
        f"docs/plugins/{name}.md",
        f"docs/plugins/{name}/",
    )
    for name in ("plan-review", "code-review", "qa", "delivery")
}
MODULES["evaluation"] = (
    "scripts/eval_",
    "scripts/av_eval",
    "scripts/test_av_eval",
    "docs/evaluations.md",
)
_ALL_MODULES = tuple(sorted(MODULES))
_RULE_PATHS = ("scripts/l0_", "scripts/av_l0.py")
_GRADER_PATHS = ("scripts/eval_", "scripts/av_eval.py")
SHARED: tuple[str, ...] = (
    *_RULE_PATHS,
    "scripts/build_omp_edition.py",
    "omp/preamble.md",
    ".claude-plugin/",
    ".omp-plugin/",
)
_REQUIRED_EVALS = (
    ("plugins/code-review/", "code-review-eval-required"),
    ("omp/native/plan-review/", "plan-review-eval-required"),
)
_MODEL_TRIAL_PATHS = re.compile(
    r"(?:plugins|omp/native)/[^/]+/(?:agents|commands|skills)/.+\.md"
    r"|omp/(?:overlay/[^/]+\.json|preamble\.md)"
    r"|omp/native/[^/]+/extensions/[^/]+\.ts"
    r"|docs/(?:oh-my-pi|plugins/plan-review)\.md"
)


def scope(path: str) -> tuple[list[str], str]:
    """Return affected modules and why this repository-relative path selects them."""
    if "/av_config/" in path or path.startswith(SHARED):
        return list(_ALL_MODULES), "shared"
    for module, prefixes in MODULES.items():
        if path.startswith(prefixes):
            return [module], "module"
    return list(_ALL_MODULES), "unknown"


def select(changed: list[str], controls: list[dict]) -> tuple[list[dict], list[str]]:
    """Return sorted path explanations and control IDs for the union of modules."""
    paths = []
    affected = set()
    for path in sorted(changed):
        modules, why = scope(path)
        paths.append({"path": path, "modules": modules, "why": why})
        affected.update(modules)

    return paths, sorted(control["id"] for control in controls if control["module"] in affected)


def model_trial_reason(
    path: str,
) -> Literal["code-review-eval-required", "plan-review-eval-required", "model-trial-recommended"] | None:
    """Distinguish the maintainer's required evals from a path-based recommendation.

    Whether a Plan Review change also needs the reviewer comparison depends on
    the diff, which a path cannot show.
    """
    for prefix, reason in _REQUIRED_EVALS:
        if path.startswith(prefix):
            return None if path.startswith(f"{prefix}tests/") else reason
    if _MODEL_TRIAL_PATHS.fullmatch(path):
        return "model-trial-recommended"
    return None


def model_trial(changed: list[str]) -> list[str]:
    """Return sorted paths that require or warrant checking model behavior."""
    return sorted(path for path in changed if model_trial_reason(path) is not None)


def rules_changed(changed: list[str]) -> list[str]:
    """Return sorted paths that change the trusted replay rules, recordings or grader."""
    return sorted(path for path in changed if path.startswith((*_RULE_PATHS, *_GRADER_PATHS)))
