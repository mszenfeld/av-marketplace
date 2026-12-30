---
name: "rust-developer:clap-patterns"
description: Enforces clap derive patterns for command-line tools, covering arguments, subcommands, validation, configuration precedence, output, exit codes and CLI tests. Activates when working with command-line arguments in Rust.
allowed-tools: Read, Grep, Glob, Bash(cargo:*), Bash(make:*), Bash(just:*)
---

# clap Patterns

<HARD-RULES>
These rules are NON-NEGOTIABLE. Violating any of them is a bug.

- ALWAYS use the derive API (`Parser`, `Subcommand`, `Args`, `ValueEnum`) unless the project uses the builder or the arguments are only known at run time
- ALWAYS keep `main` thin: parse, call a `run` function that returns a `Result`, map the error to an exit code
- NEVER call `std::process::exit` outside `main` — it skips destructors
- ALWAYS let clap validate values with typed fields, `ValueEnum` and `value_parser` — NEVER accept a `String` and parse it later
- NEVER accept a secret as a command-line argument — read it outside clap from an environment variable, or from a file or standard input
- ALWAYS express relations between arguments with `conflicts_with`, `requires` or an `ArgGroup`; check after parsing only what these cannot express, such as `start <= end`, and report it as a clap usage error
- NEVER give a `bool` flag a default of `true` — name the flag after the non-default behavior
- ALWAYS write results to stdout and diagnostics to stderr
- NEVER rename or remove an option, subcommand or exit code of a released tool without an alias or a note in the change
- ALWAYS document every argument and subcommand with a doc comment: it is the help text
- ALWAYS have a test that calls `Cli::command().debug_assert()`
</HARD-RULES>

Checked against clap 4.6.10. When the project's Cargo.lock has another incompatible version, follow that version's API and keep the rules.

## Setup

Enable clap's `derive` feature. Add `env` when using `#[arg(env = "NAME")]`
for an environment-backed option.

```toml
[dependencies]
clap = { version = "4", features = ["derive"] }
```

## Structure

Parse before opening files or acquiring resources. Let `run` do the work and
return an error; `main` decides what to print and which exit status to return.
Here `run` performs only writes to stdout, so a `BrokenPipe` can only mean the
output reader closed the pipe.

```rust
// src/main.rs
use clap::Parser;
use std::io::{self, Write};
use std::process::ExitCode;

/// Print a greeting for the given name.
#[derive(Debug, Parser)]
#[command(version, about)]
struct Cli {
    /// Name to greet.
    name: String,

    /// Number of greetings to print (1–10).
    #[arg(long, default_value_t = 1, value_parser = clap::value_parser!(u8).range(1..=10))]
    count: u8,
}

fn run(cli: Cli) -> io::Result<()> {
    let mut stdout = io::stdout().lock();
    for _ in 0..cli.count {
        writeln!(stdout, "Hello, {}!", cli.name)?;
    }
    stdout.flush()
}

fn main() -> ExitCode {
    match run(Cli::parse()) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) if error.kind() == io::ErrorKind::BrokenPipe => ExitCode::SUCCESS,
        Err(error) => {
            // If stderr is closed, the exit code still signals the failure.
            let _ = writeln!(io::stderr(), "greet: {error}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::Cli;
    use clap::{CommandFactory, Parser, error::ErrorKind};

    #[test]
    fn cli_definition_is_valid() {
        Cli::command().debug_assert();
    }

    #[test]
    fn rejects_count_out_of_range() {
        for count in ["0", "11"] {
            let error = Cli::try_parse_from(["greet", "Ada", "--count", count])
                .expect_err("the count must be between 1 and 10");
            assert_eq!(error.kind(), ErrorKind::ValueValidation);
        }
    }
}
```

## Arguments and Options

Arguments are positional unless marked `long` or `short`. Pick the field type
for the behavior you want, then use a doc comment to tell users what the value
means.

| Field type or action | Behavior |
| --- | --- |
| `T` | A single typed value, required unless a default or another rule supplies it |
| `Option<T>` | A single typed value, or `None` if no source supplies it |
| `Vec<T>` | Collects repeated values in order, empty when absent |
| `bool` | A switch, `false` when absent and `true` when present |
| `u8` with `#[arg(action = clap::ArgAction::Count)]` | Counts occurrences, such as `-vv` for verbosity |

Use a flag named `--no-color` to turn a default-on behavior off. Use
`conflicts_with` for incompatible arguments and `requires` when one argument
needs another. Both refer to argument IDs, not spellings such as `--output`.
Use a required, mutually exclusive `ArgGroup` to demand exactly one of several
inputs, such as `--file` or `--stdin`.

## Subcommands

Put `#[command(subcommand)]` on the parser's command field and derive
`Subcommand` on its enum. Give a command with its own options a struct that
derives `Args` (such as `AddArgs` below). Use `#[command(flatten)]` to reuse
an `Args` struct across commands. Dispatch on the parsed variant in `run`.

