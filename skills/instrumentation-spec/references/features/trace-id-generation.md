# Trace ID Generation Feature Spec

## Overview

When an SDK starts a new trace, it generates the trace's `root_span_id`. In OpenTelemetry terms this is the 16-byte trace id. SDKs MUST generate it as an [RFC 9562 UUIDv7](https://www.rfc-editor.org/rfc/rfc9562#name-uuid-version-7), written as 32 lowercase hex characters with no dashes.

A UUIDv7 starts with its creation time in milliseconds. This lets the backend store and look up the spans of one trace close together, and lets it read when a trace started from the id alone. Standard UUID libraries can parse the id and read its version and timestamp.

This spec covers trace ids only. Span ids are unchanged: SDKs MUST keep generating a random, non-zero 8-byte span id for each span.

## Layout

| Bits (from most significant) | Width | Hex characters | Value                                   |
|------------------------------|-------|----------------|-----------------------------------------|
| 127–80                       | 48    | 1–12           | Unix time in milliseconds, big-endian   |
| 79–76                        | 4     | 13             | Version, always `7`                     |
| 75–64                        | 12    | 14–16          | `rand_a`                                |
| 63–62                        | 2     | 17 (top bits)  | Variant, always binary `10`             |
| 61–0                         | 62    | 17–32          | `rand_b`                                |

Every trace id generated under this spec matches:

```
^[0-9a-f]{12}7[0-9a-f]{3}[89ab][0-9a-f]{15}$
```

Example, generated at `2026-12-09T00:00:00Z` (`0x01a258199000` ms): `01a2581990007c4e9b1f6d0a2e8c3f57`.

### Generation

SDKs SHOULD use the language's UUIDv7 implementation (for example, `uuid.NewV7()` in Go, `Uuid::now_v7()` in Rust, or `v7()` from the npm `uuid` package) and remove the dashes. Where the language has none, build the value directly:

1. Read the current Unix time in milliseconds. Keep the low 48 bits.
2. Draw 74 random bits: 12 for `rand_a` and 62 for `rand_b`.
3. Build the id as `time << 80 | 0x7 << 76 | rand_a << 64 | 0b10 << 62 | rand_b`.
4. Encode it as 32 lowercase hex characters.

Reference implementation (Python):

```python
import secrets
import time


def uuid7_hex() -> str:
    unix_ms = time.time_ns() // 1_000_000
    rand = secrets.randbits(74)
    value = (unix_ms & 0xFFFFFFFFFFFF) << 80 | 0x7 << 76 | (rand >> 62) << 64 | 0b10 << 62 | (rand & ((1 << 62) - 1))
    return f"{value:032x}"
```

RFC 9562 allows `rand_a` and the top bits of `rand_b` to hold a counter that keeps ids monotonic within a millisecond. SDKs MAY use such a counter. The random bits do not need to be cryptographically secure.

### Sampling compatibility

OpenTelemetry's [`ProbabilitySampler`](https://opentelemetry.io/docs/specs/otel/trace/sdk/#probabilitysampler) reads the rightmost 7 bytes (56 bits) of the trace id as its randomness, following W3C Trace Context Level 2. The UUIDv7 variant bits sit outside those bytes, so a `ProbabilitySampler` keeps the configured share of UUIDv7 traces.

The deprecated [`TraceIdRatioBased`](https://opentelemetry.io/docs/specs/otel/trace/sdk/#traceidratiobased) sampler reads the low 64 bits in several SDKs (Java, Go, and Python), which include the variant bits. With UUIDv7 trace ids those bits always fall between 50% and 75% of their range, so a ratio of 0.5 or less keeps no traces and a ratio of 0.75 or more keeps every trace. OpenTelemetry SDKs keep `TraceIdRatioBased` behavior unchanged until at least January 1, 2027. SDKs SHOULD document this interaction where they install a UUIDv7 id generator.

## Reading a trace id

A reader that needs the creation time SHOULD parse the id as a UUID, check that its version is 7, and read the timestamp from hex characters 1–12.

Readers MUST NOT require trace ids to be UUIDv7. Older SDKs, other OpenTelemetry producers, and the legacy UUID id format produce other ids, and those ids remain valid.

## Where SDKs apply it

- **SDK-owned tracer providers.** When the SDK creates the OpenTelemetry tracer provider, it MUST install an id generator that produces UUIDv7 trace ids and random span ids.
- **User-owned tracer providers.** When the user builds the tracer provider, the SDK SHOULD expose the generator so the user can install it. For example, in Go: `sdktrace.WithIDGenerator(trace.UUIDv7IDGenerator())`.
- **Native span APIs.** In the default hex id format, a new root span MUST get a UUIDv7 `root_span_id`. In SDKs where a root span's `span_id` equals its `root_span_id`, that value is the UUIDv7.
- **Legacy UUID ids.** SDKs configured with the legacy UUID id format (see [Native SDK ID format and back-compat](distributed-tracing.md#native-sdk-id-format-and-back-compat)) are out of scope and keep their existing behavior.

### Continuing a trace

SDKs generate a trace id only for a new trace. When a span continues an existing trace, the SDK MUST reuse that trace's id exactly as received, whatever its format. This applies to a local parent span, an inbound W3C `traceparent` (see [Distributed tracing](distributed-tracing.md)), and an exported Braintrust span context. SDKs MUST NOT rewrite or validate the format of an incoming trace id.

## Tests

SDKs MUST test that:

- Each trace id generated for a new trace parses as a UUIDv7, and its timestamp falls between the times read before and after generation.
- A child span and a span started from an inbound `traceparent` keep the parent's trace id unchanged.

SDKs that draw `rand_b` from a random source SHOULD also test that the rightmost 56 bits of at least 10,000 trace ids fall below `2^56 / 10` in 8% to 12% of ids.

# SDK support

```yaml
id: trace-id-generation
name: Trace ID generation
category: Tracing
support:
  uuidv7-trace-ids:
    dotnet: "unknown"
    go: "no"
    java: "no"
    js: "no"
    python: "no"
    ruby: "unknown"
    rust: "no"
  id-generator-for-user-providers:
    dotnet: "unknown"
    go: "no"
    java: "no"
    js: "unknown"
    python: "no"
    ruby: "unknown"
    rust: "n/a"
```
