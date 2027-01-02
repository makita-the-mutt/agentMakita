"""Prepare worker keys or check that local OPA trusts the worker signer."""

import argparse
from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from threading import Lock
import time
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
import jwt

from makita_config import add_config_argument, configure_limits, load_config, shared_defaults

ISSUER = "agentmakita:orchestrator"
AUDIENCE = "agentmakita:worker"
KEY_DIR = Path.home() / ".local" / "share" / "agentmakita" / "identity"
SECOND = 1_000_000_000


def public_pem(key: ec.EllipticCurvePrivateKey) -> str:
    return key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")


def signing_key(directory: Path = KEY_DIR) -> ec.EllipticCurvePrivateKey:
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
        raise PermissionError("Worker identity directory must be owner-only.")
    path = directory / "signing.pem"
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
        raise PermissionError("Worker signing key must be an owner-only file.")
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("Expected a P-256 signing key.")
    return key


def prepare_keys(directory: Path) -> Path:
    """Initialize once, keeping private material outside the data loaded by OPA."""
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    public = directory / "verification.json"
    try:
        key = signing_key(directory)
    except FileNotFoundError:
        if public.exists():
            raise ValueError("Worker signing key is missing for the existing verification data.")
        key = ec.generate_private_key(ec.SECP256R1())
        with os.fdopen(os.open(directory / "signing.pem", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            out.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()))
    data = {"makita_worker_public_key": public_pem(key)}
    if public.exists():
        if json.loads(public.read_text()) != data:
            raise ValueError("Worker verification key does not match the signer.")
    else:
        with public.open("x") as out:
            json.dump(data, out)
    return public


@dataclass(frozen=True)
class LookupLimits:
    attempts: int
    capabilities: int

    @classmethod
    def from_settings(cls, settings: dict | None = None) -> "LookupLimits":
        if settings is None:
            settings = shared_defaults()["orchestrator"]
        return cls(settings["max_lookup_attempts"], settings["max_lookup_capabilities"])


def issue_token(key: ec.EllipticCurvePrivateKey, run_id: str, task: str, caps: list[str],
                expires_at_ns: int, *, limits: LookupLimits | None = None) -> str:
    limits = limits or LookupLimits.from_settings()
    if caps and (limits.attempts < 1 or len(caps) > limits.capabilities):
        raise ValueError("Worker grants exceed the configured lookup limits.")
    invocation = str(uuid4())
    return jwt.encode({
        "iss": ISSUER, "aud": AUDIENCE, "sub": f"{AUDIENCE}:{run_id}:{invocation}",
        "role": "worker", "run_id": run_id, "invocation_id": invocation,
        "caps": caps, "max_lookup_attempts": limits.attempts if caps else 0,
        "task_sha256": sha256(task.encode()).hexdigest(),
        "expires_at_ns": expires_at_ns, "exp": (expires_at_ns + SECOND - 1) // SECOND,
    }, key, algorithm="ES256")


@dataclass
class WorkerIdentity:
    token: str = field(repr=False)
    run_id: str
    invocation_id: str
    expires_at_ns: int
    caps: tuple[str, ...]
    max_lookup_attempts: int
    task_hash: str = field(repr=False)
    _admitted: bool = field(default=False, init=False, repr=False)
    _actions: set[str] = field(default_factory=set, init=False, repr=False, compare=False)
    _lock: Lock = field(default_factory=Lock, init=False, repr=False, compare=False)

    @classmethod
    def verify(cls, token: str, public_key: str, run_id: str) -> "WorkerIdentity":
        required = ["exp", "iss", "aud", "sub", "role", "run_id", "invocation_id", "caps",
                    "task_sha256", "expires_at_ns", "max_lookup_attempts"]
        try:
            claims = jwt.decode(token, public_key, algorithms=["ES256"], issuer=ISSUER, audience=AUDIENCE,
                                options={"require": required})
        except (jwt.PyJWTError, TypeError, ValueError, OverflowError):
            raise ValueError("Invalid worker signature or claims.") from None
        invocation = claims["invocation_id"]
        deadline = claims["expires_at_ns"]
        caps = claims["caps"]
        attempts = claims["max_lookup_attempts"]
        if (claims["role"] != "worker" or claims["run_id"] != run_id
                or not isinstance(invocation, str) or not invocation
                or type(deadline) is not int or type(claims["exp"]) is not int
                or claims["sub"] != f"{AUDIENCE}:{run_id}:{invocation}"
                or not isinstance(caps, list) or not all(isinstance(cap, str) for cap in caps)
                or type(attempts) is not int or attempts < 0 or bool(caps) != bool(attempts)
                or not time.time_ns() < deadline <= claims["exp"] * SECOND):
            raise ValueError("Invalid worker identity.")
        return cls(token, run_id, invocation, deadline, tuple(caps), attempts, claims["task_sha256"])

    def remaining(self) -> float:
        return (self.expires_at_ns - time.time_ns()) / SECOND

    def claim_task(self, task: str) -> bool:
        with self._lock:
            if self._admitted or self.remaining() <= 0 or sha256(task.encode()).hexdigest() != self.task_hash:
                return False
            self._admitted = True
            return True

    def claim_action(self, run_id: str, invocation_id: str, action_id: str) -> bool:
        with self._lock:
            if (run_id != self.run_id or invocation_id != self.invocation_id or self.remaining() <= 0
                    or not self._admitted or not action_id or action_id in self._actions
                    or len(self._actions) >= self.max_lookup_attempts):
                return False
            self._actions.add(action_id)
            return True


