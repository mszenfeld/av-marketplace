"""Select readiness trials from repository paths and the contents of probed files."""

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from itertools import chain
from typing import Literal

from l0_select import scope


Target = tuple[str, str]


@dataclass(frozen=True)
class Change:
    path: str
    before: bytes | None  # Absent, or not loaded because has_probe(path) is false.
    after: bytes | None


@dataclass(frozen=True)
class Trial:
    title: str
    stage: Literal["pr", "release"]
    blocking: bool
    work_unit: str
    criterion: str
    edition: Literal["none", "claude", "omp"]
    absolute: bool  # Every required repetition of the candidate must succeed.
    bundle: bool  # An eligible AVH-108 series can prove it.
    inputs: re.Pattern[str] | None  # Whole-file evidence inputs, broader than selection rules.
    why_open: str | None = None


@dataclass(frozen=True)
class Rule:
    name: str
    pattern: re.Pattern[str]
    why: str
    targets: tuple[Target, ...] = ()
    l0: bool = False
    covered: bool = True


# Only a release policy change in AVH-113 enables this requirement.
OMP_BASELINE_REQUIRED = False

WORK_KINDS: dict[str, str] = {
    "review": "cost_per_unit",
    "plan_review": "cost_per_unit",
    "control": "cost_per_unit",
    "decision": "cost_per_success",
    "plan": "cost_per_success",
    "card": "cost_per_success",
    "scenario": "cost_per_success",
    "diagnosis": "cost_per_success",
}

_PLAN_REVIEW = "omp/native/plan-review/extensions/plan-review.ts"
_NATIVE_MANIFEST = "omp/native/plan-review/.omp-plugin/plugin.json"
_DELIVERY_EXTENSION = "plugins-omp/delivery/extensions/delivery.ts"
_MARKETPLACE = ".omp-plugin/marketplace.json"
_REVIEW_MANIFEST = "plugins/code-review/.claude-plugin/plugin.json"
# The Code Review eval turns the change overview off: its sessions list these instructions but never open them.
_OVERVIEW_TEXTS = (
    "plugins/code-review/agents/overview-reader.md",
    "plugins/code-review/commands/overview.md",
    "plugins/code-review/skills/overview-format/SKILL.md",
)
_MODEL_TRIAL_DISCLOSURE_PATHS = ("omp/overlay/code-review.json", "omp/preamble.md", "scripts/build_omp_edition.py")
MODEL_DOCS = ("docs/oh-my-pi.md", "docs/plugins/plan-review.md")

_L0 = ("l0", "rules")
_CLAUDE_REVIEW = ("code-review-eval", "code-review")
_REPLAY = ("plan-review-replay", "plan-review")
_REVIEWERS = ("plan-review-reviewers", "reviewer")
_DELIVERY = ("delivery-scenario", "delivery")
_DEBUG = ("debug-scenario", "debug")
_PLANNING = ("planning-scenario", "planner")
_FIX = ("fix-hidden-tests", "fix")
_FIX_AUTO = ("fix-hidden-tests", "fix-auto")
_FLOW = ("full-flow", "flow")
_REVIEW = ("code-review-omp", "code-review")

_MANIFEST_FILE = r"(?:\.omp-plugin/plugin|package)\.json"
_OMP_MANIFEST = re.compile(rf"plugins-omp/[^/]+/{_MANIFEST_FILE}")
_REVIEW_FILES = re.compile(rf"plugins-omp/code-review/(?!{_MANIFEST_FILE}$).+")
# The plugins the maintainer's Delivery scenario installs; rust-developer joins when the scenario installs it.
_DELIVERY_PLUGINS = ("delivery", "code-review", "commit", "python-developer", "frontend-developer", "php-developer")
_COMPARE = "compare PASS: blocking rule, every case with its runs and current judgments, no metric past its A/A threshold"
_ACCEPTANCE = "every required case passes its independent acceptance check in every repetition"
_BLIND = "blind comparison with the approved baseline passes"
_NO_RUNNER = "No tool runs this trial on a candidate revision yet."
_INFORMATIONAL = "Informational until the release rules change (AVH-113)."

