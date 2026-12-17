#!/usr/bin/env python3
"""Validate a v1 change overview against its schema and the repository diff."""
from __future__ import annotations

import json
import re
import subprocess
from collections import defaultdict
from collections.abc import Iterator
from itertools import chain
from pathlib import Path
from typing import NamedTuple

from overview import (
    ARTIFACT_DIRS,
    MAX_FILE_BYTES,
    OverviewError,
    Parser,
    Totals,
    changed_files,
    choose_mode,
    git,
    patch_filename,
    read_worktree_file,
    repo_root,
    uncommitted_paths,
    untracked_paths,
)

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "overview-v1.schema.json"
MAX_DOCUMENT_BYTES = 1024 * 1024
# Pin the inexact rename search limit for numstat, name-status and patch output.
DIFF_OPTIONS = (
    "--diff-algorithm=myers", "--indent-heuristic", "--inter-hunk-context=0",
    "--no-ext-diff", "--no-textconv", "-l1000",
)
HUNK = re.compile(r"^@@ -([0-9]+)(?:,([0-9]+))? \+([0-9]+)(?:,([0-9]+))? @@")
KEYWORDS = frozenset((
    "$schema", "$id", "$defs", "$ref", "title", "description", "type", "properties", "required",
    "items", "enum", "const", "pattern", "minLength", "maxLength", "minItems", "maxItems", "minimum",
    "maximum", "allOf", "if", "then",
))
JSON_TYPES = {
    "object": (dict,), "array": (list,), "string": (str,), "integer": (int,),
    "number": (int, float), "boolean": (bool,), "null": (type(None),),
}
LEVELS = {"none": 0, "low": 1, "medium": 2, "high": 3}
Pointer = tuple[str, ...]
SidePath = tuple[str, str]
HunkRanges = dict[SidePath, list[tuple[int, int]]]
ID_GROUPS = (("topics",), ("rules",), ("changes",), ("tests",), ("verification", "checks"), ("risks",), ("figures",))
LOCATION_GROUPS = (("topics",), ("rules",), ("tests",), ("verification", "checks"))


class Diagnostic(NamedTuple):
    code: str
    pointer: Pointer
    message: str

    def print_line(self) -> None:
        pointer = "".join("/" + piece.replace("~", "~0").replace("/", "~1") for piece in self.pointer)
        level = "warning" if self.code == "unknown-field" else "problem"
        print(f"{level}: {self.code} {json.dumps(pointer)}: {self.message}")


def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate object key")
        result[key] = value
    return result


def reject_constant(constant: str) -> None:
    raise ValueError(f"Not a JSON constant: {constant}")


def strict_equal(left: object, right: object) -> bool:
    return type(left) is type(right) and left == right


