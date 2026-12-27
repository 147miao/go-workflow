"""Opt-in local Codex hooks for a single Linux Go checkout. No network or model calls."""

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

GUIDE = """Go workflow is active for this checkout. Apply these steps only to authorized Go code changes. Respect read-only requests and any narrower scope. Work directly toward a small, complete tested change.
- Make one focused inspection pass. Read related definitions, usages and existing tests together. Prefer existing package helpers and the simplest implementation that meets every requirement. Account for side effects on shared state, ordering, failure paths and ownership where relevant.
- Reuse existing tests and add concise new regressions for risks they miss. For behavior that mirrors an existing API, compare with that API on a fresh instance including edge cases. Keep code idiomatic and readable. Group related implementation and test edits.
- Run gofmt and the appropriate focused tests together once ready. Use a 20–30 second yield for builds and tests where available, preserving exit status. Use the race detector on concurrent changes. Resolve every observed failure. Do not repeat successful checks on unchanged code without a specific reason.
- The completion hook runs go test -count=1 ./... separately in an offline container after code changes. Retain any checks the user explicitly requests. Report only evidence you have observed. When requirements and focused checks are satisfied, finish with a brief result and any limitations."""
DECL = re.compile(r"^(?:func\s+(?:\([^)]*\)\s*)?|type\s+)([A-Za-z_]\w*)\b", re.ASCII)
WORD = re.compile(r"[A-Z]+(?=[A-Z][a-z]|$)|[A-Z]?[a-z]+|[A-Z]+")
FILE = re.compile(r"[A-Za-z0-9_./+-]{1,180}", re.ASCII)
EXCLUDE = {"testdata", "vendor", "node_modules", "dist"}
MAX_BYTES = 6 * 1024 * 1024


GENERIC = set(
    """a all an and are as at by do for from has if in is it of on or that the
to was will with should must may shall when there this their its your any every
before after into next only does not per first last also already can same such
then via just each call new use add fix run avoid never where here under instead
while two please ready follow work make write build update implement change read
check test tests gofmt document docs include code source task existing behavior
otherwise provide support command related project file relevant example original
needed public temporary correct independent directory workspace summary summarize
these complete proper problem expected cover appropriate against without inside
outside enable result value error interface given changes function type keep
method name write user does using field exact target""".split()
)


def terms(s):
    result = set()
    for word in WORD.findall(s):
        if len(word) < 4:
            continue
        term = word.lower()
        if term.endswith("s") and not term.endswith("ss"):
            term = term[:-1]
        if term not in GENERIC:
            result.add(term)
    return result


def describe(root, prompt):
    """A bounded, approximate location hint. Never include source text or comments."""
    keywords = terms(prompt)
    needles = set(re.findall(r"\b[A-Z][A-Za-z0-9_]{2,}\b", prompt))
    entries = []
    freq = Counter()
    sig = hashlib.sha256()
    remaining = MAX_BYTES
    count = 0
    for cwd, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in EXCLUDE)
        for f in sorted(files):
            if not f.endswith(".go") and f not in ("go.mod", "go.sum"):
                continue
            path = Path(cwd) / f
            try:
                st = path.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            rel = path.relative_to(root).as_posix()
            sig.update(repr((rel, st.st_size, st.st_mtime_ns)).encode())
            count += 1
            if count > 8000:
                return "large", []
            if (
                not prompt
                or st.st_size > min(remaining, 350000)
                or not FILE.fullmatch(rel)
                or f.endswith("_test.go")
                or not f.endswith(".go")
            ):
                continue
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as stream:
                    data = stream.read(min(remaining, 350000))
            except OSError:
                continue
            remaining -= len(data)
            if b"Code generated" in data[:500]:
                continue
            lines = data.decode("utf-8", "replace").splitlines()
            for n, line in enumerate(lines, 1):
                match = DECL.match(line)
                if not match:
                    continue
                name = match[1]
                tokens = terms(name)
                freq.update(tokens)
                if len(name) < 80:
                    explicit = name in needles and name.lower() not in GENERIC
                    entries.append((rel, n, name, tokens, explicit))
    ranked = []
    for rel, line, name, tokens, explicit in entries:
        weight = 12 * explicit + sum(
            2 + 1 / (1 + freq[t]) for t in tokens & keywords
        ) / (1 + 0.1 * len(tokens))
        if weight:
            ranked.append(
                (
                    -round(weight / (1 + 0.12 * rel.count("/")), 3),
                    len(rel),
                    rel,
                    line,
                    name,
                )
            )
    seen = Counter()
    hints = []
    for _, _, f, n, symbol in sorted(ranked):
        if seen[symbol] >= 2 or seen[f] >= 6:
            continue
        hints.append(f"{f}:{n} {symbol}")
        seen[symbol] += 1
        seen[f] += 1
        if len(hints) >= 18:
            break
    return sig.hexdigest(), hints