TRIALS: dict[str, Trial] = {
    "l0": Trial(
        "L0 controls", "pr", True, "control",
        "every affected control accepts its valid recording and rejects its error recording",
        "none", True, False, None,
    ),
    "code-review-eval": Trial(
        "Code Review eval", "pr", True, "review", _COMPARE, "claude", False, False,
        re.compile(r"plugins/code-review/(?!tests/|skills/overview-format/(?!SKILL\.md$)).+"),
    ),
    "plan-review-replay": Trial(
        "Plan Review replay", "pr", True, "control", "replay PASS on every recorded segment",
        "none", False, False, re.compile(r"omp/native/plan-review/(?!tests/).+"),
    ),
    "plan-review-reviewers": Trial(
        "Plan Review reviewer comparison", "pr", True, "plan_review", _COMPARE, "omp", False, True, None,
    ),
    "delivery-scenario": Trial(
        "Delivery scenario", "release", True, "card", _ACCEPTANCE, "omp", True, True,
        re.compile(
            rf"plugins-omp/(?:{'|'.join(_DELIVERY_PLUGINS)})/.+"
            rf"|{re.escape(_MARKETPLACE)}|{re.escape(_PLAN_REVIEW)}|{re.escape(_NATIVE_MANIFEST)}"
        ),
    ),
    "debug-scenario": Trial(
        "Debug scenario", "release", True, "diagnosis", _ACCEPTANCE, "omp", True, True,
        re.compile(rf"plugins-omp/.+|{re.escape(_MARKETPLACE)}"),
    ),
    "qa-scenario": Trial(
        "QA scenario", "release", False, "scenario", _ACCEPTANCE, "omp", True, True,
        re.compile(rf"plugins-omp/qa/(?!{_MANIFEST_FILE}$).+"), _INFORMATIONAL,
    ),
    "planning-scenario": Trial(
        "Planning scenario", "release", False, "plan", _ACCEPTANCE, "omp", True, True, None, _NO_RUNNER,
    ),
    "fix-hidden-tests": Trial(
        "Fix hidden tests", "release", False, "decision", "independent hidden tests pass and the fix keeps the existing tests",
        "omp", True, True, _REVIEW_FILES, _INFORMATIONAL,
    ),
    "full-flow": Trial(
        "Full workflow", "release", False, "card", _ACCEPTANCE, "omp", True, True,
        re.compile(rf"plugins-omp/[^/]+/(?!{_MANIFEST_FILE}$).+"), _NO_RUNNER,
    ),
    "role-decisions": Trial(
        "Role decision comparison", "release", False, "decision", _BLIND, "omp", False, True,
        _REVIEW_FILES, "The full review series already gates the pull request.",
    ),
    "code-review-omp": Trial(
        "OMP Code Review", "release", False, "review", _BLIND, "omp", False, True,
        _REVIEW_FILES, "No approved OMP baseline: the case set has no confirmed clean change or false alarm.",
    ),
}

# Debug targets follow the runner's DEBUG_ROLES settings, not observed role use.
# The debug scenario does not gate changes to the planner or tester recommendation.
ROLE_TARGETS: dict[str, tuple[Target, ...]] = {
    "plan": (_PLANNING, ("qa-scenario", "test-planner"), ("qa-scenario", "config-author")),
    "advisor": (_REPLAY, _REVIEWERS, ("qa-scenario", "test-plan-reviewer"), _DEBUG),
    "executor": (_DELIVERY, _FIX, _FIX_AUTO, _DEBUG),
    "code_review": (
        _REVIEW, ("role-decisions", "security-auditor"), ("role-decisions", "code-quality-auditor"),
        ("role-decisions", "documentation-auditor"), _DELIVERY, _DEBUG,
    ),
    "challenger": (
        _REVIEW, ("role-decisions", "challenger"), ("role-decisions", "cross-verifier"),
        ("role-decisions", "overview-reader"), _DELIVERY, _DEBUG,
    ),
    "analyst": (_FIX, ("role-decisions", "feedback-analyzer"), _DELIVERY, _DEBUG),
    "tester": (("qa-scenario", "be-tester"), ("qa-scenario", "fe-tester"), ("qa-scenario", "desktop-tester")),
    "judge": (_DELIVERY, _FIX),
    "default": (_DELIVERY, _DEBUG),
    "slow": (_DELIVERY, _DEBUG),
}