def print_catalog(catalog: dict) -> None:
    """List identifiers in policy preference order, omitting URLs and free-form notes."""
    from opa_broker import capability_names

    if not catalog:
        print("  No lookup capabilities available.")
    for name, entries in sorted(catalog.items()):
        sources = []
        if isinstance(entries, list):
            sources = [capability_names([entry.get("id")]) for entry in entries if isinstance(entry, dict)]
        print(f"  {capability_names([name])}: {', '.join(sources) or 'unknown'}")


def check_opa(port: int, key: ec.EllipticCurvePrivateKey, *, show_catalog: bool = False) -> int:
    """Exercise the worker verifier on loopback without requesting a lookup."""
    from opa_broker import ActionError, PolicySession, policy_query, source_catalog

    def probe(signer):
        run_id = str(uuid4())
        deadline = time.time_ns() + 10 * SECOND
        token = issue_token(signer, run_id, "Startup check", [], deadline)
        identity = WorkerIdentity.verify(token, public_pem(signer), run_id)
        return {"role": "worker", "run_id": run_id, "invocation_id": identity.invocation_id,
                "action_id": str(uuid4()), "expires_at_ns": deadline, "worker_token": token}

    try:
        signed = probe(key)
        if policy_query(port, "worker_ready", signed) is not True:
            raise ValueError("OPA did not accept the configured worker signer.")
        if policy_query(port, "worker_ready", probe(ec.generate_private_key(ec.SECP256R1()))) is not False:
            raise ValueError("OPA did not reject an untrusted worker signer.")
        for rule in ("worker_allow", "worker_allow_destinations"):
            if policy_query(port, rule, signed) is not False:
                raise ValueError(f"Expected a denial from OPA's {rule} endpoint.")
        catalog = policy_query(port, "sources", {"role": "worker"})
        if not isinstance(catalog, dict):
            raise ValueError("OPA returned an invalid worker catalog.")
    except ActionError as error:
        raise ValueError(str(error)) from None

    if show_catalog:
        print(f"OPA catalog by agent role (shared OPA service on port {port})")
        print("Delegated worker capabilities (tasks assigned by the orchestrator)")
        print("  Each worker can use only the capabilities granted for its task.")
        print_catalog(catalog)
        print("Standalone agent capabilities (direct requests and one-off runs)")
        try:
            standalone = source_catalog(PolicySession(port, "startup", "standalone"))
        except ActionError:
            # The optional listing must not change the outcome of the trust check.
            print("  Could not load the standalone agent's capabilities from OPA.")
        else:
            if standalone == catalog:
                print("  Same capabilities and sources as delegated workers.")
            else:
                print_catalog(standalone)
    return len(catalog)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-opa", type=int, metavar="PORT")
    parser.add_argument("--show-catalog", action="store_true", help="List OPA sources by agent role after verification")
    add_config_argument(parser)
    args = parser.parse_args()
    if args.show_catalog and args.check_opa is None:
        parser.error("--show-catalog requires --check-opa")
    try:
        if args.check_opa is None:
            print(prepare_keys(KEY_DIR))
        else:
            configure_limits(load_config(parser, args))
            count = check_opa(args.check_opa, signing_key(), show_catalog=args.show_catalog)
            print(f"OPA verified the worker signer. Available worker capabilities: {count}.")
            if not count:
                print("Workers are text-only because OPA lists no worker capabilities.")
    except (ValueError, OSError, TypeError) as error:
        parser.exit(1, f"Worker identity check failed: {error}\n")
