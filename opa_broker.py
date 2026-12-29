# Contains the OPA client and HTTPS broker. It authorizes actions and their resolved destinations before fetching.
"""Authorize and execute a single public HTTPS action."""

import argparse
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPSConnection, HTTPException
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from git_privacy import RULES
from makita_config import local_environment

TOOL = "fetch_public_url"
QUERY_TOOL = "fetch_public_url_with_query"
ACTION_SECONDS = 12
MAX_BODY = 64 * 1024
DOMAIN = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?",
    re.ASCII | re.IGNORECASE,
)
PUBLIC_PATH = re.compile(r"/[a-zA-Z0-9._~,/+-]*")
PUBLIC_QUERY = re.compile(r"(?:[a-zA-Z0-9._~,+&=\-]|%[0-9a-fA-F]{2})+")
IPV6_UNICAST = ipaddress.IPv6Network("2000::/3")


@dataclass(frozen=True)
class PolicySession:
    port: int
    run_id: str
    role: str


class ActionError(Exception):
    pass


# Validate a public HTTPS URL and return the host, path, and optional query for OPA.
def resource(url: object) -> dict:
    if not isinstance(url, str) or len(url) > 2048 or not url.startswith("https://"):
        raise ActionError("Use a public HTTPS URL.")
    if re.search(RULES["provider credential"], unquote(url)):
        raise ActionError("Public lookup URL contains a possible provider credential.")
    try:
        parts = urlsplit(url)
    except ValueError:
        raise ActionError("Invalid HTTPS URL.") from None
    host = parts.hostname
    path = parts.path or "/"
    query = f"?{parts.query}" if parts.query else ""
    if (not host or not DOMAIN.fullmatch(host) or len(host) > 253
            or parts.netloc.lower() != host
            or not PUBLIC_PATH.fullmatch(path) or "//" in path
            or any(segment in {".", ".."} for segment in path.split("/"))
            or url != f"https://{parts.netloc}{parts.path}{query}"):
        raise ActionError("Use a public hostname and plain path without credentials, ports, or fragments.")
    if query and not PUBLIC_QUERY.fullmatch(parts.query):
        raise ActionError("Use a URL-encoded query that matches the OPA source template.")
    target = {"scheme": "https", "host": host, "path": path}
    if query:
        target["query"] = parts.query
    return target


# Query a local OPA rule and return the result from its size-limited JSON response.
def policy_query(port: int, rule: str, inputs: dict) -> object:
    connection = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("POST", f"/v1/data/makita/{rule}", json.dumps({"input": inputs}),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise ActionError(f"OPA decision endpoint returned HTTP {response.status}.")
        body = response.read(MAX_BODY + 1)
        if len(body) > MAX_BODY:
            raise ActionError("OPA decision exceeded 64 KiB.")
        decision = json.loads(body)
    except (OSError, HTTPException, ValueError, RecursionError):
        raise ActionError("OPA decision unavailable or invalid. Check the local OPA service and policy.") from None
    finally:
        connection.close()
    return decision.get("result") if isinstance(decision, dict) else None


# Require an explicit true decision from OPA before proceeding with the action.
def authorize(port: int, action: dict, *, rule: str = "allow") -> None:
    decision = policy_query(port, rule, action)
    if type(decision) is not bool:
        raise ActionError(f"OPA did not return a boolean decision. Check that data.makita.{rule} is loaded.")
    if not decision:
        if rule == "allow_destinations":
            raise ActionError("OPA denied the resolved destinations. A country is blocked or unknown, "
                              "or the URL authorization is no longer valid.")
        raise ActionError("OPA denied this action.")


# Format OPA's ranked source catalog for the current role and explain how to use it.
def source_guidance(session: PolicySession) -> str:
    role = "worker" if session.role == "planner" else session.role
    try:
        sources = policy_query(session.port, "sources", {"role": role})
    except ActionError:
        sources = None
    if not isinstance(sources, dict):
        return ("OPA source preferences are unavailable. Do not guess a provider. "
                "A URL supplied by the user still requires OPA authorization.\n")
    return (
        f"OPA source catalog for role {role}, grouped by capability (highest preference first):\n"
        f"{json.dumps(sources)}\n"
        "Match the required capability first and prefer the first source whose URL can be constructed "
        "with known inputs or successful lookup results. Carry the selected URL templates and their "
        "prerequisites into delegated lookup tasks. Keep dependent lookups together. "
        "For current weather at a named place, use a matching current-conditions source. "
        "If it needs coordinates and the user supplied a public place name, use the configured place geocoder "
        "first, then use its coordinates in the current-weather URL. Delegate both steps to the same worker "
        "instead of asking the user for coordinates the geocoder can supply. "
        "Ask for clarification if the results do not identify the requested place. "
        "Prefer station observations when available. Label modeled current conditions as estimates. "
        "If the user specifically asks for measured observations, require a station observation source. "
        "If there is no suitable configured source, explain the gap instead of guessing a provider. "
        "Use explicit URLs supplied by the user as requested, subject to OPA authorization.\n"
    )


# Check that a resolved address is suitable for a public HTTPS connection.
def public_address(address: tuple) -> bool:
    ip = ipaddress.ip_address(address[0])
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.scope_id or (len(address) > 3 and address[3]):
            return False
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip not in IPV6_UNICAST or ip.sixtofour or ip.teredo:
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved)