def acceptance_file(root):
    """Only an explicitly provided test file can be added to the disposable layer."""
    path = os.getenv("GO_WORKFLOW_CONTRACT")
    package = Path(os.getenv("GO_WORKFLOW_PACKAGE", "."))
    if not path:
        if package != Path("."):
            raise ValueError("package specified without contract")
        return None, set(), package
    f = Path(path)
    if (
        package.is_absolute()
        or ".." in package.parts
        or not FILE.fullmatch(str(package))
    ):
        raise ValueError("invalid package")
    folder = root / package
    if not folder.is_dir() or folder.resolve() != folder:
        raise ValueError("package must be a real directory under the module")
    target = folder / "zz_go_workflow_contract_test.go"
    if (
        not f.is_absolute()
        or f.is_symlink()
        or not f.is_file()
        or f.resolve().is_relative_to(root)
        or f.stat().st_size > 1_048_576
        or not f.name.endswith("_test.go")
        or target.exists()
        or target.is_symlink()
    ):
        raise ValueError("expected a separate trusted test file")
    names = set(
        re.findall(r"(?m)^func\s+(Test[A-Z0-9_]\w*)\s*\(", f.read_text(), re.ASCII)
    )
    if not names:
        raise ValueError("contract needs named Go tests")
    return f, names, package


def parse_stream(log, required):
    """Fail closed if an external test or any of its subtests did not run."""
    # The first line is from `go list` in the same disposable environment.
    package = log.readline().decode("utf-8", "replace").strip()
    passed, skipped = set(), set()
    text, problems = [], []
    size = problem_size = 0
    for line in log:
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, UnicodeError):
            continue
        if not isinstance(event, dict):
            continue
        name = event.get("Test") or ""
        if not isinstance(name, str):
            continue
        if package and event.get("Package") == package:
            if event.get("Action") == "pass" and name in required:
                passed.add(name)
            if event.get("Action") == "skip" and name.split("/")[0] in required:
                skipped.add(name.split("/")[0])
        msg = event.get("Output", "")
        if not isinstance(msg, str):
            continue
        if problem_size < 256000 and (
            name.split("/")[0] in required or event.get("Action") == "build-output"
        ):
            problems.append(msg)
            problem_size += len(msg)
        elif size < 256000 and (not name or msg.lstrip().startswith("--- FAIL:")):
            text.append(msg)
            size += len(msg)
    return "".join(problems + text), sorted((required - passed) | skipped)


def suite(root, cache):
    contract, required, package = acceptance_file(root)
    sdk = Path(os.environ["GO_WORKFLOW_SDK"]).resolve(strict=True)
    modules = Path(os.environ["GO_WORKFLOW_MODULES"]).resolve(strict=True)
    if not (sdk / "bin/go").is_file() or not modules.is_dir() or modules == Path("/"):
        raise ValueError("bad SDK or module cache")
    cache.mkdir(exist_ok=True, parents=True, mode=0o700)
    args = [
        "/usr/bin/bwrap",
        "--die-with-parent",
        "--new-session",
        "--unshare-pid",
        "--unshare-net",
        "--clearenv",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/bin",
        "/bin",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--ro-bind",
        str(sdk),
        "/sdk",
        "--ro-bind",
        str(modules),
        "/modules",
        "--ro-bind",
        "/etc/hosts",
        "/etc/hosts",
        "--overlay-src",
        str(root),
        "--tmp-overlay",
        "/src",
        "--bind",
        str(cache),
        "/cache",
        "--chdir",
        "/src",
    ]
    for key, val in dict(
        HOME="/tmp",
        PATH="/sdk/bin:/usr/bin:/bin",
        GOMODCACHE="/modules",
        GOCACHE="/cache",
        GOENV="off",
        GOWORK="off",
        GOPROXY="off",
        GOTOOLCHAIN="local",
        GOFLAGS="-mod=readonly",
        LANG="C.UTF-8",
    ).items():
        args += ["--setenv", key, val]
    if contract:
        destination = Path("/src") / package / "zz_go_workflow_contract_test.go"
        args += [
            "--ro-bind",
            str(contract),
            str(destination),
            "--",
            "/bin/sh",
            "-ec",
            '/sdk/bin/go list -f "{{.ImportPath}}" "$1" && exec /sdk/bin/go test -count=1 -json ./...',
            "go-workflow",
            "./" + str(package),
        ]
    else:
        args += ["--", "/sdk/bin/go", "test", "-count=1", "./..."]
    with tempfile.TemporaryFile() as log:
        proc = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            timeout=138,
            env={},
            check=False,
        )
        log.seek(0)
        if contract:
            out, missing = parse_stream(log, required)
            if proc.returncode == 0 and missing:
                return "unavailable", missing
        else:
            out = log.read(512000).decode("utf-8", "replace")
        if proc.returncode == 0:
            return "pass", sorted(required)
    # Don't inject arbitrary test output into an instruction.
    failures = re.findall(r"^--- FAIL: (Test[A-Za-z0-9_]+)\b", out, re.MULTILINE)
    locations = re.findall(
        r"(?m)^(?:\s+|\./)?([A-Za-z0-9_./-]+\.go:[0-9]+)(?::|\s)", out
    )
    flags = [
        "read-only file system",
        "operation not permitted",
        "module lookup disabled",
        "bwrap:",
        "go: downloading",
    ]
    if not failures and (not locations or any(flag in out.lower() for flag in flags)):
        return "unavailable", []
    return "fail", list(dict.fromkeys(failures + locations))[:12]


