---
name: "rust-developer:axum-patterns"
description: Enforces Axum patterns for routers, extractors, state, error responses, middleware, graceful shutdown and handler tests. Activates when working with Axum routes, handlers, or middleware.
allowed-tools: Read, Grep, Glob, Bash(cargo:*), Bash(make:*), Bash(just:*)
---

# Axum Patterns

<HARD-RULES>
These rules are NON-NEGOTIABLE. Violating any of them is a bug.

- ALWAYS write path parameters as `/{id}` and `/{*rest}` — the `/:id` and `/*rest` syntax of Axum 0.7 panics when the router is built
- ALWAYS put the one extractor that consumes the body (`Json`, `Form`, `Bytes`, `String`, `Request`) last
- ALWAYS share application state with `State<AppState>` — NEVER with `Extension`, which fails at run time when the layer is missing
- NEVER put SQL or business rules in a handler — it extracts, calls a function or service, and maps the result
- ALWAYS return `Result<_, AppError>` from a fallible handler, where `AppError` implements `IntoResponse`
- NEVER send the text of an internal error (`sqlx::Error`, `anyhow::Error`, a file path) to the client — log it and return a generic message
- NEVER use `unwrap()` or `expect()` in a handler, extractor or middleware
- NEVER return a database row or domain type as the response body when it has fields the client must not see — use a response struct
- ALWAYS build the application in a function that returns `Router`, so tests can call it without a socket
- NEVER use `CorsLayer::permissive()` or `very_permissive()` in production, and ALWAYS read allowed origins from configuration
- ALWAYS set a request timeout, a header read timeout for untrusted clients, and a deadline for graceful shutdown
- NEVER raise or disable the 2 MB default body limit for the whole application — change it on the route that needs it
</HARD-RULES>

Checked against Axum 0.8.9. When the project's Cargo.lock has another incompatible version, follow that version's API and keep the rules.

## Application Structure

Follow the project's existing layers. If there are none, have the handler
call a function or service and keep SQL in a repository module. Initialize
dependencies once and pass them to `app(state) -> Router`. Keep configuration,
listener setup, and signal handling out of that builder.

## State

Give `AppState` `#[derive(Clone)]` and store cheap-to-clone handles, such as
pools and `Arc`-backed services. Extract the full state with `State<AppState>`
or implement `FromRef<AppState>` for a substate. Request extensions belong to
individual requests (for example, an identity already verified by middleware).

## Routes

- Use `nest` to put a group under a common prefix and `merge` to combine
  routers at the same level. Routers you combine must agree on their state type.
- `Router<AppState>` needs an `AppState`; call `.with_state(state)` to supply
  it and return a ready-to-serve `Router`.
- Use `fallback` for an unmatched path. Configure a method-not-allowed
  fallback separately if the API needs a custom `405` response.
- Use `/{id}` for one segment and `/{*rest}` at the end of a route to capture
  the rest. Test `/prefix` separately when the wildcard should cover it too.

## Extractors

Use `FromRequestParts` for path, query, headers, or state, leaving the body
available for the last argument. In Axum 0.8, implement it with `async fn`
directly, without `#[async_trait]`. Delegate credential verification to the
application's existing verifier rather than trusting a client-supplied identity.

```rust
use axum::{
    extract::FromRequestParts,
    http::{StatusCode, header, request::Parts},
};

#[derive(Clone)]
struct AppState {
    verify_bearer: fn(&str) -> Option<CurrentUser>,
}

struct CurrentUser {
    id: u64,
}

type Unauthorized = (StatusCode, [(header::HeaderName, &'static str); 1]);

impl FromRequestParts<AppState> for CurrentUser {
    type Rejection = Unauthorized;

    async fn from_request_parts(
        parts: &mut Parts,
        state: &AppState,
    ) -> Result<Self, Self::Rejection> {
        parts
            .headers
            .get(header::AUTHORIZATION)
            .and_then(|value| value.to_str().ok()) // Malformed headers are invalid credentials.
            .and_then(|value| value.split_once(' '))
            .filter(|(scheme, token)| scheme.eq_ignore_ascii_case("bearer") && !token.is_empty())
            .and_then(|(_, token)| (state.verify_bearer)(token))
            .ok_or((
                StatusCode::UNAUTHORIZED,
                [(header::WWW_AUTHENTICATE, "Bearer")],
            ))
    }
}
```

Keep authorization (whether this user may act on this resource) separate
from authentication. Do not log the header or token. If verification needs a
network call, use the project's async client with a timeout and distinguish
an unavailable verifier from an invalid credential.

## Request Validation

Deserialize into a request type for the endpoint. Extraction handles the
wire shape (for example, JSON syntax and field types); enforce business
constraints in the called function or service. Map extractor rejections to
safe responses when the project standardizes error bodies: accept, for
example, `Result<Json<CreateOrder>, JsonRejection>` as the last argument and
map its rejection without echoing raw input.

