package system.authz

import rego.v1

default allow := false

# With --authorization=basic, only expose the read-only policy and health endpoints.
allow if {
    input.method == "POST"
    input.path in {
        ["v1", "data", "makita", "allow"],
        ["v1", "data", "makita", "allow_destinations"],
        ["v1", "data", "makita", "sources"],
    }
}

allow if {
    input.method == "GET"
    input.path == ["health"]
}