RULES: tuple[Rule, ...] = (
    Rule(
        "tests", re.compile(r"(?:plugins|omp/native)/[^/]+/tests/.+|omp/claude-hooks/tests/.+|scripts/test_.+"),
        "Tests are not loaded by the candidate trials.",
    ),
    Rule(
        "omp-manifest", _OMP_MANIFEST,
        "OMP manifest changes matter to the runner when they alter what it installs or loads.",
    ),
    Rule(
        "plan-review", re.compile(r"omp/native/plan-review/.+"),
        "The maintainer replays Plan Review changes and compares the reviewer when its inputs change.", (_REPLAY,), l0=True,
    ),
    Rule(
        "overview", re.compile(rf"{'|'.join(map(re.escape, _OVERVIEW_TEXTS))}|plugins/code-review/skills/overview-format/.+"),
        "The Code Review eval turns the change overview off, so only changed frontmatter selects it.", l0=True, covered=False,
    ),
    Rule(
        "review-manifest", re.compile(re.escape(_REVIEW_MANIFEST)),
        "A new version alone does not change what the Code Review eval loads.", l0=True,
    ),
    Rule(
        "code-review", re.compile(r"plugins/code-review/.+"),
        "The maintainer's Code Review eval loads this Claude Code edition.", (_CLAUDE_REVIEW,), l0=True,
    ),
    Rule(
        "claude-manifest", re.compile(r"plugins/[^/]+/\.claude-plugin/plugin\.json"),
        "No candidate trial loads this Claude Code manifest.",
    ),
    Rule(
        "plan-review-copy", re.compile(r"plugins-omp/plan-review/.+"),
        "The generated Plan Review copy gets L0 controls while its native source selects the replay.", l0=True,
    ),
    Rule(
        "review-agents",
        re.compile(r"plugins-omp/code-review/agents/(security-auditor|code-quality-auditor|documentation-auditor|challenger|cross-verifier)\.md"),
        "The OMP review and the role decision comparison both exercise this agent.", (_REVIEW, ("role-decisions", "*")),
    ),
    Rule(
        "side-agents", re.compile(r"plugins-omp/code-review/agents/(feedback-analyzer|overview-reader)\.md"),
        "The role decision comparison exercises this agent outside the main review.", (("role-decisions", "*"),),
    ),
    Rule(
        "fix-agent", re.compile(r"plugins-omp/code-review/agents/fix-auto\.md"),
        "Hidden tests check this agent separately and as part of the full fix workflow.", (_FIX_AUTO, _FIX),
    ),
    Rule(
        "fixes", re.compile(r"plugins-omp/code-review/(?:agents/(?:composition-analyst|decision-analyst)\.md"
                            r"|commands/fix(?:-all|-report)?\.md|skills/decision-gate/.+\.md)"),
        "Independent hidden tests check that fixes work and preserve existing behavior.", (_FIX,),
    ),
    Rule(
        "review-handoff", re.compile(r"plugins-omp/code-review/(?:commands/review\.md|skills/verdict-protocol/.+\.md)"),
        "This entry point or verdict feeds both the OMP review and the full workflow.", (_REVIEW, _FLOW),
    ),
    Rule(
        "review-uncovered", re.compile(r"plugins-omp/code-review/(?:commands/(?:overview|analyze-feedback)\.md|skills/overview-format/.+\.md)"),
        "No candidate trial exercises these review utilities.", covered=False,
    ),
    Rule(
        "review-skills", re.compile(r"plugins-omp/code-review/.+\.md"),
        "The OMP review exercises these instructions.", (_REVIEW,),
    ),
    Rule(
        "qa-agents", re.compile(r"plugins-omp/qa/agents/(be-tester|fe-tester|desktop-tester|test-planner|test-plan-reviewer|config-author)\.md"),
        "The changed QA role needs its own scenario.", (("qa-scenario", "*"),),
    ),
    Rule(
        "qa-testing", re.compile(r"plugins-omp/qa/skills/(be|fe|desktop)-testing/.+\.md"),
        "The QA tester scenario exercises these testing instructions.", (("qa-scenario", "*-tester"),),
    ),
    Rule(
        "qa-planning", re.compile(r"plugins-omp/qa/(?:commands/create-plan\.md|skills/(?:test-plan-format|plan-authoring|state-combination-planning)/.+\.md)"),
        "These instructions affect both writing and reviewing a QA plan.",
        (("qa-scenario", "test-planner"), ("qa-scenario", "test-plan-reviewer")),
    ),
    Rule(
        "qa-config", re.compile(r"plugins-omp/qa/skills/env-config/.+\.md"),
        "The QA configuration author uses these instructions.", (("qa-scenario", "config-author"),),
    ),
    Rule(
        "qa-handoff", re.compile(r"plugins-omp/qa/(?:commands/run\.md|skills/(?:engine|report-format)/.+\.md)"),
        "The QA coordinator and the full workflow both depend on this handoff.", (("qa-scenario", "coordinator"), _FLOW),
    ),
    Rule(
        "qa-other", re.compile(r"plugins-omp/qa/.+\.md"),
        "The QA coordinator scenario covers these shared QA instructions.", (("qa-scenario", "coordinator"),),
    ),
    Rule(
        "debug", re.compile(r"plugins-omp/delivery/(?:commands/debug\.md|skills/debugging/.+\.md)"),
        "The debug scenario checks these diagnosis instructions.", (_DEBUG,),
    ),
    Rule(
        "delivery-extension", re.compile(re.escape(_DELIVERY_EXTENSION)),
        "The extension runs Delivery and the full workflow, and its plan format also guides planning and debugging.",
        (_DELIVERY, _FLOW), l0=True,
    ),
    Rule(
        "delivery-handoff", re.compile(r"plugins-omp/delivery/(?:commands/execute\.md|skills/orchestration/.+\.md|scripts/route_task\.py)"),
        "Delivery and the full workflow both depend on task routing and orchestration.", (_DELIVERY, _FLOW), l0=True,
    ),
    Rule(
        "delivery-other", re.compile(r"plugins-omp/(?:delivery|(?:python|frontend|php)-developer)/.+\.md"),
        "Delivery uses these instructions while implementing a card.", (_DELIVERY,),
    ),
    Rule(
        "commit-text", re.compile(r"plugins-omp/commit/.+\.md"),
        "No candidate trial directly exercises the commit instructions.", covered=False,
    ),
    Rule(
        "rust-text", re.compile(r"plugins-omp/rust-developer/.+\.md"),
        "The Delivery scenario does not install the Rust developer, so no candidate trial exercises its instructions.", covered=False,
    ),
    Rule(
        "omp-code", re.compile(r"plugins-omp/(?:code-review|qa|delivery)/.+"),
        "L0 controls check this generated support code.", l0=True,
    ),
    Rule(
        "commit-code", re.compile(r"plugins-omp/commit/.+"),
        "The commit plugin's support code does not select a candidate trial on its own.",
    ),
    Rule(
        "omp-source", re.compile(r"omp/(?:overlay/[^/]+\.json|preamble\.md|remote-plugins\.json|claude-hooks/[^/]+|native/delivery/.+)"
                                 r"|scripts/build_omp_edition\.py"
                                 r"|plugins/(?:qa|commit|python-developer|frontend-developer|php-developer|rust-developer)/.+"),
        "L0 checks this OMP source and the generated files select any candidate trials.", l0=True,
    ),
    Rule(
        "claude-code", re.compile(r"plugins/delivery/scripts/.+"),
        "L0 checks support code shared with OMP Delivery.", l0=True,
    ),
    Rule(
        "claude-only", re.compile(r"plugins/(?:delivery|web-auditor|superutils|simple-language|security-pipeline)/.+|external_plugins/.+"),
        "The Claude Code contribution guide calls for a run on a real project instead of an OMP trial.", covered=False,
    ),
    Rule(
        "evaluators", re.compile(r"scripts/(?:eval_|av_eval|l0_|av_l0).+"),
        "L0 controls cover changes to the evaluation tools and recordings.", l0=True,
    ),
    Rule(
        "models", re.compile("|".join(map(re.escape, MODEL_DOCS))),
        "Only changed model recommendations select the trials that exercise those roles.",
    ),
    Rule(
        "docs", re.compile(r"docs/.+|README\.md|CLAUDE\.md|LICENSE"),
        "This documentation or license does not change candidate trial inputs.",
    ),
    Rule(
        "tooling", re.compile(r"\.github/.+|\.av/.+|\.gitignore|\.gitattributes|\.(?:claude|omp)-plugin/marketplace\.json"
                              r"|scripts/(?:check_[^/]+|qa_agent_runs)\.py"),
        "Project tooling selects no candidate trial unless the OMP catalog changes what a runner installs.",
    ),
)