class Schema:
    """Interpret the subset used by the bundled v1 schema."""

    def __init__(self, schema: dict) -> None:
        self.schema = schema
        self.definitions = schema.get("$defs", {})
        self.check_keywords(schema)

    def resolve(self, reference: str) -> dict:
        prefix = "#/$defs/"
        name = reference.removeprefix(prefix)
        if not reference.startswith(prefix) or "/" in name or name not in self.definitions:
            raise OverviewError(f"Unsupported schema reference: {json.dumps(reference)}")
        return self.definitions[name]

    def check_keywords(self, schema: dict) -> None:
        # Inspect the whole schema, even branches and properties absent in this document.
        for keyword, contents in schema.items():
            if keyword not in KEYWORDS:
                raise OverviewError(f"Unsupported schema keyword: {json.dumps(keyword)}")
            if keyword in ("$defs", "properties"):
                for child in contents.values():
                    self.check_keywords(child)
            elif keyword in ("items", "if", "then"):
                self.check_keywords(contents)
            elif keyword == "allOf":
                for child in contents:
                    self.check_keywords(child)
            elif keyword == "$ref":
                self.resolve(contents)
            elif keyword == "pattern":
                if not contents.startswith("^") or not contents.endswith("$"):
                    raise OverviewError("Schema patterns must be anchored with ^ and $.")
                try:
                    re.compile(contents[1:-1])
                except re.error as error:
                    raise OverviewError("Invalid regular expression in the schema.") from error
            elif keyword == "type":
                types = [contents] if isinstance(contents, str) else contents
                if any(kind not in JSON_TYPES for kind in types):
                    raise OverviewError("Unsupported type in the schema.")

    def diagnose(self, value: object, schema: dict, pointer: Pointer) -> Iterator[Diagnostic]:
        kinds = schema.get("type", [])
        if isinstance(kinds, str):
            kinds = [kinds]
        if kinds and not any(type(value) in JSON_TYPES[kind] for kind in kinds):
            yield Diagnostic("schema", pointer, f"Expected type {json.dumps(schema['type'])}.")
            return

        if "const" in schema and not strict_equal(value, schema["const"]):
            yield Diagnostic("schema", pointer, "Value does not equal the required constant.")
        if "enum" in schema and not any(strict_equal(value, choice) for choice in schema["enum"]):
            yield Diagnostic("schema", pointer, "Value is not one of the allowed choices.")
        if "$ref" in schema:
            yield from self.diagnose(value, self.resolve(schema["$ref"]), pointer)

        if isinstance(value, dict):
            properties = schema.get("properties", {})
            for field, child in value.items():
                if field in properties:
                    yield from self.diagnose(child, properties[field], (*pointer, field))
                elif "object" in kinds:
                    yield Diagnostic("unknown-field", (*pointer, field), "Field is not defined in this schema.")
            for field in schema.get("required", ()):
                if field not in value:
                    yield Diagnostic("schema", (*pointer, field), "Required field is missing.")
        elif isinstance(value, list):
            yield from check_limits(len(value), schema, pointer, "minItems", "maxItems", "Array length")
            if "items" in schema:
                for i, item in enumerate(value):
                    yield from self.diagnose(item, schema["items"], (*pointer, str(i)))
        elif isinstance(value, str):
            yield from check_limits(len(value), schema, pointer, "minLength", "maxLength", "String length")
            pattern = schema.get("pattern")
            if pattern is not None and re.fullmatch(pattern[1:-1], value) is None:
                yield Diagnostic("schema", pointer, "String does not match the required format.")
        elif type(value) in (int, float):
            yield from check_limits(value, schema, pointer, "minimum", "maximum", "Number")

        for child in schema.get("allOf", ()):
            yield from self.diagnose(value, child, pointer)
        if "if" in schema and "then" in schema:
            if not any(issue.code == "schema" for issue in self.diagnose(value, schema["if"], pointer)):
                yield from self.diagnose(value, schema["then"], pointer)


def check_limits(
    value: int | float, schema: dict, pointer: Pointer, minimum: str, maximum: str, label: str,
) -> Iterator[Diagnostic]:
    if minimum in schema and value < schema[minimum]:
        yield Diagnostic("schema", pointer, f"{label} must be at least {schema[minimum]}.")
    if maximum in schema and value > schema[maximum]:
        yield Diagnostic("schema", pointer, f"{label} must be at most {schema[maximum]}.")


def in_document_order(issues: list[Diagnostic], document: dict) -> list[Diagnostic]:
    if len(issues) < 2:
        return issues

    positions: dict[int, dict[str, int]] = {}

    def position(issue: Diagnostic) -> list[int]:
        node = document
        order = []
        for piece in issue.pointer:
            if isinstance(node, dict):
                if id(node) not in positions:
                    positions[id(node)] = {key: i for i, key in enumerate(node)}
                order.append(positions[id(node)].get(piece, len(node)))
                if piece not in node:
                    break
                node = node[piece]
            else:
                index = int(piece)
                order.append(index)
                node = node[index]
        return order

    issues.sort(key=position)
    return issues


def entries(document: dict, group: Pointer) -> Iterator[tuple[Pointer, dict]]:
    collection = document
    for field in group:
        collection = collection.get(field, ())
    for i, entry in enumerate(collection):
        yield (*group, str(i)), entry


