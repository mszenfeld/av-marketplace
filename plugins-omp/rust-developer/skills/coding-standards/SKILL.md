---
name: "rust-developer:coding-standards"
description: Enforces Rust coding rules for ownership, typed errors, API design, naming, unsafe code and Clippy in AppVerk projects. Activates when writing or reviewing Rust code.
allowed-tools: Read, Grep, Glob, Bash(cargo:*), Bash(rustfmt:*), Bash(make:*), Bash(just:*)
---

# Rust Coding Standards

<HARD-RULES>
These rules are NON-NEGOTIABLE. Violating any of them is a bug.

- NEVER use `unwrap()`, `expect()`, `panic!`, `todo!`, `unimplemented!` or indexing that can go out of bounds (`items[i]`, `&text[a..b]`) where input, I/O, configuration or another service can cause the failure — return a `Result` or an `Option`
- Use `expect("...")` only when a failure would be a bug in this code, and state the invariant in the message. Tests may use `unwrap()` and `expect()`
- NEVER drop an error silently — no `let _ = fallible();`, `.ok()` or `unwrap_or_default()` on a `Result` without a comment that says why ignoring it is safe
- ALWAYS finish a buffered writer you own with `flush()` (`flush().await`) and propagate its error before reporting success — dropping it loses the data or hides the failure
- ALWAYS give a library crate, and any module whose callers branch on the failure, a typed error enum (`thiserror`, or the error crate the project already uses); `anyhow` and `eyre` belong in binaries and top-level glue
- ALWAYS keep the source error (`#[from]`, `#[source]`, `.context(...)`) — NEVER flatten it into a `String`
- NEVER write `unsafe` unless the task needs it; every `unsafe` block and `unsafe impl` has a `// SAFETY:` comment, and every `unsafe fn` and `unsafe trait` a `# Safety` doc section
- NEVER add `unsafe impl Send` or `unsafe impl Sync` to satisfy a compiler bound — make the type thread-safe through ownership or synchronization
- NEVER silence a lint to get a green check — fix the cause. For a false positive put `#[expect(clippy::lint_name, reason = "...")]` on the smallest item (`#[allow]` with a comment when `rust-version` is below 1.81), never `#![allow(...)]` on the crate
- NEVER add a `.clone()` only to quiet the borrow checker — borrow, move or restructure first; cloning an `Arc` or a channel sender is fine
- ALWAYS take borrowed parameters in their general form: `&str`, `&[T]`, `&Path`, not `&String`, `&Vec<T>`, `&PathBuf`
- NEVER use `as` for a numeric conversion that can truncate, wrap or lose the sign — use `From` or `TryFrom`
- NEVER let integer arithmetic on input overflow, underflow or divide by zero — establish the bounds first or use `checked_*` and handle `None`; `saturating_*` and `wrapping_*` only when that result is the intended one
- ALWAYS match the enums you own exhaustively — no `_ =>` arm that would hide a new variant
- NEVER change `edition`, `rust-version` or the toolchain channel unless the task asks for it, and NEVER use a language or std feature newer than the crate's `rust-version`
- NEVER log secrets or derive `Debug` on a type that holds one
- NEVER add mutable global state (`static mut`, or a `static` lock or atomic that carries data between functions) — pass dependencies and configuration in
- NEVER make a breaking change to a published API, feature names included, unless the task asks for it
- ALWAYS run the project's check, test and lint commands after a code change
</HARD-RULES>

## Project Setup

Follow the project's documented standards and commands first. Use this skill where they are silent.

- Read `[package]` in the member's `Cargo.toml` for `edition` and `rust-version`. Follow `*.workspace = true` back to `[workspace.package]` in the root manifest. A newer compiler on your machine does not raise the minimum supported Rust version (MSRV).
- Read `rust-toolchain.toml` (or `rust-toolchain`) for the pinned channel, components and targets. Check the CI matrix if it also tests an older toolchain.
- Read the member's `[lints]` and the root's `[workspace.lints]` when the member inherits them with `workspace = true`. Use the project's Clippy command and feature set.
- Follow `rustfmt.toml` (or `.rustfmt.toml`). Run `cargo fmt --all` only if `cargo fmt --all --check` reports no files outside the change. Otherwise format only the changed sources with the project's configuration and edition, without following child modules into untouched files.

