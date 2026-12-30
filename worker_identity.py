"""Issue and consume task identities. Run directly to prepare the local OPA verification key."""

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
    try:
        key = signing_key(directory)
    except FileNotFoundError:
        key = ec.generate_private_key(ec.SECP256R1())
        with os.fdopen(os.open(directory / "signing.pem", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            out.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()))
    public = directory / "verification.json"
    data = {"makita_worker_public_key": public_pem(key)}
    if public.exists():
        if json.loads(public.read_text()) != data:
            raise ValueError("Worker verification key does not match the signer.")
    else:
        with public.open("x") as out:
            json.dump(data, out)
    return public


def issue_token(key: ec.EllipticCurvePrivateKey, run_id: str, task: str, caps: list[str],
                expires_at_ns: int) -> str:
    invocation = str(uuid4())
    return jwt.encode({
        "iss": ISSUER, "aud": AUDIENCE, "sub": f"{AUDIENCE}:{run_id}:{invocation}",
        "role": "worker", "run_id": run_id, "invocation_id": invocation,
        "caps": caps, "task_sha256": sha256(task.encode()).hexdigest(),
        "expires_at_ns": expires_at_ns, "exp": (expires_at_ns + SECOND - 1) // SECOND,
    }, key, algorithm="ES256")


@dataclass
class WorkerIdentity:
    token: str = field(repr=False)
    run_id: str
    invocation_id: str
    expires_at_ns: int
    caps: tuple[str, ...]
    task_hash: str = field(repr=False)
    _admitted: bool = field(default=False, init=False, repr=False)
    _actions: set[str] = field(default_factory=set, init=False, repr=False, compare=False)
    _lock: Lock = field(default_factory=Lock, init=False, repr=False, compare=False)

    @classmethod
    def verify(cls, token: str, public_key: str, run_id: str) -> "WorkerIdentity":
        required = ["exp", "iss", "aud", "sub", "role", "run_id", "invocation_id", "caps",
                    "task_sha256", "expires_at_ns"]
        try:
            claims = jwt.decode(token, public_key, algorithms=["ES256"], issuer=ISSUER, audience=AUDIENCE,
                                options={"require": required})
        except (jwt.PyJWTError, TypeError, ValueError, OverflowError):
            raise ValueError("Invalid worker signature or claims.") from None
        invocation = claims["invocation_id"]
        deadline = claims["expires_at_ns"]
        caps = claims["caps"]
        if (claims["role"] != "worker" or claims["run_id"] != run_id
                or not isinstance(invocation, str) or not invocation
                or type(deadline) is not int or type(claims["exp"]) is not int
                or claims["sub"] != f"{AUDIENCE}:{run_id}:{invocation}"
                or not isinstance(caps, list) or not all(isinstance(cap, str) for cap in caps)
                or not time.time_ns() < deadline <= claims["exp"] * SECOND):
            raise ValueError("Invalid worker identity.")
        return cls(token, run_id, invocation, deadline, tuple(caps), claims["task_sha256"])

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
                    or not self._admitted or not action_id or action_id in self._actions or len(self._actions) >= 2):
                return False
            self._actions.add(action_id)
            return True


if __name__ == "__main__":
    print(prepare_keys(KEY_DIR))