def reference_issues(references: Iterator[tuple[Pointer, str]], known: set[str]) -> Iterator[Diagnostic]:
    seen: set[str] = set()
    for pointer, identifier in references:
        if identifier in seen:
            yield Diagnostic("duplicate-id", pointer, f"Repeated reference to {json.dumps(identifier)}.")
        if identifier not in known:
            yield Diagnostic("unknown-id", pointer, f"No matching entry for {json.dumps(identifier)}.")
        seen.add(identifier)


def identifier_issues(document: dict) -> Iterator[Diagnostic]:
    seen: set[str] = set()
    groups: dict[Pointer, set[str]] = {}
    for group in ID_GROUPS:
        identifiers: set[str] = set()
        for pointer, item in entries(document, group):
            identifier = item["id"]
            if identifier in seen:
                yield Diagnostic("duplicate-id", (*pointer, "id"), f"Repeated ID {json.dumps(identifier)}.")
            identifiers.add(identifier)
            seen.add(identifier)
        groups[group] = identifiers

    targets = {"ruleIds": ("rules",), "topicIds": ("topics",), "testIds": ("tests",)}
    fields = {
        ("topics",): ("ruleIds",), ("changes",): ("topicIds",), ("tests",): ("ruleIds",),
        ("verification", "checks"): ("ruleIds", "testIds"), ("risks",): ("ruleIds",), ("figures",): ("topicIds",),
    }
    references = []
    for group, lists in fields.items():
        for pointer, item in entries(document, group):
            for field in lists:
                references.extend(reference_issues(
                    (((*pointer, field, str(i)), identifier) for i, identifier in enumerate(item.get(field, ()))),
                    groups[targets[field]],
                ))
    for pointer, policy in entries(document, ("policies",)):
        references.extend(reference_issues(
            (((*pointer, "effects", str(i), "ruleId"), effect["ruleId"]) for i, effect in enumerate(policy["effects"])),
            groups[("rules",)],
        ))
    yield from in_document_order(references, document)


def consistency_issues(document: dict) -> Iterator[Diagnostic]:
    qa = document["verification"]["qa"]
    if qa["total"] != qa["passed"] + qa["failed"] + qa["noResult"]:
        yield Diagnostic(
            "inconsistent", ("verification", "qa", "total"), "QA total must equal passed, failed and noResult combined.",
        )

    highest = max((risk["level"] for risk in document["risks"]), key=LEVELS.__getitem__, default="none")
    if document["summary"]["risk"] != highest:
        yield Diagnostic("inconsistent", ("summary", "risk"), "Summary risk must match the highest listed risk.")
    for pointer, rule in entries(document, ("rules",)):
        identifier, verdict = rule["id"], rule["verdict"]
        linked_risks = (risk for risk in document["risks"] if identifier in risk["ruleIds"])
        if verdict == "violated" and not any(risk["level"] == "high" for risk in linked_risks):
            yield Diagnostic("inconsistent", pointer, "A violated rule must have a high risk that references it.")
        if verdict == "at-risk" and next(linked_risks, None) is None:
            yield Diagnostic("inconsistent", pointer, "An at-risk rule must have a risk that references it.")


def verify_commit(repo: Path, sha: str) -> bool:
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}"],
        cwd=repo, capture_output=True, check=False,
    )
    if result.returncode == 0:
        return result.stdout.rstrip(b"\n") == sha.encode("ascii")
    if result.returncode == 1:
        return False
    raise OverviewError(f"git rev-parse failed (exit {result.returncode})")


def patch_hunks(repo: Path, revisions: tuple[str, ...]) -> HunkRanges:
    patch = git(
        repo, "-c", "core.quotePath=false", "-c", "diff.noprefix=false", "-c", "diff.mnemonicPrefix=false",
        "diff", "--no-color", "-U3", "-M", "--src-prefix=a/", "--dst-prefix=b/", *DIFF_OPTIONS, *revisions, "--",
    )
    ranges: HunkRanges = defaultdict(list)
    old_path = new_path = None
    started = False
    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            old_path = new_path = None
            started = False
        elif line.startswith("@@ "):
            started = True
            match = HUNK.match(line)
            if match is None:
                raise OverviewError("Git returned an invalid hunk header.")
            old_start, old_length, new_start, new_length = match.groups()
            for side, path, start, length in (
                ("old", old_path, old_start, old_length), ("new", new_path, new_start, new_length),
            ):
                count = int(length) if length is not None else 1
                if path is not None and count:
                    first = int(start)
                    ranges[side, path].append((first, first + count - 1))
        elif not started:
            if line.startswith("--- "):
                old_path = patch_filename(line[4:], "a/")
            elif line.startswith("+++ "):
                new_path = patch_filename(line[4:], "b/")
    return ranges