Use `DefaultBodyLimit::max(n)` on the specific route. The 2 MB default applies
to extractors such as `Bytes`, `String`, `Json` and `Form`, not raw body
streams. Limit streaming uploads separately.

## Error Responses

Map service or domain errors to `AppError` at the HTTP boundary. Give clients
a stable code and status. Log the full error chain without secrets; keep paths,
SQL values, and error source chains out of responses. With `anyhow::Error`,
`%error` logs only the outermost context; `{error:#}` includes the causes.

A cause can quote the input it rejected: a `serde_json` type error prints the
value. Log the full chain only for errors whose causes are safe to log. When the
failed operation handled credentials or request data, give the error its own
variant and log only the operation and safe details, as `PaymentReply` does here.

```rust
use axum::{
    Json,
    http::StatusCode,
    response::{IntoResponse, Response},
};
use serde::Serialize;

// No `Debug`: the text of a `PaymentReply` error can hold the rejected input.
enum AppError {
    InvalidOrder,
    OrderNotFound,
    /// The payment service sent an unreadable body, which this error can quote.
    PaymentReply(serde_json::Error),
    /// Every cause must be safe to log.
    Internal(anyhow::Error),
}

#[derive(Serialize)]
struct ErrorBody {
    code: &'static str,
}

impl IntoResponse for AppError {
    fn into_response(self) -> Response {
        let (status, code) = match self {
            Self::InvalidOrder => (StatusCode::UNPROCESSABLE_ENTITY, "invalid_order"),
            Self::OrderNotFound => (StatusCode::NOT_FOUND, "order_not_found"),
            Self::PaymentReply(error) => {
                tracing::error!(
                    kind = ?error.classify(),
                    line = error.line(),
                    column = error.column(),
                    "could not read the payment reply"
                );
                (StatusCode::BAD_GATEWAY, "payment_unavailable")
            }
            Self::Internal(error) => {
                tracing::error!(error = %format_args!("{error:#}"), "order request failed");
                (StatusCode::INTERNAL_SERVER_ERROR, "internal_error")
            }
        };
        (status, Json(ErrorBody { code })).into_response()
    }
}
```

When `Json` cannot serialize its value, it answers `500` with the serializer's
message. In `(StatusCode::CREATED, Json(value))` the tuple's status replaces that
`500`, so the client gets a `201` with an error text. Use the tuple for response
structs that always serialize. For a value that can fail, such as a map with
non-string keys or a custom `Serialize`, call `serde_json::to_vec` first and map
its error to a variant that logs only safe details, like `PaymentReply` above,
and answers a generic `500`. Then return the bytes with their content type,
because plain bytes are sent as `application/octet-stream`:

```rust,ignore
let body = serde_json::to_vec(&totals).map_err(AppError::ResponseEncoding)?;
Ok((StatusCode::CREATED, [(header::CONTENT_TYPE, "application/json")], body))
```

## Middleware

- Use `from_fn_with_state` when middleware needs dependencies and extract
  them with `State`. It can return a response before running `Next`.
- `ServiceBuilder` runs layers on requests from top to bottom. With repeated
  `.layer(...)` calls, the last layer wraps the preceding ones and runs first
  on requests. Responses travel in reverse order.
- `Router::layer` applies only to routes and fallbacks already added. Use
  `route_layer` after declaring protected routes so authorization does not
  turn an unknown path into a `401` or `403`.
- Build CORS from an explicit list of configured origins and allow only the
  needed methods and headers. Test preflight requests as well as requests
  from allowed and disallowed origins; CORS does not replace authorization.

## Serving and Shutdown

Bind a configured address and drain connections on Ctrl+C or SIGTERM, up
to a configured deadline. `TimeoutLayer::with_status_code` (`tower-http`
feature `timeout`) returns an HTTP response with the configured status on
timeout, not a Tower error. It runs only after the request headers have
been parsed, so it cannot enforce a header read timeout.

For untrusted traffic, use the `axum::serve` example behind a reverse
proxy that enforces a header read timeout and cannot be bypassed. To serve
that traffic directly, use a `hyper-util` server loop and configure its
HTTP/1 builder with `http1().timer(TokioTimer::new()).header_read_timeout(...)`.