def is_runtime_manifest(path: str) -> bool:
    """Return whether the blocking release runners project metadata from this path."""
    return path in (_MARKETPLACE, _NATIVE_MANIFEST) or _OMP_MANIFEST.fullmatch(path) is not None


def is_projected(trial: str, path: str) -> bool:
    """Return whether only part of this file is an input of the trial."""
    if trial == _CLAUDE_REVIEW[0]:
        return path == _REVIEW_MANIFEST or path in _OVERVIEW_TEXTS
    return trial in (_DELIVERY[0], _DEBUG[0]) and is_runtime_manifest(path)


_FRONTMATTER = re.compile(rb"---[ \t]*\r?\n.*?^---[ \t]*\r?$", re.M | re.S)


def projected_input(trial: str, path: str, data: bytes) -> bytes:
    """Keep the frontmatter or manifest fields that affect what the trial's runner installs or loads."""
    if not is_projected(trial, path):
        return data
    if path in _OVERVIEW_TEXTS:
        frontmatter = _FRONTMATTER.match(data)
        return data if frontmatter is None else frontmatter.group()

    try:
        manifest = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return data
    if not isinstance(manifest, dict):
        return data

    if path == _MARKETPLACE:
        plugins = manifest.get("plugins")
        metadata = manifest.get("metadata", {})
        if not isinstance(metadata, dict) or not isinstance(plugins, list) or not all(
            isinstance(plugin, dict) and isinstance(plugin.get("name"), str) for plugin in plugins
        ):
            return data

        manifest = {
            "metadata": {"pluginRoot": metadata["pluginRoot"]} if "pluginRoot" in metadata else {},
            "plugins": [
                {key: plugin[key] for key in ("name", "source") if key in plugin}
                for plugin in plugins
                if trial == _DEBUG[0] or plugin["name"] in _DELIVERY_PLUGINS
            ],
        }
    elif path == _REVIEW_MANIFEST:
        manifest.pop("version", None)
    else:
        manifest.pop("description", None)
        if path.endswith("/plugin.json"):
            manifest.pop("category", None)

        version = manifest.pop("version", None)
        if path == _NATIVE_MANIFEST:
            if not isinstance(version, str) or not (parts := re.findall(r"\d+", version)):
                return data
            # The Delivery pilot uses the recorded plan before 0.3.0 and replays the arm's gate thereafter.
            manifest["version"] = "replayed plan" if tuple(map(int, parts)) >= (0, 3, 0) else "recorded plan"

    return json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()


