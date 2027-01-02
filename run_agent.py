#!/usr/bin/env python3
# Contains the one-off CLI. It runs a task with local inference and OPA lookup authorization.
"""Run a one-off agentMakita task with local inference and OPA authorization."""

import argparse
from base64 import b64encode
import json
import re
import shutil
import subprocess
import sys
from uuid import uuid4

from a2a_server import RpcError, ask_codex, diagnostic_text
from makita_config import (
    MODEL_HELP, add_config_argument, add_opa_argument, configure_limits, limit, load_config, local_environment, opa_port,
)
from opa_broker import PolicySession


# Run this helper on the Windows side of WSL. Exit codes carry failure categories only.
WINDOWS_LOCATION_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
try {
    Add-Type -AssemblyName System.Device
    $watcher = New-Object System.Device.Location.GeoCoordinateWatcher
    try {
        # Starting the provider and receiving its first position are separate events.
        $timer = [Diagnostics.Stopwatch]::StartNew()
        $watcher.Start($false)
        while ($timer.Elapsed.TotalSeconds -lt __SECONDS__) {
            if ($watcher.Permission -eq 'Denied') {
                exit 2
            }
            if ($watcher.Status -eq 'Disabled') {
                exit 4
            }
            $position = $watcher.Position.Location
            if (-not $position.IsUnknown) {
                @{ latitude = $position.Latitude; longitude = $position.Longitude } | ConvertTo-Json -Compress
                exit 0
            }
            Start-Sleep -Milliseconds __POLL_MS__
        }
        exit 3
    } finally {
        $watcher.Dispose()
    }
} catch {
    exit 1
}
"""


class LocationError(RuntimeError):
    """Report a location failure without exposing helper output."""


def requests_current_location(prompt: str) -> bool:
    """Recognize direct requests before accessing the Windows location provider."""
    question = " ".join(prompt.casefold().split()).rstrip("?! .")
    return re.fullmatch(
        r"(?:please )?(?:"
        r"(?:(?:tell|show)(?: me)?|find|get|report|what is|what's) my (?:current )?(?:location|coordinates)"
        r"|my (?:current )?(?:location|coordinates)"
        r"|where am i(?: right now| now| currently)?"
        r"|(?:which|what) hemisphere am i in"
        r")",
        question,
    ) is not None


def read_windows_location() -> tuple[float, float]:
    powershell = shutil.which("powershell.exe")
    if powershell is None:
        raise LocationError("Current location requires Windows PowerShell interop from WSL.")

    # Pass the helper as a command so Windows need not resolve a WSL file path.
    seconds = limit("infrastructure", "location_timeout_seconds")
    poll_ms = limit("infrastructure", "location_poll_interval_ms")
    script = WINDOWS_LOCATION_SCRIPT.replace("__SECONDS__", str(seconds)).replace("__POLL_MS__", str(poll_ms))
    command = b64encode(script.encode("utf-16le")).decode("ascii")
    try:
        result = subprocess.run(
            [powershell, "-NoProfile", "-Mta", "-EncodedCommand", command],
            stdin=subprocess.DEVNULL, capture_output=True, env=local_environment(),
            timeout=limit("infrastructure", "location_process_timeout_seconds"),
        )
    except subprocess.TimeoutExpired:
        raise LocationError("Windows location timed out. Try again or enter a city and state or ZIP code.") from None
    except OSError:
        raise LocationError("Could not start the Windows location helper from WSL.") from None

    if result.returncode == 2:
        raise LocationError("Windows denied location access. Check Windows Settings → Privacy & security → Location.")
    if result.returncode == 3:
        raise LocationError(f"Windows location was enabled but did not get a fix within {seconds} seconds.")
    if result.returncode == 4:
        raise LocationError("Windows reported that its location provider is disabled. "
                            "Check Windows Settings → Privacy & security → Location.")
    if result.returncode:
        raise LocationError("The Windows location helper failed. Check WSL interop and Windows location settings.")

    try:
        position = json.loads(result.stdout)
        latitude, longitude = position["latitude"], position["longitude"]
        if (type(latitude) not in (int, float) or type(longitude) not in (int, float)
                or not -90 <= latitude <= 90 or not -180 <= longitude <= 180):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise LocationError("Windows returned an invalid location reading.") from None
    return float(latitude), float(longitude)


# Read the task and settings, run local inference with an OPA session, and print the result.
def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, epilog=MODEL_HELP)
    add_config_argument(parser)
    add_opa_argument(parser)
    parser.add_argument("prompt", help="Task for agentMakita")
    parser.add_argument("--model", help="Override the LM Studio model ID")
    parser.add_argument("--use-current-location", action=argparse.BooleanOptionalAction, default=True,
                        help="Allow a one-time Windows location reading for direct location requests (default)")
    args = parser.parse_args()
    if not args.prompt.strip():
        parser.error("Provide a non-empty task prompt.")

    config = load_config(parser, args)
    configure_limits(config)
    settings = config.get("one_off", {})
    model = args.model or settings.get("model") or settings.get("local", {}).get("model")
    prompt = args.prompt
    policy = None
    try:
        if args.use_current_location and requests_current_location(prompt):
            latitude, longitude = read_windows_location()
            prompt = (
                f"One-time Windows device location (decimal degrees): latitude {latitude}, longitude {longitude}."
                f"\n\nTask: {prompt}"
            )
        else:
            policy = PolicySession(opa_port(parser, args, config), str(uuid4()), "standalone",
                                   max_https_response_kib=config.get("a2a", {}).get("max_https_response_kib"))
        reply = ask_codex(prompt, model=model, policy=policy, model_role="one_off")
    except (LocationError, RpcError) as error:
        print(error, file=sys.stderr)
        return 1
    if reply.diagnostics:
        print(diagnostic_text(reply.diagnostics), file=sys.stderr)
    print(reply.text)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print(file=sys.stderr)
        sys.exit(130)
