---
name: "rust-developer:tokio-patterns"
description: Guides async Rust with Tokio, covering tasks, channels, cancellation, timeouts, blocking work and graceful shutdown. Activates when writing or reviewing async code that uses Tokio.
allowed-tools: Read, Grep, Glob, Bash(cargo:*), Bash(make:*), Bash(just:*)
---

# Tokio Patterns

<HARD-RULES>
These rules are NON-NEGOTIABLE. Violating any of them is a bug.

- NEVER block a runtime worker: no `std::thread::sleep`, blocking file or network I/O, or long CPU loops in async code — use Tokio's API, `spawn_blocking`, or a dedicated thread for long-running work
- NEVER hold a `std::sync` or `parking_lot` guard across an `.await` — narrow its scope first; use `tokio::sync::Mutex` only when the guard must live across an `.await`
- NEVER hold the guard of a `tracing` span (`Span::enter()`, `entered()`) across an `.await` — it can compile, but other tasks' events land in the wrong span; use `.instrument(span)` or `#[instrument]`
- ALWAYS call `flush().await` after the last write to a `tokio::io::BufWriter` or `tokio::fs::File` and propagate its error — on drop the first discards its buffer, and the second may still be writing and hides a failure
- NEVER detach a task whose failure matters — await its `JoinHandle` or drain its `JoinSet` and handle the `JoinError`; with `TaskTracker`, retain and await the handles returned by `spawn` or explicitly propagate task failures another way
- ALWAYS give a long-running task a stop signal (`CancellationToken` or a watch channel) and wait for it to finish at shutdown
- ALWAYS put a timeout on calls to other services
- ALWAYS bound channels and fan-out (`mpsc::channel(n)`, `Semaphore`, a capped `JoinSet`) — `unbounded_channel` needs a comment that says what bounds it
- NEVER put a future that is not cancellation safe directly in a `select!` loop (`read_exact`, `read_to_end`, `write_all`, a lock, a multi-step operation) — pin it outside the loop or move it to its own task
- NEVER call `block_on` or create a runtime inside async code
- NEVER start a runtime in a library crate, and enable there only the Tokio features the crate uses
</HARD-RULES>

Checked against Tokio 1.55. When the project's Cargo.lock has another incompatible version, follow that version's API and keep the rules.

## Runtime Setup

Put runtime setup at the binary entry point. Use `#[tokio::main]` for a service
with Tokio's `macros` and `rt-multi-thread` features. For a simple tool that
needs concurrent I/O but no parallel execution of async tasks, use `macros`
and `rt` with the current-thread runtime:

```rust,ignore
#[tokio::main(flavor = "current_thread")]
async fn main() -> anyhow::Result<()> {
    run_command().await
}
```

A library exposes async functions and lets the caller drive them. Use the
project's existing module boundaries; runtime setup does not belong in a
repository, service method, or handler. A synchronous binary that builds a
runtime explicitly calls `block_on` at the outer boundary only.

## Choosing Concurrency

| Tool | Use when | What to watch |
| --- | --- | --- |
| `join!` | A fixed set of independent operations must all finish | Runs in one task; inspect each result |
| `try_join!` | A fixed set of fallible operations can stop at the first error | Unfinished futures are dropped on error; already-applied effects remain |
| `JoinSet` | A variable set of owned tasks needs supervision | Cap the set by joining before spawning more; handle both join and task errors |
| `spawn` | A task needs independent scheduling or outlives the immediate call | Give it owned state, keep its handle, and decide who shuts it down |
| Stream with `buffer_unordered(n)` | Input is already a stream and at most `n` operations should be in flight | Output is in completion order; use `buffered(n)` if input order matters |

Prefer in-task concurrency when work can borrow from the caller and has the
same lifetime. Neither `join!` nor `select!` makes CPU work parallel. When
using a semaphore to limit fan-out, acquire a permit before spawning, not
inside thousands of queued tasks. A cap on active work does not by itself cap
a separate input queue.

## Shared State

Use a synchronous mutex for short, low-contention operations on in-memory
state. Copy the value you need (or take ownership) in a lexical block so the
guard is gone before I/O:

```rust,ignore
let next = {
    let mut pending = pending.lock().map_err(|_| WorkerError::Poisoned)?;
    pending.pop_front()
};
if let Some(job) = next {
    dispatch(job).await?;
}
```

