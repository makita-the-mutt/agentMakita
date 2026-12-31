#!/usr/bin/env python3
# Contains the local Git privacy scanner and the entry points used by its CLI and Git hooks.
"""Scan Git's staged snapshot, commit messages, and outgoing history locally."""

import argparse
from functools import lru_cache
import os
from pathlib import Path
import re
import subprocess
import sys


# List the repository-relative paths approved for publication by the local Git hooks.
PUBLIC_PATHS = {
    b".agents/skills/agentmakita-a2a-diagnostics/SKILL.md",
    b".agents/skills/agentmakita-architecture-diagrams/SKILL.md",
    b".agents/skills/agentmakita-codex-integration/SKILL.md",
    b".gitignore", b"AGENTS.md", b"README.md", b"a2a_client.py",
    b"a2a_server.py", b"codex-hooks.example.json", b"config.example.toml", b"dev_hooks.py",
    b"git_privacy.py", b"install_dependencies.sh", b"makita_config.py", b"model_defaults.toml", b"orchestrator.py",
    b"opa_broker.py", b"policies/makita.rego", b"policies/server.rego", b"policies/sources.json",
    b"restart_makita.sh", b"run_agent.py", b"send_a2a.py", b"smoke_a2a.py",
    b"tests/test_opa.py", b"worker_identity.py", b"tests/test_identity.py",
    b"restart_listener.py",
    b"tests/test_restart.py", b"tests/test_dev_hooks.py",
}
HOOKS = ("pre-commit", "commit-msg", "pre-push")
MAX_BYTES = 512 * 1024
NOREPLY = re.compile(r"[A-Za-z0-9+-]+@users\.noreply\.github\.com", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
RULES = {
    "private key": r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----",
    "provider credential": (
        r"\b(?:sk-(?:proj-|ant-)?[\w-]{20,}|gh[pousr]_[\w]{20,}|github_pat_[\w]{20,}"
        r"|(?:AKIA|ASIA)[A-Z0-9]{16}|xox[baprs]-[\w-]{12,}|AIza[\w-]{30,}"
        r"|hf_[A-Za-z0-9]{20,}|npm_[A-Za-z0-9]{20,}"
        r"|eyJ[\w-]+\.eyJ[\w-]+\.[\w-]{12,})\b"
    ),
    "literal credential": (
        r"""(?im)\b(?:[\w.-]*(?:password|passwd|api[_-]?key|secret|access[_-]?token|auth[_-]?token))["']?"""
        r"""\s*[:=]\s*(?:["'][^"'\r\n]+["']|[a-z0-9_+/=-]{8,}\s*$)"""
    ),
    "credential in URL or authorization header": (
        r"(?i)\b[a-z][a-z0-9+.-]*://[^\s/@:]+:[^\s/@]+@"
        r"|\bauthorization\s*:\s*(?:basic|bearer)\s+[A-Za-z0-9_./+=-]{8,}"
    ),
    "personal filesystem path": r"(?i)(?:/home/|/users/|[a-z]:\\users\\)[\w.-]+",
    "private network address": (
        r"\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b"
    ),
}


class Rejected(Exception):
    """A reason safe to print without revealing the matched content."""


# Run a local Git command with replacement objects disabled and return its output.
def git(*args: str) -> bytes:
    result = subprocess.run(
        ["git", "--no-replace-objects", *args], capture_output=True, check=False,
    )
    if result.returncode:
        raise Rejected(f"Git's {args[0]} check failed.")
    return result.stdout


# Reject binary, oversized, or non-UTF-8 data and flag content that matches privacy rules.
def check_text(raw: bytes, location: str) -> None:
    if len(raw) > MAX_BYTES or b"\0" in raw:
        raise Rejected(f"{location} contains binary or oversized content.")
    try:
        value = raw.decode("utf-8")
    except UnicodeError:
        raise Rejected(f"{location} contains non-UTF-8 content.") from None
    for label, pattern in RULES.items():
        if re.search(pattern, value):
            raise Rejected(f"{location} matches the {label} rule.")
    if any(not NOREPLY.fullmatch(email) for email in EMAIL.findall(value)):
        raise Rejected(f"{location} contains a non-noreply email address.")


# Require a GitHub noreply email and scan the full Git identity for sensitive content.
def check_identity(identity: bytes) -> None:
    match = re.search(rb"<([^<>]+)>", identity)
    if not match or not NOREPLY.fullmatch(match[1].decode("ascii", errors="replace")):
        raise Rejected("Git author or committer email must be a GitHub noreply address.")
    check_text(identity, "Git identity")


# Check a Git blob's size and content and cache the result by object ID.
@lru_cache(maxsize=None)
def check_blob(oid: str) -> None:
    if int(git("cat-file", "-s", oid)) > MAX_BYTES:
        raise Rejected("This file exceeds the size limit.")
    check_text(git("cat-file", "blob", oid), "File content")


# Require an allowlisted regular file and report any privacy finding with its path.
def check_file(path: bytes, mode: bytes, oid: bytes) -> None:
    if path not in PUBLIC_PATHS:
        raise Rejected("A path outside the explicit publication allowlist was found.")
    if mode not in {b"100644", b"100755"}:
        raise Rejected(f"{path.decode()} is not a regular file.")
    try:
        check_blob(oid.decode("ascii"))
    except Rejected as error:
        raise Rejected(f"{path.decode()} — {error}") from None


# Scan every staged file and check the configured author and committer identities.
def check_index() -> None:
    for entry in git("ls-files", "--stage", "--full-name", "-z", "--", ":/").split(b"\0"):
        if not entry:
            continue
        fields, path = entry.split(b"\t", 1)
        mode, oid, stage = fields.split()
        if stage != b"0":
            raise Rejected("The index contains an unresolved merge.")
        check_file(path, mode, oid)
    for role in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        check_identity(git("var", role))


# Scan the explicitly listed allowlisted files in the working tree.
def check_worktree(paths: list[str]) -> None:
    if not paths:
        raise Rejected("Provide the explicit paths you intend to stage.")
    root = Path(os.fsdecode(git("rev-parse", "--show-toplevel").rstrip(b"\n")))
    for name in paths:
        if os.fsencode(name) not in PUBLIC_PATHS:
            raise Rejected("A path outside the explicit publication allowlist was found.")
        path = root / name
        if path.is_symlink() or not path.is_file():
            raise Rejected(f"{name} is not a regular file.")
        with path.open("rb") as stream:
            check_text(stream.read(MAX_BYTES + 1), name)


# Recursively scan the files in a committed tree and cache the result by tree ID.
@lru_cache(maxsize=None)
def check_tree(tree: str) -> None:
    for entry in git("ls-tree", "-r", "-z", tree).split(b"\0"):
        if entry:
            fields, path = entry.split(b"\t", 1)
            mode, _, oid = fields.split()
            check_file(path, mode, oid)


# Scan reachable commits for private identities, messages, and file content.
def check_history(tips: list[str]) -> None:
    if not tips:
        return
    if git("rev-parse", "--is-shallow-repository").strip() != b"false":
        raise Rejected("A full clone is required to scan commit history.")
    for oid in git("rev-list", *tips, "--").decode("ascii").splitlines():
        headers, _, message = git("cat-file", "commit", oid).partition(b"\n\n")
        for line in headers.splitlines():
            if line.startswith((b"author ", b"committer ")):
                check_identity(line)
        check_text(message, "Commit message")
        check_tree(git("rev-parse", f"{oid}^{{tree}}").decode("ascii").strip())


# Read proposed ref updates from Git and check the history of outgoing branch tips.
def check_push() -> None:
    tips = []
    for update in sys.stdin.buffer:
        local_ref, oid, remote_ref, _ = update.split()
        if not oid.strip(b"0"):
            continue
        check_text(local_ref, "Local ref name")
        check_text(remote_ref, "Remote ref name")
        if not remote_ref.startswith(b"refs/heads/"):
            raise Rejected("Only branch pushes are supported by this privacy policy.")
        if not re.fullmatch(rb"[a-f0-9]{40}|[a-f0-9]{64}", oid):
            raise Rejected("Git supplied an invalid object ID.")
        tips.append(oid.decode("ascii"))
    check_history(tips)


def hook_directory() -> Path:
    override = subprocess.run(
        ["git", "config", "--get-all", "core.hooksPath"], capture_output=True, check=False,
    )
    if override.returncode != 1:
        raise Rejected("A custom core.hooksPath is active or Git could not check it.")
    hooks = Path(os.fsdecode(git("rev-parse", "--path-format=absolute", "--git-common-dir").strip())) / "hooks"
    if hooks.is_symlink():
        raise Rejected("Review the symbolic link at the Git hooks directory.")
    return hooks


def check_hooks() -> None:
    """Verify the installed guards without executing or replacing them."""
    hooks = hook_directory()
    source = Path(__file__).read_bytes()
    for name in HOOKS:
        target = hooks / name
        if target.is_symlink():
            raise Rejected(f"Review the symbolic link at the {name} hook.")
        if not target.is_file() or not os.access(target, os.X_OK):
            raise Rejected(f"The {name} hook is missing or not executable. Review and run python3 -B git_privacy.py install.")
        if target.read_bytes() != source:
            raise Rejected(f"The {name} hook differs from git_privacy.py. Review installed copies locally before replacing them.")


def preflight() -> None:
    """Check unstaged edits, new files, the complete index and installed guards."""
    modified = git("diff-files", "--name-only", "--no-renames", "--diff-filter=d", "-z", "--", ":/")
    new = git("ls-files", "--others", "--exclude-standard", "--full-name", "-z", "--", ":/")
    paths = [os.fsdecode(path) for path in (modified + new).split(b"\0") if path]
    if paths:
        check_worktree(paths)
    check_index()
    check_hooks()


# Install copies of this script as Git hooks after checking for conflicting hook settings or files.
def install() -> None:
    hooks = hook_directory()
    source = Path(__file__).read_bytes()
    for name in HOOKS:
        target = hooks / name
        if target.is_symlink() or (target.exists() and target.read_bytes() != source):
            raise Rejected("An existing hook needs manual review before installation.")
    hooks.mkdir(exist_ok=True)
    for name in HOOKS:
        target = hooks / name
        if not target.exists():
            with target.open("xb") as stream:
                stream.write(source)
        target.chmod(0o755)


# Run the check for the active Git hook or dispatch the selected CLI subcommand.
def main() -> None:
    hook = Path(sys.argv[0]).name
    if hook == "pre-commit":
        check_index()
    elif hook == "commit-msg":
        check_text(Path(sys.argv[1]).read_bytes(), "Commit message")
    elif hook == "pre-push":
        check_push()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("check", choices=("install", "files", "index", "history", "preflight"))
        parser.add_argument("paths", nargs="*")
        args = parser.parse_args()
        if args.paths and args.check != "files":
            parser.error("Paths are accepted only with the files check.")
        if args.check == "install":
            install()
        elif args.check == "files":
            check_worktree(args.paths)
        elif args.check == "index":
            check_index()
        elif args.check == "preflight":
            preflight()
        else:
            check_history(["--all"])
    print("Git privacy check passed.", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except Rejected as error:
        sys.exit(f"Git privacy check blocked the operation. {error}")
    except (OSError, ValueError, IndexError):
        sys.exit("Git privacy check could not complete. The operation was blocked.")
