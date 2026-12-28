package makita

import rego.v1

default allow := false

# Only public US National Weather Service point metadata and grid forecasts.
allow if {
    input.tool == "fetch_public_url"
    input.method == "GET"
    input.resource.scheme == "https"
    input.resource.host == "api.weather.gov"
    input.role in {"standalone", "worker"}
    input.expires_at_ns > time.now_ns()
    weather_path
}

weather_path if {
    regex.match(`^/points/-?[0-9]+(\.[0-9]+)?,-?[0-9]+(\.[0-9]+)?$`, input.resource.path)
}

weather_path if {
    regex.match(`^/gridpoints/[A-Z]{3}/[0-9]+,[0-9]+/forecast(/hourly)?$`, input.resource.path)
}
