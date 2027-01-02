# Contains shared settings defaults and CLI helpers. It loads and validates agentMakita TOML settings.
"""Load shared agentMakita defaults and optional personal overrides."""

from argparse import ArgumentParser, Namespace
from copy import deepcopy
from functools import cache
from pathlib import Path
import os
import sys
import tomllib


CONFIG_PATH = Path.home() / ".config" / "agentmakita" / "config.toml"
CHECKOUT_CONFIG_PATH = Path(__file__).resolve().with_name("config.toml")
LOCAL_MODEL_ENV = "MAKITA_LOCAL_MODEL"
MODEL_DEFAULTS_PATH = Path(__file__).resolve().with_name("model_defaults.toml")
MODEL_HELP = f"Local model defaults come from {LOCAL_MODEL_ENV}, then {MODEL_DEFAULTS_PATH.name}."
CODEX_KEY_ENV = "CODEX_API_KEY"
BRAVE_KEY_ENV = "BRAVE_API_KEY"
BRAVE_KEY_ALIASES = (BRAVE_KEY_ENV, "BRAVE_SEARCH_API_KEY")


def local_environment(*, brave_search: bool = False) -> dict[str, str]:
    """Keep hosted API credentials out of local child processes."""
    excluded = {CODEX_KEY_ENV, "OPENAI_API_KEY"}
    if not brave_search:
        excluded.update(BRAVE_KEY_ALIASES)
    return {name: value for name, value in os.environ.items() if name not in excluded}


# Resolve the local model from an override, the environment, or the role's TOML default.
def local_model(override: str | None = None, *, role: str = "synthesizer") -> str:
    return (override or "").strip() or os.environ.get(LOCAL_MODEL_ENV, "").strip() or shared_defaults()["local"][role]


# Add the shared option for selecting a TOML settings file.
def add_config_argument(parser: ArgumentParser) -> None:
    parser.add_argument("--config", type=Path,
                        help="Settings file (defaults to ~/.config/agentmakita/config.toml, then checkout config.toml)")


# Add the shared option for selecting the loopback OPA port.
def add_opa_argument(parser: ArgumentParser) -> None:
    parser.add_argument("--opa-port", type=int, help="Override the configured local OPA listener port")


# Resolve the OPA port from the CLI, settings, or default and check its range.
def opa_port(parser: ArgumentParser, args: Namespace, config: dict) -> int:
    port = args.opa_port
    if port is None:
        port = config.get("a2a", {}).get("opa_port", shared_defaults()["a2a"]["opa_port"])
    if not 1 <= port <= 65535:
        parser.error("--opa-port must be from 1 through 65535.")
    return port


# Return the configured model after rejecting legacy cloud mode for this backend.
def configured_model(parser: ArgumentParser, settings: dict, name: str) -> str | None:
    if settings.get("mode") == "cloud":
        parser.error(f"{name} uses cloud inference. Remove its mode setting and choose an LM Studio model.")
    return settings.get("model")


# Require a TOML table and reject unknown keys when a set of allowed keys is supplied.
def table(value: object, name: str, keys: set[str] | None = None) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a table")
    if keys is not None and (unknown := value.keys() - keys):
        raise ValueError(f"{name} has unknown setting(s): {', '.join(sorted(unknown))}")
    return value


