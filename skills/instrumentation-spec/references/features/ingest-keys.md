# Ingest keys

An ingest key is a public credential that can only write logs to one Braintrust project.
Applications can use it in browsers, mobile apps, and extensions without distributing an API key.
The data plane determines the project from the token, so the SDK does not need to know the project name or ID.

## Credential resolution

An ingest key is the full URL, for example `https://bt-ik-<token>@<host>/ingest`.
Older data planes issue keys that end in `/logs3`.
SDKs MUST accept ingest keys for login and for all forms of logger initialization.
They MUST also expose a dedicated `ingestKey` option, using the language's naming conventions.

When selecting a credential, SDKs MUST use the first configured source in this order.

1. The `apiKey` option.
2. The `ingestKey` option.
3. `BRAINTRUST_API_KEY` from the process environment, then from [`.env.braintrust`](environment-variables.md#special-case-envbraintrust) where supported.
4. `BRAINTRUST_INGEST_KEY` from the process environment.

Both `apiKey` and `BRAINTRUST_API_KEY` accept API keys and ingest keys.
The dedicated option and `BRAINTRUST_INGEST_KEY` MUST reject any value other than an ingest key.
For any source, SDKs MUST reject a bare `bt-ik-<token>` locally and explain that the full URL is required.
An invalid selected credential MUST NOT cause the SDK to try a lower-priority source.

SDKs MUST identify ingest key mode when the logger is created.
All rules below apply immediately, including to spans created, continued, exported, or injected before the first flush.

## Requests

When using an ingest key, SDKs MUST skip control plane login and project lookup.
They MUST ignore configured project names, project IDs, and API URL overrides.
The only permitted request is a `POST` to the URL in the key.
SDKs MUST remove the credentials from the URL, use the rest of the URL unchanged, and send the token as a bearer token.
SDKs MUST accept any hostname and path and MUST NOT hardcode, validate, or replace the endpoint path.

For example, the key `https://bt-ik-example@api.example.com/prefix/ingest` produces this request.

```http
POST /prefix/ingest HTTP/1.1
Host: api.example.com
Authorization: Bearer bt-ik-example
```

Operations that need another endpoint or the project's identity MUST fail locally with an error explaining that ingest keys only support logging.
This includes reading the logger's project, loading prompts, accessing datasets or experiments, and generating links.
Link APIs that report errors through an error URL MAY use that convention.

### Request headers

For origins outside Braintrust's allowlist, the CORS preflight for the ingest endpoint permits only `Authorization`, `Content-Type`, and `x-bt-auth-token`.
SDKs using ingest keys MUST NOT send any other header that requires preflight permission.
Ingest key requests are an explicit exception to the general requirement to send `x-bt-user-agent` on native ingestion requests.
SDKs MUST omit `x-bt-user-agent` because browsers block the request if the preflight does not permit that header.

### Browser keepalive

Browsers limit the combined size of request bodies in flight with `keepalive: true` to 64 KiB (65,536 bytes).
Browser SDKs MUST NOT set `keepalive: true` if the new request body plus the bodies of outstanding keepalive requests would exceed this limit.

## Log rows

The data plane rejects the entire batch if any row targets another object or contains a blocked field, even when its value is `null`.
Before sending each row, SDKs MUST apply the following changes to its top-level fields.

- Remove `project_id`, `experiment_id`, `dataset_id`, `prompt_session_id`, and `function_data`.
- Set `log_id` to `"g"`, replacing any previous value.
- Remove all of the blocked fields listed below.

```text
comment
comments
_is_standalone_comment
audit_data
_self_audit_data
user_id
_audit_source
_audit_metadata
_bt_internal_override_pagination_key
_bt_internal_override_xact_id
_async_scoring_state
_async_scoring_control
_row_ref
```

SDKs MUST preserve row IDs, trace IDs, span IDs, parent relationships, and identically named fields inside user payloads.

Feedback requires audit fields.
SDKs MUST drop `logFeedback` calls before merging feedback into other rows and warn once that feedback is unsupported.
Even a scores-only feedback call MUST leave the original row unchanged.

SDKs MUST NOT upload [attachments](attachments.md), including media automatically converted to attachment references.
They MUST keep the references in the log row so the data plane can replace them with placeholders.

## Batching and errors

SDKs MUST limit each request to 1,000 rows and 5 MiB (5,242,880 bytes).
SDKs MAY use smaller batches by default.
SDKs MUST count the UTF-8 bytes of the complete serialized body before compression, including the JSON envelope.
Character counts can underestimate the size of multibyte text.
SDK configuration MAY lower either limit but MUST NOT raise it.
SDKs MUST NOT query `/version` or use overflow uploads.
When building a batch, SDKs MUST omit any row that exceeds the byte limit on its own and continue with the remaining rows.

New ingest keys default to 1,000 rows and 6 MiB per request on the data plane.
The data plane also counts uncompressed bytes and rejects the entire batch if it exceeds either limit for the key.
SDKs cannot discover lower limits configured for individual keys.
Users with lower limits should reduce the SDK's batch settings to match their key.
Otherwise, every batch above either limit is lost because the SDK does not split rejected batches.

### Failed requests

Ingest keys can run on many client devices at once.
When the data plane has problems, retries and batch splits across those devices multiply the load.
Losing some client telemetry is acceptable in this case.

SDKs MUST send each batch at most once.
On any failure, including a network error or any 4xx or 5xx response, SDKs MUST drop the entire batch.
They MUST NOT retry the batch or split it into smaller requests, even after a 413.

An ingest key can restrict which domains may send logs.
The data plane checks the browser's `Origin` and returns 403 with `"reason": "origin_not_allowed"` in the JSON response body when the origin is blocked.
For a 403 without a valid `Retry-After`, SDKs MUST read `reason` from the response body to determine whether to pause.

The following rules determine when the SDK may send the next batch.

1. If any failed response includes a valid `Retry-After` header, the SDK MUST pause for the specified number of seconds or until the specified HTTP date.
2. Without a valid `Retry-After`, the SDK MUST pause for 60 seconds on a 401 or a 403 with `reason` equal to `origin_not_allowed`.
3. Any other failure, including any other 403 without a valid `Retry-After`, MUST leave the current pause deadline unchanged and MUST NOT start a new pause.

The pause applies only to the rejected credential.
When multiple requests for the same credential are in flight, the SDK MUST keep the latest pause deadline across their responses.
A response that arrives later MUST NOT shorten an existing pause.
A new login with a different credential MUST be able to send immediately.
During the pause, the SDK MUST drop all new batches for the rejected credential.
When the pause ends, the SDK MUST resume sending new events without replaying any dropped batches.

## Trace propagation

[Distributed tracing](distributed-tracing.md) applies with the following exceptions for project routing.

An ingest key span MUST inject only `traceparent` to identify the trace and parent span.
It MUST NOT add or forward `braintrust.parent`, even if the span received one or the outbound carrier already contains one.
The usual rules for unrelated baggage and W3C `tracestate` still apply.

A service receiving a valid `traceparent` without a destination MUST continue the trace in its own project.
An ingest key logger MUST accept a valid `traceparent` without a configured project and MUST ignore any received destination.

When exporting an ingest key span as a local parent, SDKs MUST use a project logs export, preserve the trace and span IDs, and omit `object_id` and the ingest key.
SDKs MUST set `compute_object_metadata_args` to `{"project_name": null, "project_id": null}`.
Some released SDKs reject exports that omit these fields.

SDKs MUST accept an exported project logs parent with null project fields, empty metadata (`{}`), or missing metadata.
SDKs MUST treat all three forms the same and preserve the trace ID and parent span ID.
SDKs MUST NOT reject the parent or drop rows because it names no project.

If the parent names no project, the SDK MUST log the child to the receiver's configured project.
This applies to logger methods and global functions that accept a parent, with either an API key or an ingest key.
For ingest keys, this is the key's project.
If the receiver has no configured project, the SDK MUST treat the child like its other spans without a configured project.
Child exports MUST identify the receiver's project, except that ingest key exports MUST use the null fields above.

## Conformance scenarios

| Scenario | Expected result |
| --- | --- |
| An explicit ingest key and an ambient API key are both set | The only request is a log POST to the host in the ingest key. |
| The key URL ends in `/ingest`, `/logs3`, or any other path such as `/custom/events` | The SDK sends a `POST` to the exact host and path in the key, with the token only in the `Authorization` header. |
| The SDK normally adds `x-bt-user-agent` to native ingestion requests | Ingest key requests omit it and use only `Authorization`, `Content-Type`, and `x-bt-auth-token` for headers that need preflight permission. |
| A browser has 48 KiB of keepalive bodies in flight and sends another 20 KiB | The SDK sends the new request without enabling keepalive. |
| A row has `user_id: null` and `metadata.user_id` | The SDK omits the top-level field and preserves the metadata value. |
| The SDK has 1,001 small rows and a configured batch size of 2,000 | The SDK sends all rows in requests of at most 1,000 rows each. |
| Two rows each contain one million copies of `中` serialized directly as UTF-8 | The SDK sends separate requests because the text alone takes 6,000,000 bytes before compression. |
| A key allows 50 rows and the SDK sends 60 rows in one request that receives 413 without `Retry-After` | The SDK drops all 60 rows without splitting or retrying and sends the next batch without delay. |
| The SDK batch size is set to 50 for the same key | Each request contains at most 50 rows. |
| A request times out or receives 429 or 503 without `Retry-After` | The SDK drops that batch without retrying or pausing. |
| A 403 response has body `{"reason":"origin_not_allowed"}` and no valid `Retry-After` | The SDK drops new batches for that credential for 60 seconds. |
| A 403 response has body `{"reason":"origin_not_allowed"}` and `Retry-After: 15` | The SDK pauses for 15 seconds. |
| A 403 response has a different or missing `reason` and no valid `Retry-After` | The SDK drops only the failed batch and starts no pause. |
| A 401 response includes `Retry-After: 10` | The SDK drops new batches for 10 seconds and then sends only new events. |
| A 503 response includes a future HTTP date in `Retry-After` | The SDK drops new batches until that date and never replays them. |
| Two requests use the same key and receive `Retry-After: 60` at 0 seconds and `Retry-After: 10` at 5 seconds | The SDK drops new batches until 60 seconds after the first response. |
| Key A receives 401 without `Retry-After` and the application logs in with key B | Key A pauses for 60 seconds and key B can send immediately. |
| A span receives a trace and a different project's destination before the first flush | The span keeps the trace ID and parent span ID, logs to the key's project, and propagates no destination. |
| An SDK exports an ingest key span as a local parent | The project logs export omits `object_id` and the ingest key and sets `compute_object_metadata_args` to `{"project_name": null, "project_id": null}`. |
| A project logs parent has null project fields, empty metadata (`{}`), or missing metadata | For all three forms, logger methods and global functions preserve the trace ID and parent span ID and use the receiver's configured project or, if none is configured, handle the child like other spans without a configured project. |
| An API key logger configured for project A receives an ingest key span's export | The logger logs the child to project A and the child's export identifies project A. |

# SDK support

```yaml
id: ingest-keys
name: Ingest keys
category: Configuration
support:
  credential-resolution:
    dotnet: "unknown"
    go: "unknown"
    java: "unknown"
    js: "unknown"
    python: "unknown"
    ruby: "unknown"
    rust: "unknown"
  log-only-requests:
    dotnet: "unknown"
    go: "unknown"
    java: "unknown"
    js: "unknown"
    python: "unknown"
    ruby: "unknown"
    rust: "unknown"
  request-headers:
    dotnet: "unknown"
    go: "unknown"
    java: "unknown"
    js: "unknown"
    python: "unknown"
    ruby: "unknown"
    rust: "unknown"
  browser-keepalive:
    dotnet: "unknown"
    go: "unknown"
    java: "unknown"
    js: "unknown"
    python: "unknown"
    ruby: "unknown"
    rust: "unknown"
  row-filtering:
    dotnet: "unknown"
    go: "unknown"
    java: "unknown"
    js: "unknown"
    python: "unknown"
    ruby: "unknown"
    rust: "unknown"
  attachment-handling:
    dotnet: "unknown"
    go: "unknown"
    java: "unknown"
    js: "unknown"
    python: "unknown"
    ruby: "unknown"
    rust: "unknown"
  batching-and-retries:
    dotnet: "unknown"
    go: "unknown"
    java: "unknown"
    js: "unknown"
    python: "unknown"
    ruby: "unknown"
    rust: "unknown"
  trace-propagation:
    dotnet: "unknown"
    go: "unknown"
    java: "unknown"
    js: "unknown"
    python: "unknown"
    ruby: "unknown"
    rust: "unknown"
```