For shared I/O with one natural owner, run an actor: it owns the connection,
receives commands from a bounded `mpsc` channel, and replies on a `oneshot`
attached to each command. Callers await capacity or get an explicit overload
error. A dropped reply receiver means the caller stopped waiting; it does
not undo a command the actor already started. Use an async mutex only when
one operation must retain exclusive access across an await and ownership
through a single task is not a better fit.

## Channels

| Channel | Use it for | Consumer behavior |
| --- | --- | --- |
| `mpsc` | Work requests from many senders to one owner | Bounded `send().await` waits for capacity; `recv()` returns `None` after closure and draining |
| `oneshot` | One result or acknowledgement | A dropped sender reports an error to the receiver |
| `broadcast` | Events delivered to multiple interested tasks | A late or slow receiver may miss events; handle `Lagged` by resyncing or failing explicitly |
| `watch` | Latest configuration, health state, or shutdown flag | Intermediate updates may be coalesced; read with `borrow_and_update()` after `changed()` in a loop |

Choose a capacity from the amount of work the consumer can absorb and the
cost of holding a queued message. Decide separately whether to wait, reject,
or shed when the channel fills. Do not retain a `watch` borrow across an await.

## Cancellation and Shutdown

Stop accepting new work, close the tracker, signal cancellation, and wait
within a grace period. `TaskTracker::close()` lets `wait()` complete once the
tracker is empty; it does not prevent new spawns. `wait()` reports that work
exited, not whether it succeeded. Retain the handles (or supervise and
propagate results separately). If an unexpected exit should stop the service,
monitor its handle while serving rather than waiting until shutdown to see it.

This supervisor owns one tracked async worker. It uses `tokio-util` with `rt`.
The worker decides how to finish in-flight work and flush before returning.
The grace period covers the wait and the join. On expiry, abort the worker
and give the final join a separate, short timeout. Report any panic observed
during that interval. Treat `Deadline` as failed shutdown: the worker may
still be running.

```rust
use std::time::Duration;
use tokio::task::{JoinError, JoinHandle};
use tokio::time::timeout;
use tokio_util::{sync::CancellationToken, task::TaskTracker};

const ABORT_GRACE: Duration = Duration::from_millis(100);

#[derive(Debug, thiserror::Error)]
enum ShutdownError {
    #[error("worker did not stop within the grace period")]
    Deadline,
    #[error("worker could not be joined")]
    Worker(#[source] JoinError),
}

async fn shutdown<T>(
    tracker: TaskTracker,
    stop: CancellationToken,
    mut worker: JoinHandle<T>,
    grace: Duration,
) -> Result<T, ShutdownError> {
    tracker.close();
    stop.cancel();

    match timeout(grace, async {
        tracker.wait().await;
        (&mut worker).await
    })
    .await
    {
        Ok(result) => result.map_err(ShutdownError::Worker),
        Err(_) => {
            worker.abort();
            match timeout(ABORT_GRACE, worker).await {
                Ok(Err(error)) if error.is_panic() => Err(ShutdownError::Worker(error)),
                _ => Err(ShutdownError::Deadline),
            }
        }
    }
}

#[tokio::test(start_paused = true)]
async fn stops_workers_on_shutdown() {
    let tracker = TaskTracker::new();
    let stop = CancellationToken::new();
    let worker_stop = stop.clone();
    let worker = tracker.spawn(async move {
        worker_stop.cancelled().await;
        tokio::time::sleep(Duration::from_millis(5)).await;
        "flushed"
    });

    let result = shutdown(tracker, stop, worker, Duration::from_secs(1)).await;
    assert_eq!(result.expect("worker finishes flushing"), "flushed");
}

#[tokio::test(start_paused = true)]
async fn observes_worker_panic_on_shutdown() {
    let tracker = TaskTracker::new();
    let stop = CancellationToken::new();
    let worker_stop = stop.clone();
    let worker: JoinHandle<()> = tracker.spawn(async move {
        worker_stop.cancelled().await;
        panic!("worker failed during shutdown");
    });

    let result = shutdown(tracker, stop, worker, Duration::from_secs(1)).await;
    assert!(matches!(result, Err(ShutdownError::Worker(error)) if error.is_panic()));
}
```

With multiple workers, join each one and report failures without dropping the
remaining handles on the first error. A task may return its own error as well
as fail to join; handle both. Abort takes effect when the async task yields and
cannot stop a blocking operation that has already started. The timeout bounds
the supervisor's wait, not the worker's lifetime, and the supervisor must
still be able to run.
Returning from `#[tokio::main]` still drops the runtime, which can wait
indefinitely for blocking work that has already started; if the process must
exit after `Deadline`, build the runtime in a synchronous `main` and use
`Runtime::shutdown_timeout` to bound the additional wait, or exit the process
explicitly.

