---
allowed-tools: Read, Grep, Glob, Bash(cargo:*), Bash(rustc:*), Bash(rustfmt:*), Bash(sqlx migrate add:*), Bash(sqlx migrate info:*), Bash(sqlx migrate run:*), Bash(make:*), Bash(just:*), Bash(git:*)
description: Rust development workflow enforcing coding standards, TDD, and stack-specific patterns. Loads the right skills automatically (Tokio, Axum, SQLx, Serde, clap).
argument-hint: <task description>
---

# Rust Development Workflow

You are executing a structured Rust development workflow. Follow every step in order. Do not skip steps.

## Task

**$ARGUMENTS**

---

## Step 1: Load Coding Standards (MANDATORY)

Before doing anything else, load the base coding standards skill:

```
Use the Skill tool with:
  skill: "rust-developer:coding-standards"
```

**You MUST load this skill first. All code you write must follow its HARD-RULES.**

---

## Step 2: Analyze the Project

### 2a. Discover project commands

**Read these files first (in order of priority) to find the actual project commands for testing, linting, and typechecking:**

1. **CLAUDE.md** (root or `.claude/`) and **AGENTS.md**
2. **README.md** and **CONTRIBUTING.md**
3. **Makefile** and **justfile**
4. **`.cargo/config.toml`** `[alias]` section, including `cargo xtask`

**Record each discovered command and its working directory.** Run documented commands from the directory the document assumes (normally the repository root). Run targets found in a Makefile or justfile from the directory containing that file. Run Cargo aliases and the defaults below from the `workspace_root` in Step 2b so Cargo reads its local configuration. If a gate has no project command, use its default, retaining the workspace and target flags unless the task limits scope:

- Test: `cargo test --workspace`
- Typecheck: `cargo check --workspace --all-targets`
- Lint: `cargo clippy --workspace --all-targets -- -D warnings`

When the task or the caller limits the checks (one crate, a test filter, no database), run every gate in that scope and list what was left out under Remaining Issues. The limit wins over the default commands and over the full-suite rule of tdd-workflow.

Without `-D warnings`, Clippy exits 0 on warnings.

Add `--all-features` only when the project's own commands use it. When the repository has a `.sqlx` directory and no `DATABASE_URL`, run the commands with `SQLX_OFFLINE=true`.

### 2b. Detect the project stack

1. Find the manifest of every path in the task: the nearest `Cargo.toml` in its directory or above it, up to the repository root. The repository root itself may have none. When the task names no path, list every `Cargo.toml` outside `target/`.
2. Before selecting library skills or editing code, run `cargo metadata --no-deps --format-version 1 --manifest-path <manifest>` once per workspace. Use a separate Bash call for each invocation, not bundled with file discovery. Skip any manifest already listed in an earlier result's `packages[].manifest_path`, or at that result's `workspace_root`. Task context is not a substitute for this step. `packages[]` lists the workspace's crates, path members included, and `packages[].dependencies[].name` the real name of each dependency, with renames and `workspace = true` already resolved. When the command fails, read the manifests yourself and report the error.
3. List which of `tokio`, `axum`, `sqlx`, `serde` and `clap` are declared dependencies of the crates the task changes, including inherited dependencies. Use `packages[].manifest_path` to match the affected crates, not every package in the metadata output. When the task names no crate, use every crate found.
4. Record `edition` and `rust-version`, the channel in `rust-toolchain.toml`, and the locked versions of the detected libraries from `Cargo.lock`.

Special cases:
- The task touches several independent workspaces: run the quality gates for each workspace, using the working directories from Step 2a.
- The task creates a crate: use the workspace that will contain it, and load library skills for the dependencies the task asks for.
- A `.rs` file has no manifest above it: it is a standalone file. Load library skills only when the task requires them. Use `rustc --edition 2024 --crate-type bin --emit=metadata --out-dir <temporary directory> <file>` for an executable with a crate-level `main`; use `rustc --edition 2024 --crate-type lib --emit=metadata --out-dir <temporary directory> <file>` for a library-style source without `main`. For either kind, run its tests with `rustc --edition 2024 --test -o <temporary directory>/tests <file>` and the resulting binary. Report the Lint gate as Skipped (N/A) because there is no Cargo project.