_TEMPLATE = rb"`(?:\\[\s\S]|[^\\`])*`\s*;"
_ARGS = rb"\[(?:\"(?:\\[\s\S]|[^\\\"])*\"|'(?:\\[\s\S]|[^\\'])*'|[^\]\"';])*\]\s*;"
_INLINE_VALUE = rb'''(?:"(?:\\[^\r\n]|[^"\\\r\n])*"|'(?:\\[^\r\n]|[^'\\\r\n])*'|[^"';`{}/\r\n])+;'''
_DECLARATION_START = rb"(?:^|(?<=[;{}]))[ \t]*(?:(?:export|declare)[ \t]+)*(?:const|let|var)[ \t]+"
_INITIALIZER = rb"\s*(?::[^=\n]+)?=\s*"
_SIMPLE_DECLARATION = re.compile(_INITIALIZER + rb"(?:" + _TEMPLATE + b"|" + _INLINE_VALUE + rb")")
_DECLARATION_VALUES = {
    name: re.compile(_INITIALIZER + value)
    for name, value in (
        (b"REVIEW_TIMEOUT_MS", rb"[^;\n]+;"),
        (b"REVIEWER_ARGS", _ARGS),
        (b"REVIEWER_PROMPT", _TEMPLATE),
        (b"PLAN_REVIEW_PROMPT", _TEMPLATE),
        (b"PLAN_FORMAT", _TEMPLATE),
    )
}
_EXEC = re.compile(rb'''\bawait\s+pi\.exec\s*\(\s*(?:"omp"|'omp')\s*,''')
# An unclosed block comment consumes the rest of the input.
_TS_TOKENS = re.compile(rb'''//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)|(["'`])(?:\\[\s\S]|(?!\1)[^\\])*\1|[()"'`]''')
_EXEC_END = re.compile(rb"\s*;")
_INTERPOLATION = re.compile(rb"\\[\s\S]|\$\{\s*([A-Za-z_$][\w$]*)\s*\}")