@cache
def shared_defaults() -> dict:
    """Validate the repository defaults once per process, independent of the working directory."""
    modes = ("local", "cloud")
    names = ("synthesizer", "planner", "worker")
    try:
        with MODEL_DEFAULTS_PATH.open("rb") as source:
            defaults = tomllib.load(source)
        for mode in modes:
            models = table(defaults.get(mode), mode, set(names))
            for name in names:
                value = models.get(name)
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"{mode}.{name} must be a non-empty string")
                models[name] = value.strip()
        validate({key: value for key, value in defaults.items() if key not in modes})
        validate_limits(defaults, complete=True)
        for field in ("a2a.opa_port", "a2a.max_https_response_kib", "memory.encryption",
                      "memory.inactivity_timeout_seconds", "memory.max_age_seconds", "memory.max_exchanges",
                      "memory.detect_topic_changes", "memory.named_conversations",
                      "orchestrator.port", "orchestrator.min_workers", "orchestrator.max_workers",
                      "orchestrator.max_lookup_attempts", "orchestrator.max_lookup_capabilities",
                      "orchestrator.worker_timeout_seconds", "orchestrator.persistent_memory",
                      "orchestrator.planner.mode", "standalone.default.port"):
            value = defaults
            for key in field.split("."):
                if key not in value:
                    raise ValueError(f"missing {field}")
                value = value[key]
        return defaults
    except (OSError, ValueError) as error:
        raise SystemExit(f"Cannot use defaults file {MODEL_DEFAULTS_PATH}: {error}") from None


# Validate a backend table's allowed settings and check model, mode, port, and worker values.
def backend(value: object, name: str, *extra: str, with_mode: bool = True) -> None:
    keys = {"model", *extra}
    if with_mode:
        keys.add("mode")
    settings = table(value, name, keys)
    if "mode" in settings and settings["mode"] not in ("local", "cloud"):
        raise ValueError(f"{name}.mode must be local or cloud")
    for field in ("model", "cloud_model", "synthesizer", "cloud_synthesizer"):
        if field in settings and (not isinstance(settings[field], str) or not settings[field].strip()):
            raise ValueError(f"{name}.{field} must be a non-empty string")
    if "port" in settings and (type(settings["port"]) is not int or not 0 <= settings["port"] <= 65535):
        raise ValueError(f"{name}.port must be an integer from 0 through 65535")
    for field in ("min_workers", "max_workers", "worker_timeout_seconds"):
        if field in settings and (type(settings[field]) is not int or settings[field] < 1):
            raise ValueError(f"{name}.{field} must be a positive integer")


# The broker reads one extra byte to detect an oversized response.
def https_response_bytes(limit_kib: int) -> int:
    if type(limit_kib) is not int or not 1 <= limit_kib <= (sys.maxsize - 1) // 1024:
        raise ValueError("a2a.max_https_response_kib must be a positive integer within the platform read limit")
    return limit_kib * 1024


LIMIT_FIELDS = {
    "inference": (
        "planner_timeout_seconds", "synthesizer_timeout_seconds",
        "standalone_timeout_seconds", "one_off_timeout_seconds",
    ),
    "orchestrator": (
        "worker_startup_timeout_seconds", "worker_stop_timeout_seconds",
        "max_plan_revisions", "max_worker_reply_chars",
    ),
    "research": (
        "lookup_timeout_seconds", "https_timeout_seconds",
        "opa_timeout_seconds", "standalone_max_lookup_attempts",
        "max_search_results", "max_search_title_chars",
        "max_search_snippet_chars", "max_stock_candidates",
        "max_stock_name_chars", "max_exchange_name_chars",
        "max_geocoding_results",
    ),
    "a2a": (
        "max_request_kib", "max_opa_response_kib",
        "agent_card_timeout_seconds", "http_timeout_seconds",
        "request_timeout_buffer_seconds",
    ),
    "memory": (
        "topic_min_keyword_length", "topic_min_keywords",
        "topic_max_shared_keywords", "max_chat_name_length",
    ),
    "infrastructure": (
        "lm_studio_port", "service_startup_timeout_seconds",
        "service_probe_timeout_seconds", "service_poll_interval_seconds",
        "lm_studio_command_timeout_seconds", "listener_shutdown_timeout_seconds",
        "location_timeout_seconds", "location_poll_interval_ms",
        "location_process_timeout_seconds",
    ),
}

NONNEGATIVE = {"max_plan_revisions", "standalone_max_lookup_attempts",
               "request_timeout_buffer_seconds", "topic_max_shared_keywords"}
PROVIDER_COUNTS = {"max_search_results", "max_stock_candidates", "max_geocoding_results"}