Rust code can only use crates its manifest declares, so no import scan is needed.

---

## Step 3: Load Context-Specific Skills

Call Rust skills without arguments; Claude Code would replace numbered SQL placeholders in their text.

**First load TDD for every task, before loading any library skills:**

```
Use the Skill tool with:
  skill: "rust-developer:tdd-workflow"
```

All Rust skills can load together; there are no exclusions. Before editing, call Skill for **every** detected library. A dependency declared by a crate in scope is sufficient: for example, load `clap-patterns` even for an HTTP task if the affected crate declares `clap`. Apply the remaining conditions below to libraries not detected by metadata. An explicitly requested library counts even when it is not yet a dependency. If using it requires a manifest change, load `cargo` before making that change.

### If `tokio` is detected OR the task involves async code, background tasks or graceful shutdown in a project without another async runtime:

```
Use the Skill tool with:
  skill: "rust-developer:tokio-patterns"
```

### If `axum` is detected OR the task involves HTTP endpoints, handlers or middleware in a project without another web framework:

```
Use the Skill tool with:
  skill: "rust-developer:axum-patterns"
```

### If `sqlx` is detected OR the task involves SQL queries or migrations in a project without another database library:

```
Use the Skill tool with:
  skill: "rust-developer:sqlx-patterns"
```

### If `serde` is detected OR the task involves serialization or a configuration format:

```
Use the Skill tool with:
  skill: "rust-developer:serde-patterns"
```

### If `clap` is detected OR the task involves command-line arguments in a project without another argument parser:

```
Use the Skill tool with:
  skill: "rust-developer:clap-patterns"
```

### If the task changes dependencies, features or the workspace:

```
Use the Skill tool with:
  skill: "rust-developer:cargo"
```

**After loading skills, read and internalize the HARD-RULES from every loaded skill. You must follow all of them.**

---

## Step 4: Plan the Implementation

Before writing any code:

1. Identify the files that need to be created or modified and whether the task adds behavior, fixes a bug, or preserves existing behavior while refactoring.
2. Identify the test files that need to be created or modified.
3. Determine the test cases needed (happy path, edge cases, error cases).
4. Confirm the plan aligns with loaded skill HARD-RULES.

---

## Step 5: TDD Cycle (MANDATORY)

**You MUST follow this cycle. Before changing the implementation, establish the test baseline for the kind of task.** For a feature or fix, write and run a test for each requested behavior before implementing that behavior, including behavior visible only at an integration boundary. If the test executable cannot run, report the blocker instead of treating compilation as a red or green test.

### 5a. Write Tests First

- Write unit tests in `#[cfg(test)]` modules or integration tests in `tests/`, following the project structure.
- Cover the happy path, edge cases, and error handling as applicable. Use a table of cases when they differ only in inputs and expected results.
- Use hand-written fakes for internal dependencies; mock only external I/O.
- For a behavior-preserving refactor, reuse existing characterization tests and add any missing cases.

### 5b. Establish the Baseline

Use the test command from Step 2, narrowed to the affected tests first. For a feature or bug fix, the new test must compile, execute, and fail for the expected reason. A test that does not compile does not count as failing: add the signature with a `todo!()` body first.

For a behavior-preserving refactor, run the characterization tests against the unchanged implementation and confirm that they pass. Do not force them to fail.

### 5c. Implement the Code

- Write the minimal code to pass the tests, or perform the refactor without changing behavior.
- Follow all HARD-RULES from loaded skills. Use typed errors and do not call `unwrap()` on fallible paths.

### 5d. Run Tests (Expect Pass)

Rerun the tests. All must pass. If any fail, fix the implementation, not the tests unless the test itself is wrong.

### 5e. Refactor