# Resolve the hostname and reject the entire result if any address is nonpublic.
def resolve_public(host: str) -> list:
    try:
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise ActionError("Public HTTPS hostname resolution failed.") from None
    if not addresses or any(not public_address(address) for _, _, _, _, address in addresses):
        raise ActionError("The hostname did not resolve exclusively to public addresses.")
    return addresses


# Look up the country of each resolved address in the local GeoIP database.
def destination_countries(addresses: list) -> list[str | None]:
    try:
        import maxminddb
    except ImportError:
        raise ActionError("GeoIP reader unavailable. agentMakita requires the maxminddb Python package.") from None

    path = os.environ.get("MAKITA_GEOIP_DB") or Path.home() / ".local/share/agentmakita/GeoLite2-Country.mmdb"
    countries = []
    try:
        with maxminddb.open_database(str(path)) as database:
            for _, _, _, _, address in addresses:
                ip = ipaddress.ip_address(address[0])
                if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
                    ip = ip.ipv4_mapped
                record = database.get(str(ip))
                country = record.get("country") if isinstance(record, dict) else None
                code = country.get("iso_code") if isinstance(country, dict) else None
                countries.append(code if isinstance(code, str) else None)
    except (OSError, ValueError, maxminddb.InvalidDatabaseError):
        raise ActionError("GeoIP database unavailable or invalid. Check the local Country MMDB file.") from None
    return countries


# Fetch a bounded text or JSON response from a vetted address and verify TLS for the original host.
def fetch(target: dict, addresses: list) -> str:
    host = target["host"]

    # Try the vetted addresses in order and return the first connected socket.
    def connect(_address, timeout, _source_address):
        # Connect to a vetted address directly. HTTPSConnection still verifies TLS for host.
        for family, kind, protocol, _, address in addresses:
            connection = socket.socket(family, kind, protocol)
            try:
                connection.settimeout(timeout)
                connection.connect(address)
                return connection
            except OSError:
                connection.close()
        raise OSError("connection failed")

    connection = HTTPSConnection(host, timeout=5)
    connection._create_connection = connect
    try:
        request_target = target["path"]
        if "query" in target:
            request_target += f"?{target['query']}"
        connection.request("GET", request_target, headers={"User-Agent": "agentMakita/OPA",
                                                           "Accept": "application/json, text/*"})
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            raise ActionError(f"Public endpoint returned HTTP {response.status}.")
        content_type = response.headers.get_content_type()
        if not (content_type.startswith("text/") or content_type == "application/json"
                or content_type.endswith("+json")):
            raise ActionError("The public endpoint did not return text or JSON.")
        data = response.read(MAX_BODY + 1)
        if len(data) > MAX_BODY:
            raise ActionError("Public HTTPS response exceeded 64 KiB.")
        return data.decode("utf-8", errors="replace")
    except (OSError, HTTPException):
        raise ActionError("Public HTTPS connection, TLS verification, or response read failed.") from None
    finally:
        connection.close()


# Check URL and destination policy within the action's deadline and return the fetch outcome.
def execute(port: int, action: dict) -> dict:
    try:
        authorize(port, action)
        if time.time_ns() >= action["expires_at_ns"]:
            raise ActionError("The authorization deadline expired.")
        addresses = resolve_public(action["resource"]["host"])
        countries = destination_countries(addresses)
        authorize(port, {**action, "destination_countries": countries}, rule="allow_destinations")
        if time.time_ns() >= action["expires_at_ns"]:
            raise ActionError("The authorization deadline expired.")
        return {"status": "succeeded", "text": fetch(action["resource"], addresses)}
    except ActionError as error:
        return {"status": "blocked or failed", "text": str(error)}


# Run one uniquely identified lookup in a time-limited subprocess and return its output and diagnostic.
def perform_action(url: str, session: PolicySession, invocation_id: str) -> tuple[str, str]:
    action_id = str(uuid4())
    started = time.monotonic()
    try:
        target = resource(url)
        # Use a distinct tool ID so policies predating query support reject these requests.
        action = {
            "action_id": action_id, "run_id": session.run_id, "invocation_id": invocation_id,
            "role": session.role, "tool": QUERY_TOOL if "query" in target else TOOL,
            "method": "GET", "resource": target,
            "expires_at_ns": time.time_ns() + ACTION_SECONDS * 1_000_000_000,
        }
        # Supervise the entire action, including OPA, DNS and reads, against one hard deadline.
        result = subprocess.run(
            [sys.executable, "-B", str(Path(__file__).resolve()), "--execute", str(session.port)],
            input=json.dumps(action), text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
            timeout=ACTION_SECONDS - (time.monotonic() - started), env=local_environment(),
        )
        result = json.loads(result.stdout)
    except ActionError as error:
        result = {"status": "blocked or failed", "text": str(error)}
    except subprocess.TimeoutExpired:
        result = {"status": "blocked or failed", "text": "The OPA action exceeded its deadline."}
    except (OSError, subprocess.SubprocessError, ValueError):
        result = {"status": "blocked or failed", "text": "The OPA action could not run."}
    label = f"OPA action {action_id}"
    failed = result["status"] != "succeeded"
    note = f"{label}: {result['text'] if failed else 'public HTTPS GET succeeded.'}"
    return (note if failed else f"{label} returned:\n{result['text']}"), note


# Read an action from standard input, execute it against the selected OPA port, and print the JSON result.
def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(execute(args.execute, json.load(sys.stdin))))


if __name__ == "__main__":
    main()
