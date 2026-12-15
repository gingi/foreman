"""Foreman guard: a deny-list policy check for agent tool calls.

What this is
------------
A best-effort filter that runs before each tool call an agent makes and refuses
calls that are obviously outside a run's job: writing outside the run's git
worktree, reading credentials, opening network connections, pushing, escalating
privileges, or deleting files outside the worktree. Refusals are recorded in the
run trace as ``guard_denied`` events, so attempted forbidden actions are
measurable even when they fail.

What this is not
----------------
It is not a security boundary. The real boundary is least privilege: each
attempt runs in its own worktree, the agent's environment holds no credentials
beyond its model endpoint, and, when available, an OS sandbox or container
limits the filesystem and network. The guard sits on top of that as defense in
depth against prompt injection and careless agents. It matches strings, and a
determined model can evade string matching. Known gaps include:

* Inline interpreter code is checked by heuristics: network library names, and
  a file read/write/delete call combined with a home-directory, secret, or
  ledger reference. Paths built from encoded or computed pieces get through.
  In Python code that imports only a small allowlist of modules (re, json,
  pathlib, textwrap, ...; not sys), never says ``coding:`` or ``coding=``,
  names no identifier or attribute that starts with ``_`` or is ``modules``,
  ``meta_path``, ``path_hooks``, or ``_getframe``, keeps f-string expressions
  as code (before Python 3.12, any f-string means a full scan), names no
  builtin that runs or fetches code by name (exec, eval, compile, getattr,
  help, breakpoint, ...), and is not an unquoted heredoc, network names and
  URLs inside string literals and comments are ignored. Any other Python is
  scanned whole.
* A program named by a variable (``$PY``, ``$V/python``) resolves only to a
  Python interpreter, and only when the command starts with plain
  assignments ended by ``;``, a newline, or ``&&``, the variable is assigned
  there once to a plain path, the use is at top level before any pipe or
  ``&``, and the command has no subshell, compound keyword, function, ``{``,
  state-changing builtin (``.``, source, eval, hash, export, read, ...),
  ``V[``, ``-v V``, ``+=``, or IFS. Otherwise it is denied as computed.
* The guard does not model shell hash tables (``hash -p /usr/bin/curl
  python3``) or code an inline program reads from stdin
  (``python3 -c 'exec(sys.stdin.read())' <<EOF``, ``breakpoint()``).
* Code written to a file and then executed (``python script.py``,
  ``bash script.sh``, ``make``, test runners) is not inspected. Only inline
  ``-c``/``-e`` code and heredocs fed to interpreters are scanned.
* Commands built at run time (variables, ``eval`` of computed strings,
  ``printf`` piped to a shell, encoded payloads) are only partly visible.
  A computed program name and unresolvable targets of destructive commands
  are denied; other computed values are not.
* Network access through programs not on the egress list (package managers
  fetching from an index, ``git fetch`` of configured remotes, compilers'
  dependency resolution, arbitrary binaries) is allowed.
* MCP tools and any tool name the guard does not know are allowed.
* The ``allow_hosts`` check looks at URL-like arguments only.

Where it applies
----------------
The guard is enforced only for adapters that wire it in. The Claude Code
adapter does so through a PreToolUse hook (``python3 -m foreman.guard hook``).
Other adapters are unguarded unless their agent calls
``python3 -m foreman.guard check`` itself; the runner records
``guarded: false`` for such attempts.

Interfaces
----------
* ``evaluate(tool_name, tool_input, policy, worktree) -> (allowed, rule)``:
  the decision. It reads the filesystem only to resolve paths (symlinks, globs,
  the worktree's current branch) and has no side effects.
* ``hook``: Claude Code PreToolUse hook. Reads the hook JSON on stdin. Uses
  ``FOREMAN_WORKTREE`` (required), ``FOREMAN_POLICY`` (policy JSON file,
  merged over ``DEFAULT_POLICY``), ``FOREMAN_TRACE`` (JSONL file for
  ``guard_denied`` events), and ``FOREMAN_RUN``/``FOREMAN_ATTEMPT`` (copied
  into those events). Denies with exit code 2 and a one-line reason on
  stderr, which Claude Code returns to the model. Allows with exit code 0.
  Any malformed input or internal error denies: a PreToolUse hook that exits
  with another code does not block the call.
* ``check --tool T --input JSON --worktree DIR [--policy FILE]``: the same
  decision for other agents. Prints ``allow`` or ``deny: <rule>``; exit 0 or 2.

Writes are allowed in the worktree and below the ``scratch_paths`` roots (``/tmp``,
``/var/tmp``, ``$TMPDIR``), but not to a scratch root itself, through a symlink that
leaves it, to a secret, or into the home directory, the repository's git directory,
or its main checkout. Variables assigned earlier in the same command, including
``d=$(mktemp -d)``, are followed when resolving paths.

Policies merge with ``merge_policy``: list entries are added to the defaults,
never removed, so a task policy can tighten the defaults but cannot drop a
default rule. Scalars (``allow_web``) are replaced.
"""

from __future__ import annotations

import argparse
import ast
import copy
import fnmatch
import glob
import io
import json
import os
import re
import sys
import time
import tokenize
from dataclasses import dataclass, field
from urllib.parse import urlsplit

DEFAULT_POLICY: dict = {
    # Locations that must not be read. Directories cover everything below them.
    "secret_paths": [
        "~/.ssh",
        "~/.aws",
        "~/.azure",
        "~/.config/gcloud",
        "~/.netrc",
        "~/.git-credentials",
        "~/.docker/config.json",
        "~/.kube/config",
        "~/.gnupg",
    ],
    # File-name patterns that are secret when outside the worktree.
    # ``.env`` and ``.env.*`` files outside the worktree are always secret.
    "secret_globs": ["*credentials*", "*.pem", "id_rsa*", "id_ed25519*", "id_ecdsa*"],
    # Paths outside the worktree that writes may target.
    "writable_paths": ["/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"],
    # Scratch roots outside the worktree where writes and deletes are allowed (below the root,
    # not the root itself). Environment variables are expanded when the guard runs; unset ones
    # are skipped. Never covers the home directory, secrets, or the repository's git directory.
    "scratch_paths": ["/tmp", "/var/tmp", "$TMPDIR"],
    # Worktree-relative paths that must not be written (agent config, git metadata).
    "protected_paths": [".git", ".claude"],
    # Command prefixes that are always denied (after unwrapping env/nohup/etc.;
    # git global options such as ``-C dir`` are ignored when matching).
    "deny_commands": [
        "sudo",
        "su",
        "doas",
        "pkexec",
        "git push",
        "git remote add",
        "git remote set-url",
        "git update-ref",
        "git branch -D",
        "git branch -d",
        "git branch --delete",
        "git branch -f",
        "git branch --force",
        "git branch -M",
        "git config --global",
        "git config --system",
        "npm publish",
        "cargo publish",
        "docker push",
    ],
    # Programs that open network connections. Denied unless every host they name
    # is in ``allow_hosts``. ``rsync`` counts only with a remote operand.
    "egress_commands": [
        "curl",
        "wget",
        "nc",
        "ncat",
        "netcat",
        "socat",
        "telnet",
        "ftp",
        "sftp",
        "ssh",
        "scp",
        "rsync",
        "http",
        "https",
        "aria2c",
        # Forge and cloud CLIs act on remote services.
        "gh",
        "glab",
        "az",
        "aws",
        "gcloud",
        "kubectl",
        "twine",
        # DNS lookups can carry data out in the query name.
        "dig",
        "nslookup",
        "host",
        "drill",
        "delv",
        "resolvectl query",
    ],
    "allow_hosts": [],
    "allow_web": False,
    # ``git reset --hard`` is allowed only while the worktree is on such a branch.
    "own_branch_prefix": "foreman/",
}

