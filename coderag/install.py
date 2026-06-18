"""One-command registration of CodeRAG's MCP server into coding agents.

``coderag install`` wires the ``coderag mcp`` server into an agent's config so the agent
gains CodeRAG's search tools with no hand-editing. Three targets are supported, each with
its own config format:

* **claude** — Claude Code: ``.mcp.json`` in the current repo (``mcpServers.coderag``).
* **hermes** — Nous Research's Hermes agent: ``~/.hermes/config.yaml``
  (``mcp_servers.coderag`` with ``tools.include``).
* **codex** — OpenAI Codex: ``~/.codex/config.toml`` (``[mcp_servers.coderag]``).

Design goals: a stable common-sense default (auto-detect the installed agents, sensible
defaults, idempotent, backups) plus an interactive wizard for customisation. Everything is
file-based and idempotent — re-running never duplicates an entry, and an existing file is
backed up to ``*.bak`` before it is rewritten. YAML support is optional (PyYAML); when it
is missing we fall back to printing the exact snippet to paste.
"""

from __future__ import annotations

import json
import shutil
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

try:  # PyYAML is optional — only needed for the Hermes target.
    import yaml
except ImportError:  # pragma: no cover - exercised via the manual-fallback path
    yaml = None

TARGETS = ("claude", "hermes", "codex")
DEFAULT_TOOLS = ["search_code", "search_files", "get_file", "index_status", "reindex"]


@dataclass
class InstallResult:
    """Outcome of installing one target."""

    target: str
    path: str
    action: (
        str  # created | updated | unchanged | appended | manual | would-write | error
    )
    detail: str = ""

    @property
    def changed(self) -> bool:
        return self.action in ("created", "updated", "appended")


@dataclass
class Plan:
    """A chosen install (one target), produced by the wizard or the CLI args."""

    target: str
    watched_dir: Optional[Path] = None
    scope: str = "project"
    tools: List[str] = field(default_factory=lambda: list(DEFAULT_TOOLS))


# --- shared helpers -------------------------------------------------------------------


def _server_invocation(watched_dir: Optional[Path]) -> Tuple[str, List[str]]:
    """How an agent should launch the server: ``coderag mcp`` if on PATH, else ``python -m``.

    Mirrors the README's launcher note (``README.md:210``). When ``watched_dir`` is given,
    a ``--watched-dir`` arg is appended so a globally-configured agent indexes the right
    tree regardless of where it was launched.
    """
    if shutil.which("coderag"):
        command, args = "coderag", ["mcp"]
    else:
        command, args = sys.executable, ["-m", "coderag.surfaces.cli", "mcp"]
    if watched_dir is not None:
        args = args + ["--watched-dir", str(Path(watched_dir).resolve())]
    return command, args


def _backup(path: Path) -> None:
    shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))


def detect_targets() -> List[str]:
    """Agents that appear to be installed on this machine, for the zero-arg default."""
    found: List[str] = []
    if shutil.which("claude") or (Path.cwd() / ".mcp.json").exists():
        found.append("claude")
    if (Path.home() / ".hermes").exists():
        found.append("hermes")
    if (Path.home() / ".codex").exists():
        found.append("codex")
    return found


# --- per-target writers ---------------------------------------------------------------


def _install_claude(watched_dir: Optional[Path], dry_run: bool) -> InstallResult:
    path = Path.cwd() / ".mcp.json"
    command, args = _server_invocation(watched_dir)
    server = {"command": command, "args": args}

    existed = path.exists()
    existing: Dict = {}
    if existed:
        try:
            existing = json.loads(path.read_text(encoding="utf-8")) or {}
        except json.JSONDecodeError as exc:
            return InstallResult("claude", str(path), "error", f"invalid JSON: {exc}")
    servers = dict(existing.get("mcpServers") or {})
    if servers.get("coderag") == server:
        return InstallResult("claude", str(path), "unchanged")

    servers["coderag"] = server
    desired = {**existing, "mcpServers": servers}
    rendered = json.dumps(desired, indent=2)
    if dry_run:
        return InstallResult("claude", str(path), "would-write", rendered)
    if existed:
        _backup(path)
    path.write_text(rendered + "\n", encoding="utf-8")
    return InstallResult("claude", str(path), "updated" if existed else "created")


def _install_hermes(
    watched_dir: Optional[Path], tools: List[str], dry_run: bool
) -> InstallResult:
    path = Path.home() / ".hermes" / "config.yaml"
    wd = watched_dir if watched_dir is not None else Path.cwd()
    command, args = _server_invocation(wd)
    server = {"command": command, "args": args, "tools": {"include": list(tools)}}

    if yaml is None:
        snippet = _yaml_snippet(server)
        return InstallResult(
            "hermes",
            str(path),
            "manual",
            "PyYAML not installed (pip install pyyaml). Add this under mcp_servers:\n"
            + snippet,
        )

    existed = path.exists()
    existing: Dict = {}
    if existed:
        existing = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    servers = dict(existing.get("mcp_servers") or {})
    if servers.get("coderag") == server:
        return InstallResult("hermes", str(path), "unchanged")

    servers["coderag"] = server
    existing["mcp_servers"] = servers
    rendered = yaml.safe_dump(existing, sort_keys=False, default_flow_style=False)
    if dry_run:
        return InstallResult("hermes", str(path), "would-write", rendered)
    path.parent.mkdir(parents=True, exist_ok=True)
    if existed:
        _backup(path)
    path.write_text(rendered, encoding="utf-8")
    return InstallResult("hermes", str(path), "updated" if existed else "created")


