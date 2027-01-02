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
import stat
import subprocess
import sys
import time
import unicodedata
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4

from git_privacy import RULES
from makita_config import (
    BRAVE_KEY_ALIASES, BRAVE_KEY_ENV, PROVIDER_COUNTS, child_limits, configure_limits,
    https_response_bytes, limit, local_environment, shared_defaults,
)
from worker_identity import SECOND, WorkerIdentity

TOOL = "fetch_public_url"
QUERY_TOOL = "fetch_public_url_with_query"
BRAVE_HOST = "api.search.brave.com"
BRAVE_KEY_PATH = Path.home() / ".config" / "agentmakita" / "brave_search_api_key"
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
    identity: WorkerIdentity | None = None
    max_https_response_kib: int | None = None


class ActionError(Exception):
    pass


class PolicyDenied(ActionError):
    """A local diagnostic for a negative OPA decision."""


QUERY_DENIED = ("OPA country policy denied this search because it targets a blocked country domain. "
                "No request was sent to Brave Search.")
QUERY_UNAVAILABLE = "OPA country policy unavailable or invalid. Search request withheld."
SEARCH_DENIED = "OPA country policy blocked all usable results for this search. No content was returned."
SEARCH_LIMITED = "OPA country policy blocked some search results."
SEARCH_UNAVAILABLE = "OPA country policy unavailable or invalid. Search results withheld."


def with_policy_notice(answer: str, notes: list[str]) -> str:
    """Keep confirmed policy outcomes visible even when a model omits them."""
    outcomes = [note.partition(": ")[2] for note in notes if note.startswith("OPA action ")]
    notices = []
    rejected = sum(outcome.startswith(QUERY_DENIED) for outcome in outcomes)
    denied = sum(outcome.startswith(SEARCH_DENIED) for outcome in outcomes)
    limited = sum(outcome.startswith(SEARCH_LIMITED) for outcome in outcomes)
    if rejected:
        searches = "one search" if rejected == 1 else f"{rejected} searches"
        notices.append(f"OPA country policy stopped {searches} before contacting Brave Search "
                       "because the search terms included a blocked country domain.")
    if denied:
        searches = "One search" if denied == 1 else f"{denied} searches"
        notices.append(f"{searches} returned no usable content because OPA country policy blocked every result.")
    if limited:
        other = "other " if denied else ""
        searches = f"one {other}search" if limited == 1 else f"{limited} {other}searches"
        notices.append(f"OPA country policy blocked some results in {searches}. Only permitted results were returned.")
    for unavailable in (QUERY_UNAVAILABLE, SEARCH_UNAVAILABLE):
        if any(outcome.startswith(unavailable) for outcome in outcomes):
            notices.append(unavailable)
    if any(outcome.startswith("OPA denied ") for outcome in outcomes):
        notices.append("OPA denied at least one lookup before it could return any content.")
    missing = [notice for notice in notices if notice not in answer]
    return " ".join(missing) + "\n\n" + answer if missing else answer


DENIAL_REASONS = {
    "expired": "the action deadline expired",
    "host": "hostname is outside the source catalog",
    "path": "path does not match an approved endpoint",
    "query": "query does not match the endpoint template",
    "disabled": "matching source is disabled",
    "role": "source is unavailable to this role",
    "identity": "worker identity is invalid or expired",
    "capability": "required capability was not granted to this worker",
    "country_policy": "country blocklist is unavailable",
    "country_blocked": "a destination country is blocked",
    "country_unknown": "a destination country is unknown",
}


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
def policy_query(port: int, rule: str, inputs: dict, *, timeout: float | None = None) -> object:
    if timeout is None:
        timeout = limit("research", "opa_timeout_seconds")
    max_kib = limit("a2a", "max_opa_response_kib")
    counts = {key: limit("research", key) for key in PROVIDER_COUNTS}
    inputs = {**inputs, "result_counts": counts}
    connection = HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request("POST", f"/v1/data/makita/{rule}", json.dumps({"input": inputs}),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise ActionError(f"OPA decision endpoint returned HTTP {response.status}.")
        body = response.read(max_kib * 1024 + 1)
        if len(body) > max_kib * 1024:
            raise ActionError(f"OPA decision exceeded {max_kib} KiB.")
        decision = json.loads(body)
    except (OSError, HTTPException, ValueError, RecursionError):
        raise ActionError("OPA decision unavailable or invalid. Check the local OPA service and policy.") from None
    finally:
        connection.close()
    return decision.get("result") if isinstance(decision, dict) else None


def capability_names(names: object) -> str:
    """Only include bounded catalog identifiers in a one-line diagnostic."""
    if not isinstance(names, (list, tuple)) or not all(
        isinstance(name, str) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,63}", name) for name in names
    ):
        return "unknown"
    return "+".join(sorted(names)) or "none"


