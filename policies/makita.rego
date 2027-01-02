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
    source.host != "*"
}

source_available(source) if {
    object.get(source, "enabled", true) == true
    input.role in source.roles
    source.host == "*"
    domain_blocklist_valid
}

domain_blocklist_valid if {
    is_array(data.makita_blocked_domains)
    every domain in data.makita_blocked_domains {
        is_string(domain)
        regex.match("^(?i)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$", domain)
    }
}

# The generic source grants the existing general_web_search capability to an
# authenticated worker. It permits public HTTPS pages on arbitrary hosts;
# explicit domain blocks and destination-country checks still apply.
any_domain_source := {
    "enabled": data.makita_allow_any_domain == true,
    "host": "*",
    "path_pattern": "^/.*$",
    "query_pattern": "^[a-zA-Z0-9._~,+&=%-]+$",
    "path_template": "{https_url}",
    "roles": ["worker", "standalone"],
    "capability": "general_web_search",
    "weight": 0,
    "notes": "Fetch a public HTTPS URL from any host unless its domain is blocked or its resolved destination country is blocked.",
}

all_sources := object.union(data.makita_sources, {"any_https_domain": any_domain_source})

blocked_domain(host) if {
    some domain in data.makita_blocked_domains
    is_string(domain)
    host == lower(domain)
}

blocked_domain(host) if {
    some domain in data.makita_blocked_domains
    is_string(domain)
    endswith(host, sprintf(".%s", [lower(domain)]))
}

# Narrow one set of sources for both enforcement and diagnostics. Several
# capabilities can share a host, so a hostname alone may not identify one.
host_matches contains s if {
    some s in all_sources
    domain_blocklist_valid
    not blocked_domain(input.resource.host)
    s.host == input.resource.host
}

host_matches contains s if {
    some s in all_sources
    domain_blocklist_valid
    not blocked_domain(input.resource.host)
    s.host == "*"
}
path_matches := {s | some s in host_matches; regex.match(s.path_pattern, input.resource.path)}
url_matches := {s | some s in path_matches; query_allowed(s)}
available_matches := {s | some s in url_matches; source_available(s)}

# Allow an unexpired HTTPS GET only when an enabled catalog or generic source
# matches the role, host, path, and query.
allow if {
    input.method == "GET"
    input.resource.scheme == "https"
    is_number(input.expires_at_ns)
    input.expires_at_ns > time.now_ns()
    some source in available_matches
    identity_allowed(source)
}

# Permit the plain fetch tool when the URL has no query and the source expects none.
query_allowed(source) if {
    input.tool == "fetch_public_url"
    object.get(input.resource, "query", "") == ""
    not "query_pattern" in object.keys(source)
}

query_allowed(source) if {
    input.tool == "fetch_public_url"
    object.get(input.resource, "query", "") == ""
    source.host == "*"
}

# Bind each catalog template and its enforcement pattern to the same bounded integer.
with_count(source, value) := value if {
    not "result_limit" in object.keys(source)
} else := replace(value, "RESULT_COUNT", sprintf("%d", [count_value])) if {
    counts := object.get(input, "result_counts", {})
    count_value := object.get(counts, source.result_limit, 10)
    count_value in numbers.range(1, 10)
}

# Permit the query fetch tool when the supplied query matches the source's configured pattern.
query_allowed(source) if {
    input.tool == "fetch_public_url_with_query"
    input.resource.query != ""
    regex.match(with_count(source, source.query_pattern), input.resource.query)
}

known_country(country) if {
    is_string(country)
    regex.match("^[A-Z]{2}$", country)
}

# The broker filters citations locally without sending result text to OPA.
search_blocked_countries := data.makita_blocked_destination_countries

# Each DNS answer needs a known country outside the blocked set before HTTPS.
allow_destinations if {
    allow
    blocked := data.makita_blocked_destination_countries
    is_array(blocked)
    is_array(input.destination_countries)
    count(input.destination_countries) > 0
    every country in input.destination_countries {
        known_country(country)
        not country in blocked
    }
}

# Return only the matching capabilities permitted for this identity.
approval := names if {
    allow_destinations
    names := {s.capability | some s in available_matches; identity_allowed(s)}
}

# Return only a fixed reason code and catalog names, never URL components or JWT claims.
denial := {"reason": denial_reason, "capabilities": names} if {
    names := {s.capability | some s in closest_matches}
}

closest_matches := available_matches if count(available_matches) > 0
else := url_matches if count(url_matches) > 0
else := path_matches if count(path_matches) > 0
else := host_matches

denial_reason := "expired" if input.expires_at_ns <= time.now_ns()
else := "domain_blocklist" if not domain_blocklist_valid
else := "blocked_domain" if blocked_domain(input.resource.host)
else := "host" if count(host_matches) == 0
else := "path" if count(path_matches) == 0
else := "query" if count(url_matches) == 0
else := "disabled" if {
    every s in url_matches { object.get(s, "enabled", true) != true }
}
else := "role" if count(available_matches) == 0
else := "identity" if {
    input.role == "worker"
    not verified_worker_caps
}
else := "capability" if {
    input.role == "worker"
    every s in available_matches { not identity_allowed(s) }
}
else := "country_policy" if {
    allow
    input.destination_countries
    not is_array(data.makita_blocked_destination_countries)
}
else := "country_blocked" if {
    allow
    some country in input.destination_countries
    country in data.makita_blocked_destination_countries
}
else := "country_unknown" if {
    allow
    input.destination_countries
    not allow_destinations
}
else := "unavailable"

# Group sources by capability and sort each group by descending weight, then by ID.
sources := {capability: ranked |
    some capability, _ in candidates
    ranked := [entry[2] | some entry in sort(candidates[capability])]
}

# Build sortable catalog entries from valid source definitions available to the caller's role.
candidates[capability] contains [-weight, id, hint] if {
    some id, source in all_sources
    source_available(source)
    regex.is_valid(source.path_pattern)
    regex.is_valid(with_count(source, object.get(source, "query_pattern", "^$")))
    capability := source.capability
    is_string(capability)
    is_string(source.host)
    is_string(source.path_template)
    weight := object.get(source, "weight", 0)
    is_number(weight)
    hint := {
        "id": id,
        "url_template": source_url_template(source),
        "notes": object.get(source, "notes", ""),
    }
}

source_url_template(source) := sprintf("https://%s%s", [source.host, with_count(source, source.path_template)]) if source.host != "*"
source_url_template(source) := "{https_url}" if source.host == "*"
