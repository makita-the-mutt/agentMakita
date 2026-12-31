# Defines which public HTTPS actions and destinations OPA allows and how it ranks sources by role.
package makita

import rego.v1

# Deny actions and destinations unless the corresponding authorization rule succeeds.
default allow := false
default allow_destinations := false

# Dedicated endpoints make worker requests fail closed on pre-identity policy versions.
default worker_allow := false
default worker_allow_destinations := false
default worker_ready := false

# A startup probe proves trust in the signer without granting any lookup.
worker_ready if {
    verified_worker_caps == []
}

worker_allow if {
    input.role == "worker"
    allow
}

worker_allow_destinations if {
    input.role == "worker"
    allow_destinations
}

identity_allowed(_) if {
    input.role in {"standalone", "synthesizer"}
    not "worker_token" in object.keys(input)
}

# The verification key comes only from local policy data. Check the signed nanosecond
# deadline as well as the JWT NumericDate, which is rounded up to a whole second.
identity_allowed(source) if {
    source.capability in verified_worker_caps
}

verified_worker_caps := claims.caps if {
    input.role == "worker"
    [true, _, claims] = io.jwt.decode_verify(input.worker_token, {
        "cert": data.makita_worker_public_key,
        "alg": "ES256",
        "iss": "agentmakita:orchestrator",
        "aud": "agentmakita:worker",
        "time": time.now_ns(),
    })
    claims.role == input.role
    claims.run_id == input.run_id
    claims.invocation_id == input.invocation_id
    claims.sub == sprintf("agentmakita:worker:%s:%s", [input.run_id, input.invocation_id])
    is_string(input.action_id)
    input.action_id != ""
    is_number(claims.exp)
    is_number(claims.expires_at_ns)
    claims.expires_at_ns <= claims.exp * 1000000000
    is_number(input.expires_at_ns)
    input.expires_at_ns > time.now_ns()
    input.expires_at_ns <= claims.expires_at_ns
    is_array(claims.caps)
}

# Apply the same switch to discovery and enforcement, including already signed assignments.
source_available(source) if {
    object.get(source, "enabled", true) == true
    input.role in source.roles
}

# Allow an unexpired HTTPS GET only when a configured source matches the role, host, path, and query.
allow if {
    input.method == "GET"
    input.resource.scheme == "https"
    is_number(input.expires_at_ns)
    input.expires_at_ns > time.now_ns()
    some source in data.makita_sources
    source_available(source)
    input.resource.host == source.host
    regex.match(source.path_pattern, input.resource.path)
    query_allowed(source)
    identity_allowed(source)
}

# Permit the plain fetch tool when the URL has no query and the source expects none.
query_allowed(source) if {
    input.tool == "fetch_public_url"
    object.get(input.resource, "query", "") == ""
    not "query_pattern" in object.keys(source)
}

# Permit the query fetch tool when the supplied query matches the source's configured pattern.
query_allowed(source) if {
    input.tool == "fetch_public_url_with_query"
    input.resource.query != ""
    regex.match(source.query_pattern, input.resource.query)
}

# Each DNS answer needs a known country outside the blocked set before HTTPS.
allow_destinations if {
    allow
    blocked := data.makita_blocked_destination_countries
    is_array(blocked)
    is_array(input.destination_countries)
    count(input.destination_countries) > 0
    every country in input.destination_countries {
        is_string(country)
        regex.match("^[A-Z]{2}$", country)
        not country in blocked
    }
}

# Group sources by capability and sort each group by descending weight, then by ID.
sources := {capability: ranked |
    some capability, _ in candidates
    ranked := [entry[2] | some entry in sort(candidates[capability])]
}

# Build sortable catalog entries from valid source definitions available to the caller's role.
candidates[capability] contains [-weight, id, hint] if {
    some id, source in data.makita_sources
    source_available(source)
    regex.is_valid(source.path_pattern)
    regex.is_valid(object.get(source, "query_pattern", "^$"))
    capability := source.capability
    is_string(capability)
    is_string(source.host)
    is_string(source.path_template)
    weight := object.get(source, "weight", 0)
    is_number(weight)
    hint := {
        "id": id,
        "url_template": sprintf("https://%s%s", [source.host, source.path_template]),
        "notes": object.get(source, "notes", ""),
    }
}
