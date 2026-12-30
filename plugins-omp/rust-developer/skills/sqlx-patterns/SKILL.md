---
name: "rust-developer:sqlx-patterns"
description: Enforces SQLx patterns for checked queries, bind parameters, transactions, connection pools, migrations and database tests. Activates when working with SQLx queries, repositories, or migrations.
allowed-tools: Read, Grep, Glob, Bash(cargo:*), Bash(sqlx migrate add:*), Bash(sqlx migrate info:*), Bash(sqlx migrate run:*), Bash(make:*), Bash(just:*)
---

# SQLx Patterns

<HARD-RULES>
These rules are NON-NEGOTIABLE. Violating any of them is a bug.

- NEVER put a runtime value into SQL with `format!`, `+` or `QueryBuilder::push` — ALWAYS use bind parameters (`$1`, `?`, `push_bind`)
- NEVER wrap SQL in `AssertSqlSafe` unless every dynamic part comes from a fixed list in the code; add a comment that names the list
- ALWAYS use the compile-time checked macros (`query!`, `query_as!`, `query_scalar!`) when the project uses them; otherwise cover every query with a test against a real database
- ALWAYS refresh `.sqlx` after changing a checked query or the schema in a project that builds offline (`cargo sqlx prepare`, with `--workspace` in a workspace) and leave the updated files with the change; committing stays with whoever asked for the work
- NEVER edit or delete a migration that may have run somewhere — add a new one
- ALWAYS run writes that belong together in one transaction and end it with `commit()`; a dropped transaction rolls back
- NEVER call another service while a transaction is open
- NEVER open a connection per request — create one pool at startup, set its limits from configuration and clone the handle
- NEVER load an unbounded result with `fetch_all` — add a `LIMIT` or stream with `fetch`
- NEVER run a query per row in a loop — use a join, `= ANY($1)` or a batch insert
- ALWAYS turn `sqlx::Error` into the project's error type at the repository boundary
- NEVER write `SELECT *` in application code
</HARD-RULES>

Checked against SQLx 0.9.1. When the project's Cargo.lock has another incompatible version, follow that version's API and keep the rules.

## Setup

Select features by purpose, rather than enabling every backend:

| Feature | Use it for |
| --- | --- |
| `runtime-tokio` | Running SQLx on Tokio |
| One `tls-*`, such as `tls-rustls-ring-native-roots` | Enables TLS support; SQLite does not need it |
| `postgres`, `mysql`, or `sqlite` | The database driver the application uses |
| `macros` | Checked query macros and `#[sqlx::test]` |
| `migrate` | Running migrations and provisioning test databases |

A `tls-*` feature makes TLS available but does not enforce it. The default
modes (`Prefer` for PostgreSQL and `Preferred` for MySQL) can fall back to
plaintext. For connections over the network, require TLS and verify the
server certificate and hostname in the database URL or connect options:

- PostgreSQL: `sslmode=verify-full` or `ssl_mode(PgSslMode::VerifyFull)`.
  For a private CA, supply its certificate with `sslrootcert` or `ssl_root_cert`.
- MySQL: `ssl-mode=VERIFY_IDENTITY` or `ssl_mode(MySqlSslMode::VerifyIdentity)`.
  For a private CA, supply its certificate with `ssl-ca` or `ssl_ca`.

Use the project's existing dependencies and TLS policy. Read the database URL
from configuration without dumping it in logs. A checked query needs either a
reachable database with the right schema at build time or offline metadata.

## Connection Pool

Build the pool once at startup with the driver-specific options (for example,
`PgPoolOptions`). Set `max_connections` and `acquire_timeout` from configuration;
choose minimum connections, idle timeout, and maximum lifetime to fit the
server and workload. Budget total connections across all service replicas and
reserve space for migrations and operations. Clone the pool handle rather than
opening another pool or passing a checked-out connection through the request.
Use `connect` when startup should fail if the database is unavailable.

The acquire timeout bounds waiting for a connection, not query execution.
Use the project's statement deadline or database-side statement timeout. Avoid
holding a pool connection while awaiting unrelated work; slow consumers of a
query stream can also hold one longer than expected.

## Queries

| Method | Pick it when | Result |
| --- | --- | --- |
| `execute` | The statement does not return rows you need | Query result with affected-row count |
| `fetch_one` | A row must exist | First row or `Error::RowNotFound` |
| `fetch_optional` | Absence is an ordinary outcome | `Option<T>` |
| `fetch` | Each row can be handled without buffering the result | Stream of row results |
| `fetch_all` | The result set is bounded, such as a page | `Vec<T>` |

