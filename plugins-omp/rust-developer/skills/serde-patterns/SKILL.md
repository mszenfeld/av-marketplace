---
name: "rust-developer:serde-patterns"
description: Enforces Serde patterns for wire formats, enum representations, optional fields, validation on deserialization and secrets. Activates when working with Serialize, Deserialize, JSON, or configuration types.
allowed-tools: Read, Grep, Glob, Bash(cargo:*), Bash(make:*), Bash(just:*)
---

# Serde Patterns

<HARD-RULES>
These rules are NON-NEGOTIABLE. Violating any of them is a bug.

- ALWAYS deserialize data of a known shape into a typed struct or enum — NEVER into `serde_json::Value`
- ALWAYS derive `Serialize` and `Deserialize`; write an impl by hand only when attributes cannot express the format
- NEVER `unwrap()` the result of parsing external input
- NEVER change a serialized name, enum representation or optionality of a published format by accident — pin the format with a test that compares exact output
- ALWAYS choose the enum representation on purpose; prefer `#[serde(tag = "...")]` and use `untagged` only for a format you do not control
- ALWAYS validate on the way in with `#[serde(try_from = "...")]` or a validating newtype when an invalid value must not exist in the program
- ALWAYS set `#[serde(deny_unknown_fields)]` on configuration files, where a typo must fail; NEVER combine it with `flatten`
- NEVER use `#[serde(default)]` to hide a missing required field
- NEVER serialize a secret — use `#[serde(skip_serializing)]` or a secret type
- NEVER send a JavaScript client an integer that can go beyond ±(2^53 − 1) as a JSON number — use a string
- NEVER send money as a floating-point number — use integer minor units within that range, or a decimal string
</HARD-RULES>

Checked against Serde 1.0.230. When the project's Cargo.lock has another incompatible version, follow that version's API and keep the rules.

## Setup

Enable `derive` on `serde`. Add the format crate you actually use; `serde_json`
implements JSON. Use typed wire structs when the format and the domain model
need to evolve separately. Pass parse failures to the caller with `?` or map
them to the error used at that boundary.

```toml
[dependencies]
serde = { version = "1", features = ["derive"] }
serde_json = "1"
```

## Naming

Use `#[serde(rename_all = "camelCase")]` on a struct for a uniform field
convention. On an enum, `rename_all` applies to variant names. Use
`#[serde(rename = "userId")]` to pin an individual name even if the Rust
identifier changes. For an intentional wire rename, add
`#[serde(alias = "user_id")]` to keep accepting older input. An alias does not
write the old name: if older readers still need it, keep that name canonical.

## Enum Representations

For the same variant `Created { id: 7 }`, using snake_case variant names:

| Representation | Attribute | JSON |
| --- | --- | --- |
| Externally tagged | None (default) | `{"created":{"id":7}}` |
| Internally tagged | `#[serde(tag = "type")]` | `{"type":"created","id":7}` |
| Adjacently tagged | `#[serde(tag = "type", content = "data")]` | `{"type":"created","data":{"id":7}}` |
| Untagged | `#[serde(untagged)]` | `{"id":7}` |

An internal tag sits beside the payload fields. It works for struct and unit
variants, and for newtype variants that wrap a struct or map, but not tuple
variants. Use an adjacent tag when the payload needs to be a scalar or tuple.
Untagged enums try variants in declaration order and pick the first match;
with overlapping shapes, the wrong variant can silently win.

```rust
use serde::{Deserialize, Serialize};

#[derive(Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
enum Event {
    Created { id: u64 },
    Deleted { id: u64 },
}

#[test]
fn writes_tagged_event() -> serde_json::Result<()> {
    let event = Event::Created { id: 7 };
    assert_eq!(
        serde_json::to_value(&event)?,
        serde_json::json!({"type": "created", "id": 7}),
    );
    assert_eq!(
        serde_json::to_string(&event)?,
        r#"{"type":"created","id":7}"#
    );
    Ok(())
}
```

## Optional and Missing Fields

`Option<T>` normally reads both a missing field and JSON `null` as `None`.
Without `skip_serializing_if`, `None` writes `null`; use
`#[serde(skip_serializing_if = "Option::is_none")]` when absence is the wire
contract instead. Use `#[serde(default)]` or `#[serde(default = "fn_name")]`
only for fields that have a meaningful default when missing. A default is
not a fallback for malformed values or explicit `null` on a non-nullable type.

For PATCH, missing means leave unchanged, `null` means clear, and a value
means set. A nested `Option` alone still loses the distinction on input. Use
`default` for a missing key and deserialize the inner `Option` only when the
key is present. Skip only the outer `None` on output.