def _only_match(pattern: re.Pattern[bytes], data: bytes) -> re.Match[bytes] | None:
    matches = pattern.finditer(data)
    first = next(matches, None)
    return first if next(matches, None) is None else None


def _declaration(data: bytes, name: bytes) -> bytes | None:
    prefix = re.compile(_DECLARATION_START + re.escape(name) + rb"(?![\w$])", re.M)
    declaration = _only_match(prefix, data)
    if declaration is None:
        return None

    value = _DECLARATION_VALUES.get(name, _SIMPLE_DECLARATION)
    end = value.match(data, declaration.end())
    return data[declaration.start():end.end()] if end is not None else None


def _reviewer_exec(data: bytes) -> bytes | None:
    call = _only_match(_EXEC, data)
    if call is None:
        return None

    depth = 1
    for token in _TS_TOKENS.finditer(data, call.end()):
        piece = token.group()
        if piece == b"(":
            depth += 1
        elif piece == b")":
            depth -= 1
            if depth == 0:
                end = _EXEC_END.match(data, token.end())
                return data[call.start():end.end()] if end is not None else None
        elif piece in (b'"', b"'", b"`"):
            return None

    return None


def _facet_hash(data: bytes, names: tuple[bytes, ...], *extra: bytes | None) -> str | None:
    digest = sha256()
    pending = list(names)
    seen = set(names)

    # Declarations can themselves interpolate other values; visit each name once.
    for fragment in chain(extra, (_declaration(data, name) for name in pending)):
        if fragment is None:
            return None
        digest.update(fragment)
        for token in _TS_TOKENS.finditer(fragment):
            if token[1] != b"`":
                continue
            for match in _INTERPOLATION.finditer(fragment, token.start() + 1, token.end() - 1):
                name = match[1]
                if name is not None and name not in seen:
                    seen.add(name)
                    pending.append(name)

    return digest.hexdigest()


def facets(path: str, data: bytes | None) -> dict[str, str]:
    """Fingerprint fragments and their interpolated declarations, or the file if extraction fails."""
    if data is None or path not in (_PLAN_REVIEW, _DELIVERY_EXTENSION):
        return {}

    if path == _DELIVERY_EXTENSION:
        planner = _facet_hash(data, (b"PLAN_FORMAT",))
        return {"planner": sha256(data).hexdigest() if planner is None else planner}

    reviewer = _facet_hash(data, (b"REVIEW_TIMEOUT_MS", b"REVIEWER_ARGS", b"REVIEWER_PROMPT"), _reviewer_exec(data))
    planner = _facet_hash(data, (b"PLAN_REVIEW_PROMPT",))
    file_hash = sha256(data).hexdigest() if reviewer is None or planner is None else ""
    return {
        "reviewer": file_hash if reviewer is None else reviewer,
        "planner": file_hash if planner is None else planner,
    }


