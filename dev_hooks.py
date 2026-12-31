"""Handle Codex hook events for privacy checks, unit tests and README review."""

import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile

from git_privacy import PUBLIC_PATHS, Rejected, check_worktree, preflight
from makita_config import local_environment


# Run Git and test commands from the directory containing this script.
ROOT = Path(__file__).resolve().parent
# Limit test execution so the Stop hook has time to report the result.
TEST_TIMEOUT = 45
# Identify shell operators that can separate commands in the hook input.
SHELL_BOUNDARIES = re.compile(r"^[;&|()]+$")
# Show callers the staging command format this hook accepts.
EXPLICIT_PATHS = (
    "From the repository root, make a separate shell tool call containing only "
    "git add -- path/to/file, with every file listed explicitly. "
    "Run scans, diff checks, commits, and pushes in separate calls."
)


# Format an advisory message for Codex to display.
def message(text):
    return {"systemMessage": text}


# Format a PreToolUse decision that blocks a shell command and explains why.
def deny(reason):
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}


# Require direct staging commands to name exact allowlisted files that pass the offline scan.
def check_staging(event):
    inputs = event.get("tool_input", {})
    command = inputs.get("command", "")
    if "git" not in command or "add" not in command:
        return {}
    try:
        lexer = shlex.shlex(command.replace("\n", ";"), posix=True, punctuation_chars=";&|()")
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return deny(EXPLICIT_PATHS) if re.match(r"\s*git\s+add\b", command) else {}
    # Look for staging commands anywhere in a compound command before enforcing the standalone form.
    segments = [[]]
    for word in words:
        if SHELL_BOUNDARIES.fullmatch(word):
            segments.append([])
        else:
            segments[-1].append(word)
    if not any(segment and Path(segment[0]).name == "git" and "add" in segment[1:] for segment in segments):
        return {}
    words = shlex.split(command)
    if words[:2] != ["git", "add"] or any(char in command for char in "\n\r;&|<>`$\\"):
        return deny(EXPLICIT_PATHS)
    paths = words[2:]
    if paths[:1] == ["--"]:
        paths = paths[1:]
    cwd = inputs.get("workdir") or event.get("cwd") or str(ROOT)
    if Path(cwd).resolve() != ROOT or not paths or any(path.startswith("-") for path in paths):
        return deny(EXPLICIT_PATHS)
    if any(os.fsencode(path) not in PUBLIC_PATHS for path in paths):
        return deny("Use exact file paths from the repository publication allowlist.")
    try:
        check_worktree(paths)
    except Rejected as error:
        return deny(str(error))
    except OSError:
        return deny("The offline privacy scan could not read the requested files.")
    return {}


# Separate index changes, test inputs and README review without storing paths or file contents.
def file_snapshot():
    def listed(*args):
        return subprocess.check_output(
            ["git", "ls-files", "-z", *args],
            cwd=ROOT, stderr=subprocess.DEVNULL, timeout=10, env=local_environment(),
        )

    checkout = hashlib.sha256(listed("--stage"))
    source = hashlib.sha256()
    review = hashlib.sha256()
    readme = None
    paths = listed("--cached", "--others", "--exclude-standard")
    for name in sorted(set(paths.split(b"\0")) - {b""}):
        try:
            info = (ROOT / os.fsdecode(name)).lstat()
        except FileNotFoundError:
            continue
        metadata = info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
        record = name + b"\0" + repr(metadata).encode() + b"\0"
        checkout.update(record)
        if name == b"README.md":
            readme = hashlib.sha256(record).hexdigest()
            continue
        # Include repository instructions and skills even when no executable code changed.
        review.update(record)
        if name.endswith((b".py", b".rego", b".toml", b".json", b".sh")):
            source.update(record)
    return {
        "checkout": checkout.hexdigest(), "source": source.hexdigest(),
        "review": review.hexdigest(), "readme": readme,
    }