```rust
use serde::{Deserialize, Deserializer, Serialize};

#[derive(Serialize, Deserialize)]
struct ProfilePatch {
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    display_name: Option<Option<String>>,
}

fn present<'de, D, T>(deserializer: D) -> Result<Option<Option<T>>, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    Option::<T>::deserialize(deserializer).map(Some)
}

#[test]
fn distinguishes_patch_field_states() -> serde_json::Result<()> {
    for (wire, expected) in [
        ("{}", None),
        (r#"{"display_name":null}"#, Some(None)),
        (r#"{"display_name":"Ada"}"#, Some(Some(String::from("Ada")))),
    ] {
        let patch: ProfilePatch = serde_json::from_str(wire)?;
        assert_eq!(patch.display_name, expected);
        assert_eq!(serde_json::to_string(&patch)?, wire);
    }
    Ok(())
}
```

## Validation

Deserialize the wire representation first, then convert it to a valid domain
value with `TryFrom`. Use a private field so callers cannot bypass the same
constructor. The example checks a simple address shape, not deliverability or
full email syntax. Keep rejected values out of the error text.

```rust
use serde::{Deserialize, Serialize};

#[derive(Debug, Serialize, Deserialize)]
#[serde(try_from = "String")]
struct Email(String);

impl TryFrom<String> for Email {
    type Error = &'static str;

    fn try_from(value: String) -> Result<Self, Self::Error> {
        let (local, domain) = value.split_once('@').ok_or("invalid email address")?;
        if local.is_empty()
            || domain.is_empty()
            || domain.contains('@')
            || value.chars().any(char::is_whitespace)
        {
            return Err("invalid email address");
        }
        Ok(Self(value))
    }
}

#[test]
fn rejects_invalid_email() {
    let error = serde_json::from_str::<Email>(r#""ada@""#)
        .expect_err("an address without a domain must be rejected");
    assert!(error.is_data());
    assert!(error.to_string().contains("invalid email address"));
}
```

Keep configuration structs strict with `#[serde(deny_unknown_fields)]` so a
misspelled key cannot leave an old or default value in effect. Use explicit
nested structs rather than flattening strict configuration.

## Custom Formats

Use `#[serde(with = "module")]` for a field with paired `serialize` and
`deserialize` functions. Use `#[serde(serialize_with = "module::serialize")]`
only when the customization is for output alone, or pair it with
`deserialize_with` when input must use the same encoding. Put the conversion
at the wire boundary. For example, encode 64-bit IDs as decimal strings for
JavaScript clients, and money in the form the API already uses: integer minor
units, or a decimal string with a documented scale. Decide by the range of the
field, not by the current value, so that its wire type never changes.

## Borrowed Data

With JSON, `&str` cannot represent a string whose escape sequences must be
decoded: the decoded text is not a slice of the input. Use `Cow<'a, str>` with
`#[serde(borrow)]` to borrow when possible and own the text when needed. Use
`String` if the data must outlive the input buffer.

```rust
use serde::{Deserialize, Serialize};
use std::borrow::Cow;

#[derive(Serialize, Deserialize)]
struct Message<'a> {
    #[serde(borrow)]
    body: Cow<'a, str>,
}
```

## Error Reporting

Use `serde_json::Error::line()` and `column()` to report where JSON parsing
failed. Include the source name when it helps locate the input, but do not
print the payload or echo secrets. If the project already uses
`serde_path_to_error`, wrap the deserializer to report a nested field path
such as `servers[0].port` along with the underlying error.

## Testing

Compare serialized output to an independently written `serde_json::json!`
literal, as in `writes_tagged_event`. That checks keys, tags and value types
without depending on object key order. Compare exact bytes when they are
part of the contract. A round trip alone can pass while both directions
break compatibility. Use typed deserialization to test older input aliases
and rejection of bad values, missing required keys and config typos.

## Common Mistakes

| Mistake | Change it to |
| --- | --- |
| Deserialize a known schema to `Value` and index it for required fields | Deserialize to a typed struct or enum; reserve `Value` for open-ended data or format assertions |
| Default a required field | Leave off `#[serde(default)]` so missing input fails |
| Collapse a PATCH field's missing and explicit `null` states | Use `Option<Option<T>>` with the presence-aware deserializer shown above |
| Rename a public field or change an enum tag with only a round-trip test | Pin the wire format with a `json!` comparison; for an intentional field rename, use `alias` to keep accepting the old input name |
| Return configuration as a response | Use a separate public type or `#[serde(skip_serializing)]` on secrets; that attribute still accepts them on input and does not redact `Debug` output |