def approved_capabilities(port: int, action: dict) -> object:
    """Keep the optional local explanation within the remaining action budget."""
    remaining = (action["expires_at_ns"] - time.time_ns()) / SECOND
    if remaining < 0.5:
        return None
    try:
        return policy_query(port, "approval", action, timeout=0.2)
    except ActionError:
        return None


def denial_detail(port: int, action: dict) -> str:
    """Explain a denial without displaying the URL, token or arbitrary policy text."""
    host = action.get("resource", {}).get("host")
    if not isinstance(host, str) or not DOMAIN.fullmatch(host) or len(host) > 253:
        host = "unknown"
    try:
        detail = policy_query(port, "denial", action)
    except ActionError:
        detail = None  # Older policies still deny the lookup.
    reason = "policy explanation unavailable"
    capability = "unknown"
    if isinstance(detail, dict):
        code = detail.get("reason")
        if isinstance(code, str):
            reason = DENIAL_REASONS.get(code, reason)
        names = detail.get("capabilities")
        capability = "ambiguous" if isinstance(names, list) and len(names) > 1 else capability_names(names)
    return f"host={host}, capability={capability}, reason={reason}."


# Require an explicit true decision from OPA before proceeding with the action.
def authorize(port: int, action: dict, *, rule: str = "allow") -> None:
    # An older policy must never silently accept a worker without checking the JWT.
    endpoint = f"worker_{rule}" if action.get("role") == "worker" else rule
    decision = policy_query(port, endpoint, action)
    if type(decision) is not bool:
        raise ActionError(f"OPA did not return a boolean decision. Check that data.makita.{endpoint} is loaded.")
    if not decision:
        stage = "the resolved destinations" if rule == "allow_destinations" else "this action"
        raise PolicyDenied(f"OPA denied {stage}. {denial_detail(port, action)}")


# Request only the catalog a role can use. The planner plans work for the worker role.
def source_catalog(session: PolicySession) -> dict:
    role = "worker" if session.role == "planner" else session.role
    sources = policy_query(session.port, "sources", {"role": role})
    if not isinstance(sources, dict) or any(
        not name or not isinstance(entries, list) or not entries for name, entries in sources.items()
    ):
        raise ActionError("OPA returned an invalid source catalog.")
    return sources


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


def search_link(href: object) -> str:
    """Validate a citation without visiting it."""
    if not isinstance(href, str) or len(href) > 2048 or re.search(r"[\s\x00-\x1f\\]", href):
        return ""
    try:
        parts = urlsplit(href)
        if (parts.scheme in {"http", "https"} and DOMAIN.fullmatch(parts.hostname or "")
                and parts.username is None and not re.search(RULES["provider credential"], unquote(href))):
            return href
    except ValueError:
        pass
    return ""


# Additional country domains beyond the two-letter country code.
COUNTRY_DOMAIN_ALIASES = {
    "CN": ("中国", "中國"),
    "GB": ("uk",),
    "IR": ("ایران", "ايران"),
    "RU": ("рф",),
    "UA": ("укр",),
}

# Display names only. OPA supplies the complete set of codes to enforce.
COUNTRY_NAMES = {"CN": "China", "IR": "Iran", "KP": "North Korea", "RU": "Russia", "TR": "Turkey", "UA": "Ukraine"}