# Locate the checkout and session's baseline in an owner-only temporary directory.
def baseline_file(session_id):
    directory = Path(tempfile.gettempdir()) / f"agentmakita-hooks-{os.getuid()}"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise OSError("Unsafe hook state directory")
    key = hashlib.sha256(os.fsencode(ROOT) + b"\0" + session_id.encode()).hexdigest()
    return directory / key


# Atomically replace the session baseline with the current turn ID and fingerprint.
def remember_snapshot(baseline, turn_id):
    snapshot = file_snapshot()
    with tempfile.NamedTemporaryFile(mode="w", dir=baseline.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump([turn_id, snapshot], stream)
            stream.close()
            temporary.replace(baseline)
        finally:
            temporary.unlink(missing_ok=True)


# Run the unit suite with a deadline and report its outcome without displaying test output.
def run_tests():
    try:
        result = subprocess.run(
            [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"],
            cwd=ROOT, capture_output=True, text=True, errors="replace", timeout=TEST_TIMEOUT,
            env=local_environment(),
        )
    except subprocess.TimeoutExpired:
        return message(f"agentMakita unit tests timed out after {TEST_TIMEOUT} seconds.")
    count = re.search(r"^Ran (\d+) tests? in ", result.stderr, re.MULTILINE)
    skipped = re.search(r"^(?:OK|FAILED) \([^\n]*\bskipped=(\d+)", result.stderr, re.MULTILINE)
    if result.returncode != 0:
        return message("agentMakita unit tests failed. Run python3 -B -m unittest discover -s tests for details.")
    if not count or count[1] == "0":
        return message("agentMakita unit tests ran without discovering any tests.")
    return message(f"agentMakita unit tests passed ({count[1]} run, {skipped[1] if skipped else '0'} skipped).")


# Dispatch staging checks and compare each completed turn with its saved baseline.
def run_hook(event):
    name = event["hook_event_name"]
    if name == "PreToolUse":
        return check_staging(event)
    session_id = event.get("session_id")
    if name not in {"UserPromptSubmit", "Stop"} or not session_id or event.get("stop_hook_active"):
        return {}
    baseline = baseline_file(session_id)
    turn_id = event.get("turn_id")
    if name == "UserPromptSubmit":
        remember_snapshot(baseline, turn_id)
        return {}
    try:
        original_turn, before = json.loads(baseline.read_text())
    except FileNotFoundError:
        return {}
    if original_turn and turn_id and original_turn != turn_id:
        return {}
    baseline.unlink(missing_ok=True)
    after = file_snapshot()
    if before == after:
        return {}
    try:
        preflight()
    except (Rejected, OSError, ValueError) as error:
        detail = str(error) if isinstance(error, Rejected) else "The local check could not complete."
        return {"decision": "block", "reason": (
            f"Git privacy preflight failed. {detail} Review locally and rerun "
            "python3 -B git_privacy.py preflight. Report unresolved issues without exposing private details."
        )}
    result = "Git privacy preflight passed."
    # A turn that updates this hook may have started with the old two-digest baseline.
    if not isinstance(before, dict):
        before = {"source": before[1]} if isinstance(before, list) and len(before) == 2 else {}
    if before.get("source") != after["source"]:
        result += " " + run_tests()["systemMessage"]
    if before.get("review") != after["review"] and (
        after["readme"] is None or before.get("readme") == after["readme"]
    ):
        return {"decision": "block", "reason": (
            f"{result} Use $agentmakita-architecture-diagrams to review README.md and its "
            "Mermaid diagrams against this turn's changes. Update affected sections and diagrams, "
            "then rerun python3 -B git_privacy.py preflight after edits. If the documentation "
            "is already accurate, leave it unchanged and briefly explain why."
        )}
    return message(result)


# Read one hook event from standard input and write one JSON response.
if __name__ == "__main__":
    try:
        event = json.load(sys.stdin)
        output = run_hook(event)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        output = message("agentMakita development hook could not complete its check.")
    print(json.dumps(output))