## `select!` and Cancellation Safety

A losing branch's future is dropped unless the caller keeps it. In a loop,
dropping and recreating an incomplete operation must not lose work or state.
The Tokio `select!` documentation gives these examples:

- **Safe:** `mpsc` and `broadcast` receiver `recv`, `watch::Receiver::changed`,
  TCP and Unix listener `accept`, Unix signal `recv`, async `read`, `read_buf`,
  `write`, `write_buf`, and stream `next`.
- **Can lose partial I/O:** `read_exact`, `read_to_end`, `read_to_string`, and
  `write_all`. Retain the future or make progress explicit in the caller.
- **Can lose a place in the fairness queue:** `Mutex::lock`, `RwLock::read` and
  `write`, `Semaphore::acquire`, and `Notify::notified`.

Audit custom operations at every await. Pin an operation outside the loop
and poll it by `&mut`; once it completes, exit the loop or stop polling it.
If you need to abandon partial I/O entirely, discard the connection rather
than reuse a stream in an unknown protocol state.

By default, branch polling starts in a randomized order. `biased;` polls in
source order. If you choose it, put shutdown before a continuously ready
stream and handle closed inputs so they do not spin or starve other branches.

## Tracing Across Tasks

Attach a span to the future rather than entering it. The span is then entered
at every poll and left at every yield. `Span::in_scope` is for synchronous
code only.

```rust
use tracing::{Instrument, info, info_span};

async fn load_order(request_id: u64) {
    let span = info_span!("load_order", request_id);
    async {
        info!("loading");
        tokio::task::yield_now().await;
        info!("loaded");
    }
    .instrument(span)
    .await;
}
```

A spawned task does not inherit the current span. Attach it explicitly when
the task belongs to the request:

```rust,ignore
let worker = tokio::spawn(send_receipt(order).in_current_span());
```

`#[instrument]` records every argument by default. Use `skip_all` and name the
safe fields, such as `#[instrument(skip_all, fields(order_id = %order.id))]`.

## Timeouts and Retries

Set a timeout on each remote call and keep attempts within the caller's total
budget. A timeout drops the operation's future; it cannot tell you whether the
remote side applied the request. Retry only transient failures of idempotent
operations, or requests protected by a service-supported idempotency key.
Cap attempts and use increasing, capped backoff with jitter. Do not retry
validation failures or start a fresh retry budget at each layer.

Awaiting a spawned task is different from awaiting its operation inline:
`timeout` around an owned `JoinHandle` can detach the task on expiry. Keep
and poll the handle by mutable reference if you still need to join or abort it.

## Blocking Work

Use `tokio::fs` and Tokio networking for supported I/O. Put short synchronous
calls in `spawn_blocking` and await the join plus the operation result. Bound
the blocking work you submit, especially CPU-heavy work; a permit should be
owned by the closure so it is held until the blocking work really ends. Put
long-running loops on a dedicated thread with a stop signal and join it from
outside the async worker pool. Do not assume a timeout stops a running closure.

A successful `write_all` does not mean that the bytes were delivered: a
`BufWriter` may still hold them, and a `tokio::fs::File` may still be writing in
the background. `flush().await` finishes the write and returns its error. Call
`File::sync_all` as well when the data must survive a crash.

## Testing

- Use `#[tokio::test]` for ordinary async tests and the `test-util` feature with
  `#[tokio::test(start_paused = true)]` for deadlines or retry backoff.
- Use `#[tokio::test(flavor = "multi_thread")]` when behavior under parallel
  scheduling matters. Coordinate tasks with channels or a barrier, not sleeps.
- Verify a visible shutdown effect (a drained queue, completed flush, or
  released resource) and separately check that task failures reach the owner.

## Common Mistakes

| Mistake | Change it to |
| --- | --- |
| Hold a synchronous lock while sending over the network | Extract the data in a short scope before awaiting |
| Spawn one task per input and discard the handles | Limit in-flight work and join every task |
| Treat `TaskTracker::wait()` as success | Inspect worker results or receive explicit failure reports |
| Restart `write_all` on each unrelated event | Retain the future or move writing to an owned task |
| Time out a write and automatically repeat it | Retry only with known idempotency and a bounded budget |
| Enter a span at the top of an async function | Attach it with `.instrument(span)` or `#[instrument]` |