def hook(event, stage):
    rootname = os.getenv("GO_WORKFLOW_ROOT")
    if not rootname or not Path(rootname).is_absolute():
        return {}
    root = Path(rootname).resolve()
    if (
        not event.get("cwd")
        or root != Path(event["cwd"]).resolve()
        or root == Path("/")
        or not (root / "go.mod").is_file()
        or (root / "go.mod").is_symlink()
    ):
        return {}
    state = Path(os.environ["PLUGIN_DATA"])
    if (
        not state.is_absolute()
        or state.resolve().is_relative_to(root)
        or root.is_relative_to(state.resolve())
    ):
        raise ValueError("use a private cache outside the checkout")
    state.mkdir(exist_ok=True, parents=True, mode=0o700)
    sid = hashlib.sha256((str(root) + "\0" + event["session_id"]).encode()).hexdigest()
    before = state / (sid + ".before")
    if stage == "start" and event.get("hook_event_name") == "UserPromptSubmit":
        digest, hints = describe(root, event.get("prompt", ""))
        before.write_text(digest)
        text = GUIDE
        if hints:
            text += (
                "\nPossible existing declarations (name matches, may be incomplete)\n"
                + "\n".join(hints)
            )
        return {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": text,
            }
        }
    if (
        stage != "verify"
        or event.get("hook_event_name") != "Stop"
        or not before.is_file()
    ):
        return {}
    prev = before.read_text()
    digest, _ = describe(root, "")
    if digest == prev and digest != "large":
        return {}
    # The opt-in root identifies a trusted Go module. The suite never runs on the host.
    status, issues = suite(
        root, state / ("cache-" + hashlib.sha256(os.fsencode(root)).hexdigest()[:18])
    )
    if os.getenv("GO_WORKFLOW_CONTRACT"):
        # Receipts keep the two passes distinguishable without storing test output.
        phase = "retry" if event.get("stop_hook_active") else "initial"
        receipt = {"digest": digest, "status": status, "evidence": issues}
        (state / f"{sid}.{phase}.json").write_text(json.dumps(receipt))
    if status == "pass":
        before.write_text(digest)
        return {
            "systemMessage": "Go workflow 通过了隔离环境下的 go test -count=1 ./...。"
        }
    if status == "unavailable":
        return {"systemMessage": "Go workflow 无法完成离线全量测试。请勿视为验收通过。"}
    if event.get("stop_hook_active"):
        return {
            "systemMessage": "Go workflow 复验仍有失败，已停止自动修复。请保留现场。"
        }
    return {
        "decision": "block",
        "reason": "The isolated Go suite failed. Investigate these failures, fix regressions and verify once. Preserve original tests and scope. Evidence from test names and locations follows.\n"
        + "\n".join(issues),
    }


def gate():
    # --verify has a process exit status, independent of any assistant response.
    os.umask(0o077)
    try:
        root = Path(os.environ["GO_WORKFLOW_ROOT"]).resolve(strict=True)
        if (
            root != Path.cwd().resolve()
            or root == Path("/")
            or not (root / "go.mod").is_file()
            or (root / "go.mod").is_symlink()
        ):
            raise ValueError("wrong module")
        cache = (
            Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
            / "codex-go-workflow"
        )
        if (
            not cache.is_absolute()
            or cache.resolve().is_relative_to(root)
            or root.is_relative_to(cache.resolve())
        ):
            raise ValueError("cache must be outside the checkout")
        status, issues = suite(
            root, cache / hashlib.sha256(os.fsencode(root)).hexdigest()[:18]
        )
    except (KeyError, ValueError, OSError, subprocess.SubprocessError):
        status, issues = "unavailable", []
    print(json.dumps({"status": status, "evidence": issues}))
    return {"pass": 0, "fail": 1, "unavailable": 2}[status]


if __name__ == "__main__":
    if sys.argv[1:] == ["gate"]:
        raise SystemExit(gate())
    try:
        response = hook(json.load(sys.stdin), sys.argv[1])
    except (KeyError, ValueError, OSError, subprocess.SubprocessError):
        response = {"systemMessage": "Go workflow 运行条件不满足，未完成验收。"}
    print(json.dumps(response, ensure_ascii=False))