def _install_codex(watched_dir: Optional[Path], dry_run: bool) -> InstallResult:
    path = Path.home() / ".codex" / "config.toml"
    wd = watched_dir if watched_dir is not None else Path.cwd()
    command, args = _server_invocation(wd)
    desired = {"command": command, "args": args}
    snippet = _toml_snippet(command, args)

    existing: Dict = {}
    if path.exists():
        try:
            existing = tomllib.loads(path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            return InstallResult("codex", str(path), "error", f"invalid TOML: {exc}")
    current = (existing.get("mcp_servers") or {}).get("coderag")
    if current == desired:
        return InstallResult("codex", str(path), "unchanged")
    # We append rather than rewrite (no TOML writer dep, and appending preserves comments).
    # If a *different* coderag table already exists, appending would duplicate it, so we
    # surface a manual edit instead of corrupting the file.
    if current is not None:
        return InstallResult(
            "codex",
            str(path),
            "manual",
            "An mcp_servers.coderag entry already exists with different settings. "
            "Replace it with:\n" + snippet,
        )
    if dry_run:
        return InstallResult("codex", str(path), "would-write", snippet)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        _backup(path)
        with path.open("a", encoding="utf-8") as fh:
            fh.write("\n" + snippet)
        return InstallResult("codex", str(path), "appended")
    path.write_text(snippet, encoding="utf-8")
    return InstallResult("codex", str(path), "created")


def _toml_snippet(command: str, args: List[str]) -> str:
    args_toml = "[" + ", ".join(json.dumps(a) for a in args) + "]"
    return (
        f"[mcp_servers.coderag]\ncommand = {json.dumps(command)}\nargs = {args_toml}\n"
    )


def _yaml_snippet(server: Dict) -> str:
    if yaml is not None:
        return yaml.safe_dump({"coderag": server}, sort_keys=False)
    return json.dumps({"coderag": server}, indent=2)  # pragma: no cover


def install(
    target: str,
    *,
    watched_dir: Optional[Path] = None,
    scope: str = "project",
    tools: Optional[List[str]] = None,
    dry_run: bool = False,
) -> InstallResult:
    """Register CodeRAG's MCP server for ``target`` (``claude``|``hermes``|``codex``)."""
    tools = tools or list(DEFAULT_TOOLS)
    if target == "claude":
        return _install_claude(watched_dir, dry_run)
    if target == "hermes":
        return _install_hermes(watched_dir, tools, dry_run)
    if target == "codex":
        return _install_codex(watched_dir, dry_run)
    return InstallResult(target, "", "error", f"unknown target {target!r}")


# --- interactive wizard ---------------------------------------------------------------


def _ask(prompt: str, default: str) -> str:
    raw = input(f"{prompt} [{default}]: ").strip()
    return raw or default


def _ask_yes_no(prompt: str, default: bool = True) -> bool:
    hint = "Y/n" if default else "y/N"
    raw = input(f"{prompt} [{hint}]: ").strip().lower()
    if not raw:
        return default
    return raw[0] == "y"


def _ask_targets(detected: List[str]) -> List[str]:
    default = detected or list(TARGETS)
    print("\nWhich agents should CodeRAG be installed for?")
    for i, t in enumerate(TARGETS, 1):
        mark = " (detected)" if t in detected else ""
        print(f"  {i}. {t}{mark}")
    default_str = ",".join(str(TARGETS.index(t) + 1) for t in default)
    raw = _ask("Enter numbers (comma-separated)", default_str)
    chosen: List[str] = []
    for token in raw.replace(" ", "").split(","):
        if token.isdigit() and 1 <= int(token) <= len(TARGETS):
            t = TARGETS[int(token) - 1]
            if t not in chosen:
                chosen.append(t)
    return chosen or default


def _ask_tools() -> List[str]:
    if _ask_yes_no("Expose all CodeRAG tools?", True):
        return list(DEFAULT_TOOLS)
    print("Select tools to expose:")
    for i, t in enumerate(DEFAULT_TOOLS, 1):
        print(f"  {i}. {t}")
    raw = _ask("Enter numbers (comma-separated)", "1,2,3,4,5")
    picked = [
        DEFAULT_TOOLS[int(tok) - 1]
        for tok in raw.replace(" ", "").split(",")
        if tok.isdigit() and 1 <= int(tok) <= len(DEFAULT_TOOLS)
    ]
    return picked or list(DEFAULT_TOOLS)


def run_wizard(detected: List[str], default_watched: Path) -> List[Plan]:
    """Collect install choices interactively. Returns one :class:`Plan` per chosen target."""
    print("CodeRAG install wizard\n----------------------")
    targets = _ask_targets(detected)
    watched = Path(
        _ask("Workspace directory to index", str(default_watched))
    ).expanduser()
    plans: List[Plan] = []
    for t in targets:
        # Only Hermes supports per-server tool filtering in its config.
        tools = _ask_tools() if t == "hermes" else list(DEFAULT_TOOLS)
        plans.append(Plan(target=t, watched_dir=watched, tools=tools))
    return plans
