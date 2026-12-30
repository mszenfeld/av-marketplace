#!/bin/bash
# Exercise the exact detection blocks the skill asks the model to run.
set -eu

SKILL="$(cd "$(dirname "$0")/.." && pwd)/skills/developer-plugins-integration/SKILL.md"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

extract_block() {
    awk -v step="$1" '
        $0 ~ "^### Step " step ":" { section=1; next }
        section && $0 == "```bash" { block=1; next }
        block && $0 == "```" { exit }
        block { print }
    ' "$SKILL"
}
extract_block 7 > "$TMP/stack.sh"
extract_block 8 > "$TMP/libraries.sh"

mkdir -p "$TMP/workspace/crates/api" "$TMP/deep/services/team/tools/greet" "$TMP/empty" "$TMP/negative"
cat > "$TMP/workspace/Cargo.toml" <<'EOF'
[workspace]
members = ["crates/*"]
EOF
cat > "$TMP/workspace/crates/api/Cargo.toml" <<'EOF'
[dependencies]
axum = "0.8"
tokio.workspace = true
serde_json = "1"
db = { package = "sqlx", version = "0.9" }

[features]
serde = []
EOF

cat > "$TMP/deep/services/team/tools/greet/Cargo.toml" <<'EOF'
[build-dependencies]
db = { version = '0.9', package = 'sqlx' }

[dev-dependencies]
'serde' = '1'

[target.'cfg(target_arch = "aarch64")'.dependencies]
web.package = 'axum'
web.version = '0.8'

[target."cfg(windows)".build-dependencies.runner]
version = '1'
package = "tokio"

[dependencies.clap]
version = "4"
EOF

cat > "$TMP/negative/Cargo.toml" <<'EOF'
[package]
name = "axum"
description = "tokio = 1"

[package.metadata]
clap = "help"
tool = { package = "sqlx" }

[package.metadata.dependencies]
tokio = "1"

[features]
serde = []
EOF
for skipped in .hidden target node_modules vendor; do
    mkdir -p "$TMP/negative/$skipped"
    printf '[dependencies]\nclap = "1"\n' > "$TMP/negative/$skipped/Cargo.toml"
done

mkdir -p "$TMP/inherited/crates/lib"
cat > "$TMP/inherited/Cargo.toml" <<'EOF'
[workspace]
members = ["crates/*"]

[workspace.dependencies]
database = { package = 'sqlx', version = '0.9' }
EOF
printf '[dependencies]\ndatabase.workspace = true\n' > "$TMP/inherited/crates/lib/Cargo.toml"

mkdir -p "$TMP/renames"
cat > "$TMP/renames/Cargo.toml" <<'EOF'
[dependencies]
serde = { package = "other", version = "1" }
tokio = { version = "1", "package" = "another" }
package = { package = "sqlx", version = "0.9" }
axum = { version = "0.8" } # Example: { package = "other" }

[dependencies.clap]
package = "other-cli"
version = "1"
EOF

backslash_crate='crates\custom'
mkdir -p "$TMP/backslashes/$backslash_crate"
cat > "$TMP/backslashes/$backslash_crate/Cargo.toml" <<'EOF'
[dependencies]
helper = { path = '..\crates\helper' }
axum = "0.8"
EOF

assert_libraries() {
    local fixture=$1 indicator=$2 expected stack output
    shift 2
    if ! stack=$(cd "$TMP/$fixture" && "$shell" -e "$TMP/stack.sh" 2>&1) ||
        ! grep -Fxq 'Rust stack detected: true' <<< "$stack" || ! grep -Fxq "$indicator" <<< "$stack"; then
        printf 'FAIL: %s (%s) stack detection:\n%s\n' "$fixture" "$shell" "$stack" >&2
        return 1
    fi
    if [[ $fixture == negative ]] && [[ $(grep -Fc 'Cargo.toml' <<< "$stack") != 1 ]]; then
        printf 'FAIL: %s (%s) did not prune excluded directories:\n%s\n' "$fixture" "$shell" "$stack" >&2
        return 1
    fi
    expected=$(
        printf '%s\n' '=== Rust Library Detection ==='
        printf '%s: %s\n' tokio "$1" axum "$2" sqlx "$3" serde "$4" clap "$5"
    )
    if ! output=$(cd "$TMP/$fixture" && "$shell" -e "$TMP/libraries.sh" 2>&1) || [[ $output != "$expected" ]]; then
        printf 'FAIL: %s (%s) library detection:\n%s\nExpected:\n%s\n' "$fixture" "$shell" "$output" "$expected" >&2
        return 1
    fi
}

for shell in /bin/bash bash zsh; do
    if ! empty=$(cd "$TMP/empty" && "$shell" -e "$TMP/stack.sh" 2>&1) ||
        [[ $empty != $'=== Rust Stack Detection ===\nRust stack detected: false' ]]; then
        printf 'FAIL: empty (%s) stack detection:\n%s\n' "$shell" "$empty" >&2
        exit 1
    fi
    assert_libraries workspace ./crates/api/Cargo.toml true true true false false
    assert_libraries deep ./services/team/tools/greet/Cargo.toml true true true true true
    assert_libraries negative ./Cargo.toml false false false false false
    assert_libraries inherited ./crates/lib/Cargo.toml false false true false false
    assert_libraries renames ./Cargo.toml false true true false true
    assert_libraries backslashes "./$backslash_crate/Cargo.toml" false true false false false
    printf '%s: all Rust detection fixtures passed\n' "$shell"
done