## Checking These Rules with Clippy

Clippy's default lints do not report most of the rules above, so a passing lint gate does not show that the code follows them. After the lint gate, run the extra lints on each crate you changed:

```bash
cargo clippy -p <crate> --no-deps -- -W clippy::unwrap_used -W clippy::expect_used -W clippy::panic -W clippy::todo -W clippy::unimplemented -W clippy::indexing_slicing -W clippy::string_slice -W clippy::arithmetic_side_effects -W clippy::cast_possible_truncation -W clippy::cast_possible_wrap -W clippy::cast_sign_loss -W clippy::let_underscore_must_use -W clippy::unused_result_ok -W clippy::wildcard_enum_match_arm -W clippy::undocumented_unsafe_blocks
```

- The command covers the library and the binaries. Add the feature flags of the project's own lint command, and run it again with `--examples` or `--benches` when you changed such a target. Leave out test targets: they may use `unwrap()` and `expect()`. Report a changed target you did not check.
- This is a list to read, not a gate. Look only at the lines you changed. Fix each violation of a rule. Keep code the rules allow, such as an `expect` that states its invariant or arithmetic on values bounded a few lines above, and do not add an `#[expect]` for a lint the project does not enable.
- Do not add these lints to the project's `[lints]` unless the task asks for it.
- Skip this check only when the caller rules out other checks, for example "run only `cargo test`" or "the checks are limited to". A caller who names the commands to run has not ruled it out. When you skip it, compare your diff with the rules yourself and report that the extra lints were left out.

## Design

- Keep decisions in functions without I/O: read the inputs, compute the result, then write it. Such functions need no fake in a test.
- Pass dependencies, configuration and the clock in as parameters or fields, so that a signature shows what the code uses. An immutable `static` or `LazyLock`, such as a compiled regex, is fine.
- Keep functions small and single-purpose. Do not add a wrapper that only delegates to one method.

## Ownership and Borrowing

- Borrow when a function only inspects an input. Take ownership when the function stores or consumes the value; take `&mut T` when it edits a value in place.
- Return an owned value when you construct it or when the caller must keep it independently of the input. Return a borrow for a view into an existing value.
- Shorten a borrow's scope or move the value into its final owner before adding a clone. Use `Cow` only when measurement shows that avoiding copies on a common path is worthwhile.
- Use `Arc` for shared ownership across tasks when no single task owns the data. A cloned `Arc` shares the value; if you need mutation, choose synchronization separately and keep the critical section short.

## Error Handling

| Situation | Use |
|-----------|-----|
| Absence is an ordinary outcome and needs no explanation | `Option<T>` |
| Library or caller needs to handle specific failures | `Result<T, DomainError>` with the project's typed error convention |
| Executable entry point or top-level glue reports and exits | `anyhow::Result<T>` or the project's equivalent, with operation context |

Use `?` for propagation and `map_err` at boundaries where the error needs a more specific variant. With `thiserror`, `#[from]` also records the source. Use `#[source]` when mapping to a variant yourself.

```rust
use std::{fs, io, num::ParseIntError, path::Path};
use thiserror::Error;

#[derive(Debug, Error)]
pub enum RetryLimitError {
    #[error("could not read retry limit")]
    Read(#[from] io::Error),
    #[error("retry limit must be a nonnegative 16-bit integer")]
    InvalidLimit(#[source] ParseIntError),
}

/// Loads the retry limit from a text file.
///
/// # Errors
/// Returns an error if the file cannot be read as UTF-8 or the limit is invalid.
pub fn load_retry_limit(path: &Path) -> Result<u16, RetryLimitError> {
    let input = fs::read_to_string(path)?;
    input.trim().parse().map_err(RetryLimitError::InvalidLimit)
}
```

