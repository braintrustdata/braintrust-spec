# SDK HTTP User-Agent

## Product token

The SDK MUST include `braintrust-sdk-<language>/<sdk-version>` in the HTTP
`User-Agent` header by default. Use the language identifier `dotnet`, `go`,
`java`, `javascript`, `python`, `ruby`, or `rust`.

Use the version of the installed SDK package or module, including any prerelease
suffix. For example, version 1.2.3 of the Python SDK sends
`User-Agent: braintrust-sdk-python/1.2.3`. Unversioned development builds MAY
use `devel`.

## Request scope

- Apply the default to SDK-managed HTTP requests to Braintrust. This includes
  login, REST APIs, native ingestion, and OTLP/HTTP export configured by the
  SDK for Braintrust. Apply it to configured Braintrust endpoints, including
  self-hosted deployments.
- Scope the default to Braintrust request paths. The SDK MUST NOT inject the
  token on direct requests to model providers, other third-party services, or
  signed object-storage URLs. When the SDK controls redirect handling, it MUST
  omit its token from redirects to non-Braintrust destinations.
- An SDK MUST respect an explicit caller-supplied `User-Agent`, regardless of
  header name casing. Caller-managed exporters and transports may control
  their own headers.
- For OTLP/HTTP, the SDK SHOULD preserve the exporter’s existing identifier
  alongside the Braintrust token. The order of the identifiers is unspecified.
- If the runtime or exporter controls the header and cannot reliably send
  the token, keep the runtime or exporter default. This includes browsers that
  control their own `User-Agent`.

# SDK support

```yaml
id: sdk-user-agent
name: SDK HTTP User-Agent
category: Configuration
support:
  sdk-user-agent:
    dotnet: "unknown"
    go: "unknown"
    java: "unknown"
    js: "unknown"
    python: "unknown"
    ruby: "unknown"
    rust: "unknown"
```