```rust
use axum::{Router, http::StatusCode};
use std::{io, net::SocketAddr, time::Duration};
use tokio::{net::TcpListener, signal};
use tower_http::timeout::TimeoutLayer;

async fn serve(
    app: Router,
    address: SocketAddr,
    request_timeout: Duration,
    drain_timeout: Duration,
) -> io::Result<()> {
    #[cfg(unix)]
    let mut terminate = signal::unix::signal(signal::unix::SignalKind::terminate())?;
    let ctrl_c = async {
        if let Err(error) = signal::ctrl_c().await {
            tracing::error!(%error, "could not listen for Ctrl+C; stopping server");
        }
    };
    #[cfg(unix)]
    let shutdown = async move {
        tokio::select! {
            () = ctrl_c => {},
            _ = terminate.recv() => {},
        }
    };
    #[cfg(not(unix))]
    let shutdown = ctrl_c;

    let listener = TcpListener::bind(address).await?;
    let app = app.layer(TimeoutLayer::with_status_code(
        StatusCode::REQUEST_TIMEOUT,
        request_timeout,
    ));
    let (draining, drain_started) = tokio::sync::oneshot::channel::<()>();
    let server = axum::serve(listener, app).with_graceful_shutdown(async move {
        shutdown.await;
        // The receiver is gone only when we are no longer waiting for the server.
        let _ = draining.send(());
    });
    let drain_deadline = async move {
        // If the signal task exits without sending, Axum also begins shutdown.
        let _ = drain_started.await;
        tokio::time::sleep(drain_timeout).await;
    };
    tokio::select! {
        result = std::future::IntoFuture::into_future(server) => result,
        () = drain_deadline => {
            Err(io::Error::new(io::ErrorKind::TimedOut, "connections did not drain"))
        }
    }
}
```

If the drain deadline expires, let the `TimedOut` error reach the process
entry point so the runtime shuts down. Dropping the server future alone
does not stop Axum's spawned connection tasks.

A request timeout does not stop detached work or bound an already returned
streaming body. Give downstream calls and background workers their own
budgets, and coordinate their shutdown with the HTTP server's drain policy.

## Testing

Call `tower::ServiceExt::oneshot` (`tower` feature `util`) on a fresh router.
Collect the body with `http_body_util::BodyExt`; assert status and public
fields. Use the real database in separate tests for SQL behavior.

```rust
use axum::{
    Json, Router,
    extract::State,
    http::StatusCode,
    response::{IntoResponse, Response},
    routing::post,
};
use serde::{Deserialize, Serialize};
use std::sync::{Arc, Mutex};

#[derive(Default)]
struct Orders(Mutex<Vec<u32>>);

impl Orders {
    fn create(&self, quantity: u32) -> Result<usize, OrderError> {
        if quantity == 0 {
            return Err(OrderError::InvalidQuantity);
        }
        let mut orders = self.0.lock().map_err(|_| OrderError::Unavailable)?;
        orders.push(quantity);
        Ok(orders.len())
    }
}

#[derive(Clone, Default)]
struct AppState(Arc<Orders>);

#[derive(Deserialize)]
struct CreateOrder {
    quantity: u32,
}

#[derive(Serialize)]
struct CreatedOrder {
    id: usize,
}

enum OrderError {
    InvalidQuantity,
    Unavailable,
}
struct AppError(OrderError);

impl IntoResponse for AppError {
    fn into_response(self) -> Response {
        match self.0 {
            OrderError::InvalidQuantity => StatusCode::UNPROCESSABLE_ENTITY.into_response(),
            OrderError::Unavailable => {
                tracing::error!("order store lock poisoned");
                StatusCode::INTERNAL_SERVER_ERROR.into_response()
            }
        }
    }
}

async fn create_order(
    State(state): State<AppState>,
    Json(input): Json<CreateOrder>,
) -> Result<(StatusCode, Json<CreatedOrder>), AppError> {
    let id = state.0.create(input.quantity).map_err(AppError)?;
    Ok((StatusCode::CREATED, Json(CreatedOrder { id })))
}

fn app(state: AppState) -> Router {
    Router::new()
        .route("/orders", post(create_order))
        .with_state(state)
}

#[tokio::test]
async fn returns_created_order() -> anyhow::Result<()> {
    use axum::{
        body::Body,
        http::{Request, header},
    };
    use http_body_util::BodyExt;
    use tower::ServiceExt;

    let request = Request::post("/orders")
        .header(header::CONTENT_TYPE, "application/json")
        .body(Body::from(r#"{"quantity":2}"#))?;
    let response = app(AppState::default()).oneshot(request).await?;
    assert_eq!(response.status(), StatusCode::CREATED);
    let bytes = response.into_body().collect().await?.to_bytes();
    assert_eq!(
        serde_json::from_slice::<serde_json::Value>(&bytes)?,
        serde_json::json!({"id": 1})
    );
    Ok(())
}
```

## Debugging Handler Errors

Use `#[axum::debug_handler]` (feature `macros`) to diagnose a missing `Handler`
implementation. Check extractor order, state types, and non-`Send` guards
held across an await.

## Common Mistakes

| Mistake | Change it to |
| --- | --- |
| Reuse Axum 0.7 path syntax | Register `/{id}` and test the route |
| Apply authorization to the whole router | Protect matched routes with `route_layer` |
| Return raw database errors or records | Map errors and serialize an explicit response type |
| Add a huge global upload limit | Set a limit on the upload route only |
| Pair a success status with a `Json` value that may not serialize | Serialize first and map the failure to `AppError` |
