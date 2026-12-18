# Eval lifecycle hooks and trace readiness

SDK evals MUST support ordered lifecycle hooks, flush eval-owned spans before scoring, and expose opt-in waits for trace data and attachments as specified below. The contract applies to local evals and supported Playground runners.

## Hook contract

Expose `lifecycle_hooks` (JS `lifecycleHooks`, idiomatic casing elsewhere) as an ordered list of `EvalLifecycleHook` objects. As with [span customizers](span-customizers.md), hooks MUST be named and omitted methods MUST be no-ops. SDKs MUST make new methods optional or default no-op so existing hook objects remain valid. An omitted or empty list registers no callbacks.

The shared contract uses the following types.

```typescript
type Completion = void | Promise<void>;
type EvalLifecycleHook = {
  beforeEval?(context: EvalContext): Completion;
  beforeTask?(context: RowContext): Completion;
  beforeScore?(context: RowContext & { output: unknown }): Completion;
  afterRow?(context: RowContext & { outcome: RowOutcome }): Completion;
  afterEval?(context: EvalContext & { outcome: EvalOutcome }): Completion;
};
type EvalContext = Readonly<{
  name: string;
  parameters?: ResolvedParameters;
  cancellation: CancellationSignal;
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
```

The SDK MUST provide one context object per call. Metadata and tags are empty when absent. Expected is optional. Output is required after successful task execution even when the output value is null, and available in the row outcome if the task succeeded before a later failure. Trial index MUST be zero-based and supplied on SDKs that support trials, including on single-trial runs. Parameters MUST be the resolved values for the current run or trial where supported. The span is the current eval row span or the SDK's no-op span when tracing is disabled. The trace is scoped to the row's root and storage destination and is null when no trace reader is available, for example in a trace-free run. An SDK implementing server-side waits MUST provide a usable reader for supported traced destinations, including Playground logs if it ships remote wait support.

The lifecycle context is separate from the existing task hooks object. It MUST expose the effective task metadata, tags and expected value after a successful task, including supported changes made through the existing task API. Lifecycle callbacks MAY read context, emit diagnostics on the active row span, and use the readiness APIs. They MUST treat eval payloads and results as read-only, including nested values, and MUST preserve span identity and routing. Callback results MUST have no effect on eval data, scores or scheduling.

SDKs MUST call and await methods sequentially in registration order for each stage. They MUST accept synchronous completion and await asynchronous completion where the language supports it. Blocking languages use normal blocking callbacks and propagate cancellation through their usual context. SDKs MUST propagate thrown errors, rejected awaitables and returned errors through the same stage failure rules. Different rows and trials MAY execute concurrently within the eval's existing concurrency controls. A callback MUST NOT assume exclusive access to the registered hook object. The SDK MUST keep per-trial state isolated.

| Stage | Timing | Failure |
| --- | --- | --- |
| `before_eval` | Once after configuration and parameters resolve, before scheduling any rows. | Stop the stage and fail the eval without starting rows. Run `after_eval`. |
| `before_task` | Once per started row and trial, with the row span active, before the task. | Stop the stage and fail that trial without calling the task, scorers, classifiers or fallback scoring. Run `after_row`. |
| `before_score` | Once per successful task and trial, after recording task output and completing the eval flush below, before dispatching any scorers or classifiers. | Stop the stage and record a row error. Run `after_row`. No scorer, classifier, or fallback score handler runs for that trial. A failed flush follows the same rule and prevents the callbacks from starting. |
| `after_row` | Once per started trial, after scoring ends or an earlier stage fails, before closing the row span and publishing terminal row progress. The outcome contains available output, scores, classifications and error. | Attempt remaining callbacks and report cleanup errors with the row result. A cleanup error fails an otherwise successful row while preserving scores already computed. An earlier error remains primary. |
| `after_eval` | Once after started rows and their cleanup settle, including after a `before_eval` failure, before the terminal run result. The outcome contains available row results or summary and run error. | Attempt remaining callbacks and report cleanup errors with the run result. A cleanup error fails an otherwise successful run. An earlier error remains primary. |

An SDK MUST include the stage and error cause in diagnostics. Row failures follow the existing eval policy for continuing or cancelling other rows. Existing task and scorer error handlers still apply to task and scorer errors. Cancellation MUST stop waits and further ordinary stages. The SDK MUST attempt cleanup for started scopes on cancellation, subject to its cancellation and shutdown budget.

## Flush before scoring

