# Trace ID Generation Feature Spec

## Overview

When an SDK starts a new trace, it generates the trace's `root_span_id`. In OpenTelemetry terms this is the 16-byte trace id. SDKs MUST generate it as a **time-ordered trace id**: the high bits hold the creation time in milliseconds, and the low 64 bits are random.

Time-ordered ids let the backend store and look up the spans of one trace close together, and let it estimate when a trace started from the id alone. Random low bits keep the id compatible with OpenTelemetry ratio samplers.

This spec covers trace ids only. Span ids are unchanged: SDKs MUST keep generating a random, non-zero 8-byte span id for each span.

## Layout

A time-ordered trace id is 128 bits, written as 32 lowercase hex characters with no dashes.

| Bits (from most significant) | Width | Hex characters | Value                                                  |
|------------------------------|-------|----------------|--------------------------------------------------------|
| 127–80                       | 48    | 1–12           | Unix time in milliseconds, big-endian                  |
| 79–76                        | 4     | 13             | Version, always `7`                                    |
| 75–74                        | 2     | 14 (top bits)  | Marker, always binary `10`                             |
| 73–64                        | 10    | 14–16          | Random                                                 |
| 63–0                         | 64    | 17–32          | Random                                                 |

The first 64 bits match a [UUIDv7 (RFC 9562)](https://www.rfc-editor.org/rfc/rfc9562#name-uuid-version-7) with the marker in the top bits of `rand_a`. The last 64 bits do **not** contain the UUID variant bits. This is deliberate (see [Why the low 64 bits stay random](#why-the-low-64-bits-stay-random)).

Every time-ordered trace id matches:

```
^[0-9a-f]{12}7[89ab][0-9a-f]{18}$
```

Example, generated at `2026-12-09T00:00:00Z` (`0x01a258199000` ms):

```
01a258199000 7 8b1 dd332da26ee6f175
└─ time ms ─┘ │ └┬┘ └──── random ───┘
           version marker + random
```

Without spaces: `01a25819900078b1dd332da26ee6f175`.

### Generation

1. Read the current Unix time in milliseconds. Keep the low 48 bits.
2. Draw 74 random bits.
3. Build the id as `time << 80 | 0x7 << 76 | 0b10 << 74 | random74`.
4. Encode it as 32 lowercase hex characters.

Reference implementation (Python):

```python
import secrets
import time


def time_ordered_trace_id() -> str:
    unix_ms = time.time_ns() // 1_000_000
    value = (unix_ms & 0xFFFFFFFFFFFF) << 80 | 0x7 << 76 | 0b10 << 74 | secrets.randbits(74)
    return f"{value:032x}"
```

An SDK MAY start from a UUIDv7 library value for the first 8 bytes, then set the marker and replace the last 8 bytes with random bytes. For example, in Go:

```go
traceID := oteltrace.TraceID(uuid.Must(uuid.NewV7()))
traceID[6] = traceID[6]&0xf3 | 0x08
binary.BigEndian.PutUint64(traceID[8:], rand.Uint64())
```

SDKs MUST NOT use a UUIDv7 library value unchanged:

- A standard UUIDv7 sets the variant bits in byte 8, which breaks ratio sampling.
- Some libraries put a monotonic counter in `rand_a` (for example, the npm `uuid` package). That counter's top bit is `0`, so the id never matches the marker.

The random bits SHOULD come from a source suitable for OpenTelemetry ids, such as the language's default fast random generator. They do not need to be cryptographically secure. The trace id MUST NOT be all zeros. With the version nibble set this cannot happen.

### Why the low 64 bits stay random

OpenTelemetry `TraceIdRatioBased` samplers read the low 64 bits of the trace id and treat them as uniformly distributed:

- Java compares the low 64 bits as a signed `long`.
- Go compares `traceID[8:16] >> 1` against `fraction * 2^63`.
- Python compares `trace_id & (2^64 - 1)`.

A standard UUIDv7 fixes the top two bits of byte 8 to `10`, so the low 64 bits always fall between 50% and 75% of their range. With such ids a sampler configured for a ratio of 0.5 or less keeps no traces, and a ratio of 0.75 or more keeps every trace. Keeping all 64 low bits random preserves the configured rate.

### Why the marker

Because the variant bits are random, these ids are not valid RFC 9562 UUIDs. Python's `uuid.UUID.version` returns `None`, the npm `uuid` package rejects them, and PostgreSQL's `uuid_extract_version` returns `NULL`. The `10` marker in the top bits of hex character 14 lets readers tell a time-ordered id from a random one without a UUID library. A random 128-bit id matches the pattern by chance with probability 1/64. Checking that the decoded timestamp falls within a plausible window reduces this to about 1 in 280,000.

## Reading a trace id

A reader that needs the creation time SHOULD:

1. Check the id against `^[0-9a-f]{12}7[89ab][0-9a-f]{18}$`.
2. Parse hex characters 1–12 as an unsigned 48-bit integer of Unix milliseconds.
3. Optionally reject a timestamp outside a plausible window, for example more than a day in the future.

Readers MUST NOT require trace ids to have this layout. Older SDKs, other OpenTelemetry producers, and the legacy UUID id format produce ids that do not match, and those ids remain valid.

## Where SDKs apply it

- **SDK-owned tracer providers.** When the SDK creates the OpenTelemetry tracer provider, it MUST install an id generator that produces time-ordered trace ids and random span ids.
- **User-owned tracer providers.** When the user builds the tracer provider, the SDK SHOULD expose the generator so the user can install it. For example, in Go: `sdktrace.WithIDGenerator(trace.TimeOrderedIDGenerator())`.
- **Native span APIs.** In the default hex id format, a new root span MUST get a time-ordered `root_span_id`. In SDKs where a root span's `span_id` equals its `root_span_id`, that value is the time-ordered id.
- **Legacy UUID ids.** SDKs configured with the legacy UUID id format (see [Native SDK ID format and back-compat](distributed-tracing.md#native-sdk-id-format-and-back-compat)) are out of scope and keep their existing behavior.

### Continuing a trace

SDKs generate a trace id only for a new trace. When a span continues an existing trace, the SDK MUST reuse that trace's id exactly as received, whatever its layout. This applies to a local parent span, an inbound W3C `traceparent` (see [Distributed tracing](distributed-tracing.md)), and an exported Braintrust span context. SDKs MUST NOT rewrite or validate the layout of an incoming trace id.

## Tests

SDKs MUST test that:

- Each trace id generated for a new trace matches `^[0-9a-f]{12}7[89ab][0-9a-f]{18}$`, and its decoded timestamp falls between the times read before and after generation.
- With an OpenTelemetry `TraceIdRatioBased` sampler at ratio 0.1, the sampled share of at least 10,000 new traces is within 0.08 to 0.12. SDKs whose tracer provider is not OpenTelemetry MAY instead check that the low 64 bits, read as an unsigned integer, fall below `2^64 / 10` in 8% to 12% of ids. Reading hex characters 17–24 as an unsigned 32-bit integer and comparing it with `2^32 / 10` is equivalent. The check MUST include bits 63–62, where a standard UUIDv7 puts its variant bits.
- A child span and a span started from an inbound `traceparent` keep the parent's trace id unchanged.

# SDK support

```yaml
id: trace-id-generation
name: Trace ID generation
category: Tracing
support:
  time-ordered-trace-ids:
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