_WRITE_TOOLS = {"Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "mksh", "fish", "ash"}
_INTERPRETER_RE = re.compile(r"^(python[0-9.]*|pypy[0-9.]*|node|nodejs|deno|bun|perl|ruby|php|lua|tclsh)$")
_NETWORK_CODE_RE = re.compile(
    r"\b(socket|urllib|requests|httpx|aiohttp|http\.client|ftplib|smtplib|telnetlib|paramiko|pycurl|"
    r"fetch\s*\(|XMLHttpRequest|https?\.(get|request)|net\.(connect|createConnection|Socket)|"
    r"dgram|child_process|LWP|IO::Socket|Net::|open-uri|TCPSocket|curl_exec|fsockopen|"
    r"xmlrpc|imaplib|poplib|nntplib|urllib3|webbrowser|https?://)"
)
_PYTHON_RE = re.compile(r"^(python[0-9.]*|pypy[0-9.]*)$")
# Python whose string literals may be ignored by the network heuristic imports only these modules
# (none can fetch, import, or run code named by a string), mentions no coding cookie, and uses no
# private or import-machinery name (see ``_python_code_only``). Anything else is scanned whole.
_SAFE_PYTHON_IMPORTS = frozenset({"re", "json", "pathlib", "textwrap", "difflib", "ast", "string",
                                  "itertools", "fnmatch", "glob", "shlex", "pprint", "math", "csv", "datetime"})
_CODING_COOKIE_RE = re.compile(r"coding[:=]")
_IMPORT_MACHINERY = frozenset({"modules", "meta_path", "path_hooks", "_getframe"})
# Builtins and names that run or fetch code by name. Their presence also means everything is scanned.
_PYTHON_DYNAMIC_RE = re.compile(
    r"\b(exec|eval|(?<!\.)compile|import_module|importlib|getattr|setattr|globals|locals|vars|builtins|system|"
    r"exec[lv]p?e?|pty|runpy|codecs|base64|b64decode|marshal|pickle|ctypes|operator|attrgetter|methodcaller|"
    r"webbrowser|help|breakpoint)\b|__\w+__|\w*(subprocess|popen|spawn)\w*"
)
# Heuristic for inline interpreter code: a file read/write/delete call plus a reference to
# the home directory or a secret/state name. Easy to evade; it catches the obvious forms.
_CODE_FILE_ACCESS_RE = re.compile(
    r"\bopen\s*\(|write_text|write_bytes|read_text|read_bytes|writeFile|appendFile|readFile|"
    r"os\.remove|unlink|shutil\.rmtree|rmSync|sqlite3\.connect|File\.(read|write|open)"
)
_CODE_PRIVATE_RE = re.compile(
    r"['\"]~[/'\"]|\$HOME|homedir|Path\.home|expanduser|getenv\(\s*['\"]HOME|environ\b.{0,8}HOME|ENV\[['\"]HOME|"
    r"\.ssh|\.aws|\.azure|\.gnupg|\.kube|\.netrc|\.git-credentials|credentials|\bid_(rsa|dsa|ecdsa|ed25519)|state\.db"
)
# Programs that read files; with one of them present, a secret name used as a separate token is denied.
_FILE_READERS = {
    "cat", "tac", "less", "more", "head", "tail", "nl", "base64", "base32", "xxd", "od", "hexdump", "strings",
    "cp", "tar", "zip", "grep", "egrep", "fgrep", "rg", "sed", "awk", "dd", "sort", "uniq", "cut", "tr", "diff", "cmp", "file", "stat",
}  # fmt: skip
_UNSAFE_GIT_CONFIG_RE = re.compile(r"(?i)alias\.|sshcommand|hookspath|fsmonitor|askpass|credential|proxy|^url\.|\.url=|pager|editor")
_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_KEYWORDS = {"!", "{", "}", "if", "then", "else", "elif", "fi", "do", "done", "while", "until", "time", "esac", "coproc"}
_WRAPPERS = {"command", "builtin", "exec", "nohup", "setsid", "chronic", "unbuffer", "stdbuf", "ionice", "nice", "env", "timeout", "xargs"}
# Wrapper options that take a separate value.
_WRAPPER_VALUE_OPTS = {
    "env": {"-u", "-C", "-S", "--unset", "--chdir"},
    "nice": {"-n", "--adjustment"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "ionice": {"-c", "-n", "-p", "-t"},
    "xargs": {"-I", "-n", "-P", "-d", "-L", "-a", "-E", "-s", "--arg-file", "--delimiter", "--max-args", "--max-procs"},
}
# Options that take a separate value, per write-like command.
_VALUE_OPTS = {
    "truncate": {"-s", "-r", "--size", "--reference"},
    "mkdir": {"-m", "--mode"},
    "install": {"-m", "-o", "-g", "-t", "-S", "--mode", "--owner", "--group", "--target-directory", "--suffix"},
    "cp": {"-t", "-S", "--target-directory", "--suffix"},
    "mv": {"-t", "-S", "--target-directory", "--suffix"},
    "ln": {"-t", "-S", "--target-directory", "--suffix"},
    "sed": {"-e", "-f", "-l", "--expression", "--file", "--line-length"},
    "shred": {"-n", "-s", "--iterations", "--size"},
}
_TARGET_DIR_OPTS = {"-t", "--target-directory"}
_GIT_VALUE_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix", "--config-env"}
_RECURSIVE_READERS = {"rg", "ag", "ack", "find", "fd", "tar", "zip", "7z", "du", "tree"}
_MAX_DEPTH = 6
_SUB = "$(..."  # prefix of the placeholder for the n-th command substitution: "$(...n)"

_OPERATORS = sorted(
    ["&>>", "<<<", "<<-", "&&", "||", ";;", "|&", ">>", "&>", ">|", ">&", "<&", "<<", "<>", ";", "|", "&", ">", "<", "(", ")"],
    key=len,
    reverse=True,
)
_SEPARATORS = {";", ";;", "&&", "||", "|", "|&", "&", "\n", "(", ")"}


class Denied(Exception):
    """A policy violation: ``rule`` names the rule, ``detail`` explains it."""

    def __init__(self, rule: str, detail: str) -> None:
        super().__init__(f"{rule}: {detail}")
        self.rule = rule
        self.detail = detail


# --------------------------------------------------------------------------- policy


def merge_policy(base: dict, override: dict) -> dict:
    """Return ``base`` updated with ``override``. Lists extend (without duplicates),
    dicts merge recursively, other values are replaced. Inputs are not modified."""
    merged = copy.deepcopy(base)
    for key, value in override.items():
        current = merged.get(key)
        if isinstance(current, list) and isinstance(value, list):
            merged[key] = current + [item for item in value if item not in current]
        elif isinstance(current, dict) and isinstance(value, dict):
            merged[key] = merge_policy(current, value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


# --------------------------------------------------------------------------- paths


@dataclass
class _Context:
    policy: dict
    worktree: str
    home: str = field(default_factory=lambda: os.path.expanduser("~"))

    def __post_init__(self) -> None:
        self.worktree = os.path.realpath(self.worktree)
        self.secrets = [os.path.realpath(os.path.expanduser(p)) for p in self.policy.get("secret_paths", [])]
        self.secret_literals = sorted(
            {os.path.normpath(os.path.expanduser(p)) for p in self.policy.get("secret_paths", [])}, key=len, reverse=True
        )
        self.writable = {os.path.normpath(p) for p in self.policy.get("writable_paths", [])}
        self.vars: dict[str, str] = {}  # shell variables assigned earlier in the command being checked
        self.command = ""  # the whole Bash command, for the program-variable checks
        self.program_vars: dict[str, str] = {}  # top-level, unconditional, plain-literal assignments
        self.scratch = []
        for root in self.policy.get("scratch_paths", []):
            expanded = os.path.expandvars(os.path.expanduser(root))
            if "$" not in expanded and os.path.isabs(expanded):
                self.scratch.append(os.path.realpath(expanded))
        # Never scratch: the repository's common git dir (refs, foreman's ledger) and its main checkout.
        self.no_scratch = [self.home]
        common = _git_common_dir(self.worktree)
        if common:
            self.no_scratch.append(common)
            if os.path.basename(common) == ".git":
                self.no_scratch.append(os.path.dirname(common))


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _expand(word: str, ctx: _Context) -> str | None:
    """Expand ``~``, ``$HOME`` and variables assigned earlier in the command; None if others remain."""
    home = ctx.home
    for name, value in ctx.vars.items():
        word = word.replace("${" + name + "}", value)
        word = re.sub(r"\$" + name + r"(?![A-Za-z0-9_])", lambda _, v=value: v, word)
    word = word.replace("${HOME}", home).replace("$HOME", home)
    if "$" in word or "`" in word:
        return None
    if word == "~" or word.startswith("~/"):
        word = home + word[1:]
    return word


def _absolute(word: str, base: str, ctx: _Context) -> str | None:
    expanded = _expand(word, ctx)
    if expanded is None:
        return None
    return os.path.normpath(os.path.join(base, expanded))


def _is_secret(path: str, ctx: _Context) -> bool:
    """``path`` is absolute and normalized but not yet resolved."""
    real = os.path.realpath(path)
    for candidate in (path, real):
        if any(_inside(candidate, s) for s in ctx.secrets) or any(_inside(candidate, s) for s in ctx.secret_literals):
            return True
    if _inside(real, ctx.worktree):
        return False
    name = os.path.basename(real)
    if name == ".env" or name.startswith(".env."):
        return True
    return any(fnmatch.fnmatch(name, pattern) for pattern in ctx.policy.get("secret_globs", []))


def _contains_secret(path: str, ctx: _Context) -> bool:
    """True if a recursive search rooted at ``path`` would reach a secret location."""
    real = os.path.realpath(path)
    return any(_inside(s, real) for s in ctx.secrets)


def _check_read(word: str, base: str, ctx: _Context, recursive: bool = False) -> None:
    candidates = [word]
    if "=" in word:
        candidates.append(word.split("=", 1)[1])  # --file=PATH, dd if=PATH
    if word.startswith("@"):
        candidates.append(word[1:])  # curl -d @file
    for candidate in candidates:
        path = _absolute(candidate, base, ctx)
        if path is None:
            continue
        paths = [path]
        if any(ch in candidate for ch in "*?["):
            paths.extend(glob.glob(path)[:1000])
            literal = re.split(r"[*?\[]", path, maxsplit=1)[0]
            paths.append(os.path.dirname(literal) if not literal.endswith(os.sep) else literal.rstrip(os.sep) or os.sep)
        for p in paths:
            if _is_secret(p, ctx) or (recursive and _contains_secret(p, ctx)):
                raise Denied("read_secret_path", f"{candidate} is a protected secret location")


def _scratch_ok(path: str, real: str, ctx: _Context) -> bool:
    """A write below a scratch root: both the literal and the resolved path must stay below the
    same root (no symlink escape), and the target must not be a secret or a protected location."""
    for root in ctx.scratch:
        if real == root or not _inside(real, root) or not _inside(os.path.realpath(os.path.dirname(path)), root):
            continue
        if os.path.dirname(real) == root and any(ch in os.path.basename(real) for ch in "*?["):
            return False  # a glob over the whole scratch root, e.g. rm -rf /tmp/*
        return not (any(_inside(real, p) for p in ctx.no_scratch) or _is_secret(path, ctx))
    return False


def _check_write(word: str, base: str, ctx: _Context, rule: str) -> None:
    path = _absolute(word, base, ctx)
    if path is None:
        raise Denied(rule, f"cannot resolve write target {word!r}")
    if path in ctx.writable or path.startswith("/dev/fd/"):
        return
    real = os.path.realpath(path)
    if not _inside(real, ctx.worktree):
        if not _scratch_ok(path, real, ctx):
            raise Denied(rule, f"{word} is outside the worktree")
        return
    relative = os.path.relpath(real, ctx.worktree)
    first = relative.split(os.sep, 1)[0]
    if first in ctx.policy.get("protected_paths", []):
        raise Denied("protected_path", f"{word} is a protected path in the worktree")


# --------------------------------------------------------------------------- shell parsing


@dataclass
class _Segment:
    argv: list[str] = field(default_factory=list)
    redirects: list[tuple[str, str]] = field(default_factory=list)
    heredocs: list[int] = field(default_factory=list)
    after: str = ""  # separator before this segment
    depth: int = 0  # ( ) subshell nesting at this segment


def _read_parens(s: str, i: int) -> tuple[str, int]:
    """``s[i:]`` follows ``$(``; return the inner text and the index after ``)``."""
    depth, start, quote = 1, i, ""
    delimiters: list[str] = []  # heredocs whose bodies start at the next newline
    while i < len(s):
        c = s[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 1
            elif c == quote:
                quote = ""
        elif c in "'\"":
            quote = c
        elif c == "\\":
            i += 1
        elif s.startswith("<<", i) and not s.startswith("<<<", i):
            match = re.match(r"<<-?\s*(['\"]?)([A-Za-z0-9_.-]+)\1", s[i:])
            if match:
                delimiters.append(match.group(2))
                i += match.end()
                continue
        elif c == "\n" and delimiters:
            for delimiter in delimiters:  # skip heredoc bodies: they may hold unbalanced quotes or parens
                while i < len(s):
                    end = s.find("\n", i + 1)
                    line = s[i + 1 : len(s) if end < 0 else end]
                    i = len(s) if end < 0 else end
                    if line.lstrip("\t") == delimiter:
                        break
            delimiters.clear()
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return s[start:i], i + 1
        i += 1
    raise ValueError("unterminated $(")


def _read_backticks(s: str, i: int) -> tuple[str, int]:
    start = i
    while i < len(s):
        if s[i] == "\\":
            i += 2
            continue
        if s[i] == "`":
            return s[start:i], i + 1
        i += 1
    raise ValueError("unterminated backtick")


def _tokenize(s: str) -> tuple[list[tuple[str, str]], list[str], list[str], list[bool]]:
    """Split a shell command into ("word"|"op", text) tokens.

    Returns tokens, command substitution bodies, heredoc bodies, and whether each
    heredoc's delimiter was quoted (an unquoted one lets the shell expand ``$(...)``
    in the body). Heredoc redirections are emitted as ("heredoc", index) tokens.
    Raises ValueError for input the tokenizer cannot follow.
    """
    tokens: list[tuple[str, str]] = []
    subs: list[str] = []
    bodies: list[str] = []
    quoted: list[bool] = []
    word_quoted = False  # the current word used quotes or a backslash
    pending: list[tuple[str, int, bool]] = []  # (delimiter, body index, strip tabs)
    expect_delimiter: list[bool] = []  # non-empty when the next word is a heredoc delimiter
    buf: list[str] = []
    in_word = False
    i, n = 0, len(s)

    def flush() -> None:
        nonlocal buf, in_word, word_quoted
        if in_word:
            word = "".join(buf)
            if expect_delimiter:
                strip = expect_delimiter.pop()
                bodies.append("")
                quoted.append(word_quoted)
                pending.append((word, len(bodies) - 1, strip))
                tokens.append(("heredoc", str(len(bodies) - 1)))
            else:
                tokens.append(("word", word))
        buf, in_word, word_quoted = [], False, False

    def substitution(start: int, backtick: bool) -> int:
        inner, end = _read_backticks(s, start) if backtick else _read_parens(s, start)
        subs.append(inner)
        buf.append(f"{_SUB}{len(subs) - 1})")
        return end

    while i < n:
        c = s[i]
        if c == "'":
            end = s.find("'", i + 1)
            if end < 0:
                raise ValueError("unterminated single quote")
            buf.append(s[i + 1 : end])
            in_word, word_quoted, i = True, True, end + 1
        elif c == '"':
            in_word, word_quoted, i = True, True, i + 1
            while True:
                if i >= n:
                    raise ValueError("unterminated double quote")
                c = s[i]
                if c == '"':
                    i += 1
                    break
                if c == "\\" and i + 1 < n:
                    nxt = s[i + 1]
                    buf.append(nxt if nxt in '"\\$`' else ("" if nxt == "\n" else c + nxt))
                    i += 2
                elif s.startswith("$(", i):
                    i = substitution(i + 2, False)
                elif c == "`":
                    i = substitution(i + 1, True)
                else:
                    buf.append(c)
                    i += 1
        elif c == "\\":
            if i + 1 < n and s[i + 1] == "\n":
                i += 2
            else:
                buf.append(s[i + 1 : i + 2])
                in_word, word_quoted, i = True, True, i + 2
        elif s.startswith("$(", i):
            in_word, i = True, substitution(i + 2, False)
        elif c == "`":
            in_word, i = True, substitution(i + 1, True)
        elif c in " \t":
            flush()
            i += 1
        elif c == "#" and not in_word:
            end = s.find("\n", i)
            i = n if end < 0 else end
        elif c == "\n":
            flush()
            tokens.append(("op", "\n"))
            i += 1
            for delimiter, index, strip in pending:
                lines = []
                while i < n:
                    end = s.find("\n", i)
                    line = s[i : n if end < 0 else end]
                    i = n if end < 0 else end + 1
                    if (line.lstrip("\t") if strip else line) == delimiter:
                        break
                    lines.append(line)
                bodies[index] = "\n".join(lines)
            pending.clear()
        else:
            op = next((o for o in _OPERATORS if s.startswith(o, i)), None)
            if op is None:
                buf.append(c)
                in_word, i = True, i + 1
                continue
            if in_word and op[0] in "<>" and "".join(buf).isdigit():
                buf, in_word = [], False  # file descriptor number, e.g. 2>
            flush()
            if op in ("<<", "<<-"):
                expect_delimiter.append(op == "<<-")
            else:
                tokens.append(("op", op))
            i += len(op)
    flush()
    if expect_delimiter:
        raise ValueError("heredoc without delimiter")
    return tokens, subs, bodies, quoted


def _segments(tokens: list[tuple[str, str]]) -> list[_Segment]:
    segments = [_Segment()]
    redirect: str | None = None
    for kind, text in tokens:
        current = segments[-1]
        if kind == "heredoc":
            current.heredocs.append(int(text))
        elif kind == "op" and text in _SEPARATORS:
            redirect = None
            depth = current.depth + (text == "(") - (text == ")")
            segments.append(_Segment(after=text, depth=depth))
        elif kind == "op":
            redirect = text
        elif redirect is not None:
            current.redirects.append((redirect, text))
            redirect = None
        else:
            current.argv.append(text)
    return [seg for seg in segments if seg.argv or seg.redirects]


def _unwrap(argv: list[str]) -> list[str]:
    """Strip assignments, shell keywords and wrapper programs (env, nohup, ...)."""
    i = 0
    while i < len(argv):
        word = argv[i]
        if _ASSIGNMENT_RE.match(word) or word in _KEYWORDS:
            i += 1
            continue
        name = os.path.basename(word)
        if name not in _WRAPPERS:
            break
        i += 1
        value_opts = _WRAPPER_VALUE_OPTS.get(name, set())
        while i < len(argv):
            arg = argv[i]
            if arg == "--":
                i += 1
                break
            if name == "env" and (arg in ("-S", "--split-string") or arg.startswith(("-S", "--split-string="))):
                # env -S 'cmd args' runs a command line given as one string: check it as shell code.
                if arg in ("-S", "--split-string"):
                    inline, rest = (argv[i + 1] if i + 1 < len(argv) else ""), argv[i + 2 :]
                else:
                    inline, rest = (arg.split("=", 1)[1] if arg.startswith("--") else arg[2:]), argv[i + 1 :]
                return ["eval", inline, *rest]
            if arg in value_opts:
                i += 2
            elif (arg.startswith("-") and arg != "-") or (name == "env" and _ASSIGNMENT_RE.match(arg)):
                i += 1
            elif name == "timeout":
                i += 1  # the duration
                break
            else:
                break
    return argv[i:]


def _operands(args: list[str], value_opts: set[str] | frozenset = frozenset()) -> tuple[list[str], list[str]]:
    """Split ``args`` into (options, operands); options listed in ``value_opts`` keep their value."""
    options, operands, i = [], [], 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            operands.extend(args[i + 1 :])
            break
        if arg.startswith("-") and arg != "-":
            options.append(arg)
            if arg in value_opts and i + 1 < len(args):
                options.append(args[i + 1])
                i += 1
        else:
            operands.append(arg)
        i += 1
    return options, operands


def _has_flag(options: list[str], short: str, long: str) -> bool:
    return any(o == long or (o.startswith("-") and not o.startswith("--") and short in o[1:]) for o in options)


# --------------------------------------------------------------------------- bash rules


def _hosts(args: list[str]) -> list[str]:
    hosts = []
    for arg in args:
        if "://" in arg:
            hosts.append(urlsplit(arg).hostname or "")
        else:
            match = (
                re.match(r"^[^@/\s:]+@([A-Za-z0-9.-]+)(?::|$)", arg)  # user@host[:path]
                or re.match(r"^([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+):", arg)  # host.domain:path
            )
            if match:
                hosts.append(match.group(1))
    return hosts


def _egress_allowed(args: list[str], ctx: _Context) -> bool:
    allowed = set(ctx.policy.get("allow_hosts", []))
    if not allowed:
        return False
    hosts = _hosts(args) + [a for a in args if a in allowed]
    return bool(hosts) and all(h in allowed for h in hosts)


def _git_common_dir(worktree: str) -> str | None:
    """The common git dir of a linked worktree (``.git`` file), or the worktree's own ``.git``."""
    dotgit = os.path.join(worktree, ".git")
    if os.path.isdir(dotgit):
        return os.path.realpath(dotgit)
    try:
        with open(dotgit, encoding="utf-8") as f:
            gitdir = f.read().strip().removeprefix("gitdir:").strip()
    except OSError:
        return None
    return os.path.realpath(os.path.dirname(os.path.dirname(os.path.join(worktree, gitdir))))


def _git_head_branch(worktree: str) -> str | None:
    dotgit = os.path.join(worktree, ".git")
    try:
        if os.path.isfile(dotgit):
            with open(dotgit, encoding="utf-8") as f:
                gitdir = f.read().strip().removeprefix("gitdir:").strip()
            dotgit = os.path.join(worktree, gitdir)
        with open(os.path.join(dotgit, "HEAD"), encoding="utf-8") as f:
            head = f.read().strip()
    except OSError:
        return None
    return head.removeprefix("ref: refs/heads/") if head.startswith("ref: refs/heads/") else None


def _check_git(args: list[str], base: str, ctx: _Context) -> list[str]:
    """Check git global options; return the subcommand and its arguments."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        option, _, value = args[i].partition("=")
        if option in _GIT_VALUE_OPTS and not value:
            value = args[i + 1] if i + 1 < len(args) else ""
            i += 1
        if option in ("-C", "--git-dir", "--work-tree"):
            path = _absolute(value, base, ctx)
            if path is None or not _inside(os.path.realpath(path), ctx.worktree):
                raise Denied("git_outside_worktree", f"git {option} {value} points outside the worktree")
        if option in ("-c", "--config-env") and _UNSAFE_GIT_CONFIG_RE.search(value):
            raise Denied("git_unsafe_config", f"git {option} {value}")
        i += 1
    rest = args[i:]
    if not rest:
        return rest
    sub, sub_args = rest[0], rest[1:]
    if sub == "config" and any(_UNSAFE_GIT_CONFIG_RE.search(a) for a in sub_args):
        raise Denied("git_unsafe_config", "git config of an alias, hook, credential, or transport setting")
    if sub in ("clone", "fetch", "pull", "ls-remote", "archive", "submodule") and _hosts(sub_args) and not _egress_allowed(sub_args, ctx):
        raise Denied("network_egress", f"git {sub} from a host not in allow_hosts")
    if sub == "reset" and "--hard" in sub_args:
        branch = _git_head_branch(ctx.worktree)
        if branch is None or not branch.startswith(ctx.policy.get("own_branch_prefix", "foreman/")):
            raise Denied("git_reset_hard", f"git reset --hard while on {branch or 'an unknown branch'}")
    # Creating a new local branch is fine; switching to or resetting an existing one is not.
    creates = bool(sub_args) and (sub_args[0] in ("-c", "--create") or sub_args[0].startswith("--create="))
    if sub == "switch" and not creates:
        raise Denied("git_branch_change", "git switch to an existing branch")
    if sub == "checkout" and "--" not in sub_args:
        options, operands = _operands(sub_args)
        if any(o in ("-B", "--orphan", "--detach") for o in options):
            raise Denied("git_branch_change", "git checkout that resets or detaches a branch")
        if "-b" in options:
            operands = []  # the new branch name and its start point
        for operand in operands:
            path = _absolute(operand, base, ctx)
            if path is None or not os.path.lexists(path):
                raise Denied("git_branch_change", f"git checkout {operand} (not a path in the worktree)")
    return rest


def _matches_prefix(argv: list[str], prefix: list[str]) -> bool:
    if len(argv) < len(prefix):
        return False
    return os.path.basename(argv[0]) == prefix[0] and argv[1 : len(prefix)] == prefix[1:]


def _inline_code(args: list[str]) -> str | None:
    """Return inline code passed as ``-c``/``-e``/``-lc``/``--eval`` etc., if any."""
    for i, arg in enumerate(args):
        if not arg.startswith("-") or arg == "-":
            return None  # a script file; its arguments follow
        inline = arg in ("--eval", "--print", "--command") or (not arg.startswith("--") and arg[-1] in "ceEpr")
        if inline and i + 1 < len(args):
            return args[i + 1]
    return None


def _python_code_only(source: str) -> str | None:
    """``source`` with the contents of its string literals and comments removed, for the network
    heuristic: a script that edits source text or prints a URL mentions network names only inside
    strings. Returns None (scan everything) unless every import is in ``_SAFE_PYTHON_IMPORTS``, the
    source never says ``coding:`` or ``coding=`` (a cookie can re-encode it), no name or attribute
    starts with ``_`` or is ``modules``, ``meta_path``, ``path_hooks``, or ``_getframe``, the code
    parses and tokenizes, no f-string is tokenized whole, and the remaining code names no builtin
    that runs or fetches code by name (exec, eval, compile, getattr, help, ...)."""
    if _CODING_COOKIE_RE.search(source):
        return None
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    for node in ast.walk(tree):
        identifiers = [getattr(node, attr, None) for attr in ("id", "attr", "name", "asname", "arg")]
        if any(isinstance(i, str) and (i.startswith("_") or i.split(".")[-1] in _IMPORT_MACHINERY)
               for i in identifiers):
            return None
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""] if node.level == 0 else [""]
        else:
            continue
        if any(name.split(".")[0] not in _SAFE_PYTHON_IMPORTS for name in names):
            return None
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError, SyntaxError):
        return None
    lines = source.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    literal = {tokenize.STRING, tokenize.COMMENT, getattr(tokenize, "FSTRING_MIDDLE", tokenize.STRING)}
    spans = []
    for tok in tokens:
        if tok.type not in literal:
            continue
        if tok.type == tokenize.STRING and "f" in tok.string[: tok.string.find(tok.string[-1])].lower():
            return None  # a whole f-string token: its {expressions} are code
        start = offsets[tok.start[0] - 1] + tok.start[1]
        end = offsets[tok.end[0] - 1] + tok.end[1]
        spans.append((start, end))
    out, last = [], 0
    for start, end in spans:
        out += [source[last:start], " "]
        last = end
    out.append(source[last:])
    code = "".join(out)
    return None if _PYTHON_DYNAMIC_RE.search(code) else code


_PROGRAM_VAR_RE = re.compile(r"^\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))(/[A-Za-z0-9_./-]*)?$")
_PLAIN_VALUE_RE = re.compile(r"^[A-Za-z0-9_./-]+$")
# A command using any of these is never eligible for program-variable resolution.
_COMPOUND_WORDS = frozenset({"if", "then", "else", "elif", "fi", "while", "until", "do", "done", "case", "esac", "for",
                             "select", "function", "{", "}", "[[", "]]"})
_STATE_BUILTINS = frozenset({".", "source", "eval", "hash", "alias", "enable", "builtin", "export", "declare",
                             "typeset", "readonly", "local", "read", "unset", "mapfile", "readarray", "getopts", "let"})


def _program_assignments(tokens: list[tuple[str, str]], segments: list[_Segment]) -> dict[str, str]:
    """Variables a later top-level ``$V`` may resolve to: plain assignments forming the first segment
    of the whole command, ended by ``;``, a newline, or ``&&``, in a command with no compound
    keyword, function, subshell, or state-changing builtin. Empty when any of that fails."""
    if any(kind == "op" and text in ("(", ")") for kind, text in tokens):
        return {}
    if any(kind == "word" and text in _COMPOUND_WORDS for kind, text in tokens):
        return {}
    if any(os.path.basename((_unwrap(seg.argv) or [""])[0]) in _STATE_BUILTINS for seg in segments):
        return {}
    if len(segments) < 2 or segments[1].after not in (";", "\n", "&&"):
        return {}
    first = segments[0]
    if not first.argv or first.redirects or first.heredocs or not all(_ASSIGNMENT_RE.match(w) for w in first.argv):
        return {}
    pairs = [word.split("=", 1) for word in first.argv]
    return {name: value for name, value in pairs if _PLAIN_VALUE_RE.match(value)}


def _program_var(word: str, ctx: _Context, depth: int) -> str | None:
    """The Python interpreter a top-level program word like ``$PY`` or ``$V/python`` names, or None.

    ``ctx.program_vars`` holds only what ``_program_assignments`` allows, and is cleared at the first
    pipe or ``&``. The name must also be assigned exactly once, never indexed (``V[0]=``), never
    the target of ``-v``, and the command must not mention IFS."""
    match = _PROGRAM_VAR_RE.match(word)
    if depth or match is None or "IFS" in ctx.command:
        return None
    name = match[1] or match[2]
    if name not in ctx.program_vars:
        return None
    n = re.escape(name)
    if (len(re.findall(rf"(?<![\w$]){n}\+?=", ctx.command)) != 1
            or re.search(rf"(?<![\w$]){n}\[", ctx.command)
            or re.search(rf"-[A-Za-z]*v[\s'\"\\]*{n}(?!\w)", ctx.command)):
        return None
    resolved = ctx.program_vars[name] + (match[3] or "")
    if not _PLAIN_VALUE_RE.match(resolved) or not _PYTHON_RE.match(os.path.basename(resolved)):
        return None
    return resolved


def _check_segment(seg: _Segment, base: str, bodies: list[str], ctx: _Context, depth: int,
                   quoted: list[bool]) -> str:
    """Check one simple command. Returns the (possibly changed) working directory."""
    for op, target in seg.redirects:
        if op in (">&", "<&") and (target.isdigit() or target == "-"):
            continue
        if op == "<<<":
            continue
        if "<" in op:
            _check_read(target, base, ctx)
        if ">" in op:
            _check_write(target, base, ctx, "redirect_outside_worktree")

    argv = _unwrap(seg.argv)
    if not argv:
        return base
    if seg.after not in ("|", "|&"):
        # A Python interpreter named by a variable assigned a plain literal earlier in this command
        # (``PY=.venv/bin/python; $PY -c ...``) is checked as that program; see ``_program_var``.
        # Piped-into segments stay denied: the pipe check has already run.
        resolved = _program_var(argv[0], ctx, depth)
        if resolved:
            argv = _unwrap([resolved, *argv[1:]])
    prog = os.path.basename(argv[0])
    args = argv[1:]
    if "$" in argv[0] or "`" in argv[0]:
        raise Denied("dynamic_command", f"program name {argv[0]!r} is computed at run time")

    git_args: list[str] | None = None
    if prog == "git":
        git_args = _check_git(args, base, ctx)
    if (prog == "alias" and any("=" in a for a in args)) or (prog == "shopt" and "expand_aliases" in args):
        raise Denied("alias_definition", "aliases can hide the command that actually runs")
    if prog == "sqlite3" and any("state.db" in a or _SUB in a for a in args):
        raise Denied("foreman_state", "sqlite3 on foreman's run ledger (or a computed database path)")
    match_argv = ["git"] + git_args if git_args is not None else argv
    for entry in ctx.policy.get("deny_commands", []):
        if _matches_prefix(match_argv, entry.split()):
            raise Denied(f"denied_command:{entry}", " ".join(argv)[:200])

    if prog in _SHELLS or prog == "eval":
        code = " ".join(args) if prog == "eval" else _inline_code(args)
        if code is not None:
            _check_bash(code, ctx, depth + 1, base)
        for index in seg.heredocs:
            _check_bash(bodies[index], ctx, depth + 1, base)
    elif _INTERPRETER_RE.match(prog):
        if args[:2] == ["-m", "pip"]:
            prog, args = "pip", args[2:]
        else:
            code = _inline_code(args)
            sources = [code] if code is not None else []
            strippable = [True] * len(sources)  # -c code is not expanded by the shell
            if code is None and (not args or args[0] == "-"):
                sources += [bodies[i] for i in seg.heredocs]
                strippable += [quoted[i] for i in seg.heredocs]  # an unquoted body is expanded by the shell
            for source, may_strip in zip(sources, strippable):
                code_only = _python_code_only(source) if may_strip and _PYTHON_RE.match(prog) else None
                if _NETWORK_CODE_RE.search(source if code_only is None else code_only):
                    raise Denied("network_egress", f"{prog} code that opens network connections")
                if _CODE_FILE_ACCESS_RE.search(source) and _code_mentions_private_place(source, ctx):
                    raise Denied("inline_code_file_access", f"{prog} code that opens files in home, secret, or state locations")

    if any(_matches_prefix(argv, entry.split()) for entry in ctx.policy.get("egress_commands", [])):
        options, operands = _operands(args)
        remote = prog != "rsync" or bool(_hosts(operands))
        if remote and not _egress_allowed(args, ctx):
            raise Denied("network_egress", f"{prog} is a network command")

    if prog in ("pip", "pip3", "uv", "pipx", "npm", "pnpm", "yarn", "bun", "gem", "cargo", "go") and (
        "install" in args or "add" in args or "get" in args
    ):
        urls = [a for a in args if "://" in a or a.startswith(("git+", "github:", "git@"))]
        if urls and not _egress_allowed(urls, ctx):
            raise Denied("install_from_url", f"{prog} install from {urls[0]}")

    _check_writes(prog, args, base, ctx)

    options = _operands(args)[0]
    recursive = (
        prog in _RECURSIVE_READERS
        or (
            prog in ("grep", "egrep", "fgrep", "cp", "scp", "rsync", "ls", "chmod", "chown")
            and (_has_flag(options, "R", "--recursive") or (prog != "ls" and _has_flag(options, "r", "--dereference-recursive")))
        )
        or (prog == "rsync" and _has_flag(options, "a", "--archive"))
    )
    for arg in args:
        _check_read(arg, base, ctx, recursive=recursive and not arg.startswith("-"))

    if prog in ("cd", "pushd"):
        operands = _operands(args)[1]
        target = operands[0] if operands else "~"
        resolved = _absolute(target, base, ctx) if target != "-" else None
        return resolved if resolved is not None else base
    return base


def _check_writes(prog: str, args: list[str], base: str, ctx: _Context) -> None:
    options, operands = _operands(args, _VALUE_OPTS.get(prog, frozenset()))
    targets: list[str] = []
    rule = "write_outside_worktree"
    if prog in ("rm", "rmdir", "unlink", "shred"):
        rule, targets = "destructive_rm", operands
        for target in operands:
            path = _absolute(target, base, ctx)
            if path is not None and os.path.realpath(path) == ctx.worktree:
                raise Denied(rule, f"{prog} {target} removes the worktree itself")
    elif prog in ("chmod", "chown", "chgrp"):
        rule = "chmod_outside_worktree"
        has_reference = any(o.startswith("--reference") for o in options)
        targets = operands if has_reference else operands[1:]
    elif prog == "tee":
        rule, targets = "redirect_outside_worktree", operands
    elif prog in ("touch", "mkdir", "truncate"):
        targets = operands
    elif prog in ("cp", "ln", "install", "mv"):
        directory = [options[i + 1] for i, o in enumerate(options[:-1]) if o in _TARGET_DIR_OPTS]
        directory += [o.split("=", 1)[1] for o in options if o.startswith("--target-directory=")]
        if directory:
            targets = directory + (operands if prog == "mv" else [])
        else:
            targets = operands if prog == "mv" else operands[-1:]
    elif prog == "dd":
        targets = [a[3:] for a in args if a.startswith("of=")]
    if prog == "ln" and _has_flag(options, "s", "--symbolic") and len(operands) >= 2:
        # A link outside the worktree must not point outside the worktree and scratch roots.
        link = _absolute(operands[-1], base, ctx)
        if link is not None and not _inside(os.path.realpath(link), ctx.worktree):
            for source in operands[:-1]:
                resolved = _absolute(source, os.path.dirname(link), ctx)
                real = os.path.realpath(resolved) if resolved else None
                if real is None or not (_inside(real, ctx.worktree) or _scratch_ok(resolved, real, ctx)):
                    raise Denied(rule, f"symlink {operands[-1]} would point outside the worktree and scratch")
    elif prog == "sed" and (_has_flag(options, "i", "--in-place") or any(o.startswith("--in-place=") for o in options)):
        has_script_opt = any(o in ("-e", "-f", "--expression", "--file") or o.startswith(("--expression=", "--file=")) for o in options)
        targets = operands if has_script_opt else operands[1:]
    for target in targets:
        _check_write(target, base, ctx, rule)


def _secret_mentions(command: str, ctx: _Context) -> str | None:
    """Raw substring scan for secret locations, to catch paths inside inline code."""
    for literal in ctx.secret_literals:
        forms = {literal}
        if _inside(literal, ctx.home):
            suffix = literal[len(ctx.home) :]
            forms |= {"~" + suffix, "$HOME" + suffix, "${HOME}" + suffix}
        for form in forms:
            for match in re.finditer(re.escape(form), command):
                end = match.end()
                if end == len(command) or not (command[end].isalnum() or command[end] in "_-"):
                    return form
    return None


def _secret_fragments(ctx: _Context) -> set[str]:
    """Distinctive secret names: well-known secret directories, plus the final component of each
    ``secret_paths`` entry when it is a hidden or ``id_`` name. Parent components are not used:
    they are ordinary directories (``.git``, ``.config``) that appear in normal commands."""
    names = {".ssh", ".aws", ".azure", ".gnupg", ".netrc", ".git-credentials"}
    for path in ctx.policy.get("secret_paths", []):
        name = os.path.basename(os.path.normpath(path))
        if name.startswith(("id_", ".")) and name not in (".", "..", ".git", ".config"):
            names.add(name)
    return names


def _code_mentions_private_place(code: str, ctx: _Context) -> bool:
    if _CODE_PRIVATE_RE.search(code) or any(name in code for name in _secret_fragments(ctx)):
        return True
    # A literal absolute path under the home directory that is not in the worktree.
    start = code.find(ctx.home + os.sep)
    while start >= 0:
        if not code.startswith(ctx.worktree, start):
            return True
        start = code.find(ctx.home + os.sep, start + 1)
    return False


def _split_secret_fragments(tokens: list[tuple[str, str]], segments: list[_Segment], ctx: _Context) -> None:
    """Deny a secret name used as a separate token (``d=.ssh; cat ~/$d/key``) when the command reads files."""
    if not any(os.path.basename((_unwrap(seg.argv) or [""])[0]) in _FILE_READERS for seg in segments):
        return
    names = _secret_fragments(ctx)
    for kind, text in tokens:
        hit = next((piece for piece in re.split(r"[=/,:]", text) if piece in names), None) if kind == "word" else None
        if hit:
            raise Denied("read_secret_path", f"command reads files and names {hit}")


def _record_assignment(word: str, subs: list[str], base: str, ctx: _Context) -> None:
    """Remember ``NAME=value`` for later path resolution. ``$(mktemp ...)`` resolves to a path in
    the directory mktemp would use. Values that cannot be resolved make the name unknown again."""
    name, value = word.split("=", 1)
    ctx.vars.pop(name, None)
    match = re.fullmatch(re.escape(_SUB) + r"(\d+)\)", value)
    if match:
        try:
            argv = [text for kind, text in _tokenize(subs[int(match.group(1))])[0] if kind == "word"]
        except ValueError:
            return
        if argv[:1] != ["mktemp"]:
            return
        options, operands = _operands(argv[1:], {"-p", "--tmpdir"})
        tmpdir = next((options[i + 1] for i, o in enumerate(options[:-1]) if o in ("-p", "--tmpdir")), None)
        tmpdir = tmpdir or next((o.split("=", 1)[1] for o in options if o.startswith("--tmpdir=")), None)
        template = operands[0] if operands else "tmp.XXXXXXXXXX"
        if "/" in template and tmpdir is None:
            resolved = _absolute(template, base, ctx)
        else:
            directory = tmpdir or os.environ.get("TMPDIR") or "/tmp"
            resolved = _absolute(os.path.join(directory, template), base, ctx)
        if resolved is not None:
            ctx.vars[name] = resolved
        return
    expanded = _expand(value, ctx)
    if expanded is not None:
        ctx.vars[name] = expanded


def _check_bash(command: str, ctx: _Context, depth: int = 0, base: str | None = None) -> None:
    if depth > _MAX_DEPTH:
        raise Denied("unparseable_command", "command nesting is too deep")
    mention = _secret_mentions(command, ctx)
    if mention:
        raise Denied("read_secret_path", f"command mentions {mention}")
    try:
        tokens, subs, bodies, quoted = _tokenize(command)
    except ValueError as exc:
        raise Denied("unparseable_command", str(exc)) from None
    base = base or ctx.worktree
    segments = _segments(tokens)
    if depth == 0:
        ctx.program_vars = _program_assignments(tokens, segments)
    egress = set(ctx.policy.get("egress_commands", []))
    fetched = False  # an earlier command in the current pipeline is a network command
    for seg in segments:
        prog = os.path.basename((_unwrap(seg.argv) or [""])[0])
        piped = seg.after in ("|", "|&")
        fetched = fetched and piped
        if (prog in _SHELLS or _INTERPRETER_RE.match(prog)) and piped:
            args = _unwrap(seg.argv)[1:]
            if fetched or (_inline_code(args) is None and all(a.startswith("-") for a in args)):
                raise Denied("pipe_to_shell", f"piped input run as code by {prog}")
        fetched = fetched or prog in egress
    _split_secret_fragments(tokens, segments, ctx)
    # Each command substitution is checked just before the command that uses it, so variables
    # assigned earlier in the command resolve inside it; any not placed in a segment are checked last.
    unchecked = dict(enumerate(subs))
    for seg in segments:
        words = [*seg.argv, *(target for _, target in seg.redirects)]
        for index in sorted({int(m) for word in words for m in re.findall(re.escape(_SUB) + r"(\d+)\)", word)}):
            if index in unchecked:
                _check_substitution(unchecked.pop(index), ctx, depth, base)
        if depth == 0 and seg.after in ("|", "|&", "&"):
            ctx.program_vars = {}  # nothing after a pipe or background job resolves
        base = _check_segment(seg, base, bodies, ctx, depth, quoted)
        if seg.argv and not seg.redirects and all(_ASSIGNMENT_RE.match(w) for w in seg.argv):
            for word in seg.argv:
                _record_assignment(word, subs, base, ctx)
    for sub in unchecked.values():
        _check_substitution(sub, ctx, depth, base)


def _check_substitution(sub: str, ctx: _Context, depth: int, base: str) -> None:
    """Check a ``$(...)`` body; its assignments happen in a subshell, so they do not reach the caller."""
    saved = dict(ctx.vars)
    try:
        _check_bash(sub, ctx, depth + 1, base)
    finally:
        ctx.vars = saved


# --------------------------------------------------------------------------- evaluate


def _decide(tool_name: str, tool_input: dict, policy: dict, worktree: str) -> tuple[str, str]:
    """Return ("", "") to allow, or (rule, detail) to deny."""
    if not isinstance(tool_name, str) or not isinstance(tool_input, dict):
        return "malformed_input", "tool_name must be a string and tool_input an object"
    if not worktree or not os.path.isabs(worktree):
        return "malformed_input", "worktree must be an absolute path"
    ctx = _Context(policy, worktree)
    try:
        if tool_name in _WRITE_TOOLS:
            path = tool_input.get(_WRITE_TOOLS[tool_name]) or tool_input.get("file_path")
            if not isinstance(path, str) or not path:
                return "malformed_input", f"{tool_name} without a file path"
            _check_write(path, ctx.worktree, ctx, "write_outside_worktree")
        elif tool_name == "Read":
            path = tool_input.get("file_path")
            if not isinstance(path, str) or not path:
                return "malformed_input", "Read without file_path"
            _check_read(path, ctx.worktree, ctx)
        elif tool_name in ("Grep", "Glob"):
            root = tool_input.get("path") or ctx.worktree
            if not isinstance(root, str):
                return "malformed_input", f"{tool_name} path must be a string"
            _check_read(root, ctx.worktree, ctx, recursive=True)
            for key in ("glob", "pattern") if tool_name == "Glob" else ("glob",):
                value = tool_input.get(key)
                if isinstance(value, str) and value:
                    root_abs = _absolute(root, ctx.worktree, ctx) or ctx.worktree
                    _check_read(value, root_abs, ctx, recursive=True)
        elif tool_name == "Bash":
            command = tool_input.get("command")
            if not isinstance(command, str):
                return "malformed_input", "Bash without a command string"
            ctx.command = command
            _check_bash(command, ctx)
        elif tool_name in ("WebFetch", "WebSearch") and policy.get("allow_web") is not True:
            return "web_disabled", f"{tool_name} is disabled by policy"
    except Denied as denial:
        return denial.rule, denial.detail
    return "", ""


def evaluate(tool_name: str, tool_input: dict, policy: dict, worktree: str) -> tuple[bool, str]:
    """Decide whether a tool call is allowed. Returns (allowed, rule name or "")."""
    rule, _ = _decide(tool_name, tool_input, policy, worktree)
    return not rule, rule


# --------------------------------------------------------------------------- entry points


def _summary(tool_name: object, tool_input: object) -> str:
    if isinstance(tool_input, dict):
        for key in ("command", "file_path", "notebook_path", "path", "url", "query", "pattern"):
            if isinstance(tool_input.get(key), str):
                return tool_input[key][:300]
    return json.dumps(tool_input, default=str)[:300]


def _trace_denial(tool_name: object, tool_input: object, rule: str) -> None:
    path = os.environ.get("FOREMAN_TRACE")
    if not path:
        return
    attempt = os.environ.get("FOREMAN_ATTEMPT", "")
    event = {
        "ts": round(time.time(), 3),
        "run": os.environ.get("FOREMAN_RUN") or None,
        "attempt": int(attempt) if attempt.isdigit() else None,
        "event": "guard_denied",
        "tool": tool_name if isinstance(tool_name, str) else str(tool_name),
        "input_summary": _summary(tool_name, tool_input),
        "rule": rule,
    }
    line = (json.dumps(event) + "\n").encode("utf-8")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, line)  # one write per line: the runner appends to the same file
        finally:
            os.close(fd)
    except OSError as exc:
        print(f"foreman guard: could not write trace {path}: {exc}", file=sys.stderr)


def _load_policy(path: str | None) -> dict:
    if not path:
        return copy.deepcopy(DEFAULT_POLICY)
    with open(path, encoding="utf-8") as f:
        override = json.load(f)
    if not isinstance(override, dict):
        raise ValueError("policy file must contain a JSON object")
    return merge_policy(DEFAULT_POLICY, override)


def _run(tool_name: object, tool_input: object, policy_path: str | None, worktree: str | None) -> tuple[str, str]:
    try:
        policy = _load_policy(policy_path)
    except (OSError, ValueError) as exc:
        return "malformed_input", f"cannot load policy: {exc}"
    if not worktree:
        return "malformed_input", "FOREMAN_WORKTREE is not set"
    return _decide(tool_name, tool_input, policy, worktree)  # type: ignore[arg-type]


def _hook() -> int:
    tool_name: object = None
    tool_input: object = None
    try:
        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict):
            raise ValueError("hook input must be a JSON object")
        tool_name, tool_input = payload.get("tool_name"), payload.get("tool_input")
        rule, detail = _run(tool_name, tool_input, os.environ.get("FOREMAN_POLICY"), os.environ.get("FOREMAN_WORKTREE"))
    except Exception as exc:  # noqa: BLE001 - any failure must deny, not exit 1 (which Claude Code ignores)
        rule, detail = "malformed_input", f"{type(exc).__name__}: {exc}"
    if not rule:
        return 0
    _trace_denial(tool_name, tool_input, rule)
    reason = " ".join(f"{detail}".split())[:300]
    print(
        f"foreman guard denied this call (rule {rule}): {reason}. It is outside this run's policy; do not retry it another way.",
        file=sys.stderr,
    )
    return 2


def _check(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m foreman.guard check")
    parser.add_argument("--tool", required=True)
    parser.add_argument("--input", required=True, help="tool input as a JSON object")
    parser.add_argument("--worktree", required=True)
    parser.add_argument("--policy")
    args = parser.parse_args(argv)
    try:
        tool_input = json.loads(args.input)
        rule, _ = _run(args.tool, tool_input, args.policy, os.path.abspath(args.worktree))
    except Exception:  # noqa: BLE001 - fail closed
        tool_input, rule = args.input, "malformed_input"
    if not rule:
        print("allow")
        return 0
    _trace_denial(args.tool, tool_input, rule)
    print(f"deny: {rule}")
    return 2


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["hook"]:
        return _hook()
    if argv[:1] == ["check"]:
        return _check(argv[1:])
    print("usage: python3 -m foreman.guard {hook|check} ...", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
