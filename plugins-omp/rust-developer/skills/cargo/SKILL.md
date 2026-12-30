---
name: "rust-developer:cargo"
description: Manages Rust dependencies, features and workspaces with Cargo and keeps Cargo.lock intact. Activates when adding or updating crates, changing features, or working with a Cargo workspace.
allowed-tools: Read, Grep, Glob, Bash(cargo:*), Bash(make:*), Bash(just:*), Bash(git:*)
---

# Cargo Package Manager

<HARD-RULES>
These rules are NON-NEGOTIABLE. Violating any of them is a bug.

- NEVER edit `Cargo.lock` by hand and NEVER delete it to resolve a conflict
- ALWAYS keep the `Cargo.lock` change together with the `Cargo.toml` change when the repository tracks it; committing stays with whoever asked for the work
- ALWAYS add a dependency with `cargo add <crate> -p <member>` (`--dev`, `--build`, `--features ...`) — NEVER type a version from memory
- In a workspace with `[workspace.dependencies]`, ALWAYS declare the version there and inherit it with `<crate>.workspace = true`
- NEVER run `cargo update` without a crate name — use `cargo update <crate>`, with `--precise <version>` when the version matters
- NEVER add a crate when std or an existing dependency already does the job; check a new one with `cargo info <crate>` first
- ALWAYS enable only the features the crate needs, and keep your own features additive
- NEVER run `cargo install`, `rustup update` or a toolchain change unless the user asks for it
- NEVER depend on a git branch — pin a `rev`
- ALWAYS use `--locked` in CI and release builds
</HARD-RULES>

## When to Activate

- Adding, removing or updating dependencies.
- Changing features, moving a dependency into a workspace or resolving a lockfile conflict.
- Selecting packages and feature combinations for project checks or release builds.

Read the root and affected member manifests, the repository's lockfile policy and its CI commands first. Keep the project's toolchain, resolver and minimum supported Rust version (MSRV).

## Adding and Removing Dependencies

Use `cargo info <crate>` to check the published version, Rust version and available features. Confirm it fits the project's toolchain before adding it. Choose the narrowest dependency kind that serves the consumer:

```bash
cargo add serde -p app --features derive
cargo add insta -p app --dev
cargo add cc -p app --build
```

Run the command for the member that actually uses the dependency. With `[workspace.dependencies]`, if the crate is already declared there, `cargo add` can inherit it directly. For a new entry, use `cargo add` to select the requirement, move the version or source declaration into the workspace table, then inherit it in the member. Keep member-specific features and optionality in the member. If using a Git source, pass `--git` with `--rev` and keep that revision in the shared declaration where applicable.

To remove a dependency, select its package and the relevant dependency kind:

```bash
cargo remove serde -p app
cargo remove insta -p app --dev
cargo remove cc -p app --build
```

`cargo remove` also removes the shared `[workspace.dependencies]` entry if no member still uses it. It drops `dep:<crate>` from the member's feature lists. When that leaves a feature empty in a published library, keep the name (`fast = []`): a consumer that enables a missing feature no longer builds. Remove the feature only in an unpublished crate or when the task allows a breaking change. Review the root and member manifest diffs alongside the lockfile diff, and run the project's checks for the affected members.

## Workspaces

A virtual manifest has no `[package]` table. Set its resolver explicitly; for a workspace using the 2024 edition and a compatible toolchain, use `resolver = "3"`.

```toml
# Cargo.toml at the workspace root
[workspace]
members = ["app", "core"]
resolver = "3"

[workspace.package]
edition = "2024"
rust-version = "1.85"

[workspace.dependencies]
serde = { version = "1", default-features = false }

[workspace.lints.rust]
unsafe_code = "deny"
```

```toml
# app/Cargo.toml
[package]
name = "app"
version = "0.1.0"
edition.workspace = true
rust-version.workspace = true

[dependencies]
serde = { workspace = true, features = ["derive", "std"] }

[lints]
workspace = true
```

