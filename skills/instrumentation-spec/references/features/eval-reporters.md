# Eval reporters

```text
before_eval hooks → before_eval reporters
  for each row and trial:
    … → after_row hooks → after_row reporters
after_eval hooks → after_eval reporters → eval returns
```

A reporter observes an eval and writes its results somewhere: the terminal, a JSONL stream, or a CI system. Reporters use the `before_eval`, `after_row`, and `after_eval` stages from [Eval lifecycle hooks](eval-hooks.md). Unlike lifecycle hooks, reporters cannot change an eval's outcome.

This spec defines:

- the reporter interface and its failure isolation,
- the eval summary that every SDK produces, including the baseline comparison,
- structured row errors,
- the built-in console and GitHub Actions reporters.

## Reporter interface

SDKs MUST expose an ordered list of `EvalReporter` objects through `reporters` or its language equivalent. Omitted methods MUST be no-ops, including methods added in future versions.

```typescript
type Completion = void | Promise<void>;
type EvalReporter = {
  name: string;
  beforeEval?(context: EvalContext): Completion;
  afterRow?(context: RowContext & { readonly outcome: RowOutcome }): Completion;
  afterEval?(context: EvalContext & { readonly outcome: EvalOutcome }): Completion;
};
```

`EvalContext`, `RowContext`, `RowOutcome`, and `EvalOutcome` are the types from [Eval lifecycle hooks](eval-hooks.md#callback-context), with the additional requirements in [Row errors](#row-errors) and [Eval summary](#eval-summary).

### Ordering and concurrency

- At each stage the SDK MUST call reporters after every lifecycle hook for that stage has settled, so reporters see the final outcome. A reporter MUST NOT observe an outcome that a later hook can still change.
- The SDK MUST call reporters in registration order and await each one.
- The SDK MUST serialize calls to the same reporter object. A reporter MUST NOT need its own locking to handle concurrent rows. The SDK MAY call different reporters concurrently.
- `after_eval` reporters MUST run before the eval entry point returns or the runner reports completion, so their output is complete when the process exits.

### Failure isolation

A reporter failure MUST NOT change the outcome of any trial or of the eval, and MUST NOT stop rows from running.

- When a reporter method throws, rejects, or returns an error, the SDK MUST log one warning that names the reporter, the stage, and the cause, then disable that reporter for the rest of the eval. Other reporters continue.
- Reporter failures MUST NOT appear as row errors, MUST NOT be sent to Braintrust as scores or span errors, and MUST NOT change the process exit status.
- If a reporter needs to fail a run, it does so through an existing exit-status API, such as JS and Python `reportRun`. This spec does not add one.

### Registration and defaults

- When `reporters` is absent, the SDK MUST use its [console reporter](#console-reporter). When `reporters` is present, it replaces the console reporter. An empty list disables user-configured reporting.
- SDKs MUST append [automatic reporters](#github-actions-reporter) after the configured list, whether or not `reporters` is set. Automatic reporters have their own off switch.
- `quiet` or the language's equivalent disables the console reporter only.

## Eval summary

`EvalOutcome.summary` MUST be an `EvalSummary` whenever the eval produced results, including when some rows failed. A run error that prevents any result MAY leave it absent.

`EvalSummary` is the object that `bt eval` already accepts in its `summary` event. The field names are camelCase on the wire and in JSONL output. SDKs MAY expose idiomatic names in native APIs, but MUST serialize these names.

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `projectName` | string | yes | |
| `experimentName` | string | yes | The eval name for local runs. |
| `projectId` | string | no | Absent for local runs. |
| `experimentId` | string | no | Absent for local runs. |
| `projectUrl` | string | no | |
| `experimentUrl` | string | no | Absent for local runs. |
| `comparisonExperimentName` | string | no | Present when a baseline was compared. |
| `scores` | map of `ScoreSummary` | yes | Keyed by score name. Empty map, never null. |
| `metrics` | map of `MetricSummary` | no | Keyed by metric name. |

```typescript
type ScoreSummary = {
  name: string;
  score: number;         // mean, 0 to 1
  diff?: number | null;  // score minus baseline score
  improvements: number;  // rows whose score went up against the baseline
  regressions: number;   // rows whose score went down against the baseline
};
type MetricSummary = {
  name: string;
  metric: number;
  unit: string;          // "" when unitless
  diff?: number | null;
  improvements: number;
  regressions: number;
};
```

- `improvements` and `regressions` MUST be zero, and `diff` MUST be null or absent, when there is no baseline.
- Consumers MUST ignore unknown fields. Producers MUST NOT emit `null` for `scores` or for the required fields.

### Baseline comparison

When the eval recorded an experiment, the SDK MUST produce `diff`, `improvements`, and `regressions` from the server instead of computing them locally.

1. Flush the experiment.
2. Resolve the baseline: an explicit comparison experiment if the eval set one, otherwise the experiment's base experiment, using the same resolution as JS `Experiment.summarize`.
3. Request `GET /experiment-comparison2` with `experiment_id` and, when resolved, `base_experiment_id`. Use the response's `scores` and `metrics` maps as the summary's `scores` and `metrics`. Set `comparisonExperimentName` to the baseline's name.

When there is no baseline, use the same request without `base_experiment_id`. If the request fails, the SDK MUST log a warning and fall back to locally computed means with no comparison fields. A comparison failure MUST NOT fail the eval.

For local runs that send no logs, the SDK MUST compute `score` as the mean over rows that produced the score, and MUST omit the comparison fields, ids, and URLs.

## Row errors

When a trial fails, `RowOutcome.error` MUST be a structured `RowError`. SDKs MAY also keep the native exception for in-process consumers.

```typescript
type RowError = {
  stage: "task" | "scorer" | "classifier" | "lifecycle_hook" | "readiness";
  type: string;          // exception class or error kind, such as "TimeoutError"
  message: string;       // first line of the error message
  stack?: string;        // full native stack trace, when available
  scorer?: string;       // scorer or classifier name, for those stages
  location?: { file: string; line: number; column?: number };
};
```

- `location` MUST be the first stack frame that is outside the SDK and outside installed dependencies, such as `node_modules`, `site-packages`, gem paths, the Go module cache, and Maven or NuGet caches. Omit it when no such frame exists.
- `location.file` MUST be relative to `GITHUB_WORKSPACE` when that variable is set and contains the file, otherwise relative to the eval's working directory when it contains the file, otherwise absolute. Use `/` as the separator.
- When several errors occur in one trial, `RowOutcome.error` MUST be the primary error defined in [Eval lifecycle hooks](eval-hooks.md#lifecycle).

## Console reporter

The console reporter is the default. It MUST:

- print a human-readable summary per eval to stdout, including each score and, when present, its diff, improvements, and regressions, the metrics, and the experiment URL,
- print row errors to stderr, with stacks when verbose,
- when JSONL output is enabled (`--jsonl` or `BT_EVAL_JSONL`), print exactly one line per eval to stdout containing the `EvalSummary` JSON object, and nothing else on stdout from the reporter. It MUST print the summary line even when rows failed. Errors go to stderr.

The layout of human-readable output is not specified.

## GitHub Actions reporter

The GitHub Actions reporter shows row errors as annotations and adds a short report to the job summary, with a link to the experiment in Braintrust. It writes only to stdout and to the job summary file. It MUST NOT call the GitHub API, require a token, or change the exit status.

### Activation

The SDK MUST append this reporter automatically when both:

- `GITHUB_ACTIONS` is `true`, and
- `BRAINTRUST_GITHUB_REPORTER` is unset or is not one of `0`, `false`, or `off`, compared case-insensitively.

It MUST NOT activate in a Playground or dev-server runner, even when those variables are set. Tools that produce their own GitHub report, such as `braintrustdata/eval-action`, MUST set `BRAINTRUST_GITHUB_REPORTER=0` for the eval process. `bt eval` MUST pass the variable through to runners unchanged.

### Annotations

The reporter MUST buffer row errors in `after_row` and write annotations in `after_eval`, so it can group and cap them.

- Group errors by `(location.file, location.line, type, message)`. Write one annotation per group in descending count order, then first-seen order.
- Write at most 10 annotations per eval. GitHub displays at most 10 error annotations per step.
- Each annotation MUST use the workflow command form:

  ```text
  ::error file={file},line={line},title={title}::{message}
  ```

  Omit `file` and `line` when the group has no `location`. `title` is `{eval name}: {stage} error`, with the scorer name for scorer and classifier stages. `message` is `{type}: {message}`, followed by ` ({count} rows)` when `count` is greater than 1.
- Escape `%`, `\r`, and `\n` as `%25`, `%0D`, and `%0A` in the message. Also escape `:` and `,` as `%3A` and `%2C` in property values.
- Truncate the message to 4,096 bytes before escaping, without splitting a UTF-8 sequence.

### Job summary

In `after_eval`, when `GITHUB_STEP_SUMMARY` is set, the reporter MUST append Markdown containing:

- a heading with the experiment name, linked to `experimentUrl` when present,
- the baseline name, when present,
- a table of scores with columns for score, value, and, when there is a baseline, diff, improvements, and regressions,
- the number of failed rows, and the number of error groups not shown as annotations.

The reporter MUST append, never truncate, so several evals and steps share the file. When `GITHUB_STEP_SUMMARY` is unset, skip the job summary and still write annotations. Values from the eval, such as names and messages, MUST be escaped for Markdown table cells.

Example:

```markdown
### [search-quality-1a2b3c](https://www.braintrust.dev/app/acme/p/search/experiments/search-quality-1a2b3c)

Compared with `main-9f8e7d`.

| Score | Value | Diff | Improvements | Regressions |
| --- | --- | --- | --- | --- |
| Factuality | 82.50% | +2.50% | 4 | 1 |

2 rows failed. See the annotations or the experiment for details.
```

## Runners and `bt`

- Runners MUST load reporters from the registered evaluator in the runner process and preserve their order, like lifecycle hooks.
- The `summary` event a runner sends to `bt` MUST be the `EvalSummary` defined here. `bt` MUST NOT discard a summary silently when it fails to parse. It MUST report the parse error.
- Under `bt eval`, the runner's built-in console reporter MUST NOT write to stdout, because `bt` owns the terminal and the JSONL stream. User-configured and automatic reporters still run.

## Existing APIs

SDKs MAY keep existing reporter APIs as adapters onto this interface.

| SDK | Existing API | Mapping |
| --- | --- | --- |
| JS, Python | `Reporter(name, { reportEval, reportRun })`, one per run | `reportEval` maps to `after_eval`. `reportRun` keeps controlling the `bt eval` exit status. A single `reporter` option is equivalent to `reporters: [reporter]`. |
| Rust | `EvalReporter` with `started`, `case_finished`, `finished` | Maps to `before_eval`, `after_row`, and `after_eval`. `with_reporter` becomes one entry in the list. |
| Ruby, Java, .NET | `to_pretty`, `createReportString`, `CreateReportString` | Become the console reporter. |

## Language APIs

### Python

```python
Eval("search", data=data, task=task, scores=[score],
     reporters=[MyReporter()])
```

`EvalReporter` is a base class with no-op methods. `def` and `async def` methods are both supported.

### JavaScript

```typescript
await Eval("search", { data, task, scores: [score], reporters: [myReporter] });
```

### Go

```go
opts.Reporters = []eval.Reporter[string, string]{myReporter}
```

Nil function fields are no-ops.

### Java

```java
Eval.builder().reporters(List.of(myReporter))
```

### Ruby

```ruby
Braintrust::Eval.run(task: task, scorers: [score], cases: cases,
                     reporters: [MyReporter.new])
```

The runner invokes methods the object responds to.

### .NET

```csharp
builder.WithReporters(myReporter);
```

### Rust

```rust
let opts = options.with_reporters([Box::new(my_reporter)]);
```

## Validation

SDKs MUST test each supported capability through the normal eval entry point and through each claimed runner.

- Register two reporters and a lifecycle hook. Verify stage order, registration order, that reporters see the outcome after hooks settle, and that calls to one reporter are serialized under concurrent rows.
- Throw from each reporter method. Verify one warning, the reporter is disabled, other reporters still run, and row outcomes, eval outcome, scores, and exit status are unchanged.
- Run against a recorded experiment with a baseline and verify `diff`, `improvements`, `regressions`, and `comparisonExperimentName` match `/experiment-comparison2`. Fail that request and verify the fallback. Run with no logs sent and verify the local summary.
- Run with `--jsonl` and one failing row. Verify exactly one summary line on stdout, with camelCase fields, and errors on stderr.
- Fail a task, a scorer, and a lifecycle hook. Verify `stage`, `type`, `scorer`, and that `location` points at the user's file and line relative to `GITHUB_WORKSPACE`.
- Run with `GITHUB_ACTIONS=true` and a temporary `GITHUB_STEP_SUMMARY`. Verify annotation grouping, the cap of 10, escaping of multi-line messages containing `%`, `:` and `,`, and the appended Markdown. Repeat with `BRAINTRUST_GITHUB_REPORTER=0` and verify no output. Repeat in a dev-server runner and verify no output.

# SDK support

```yaml
id: eval-reporters
name: Eval reporters
category: Evals
support:
  reporters-list:
    dotnet: "no"
    go: "no"
    java: "no"
    js: "no"
    python: "no"
    ruby: "no"
    rust: "no"
  reporter-isolation:
    dotnet: "unknown"
    go: "unknown"
    java: "unknown"
    js: "unknown"
    python: "unknown"
    ruby: "unknown"
    rust: "yes"
  eval-summary:
    dotnet: "no"
    go: "partial"
    java: "no"
    js: "yes"
    python: "partial"
    ruby: "no"
    rust: "no"
  baseline-comparison:
    dotnet: "no"
    go: "no"
    java: "no"
    js: "yes"
    python: "yes"
    ruby: "no"
    rust: "no"
  structured-row-errors:
    dotnet: "unknown"
    go: "unknown"
    java: "unknown"
    js: "no"
    python: "no"
    ruby: "no"
    rust: "unknown"
  console-reporter:
    dotnet: "partial"
    go: "unknown"
    java: "partial"
    js: "partial"
    python: "partial"
    ruby: "partial"
    rust: "partial"
  github-actions-reporter:
    dotnet: "no"
    go: "no"
    java: "no"
    js: "no"
    python: "no"
    ruby: "no"
    rust: "no"
```
