"""Load and validate the operator's Makita settings."""

from argparse import ArgumentParser, Namespace
from pathlib import Path
import re
import tomllib


CONFIG_PATH = Path.home() / ".config" / "agentmakita" / "config.toml"
DEFAULT_WEB_SEARCH = "live"
WEB_SEARCH_MODES = ("live", "cached", "disabled")
ACCESS_MODES = ("standard", "opa")
DEFAULT_OPA_PORT = 8181
DEFAULT_SHELL_NETWORK_DOMAINS = (
    "query1.finance.yahoo.com",
    "query2.finance.yahoo.com",
    "data.sec.gov",
    "api.weather.gov",
)
DOMAIN = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?",
    re.ASCII | re.IGNORECASE,
)


def add_config_argument(parser: ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, help="Settings file (default: ~/.config/agentmakita/config.toml)")


def add_a2a_arguments(parser: ArgumentParser) -> None:
    parser.add_argument("--access-mode", choices=ACCESS_MODES, help="A2A tool access mode (default: standard)")
    parser.add_argument("--opa-port", type=int, help="Local OPA listener port (default: 8181)")
    parser.add_argument("--web-search", choices=WEB_SEARCH_MODES, help="A2A web search mode (default: live)")
    parser.add_argument("--allow-network-domain", action="append", metavar="DOMAIN",
                        help="Allow local A2A shell lookups to an exact host, or use '*' alone for all public "
                             "domains. CLI values replace the saved list.")


def a2a_opa_port(parser: ArgumentParser, args: Namespace, config: dict, *, text_only: bool) -> int | None:
    settings = config.get("a2a", {})
    if (args.access_mode or settings.get("access_mode", "standard")) == "standard":
        if args.opa_port is not None:
            parser.error("--opa-port requires OPA mode.")
        return None
    if text_only:
        parser.error("OPA mode requires all-local A2A inference without --text-only.")
    if args.web_search not in (None, "disabled") or args.allow_network_domain is not None:
        parser.error("OPA mode disables built-in search and shell networking. Configure tool access in Rego.")
    port = settings.get("opa_port", DEFAULT_OPA_PORT) if args.opa_port is None else args.opa_port
    if not 1 <= port <= 65535:
        parser.error("--opa-port must be from 1 through 65535.")
    return port


def a2a_network_domains(parser: ArgumentParser, args: Namespace, config: dict) -> tuple[str, ...]:
    domains = args.allow_network_domain
    if domains is None:
        domains = config.get("a2a", {}).get("shell_network_domains")
    if domains is None:
        return DEFAULT_SHELL_NETWORK_DOMAINS
    try:
        validate_network_domains(domains)
    except ValueError as error:
        parser.error(str(error))
    return tuple(dict.fromkeys(domain.lower() for domain in domains))


def validate_network_domains(domains: object) -> None:
    if domains == ["*"]:
        return
    if not isinstance(domains, list) or any(
        not isinstance(domain, str) or len(domain) > 253 or not DOMAIN.fullmatch(domain)
        for domain in domains
    ):
        raise ValueError("Use exact A2A shell network hostnames or ['*'] alone to allow all public domains.")


def table(value: object, name: str, keys: set[str] | None = None) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a table")
    if keys is not None and (unknown := value.keys() - keys):
        raise ValueError(f"{name} has unknown setting(s): {', '.join(sorted(unknown))}")
    return value


def backend(value: object, name: str, *extra: str, with_mode: bool = True) -> None:
    keys = {"model", *extra}
    if with_mode:
        keys.add("mode")
    settings = table(value, name, keys)
    if "mode" in settings and settings["mode"] not in ("local", "cloud"):
        raise ValueError(f"{name}.mode must be local or cloud")
    if "model" in settings and (not isinstance(settings["model"], str) or not settings["model"].strip()):
        raise ValueError(f"{name}.model must be a non-empty string")
    if "port" in settings and (type(settings["port"]) is not int or not 0 <= settings["port"] <= 65535):
        raise ValueError(f"{name}.port must be an integer from 0 through 65535")
    if "max_workers" in settings and (type(settings["max_workers"]) is not int or settings["max_workers"] < 1):
        raise ValueError(f"{name}.max_workers must be a positive integer")


def validate(config: dict) -> None:
    table(config, "config", {"a2a", "orchestrator", "workers", "standalone", "one_off"})
    a2a = table(config.get("a2a", {}), "a2a", {"web_search", "shell_network_domains", "access_mode", "opa_port"})
    if a2a.get("access_mode", "standard") not in ACCESS_MODES:
        raise ValueError("a2a.access_mode must be standard or opa")
    port = a2a.get("opa_port", DEFAULT_OPA_PORT)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("a2a.opa_port must be an integer from 1 through 65535")
    if a2a.get("web_search", DEFAULT_WEB_SEARCH) not in WEB_SEARCH_MODES:
        raise ValueError("a2a.web_search must be live, cached, or disabled")
    validate_network_domains(a2a.get("shell_network_domains", []))
    backend(config.get("orchestrator", {}), "orchestrator", "port", "max_workers")
    workers = table(config.get("workers", {}), "workers", {"defaults", "slots"})
    backend(workers.get("defaults", {}), "workers.defaults")
    for slot, settings in table(workers.get("slots", {}), "workers.slots").items():
        if not slot.isascii() or not slot.isdecimal() or slot.startswith("0"):
            raise ValueError("workers.slots keys must be positive slot numbers")
        backend(settings, f"workers.slots.{slot}")
    for name, settings in table(config.get("standalone", {}), "standalone").items():
        backend(settings, f"standalone.{name}", "port")
    for mode, settings in table(config.get("one_off", {}), "one_off", {"local", "cloud"}).items():
        backend(settings, f"one_off.{mode}", with_mode=False)


def load_config(parser: ArgumentParser, args: Namespace) -> dict:
    path = args.config.expanduser() if args.config is not None else CONFIG_PATH
    try:
        with path.open("rb") as source:
            config = tomllib.load(source)
        validate(config)
    except FileNotFoundError:
        if args.config is None:
            return {}
        parser.error(f"Settings file does not exist: {path}")
    except (OSError, ValueError) as error:
        parser.error(f"Cannot use settings file {path}: {error}")
    return config


def select_backend(
    settings: dict, mode: str | None, model: str | None, *,
    default_mode: str = "local", configured_default_mode: str = "local",
) -> tuple[str, str | None]:
    configured_mode = settings.get("mode", configured_default_mode)
    selected_mode = mode or settings.get("mode", default_mode)
    if model is None and selected_mode == configured_mode:
        model = settings.get("model")
    return selected_mode, model
