# SDK HTTP User-Agent

## Header

The SDK MUST send `x-bt-user-agent: <sdk-name>/<sdk-version>` on requests
in scope. The standard HTTP `User-Agent` keeps its normal transport or
caller-configured value.

HTTP header names are case-insensitive.

The version MUST be the installed SDK package or module version, including any
prerelease suffix. For example, version 1.2.3 of the Python SDK sends
`x-bt-user-agent: braintrust-sdk-python/1.2.3`.

## Request scope

- Send the header on SDK-managed HTTP requests to Braintrust. This includes
  login, REST APIs, native ingestion, and OTLP/HTTP export configured by the
  SDK for Braintrust. Apply it to configured Braintrust endpoints, including
  self-hosted deployments.
- The SDK MUST NOT add the header to direct requests to model providers,
  other third-party services, or signed object-storage URLs. When the SDK
  controls redirect handling, it MUST omit the header from requests redirected
  to non-Braintrust destinations.
- For SDK-configured OTLP/HTTP, set `x-bt-user-agent` through the exporter’s
  request headers. Caller-managed exporters and transports control their own
  headers.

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