`fetch_one` and `fetch_optional` do not prove uniqueness. Use a unique key or
otherwise constrain the query where uniqueness matters. Prefer `query!` for
an inline row type, `query_as!` for a named type, and `query_scalar!` for one
value. Name columns and aliases so changes to tables do not silently change
the shape of a query. Bind values with `$1`, `$2`, etc. for Postgres, or `?` for
SQLite and MySQL. Use a deterministic ordering with a unique tie breaker for
pagination. Fetch related records with a join or a batch lookup; in Postgres
an array of keys can be bound to `= ANY($1)`.

## Nullability

`query!` infers output nullability from the database, but expressions and
outer joins may need manual overrides. The aliases `AS "column!"` and
`AS "column?"` force a non-null and nullable result respectively on Postgres
and SQLite. Use an override only where the actual query guarantees it. A
`LEFT JOIN` can make a previously non-null column nullable in the result.

The macros do not verify bind nullability: `None` compiles as a bind value
but writes SQL `NULL` and may fail at runtime for a `NOT NULL` column. Use a
non-optional Rust input type when missing values are invalid, and test the
schema constraint against the database.

In a filter, `owner_id = $1` with `None` matches no rows, not even those where
`owner_id` is `NULL`, and reports no error. Decide what `None` means in each
query: match the null rows (`IS NULL`, or a null-safe comparison such as
`IS NOT DISTINCT FROM` in Postgres, `IS` in SQLite or `<=>` in MySQL), leave the
filter out, or reject the input. Test the query with a value and with `None`.

## Dynamic Queries

Prefer static checked queries for a small, fixed number of query shapes.
Use `QueryBuilder` for genuinely variable SQL. Bind data with `push_bind`;
identifiers and keywords cannot be bound, so map them to fixed SQL fragments.
A request sort key should be parsed into a closed enum before reaching SQL.
`QueryBuilder` queries are not compile-time checked; test their branches
against the database.

```rust
use sqlx::{PgPool, Postgres, QueryBuilder};

enum Sort {
    CreatedAt,
    Title,
}

#[derive(Debug, thiserror::Error)]
enum ReadError {
    #[error("could not list account orders")]
    Storage(#[from] sqlx::Error),
}

async fn list_order_ids(pool: &PgPool, account_id: i64, sort: Sort) -> Result<Vec<i64>, ReadError> {
    // The Sort variants are the complete allow-list of ORDER BY columns.
    let column = match sort {
        Sort::CreatedAt => "created_at",
        Sort::Title => "title",
    };
    let mut query = QueryBuilder::<Postgres>::new("SELECT id FROM orders WHERE account_id = ");
    query
        .push_bind(account_id)
        .push(" ORDER BY ")
        .push(column)
        .push(", id LIMIT ")
        .push_bind(50_i64);
    Ok(query.build_query_scalar().fetch_all(pool).await?)
}
```

## Transactions

Start the transaction at the boundary that owns the atomic write. Pass the
same connection to every participating query. Use `&mut *tx` where SQLx needs
an executor; `&mut tx` coerces to `&mut PgConnection` when a helper names that
type. Do not let helpers silently get their own connections from the pool.

```rust
use sqlx::{PgConnection, PgPool};

#[derive(Debug, thiserror::Error)]
enum WriteError {
    #[error("could not create order")]
    Storage(#[from] sqlx::Error),
}

async fn create_order(pool: &PgPool, account_id: i64) -> Result<i64, WriteError> {
    let mut tx = pool.begin().await?;
    let order_id = sqlx::query_scalar("INSERT INTO orders (account_id) VALUES ($1) RETURNING id")
        .bind(account_id)
        .fetch_one(&mut *tx)
        .await?;
    insert_order_event(&mut tx, order_id).await?;
    tx.commit().await?;
    Ok(order_id)
}

async fn insert_order_event(conn: &mut PgConnection, order_id: i64) -> Result<(), sqlx::Error> {
    sqlx::query("INSERT INTO order_events (order_id, kind) VALUES ($1, 'created')")
        .bind(order_id)
        .execute(conn)
        .await?;
    Ok(())
}
```

If a query fails, `?` exits and dropping the transaction initiates rollback.
Use `rollback().await` if the caller needs to observe rollback errors. Keep
the transaction short. If an event must be delivered to another service, write
it to an outbox in the transaction and let a separate worker deliver it after
commit; a remote call is not rolled back with SQL.

## Repositories

