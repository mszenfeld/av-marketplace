"""Export both trees and replay trusted L0 recordings against pristine snapshots."""

import hashlib
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from eval_contract import Invalid, digest, encode, fields, loads, require, sha
from eval_evidence import load_evidence, read_local

RECORDING_TIMEOUT_S = 60
MODULE_TARGET_S = 60
MODULE_DEADLINE_S = 100
BUN_INSTALL = "npm install -g bun"
OMP_PACKAGE = "@oh-my-pi/pi-coding-agent"
OMP_INSTALL = f"bun install --no-save --cwd omp/native/plan-review {OMP_PACKAGE}@latest"
WITHHELD = "withheld: local_only recording"
DRIVERS = ("l0_drivers.py", "l0_plan_review.ts")
_GAPS = {"evidence_missing": "recording_missing", "evidence_mismatch": "recording_damaged"}
_GIT_REPO_ENV = {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY"}

# Install an inherited filter before exec, independent of routes and interfaces.
# If libseccomp is unavailable, the verification step rejects private replay.
_LINUX_OFFLINE = """
import ctypes
import errno
import os
import sys

lib = ctypes.CDLL('libseccomp.so.2')
lib.seccomp_init.argtypes = [ctypes.c_uint32]
lib.seccomp_init.restype = ctypes.c_void_p
lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
lib.seccomp_load.argtypes = [ctypes.c_void_p]
ctx = lib.seccomp_init(0x7fff0000)  # SCMP_ACT_ALLOW
for name in (b'socket', b'socketcall', b'io_uring_setup'):
    nr = lib.seccomp_syscall_resolve_name(name)
    if name == b'socketcall' and nr < 0:  # no multiplexed sockets on this architecture
        continue
    if not ctx or nr < 0 or lib.seccomp_rule_add(ctx, 0x00050000 | errno.EPERM, nr, 0):
        sys.exit(125)
if lib.seccomp_load(ctx):
    sys.exit(125)
os.execv(sys.argv[1], sys.argv[1:])
"""
_OFFLINE_PROBE = """
import errno
import socket
import sys

for family, address in [(socket.AF_INET, ('127.0.0.1', 9)), (socket.AF_INET6, ('::1', 9))]:
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as sock:
            sock.connect(address)
    except OSError as error:
        if error.errno in (errno.EPERM, errno.EACCES):
            continue
    sys.exit(1)
"""


@dataclass(frozen=True)
class Tree:
    arm: str
    root: Path
    revision: str
    files: dict[str, str]
    sha256: str
    worktree: bool = False

    @property
    def id(self) -> str:
        if self.worktree:
            return f"worktree-{self.sha256[:12]}"
        return self.revision[:12]


@dataclass(frozen=True)
class Recording:
    label: str
    control: str
    variant: str
    sha256: str
    consent: str
    expected: dict
    body: bytes | None
    gap: str | None


@dataclass(frozen=True)
class Snapshot:
    root: Path
    fingerprint: dict[str, tuple[int, ...]]


@dataclass(frozen=True)
class ReplayWork:
    drivers: dict[str, bytes]
    modules: Path | None
    prefix: tuple[str, ...] = ()
    redact: bool = False
    clock: Callable[[], float] = time.monotonic
    recording_timeout_s: float | None = RECORDING_TIMEOUT_S
    remaining_s: float = MODULE_DEADLINE_S
    snapshots: dict[str, Snapshot] = field(default_factory=dict)


def _git_env() -> dict[str, str]:
    # Hooks can export repository selectors that override git -C.
    return {
        **{key: value for key, value in os.environ.items() if key not in _GIT_REPO_ENV},
        "GIT_NO_REPLACE_OBJECTS": "1",
    }


def git_result(repo: Path, *args: str, repo_config_only: bool = False) -> subprocess.CompletedProcess[bytes]:
    env = _git_env()
    if repo_config_only:
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        # A driver check and the merge must see the same repository configuration.
        for key in ("GIT_CONFIG", "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS"):
            env.pop(key, None)
    return subprocess.run(["git", "-C", repo, *args], env=env, capture_output=True, check=False)


def git_bytes(repo: Path, *args: str) -> bytes:
    result = git_result(repo, *args)
    if result.returncode:
        raise ValueError(f"Git {args[0]} failed: {os.fsdecode(result.stderr).strip()}")
    return result.stdout


def resolve_revision(repo: Path, rev: str) -> str:
    return git_bytes(repo, "rev-parse", "--verify", "--end-of-options", rev + "^{commit}").decode().strip()


def default_base(repo: Path, head: str) -> str:
    has_origin_head = not git_result(repo, "rev-parse", "--verify", "--quiet", "origin/HEAD").returncode
    result = git_result(repo, "merge-base", head, "origin/HEAD" if has_origin_head else "origin/master")
    if result.returncode:
        raise ValueError("Cannot find a merge base with origin/HEAD or origin/master; specify --base.")
    return result.stdout.decode().strip()


def revision_blobs(repo: Path, revision: str, *, gitlinks: bool = False) -> list[tuple[Path, bytes, bytes]]:
    rows = git_bytes(repo, "ls-tree", "-r", "-z", revision, "--").split(b"\0")
    require(rows.pop() == b"", "Git ls-tree", "invalid_git_tree")
    blobs = []
    for row in rows:
        meta, tab, name = row.partition(b"\t")
        fields = meta.split(b" ")
        require(tab and len(fields) == 3, "Git ls-tree", "invalid_git_tree")
        mode, kind, oid = fields
        decoded = os.fsdecode(name)
        require(not any(part.lower() in ("", ".", "..", ".git") for part in decoded.split("/")),
                decoded, "unsafe_path")
        is_link = (mode, kind) == (b"160000", b"commit")
        if is_link and not gitlinks:
            continue
        require((is_link or kind == b"blob" and mode in (b"100644", b"100755", b"120000"))
                and len(oid) in (40, 64) and not oid.translate(None, b"0123456789abcdef"),
                "Git ls-tree", "invalid_git_tree")
        blobs.append((Path(decoded), mode, oid))

    return blobs


def _chunks(stream: IO[bytes], size: int) -> Iterator[bytes]:
    while size:
        block = stream.read(min(size, 1024 * 1024))
        require(block, "Git cat-file", "invalid_git_blob_stream")
        yield block
        size -= len(block)


def _require_local_link(source: Path, target: Path, root: Path) -> None:
    require(not target.is_absolute() and (source.parent / target).resolve().is_relative_to(root),
            str(source.relative_to(root)), "unsafe_symlink")


def _stream_blobs(repo: Path, revision: str) -> Iterator[tuple[Path, bytes, IO[bytes], int]]:
    blobs = revision_blobs(repo, revision)
    if not blobs:
        return

    with subprocess.Popen(["git", "-C", repo, "cat-file", "--batch"], env=_git_env(), stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        stdin, stdout = process.stdin, process.stdout
        assert stdin is not None and stdout is not None
        try:
            for relative, mode, oid in blobs:
                stdin.write(oid + b"\n")
                stdin.flush()
                header = stdout.readline(128)
                prefix = oid + b" blob "
                length = header[len(prefix):-1]
                require(header.startswith(prefix) and header.endswith(b"\n") and length.isdigit(),
                        "Git cat-file", "invalid_git_blob_stream")
                yield relative, mode, stdout, int(length)
                require(stdout.read(1) == b"\n", "Git cat-file", "invalid_git_blob_stream")
            stdin.close()
            require(not stdout.read(1) and process.wait() == 0, "Git cat-file", "invalid_git_blob_stream")
        finally:
            if process.returncode is None:
                process.kill()


def export_revision(repo: Path, root: Path, revision: str) -> None:
    """Read Git blobs directly so export attributes cannot hide or rewrite files."""
    root.mkdir(parents=True)
    root = root.resolve()
    created = {root}
    links = []
    for relative, mode, stream, size in _stream_blobs(repo, revision):
        path = root / relative
        if path.parent not in created:
            path.parent.mkdir(parents=True, exist_ok=True)
            created.add(path.parent)
        if mode == b"120000":
            require(0 < size <= sys.maxsize, "Git symlink blob", "invalid_git_blob_stream")
            target = stream.read(size)
            require(len(target) == size and b"\0" not in target, "Git symlink blob", "invalid_git_blob_stream")
            links.append((path, os.fsdecode(target)))
        else:
            with path.open("xb") as file:
                for block in _chunks(stream, size):
                    file.write(block)
            if mode == b"100755":
                path.chmod(0o755)

    # Create all parents and write all files before installing links, even on a case-insensitive filesystem.
    for path, target in links:
        path.symlink_to(target)
    for path, target in links:
        _require_local_link(path, Path(target), root)


def export_worktree(repo: Path, root: Path) -> None:
    """Copy tracked and visible untracked paths without traversing symlinks."""
    repo = repo.resolve(strict=True)
    paths = git_bytes(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    copy = []
    checked = {Path(".")}
    for name in set(paths.split(b"\0")) - {b""}:
        relative = Path(os.fsdecode(name))
        source = repo / relative
        for parent in reversed(relative.parents):
            if parent not in checked:
                require(not (repo / parent).is_symlink(), str(relative), "symlink_ancestor")
                checked.add(parent)
        try:
            mode = source.lstat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            continue
        if stat.S_ISLNK(mode):
            _require_local_link(source, Path(os.readlink(source)), repo)
        if stat.S_ISLNK(mode) or stat.S_ISREG(mode):
            copy.append((source, root / relative))

    root.mkdir(parents=True)
    created = {root}
    for source, target in copy:
        # The prevalidated paths cannot introduce a symlink ancestor in the destination.
        if target.parent not in created:
            target.parent.mkdir(parents=True, exist_ok=True)
            created.add(target.parent)
        shutil.copy(source, target, follow_symlinks=False)


def _file_fingerprint(kind: str, content: str, executable: bool) -> str:
    return digest([kind, content, executable])


def revision_tree_sha256(repo: Path, revision: str) -> str:
    """Hash a committed tree in the L0 export format without writing a snapshot."""
    files = {}
    for path, mode, stream, size in _stream_blobs(repo, revision):
        content = hashlib.sha256()
        for block in _chunks(stream, size):
            content.update(block)
        link = mode == b"120000"
        files[path.as_posix()] = _file_fingerprint("symlink" if link else "file",
                                                  content.hexdigest(), mode != b"100644")

    return digest(files)


def _file_map(root: Path) -> dict[str, str]:
    files = {}
    for directory, subdirs, names in os.walk(root, followlinks=False):
        base = Path(directory)
        for name in (*names, *(name for name in subdirs if (base / name).is_symlink())):
            path = base / name
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                kind, content = "symlink", hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()
            else:
                require(stat.S_ISREG(mode), "tree file", "unsupported_file_type")
                kind = "file"
                with path.open("rb") as handle:
                    content = hashlib.file_digest(handle, "sha256").hexdigest()
            key = path.relative_to(root).as_posix()
            files[key] = _file_fingerprint(kind, content, bool(mode & stat.S_IXUSR))

    return files


def export_tree(repo: Path, work: Path, arm: str, revision: str, *, worktree: bool = False) -> Tree:
    root = work / arm / "tree"
    if worktree:
        export_worktree(repo, root)
    else:
        export_revision(repo, root, revision)
    files = _file_map(root)
    return Tree(arm, root, revision, files, digest(files), worktree)


def omp_modules(repo: Path) -> Path | None:
    for folder in (repo / "omp/native/plan-review/node_modules", repo / "omp/native/delivery/node_modules",
                   Path.home() / ".bun/install/global/node_modules"):
        if (folder / OMP_PACKAGE).is_dir():
            return folder.resolve()
    return None


def harness_version(modules: Path | None) -> str:
    if modules is None:
        return "omp-absent"
    metadata = loads((modules / OMP_PACKAGE / "package.json").read_bytes(), "OMP package.json")
    require(isinstance(metadata, dict) and isinstance(metadata.get("version"), str) and metadata["version"],
            "OMP package.json.version")
    return f"omp-{metadata['version']}"


def driver_env(run_dir: Path) -> dict[str, str]:
    env = {"PATH": os.environ.get("PATH", os.defpath), "LANG": os.environ.get("LANG", "C.UTF-8"),
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    for key, name in (("HOME", "home"), ("TMPDIR", "tmp"), ("XDG_CONFIG_HOME", "config"),
                      ("XDG_STATE_HOME", "state"), ("XDG_CACHE_HOME", "cache")):
        path = run_dir / name
        path.mkdir()
        env[key] = str(path)
    for role in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{role}_NAME"] = "L0 replay"
        env[f"GIT_{role}_EMAIL"] = "l0@example.invalid"
    return env


def offline_prefix() -> tuple[str, ...] | None:
    """Verify a kernel-enforced boundary using the same prefix as the drivers."""
    if sys.platform == "darwin":
        prefix = ("/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network*)")
    elif sys.platform == "linux":
        prefix = (sys.executable, "-I", "-B", "-c", _LINUX_OFFLINE)
    else:
        return None
    try:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = subprocess.run((*prefix, sys.executable, "-I", "-B", "-c", _OFFLINE_PROBE),
                                    cwd=root, env=driver_env(root), capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return prefix if result.returncode == 0 else None


def _trusted_paths(scripts: Path) -> set[Path]:
    paths = {scripts / name for name in ("av_l0.py", "av_eval.py")}
    paths.update(path for path in scripts.glob("l0_*") if path.is_file())
    paths.update(scripts.glob("eval_*.py"))
    return paths


def trusted_scripts(scripts: Path) -> dict[Path, bytes | None]:
    return {path: path.read_bytes() for path in _trusted_paths(scripts)}


def _is_observation(value: object) -> bool:
    return (isinstance(value, dict) and value.keys() == {"decision", "state", "visible"}
            and value["decision"] in ("accept", "reject") and isinstance(value["state"], dict)
            and isinstance(value["visible"], dict))


def _load_recording(entry: dict, directory: Path, trusted: dict[Path, bytes | None]) -> tuple[bytes | None, str | None]:
    ref = {"root": "recordings", "path": entry["path"], "sha256": entry["sha256"]}
    roots = {"recordings": directory}
    path = directory / entry["path"]
    try:
        body = load_evidence(ref, roots)
    except Invalid as error:
        code = error.issue["code"]
        if code not in _GAPS:
            raise
        if code == "evidence_missing":
            trusted[path] = None
        else:
            trusted[path] = read_local(ref, roots)
        return None, _GAPS[code]

    trusted[path] = body
    try:
        recording = loads(body, "recording")
    except Invalid:
        return None, "recording_damaged"
    if not isinstance(recording, dict) or recording.get("kind") != "l0_recording":
        return None, "recording_damaged"
    if type(recording.get("schema_version")) is not int or recording["schema_version"] != 1:
        return None, "recording_version"
    if any(recording.get(key) != entry[key] for key in ("control", "variant", "edition")):
        return None, "recording_mismatch"
    return body, None


def load_index(
    directory: Path, trusted: dict[Path, bytes | None], known: set[str] | None = None,
) -> tuple[list[dict], list[Recording], str]:
    path = directory / "index.json"
    body = path.read_bytes()
    trusted[path] = body
    index = loads(body, "L0 index")
    fields(index, "L0 index", "kind schema_version controls recordings")
    require(index["kind"] == "l0_index" and type(index["schema_version"]) is int and index["schema_version"] == 1,
            "L0 index kind/schema_version")
    controls = index["controls"]
    require(isinstance(controls, list) and (bool(controls) if known is None else not controls), "L0 index controls")
    if known is None:
        known = set()
        for row in controls:
            fields(row, "L0 control", "id module driver decide entrypoint source criterion does_not_prove known_gaps")
            cid = row["id"]
            require(isinstance(cid, str) and cid and Path(cid).name == cid and cid not in known, "L0 control id")
            known.add(cid)
    require(isinstance(index["recordings"], list), "L0 index recordings")
    recordings = []
    for number, entry in enumerate(index["recordings"], 1):
        fields(entry, "L0 recording entry", "control variant edition path sha256 consent expected")
        require(isinstance(entry["control"], str) and entry["control"] in known, "L0 recording control")
        require(entry["variant"] in ("error", "control") and entry["edition"] == "omp", "L0 recording variant/edition")
        require(entry["consent"] in ("public", "local_only"), "L0 recording consent")
        require(isinstance(entry["path"], str) and entry["path"], "L0 recording path")
        require(_is_observation(entry["expected"]), "L0 recording expected")
        sha(entry["sha256"], "L0 recording sha256")
        data, gap = _load_recording(entry, directory, trusted)
        label = f"local-only-{number}" if entry["consent"] == "local_only" else entry["path"]
        recordings.append(Recording(label, entry["control"], entry["variant"], entry["sha256"],
                                    entry["consent"], entry["expected"], data, gap))
    return controls, recordings, hashlib.sha256(body).hexdigest()


def verify_trusted(scripts: Path, trusted: dict[Path, bytes | None], modules: Snapshot | None = None) -> None:
    """Refuse to report if a trusted replay input changed during execution."""
    require(_trusted_paths(scripts) <= trusted.keys(), "trusted replay scripts", "trusted_files_changed")
    for path, before in trusted.items():
        try:
            after = path.read_bytes()
        except OSError:
            after = None
        require(before == after, "trusted replay files", "trusted_files_changed")
    if modules is not None:
        try:
            unchanged = _fingerprint(modules.root) == modules.fingerprint
        except OSError:
            unchanged = False
        require(unchanged, "trusted OMP installation", "trusted_files_changed")


def _subtree(files: dict[str, str], directory: str) -> dict[str, str]:
    prefix = directory + "/"
    return {path[len(prefix):]: sha256 for path, sha256 in files.items() if path.startswith(prefix)}


def _restore(path: Path, body: bytes) -> None:
    # Replace the directory entry rather than writing through a link left by a replay.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        handle.write(body)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _invoke(
    command: tuple[str, ...], run_dir: Path, env: dict[str, str], timeout: float | None,
) -> tuple[int, bytes, bytes]:
    with subprocess.Popen(command, cwd=run_dir, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=True) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
            return process.returncode, stdout, stderr
        finally:
            # QA and the other drivers can spawn subprocesses; stop the whole group.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def _fingerprint(root: Path) -> dict[str, tuple[int, ...]]:
    entries = {}
    directories = []

    def record(path: str, info: os.stat_result) -> None:
        entries[path] = (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        if stat.S_ISDIR(info.st_mode):
            directories.append(path)

    record(os.fspath(root), root.lstat())
    while directories:
        with os.scandir(directories.pop()) as children:
            for child in children:
                record(child.path, child.stat(follow_symlinks=False))

    return entries


def snapshot_modules(modules: Path | None) -> Snapshot | None:
    return Snapshot(modules, _fingerprint(modules)) if modules is not None else None


def _snapshot(tree: Tree, work: ReplayWork) -> Path:
    cached = work.snapshots.get(tree.arm)
    if cached is not None:
        # Only reuse a checkout with the same filesystem identity. ctime also
        # detects edits when candidate code restores the file's mtime or mode.
        container = cached.root.parent
        try:
            if not container.is_symlink() and _fingerprint(cached.root) == cached.fingerprint:
                return cached.root
        except (FileNotFoundError, NotADirectoryError):
            pass
        if container.is_symlink() or container.is_file():
            container.unlink()
        elif container.is_dir():
            shutil.rmtree(container)

    container = Path(tempfile.mkdtemp(prefix="snapshot-", dir=tree.root.parent))
    snapshot = container / "tree"
    shutil.copytree(tree.root, snapshot, symlinks=True)
    require(_file_map(snapshot) == tree.files, "frozen source tree", "tree_changed")
    work.snapshots[tree.arm] = Snapshot(snapshot, _fingerprint(snapshot))
    return snapshot


def _play(
    tree: Tree, control: dict, recording: Recording, work: ReplayWork, deadline: float,
) -> tuple[dict | None, str | None, str | None]:
    arm = tree.root.parent
    is_bun = control["driver"] == "plan-review"
    snapshot = _snapshot(tree, work)
    with tempfile.TemporaryDirectory(prefix="run-", dir=arm) as temp:
        run_dir = Path(temp)
        env = driver_env(run_dir)
        entrypoint = str(snapshot / control["entrypoint"])
        require((snapshot / control["entrypoint"]).resolve().is_relative_to(snapshot), "control entrypoint", "unsafe_path")
        file = run_dir / "recording.json"
        require(recording.body is not None, "playable recording")
        file.write_bytes(recording.body)
        for name in DRIVERS:
            _restore(arm / name, work.drivers[name])
        if work.modules is not None:
            link = arm / "node_modules"
            if not link.is_symlink() or link.resolve() != work.modules:
                link.unlink(missing_ok=True)
                link.symlink_to(work.modules, target_is_directory=True)
        if is_bun:
            _restore(arm / "tsconfig.json", b"{}\n")
            bun = shutil.which("bun")
            if bun is None:
                return None, f"Install Bun for Plan Review replay: {BUN_INSTALL}", "tool_missing"
            command = (bun, "--no-install", str(arm / DRIVERS[1]), entrypoint, str(file))
        else:
            command = (sys.executable, "-I", "-B", str(arm / DRIVERS[0]), control["driver"], entrypoint, str(file))
            if control["decide"] is not None:
                command += (control["decide"],)
        remaining = deadline - work.clock()
        if remaining <= 0:
            return None, None, "timeout"
        timeout = None if work.recording_timeout_s is None else min(work.recording_timeout_s, remaining)
        try:
            code, stdout, stderr = _invoke(work.prefix + command, run_dir, env, timeout)
        except subprocess.TimeoutExpired as error:
            tail = (error.stderr or b"").decode("utf-8", errors="replace")[-500:]
            return None, tail or None, "timeout"
        except OSError as error:
            return None, str(error), "environment"

    if code:
        gap = {3: "environment", 4: "recording_damaged"}.get(code)
        return None, stderr.decode("utf-8", errors="replace")[-500:] or f"Driver exited with status {code}.", gap
    try:
        observed = loads(stdout, "driver observation")
        if _is_observation(observed):
            return observed, None, None
    except Invalid:
        pass
    return None, "Driver did not emit a valid observation.", None


def replay(tree: Tree, control: dict, recordings: list[Recording], work: ReplayWork) -> dict:
    """Replay one control and classify code failures separately from missing evidence."""
    deadline = work.clock() + work.remaining_s
    observations, gaps = [], []

    def gap(code: str, detail: str) -> None:
        gaps.append({"code": code, "detail": detail})

    entrypoint = tree.root / control["entrypoint"]
    if not entrypoint.is_dir():
        return {"status": "fail", "observations": observations, "gaps": gaps,
                "error": f"Entrypoint not found: {control['entrypoint']}"}
    if work.remaining_s <= 0:
        gap("timeout", f"{control['module']} exhausted its replay deadline.")
        return {"status": "gap", "observations": observations, "gaps": gaps}

    require(entrypoint.resolve().is_relative_to(tree.root), "control entrypoint", "unsafe_path")
    source = control["source"]
    if source is not None and (not (tree.root / source).is_dir()
                               or _subtree(tree.files, source) != _subtree(tree.files, control["entrypoint"])):
        gap("edition_out_of_date", "Source and OMP edition differ. Run python3 scripts/build_omp_edition.py.")
    if control["driver"] == "plan-review":
        if shutil.which("bun") is None:
            gap("tool_missing", f"Install Bun for Plan Review replay: {BUN_INSTALL}")
        if work.modules is None:
            gap("omp_missing", f"Install the OMP package: {OMP_INSTALL}")
    blocked = any(row["code"] in ("tool_missing", "omp_missing") for row in gaps)
    if {row.variant for row in recordings} != {"error", "control"}:
        gap("pair_incomplete", "An error and a control recording are required.")
    for recording in recordings:
        if recording.gap:
            gap(recording.gap, recording.label)
            continue
        if blocked:
            continue
        if work.clock() >= deadline:
            gap("timeout", f"{recording.label}: {control['module']} exhausted its replay deadline.")
            continue
        observed, error, code = _play(tree, control, recording, work, deadline)
        withheld = work.redact or recording.consent == "local_only"
        if code:
            detail = f"{recording.label}: {WITHHELD if withheld else error or code}"
            gap(code, detail)
            continue
        match = observed is not None and encode(observed) == encode(recording.expected)
        observations.append({
            "recording": recording.label, "variant": recording.variant,
            "expected": None if withheld else recording.expected,
            "observed": None if withheld else observed,
            "error": WITHHELD if withheld and error is not None else error, "match": match,
        })

    status = "fail" if any(not row["match"] for row in observations) else "gap" if gaps else "pass"
    return {"status": status, "observations": observations, "gaps": gaps}