In a binary, add context at the point where you know which operation failed. Preserve the underlying error without including raw input in the message.

```rust
use anyhow::{Context, Result};
use std::{
    fs,
    io::{self, Write},
    num::NonZeroU16,
};

fn main() -> Result<()> {
    let input = fs::read_to_string("workers.conf").context("reading worker count")?;
    let count: NonZeroU16 = input.trim().parse().context("parsing worker count")?;
    writeln!(io::stdout(), "{count}").context("writing worker count")
}
```

## Types

- Wrap domain values in newtypes with private fields. Validate at construction so later code can rely on the invariant. For a configured fixed endpoint, a port must not be zero because zero requests an ephemeral port.

```rust
use std::num::NonZeroU16;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FixedPort(NonZeroU16);

impl FixedPort {
    /// Returns `None` for zero, which does not identify a fixed port.
    pub fn new(number: u16) -> Option<Self> {
        NonZeroU16::new(number).map(Self)
    }

    #[must_use]
    pub fn number(self) -> u16 {
        self.0.get()
    }
}
```

- Derive `Debug` on every public type. When the type holds a secret, write `Debug` by hand and redact the value. Add `Clone`, `PartialEq`, `Eq`, `Hash` and `Default` where they make sense for the value: another crate cannot add them later. Derive `Copy` only on small plain values, because removing it breaks callers.
- Implement `Display` for types that people read, `From` (not `Into`) for conversions that cannot fail, and `TryFrom` or `FromStr` for those that can.
- Replace booleans or optional fields that encode one mutually exclusive state with an enum. Put data on the variant to which it belongs, such as a failure reason on `Failed`. Keep independent facts independent.
- Use `#[must_use]` when ignoring the result is probably a mistake, for example on a method that returns a modified value without mutating its input.
- Reserve `#[non_exhaustive]` for public library API when clients must tolerate future variants or fields. Inside the crate, still match your own enums exhaustively.

## Traits and Generics

- Use `impl Trait` (or a named type parameter) when the concrete type is known at compile time. Use a named parameter when several arguments must share the same type. A function returning `impl Trait` still returns one concrete type.
- Use `dyn Trait` when the concrete implementation is selected at runtime or a collection must hold different implementations. Borrow `&dyn Trait` if you do not need to own the value.
- An `async fn` in a trait is not callable through `dyn Trait`. For dynamic dispatch, use `async-trait` if the project already uses it, or return a boxed future explicitly. Tie the future's lifetime to the borrow when it uses `self`.

```rust,ignore
fn is_ready(&self) -> Pin<Box<dyn Future<Output = bool> + Send + '_>>;
```

## Modules and Visibility

Start private. Use `pub(crate)` for cross-module crate internals; use `pub` for the supported API. Re-export intentionally at that boundary rather than exposing every internal module. Import specific names, not `*`, except when importing a prelude or bringing the parent module into a test. Keep the project's `foo.rs` or `foo/mod.rs` layout.

## Public API Compatibility

Code in other repositories depends on the public API of a published library. These changes break it:

- Removing or renaming a public item, changing its signature incompatibly, or tightening a trait bound that callers must meet. Loosening such a bound is usually compatible.
- Adding a variant to a public enum, or a public field to a struct whose fields are all public, without `#[non_exhaustive]`.
- Adding a required method to a public trait that others can implement.
- Removing a Cargo feature, or behavior an existing one provides. Adding to a feature is compatible only when existing behavior and the supported feature combinations keep working.
- Moving to an incompatible version of a dependency whose types appear in public signatures. Keep such types out of the API where you can.

Prefer adding a new item and marking the old one `#[deprecated]`. When the task does require a breaking change, name it in the report. Run `cargo semver-checks` only when the project uses it.