_FENCE_LINE = re.compile(r"^ {0,3}(`{3,})([^`\n]*)$", re.M)
_MODEL_HEADER = re.compile(r"^modelRoles:[ \t]*(?:#.*)?\r?$", re.M)
_MODEL_ROW = re.compile(r" {2}([^\s:]+):[ \t]+(\S+)(?:[ \t]+#.*)?[ \t]*")


def _yaml_blocks(text: str) -> Iterator[str]:
    fence_length = 0
    body_start = None
    for line in _FENCE_LINE.finditer(text):
        width = line.end(1) - line.start(1)
        suffix = line[2]
        if not fence_length:
            fence_length = width
            body_start = line.end() + 1 if suffix.strip() == "yaml" else None
        elif width >= fence_length and not suffix.removesuffix("\r").strip(" \t"):
            if body_start is not None:
                yield text[body_start:line.start()]
            fence_length = 0
            body_start = None


def recommended_models(data: bytes | None) -> dict[str, str]:
    """Read the first YAML modelRoles mapping, excluding later examples."""
    if data is None:
        return {}

    for body in _yaml_blocks(data.decode()):
        header = _MODEL_HEADER.search(body)
        if header is None:
            continue

        roles: dict[str, str] = {}
        for line in body[header.end():].splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if not line.startswith((" ", "\t")):
                break
            if (row := _MODEL_ROW.fullmatch(line)) is None:
                raise ValueError(f"The modelRoles block contains a malformed row: {line!r}")
            role, model = row.groups()
            if role in roles:
                raise ValueError(f"The modelRoles block repeats {role}.")
            roles[role] = model
        return roles

    return {}


def has_probe(path: str) -> bool:
    """Return whether trial selection needs the before and after contents."""
    return (path in (_PLAN_REVIEW, _DELIVERY_EXTENSION, *MODEL_DOCS) or is_runtime_manifest(path)
            or is_projected(_CLAUDE_REVIEW[0], path))


def target_id(target: Target) -> str:
    """Return the evidence and metric-profile key for a trial and role."""
    return f"{target[0]}:{target[1]}"


def _matching_rule(path: str) -> tuple[Rule, re.Match[str]] | None:
    for rule in RULES:
        if (match := rule.pattern.fullmatch(path)) is not None:
            return rule, match
    return None


def rule_for(path: str) -> Rule | None:
    """Return the first rule whose pattern matches the entire path."""
    match = _matching_rule(path)
    return match[0] if match is not None else None


def _model_targets(change: Change) -> set[Target]:
    before = recommended_models(change.before)
    if change.before == change.after:
        return set()
    after = recommended_models(change.after)
    selected: set[Target] = set()
    for role in sorted(before.keys() | after.keys()):
        if before.get(role) != after.get(role):
            if role not in ROLE_TARGETS:
                raise ValueError(f"No trial maps the changed model recommendation for {role}.")
            selected.update(ROLE_TARGETS[role])
    return selected


def _projected_targets(change: Change) -> Iterator[Target]:
    for target in (_CLAUDE_REVIEW, _DELIVERY, _DEBUG):
        inputs = TRIALS[target[0]].inputs
        if inputs is None or inputs.fullmatch(change.path) is None or not is_projected(target[0], change.path):
            continue
        before = None if change.before is None else projected_input(target[0], change.path, change.before)
        after = None if change.after is None else projected_input(target[0], change.path, change.after)
        if before != after:
            yield target


def _rule_targets(change: Change, rule: Rule, match: re.Match[str]) -> set[Target]:
    if rule.name == "models":
        return _model_targets(change)

    selected = {(trial, role.replace("*", match[1]) if "*" in role else role) for trial, role in rule.targets}
    if change.before == change.after:
        return selected

    selected.update(_projected_targets(change))
    if change.path in (_PLAN_REVIEW, _DELIVERY_EXTENSION):
        before, after = facets(change.path, change.before), facets(change.path, change.after)
        if before.get("reviewer") != after.get("reviewer"):
            selected.add(_REVIEWERS)
        if before.get("planner") != after.get("planner"):
            selected.add(_PLANNING)
            if change.path == _DELIVERY_EXTENSION:
                selected.add(_DEBUG)
    return selected