def validate_limits(config: dict, *, complete: bool = False) -> None:
    for section, fields in LIMIT_FIELDS.items():
        values = table(config.get(section, {}), section,
                       set(fields) if section in ("research", "inference", "infrastructure") else None)
        for key in fields:
            if key not in values:
                if complete:
                    raise ValueError(f"missing {section}.{key}")
                continue
            value = values[key]
            minimum = 0 if key in NONNEGATIVE else 1
            maximum = 2**31 - 1
            if key in PROVIDER_COUNTS:
                maximum = 10
            elif key == "lm_studio_port":
                maximum = 65535
            elif key == "listener_shutdown_timeout_seconds":
                maximum //= 1000  # poll(2) takes a signed millisecond count.
            elif key.endswith("_kib"):
                maximum = min(maximum, (sys.maxsize - 1) // 1024)
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(f"{section}.{key} must be an integer from {minimum} through {maximum}")
    if complete:
        for section, inner, outer in (
            ("research", "https_timeout_seconds", "lookup_timeout_seconds"),
            ("research", "opa_timeout_seconds", "lookup_timeout_seconds"),
            ("infrastructure", "service_probe_timeout_seconds", "service_startup_timeout_seconds"),
            ("infrastructure", "service_poll_interval_seconds", "service_startup_timeout_seconds"),
        ):
            if config[section][inner] > config[section][outer]:
                raise ValueError(f"{section}.{inner} cannot exceed {section}.{outer}")
        infra = config["infrastructure"]
        if infra["location_process_timeout_seconds"] <= infra["location_timeout_seconds"]:
            raise ValueError("location_process_timeout_seconds must exceed location_timeout_seconds")


# Each CLI, listener and broker runs in its own process. Only numeric settings cross
# process boundaries. Child processes never open the operator's settings file.
_runtime_limits: dict[str, dict[str, int]] = {}


def configure_limits(config: dict) -> None:
    defaults = shared_defaults()
    values = {section: {key: config.get(section, {}).get(key, defaults[section][key]) for key in fields}
              for section, fields in LIMIT_FIELDS.items()}
    validate_limits(values, complete=True)
    global _runtime_limits
    _runtime_limits = values


def limit(section: str, key: str) -> int:
    return (_runtime_limits or shared_defaults())[section][key]


def child_limits() -> dict:
    return {section: {key: limit(section, key) for key in LIMIT_FIELDS[section]}
            for section in ("a2a", "research")} | {
                "infrastructure": {"lm_studio_port": limit("infrastructure", "lm_studio_port")}}


# Check the structure and values of every supported agentMakita configuration section.
def validate(config: dict) -> None:
    table(config, "config", {*LIMIT_FIELDS, "workers", "standalone", "one_off"})
    validate_limits(config)
    switches = ("encryption", "detect_topic_changes", "named_conversations")
    limits = ("inactivity_timeout_seconds", "max_age_seconds", "max_exchanges")
    memory = table(config.get("memory", {}), "memory", {*switches, *limits, *LIMIT_FIELDS["memory"]})
    for field in switches:
        if field in memory and not isinstance(memory[field], bool):
            raise ValueError(f"memory.{field} must be true or false")
    for field in limits:
        if field in memory and (type(memory[field]) is not int or memory[field] < 0):
            raise ValueError(f"memory.{field} must be a nonnegative integer")
    # Accept retired access settings in existing files. Rego now governs every lookup.
    a2a = table(config.get("a2a", {}), "a2a", {*LIMIT_FIELDS["a2a"], "opa_port", "max_https_response_kib", "access_mode",
                                              "web_search", "shell_network_domains"})
    port = a2a.get("opa_port")
    if "opa_port" in a2a and (type(port) is not int or not 1 <= port <= 65535):
        raise ValueError("a2a.opa_port must be an integer from 1 through 65535")
    if "max_https_response_kib" in a2a:
        https_response_bytes(a2a["max_https_response_kib"])
    orchestrator = config.get("orchestrator", {})
    backend(orchestrator, "orchestrator", *LIMIT_FIELDS["orchestrator"], "port", "min_workers", "max_workers", "worker_timeout_seconds",
            "max_lookup_attempts", "max_lookup_capabilities", "planner",
            "synthesizer", "cloud_synthesizer", "cloud_model", "persistent_memory")
    for field in ("max_lookup_attempts", "max_lookup_capabilities"):
        if field in orchestrator and (type(orchestrator[field]) is not int or orchestrator[field] < 0):
            raise ValueError(f"orchestrator.{field} must be a nonnegative integer")
    if "persistent_memory" in orchestrator and not isinstance(orchestrator["persistent_memory"], bool):
        raise ValueError("orchestrator.persistent_memory must be true or false")
    backend(orchestrator.get("planner", {}), "orchestrator.planner")
    workers = table(config.get("workers", {}), "workers", {"defaults", "slots"})
    backend(workers.get("defaults", {}), "workers.defaults", "cloud_model")
    for slot, settings in table(workers.get("slots", {}), "workers.slots").items():
        if not slot.isascii() or not slot.isdecimal() or slot.startswith("0"):
            raise ValueError("workers.slots keys must be positive slot numbers")
        backend(settings, f"workers.slots.{slot}", "cloud_model")
    for name, settings in table(config.get("standalone", {}), "standalone").items():
        backend(settings, f"standalone.{name}", "port")
    one_off = table(config.get("one_off", {}), "one_off", {"model", "local", "cloud"})
    if "model" in one_off:
        backend({"model": one_off["model"]}, "one_off", with_mode=False)
    for mode in ("local", "cloud"):
        if mode in one_off:
            backend(one_off[mode], f"one_off.{mode}", with_mode=False)


def apply_overrides(settings: dict, overrides: dict) -> None:
    """Preserve unspecified keys, including those in nested TOML tables."""
    for key, value in overrides.items():
        if isinstance(value, dict):
            apply_overrides(settings.setdefault(key, {}), value)
        else:
            settings[key] = value


def load_config(parser: ArgumentParser, args: Namespace) -> dict:
    """Layer one optional file over shared settings. Model IDs are resolved separately by role."""
    config = {key: deepcopy(value) for key, value in shared_defaults().items() if key not in ("local", "cloud")}
    paths = (args.config.expanduser(),) if args.config is not None else (CONFIG_PATH, CHECKOUT_CONFIG_PATH)
    for path in paths:
        try:
            with path.open("rb") as source:
                overrides = tomllib.load(source)
            validate(overrides)
            break
        except FileNotFoundError:
            if args.config is not None:
                parser.error(f"Settings file does not exist: {path}")
        except (OSError, ValueError) as error:
            parser.error(f"Cannot use settings file {path}: {error}")
    else:
        return config
    # A legacy model-only planner table must never inherit cloud access.
    planner = overrides.get("orchestrator", {}).get("planner", {})
    if "model" in planner:
        planner.setdefault("mode", "local")
    apply_overrides(config, overrides)
    try:
        validate_limits(config, complete=True)
    except ValueError as error:
        parser.error(f"Cannot use settings file {path}: {error}")
    return config


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    add_config_argument(parser)
    parser.add_argument("--ports", action="store_true", help="Print the orchestrator, standalone and OPA ports")
    parser.add_argument("--service-settings", action="store_true", help="Print numeric settings for the service scripts")
    args = parser.parse_args()
    settings = load_config(parser, args)
    if args.service_settings:
        infra = settings["infrastructure"]
        print(settings["orchestrator"]["port"], settings["standalone"]["default"]["port"], settings["a2a"]["opa_port"],
              infra["lm_studio_port"], infra["service_startup_timeout_seconds"], infra["service_probe_timeout_seconds"],
              infra["service_poll_interval_seconds"], infra["lm_studio_command_timeout_seconds"],
              infra["listener_shutdown_timeout_seconds"])
    elif args.ports:
        print(settings["orchestrator"]["port"], settings["standalone"]["default"]["port"], settings["a2a"]["opa_port"])
    else:
        print("Configuration valid")
