# Contains shared settings defaults and CLI helpers. It loads and validates agentMakita TOML settings.
"""Load and validate the operator's agentMakita settings."""

from argparse import ArgumentParser, Namespace
from pathlib import Path
import os
import tomllib


CONFIG_PATH = Path.home() / ".config" / "agentmakita" / "config.toml"
DEFAULT_OPA_PORT = 8181
LOCAL_MODEL_ENV = "MAKITA_LOCAL_MODEL"
DEFAULT_LOCAL_MODEL = "openai/gpt-oss-20b"
MODEL_HELP = f"Model default: {LOCAL_MODEL_ENV}, then {DEFAULT_LOCAL_MODEL}."
CODEX_KEY_ENV = "CODEX_API_KEY"


def local_environment() -> dict[str, str]:
    """Keep hosted API credentials out of local child processes."""
    return {name: value for name, value in os.environ.items()
            if name not in {CODEX_KEY_ENV, "OPENAI_API_KEY"}}


# Resolve the model from an explicit override, the environment, or the built-in default.
def local_model(override: str | None = None) -> str:
    return (override or "").strip() or os.environ.get(LOCAL_MODEL_ENV, "").strip() or DEFAULT_LOCAL_MODEL


# Add the shared option for selecting a TOML settings file.
def add_config_argument(parser: ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, help="Settings file (default: ~/.config/agentmakita/config.toml)")


# Add the shared option for selecting the loopback OPA port.
def add_opa_argument(parser: ArgumentParser) -> None:
    parser.add_argument("--opa-port", type=int, help="Local OPA listener port (default: 8181)")


# Resolve the OPA port from the CLI, settings, or default and check its range.
def opa_port(parser: ArgumentParser, args: Namespace, config: dict) -> int:
    port = args.opa_port
    if port is None:
        port = config.get("a2a", {}).get("opa_port", DEFAULT_OPA_PORT)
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


# Validate a backend table's allowed settings and check model, mode, port, and worker values.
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


# Check the structure and values of every supported agentMakita configuration section.
def validate(config: dict) -> None:
    table(config, "config", {"a2a", "orchestrator", "workers", "standalone", "one_off"})
    # Accept retired access settings in existing files. Rego now governs every lookup.
    a2a = table(config.get("a2a", {}), "a2a", {"opa_port", "access_mode", "web_search", "shell_network_domains"})
    port = a2a.get("opa_port", DEFAULT_OPA_PORT)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("a2a.opa_port must be an integer from 1 through 65535")
    orchestrator = config.get("orchestrator", {})
    backend(orchestrator, "orchestrator", "port", "max_workers", "planner")
    backend(orchestrator.get("planner", {}), "orchestrator.planner")
    workers = table(config.get("workers", {}), "workers", {"defaults", "slots"})
    backend(workers.get("defaults", {}), "workers.defaults")
    for slot, settings in table(workers.get("slots", {}), "workers.slots").items():
        if not slot.isascii() or not slot.isdecimal() or slot.startswith("0"):
            raise ValueError("workers.slots keys must be positive slot numbers")
        backend(settings, f"workers.slots.{slot}")
    for name, settings in table(config.get("standalone", {}), "standalone").items():
        backend(settings, f"standalone.{name}", "port")
    one_off = table(config.get("one_off", {}), "one_off", {"model", "local", "cloud"})
    if "model" in one_off:
        backend({"model": one_off["model"]}, "one_off", with_mode=False)
    for mode in ("local", "cloud"):
        if mode in one_off:
            backend(one_off[mode], f"one_off.{mode}", with_mode=False)


# Read and validate the selected TOML file, allowing the default file to be absent.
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
