# Rust Developer Plugin

Rust development workflow with a `/develop` command, coding standards, TDD, and stack-specific patterns for backend services and command-line tools.

**Version:** 1.0.0

## Commands

### `/develop <task description>`

Runs the Rust development workflow and loads skills for the crates and libraries your task uses. In Oh My Pi, use `/rust-developer:develop`.

```
/develop Add an Axum readiness endpoint that checks the database
/develop Fix a Tokio worker that hangs during shutdown
/develop Add a SQLx migration for order references
/develop Refactor the Serde config parser without changing its behavior
/develop Add a --count option to the greet CLI with clap
```

## Agents

### Developer (`rust-developer:developer`)

Implements features, fixes bugs, and refactors Rust code. Use this agent when delegating a Rust task.

1. Detects whether the task is a fix, implementation, or refactor.
2. Loads coding standards and TDD, finds the Cargo manifests, and discovers project commands.
3. Loads skills for the dependencies in scope.
4. Uses a failing test for new behavior or a fix, or a passing baseline for a behavior-preserving refactor.
5. Runs the applicable typecheck, test, and lint gates.
6. Reports the results and leaves changes uncommitted.

## Skills (Auto-Loaded Conditionally)

| Skill | When loaded | Purpose |
|-------|-------------|---------|
| `coding-standards` | Always | Ownership, typed errors, checked arithmetic, documented unsafe code, and API compatibility |
| `tdd-workflow` | Always | Tests first, hand-written fakes, and changed-line coverage |
| `cargo` | Dependencies, features, or workspace changes | Manifests, lockfiles, and workspace configuration |
| `tokio-patterns` | `tokio` dependency or Tokio task | Async code, worker tasks, and graceful shutdown |
| `axum-patterns` | `axum` dependency or Axum task | Handlers, extractors, middleware, and HTTP errors |
| `sqlx-patterns` | `sqlx` dependency or SQLx task | Typed queries, transactions, migrations, and offline checks |
| `serde-patterns` | `serde` dependency or serialization task | Data formats, configuration, and validation |
| `clap-patterns` | `clap` dependency or clap task | Argument parsing, validation, and CLI tests |

In a workspace, library skills load for the crates the task changes, not for every crate. When the task names no crate, they load for the dependencies of every crate found.
The library skills are checked against Tokio 1.55, Axum 0.8, SQLx 0.9, Serde 1.0 and clap 4.6; for other versions the agent follows the version in Cargo.lock.

## Workflow

1. Load coding standards.
2. Find the relevant manifests and the project's commands.
3. Load TDD and the skills relevant to the task.
4. Plan the files to edit and the behavior to test.
5. Establish the test baseline, implement the change, and rerun the tests.
6. Run the quality gates in the caller's scope.
7. Check the results and report any checks left out.

## Quality Gates

| Gate | Default command | Purpose |
|------|-----------------|---------|
| Typecheck | `cargo check --workspace --all-targets` | Check workspace targets |
| Tests | `cargo test --workspace` | Run workspace tests |
| Lint | `cargo clippy --workspace --all-targets -- -D warnings` | Run Clippy and treat warnings as errors |

Clippy's default lints do not cover most of the coding standards, so after the lint gate the workflow also runs a set of stricter Clippy lints on the crates it changed. It fixes the violations in its own lines, leaves existing code alone, and does not change the project's lint configuration. It skips these lints only when you rule out other checks, and says so in the report.

Project commands override these defaults. In the absence of a formatter command, the workflow uses `cargo fmt --all --check` when the caller's scope allows it. A standalone Rust file without a `Cargo.toml` is checked and tested with `rustc`; the Cargo lint gate is not applicable.

## Tech Stack

- Rust, Cargo, Clippy, and rustfmt
- Tokio for async services and background work
- Axum for HTTP services
- SQLx for database access and migrations
- Serde for serialization and configuration
- clap for command-line argument parsing