def search_domain_filter(port: int, unavailable: str = SEARCH_UNAVAILABLE) -> re.Pattern | None:
    """Use the live destination blocklist without resolving any search result."""
    error = f"{unavailable} Reload OPA with the updated policies."
    try:
        countries = policy_query(port, "search_blocked_countries", {})
    except ActionError:
        raise ActionError(error) from None
    if not isinstance(countries, list) or not all(
        isinstance(code, str) and re.fullmatch(r"[A-Z]{2}", code) for code in countries
    ):
        raise ActionError(error)
    if not countries:
        return None
    groups = []
    for code in sorted(set(countries)):
        suffixes = {code.lower()}
        for alias in COUNTRY_DOMAIN_ALIASES.get(code, ()):
            suffixes.update((alias, alias.encode("idna").decode("ascii")))
        groups.append(f"(?P<{code}>" + "|".join(sorted(suffixes)) + ")")
    # The matched suffix group identifies the policy country even for an alias.
    return re.compile(r"(?:[\w-]\.|\bsite:\.?)(?:" + "|".join(groups) + r")(?![\w-]|\.[\w-])", re.IGNORECASE)


def check_search_query(target: dict, port: int) -> None:
    """Stop explicit country domains before resolving or contacting the search provider."""
    blocked = search_domain_filter(port, QUERY_UNAVAILABLE)
    if not blocked:
        return
    terms = parse_qs(target.get("query", "")).get("q")
    if not terms or len(terms) != 1:
        raise ActionError("Expected a single search query. Search request withheld.")
    terms = terms[0]
    terms = unicodedata.normalize("NFKC", terms).replace("。", ".").lower()
    match = blocked.search(terms)
    if match:
        # Only a validated hostname may leave the query in the local diagnostic.
        domain = re.search(r"[\w.-]+$", terms[:match.end()]).group().strip(".")
        if not DOMAIN.fullmatch(domain) or len(domain) > 253:
            domain = "." + match.group(match.lastgroup)
        code = match.lastgroup
        country = f"{code} ({COUNTRY_NAMES[code]})" if code in COUNTRY_NAMES else code
        raise PolicyDenied(f"{QUERY_DENIED} host={target['host']}, capability=general_web_search, "
                           f"domain={domain}, country={country}.")


def blocked_result(result: dict, blocked: re.Pattern) -> bool:
    """Check the citation host and links embedded in the text or a redirect URL."""
    url = result["url"]
    if blocked.search(urlsplit(url).hostname):
        return True
    embedded = re.findall(r"//([^/?#\s]+)", unquote(url))
    return any(blocked.search(unquote(value)) for value in (result["title"], result["snippet"], *embedded))


def search_endpoint(target: dict) -> bool:
    return target["host"] == BRAVE_HOST and target["path"] == "/res/v1/web/search"


def brave_search_key() -> str:
    """Load the credential locally, after the broker has approved the destination."""
    key = next((os.environ[name] for name in BRAVE_KEY_ALIASES if os.environ.get(name)), None)
    if key is None:
        try:
            descriptor = os.open(BRAVE_KEY_PATH, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, "rb") as source:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ActionError("Brave Search needs an owner-only key file (mode 0600).")
                key = source.read(515).decode("ascii").removesuffix("\n").removesuffix("\r")
        except FileNotFoundError:
            raise ActionError(f"Brave Search requires {BRAVE_KEY_ENV} or a private brave_search_api_key file.") from None
        except (OSError, UnicodeError):
            raise ActionError("Brave Search could not read its private key file.") from None
    if not re.fullmatch(r"[!-~]{1,512}", key):
        raise ActionError("Brave Search requires a nonempty single-line API key without whitespace.")
    return key