def blob_bytes(repo: Path, revision: str, path: str) -> bytes | None:
    # ls-tree identifies gitlinks even when the submodule's commit is absent locally.
    entry = git(repo, "ls-tree", "-z", "--long", revision, "--", f":(literal){path}")
    if not entry:
        raise OverviewError("A path from the diff is missing from its Git tree.")
    metadata = entry.split("\t", 1)[0]
    _, kind, oid, size = metadata.split()
    if kind != "blob" or int(size) > MAX_FILE_BYTES:
        return None

    result = subprocess.run(["git", "cat-file", "blob", oid], cwd=repo, capture_output=True, check=False)
    if result.returncode:
        raise OverviewError(f"git cat-file failed (exit {result.returncode})")
    if len(result.stdout) != int(size):
        raise OverviewError("Git returned a blob whose size does not match its tree entry.")
    return result.stdout


def text_line_count(data: bytes | None) -> int | None:
    if data is None or data.find(b"\0", 0, 8192) != -1:
        return None
    return data.count(b"\n") + int(bool(data) and not data.endswith(b"\n"))


def location_entries(document: dict) -> Iterator[tuple[Pointer, dict]]:
    for group in LOCATION_GROUPS:
        for pointer, item in entries(document, group):
            for i, location in enumerate(item.get("locations", ())):
                yield (*pointer, "locations", str(i)), location


def location_issues(
    repo: Path, locations: Iterator[tuple[Pointer, dict]], sides: set[SidePath], ranges: HunkRanges,
    old_revision: str, new_revision: str | None, line_counts: dict[SidePath, int | None],
) -> Iterator[Diagnostic]:
    for pointer, location in locations:
        path, side, start, end = (location[field] for field in ("path", "side", "start", "end"))
        key = (side, path)
        if key not in sides:
            opposite = "new" if side == "old" else "old"
            if (opposite, path) in sides:
                yield Diagnostic("wrong-side", (*pointer, "side"), "Path appears on the other side of the diff.")
            else:
                yield Diagnostic("path-not-in-diff", (*pointer, "path"), "Path is not in the scoped diff.")
            continue
        if start > end:
            yield Diagnostic("bad-lines", pointer, "Start line must not exceed end line.")
            continue

        if key not in line_counts:
            revision = old_revision if side == "old" else new_revision
            data = read_worktree_file(repo / path) if revision is None else blob_bytes(repo, revision, path)
            line_counts[key] = text_line_count(data)
        count = line_counts[key]
        if count is None:
            yield Diagnostic("bad-lines", pointer, "Location does not refer to a supported text file.")
        elif end > count:
            yield Diagnostic("bad-lines", pointer, "End line exceeds the file length.")
        elif not any(start <= last and end >= first for first, last in ranges.get(key, ())):
            yield Diagnostic("bad-lines", pointer, "Location does not overlap a diff hunk.")