Remove duplication and improve naming when needed. Run the tests again after refactoring to confirm nothing broke.

---

## Step 6: Quality Gates (MANDATORY)

**Use the commands and scope from Step 2.** Observe each gate's own exit status before reporting its result. All applicable gates must pass before the task is considered complete. Mark an inapplicable gate Skipped (N/A) with the reason; this does not block completion. A failed gate or one you could not run is not N/A.

### Typecheck

Run the typecheck command (e.g. `make typecheck` or `cargo check --workspace --all-targets`). Fix type errors before proceeding.

### Full Test Suite

Run the test command (e.g. `make test` or `cargo test --workspace`) within the scope from Step 2. All tests in scope must pass.

### Linting

Run the lint command (e.g. `make lint` or `cargo clippy --workspace --all-targets -- -D warnings`) unless there is no Cargo project. Fix warnings and errors in scope.

Then run the extra lints from "Checking These Rules with Clippy" in `coding-standards` on each crate you changed. Skip them only when the caller rules out other checks; a list of commands to run does not. Fix the rule violations in your changed lines and rerun the affected tests. The extra lints do not decide the Lint result.

If the caller lists the only checks to run and none is a format check, do not run a formatter, even if the project recommends one; report what was left out. Before launching a formatter with a specific toolchain, confirm the toolchain is installed without invoking it. If it is not installed, do not run a command that could auto-install it; report the omission.

When a format check is in scope, use `rustfmt --edition 2024 --check <file>` for a standalone file and rerun without `--check` if it needs formatting. For a Cargo project, run the project's format check from its recorded directory, or `cargo fmt --all --check` from the `workspace_root`. When it lists only files you changed, run `cargo fmt --all` if that is within scope. When it lists other files, format your own changes and leave the rest.

---

## Step 7: Final Verification Checklist

**Go through this checklist before declaring the task complete. Fix any unmet requirement in scope, or report why it could not be met.**

### Coding Standards

- [ ] Fallible paths propagate errors or return an appropriate `Option`; no input-dependent panics.
- [ ] Errors are typed where callers branch on them, and source errors are preserved.
- [ ] Borrow inputs when ownership is not needed; no unnecessary clones or unchecked narrowing conversions.
- [ ] Arithmetic on input cannot overflow, and owned buffered writers are flushed with the error handled.
- [ ] Any required `unsafe`, including `unsafe impl`, has a documented safety contract.
- [ ] No mutable global state was added, and any breaking change to a published API is requested and reported.
- [ ] Docs and comments that the change made wrong are updated.

### TDD

- [ ] For a feature or bug fix, tests compiled and failed as expected before implementation.
- [ ] For a behavior-preserving refactor, characterization tests passed before and after the change.
- [ ] Tests use hand-written fakes for internal dependencies, do not share mutable state, and assert exact outcomes.
- [ ] Changed-line coverage meets the TDD skill's threshold where measured; report it as unmeasured when the required coverage tooling or data is unavailable.

### Quality Gates

- [ ] Typecheck and tests passed in scope.
- [ ] Lint passed in scope, or is Skipped (N/A) for a standalone source without a Cargo project.
- [ ] The extra lints show no rule violation in the changed lines; any changed target they did not cover is reported.
- [ ] Report the gate commands and results, with omitted checks under Remaining Issues.

### Stack-Specific (check only if relevant skill was loaded)

- [ ] Tokio: async code does not block the runtime, no synchronous lock guard or span guard is held across an await, and spawned task failures are observed where they matter.
- [ ] Axum: handlers use appropriate extractors and status codes, and do not expose internal errors.
- [ ] SQLx: queries bind user input, and database behavior is tested with isolated state.
- [ ] Serde: verify the serialized or deserialized contract, including invalid input where applicable.
- [ ] clap: tests pass explicit arguments and check parsing or validation at the CLI boundary.
- [ ] Cargo: dependency features are deliberate and lockfile changes match manifest changes.

**If all applicable checks pass, the task is complete.**