def search_results(text: str, port: int, *, api_key: str | None = None) -> str:
    """Keep only Brave web citations and distinguish empty searches from provider errors."""
    invalid = "Brave Search returned an invalid JSON response."
    try:
        body = json.loads(text)
    except (ValueError, RecursionError):
        raise ActionError(invalid) from None
    if not isinstance(body, dict) or "error" in body or body.get("type", "search") != "search":
        raise ActionError(invalid)
    web = body.get("web")
    if web is None and body.get("type") == "search":
        rows = []
    elif isinstance(web, dict) and isinstance(web.get("results"), list):
        rows = web["results"]
    else:
        raise ActionError(invalid)
    if not rows:
        raise ActionError("Brave Search returned no web results. Country filtering had no results to evaluate.")
    blocked = search_domain_filter(port)
    results = []
    excluded = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        url = search_link(row.get("url"))
        title = row.get("title")
        snippet = row.get("description") or ""
        if not url or not isinstance(title, str) or not title.strip() or not isinstance(snippet, str):
            continue
        result = {"url": url, "title": " ".join(title.split()), "snippet": " ".join(snippet.split())}
        if api_key and any(api_key in field or api_key in unquote(field) for field in result.values()):
            raise ActionError("Brave Search returned sensitive content. Results withheld.")
        if blocked and blocked_result(result, blocked):
            excluded += 1
            continue
        if len(results) < limit("research", "max_search_results"):
            result["title"] = result["title"][:limit("research", "max_search_title_chars")]
            result["snippet"] = result["snippet"][:limit("research", "max_search_snippet_chars")]
            results.append(result)
    if not results and not excluded:
        raise ActionError("Brave Search returned web results without usable citations.")
    if not results:
        raise PolicyDenied(f"{SEARCH_DENIED} host={BRAVE_HOST}, capability=general_web_search, "
                           f"reason=blocked country domain, blocked={excluded}, returned=0.")
    payload = {"search_results": results}
    if excluded:
        payload["opa_excluded"] = excluded
    return json.dumps(payload, ensure_ascii=False)


def stock_symbols(text: str) -> list[dict]:
    """Keep only bounded equity identifiers, issuer names and exchange labels."""
    try:
        payload = json.loads(text)
        quotes = payload.get("quotes") if isinstance(payload, dict) else None
    except (ValueError, RecursionError):
        quotes = None
    if not isinstance(quotes, list):
        raise ActionError("Yahoo Finance returned an invalid symbol lookup response.")
    matches = []
    for entry in quotes[:limit("research", "max_stock_candidates")]:
        if not isinstance(entry, dict) or entry.get("quoteType") != "EQUITY":
            continue
        symbol = entry.get("symbol")
        name = entry.get("longname") or entry.get("shortname")
        exchange = entry.get("exchDisp") or entry.get("exchange")
        if not all(isinstance(value, str) and value.strip() for value in (symbol, name, exchange)):
            continue
        if not re.fullmatch(r"[A-Z0-9]{1,10}([.-][A-Z0-9]{1,4}){0,2}", symbol):
            continue
        # Some leveraged funds also appear under EQUITY in the provider's results.
        if re.search(r"\b(?:ETF|ETN)\b", name, re.IGNORECASE):
            continue
        matches.append({"symbol": symbol, "name": name[:limit("research", "max_stock_name_chars")],
                        "exchange": exchange[:limit("research", "max_exchange_name_chars")]})
    return matches


def symbol_endpoint(target: dict) -> bool:
    return target["host"] == "query1.finance.yahoo.com" and target["path"] == "/v1/finance/search"


@dataclass
class ListingCheck:
    """Keep a worker's symbol evidence across independently authorized GETs."""
    source: str = ""
    matches: list[dict] | None = None
    quote_source: str = ""

    def check_order(self, target: dict) -> None:
        if symbol_endpoint(target):
            return
        if target["host"] == "query1.finance.yahoo.com" and target["path"].startswith("/v8/finance/chart/"):
            symbol = target["path"].rsplit("/", 1)[-1]
        elif target["host"] == "quote.cnbc.com":
            symbol = parse_qs(target.get("query", "")).get("symbols", [""])[0]
        else:
            return
        if not any(match["symbol"] == symbol for match in self.matches or []):
            raise ActionError("Resolve the company first and quote only a returned equity symbol.")


