# Eval lifecycle hooks and trace readiness

```text
before_eval
  for each row and trial:
    before_task → task → flush → before_score → scorers and classifiers
    after_row
after_eval
```

`lifecycle_hooks` configures callbacks at the named stages. The flush exports spans written by the eval process. A `before_score` callback can also wait for spans or attachments that a scorer reads from the server.

## Lifecycle

SDKs MUST expose an ordered list of `EvalLifecycleHook` objects through `lifecycle_hooks` or its language equivalent. Omitted methods MUST be no-ops, including methods added in future versions. An absent or empty list registers no callbacks.

The SDK MUST call and await callbacks in registration order within each stage. Callbacks MAY be synchronous or asynchronous where the language supports both. Returns carry no result. Rows and trials MAY run concurrently under the eval's concurrency limits. Each trial MUST have isolated state. The same hook object can receive concurrent calls.

| Callback | When it runs | On failure |
| --- | --- | --- |
| `before_eval` | Once after configuration and parameters resolve, before scheduling rows. | Stop this stage and fail the eval. Run `after_eval`. |
| `before_task` | Once per started trial with its row span active, before calling the task. | Stop this stage and fail the trial. Run `after_row`. |
| `before_score` | Once per successful task, after the flush and before any scorer or classifier starts. | Stop this stage and fail the trial. Run `after_row`. A failed flush fails the trial before any `before_score` callback runs. |
| `after_row` | Once per started trial, after scoring or an earlier failure, before closing its span and reporting completion. | Attempt every callback. Fail the trial if it was successful and preserve any scores it already produced. |
| `after_eval` | Once after started trials and their cleanup settle, before reporting completion. Also runs if `before_eval` failed. | Attempt every callback. Fail the eval if it was successful. |

Errors in `before_task` or the readiness stage MUST prevent scorers, classifiers, and fallback score handlers from running for that trial. Existing handlers still apply to task and scorer errors. SDKs MUST report the failing stage and cause, keeping the original error primary if cleanup also fails. The eval's existing row failure policy controls whether other rows continue. If the SDK receives a cancellation request, it MUST stop starting work and attempt cleanup for started scopes within the shutdown budget.

### Callback context

Each callback MUST receive one read-only context. It MAY log diagnostics on the row span and use the readiness helpers. It MUST preserve the eval payload, score results, span identity, and trace routing.

```typescript
type Completion = void | Promise<void>;
type EvalContext = Readonly<{
  name: string;
  parameters?: ResolvedParameters;
  cancellation?: CancellationSignal;
}>;
type RowContext = EvalContext & Readonly<{
  input: unknown;
  expected?: unknown;
  metadata: Readonly<Record<string, unknown>>;
  tags: readonly string[];
  span: EvalRowSpan;
  trace: TraceReader | null;
  trialIndex?: number;
}>;
type EvalLifecycleHook = {
  beforeEval?(context: EvalContext): Completion;
  beforeTask?(context: RowContext): Completion;
  beforeScore?(context: RowContext & { readonly output: unknown }): Completion;
  afterRow?(context: RowContext & { readonly outcome: RowOutcome }): Completion;
  afterEval?(context: EvalContext & { readonly outcome: EvalOutcome }): Completion;
};
```

- The row context is separate from the task hooks object. After the task succeeds, the SDK MUST expose the effective expected value, metadata, and tags, including updates made through the task API. Metadata and tags default to empty. Expected is optional.
- `output` is present after a successful task, including when the value is null. `RowOutcome` carries any available output, scores, classifications, and error. `EvalOutcome` carries available row results or summary and the run error.
- Where supported, the SDK MUST supply resolved parameters and a zero-based trial index, including for a single trial.
- SDKs that expose eval cancellation MUST make it available to hooks through the context or the language's existing cancellation mechanism. SDKs without eval cancellation MAY omit the field.
- `span` is the row span or the SDK's no-op span. `trace` is scoped to the row's root and storage destination. It is null when a reader is unavailable. Server-side waits MUST support the SDK's traced destinations, including Playground logs if the SDK ships remote waits.

### Flush

After the task succeeds, the SDK MUST finish the task span, record output and effective metadata on the row span, and wait for export acknowledgement of the eval-owned records already queued for that trial. This applies with an empty hook list and with remote scorers. Trace-free trials skip the flush.

The SDK MUST use the trial's active exporters, including any eval-owned OpenTelemetry processor. It MAY combine flushes across trials if it preserves each trial's coverage, deadline, and error reporting. The default deadline is 30 seconds, capped by the eval deadline or cancellation. A queue drain alone does not satisfy the flush. The SDK MUST keep the row span open, and MUST NOT create a span for `before_score`. Hook diagnostics and external app exports are outside this flush.

## Wait helpers