Members opt in to inherited package fields, dependencies and lints. When the root already declares a dependency under its crate name, `cargo add <crate> -p <member>` writes a workspace inheritance entry such as `thiserror.workspace = true`.

Member features are additive with the workspace declaration. A member can override `default-features` on an inherited dependency with Rust 1.99 or later **and** edition 2024. With an earlier toolchain or edition, disable defaults in `[workspace.dependencies]` and explicitly enable the needed features in members. Check the combined graph as another consumer may still enable defaults for the same dependency build.

## Selecting Crates

| Command at the workspace root | Package scope |
|-------------------------------|---------------|
| `cargo test -p app` | `app` by package name, not directory path |
| `cargo test --workspace` | All workspace members |
| `cargo test` | Explicit `default-members` if set; otherwise only the root package if there is one, or all members for a virtual workspace |

From inside a member, plain `cargo test` selects that member. Use an explicit selection when reporting validation so the reader knows what ran.

## Features

Check defaults before using `--no-default-features`; enable just what the consumer uses with `--features`. Inspect the resolved feature graph if a dependency still appears with unrequested features. Another member or dependency may enable them in the same build.

Make your own features additive: enabling one should not remove another feature's behavior. For example, when `clap` and `serde_json` are optional dependencies, keep the CLI and JSON capabilities independently selectable:

```toml
[features]
default = ["cli"]
cli = ["dep:clap"]
json = ["dep:serde_json"]
```

Use `--all-features` only when the project uses that combination. Otherwise test its supported feature sets, including a minimal build when the project supports one. Avoid changing default features as a by-product of adding an optional capability. Feature names of a published library are public API, including the ones Cargo creates for optional dependencies without `dep:`.

## Updating

Use a targeted lockfile update. Add `--precise` when the requested version matters and verify that it satisfies the manifest requirements. If it does not, change the relevant declaration deliberately and let Cargo resolve the lockfile. Inspect changes to related transitive dependencies rather than assuming only one entry can change.

```bash
cargo update serde
```

When a merge conflicts in `Cargo.lock`, reconcile the manifests first. Use an intact lockfile from one side as the starting point and let Cargo resolve the merged manifests. Compare with both sides so intentional upgrades are not silently lost. Do not splice entries or regenerate the lockfile from nothing to get past the conflict.

In CI and release builds, `--locked` makes stale lockfiles fail rather than changing them. Do not remove the flag to get a green build.

## Inspecting

| Command | Question it answers |
|---------|--------------------|
| `cargo tree -d` | Which crates resolve to more than one version? |
| `cargo tree -i <crate>` | Which packages pull in this crate? Use `name@version` to disambiguate. |
| `cargo tree -e features -i <crate>` | Which dependency edges enable its features? |
| `cargo metadata --no-deps --format-version 1` | What are the member manifests, package names and targets? |

Apply the same member, feature and target selections as the build when investigating a discrepancy. Duplicate versions can be legitimate; avoid unrelated manifest changes just to erase them.

## Security Checks

Run `cargo audit` or `cargo deny check` only when the project uses it. Follow the repository's configured policies and CI invocation. Report the affected package version and dependency path, then use a targeted update if a compatible fix is available. Do not install an auditor or add a new exception to satisfy a check.

## Common Mistakes

| Avoid | Instead |
|-------|---------|
| Deleting `Cargo.lock` for a conflict | Reconcile manifests and let Cargo update an intact lockfile |
| Running unqualified `cargo update` | Update the requested package only |
| Repeating a workspace dependency version in a member | Inherit the shared entry with `workspace = true` |
| Assuming `cargo test` at any root tests every member | Select `--workspace` or name the intended member with `-p` |
| Turning on `--all-features` to make a check pass | Use the project's supported feature combination |
| Deleting a published feature that became empty | Keep the name until a breaking release |
| Following a Git branch | Pin the dependency to a revision |