# Fetch a bounded text or JSON response from a vetted address and verify TLS for the original host.
def fetch(target: dict, addresses: list, *, opa_port: int, max_https_response_kib: int | None = None) -> str:
    host = target["host"]
    if max_https_response_kib is None:
        max_https_response_kib = shared_defaults()["a2a"]["max_https_response_kib"]
    max_bytes = https_response_bytes(max_https_response_kib)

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

    connection = HTTPSConnection(host, timeout=limit("research", "https_timeout_seconds"))
    connection._create_connection = connect
    try:
        request_target = target["path"]
        if "query" in target:
            request_target += f"?{target['query']}"
        headers = {"User-Agent": "agentMakita/OPA", "Accept": "application/json, text/*"}
        search = search_endpoint(target)
        if search:
            headers.update({"Accept": "application/json", "X-Subscription-Token": brave_search_key()})
        connection.request("GET", request_target, headers=headers)
        response = connection.getresponse()
        if search and response.status != 200:
            if response.status in (401, 403):
                raise ActionError(f"Brave Search rejected API access (HTTP {response.status}). Check the key and plan.")
            if response.status == 429:
                raise ActionError("Brave Search rate or quota limit reached (HTTP 429).")
            raise ActionError(f"Brave Search returned unexpected HTTP {response.status}.")
        if not 200 <= response.status < 300:
            raise ActionError(f"Public endpoint returned HTTP {response.status}.")
        content_type = response.headers.get_content_type()
        if search and content_type != "application/json":
            raise ActionError("Brave Search returned a non-JSON response.")
        if not (content_type.startswith("text/") or content_type == "application/json"
                or content_type.endswith("+json")):
            raise ActionError("The public endpoint did not return text or JSON.")
        data = response.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ActionError(f"Public HTTPS response exceeded {max_https_response_kib} KiB.")
        if search:
            try:
                return search_results(data.decode("utf-8"), opa_port, api_key=headers["X-Subscription-Token"])
            except UnicodeError:
                raise ActionError("Brave Search returned invalid UTF-8.") from None
        text = data.decode("utf-8", errors="replace")
        if symbol_endpoint(target):
            return json.dumps({"equities": stock_symbols(text)}, ensure_ascii=False)
        if host == "geocoding-api.open-meteo.com" and target["path"] == "/v1/search":
            try:
                payload = json.loads(text)
            except (ValueError, RecursionError):
                raise ActionError("Open-Meteo returned an invalid geocoding response.") from None
            if isinstance(payload, dict) and isinstance(payload.get("results"), list):
                payload["results"] = payload["results"][:limit("research", "max_geocoding_results")]
                return json.dumps(payload, ensure_ascii=False)
        return text
    except (OSError, HTTPException):
        raise ActionError("Public HTTPS connection, TLS verification, or response read failed.") from None
    finally:
        connection.close()


# Check URL and destination policy within the action's deadline and return the fetch outcome.
def execute(port: int, action: dict, *, max_https_response_kib: int | None = None) -> dict:
    try:
        authorize(port, action)
        if search_endpoint(action["resource"]):
            check_search_query(action["resource"], port)
        if time.time_ns() >= action["expires_at_ns"]:
            raise ActionError("The authorization deadline expired.")
        addresses = resolve_public(action["resource"]["host"])
        countries = destination_countries(addresses)
        resolved = {**action, "destination_countries": countries}
        authorize(port, resolved, rule="allow_destinations")
        if time.time_ns() >= action["expires_at_ns"]:
            raise ActionError("The authorization deadline expired.")
        text = fetch(action["resource"], addresses, opa_port=port, max_https_response_kib=max_https_response_kib)
        return {"status": "succeeded", "text": text, "capabilities": approved_capabilities(port, resolved)}
    except PolicyDenied as error:
        return {"status": "denied", "text": str(error)}
    except ActionError as error:
        return {"status": "blocked or failed", "text": str(error)}