```rust,ignore
#[derive(clap::Subcommand)]
enum Command {
    /// Add a file to the index.
    Add(AddArgs),
    /// List indexed files.
    List,
}
```

Keep old command or option spellings as aliases during a migration where
possible. Document any breaking change, including changes to exit codes.

## Validation

Use `clap::value_parser!(u16).range(1..)` for a port that cannot be zero.
For a finite set such as `text` or `json`, derive `clap::ValueEnum` on the
format enum and use `#[arg(value_enum)]` on the field. Let clap reject invalid
values and show help. Validate conditions that require the filesystem or
other run-time state in `run` instead.

Attributes cannot compare two values. Check such a condition right after
parsing, before any side effect, and return the error through `Command::error`:

```rust
use clap::{CommandFactory, Parser, error::ErrorKind};

/// Print a range of lines.
#[derive(Debug, Parser)]
struct PrintArgs {
    /// First line to print.
    #[arg(long)]
    start: u32,

    /// Last line to print.
    #[arg(long)]
    end: u32,
}

impl PrintArgs {
    fn validate(self) -> Result<Self, clap::Error> {
        if self.start <= self.end {
            return Ok(self);
        }
        Err(Self::command().error(
            ErrorKind::ValueValidation,
            "--start must not be greater than --end",
        ))
    }
}

#[test]
fn rejects_reversed_range() -> Result<(), clap::Error> {
    let parse = |start, end| {
        PrintArgs::try_parse_from(["print", "--start", start, "--end", end])
            .and_then(PrintArgs::validate)
    };
    parse("3", "3")?;
    let error = parse("4", "3").expect_err("the range is reversed");
    assert_eq!(error.kind(), ErrorKind::ValueValidation);
    Ok(())
}
```

In `main`, call `error.exit()` on the returned error, as `parse()` does: it
prints the usage to stderr and exits with code 2.

## Configuration Precedence

Resolve each setting in this order, highest priority first:

1. An explicit command-line argument.
2. An environment variable.
3. A value from a configuration file.
4. The application's default.

For options layered with a file, use `Option<T>` with no clap default. Let
clap take the command-line value before its `env` fallback, then fill `None`
from the file and apply the application default last. `default_value_t` is
appropriate for a standalone option like `greet --count`, but would mask file
settings on a layered option. An invalid higher-priority value is an error,
not a reason to fall back silently.

`hide_env_values = true` hides the value of an env-backed option in clap help.
It does not stop that option being supplied on the command line. Set it on
any existing env-backed secret option in a released tool while migrating
away from command-line input. For new secrets, read the environment variable
outside clap, or accept a file path or a stdin switch instead of the secret.

## Output and Exit Codes

Write results (including JSON) to stdout and diagnostics to stderr so callers
can pipe the results without log noise. clap reports invalid invocation to
stderr and exits with code 2; a requested help or version display succeeds.
Return code 1 for an application error unless the tool has a documented exit
code for that case.

`println!` panics if a write fails, for example when `head` closes a pipe
while reading large output. Lock stdout once, write with `writeln!`, and
check both write and flush errors. Treat a `BrokenPipe` from stdout as
success, not errors from unrelated inputs or outputs. Return an `ExitCode`
from `main` so normal cleanup runs.

## Testing

`Cli::command().debug_assert()` checks the command definition.
`Cli::try_parse_from` tests valid and invalid arguments without exiting the
test process; assert the error kind for usage errors. Use a subprocess test
for the binary's public behavior: stdout, stderr and exit status. Cargo
provides `CARGO_BIN_EXE_<name>` only to integration tests and benchmarks,
not to unit tests.

```rust
// tests/cli.rs
use std::io;
use std::process::Command;

#[test]
fn binary_prints_greeting() -> io::Result<()> {
    let output = Command::new(env!("CARGO_BIN_EXE_greet"))
        .args(["Ada", "--count", "2"])
        .output()?;
    assert_eq!(output.status.code(), Some(0));
    assert_eq!(output.stdout, b"Hello, Ada!\nHello, Ada!\n");
    assert!(output.stderr.is_empty());
    Ok(())
}
```

## Common Mistakes

| Mistake | Change it to |
| --- | --- |
| Parse numeric or enum values from `String` after clap accepts them | Use typed fields, `ValueEnum` or `value_parser` so usage errors get code 2 |
| Give a layered option a clap default that masks the config file | Use `Option<T>` without a clap default and apply the application default after reading the file |
| Accept a token as an argument because it is hidden from help | Read it from the environment outside clap, a file or stdin so it cannot appear in shell history or the process list as an argument |
| Call `Cli::parse()` in a unit test | Use `Cli::try_parse_from` with explicit arguments |
| Use `CARGO_BIN_EXE_greet` in a unit test | Put the subprocess check in an integration test |