For a successful logged trial the eval loop MUST finish the task span, enqueue task output and effective metadata on the row span, and await an acknowledged export of the eval-owned records already enqueued for that trial before running `before_score`. It MUST do this even with an empty hook list, including when scorers or classifiers were appended by a remote runner. In a trace-free run the flush is a no-op and callbacks still run. SDKs MAY coalesce concurrent flush requests if every caller's records are covered and deadlines and errors are preserved. A successful queue drain alone is insufficient. The SDK MUST surface export failure or expiry of the flush deadline as a readiness error. The default flush deadline is 30 seconds, capped by any earlier eval cancellation or deadline.

The flush MUST use the active eval exporter, including any eval-owned OpenTelemetry processor used for task spans. Flushing this process cannot drain an external app's processor. The row span stays open for later scoring. The SDK MUST NOT create a span automatically for `before_score`. Diagnostics emitted by the callbacks are outside the readiness target for that trial.

## Readiness waits

SDKs MAY ship the helpers independently. Each helper runs inside `before_score`. A hook MAY call them directly or use a built-in lifecycle hook that delegates to the same helper. The following signatures use seconds and an options object. All durations MUST be finite and positive. A pending read and all retries share the same monotonic deadline, capped by the row or eval deadline. Caller cancellation interrupts both reads and sleeps.

```typescript
type WaitOptions = { timeoutSeconds?: number; pollIntervalSeconds?: number };
waitForSpans(trace, { filter, minCount = 1, ...options }): Promise<Span[]>;
waitForIdle(trace, { idleSeconds = 5, ...options } = {}): Promise<void>;
waitForXact(rowContext, { receipts = [], ...options } = {}): Promise<void>;
waitForAttachments(rowContext, { references, ...options }): Promise<AttachmentRef[]>;
waitForAttachments(rowContext, { spanFilter, minCount = 1, ...options }): Promise<AttachmentRef[]>;
```

All helpers default to a 30-second timeout and a 0.25-second poll interval. Poll immediately, then wait between attempts without exceeding the remaining budget. SDKs SHOULD jitter repeated polls under concurrency. Invalid options, missing required capabilities or trace identity, authorization failure and permanent read errors MUST fail immediately. SDKs MAY retry transient transport errors and unusable real-time responses until the deadline. Deadline expiry MUST raise a distinguishable trace-readiness timeout including the helper, trace identity, and last usable observation if available. A timeout or readiness error that reaches the eval stage follows the `before_score` failure rule.

- **`wait_for_spans`** MUST return the matching spans from the first usable read with at least `min_count` distinct span IDs. Require a nonempty filter and a positive integer count. The shared filter supports exact span name and span type, combined with AND if both are given. SDKs MAY support additional native trace filters. Use an identifying filter for the expected external spans. Existence proves only the specified predicate.
- **`wait_for_idle`** MUST start its clock at the first usable, nonempty observation and reset it on any visible span addition, removal or revision. Compare complete snapshots over the same scope using stable span identity and a revision or canonical content fingerprint. A failed or unusable read breaks the observation window. Return once a fresh read confirms the snapshot stayed stable for at least `idle_seconds`. Idle is an observation heuristic. An external writer can still export afterward, even with an unchanged nonempty snapshot for the full window.
- **`wait_for_xact`** MUST wait for the row's registered external and eval-owned receipts plus any explicitly supplied receipts to be covered by a usable trace read. It MUST reject a missing target or a receipt for an incompatible destination. On success it returns no value and records the satisfied requirements for downstream reads. Repeated successful calls accumulate requirements for that trial.

Each attempt that reads spans MUST query the server in real-time mode for the exact root and destination, bypassing local span buffers, cached spans or threads, and cached server responses that could hide a newer write. A usable response MUST cover the full relevant read scope with a consistent view. The first scoring read after a successful wait MUST also bypass any pre-wait cache or reuse a qualifying snapshot from the wait. A hosted scorer needs an independent read guarantee as described below. Incomplete pagination MUST NOT count as a stable snapshot or transaction proof.

All readiness waits are opt-in. Playground MUST NOT automatically add an idle wait for trace scorers.

### Attachment readiness