Follow the layers already in the project. If there are none, put SQL and row
mapping in a repository module and let the handler call a function or service.
Return the shapes and typed errors that callers need. Use a repository trait
only when the project already uses one for that boundary or needs a fake for
a caller test. A fake cannot verify queries or replace database tests.

## Database Errors

- Use `fetch_optional` for an ordinary missing row or map `Error::RowNotFound`
  from `fetch_one` to the project's not-found error when that is meaningful.
- Inspect `error.as_database_error()` and `is_unique_violation()` to recognize
  a unique-key violation. Check the constraint if distinct violations have
  different meanings. Avoid matching localized error text.
- Preserve the original `sqlx::Error` as the source for unexpected errors.
  Translate error kinds for callers; do not send the database's explanation
  or constraint details to clients.

## Migrations

Use `sqlx migrate add <name>` to add a forward migration. Leave applied
migration files and their checksums alone; fix a mistake in a new migration.
Apply migrations to a database the project designates for development or CI
before testing queries against it. Deploy schema changes in an order that
keeps old and new binaries working during a rolling release.

If the project embeds migrations, use `sqlx::migrate!()` for its migrator and
call `.run(&pool).await` from the project's migration entry point. Keep the
migration directory in the project's build inputs so new files are included
when a binary is rebuilt. Do not mix migration work into request handlers.

## Offline Builds

Generate the cache against a database with current migrations applied. Set
`DATABASE_URL` for preparation and leave the generated `.sqlx` files with the
change. Use `-- --all-targets` when checked queries are in tests or examples;
include the feature flags for conditional queries the project builds.

```bash
# Single crate with checked queries in test targets
cargo sqlx prepare -- --all-targets
# Workspace (run from its root)
cargo sqlx prepare --workspace -- --all-targets
# Check cached metadata against the migrated database in CI
cargo sqlx prepare --workspace --check -- --all-targets
# Compile using only cached query metadata, even if DATABASE_URL is set
SQLX_OFFLINE=true cargo check --locked
```

Offline mode changes compile-time checks. It does not configure a runtime
pool or avoid the need for a database when running integration tests.

## Testing

Use `#[sqlx::test]` to give each test a fresh database. Postgres and MySQL
require `DATABASE_URL` with permission to provision test databases; use a
dedicated test server. SQLite does not require `DATABASE_URL`. Prefer real
migrations for repository tests; `migrations = false` is useful for focused
tests with their own small schema. Run backend-specific queries against the
same backend as production, even if a simple example works on SQLite.

```rust
#[sqlx::test(migrations = false)]
async fn rolls_back_dropped_transaction(pool: sqlx::SqlitePool) -> sqlx::Result<()> {
    use sqlx::Connection;

    let mut conn = pool.acquire().await?;
    sqlx::query("CREATE TABLE orders (id INTEGER PRIMARY KEY)")
        .execute(&mut *conn)
        .await?;

    {
        let mut tx = conn.begin().await?;
        sqlx::query("INSERT INTO orders (id) VALUES (?)")
            .bind(7_i64)
            .execute(&mut *tx)
            .await?;
        let id: i64 = sqlx::query_scalar("SELECT id FROM orders")
            .fetch_one(&mut *tx)
            .await?;
        assert_eq!(id, 7);
    }

    // Reuse the same connection: a different connection cannot see an uncommitted insert.
    let count: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM orders")
        .fetch_one(&mut *conn)
        .await?;
    assert_eq!(count, 0);
    Ok(())
}
```

## Moving from 0.8 to 0.9

- `query*()` functions accept `&'static str` or `AssertSqlSafe`. Prefer static
  queries or `QueryBuilder` with binds; do not wrap an arbitrary runtime string
  to recover the old API. If a wrapper is necessary, name the fixed allow-list
  for every dynamic fragment in a comment.
- Combined features such as `runtime-tokio-native-tls` are gone. Use separate
  `runtime-tokio` and `tls-native-tls` (or the chosen `tls-rustls-*`) features.
- SQLx 0.9 requires Rust 1.94. Confirm that the project's minimum Rust version
  and pinned toolchain support the upgrade before changing the dependency.

## Common Mistakes

| Mistake | Change it to |
| --- | --- |
| Put a search term or sort string directly into SQL | Bind values; select identifiers from a fixed enum |
| Run the second write through the pool during a transaction | Use the same transaction connection for both writes |
| Check `fetch_one` as a uniqueness guarantee | Enforce the constraint in the schema |
| Compare a nullable column with `=` and an optional bind | Use a null-safe comparison or a separate query for `None` |
| Fix an applied migration or hand-edit `.sqlx` | Add a migration and regenerate metadata against the updated schema |
