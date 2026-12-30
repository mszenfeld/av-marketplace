---
name: "rust-developer:tdd-workflow"
description: Enforces test-driven development in Rust with tests before code, fakes over mocks and 80%+ coverage of changed code. Activates when writing new features, fixing bugs, or refactoring Rust code.
allowed-tools: Read, Grep, Glob, Bash(cargo:*), Bash(make:*), Bash(just:*)
---

# Rust TDD Workflow

<HARD-RULES>
These rules are NON-NEGOTIABLE. Violating any of them is a bug.

- For features and bug fixes, ALWAYS write the test before the implementation and watch it fail for the expected reason
- For behavior-preserving refactors, ALWAYS establish a passing baseline with tests that characterize the current behavior before changing the implementation
- A test that does not compile is not a failing test — add the signature it needs with a `todo!()` body, so that the test compiles and fails when it runs, then replace the body
- ALWAYS use hand-written fakes (in-memory implementations of a trait) for internal dependencies — NEVER `mockall` or another mocking crate for them
- ONLY mock external I/O: third-party APIs and network services (for example with a local HTTP stub)
- NEVER add a trait only to make a fake possible when a pure function or a real in-memory resource can be tested directly
- NEVER sleep or read the wall clock in a test — pause Tokio time or pass the clock in
- NEVER share state between tests — they run in parallel threads of one process: use a temporary directory per test, port 0 instead of a fixed port, and no `std::env::set_var`
- ALWAYS assert the exact value or error variant (`assert_eq!`, `assert!(matches!(result, Err(OrderError::NotFound(_))))`) — `is_ok()` or `is_err()` alone is not enough
- NEVER make a test pass with `#[ignore]`, a retry, a longer timeout or a weaker assertion
- ALWAYS run the full suite before finishing. When the task or the caller limits the scope (one crate, no database), run that scope instead and report what was left out
- `cargo nextest` and `cargo test --all-targets` skip doctests: run `cargo test --doc` as well when the project uses either and a selected package has a library target with `"doctest": true` in `cargo metadata`. Otherwise report doctests as not applicable: the command fails for a package without a library that supports them
- ALWAYS follow the project's test tools (`rstest`, `nextest`, `insta`, `proptest`) and NEVER add a new test dependency when the standard harness is enough
- ALWAYS cover at least 80% of the changed code
</HARD-RULES>

## When to Activate

Use this workflow for new behavior, regression fixes and behavior-preserving refactors. Use the project's test commands, features and fixtures. Start with the narrowest test that observes the behavior the caller depends on.

## Where Tests Go

| Location | Use |
|----------|-----|
| `#[cfg(test)] mod tests` beside the code | Unit tests for local logic and private items |
| `tests/` | Integration tests that exercise the public API from a caller's perspective |
| `tests/common/mod.rs` | Setup or fixtures shared by integration test files |
| Doctests in `///` or `//!` docs | Public API examples that should keep compiling and running |

Put testable application logic in `lib.rs` or its modules and keep `main.rs` for startup and wiring. Integration tests can then exercise that logic through the library API.

## The Cycle

1. **Red (feature or bug fix):** Write a test for a new outcome or a concrete regression. Run `cargo test -p <crate> <filter>` and verify it executed and failed for the expected reason, not because of broken setup. A temporary `todo!()` is only for a missing signature; remove it in the green step.
2. **Green:** Implement the behavior, rerun the same test and keep the assertion unchanged.
3. **Refactor:** With the test passing, clarify the implementation and run it again. For a behavior-preserving task, start here: run existing characterization tests or add ones for behavior not yet covered, and establish that they pass against unchanged production code. Keep the same tests green after the refactor.
4. **Before finishing:** Run the configured suite. In a workspace without another command, use `cargo test --workspace`, or the task's narrower scope. If the runner skips doctests, run `cargo test --doc` with the same features for the selected packages whose library supports doctests (for example `cargo test --workspace --doc`). A package with only a binary or a `cdylib` has none.

## Unit Test with a Fake

Keep the fake behind the same repository interface as the real implementation. Each test owns a fresh fake, and the assertions concern the lookup API rather than how it calls the repository.

```rust
use thiserror::Error;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Order {
    id: u64,
    total_cents: u64,
}

pub trait OrderRepository {
    fn find(&self, id: u64) -> Option<Order>;
}

#[derive(Debug, Error, PartialEq, Eq)]
pub enum OrderError {
    #[error("order {0} not found")]
    NotFound(u64),
}

pub fn find_order(repo: &impl OrderRepository, id: u64) -> Result<Order, OrderError> {
    repo.find(id).ok_or(OrderError::NotFound(id))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{collections::HashMap, sync::Mutex};

    #[derive(Default)]
    struct FakeOrders(Mutex<HashMap<u64, Order>>);

    impl FakeOrders {
        fn insert(&self, order: Order) {
            self.0
                .lock()
                .expect("test orders lock poisoned")
                .insert(order.id, order);
        }
    }

    impl OrderRepository for FakeOrders {
        fn find(&self, id: u64) -> Option<Order> {
            self.0
                .lock()
                .expect("test orders lock poisoned")
                .get(&id)
                .copied()
        }
    }

    #[test]
    fn finds_saved_order() {
        let repo = FakeOrders::default();
        let order = Order {
            id: 17,
            total_cents: 2_500,
        };
        repo.insert(order);
        assert_eq!(find_order(&repo, 17), Ok(order));
    }

    #[test]
    fn reports_missing_order() {
        let repo = FakeOrders::default();
        repo.insert(Order {
            id: 17,
            total_cents: 2_500,
        });
        assert_eq!(find_order(&repo, 18), Err(OrderError::NotFound(18)));
    }
}
```