Attachment readiness requires a separate download check as defined below. The [attachment upload protocol](attachments.md#upload-flow) governs object uploads.

`wait_for_attachments` MUST accept exactly one of these selectors.

- **Explicit references.** Supply a nonempty list of Braintrust-managed attachment references, or native attachment values that resolve to those references. This covers attachments already known from task output, expected data, or an external app response. The helper MUST wait for every distinct key in the list and MAY work without a trace when the scorer has an authorized attachment reader.
- **Trace references.** Supply a nonempty `span_filter` using the same filter contract as `wait_for_spans`, with a positive `min_count` defaulting to one. On each attempt, use a fresh trace read and collect valid Braintrust-managed references nested in matching spans' input and output. Deduplicate by authorized organization and attachment key. Succeed when one usable snapshot contains at least `min_count` distinct references and all references selected from that snapshot are readable. An empty snapshot, a matching span with no references, or a count below the threshold stays pending. Use explicit references when the scorer requires particular files.

The helper returns the qualifying references, without file contents or download URLs, and records the requirement for the rest of the trial. With the trace selector it also records the qualifying span snapshot or equivalent read requirement. Use the common poll interval and 30-second timeout. One deadline covers discovery, metadata checks and download probes for the entire selection. Inline media already travels with the payload and does not count toward the selector. Arbitrary URLs and `external_attachment` references are outside the helper's managed-upload contract. The explicit selector MUST reject those references. The trace selector MUST ignore them.

For each selected reference, the reader MUST use the normal authorized attachment resolver with fresh metadata. Pending status or a missing object for a valid, authorized reference is retryable within the deadline. A reported upload error, invalid reference, permanent read error or explicit authorization failure MUST fail the stage. A `done` status MUST be accompanied by a successful read probe through the scorer's download path, or a platform operation that independently verifies equivalent download access. A probe SHOULD request the first byte and close the response without consuming the rest. An expired signed URL MAY be refreshed within the deadline. A signed URL, producer-side upload acknowledgement, or drained uploader queue alone is insufficient. The helper MUST NOT fetch a URL supplied as an attachment by the caller. It MUST NOT log signed URLs or bytes in readiness diagnostics.

For hosted scoring the preflight MUST resolve and probe the selected references with the hosted reader's effective access before any scorer or classifier runs. Carry reference identities and, for trace discovery, the qualifying trace requirement in reserved invocation metadata. The platform MUST validate the references in the invocation's organization and authorized row or trace scope. It MUST use fresh download authorization if the scorer later reads the object. A local probe cannot substitute for hosted preflight. A successful check establishes readability at preflight time. Later deletion or revocation can still make a subsequent download fail.

## Write receipts and the hosted read

Conceptually a write receipt contains a transaction ID string and the authorized storage destination (object type and object ID). The task associates it with its current trial's root. An exporter batch may include several traces, so a receipt says which write to cover. It does not identify every span in the trace or assert that future batches are complete.

1. The external app MUST propagate the eval task's trace parent and route writes to the same trace destination. To promise readiness for particular writes it MUST finish the relevant spans, export those batches and await their HTTP responses before returning their receipts. Capture the successful response header in an exporter transport callback or wrapper that can associate each response with the submitted batch. Return the relevant `x-bt-xact-id` values and destination identity in the app response to the task. A generic force-flush status or an empty response header cannot supply a receipt. Implementations MUST detect rejected or partial exports when claiming coverage. Applications without access to write receipts can use the span or idle helper.
2. The task registers the external receipts on a task-scoped `recordTraceWrite(receipt)` method, without changing its return value. SDKs with existing task hooks SHOULD expose the method there, and others MAY expose it through the active task context. The SDK MUST bind receipts to the current trial and validate the trace destination. Concurrent tasks MUST NOT share receipt state.
3. The flush captures `xact_id` from each applicable successful `/logs3` batch and the HTTP OTLP header when the eval exporter uses that transport. It MUST associate receipts with all batches containing the required row records, including batches already acknowledged before the barrier. Treat IDs as opaque strings at SDK boundaries and keep all receipts unless the platform guarantees an ordering and reduction rule for the same destination. No-write responses require no receipt. If an applicable write has no usable receipt, a requested transaction wait MUST fail rather than silently drop that write.
4. The SDK MUST give the hosted invocation its existing span parent and carry the successful transaction requirements in reserved invocation metadata, alongside the API-generated trace reference. The platform MUST bind and validate requirements against the authorized trace reference and preserve them through scorer invocation, hydration and preprocessing. Each server-side trace reader MUST use a qualifying snapshot or prove its own read satisfies those requirements before exposing the trace. For successful span and idle waits, the handoff MUST likewise protect the qualifying read, for example with a platform-issued snapshot reference or sufficient read requirements to reproduce the span predicate or preserve the observed revision. A client-side poll followed by an unconstrained hosted read is insufficient.
5. When a readiness wait protects hosted scoring, the eval MUST obtain a qualifying scorer-side snapshot, read guarantee, or attachment preflight as applicable before dispatching *any* scorers or classifiers for that trial. This preflight runs without scorer code or score writes. The SDK MUST carry its result to all applicable invocations. If preflight fails or times out, treat it as a `before_score` failure. An invocation MUST fail without writing a score if its readiness guarantee cannot be honored. Do not silently fall back to a stale read.

### Transaction coverage

The platform MUST expose a trace-scoped predicate that establishes coverage of every required receipt, including for compacted-only and multi-source reads. SDKs MUST use that predicate. A transaction ID in `realtime_state` or `freshness_state` is insufficient on its own. Exhausted real-time reads MUST NOT satisfy a transaction wait.

SDKs MUST use bounded polling unless the platform offers a blocking read with the same scope, deadline, cancellation and freshness guarantees.

## Remote eval integration

Hook objects MUST come from the evaluator registered in the runner process. The Playground request carries scorer selections and existing run inputs. It MUST NOT transmit executable hooks. Adapters MUST preserve the registered order when copying or merging configuration and pass readiness metadata to hosted invocation. The same failure MUST reach remote row progress and the final run result through the existing error channel.

| Path | Required integration |
| --- | --- |
| Python SDK dev server | Preserve lifecycle configuration when resolving the evaluator and appending `make_scorer` functions. Run the shared stage in the framework and pass the hosted read requirement through the invocation adapter. |
| Python and JS through `bt` | Keep the registered hooks when resolving request values and appending Playground scorers. Delegate to the normal SDK loop. Pass readiness metadata through the CLI scorer wrappers. An older SDK or runner MUST report unavailable requested functionality rather than silently dropping it. |
| Go `evalrunner` | Carry hooks from registered `eval.Eval` through option merging and the same stage in the shared eval loop. Forward covered trace requirements in the Playground scorer adapter. |
| Java dev server | Carry hooks on the remote evaluator definition and apply the same lifecycle in the separate Playground row loop as in local `Eval`. Use the Playground parent to scope reads. |
| Ruby dev server | Expose registration on `Evaluator`, preserve it through `Evaluator#run` and the service's scorer merge, and run the barrier in the shared runner. Add support for constructing the reader from the Playground parent. |
| .NET | Apply the stage to the local eval builder and loop. A Playground adapter is outside this proposal for .NET. |

## Language APIs

### Python

```python
class WaitForApp(EvalLifecycleHook):
    async def before_score(self, ctx):
        await wait_for_spans(ctx.trace, filter={"name": "app.lookup"})

Eval("search", data=data, task=task, scores=[score],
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

SDKs claiming a capability MUST demonstrate its observable behavior through a normal eval entry point. Remote support MUST additionally be exercised through each claimed remote path.

- Register two objects with omitted methods and a mix of synchronous and asynchronous callbacks where supported. Verify registration order, phase order, visibility of resolved parameters and task changes, and that scoring waits for callback completion. Run concurrent cases and multiple trials where supported. Verify isolation and one callback per stage per trial.
- Inject failures into each hook and the flush. Verify error reporting, cleanup order and primary error preservation, including cancellation during a wait. Assert that readiness failures create no scorer or classifier invocations, score rows or fallback zeros, including with Java and .NET task-failure policies.
- In a Playground eval, hold a child span in an external OTLP exporter until the task returns. Verify that scoring waits for the span, then release the batch and verify the hosted scorer sees the child and records the expected score once. Repeat with the batch held past the deadline and assert a row error with no score. Hold the eval's own export queue in a separate run to verify that scorer dispatch also depends on its acknowledgement.
- Prime a nonempty cache missing the child. Verify each helper uses fresh server reads and the scoring read can see qualifying data. Exercise filter and count behavior, idle reset on additions and revisions, partial pagination, and deadline and cancellation behavior. Demonstrate that idle alone can succeed before a later external export.
- Publish the matching span and its attachment reference while holding the upload. Verify that span and transaction waits can already succeed while the attachment wait stays pending. Release the upload and verify the hosted scorer reads the expected bytes. Exercise explicit references from task output, trace discovery after a late span update, duplicate keys, and a selection with multiple files where only one upload completes. Test `done` with a missing object, upload errors, and a successful local probe with a denied hosted read. Verify that attachment readiness failures reach the row error channel without invoking scorers or writing fallback scores.
- Test exact receipt propagation for split or concurrent batches, mismatched destinations, no-write responses and partial failures. Exercise compacted data and each real-time state. Make the eval-side reader fresh while the hosted reader is stale. Verify the handoff gates dispatch until the hosted path can honor the requirement and reports an error if it cannot. Repeat with large transaction IDs and an older runner or platform to detect precision loss and silent feature drops.

The repository's compatibility catalog contains prototype values.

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