## Naming

Use `snake_case` for modules, fields and functions, `UpperCamelCase` for types, traits and enum variants, and `SCREAMING_SNAKE_CASE` for constants and statics. Name getters after what they return (`name()`, not `get_name()`).

| Prefix | Convention |
|--------|------------|
| `as_` | Cheap borrowed view or conversion, such as `as_str()` |
| `to_` | Conversion which leaves the original usable and may allocate |
| `into_` | Consuming conversion that can reuse the original allocation |

## Dates and Numbers

Represent a time instant with an explicit UTC or offset-aware type from the project's time library, such as `DateTime<Utc>`, `OffsetDateTime` or `Timestamp`. Use a civil date or local time only when that is the value being modeled; apply the intended time zone before treating it as an instant.

Use integer minor units with an explicit currency, or the project's decimal type, for money. Do not use `f64` for money. Widen losslessly with `From`; use `TryFrom` and handle failure for narrowing and signed-to-unsigned conversions.

With Cargo's default profiles, `+`, `-` and `*` panic on overflow in a debug build and wrap silently in a release build. Division or remainder by zero, and `MIN / -1` on a signed type, panic in both. Check arithmetic on values that come from input, and test the boundary:

```rust
/// Returns whether `requested` more bytes fit in the quota.
pub fn fits_quota(used: u64, requested: u64, limit: u64) -> bool {
    used.checked_add(requested)
        .is_some_and(|total| total <= limit)
}

#[test]
fn rejects_request_that_overflows() {
    assert!(fits_quota(1, 9, 10));
    assert!(!fits_quota(1, 10, 10));
    assert!(!fits_quota(1, u64::MAX, 10));
}
```

## Logging

Use the project's `tracing` or `log` setup in libraries and services. Emit fields that help diagnose the event, not tokens, credentials or raw configuration. Log failures at the boundary that handles or reports them to avoid repeating the same error at every layer. An error's text can quote the input it rejected; when that input may be secret, log the operation and the kind of error instead.

Do not use `println!`, `eprintln!` or `dbg!` for diagnostics. For the results of a command-line tool use `writeln!` on stdout and handle the error: `println!` panics when the reader closes the pipe.

## Documentation

Use `///` for public API. Explain the contract and add `# Errors` and `# Panics` when those outcomes are possible. Use `# Safety` on an `unsafe fn` to state what callers must uphold. A `// SAFETY:` comment on an unsafe block states which invariants make this particular operation valid and where they come from; on an `unsafe impl` it states why the type upholds the trait's contract. Regular comments explain constraints or intent that the code cannot express.

Update the README, API docs and comments that your change makes wrong. Leave other comments, docs and log messages as they are.

## Testing

See the `tdd-workflow` skill for the red/green cycle, refactor baselines and test scope. Run the project's checks after the change rather than replacing them with generic commands.

## Common Mistakes

Return absence instead of panicking on an index supplied by a caller:

```rust,ignore
// Bad
let first = rows[0];
// Good, in a function returning Option
let first = rows.first()?;
```

Propagate a write failure instead of discarding it:

```rust,ignore
// Bad
let _ = writer.write_all(bytes);
// Good
writer.write_all(bytes)?;
writer.flush()?; // A BufWriter ignores errors when it is dropped.
```

Take a borrowed path when the function only reads it:

```rust,ignore
// Bad
let config = read_config(path.clone())?; // read_config takes PathBuf
// Good
let config = read_config(&path)?; // read_config takes &Path
```

Reject out-of-range values instead of wrapping:

```rust,ignore
// Bad
let queue_size = requested_size as u16;
// Good
let queue_size = u16::try_from(requested_size)?;
```

Name every variant of an enum you own:

```rust,ignore
// Bad
match job { Job::Queued => enqueue(), _ => finish() }
// Good
match job { Job::Queued => enqueue(), Job::Done => finish() }
```