Waits are opt-in and run inside `before_score`. SDKs MAY ship them independently or provide lifecycle hooks that call them. Each accepts `timeout_seconds` (default 30) and `poll_interval_seconds` (default 0.25). Durations MUST be finite and positive. Poll immediately, then wait between attempts. Reads, retries, and sleeps MUST share one monotonic deadline capped by any earlier row or eval deadline.

SDKs MUST enforce the deadline even without cancellation support. On cancellation, interrupt reads and sleeps where supported. If a read cannot be interrupted, bound it by the remaining timeout and discard its result when it returns. The SDK MUST NOT start another attempt or dispatch scoring after cancellation or timeout.

Invalid options, missing required capabilities or trace identity, explicit authorization failures, and permanent read errors MUST fail immediately. Transient errors MAY be retried. A timeout MUST report the helper, trace identity when available, and last usable observation if any.

For span reads, each attempt MUST query the exact trace and destination in real-time mode. Bypass local buffers and any span, thread, or response cache that could hide fresh data. Use consistent reads. Incomplete pagination MUST NOT count as proof of stability or transaction coverage. The first scoring read MUST bypass caches populated before the wait or use a qualifying snapshot.

### Wait for spans

`wait_for_spans(trace, filter, min_count=1)` returns the matching spans from the first usable read with at least `min_count` distinct span IDs. The filter MUST specify an exact name, span type, or both. When both are supplied, both MUST match. SDKs MAY expose additional native filters. The minimum MUST be a positive integer.

### Wait for idle

`wait_for_idle(trace, idle_seconds=5)` returns when a fresh read confirms the observed trace has stayed unchanged for the full idle window. Start the window at the first usable, nonempty snapshot. Reset it on an added, removed, or revised span or an unusable read. Compare complete snapshots using span IDs and revisions or content fingerprints. An app can still export after the window ends. Playground MUST keep this wait opt-in.

### Wait for transactions

`wait_for_xact(row_context, receipts=[])` returns when a usable trace read covers every receipt recorded for the trial and any receipts supplied to the call. It MUST reject an empty target or an incompatible destination. Successful waits add their requirements to the trial's scoring reads.

A receipt contains a transaction ID string and a storage destination (object type and ID). The SDK MUST keep IDs as strings and retain all receipts unless the platform guarantees a safe reduction for that destination.

1. **External writer.** Propagate the task's trace parent. Finish and export the required spans before returning their receipts to the task. Capture `x-bt-xact-id` from the HTTP OTLP response and associate it with its batch and destination. A missing ID or a rejected or partial export cannot prove coverage for missing writes.
2. **Task.** Register external receipts using `recordTraceWrite(receipt)` on task hooks or the active task context. The SDK MUST validate the destination and bind receipts to the current trial.
3. **Eval exporter.** Capture `xact_id` from each successful `/logs3` batch, or `x-bt-xact-id` for HTTP OTLP. Include relevant writes already acknowledged before the flush. No-write responses need no receipt. A transaction wait MUST fail if a required write has no usable receipt.
4. **Reader.** Use a platform predicate that verifies coverage of every receipt for the trace, including compacted or multi-source reads. A raw ID in `realtime_state` or `freshness_state` is insufficient. Exhausted real-time reads MUST NOT satisfy the wait. A blocking platform read MAY replace polling if it preserves scope, freshness, deadline, and cancellation.

### Wait for attachments

`wait_for_attachments(row_context, selector)` returns readable Braintrust-managed attachment references. It MUST accept exactly one selector.

| Selector | What the wait requires |
| --- | --- |
| `references` | A nonempty list of managed references or native attachment values that resolve to them. Every distinct reference MUST be readable. An authorized attachment reader can do this without a trace. |
| `span_filter` and optional `min_count` | Use the span filter above. Collect managed references nested in matching spans' input and output in each fresh snapshot. At least `min_count` distinct references MUST be present, and all references found in the qualifying snapshot MUST be readable. The minimum defaults to one and MUST be positive. |

Deduplicate by authorized organization and attachment key. Inline media does not count as a reference. Reject external references and arbitrary URLs in the explicit selector. Ignore them in the trace selector.

