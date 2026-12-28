package system.authz

import rego.v1

default allow := false

# With --authorization=basic, only expose the read-only decision and health endpoints.
allow if {
    input.method == "POST"
    input.path == ["v1", "data", "makita", "allow"]
}

allow if {
    input.method == "GET"
    input.path == ["health"]
}
