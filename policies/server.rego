# Defines which HTTP requests OPA accepts when its API authorization is enabled.
package system.authz

import rego.v1

# Deny requests that do not match an approved endpoint and method.
default allow := false

# Allow POST requests for lookups, destinations, search filtering, diagnostics, the catalog and the identity probe.
allow if {
    input.method == "POST"
    input.path in {
        ["v1", "data", "makita", "allow"],
        ["v1", "data", "makita", "allow_destinations"],
        ["v1", "data", "makita", "search_blocked_countries"],
        ["v1", "data", "makita", "worker_allow"],
        ["v1", "data", "makita", "worker_allow_destinations"],
        ["v1", "data", "makita", "worker_ready"],
        ["v1", "data", "makita", "approval"],
        ["v1", "data", "makita", "denial"],
        ["v1", "data", "makita", "sources"],
    }
}

# Allow GET requests to check OPA health.
allow if {
    input.method == "GET"
    input.path == ["health"]
}