For each reference, the reader MUST resolve fresh metadata through the authorized attachment API. Retry pending status or a missing object for a valid, authorized reference within the deadline. Fail on a reported upload error or permanent failure. A `done` status MUST be paired with a successful download probe or an equivalent platform check of read access. The probe SHOULD request the first byte and close the response. The reader MAY refresh expired signed URLs within the deadline. This check uses the [managed attachment protocol](attachments.md#upload-flow) and MUST NOT fetch caller-provided URLs or log signed URLs or bytes.

Return only reference identities. Record those identities and any qualifying trace snapshot or read requirement for scoring. Readiness is checked at that point in time.

## Playground and hosted scorers

Runners MUST load hooks from the registered evaluator in the runner process. Preserve hook order when copying evaluator configuration or adding requested scorers. Report readiness failures through row progress and the final result.

When a trial uses a wait with hosted scoring, the SDK MUST obtain hosted preflight before dispatching any scorer or classifier. The preflight runs without executing scorer code or writing scores.

- Send the existing span parent and readiness requirements in reserved invocation metadata. The platform MUST bind them to the authorized row or trace and preserve them through hydration and preprocessing.
- For span, idle, and transaction waits, the hosted reader MUST use a qualifying snapshot or verify the required predicate, revisions, or receipt coverage on its own read.
- For attachment waits, the hosted reader MUST resolve and probe the selected references with its own authorized access. The platform MUST validate them against the invocation's organization and row or trace scope. Use fresh download authorization for subsequent reads.
- Treat failed or timed-out preflight as a `before_score` failure. If an invocation cannot honor preflight, it MUST fail without writing a score.

| Runner | Integration |
| --- | --- |
| Python SDK dev server | Preserve hooks when resolving the evaluator and adding remote scorers. Run the stage in the framework. Forward requirements in the scorer adapter. |
| Python and JS through `bt` | Preserve registered hooks, delegate to the SDK loop, and forward requirements in the CLI scorer wrappers. Incompatible versions MUST report unavailable requested functionality. |
| Go `evalrunner` | Carry hooks through option merging to the shared loop and requirements through the scorer adapter. |
| Java dev server | Carry hooks on the remote evaluator definition and apply the local lifecycle contract in the Playground loop. Scope reads to the Playground parent. |
| Ruby dev server | Preserve hooks when adding scorers and calling `Evaluator#run`. Apply the contract in the shared runner and scope reads to the Playground parent. |
| .NET | Apply the contract in the local builder and eval loop. |

## Language APIs

### Python

Both `Eval` and `EvalAsync` MUST accept the same `lifecycle_hooks` argument and forward it to the shared evaluator. Both MUST support `def` and `async def` hooks. Run synchronous hooks off the event loop with the active tracing context, and await each hook before advancing to the next phase.

`await EvalAsync(...)` MUST wait for row and eval cleanup before returning its result. Cancelling the awaiting task, setting `cancel_event`, or reaching the eval timeout MUST stop the run through the existing cancellation path. Propagate the entry point's cancellation or timeout after cleanup. An already-running synchronous hook can only stop cooperatively. The SDK MUST prevent it from advancing to scoring and keep its context valid until it exits.

```python
class WaitForApp(EvalLifecycleHook):
    async def before_score(self, ctx):
        await wait_for_spans(ctx.trace, filter={"name": "app.lookup"})

Eval("search", data=data, task=task, scores=[score],
     lifecycle_hooks=[WaitForApp()])

# In an async caller:
result = await EvalAsync("search", data=data, task=task, scores=[score],
                         lifecycle_hooks=[WaitForApp()])
```

The base class provides default no-ops. The SDK awaits async methods and supports regular synchronous methods.

For a scorer that reads files from the trace, the hook can wait for both discovery and download access in one call.

```python
class WaitForRecording(EvalLifecycleHook):
    async def before_score(self, ctx):
        await wait_for_attachments(ctx, span_filter={"name": "recording.export"})
```

### JavaScript

```typescript
await Eval("search", {
  data, task, scores: [score],
  lifecycleHooks: [{
    async beforeScore(ctx) {
      await waitForSpans(ctx.trace, { filter: { name: "app.lookup" } });
    },
  }],
});
```

### Go

```go
opts.LifecycleHooks = []eval.LifecycleHook[string, string]{{
    BeforeScore: func(ctx context.Context, row eval.BeforeScoreContext[string, string]) error {
        _, err := eval.WaitForSpans(ctx, row.Trace, eval.SpanFilter{Name: "app.lookup"})
        return err
    },
}}
result, err := evaluator.Run(ctx, opts)
```

Nil function fields are no-ops. Expose the same field on registered remote evals.

### Java

```java
builder.lifecycleHooks(List.of(new EvalLifecycleHook<String, String>() {
    @Override
    public void beforeScore(BeforeScoreContext<String, String> ctx) {
        TraceWaits.waitForSpans(ctx.trace(), SpanFilter.named("app.lookup"));
    }
}));
```

The interface has default no-op methods. The blocking API runs on the eval worker.

### Ruby

```ruby
class WaitForApp
  def before_score(ctx)
    Braintrust::Eval.wait_for_spans(ctx.trace, filter: {name: "app.lookup"})
  end
end

Braintrust::Eval.run(task: task, scorers: [score], cases: cases,
                     lifecycle_hooks: [WaitForApp.new])
```

The runner invokes methods the object responds to.

### .NET

```csharp
sealed class WaitForApp : IEvalLifecycleHook<string, string>
{
    public async ValueTask BeforeScoreAsync(BeforeScoreContext<string, string> ctx)
    {
        await TraceWaits.WaitForSpansAsync(ctx.Trace, new SpanFilter(Name: "app.lookup"),
                                          cancellationToken: ctx.CancellationToken);
    }
}

// On the eval builder:
// builder.WithLifecycleHooks(new WaitForApp());
```

The interface provides default completed methods. Synchronous hooks may return a completed `ValueTask`.

### Rust

```rust
let hooks = EvalLifecycleHooks::new().before_score(|ctx| async move {
    wait_for_spans(ctx.trace(), SpanFilter::named("app.lookup")).await?;
    Ok(())
});
let builder = builder.lifecycle_hooks([hooks]);
```

Rust SDKs MAY use an idiomatic builder and MUST follow the shared completion and error contract.

## Validation

SDKs MUST test each supported capability through the normal eval entry point and through each claimed remote runner.

- Register two hook objects. Verify stage and registration order, omitted methods, synchronous and asynchronous completion where supported, resolved context, and isolated concurrent trials.
- Fail each hook and the flush. Verify cleanup, cancellation, error precedence, and score preservation after cleanup errors. Assert that readiness failures invoke no scorer, classifier, or fallback score handler.
- In Python, run the same hooks through `Eval` and `EvalAsync` and verify the same order and outcome. In an active event loop, verify a synchronous hook does not block unrelated async work. Cancel an awaited `EvalAsync` inside `before_score` and verify cleanup, cancellation propagation, and no scorer dispatch.
- Hold an external OTLP child span until the task returns. Verify no scorer starts until the span arrives, then verify the hosted scorer sees it and scores once. Hold the batch past the deadline and verify a row error with no score. Repeat with the eval's own export held to test the flush.
- Prime a stale cache. Verify fresh span discovery, filter and count behavior, idle resets on changes and failed reads, and handling of incomplete pagination.
- Publish a span before uploading its attachment. Verify the attachment wait stays pending, then verify the hosted scorer reads the file after upload. Test multiple references, late discovery, duplicates, `done` with a missing object, upload errors, and a local probe that succeeds while hosted access fails.
- Exercise split batches, partial exports, large transaction IDs, mismatched destinations, and compacted and exhausted reads. Verify that a stale hosted reader delays dispatch even after the eval-side read passes.

# SDK support

```yaml
id: eval-hooks
name: Eval lifecycle hooks and trace readiness
category: Evals
support:
  lifecycle-hooks:
    dotnet: "no"
    go: "no"
    java: "no"
    js: "no"
    python: "no"
    ruby: "no"
    rust: "unknown"
  before-eval:
    dotnet: "no"
    go: "no"
    java: "no"
    js: "no"
    python: "no"
    ruby: "no"
    rust: "unknown"
  before-task:
    dotnet: "no"
    go: "no"
    java: "no"
    js: "no"
    python: "no"
    ruby: "no"
    rust: "unknown"
  before-score:
    dotnet: "no"
    go: "no"
    java: "no"
    js: "no"
    python: "no"
    ruby: "no"
    rust: "unknown"
  after-row:
    dotnet: "no"
    go: "no"
    java: "no"
    js: "no"
    python: "no"
    ruby: "no"
    rust: "unknown"
  after-eval:
    dotnet: "no"
    go: "no"
    java: "no"
    js: "no"
    python: "no"
    ruby: "no"
    rust: "unknown"
  flush-before-scoring:
    dotnet: "no"
    go: "no"
    java: "no"
    js: "no"
    python: "no"
    ruby: "no"
    rust: "unknown"
  trace-write-receipts:
    dotnet: "no"
    go: "no"
    java: "no"
    js: "no"
    python: "no"
    ruby: "no"
    rust: "unknown"
  wait-for-spans:
    dotnet: "no"
    go: "no"
    java: "no"
    js: "no"
    python: "no"
    ruby: "no"
    rust: "unknown"
  wait-for-idle:
    dotnet: "no"
    go: "no"
    java: "no"
    js: "no"
    python: "no"
    ruby: "no"
    rust: "unknown"
  wait-for-xact:
    dotnet: "no"
    go: "no"
    java: "no"
    js: "no"
    python: "no"
    ruby: "no"
    rust: "unknown"
  wait-for-attachments:
    dotnet: "no"
    go: "no"
    java: "no"
    js: "no"
    python: "no"
    ruby: "no"
    rust: "unknown"
  remote-eval-support:
    dotnet: "n/a"
    go: "no"
    java: "no"
    js: "no"
    python: "no"
    ruby: "no"
    rust: "unknown"
  hosted-trace-readiness:
    dotnet: "n/a"
    go: "no"
    java: "no"
    js: "no"
    python: "no"
    ruby: "no"
    rust: "unknown"
```