def _requirement(target: Target, paths: set[str], modules: set[str]) -> dict:
    name, role = target
    trial = TRIALS[name]
    key = target_id(target)
    row = {
        "id": key, "trial": name, "role": role, "title": trial.title, "stage": trial.stage,
        "blocking": trial.blocking, "why_open": trial.why_open, "criterion": trial.criterion,
        "work_unit": trial.work_unit, "cost_metric": WORK_KINDS[trial.work_unit], "time_metric": "wait_s",
        "metric_profile_id": key, "paths": sorted(paths),
    }
    if target == _L0:
        row["modules"] = sorted(modules)
    return row


def select(changes: list[Change]) -> dict:
    """Explain trial requirements for changed paths without reading files or Git.

    The L0 runner still uses scope(path) for every path, so it may run controls
    that readiness does not require, such as for README-only changes. An
    unrecognized recommendation is reported as unknown but uses that path's L0 scope.
    """
    paths, uncovered, unknown = [], [], []
    target_paths: dict[Target, set[str]] = {}
    modules: set[str] = set()
    generated_plugins: str | None = None

    for change in sorted(changes, key=lambda change: change.path):
        path = change.path
        matched = _matching_rule(path)
        if matched is None:
            rule = None
            selected: set[Target] = set()
            why = "No readiness rule matches this path."
        else:
            rule, match = matched
            try:
                selected = _rule_targets(change, rule, match)
            except ValueError as error:
                rule = None
                selected = set()
                why = str(error)
            else:
                why = rule.why

        if rule is None:
            unknown.append(path)
            selected.add(_L0)
            modules.update(scope(path if matched is not None else "")[0])
        else:
            if rule.l0:
                selected.add(_L0)
                modules.update(scope(path)[0])
            if rule.name == "omp-source":
                if generated_plugins is None:
                    generated_plugins = ", ".join(sorted({
                        item.path.split("/", 2)[1] for item in changes if item.path.startswith("plugins-omp/")
                    }))
                generated = f"changed generated plugins: {generated_plugins}" if generated_plugins else "the generated edition is unchanged"
                why = f"{why[:-1]}; {generated}."
            if not rule.covered:
                uncovered.append({
                    "path": path,
                    "why": "Claude Code only: docs/contributing.md asks for a run on a real project."
                    if rule.name == "claude-only" else "No evaluator runs this text.",
                })

        for target in selected:
            target_paths.setdefault(target, set()).add(path)
        paths.append({
            "path": path, "rule": rule.name if rule is not None else "unknown", "why": why,
            "targets": sorted(map(target_id, selected)),
        })

    selected_trials = {trial for trial, _ in target_paths}
    notes = []
    if _CLAUDE_REVIEW not in target_paths and any(change.path in _MODEL_TRIAL_DISCLOSURE_PATHS for change in changes):
        notes.append("CLAUDE.md: the pull request body says that it was not evaluated.")

    return {
        "paths": paths,
        "requirements": [_requirement(target, target_paths[target], modules) for target in sorted(target_paths, key=target_id)],
        "not_needed": [{"trial": name, "why": "No changed path selects it."} for name in sorted(TRIALS.keys() - selected_trials)],
        "uncovered": uncovered,
        "unknown": unknown,
        "notes": notes,
    }


CLAUDE_RULES_SHA256 = "17694affb8547bac0ac0cacf8c7a8600c6e306ccac6cc887f04447efeb233f40"


def claude_rules_sha256(text: str) -> str:
    """Hash the two governing CLAUDE.md sections without trailing whitespace."""
    sections = re.finditer(r"^## (?:code-review eval|plan-review eval)\n.*?(?=^## |\Z)", text, re.M | re.S)
    return sha256("\n\n".join(section.group().rstrip() for section in sections).encode()).hexdigest()