# Run one uniquely identified lookup in a time-limited subprocess and return its output and diagnostic.
def perform_action(url: str, session: PolicySession, invocation_id: str,
                   listing: ListingCheck | None = None) -> tuple[str, str]:
    action_id = str(uuid4())
    started = time.monotonic()
    seconds = limit("research", "lookup_timeout_seconds")
    try:
        if session.role == "worker" or session.identity:
            if session.identity and not session.identity.caps:
                raise ActionError("No lookup capabilities were granted to this worker.")
            if (session.role != "worker" or not session.identity
                    or not session.identity.claim_action(session.run_id, invocation_id, action_id)):
                raise ActionError("Worker authorization is missing, expired or already used.")
        target = resource(url)
        if listing is not None:
            listing.check_order(target)
        # Use a distinct tool ID so policies predating query support reject these requests.
        action = {
            "action_id": action_id, "run_id": session.run_id, "invocation_id": invocation_id,
            "role": session.role, "tool": QUERY_TOOL if "query" in target else TOOL,
            "method": "GET", "resource": target,
            "expires_at_ns": time.time_ns() + seconds * SECOND,
        }
        timeout = seconds - (time.monotonic() - started)
        if session.identity:
            action["worker_token"] = session.identity.token
            action["expires_at_ns"] = min(action["expires_at_ns"], session.identity.expires_at_ns)
            timeout = min(timeout, session.identity.remaining())
        # Supervise the entire action, including OPA, DNS and reads, against one hard deadline.
        command = [sys.executable, "-B", str(Path(__file__).resolve()), "--execute", str(session.port)]
        command.extend(["--limits", json.dumps(child_limits())])
        if session.max_https_response_kib is not None:
            command.extend(["--max-https-response-kib", str(session.max_https_response_kib)])
        result = subprocess.run(
            command,
            input=json.dumps(action), text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
            timeout=timeout, env=local_environment(brave_search=search_endpoint(target)),
        )
        result = json.loads(result.stdout)
    except ActionError as error:
        result = {"status": "blocked or failed", "text": str(error)}
    except subprocess.TimeoutExpired:
        result = {"status": "blocked or failed", "text": "The OPA action exceeded its deadline."}
    except (OSError, subprocess.SubprocessError, ValueError):
        result = {"status": "blocked or failed", "text": "The OPA action could not run."}
    label = f"OPA action {action_id}"
    grants = f" Worker grants={capability_names(session.identity.caps)}." if session.identity else ""
    if result["status"] == "succeeded":
        if listing is not None:
            if symbol_endpoint(target):
                listing.source = url
                listing.matches = json.loads(result["text"])["equities"]
            elif target["host"] in ("query1.finance.yahoo.com", "quote.cnbc.com"):
                listing.quote_source = url
        matched = capability_names(result.get("capabilities"))
        feedback = f"{label} returned from {url}:\n{result['text']}"
        if search_endpoint(target):
            search = json.loads(result["text"])
            if blocked := search.get("opa_excluded"):
                note = (f"{label}: {SEARCH_LIMITED} Public HTTPS GET succeeded. host={target['host']}, "
                        f"capability={matched}, reason=blocked country domain, blocked={blocked}, "
                        f"returned={len(search['search_results'])}.{grants}")
                return f"{SEARCH_LIMITED} Only permitted results follow.\n{feedback}", note
        note = (f"{label}: public HTTPS GET succeeded. host={target['host']}, capability={matched}, "
                f"reason=OPA allowed the URL and all resolved destinations.{grants}")
        return feedback, note
    note = f"{label}: {result['text']}"
    if result["status"] == "denied":
        message = next((reason for reason in (QUERY_DENIED, SEARCH_DENIED) if result["text"].startswith(reason)),
                       "OPA denied this action.")
        return f"{label}: {message}", note + grants
    return note, note


# Read an action from standard input, execute it against the selected OPA port, and print the JSON result.
def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", type=int, required=True)
    parser.add_argument("--max-https-response-kib", type=int)
    parser.add_argument("--limits", type=json.loads, default={})
    args = parser.parse_args()
    configure_limits(args.limits)
    print(json.dumps(execute(args.execute, json.load(sys.stdin), max_https_response_kib=args.max_https_response_kib)))


if __name__ == "__main__":
    main()
