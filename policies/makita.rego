package makita

import rego.v1

default allow := false
default allow_destinations := false

allow if {
    input.method == "GET"
    input.resource.scheme == "https"
    input.expires_at_ns > time.now_ns()
    some source in data.makita_sources
    input.role in source.roles
    input.resource.host == source.host
    regex.match(source.path_pattern, input.resource.path)
    query_allowed(source)
}

query_allowed(source) if {
    input.tool == "fetch_public_url"
    object.get(input.resource, "query", "") == ""
    not "query_pattern" in object.keys(source)
}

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

candidates[capability] contains [-weight, id, hint] if {
    some id, source in data.makita_sources
    input.role in source.roles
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
