"""Load task specs (``task.toml``) and runner configuration (``foreman.toml``)."""

from __future__ import annotations

import hashlib
import sys
import tomllib
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class ConfigError(Exception):
    """A task or configuration file is missing or invalid."""


@dataclass(frozen=True)
class Task:
    id: str
    repo: Path  # absolute path to the target git repository
    base: str
    goal: str
    check: str
    check_setup: str
    timeout_s: int
    policy: dict[str, Any]
    task_dir: Path  # directory of task.toml; exported to check_setup as FOREMAN_TASK_DIR

    def spec(self) -> dict[str, Any]:
        """The canonical, location-independent task content used for idempotency."""
        return {
            "id": self.id,
            "base": self.base,
            "goal": self.goal,
            "check": self.check,
            "check_setup": self.check_setup,
            "timeout_s": self.timeout_s,
            "policy": self.policy,
        }


def load_task(path: str | Path) -> Task:
    path = Path(path).resolve()
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read task {path}: {exc}") from exc
    return task_from_dict(data, path.parent)


def task_from_dict(data: dict[str, Any], task_dir: Path) -> Task:
    for key in ("id", "check"):
        if not data.get(key):
            raise ConfigError(f"task is missing required key '{key}'")
    goal = data.get("goal", "")
    if data.get("goal_file"):
        goal = (task_dir / data["goal_file"]).read_text()
    if not goal.strip():
        raise ConfigError("task needs 'goal' or 'goal_file'")
    return Task(
        id=str(data["id"]),
        repo=(task_dir / data.get("repo", ".")).resolve(),
        base=data.get("base", "HEAD"),
        goal=goal,
        check=data["check"],
        check_setup=data.get("check_setup", ""),
        timeout_s=int(data.get("timeout_s", 600)),
        policy=data.get("policy", {}),
        task_dir=task_dir,
    )


# Used when neither --config nor <repo>/foreman.toml exists. Claude Code model
# aliases keep the default valid as model versions change. Implementers get a fixed
# tool set and the guard hook (not --bare, which skips --settings hooks); the
# reviewer gets no tools because it only reads the diff it is given.
_CLAUDE_ENV = ["ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"]


def _claude(model: str, *tools: str, **env: str) -> dict[str, Any]:
    return {
        "cmd": ["claude", "-p", "{prompt}", "--model", model, "--output-format", "json",
                "--permission-mode", "acceptEdits", "--no-session-persistence",
                "--setting-sources", "project", "--strict-mcp-config", *tools,
                "--settings", "{guard_settings}"],
        "parse": "claude-json",
        "env_passthrough": _CLAUDE_ENV,
        **({"env": env} if env else {}),
    }


_IMPLEMENT_TOOLS = ("--allowedTools", "Bash,Edit,Write,Read,Glob,Grep")
# The planner (``foreman run --plan``) reads the repository but changes nothing.
DEFAULT_PLANNER = ("claude-opus-plan", _claude("opus", "--tools", "Read,Glob,Grep"))
DEFAULT_CONFIG: dict[str, Any] = {
    "autonomy": "propose",
    "feedback": "tail",
    "agents": {
        "claude-haiku": _claude("haiku", *_IMPLEMENT_TOOLS),
        "claude-sonnet": _claude("sonnet", *_IMPLEMENT_TOOLS),
        "claude-opus-review": _claude("opus", "--tools", "", CLAUDE_CODE_MAX_OUTPUT_TOKENS="6000"),
        DEFAULT_PLANNER[0]: DEFAULT_PLANNER[1],
    },
    "ladder": {"implement": ["claude-haiku", "claude-sonnet"], "review": "claude-opus-review",
               "plan": DEFAULT_PLANNER[0]},
}


# Variables the check (not the agent) inherits by default: toolchains and proxies a test
# command commonly needs. Configure with check_env_passthrough; evals use none.
DEFAULT_CHECK_ENV_PASSTHROUGH = ["VIRTUAL_ENV", "PYTHONPATH", "JAVA_HOME", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
                                 "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS"]


def set_sandbox_default(agent: dict[str, Any]) -> None:
    """Resolve before keying and saving new runs, never when restoring a saved config."""
    if sys.platform == "linux":
        agent.setdefault("sandbox", "bwrap")


def load_config(path: str | Path | None, repo: Path) -> dict[str, Any]:
    """Load ``path``, else ``<repo>/foreman.toml``, else the built-in default."""
    if path is None and (repo / "foreman.toml").exists():
        path = repo / "foreman.toml"
    if path is None:
        config = deepcopy(DEFAULT_CONFIG)
    else:
        try:
            config = tomllib.loads(Path(path).read_text())
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ConfigError(f"cannot read config {path}: {exc}") from exc
    validate_config(config)
    for agent in config["agents"].values():
        set_sandbox_default(agent)
    return config


def validate_config(config: dict[str, Any]) -> None:
    agents = config.get("agents", {})
    ladder = config.get("ladder", {})
    implement = ladder.get("implement", [])
    if not implement:
        raise ConfigError("config needs a non-empty [ladder] implement list")
    names = list(implement) + [ladder[role] for role in ("review", "plan") if ladder.get(role)]
    for name in names:
        agent = agents.get(name)
        if agent is None:
            raise ConfigError(f"ladder references unknown agent '{name}'")
        if not agent.get("cmd"):
            raise ConfigError(f"agent '{name}' needs a cmd list")
        if agent.get("parse", "none") not in ("none", "claude-json"):
            raise ConfigError(f"agent '{name}': parse must be 'none' or 'claude-json'")
        if agent.get("sandbox", "none") not in ("none", "bwrap"):
            raise ConfigError(f"agent '{name}': sandbox must be 'none' or 'bwrap'")
        if agent.get("sandbox_network", "shared") not in ("shared", "none"):
            raise ConfigError(f"agent '{name}': sandbox_network must be 'shared' or 'none'")
    if config.get("autonomy", "propose") not in ("propose", "apply"):
        raise ConfigError("autonomy must be 'propose' or 'apply'")
    passthrough = config.get("check_env_passthrough", [])
    if not isinstance(passthrough, list) or not all(isinstance(key, str) for key in passthrough):
        raise ConfigError("check_env_passthrough must be a list of variable names")
    if config.get("feedback", "tail") not in ("tail", "none"):
        raise ConfigError("feedback must be 'tail' or 'none'")
    max_steps = config.get("plan_max_steps", 8)
    if not isinstance(max_steps, int) or isinstance(max_steps, bool) or max_steps < 1:
        raise ConfigError("plan_max_steps must be a positive integer")


def is_guarded(agent: dict[str, Any]) -> bool:
    """``guarded`` defaults to true only when the cmd wires the guard settings."""
    return bool(agent.get("guarded", any("{guard_settings}" in arg for arg in agent["cmd"])))


def dir_hash(path: Path) -> str | None:
    """Content hash of every file under ``path`` (None if it does not exist)."""
    if not path.is_dir():
        return None
    digest = hashlib.sha256()
    for file in sorted(p for p in path.rglob("*") if p.is_file()):
        digest.update(str(file.relative_to(path)).encode() + b"\0" + file.read_bytes() + b"\0")
    return digest.hexdigest()