## Table Tests

Use a loop when cases differ only in inputs and expected results. Include the case name in the assertion so a failure identifies the input. Use `rstest` for named cases and fixtures when the project already uses it.

```rust,ignore
for (name, input, expected) in [
    ("ordinary port", "8080", Some(8080)),
    ("out of range", "65536", None),
    ("non-numeric", "http", None),
] {
    assert_eq!(parse_port(input), expected, "{name}");
}
```

## Async Tests

Tokio tests using `start_paused = true` need its `test-util` feature as well as `macros`, a runtime and the features used by the code. A paused clock can advance to the next timer without a real sleep. Use a channel or another explicit signal to synchronize tasks rather than guessing how long they take.

```rust
use std::time::Duration;
use thiserror::Error;
use tokio::{
    sync::oneshot,
    time::{error::Elapsed, timeout},
};

#[derive(Debug, Error)]
pub enum ReceiveError {
    #[error("order sender closed")]
    Closed(#[from] oneshot::error::RecvError),
    #[error("order did not arrive before the deadline")]
    Timeout(#[from] Elapsed),
}

pub async fn receive_order(
    receiver: oneshot::Receiver<u64>,
    deadline: Duration,
) -> Result<u64, ReceiveError> {
    Ok(timeout(deadline, receiver).await??)
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::time::Instant;

    #[tokio::test(start_paused = true)]
    async fn times_out_without_waiting() {
        // Keep the sender open so this exercises the deadline, not channel closure.
        let (_sender, receiver) = oneshot::channel();
        let deadline = Duration::from_secs(30);
        let start = Instant::now();
        let result = timeout(Duration::from_secs(60), receive_order(receiver, deadline))
            .await
            .expect("lookup must complete before the test's outer deadline");

        assert!(matches!(result, Err(ReceiveError::Timeout(_))));
        assert_eq!(start.elapsed(), deadline);
    }
}
```

## HTTP, Database and CLI Tests

- `axum-patterns`: call the router directly for handler tests; bind to port `0` when the transport itself matters.
- `sqlx-patterns`: test queries against a real, isolated database using the project's setup.
- `clap-patterns`: test parsing with explicit arguments; test the executable when exit status or output is the contract.

## Coverage

Use the project's changed-line coverage tool if configured. Otherwise, when `cargo-llvm-cov` and its required tooling are already available, run `cargo llvm-cov --workspace` for a summary and export line counts for comparison:

```bash
cargo llvm-cov --workspace --lcov --output-path "$coverage_report"
```

Use a temporary report path and the same approved packages and feature selections as the tests; replace `--workspace` when the task limits packages. The workspace summary is not evidence that the changed code meets the threshold.

1. Use the task's stated comparison base or the revision before the task started. For a whole PR with no stated base, use its merge base with the target branch. Record the base and isolate the task's changes from unrelated edits already present at the start.
2. Take post-change line numbers from the added side of a zero-context diff against that base (for example, `git diff --unified=0 "$base" --` for tracked files in the working tree). Include new untracked source files as additions against an empty file. Do not count deleted lines, test code, comments or declarations with no executable code.
3. Match changed executable lines to LCOV `SF:` paths and `DA:<line>,<hits>` records, normalizing paths relative to the repository. Count each changed executable line once and count it as covered if any run in the required test matrix recorded hits greater than zero. Verify that every changed file with executable code was instrumented in a configuration that compiles it. A missing file or missing executable line is not evidence of coverage; resolve the gap before claiming a pass.
4. Report covered changed lines divided by all changed executable lines, multiplied by 100. Require at least 80%. Report the counts, base and scope. If there are no changed executable lines, the threshold is not applicable.

If the tools or required coverage data are unavailable, do not install anything. Report changed-line coverage as unmeasured and say what was missing.

## Common Mistakes

| Avoid | Instead |
|-------|---------|
| Adding a feature test after its implementation | Observe it fail on the intended behavior first |
| Forcing a refactor test to fail | Establish a passing characterization baseline |
| Using `is_err()` for multiple possible failures | Assert the exact variant and relevant payload |
| Sleeping to give a worker time to start | Synchronize with a channel and use paused time for deadlines |
| Reusing a global fixture or mutating process environment | Build independent fixtures and pass configuration in |
| Citing a workspace percentage for a changed-line gate | Match instrumented line counts to the task diff |