def git_issues(repo: Path, document: dict) -> Iterator[Diagnostic]:
    revision = document["revision"]
    base, head = revision["base"], revision["head"]
    foreign = False
    for field, sha in (("base", base), ("head", head)):
        if not verify_commit(repo, sha):
            foreign = True
            yield Diagnostic(
                "foreign-sha", ("revision", field), f"No commit with SHA {json.dumps(sha)} exists in this repository.",
            )
    if foreign:
        return

    current_head = git(repo, "rev-parse", "--verify", "--quiet", "HEAD").rstrip("\n")
    local = revision["state"] == "local"
    if local:
        if current_head != head:
            yield Diagnostic("stale-local", ("revision", "head"), "Repository HEAD has changed.")
            return
        if sorted(revision["uncommitted"]) != uncommitted_paths(repo):
            yield Diagnostic("stale-local", ("revision", "uncommitted"), "Uncommitted paths do not match the working tree.")
            return
    elif current_head == head and uncommitted_paths(repo):
        yield Diagnostic("local-as-committed", ("revision", "state"), "This HEAD has uncommitted changes in scope.")

    if document["sources"]["commits"]:
        commit_range = set(git(repo, "rev-list", f"{base}..{head}").splitlines())
        for i, commit in enumerate(document["sources"]["commits"]):
            if commit["sha"] not in commit_range:
                yield Diagnostic(
                    "foreign-sha", ("sources", "commits", str(i), "sha"), "Commit is not in the revision range.",
                )

    untracked = untracked_paths(repo) if local else []
    new_revision = None if local else head
    files = changed_files(repo, base, untracked, new_revision, DIFF_OPTIONS)
    totals = Totals()
    paths: set[str] = set()
    sides: set[SidePath] = set()
    untracked_names = set(untracked)
    line_counts: dict[SidePath, int | None] = {}
    for entry in files:
        if all(path.startswith(ARTIFACT_DIRS) for path in entry.paths()):
            continue
        totals.include(entry)
        paths.update(entry.paths())
        if entry.status != "D":
            sides.add(("new", entry.path))
        if not entry.status.startswith("A"):
            sides.add(("old", entry.old_path or entry.path))
        if entry.path in untracked_names:
            # changed_files already read untracked files to count their lines.
            line_counts["new", entry.path] = entry.added

    mode = choose_mode(totals)
    if mode != document["mode"]:
        yield Diagnostic("mode-mismatch", ("mode",), f"Diff requires mode {json.dumps(mode)}.")
    for pointer, change in entries(document, ("changes",)):
        for i, path in enumerate(change["paths"]):
            if path not in paths:
                yield Diagnostic("path-not-in-diff", (*pointer, "paths", str(i)), "Path is not in the scoped diff.")

    locations = location_entries(document)
    first = next(locations, None)
    if first is not None:
        ranges = patch_hunks(repo, (base,) if local else (base, head))
        for key, count in line_counts.items():
            if count:
                ranges[key].append((1, count))
        yield from location_issues(repo, chain((first,), locations), sides, ranges, base, new_revision, line_counts)


def validate(document_path: Path, directory: Path | None) -> list[Diagnostic]:
    with document_path.open("rb") as stream:
        data = stream.read(MAX_DOCUMENT_BYTES + 1)
    if len(data) > MAX_DOCUMENT_BYTES:
        return [Diagnostic("too-large", (), "Document exceeds 1048576 bytes.")]
    try:
        document = json.loads(data.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=reject_constant)
    except (ValueError, RecursionError):
        return [Diagnostic("invalid-json", (), "Document is not valid UTF-8 JSON.")]
    if not isinstance(document, dict):
        return [Diagnostic("invalid-json", (), "Document root must be a JSON object.")]
    if not strict_equal(document.get("schemaVersion"), 1):
        return [Diagnostic("unsupported-version", ("schemaVersion",), "Only integer schema version 1 is supported.")]

    schema = Schema(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))
    issues = in_document_order(list(schema.diagnose(document, schema.schema, ())), document)
    if any(issue.code == "schema" for issue in issues):
        return issues
    issues.extend(identifier_issues(document))
    issues.extend(in_document_order(list(consistency_issues(document)), document))
    issues.extend(git_issues(repo_root(directory), document))
    return issues


def main() -> int:
    parser = Parser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    validator = commands.add_parser("validate")
    validator.add_argument("--repo", type=Path)
    validator.add_argument("document", type=Path)
    args = parser.parse_args()

    try:
        issues = validate(args.document, args.repo)
    except (OSError, ValueError, RecursionError) as error:
        print(f"error: {error}")
        return 2

    for issue in issues:
        if issue.code == "unknown-field":
            issue.print_line()
    has_problems = False
    for issue in issues:
        if issue.code != "unknown-field":
            has_problems = True
            issue.print_line()
    if has_problems:
        return 1
    print("validate: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
