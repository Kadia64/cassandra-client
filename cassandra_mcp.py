#!/usr/bin/env python3
"""Cassandra MCP server — project context, in any Claude session.

An inversion of the usual direction: elsewhere Cassandra *consumes* MCP servers
(docs/atk.md); here it **is** one, so a Claude Code session on any registered
machine can read a project's context without being told about it.

Deliberately small. This is for **context, not development** — reading what a
project is and where it stands, and firing an idea at it. Iterating on code is
what the session itself is for.

Configure it in a project's `.mcp.json`, or globally:

    {
      "mcpServers": {
        "cassandra": {
          "command": "python3",
          "args": ["/Users/you/.cassandra/client/cassandra_mcp.py"]
        }
      }
    }

Talks to the brain over HTTP using the machine's existing fleet credentials
(`~/.cassandra/client.json`), so there is nothing extra to configure and no new
secret. Standard library only, same discipline as the client.

Transport is stdio: newline-delimited JSON-RPC 2.0, request on stdin, response
on stdout. **Nothing may print to stdout except protocol messages** — a stray
print corrupts the stream. Diagnostics go to stderr.
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

VERSION = "0.3.0"
CONFIG = Path.home() / ".cassandra" / "client.json"
TIMEOUT = 30

# Echoed back to the client when it asks for one we know. Listing several rather
# than pinning one means a Claude Code upgrade does not silently break the
# server the day the protocol revs.
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
FALLBACK_PROTOCOL = SUPPORTED_PROTOCOLS[0]


def log(message: str) -> None:
    """Diagnostics — stderr only. stdout belongs to the protocol."""
    print(f"[cassandra-mcp] {message}", file=sys.stderr, flush=True)


# ---- talking to the brain ---------------------------------------------------

def load_config() -> dict:
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def call_brain(method: str, path: str, body: dict | None = None,
               params: dict | None = None) -> Any:
    cfg = load_config()
    if not cfg.get("server"):
        raise RuntimeError(
            f"this machine is not registered with Cassandra ({CONFIG} has no server). "
            f"Run `cassandra_client.py register` first.")
    url = cfg["server"].rstrip("/") + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    headers = {"Content-Type": "application/json"}
    if cfg.get("token"):
        headers["Authorization"] = f"Bearer {cfg['token']}"
        headers["X-Machine-Id"] = cfg.get("machine_id", "")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"HTTP {exc.code} from {path}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"cannot reach {url} ({exc.reason})") from exc


# ---- the tool registry ------------------------------------------------------
# Same shape as the brain's own registry (src/ai/tools/registry.py): the schema
# is declared next to the implementation and the JSON the model sees is
# generated from it. Adding a tool is one decorated function and nothing else.

TOOLS: list[dict[str, Any]] = []


def tool(name: str, description: str, *,
         params: dict[str, dict[str, Any]] | None = None,
         required: tuple[str, ...] = ()) -> Callable:
    def wrap(fn: Callable[..., str]) -> Callable[..., str]:
        TOOLS.append({
            "name": name,
            "description": description,
            "inputSchema": {
                "type": "object",
                "properties": params or {},
                "required": list(required),
            },
            "fn": fn,
        })
        return fn
    return wrap


SLUG = {"type": "string", "description": "The project's slug, from project_list."}

# The board's vocabularies, mirrored from src/ai/projects.py. Spelled out in the
# tool schemas rather than described in prose, so a model picks from a list
# instead of guessing a word the brain will reject.
COLUMNS = ("raw", "quick", "big", "done")
PRIORITIES = ("high", "normal", "low")
COMPLEXITIES = ("trivial", "small", "medium", "large")

COLUMN = {"type": "string", "enum": list(COLUMNS),
          "description": "Which board column: raw (unsorted), quick (small and "
                         "obvious), big (needs expanding), done."}


@tool("project_list", "List the projects Cassandra knows about, with their status.")
def project_list() -> str:
    projects = call_brain("GET", "/api/projects").get("projects", [])
    if not projects:
        return "No projects yet."
    lines = []
    for p in projects:
        code = (p.get("code") or {}).get("kind", "none")
        lines.append(f"{p['slug']}  [{p['status']}, code:{code}]  {p['name']}"
                     + (f" — {p['description']}" if p.get("description") else ""))
    return "\n".join(lines)


@tool("project_context",
      "What a project is and where it stands: its overview and current status. "
      "Read this first when picking up work on a project.",
      params={"slug": SLUG}, required=("slug",))
def project_context(slug: str) -> str:
    project = call_brain("GET", f"/api/projects/{slug}")
    parts = [f"# {project['name']} ({slug})",
             f"status: {project['status']}"]
    if project.get("description"):
        parts.append(project["description"])
    code = project.get("code") or {}
    if code.get("kind") and code["kind"] != "none":
        where = code.get("url") or code.get("path") or ""
        machine = f" on {code['machine_id']}" if code.get("machine_id") else ""
        parts.append(f"code: {code['kind']}{machine} {where}".rstrip())
    for name in ("overview.md", "status.md"):
        found = _read(slug, f"context/{name}")
        if found:
            parts.append(f"\n## context/{name}\n{found}")
    return "\n".join(parts)


@tool("project_read",
      "Read one file from a project — use project_files to see what is there.",
      params={"slug": SLUG,
              "path": {"type": "string",
                       "description": "Path within the project, e.g. 'context/overview.md'."}},
      required=("slug", "path"))
def project_read(slug: str, path: str) -> str:
    found = _read(slug, path)
    return found if found is not None else f"No file '{path}' in {slug}."


@tool("project_files", "List the files in a project. Transcripts are summarised, not listed.",
      params={"slug": SLUG}, required=("slug",))
def project_files(slug: str) -> str:
    files = call_brain("GET", f"/api/projects/{slug}/files").get("files", [])
    if not files:
        return f"{slug} has no files yet."
    return "\n".join(f"{f['path']}  ({f['bytes']:,}B)" for f in files)


@tool("project_recent",
      "What was last worked on in a project and what is next — read this when starting "
      "a session, before asking the user to recap.",
      params={"slug": SLUG}, required=("slug",))
def project_recent(slug: str) -> str:
    parts = []
    status = _read(slug, "context/status.md")
    if status:
        parts.append(f"## status\n{status}")
    # The roadmap belongs in the session kickoff more than anywhere else: it is
    # literally "what is next", and a session that has to be told to go and look
    # for it will not. Folded in rather than left to a separate call.
    try:
        parts.append(f"## roadmap\n{_roadmap_text(slug)}")
    except RuntimeError:
        pass                            # no roadmap yet — not worth a line
    ideas = call_brain("GET", f"/api/projects/{slug}").get("ideas", [])
    if ideas:
        parts.append("## recent ideas")
        for idea in ideas[:5]:
            parts.append(f"- {idea['file']}\n{idea['text'][:400]}")
    return "\n\n".join(parts) or f"Nothing recorded yet for {slug}."


@tool("project_set_status",
      "Update where a project stands and what is next. Call this at the END of a working session, "
      "before finishing — a few sentences on what was done, what remains, and anything blocked. "
      "It replaces the previous status, and it is what the next session reads to pick up.",
      params={"slug": SLUG,
              "stands": {"type": "string",
                         "description": "Where the project is now, in a few sentences."},
              "next": {"type": "string",
                       "description": "What to do next, as a short list."},
              "blocked": {"type": "string",
                          "description": "Anything waiting on a decision or someone else. "
                                         "Omit if nothing is."}},
      required=("slug", "stands", "next"))
def project_set_status(slug: str, stands: str, next: str, blocked: str = "") -> str:
    """A handoff, not a log.

    Overwritten rather than appended: history already lives in the transcripts
    and in git, and a status that accumulates stops being the thing you can read
    in ten seconds to find out where you are. Three headings, deliberately —
    more structure would invite it to grow.
    """
    body = (f"# Status\n\n_Updated {_today()}_\n\n"
            f"## Where it stands\n\n{stands.strip()}\n\n"
            f"## What's next\n\n{next.strip()}\n")
    if blocked.strip():
        body += f"\n## Blocked\n\n{blocked.strip()}\n"
    call_brain("PUT", f"/api/projects/{slug}/file",
               {"path": "context/status.md", "text": body})
    return f"Status updated for {slug}."


def _today() -> str:
    # The brain stamps everything else; this is the one string written from a
    # client machine, so it uses the machine's own date.
    import datetime
    return datetime.date.today().isoformat()


@tool("project_note",
      "Capture an idea against a project. The text is stored verbatim, immediately — "
      "use this whenever the user says something worth keeping. The three "
      "classifiers are optional: omit them unless the user actually said where "
      "the idea belongs, and it lands unsorted in `raw` at the bottom of both "
      "scales, which is the honest default for a thought nobody has assessed.",
      params={"slug": SLUG,
              "text": {"type": "string", "description": "The idea, in the user's own words."},
              "column": COLUMN,
              "priority": {"type": "string", "enum": list(PRIORITIES),
                           "description": "How much it matters."},
              "complexity": {"type": "string", "enum": list(COMPLEXITIES),
                             "description": "How much work it looks like."},
              "module": {"type": "string",
                         "description": "Which module the idea is about, from "
                                        "module_list. Omit for the project as "
                                        "a whole."}},
      required=("slug", "text"))
def project_note(slug: str, text: str, column: str = "", priority: str = "",
                 complexity: str = "", module: str = "") -> str:
    body: dict[str, Any] = {"text": text}
    if column:
        body["status"] = column
    if priority:
        body["priority"] = priority
    if complexity:
        body["complexity"] = complexity
    if module:
        body["module"] = module
    result = call_brain("POST", f"/api/projects/{slug}/ideas", body)
    where = result.get("status", "raw")
    tagged = f", module: {result['module']}" if result.get("module") else ""
    # Report the id, so the answer can quote back the same handle the board
    # shows and project_idea takes.
    return (f"Saved to {slug} as {result.get('id') or result['file']} "
            f"(column: {where}{tagged}).")


@tool("project_ideas",
      "The project's idea board, grouped by column. Read this before adding an "
      "idea that might already be there, or to answer what is queued up.",
      params={"slug": SLUG,
              "column": {"type": "string", "enum": list(COLUMNS),
                         "description": "Only this column. Omit for the whole board."}},
      required=("slug",))
def project_ideas(slug: str, column: str = "") -> str:
    ideas = call_brain("GET", f"/api/projects/{slug}").get("ideas", [])
    wanted = (column,) if column else COLUMNS
    out = []
    for name in wanted:
        rows = [i for i in ideas if i.get("status") == name]
        out.append(f"## {name} ({len(rows)})")
        for i in rows:
            pin = "PINNED " if i.get("pinned") else ""
            # The id, not the filename. It is the handle the user copies out of
            # the board and pastes into a session, it is shorter than a dated
            # six-word slug, and every tool here takes either — so printing the
            # one they will actually quote keeps both ends speaking the same
            # language.
            out.append(f"- {pin}{i['title']}  [{i.get('priority')}/{i.get('complexity')}]"
                       f"  {i.get('id') or i['file']}")
        if not rows:
            out.append("- (empty)")
    return "\n".join(out)


@tool("project_idea",
      "One idea in full, by the id the board shows (ide-…). Use this when the "
      "user quotes an id at you — project_ideas lists titles only, and the "
      "detail you need is in the body.",
      params={"slug": SLUG,
              "id": {"type": "string",
                     "description": "The idea's id (ide-…) or filename, from "
                                    "project_ideas."}},
      required=("slug", "id"))
def project_idea(slug: str, id: str) -> str:
    ideas = call_brain("GET", f"/api/projects/{slug}").get("ideas", [])
    wanted = id.strip()
    for i in ideas:
        if wanted in (i.get("id"), i.get("file")):
            head = (f"{i['title']}\n"
                    f"id: {i.get('id')}   file: {i['file']}\n"
                    f"column: {i.get('status')}   priority: {i.get('priority')}   "
                    f"complexity: {i.get('complexity')}\n"
                    f"captured: {i.get('captured')}\n")
            # The whole file, frontmatter included: it is a few hundred bytes,
            # and stripping it here would mean re-deriving fields the header
            # above already states.
            return f"{head}\n{i.get('text', '')}"
    return (f"{slug} has no idea {wanted!r}. Call project_ideas for the board — "
            f"ids are shown beside each title.")


@tool("project_idea_set",
      "Move an idea to another column, or change its priority, complexity or pin. "
      "Only the fields you pass are changed.",
      params={"slug": SLUG,
              "file": {"type": "string",
                       "description": "The idea's id (ide-…) or filename, from "
                                      "project_ideas."},
              "column": COLUMN,
              "priority": {"type": "string", "enum": list(PRIORITIES),
                           "description": "How much it matters."},
              "complexity": {"type": "string", "enum": list(COMPLEXITIES),
                             "description": "How much work it looks like."},
              "pinned": {"type": "boolean",
                         "description": "Hold it at the top of its column."}},
      required=("slug", "file"))
def project_idea_set(slug: str, file: str, column: str = "", priority: str = "",
                     complexity: str = "", pinned: bool | None = None) -> str:
    body: dict[str, Any] = {}
    if column:
        body["status"] = column
    if priority:
        body["priority"] = priority
    if complexity:
        body["complexity"] = complexity
    if pinned is not None:
        body["pinned"] = pinned
    if not body:
        return "Nothing to change — pass at least one of column, priority, complexity, pinned."
    result = call_brain("PUT", f"/api/projects/{slug}/ideas/{file}", body)
    return (f"{result['title']} → column:{result['status']} "
            f"priority:{result['priority']} complexity:{result['complexity']}"
            + (" pinned" if result.get("pinned") else ""))


def _read(slug: str, path: str) -> str | None:
    try:
        return call_brain("GET", f"/api/projects/{slug}/file", params={"path": path}).get("text")
    except RuntimeError:
        return None


# ---- roadmaps ---------------------------------------------------------------
# What a project is trying to get done. A roadmap is a flat ordered list of
# goals; a goal that has been built out expands into named sub-roadmaps, and
# that is the only hierarchy — goals never nest inside goals.
#
# Four tools, not six. Listing folds into `roadmap_read` (reading `main` already
# names every sub-roadmap) and reordering folds into `roadmap_set`, because the
# server takes `index` on the same call. This server is meant to stay small.
#
# There is deliberately **no delete**. `roadmap_set(state="dropped")` retires a
# goal and keeps it in the history; erasing one is a panel action. An agent that
# can quietly remove the record of a decision is a worse trade than an agent
# that leaves a struck-through line behind.

ROADMAP = {"type": "string",
           "description": "Roadmap name. Omit for 'main', the project's top-level roadmap. "
                          "Sub-roadmap names come from roadmap_read."}
GOAL = {"type": "string",
        "description": "The goal's id, e.g. 'gol-a1b2c3d4e5f6', exactly as roadmap_read shows it."}

STATE_BOX = {"todo": " ", "doing": ">", "blocked": "!", "done": "x", "dropped": "~"}


def _roadmap_text(slug: str, name: str = "main") -> str:
    """One roadmap as a listing the model can act on.

    Rendered here rather than using the brain's `?format=md`, for one reason:
    that render is for reading and carries no ids, and every write tool needs
    the goal's id. So ids are on every line, in full — a truncated id would be
    copied straight into a call that then fails.
    """
    data = call_brain("GET", f"/api/projects/{slug}/roadmaps/{name}")
    progress = data.get("progress") or {}
    lines = [f"# {data.get('title', name)} — roadmap '{data.get('slug', name)}' "
             f"({progress.get('done', 0)}/{progress.get('total', 0)} done)"]

    parent = data.get("parent")
    if parent:
        lines.append(f"(a sub-roadmap of '{parent['roadmap']}')")
    lines.append("")

    goals = data.get("goals") or []
    if not goals:
        lines.append("(no goals yet — roadmap_add puts one here)")
    for goal in goals:
        box = STATE_BOX.get(goal.get("state", "todo"), " ")
        line = f"- [{box}] {goal.get('text', '')}   {goal['id']}"
        lines.append(line)
        if goal.get("note"):
            lines.append(f"        note: {goal['note']}")
        for child in goal.get("children") or []:
            done = (child.get("progress") or {}).get("done", 0)
            total = (child.get("progress") or {}).get("total", 0)
            lines.append(f"        → sub-roadmap '{child['name']}' ({done}/{total} done)"
                         + ("  [MISSING]" if child.get("missing") else ""))
    return "\n".join(lines)


@tool("roadmap_read",
      "The project's roadmap: its goals, which are done, and which have been broken out into "
      "sub-roadmaps. Read this when picking up work, before proposing what to do next. "
      "Every goal line ends with the id you pass to roadmap_set and roadmap_expand.",
      params={"slug": SLUG, "roadmap": ROADMAP}, required=("slug",))
def roadmap_read(slug: str, roadmap: str = "main") -> str:
    try:
        return _roadmap_text(slug, roadmap)
    except RuntimeError as exc:
        if "404" in str(exc):
            return (f"{slug} has no roadmap '{roadmap}' yet. "
                    f"roadmap_add creates 'main' the first time you add a goal to it.")
        raise


@tool("roadmap_add",
      "Add a goal to a roadmap. On 'main' these are the project's top-level goals — a thing to "
      "achieve, which may be a rough idea; on a sub-roadmap they are the implementation steps. "
      "Use this when the user describes something they want done. Creates 'main' if it is the "
      "project's first goal.",
      params={"slug": SLUG, "roadmap": ROADMAP,
              "text": {"type": "string",
                       "description": "The goal, in one line, in the user's own terms."},
              "note": {"type": "string",
                       "description": "Optional detail — a constraint, an approach, a caveat."}},
      required=("slug", "text"))
def roadmap_add(slug: str, text: str, roadmap: str = "main", note: str = "") -> str:
    body: dict[str, Any] = {"text": text}
    if note:
        body["note"] = note
    goal = call_brain("POST", f"/api/projects/{slug}/roadmaps/{roadmap}/goals", body)
    return f"Added to '{roadmap}': {goal['text']}   {goal['id']}"


@tool("roadmap_set",
      "Change a goal: check it off, move it back, reword it, or reorder it. "
      "state is one of todo, doing, blocked, done, dropped — 'dropped' is how a goal is "
      "abandoned, and keeps it on the record struck through. Call this as work actually "
      "completes, not in a batch at the end.",
      params={"slug": SLUG, "roadmap": ROADMAP, "goal": GOAL,
              "state": {"type": "string", "enum": list(STATE_BOX),
                        "description": "The goal's new state."},
              "text": {"type": "string", "description": "Reword the goal."},
              "note": {"type": "string", "description": "Replace the goal's note."},
              "position": {"type": "integer",
                           "description": "Move the goal to this 0-based position."}},
      required=("slug", "goal"))
def roadmap_set(slug: str, goal: str, roadmap: str = "main", state: str = "",
                text: str = "", note: str = "", position: int | None = None) -> str:
    body: dict[str, Any] = {}
    if state:
        body["state"] = state
    if text:
        body["text"] = text
    if note:
        body["note"] = note
    if position is not None:
        body["index"] = position
    if not body:
        return "Nothing to change — pass state, text, note or position."
    updated = call_brain("PUT", f"/api/projects/{slug}/roadmaps/{roadmap}/goals/{goal}", body)
    return f"[{STATE_BOX.get(updated['state'], ' ')}] {updated['text']}"


@tool("roadmap_expand",
      "Turn a goal into a sub-roadmap of its own — the move for 'this is no longer just an "
      "idea, here is how it breaks down'. Returns the new roadmap's name; pass that as "
      "`roadmap` to roadmap_add to fill in the steps. A goal can hold several, for working on "
      "more than one part of it at once.",
      params={"slug": SLUG, "roadmap": ROADMAP, "goal": GOAL,
              "title": {"type": "string",
                        "description": "Title for the sub-roadmap. Its short name is derived "
                                       "from this, so keep it specific."}},
      required=("slug", "goal"))
def roadmap_expand(slug: str, goal: str, roadmap: str = "main", title: str = "") -> str:
    body = {"title": title} if title else {}
    sub = call_brain("POST",
                     f"/api/projects/{slug}/roadmaps/{roadmap}/goals/{goal}/expand", body)
    return (f"Created sub-roadmap '{sub['slug']}' ({sub['title']}). "
            f"Add its steps with roadmap_add(slug='{slug}', roadmap='{sub['slug']}', ...).")


# ---- creating things --------------------------------------------------------
# The VM cannot write into your repo — the fleet is upload-only and has no
# checkout — so these tools register the thing centrally and hand back the files
# for *this* session to write. That keeps one template on the server (eight
# projects cannot drift into eight templates) while the files still live where
# git can carry them between machines.


def _git_remote(folder: Path | None = None) -> str:
    """This repo's origin URL, or "" if there is no git or no remote."""
    import subprocess
    try:
        done = subprocess.run(["git", "-C", str(folder or Path.cwd()), "remote", "get-url", "origin"],
                              capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _write_scaffold(scaffold: dict[str, str], folder: Path | None = None) -> list[str]:
    """Write `{relative path: contents}` under the cwd. Never overwrites.

    Skipping rather than clobbering matters for `.gitignore` and `CLAUDE.md`,
    which often exist already and are not ours to replace.
    """
    written = []
    for relative, body in sorted(scaffold.items()):
        target = (folder or Path.cwd()) / relative
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
        written.append(relative)
    return written


@tool("project_new",
      "Register the repository you are working in as a Cassandra project, and "
      "scaffold it. Creates the project centrally, links this machine and "
      "directory so its Claude Code transcripts file themselves, and writes "
      ".claude/cassandra.json, .mcp.json and CLAUDE.md into the repo. Run this "
      "from the repo root.",
      params={
          "name": {"type": "string",
                   "description": "What the project is called, in your words. "
                                  "The slug is derived from it; the folder and "
                                  "GitHub names do not have to match."},
          "description": {"type": "string", "description": "One or two sentences."},
          "repo": {"type": "string",
                   "description": "The git remote, if there is one — e.g. "
                                  "https://github.com/you/thing.git. Recorded so "
                                  "project_context can say where the code lives."},
          "path": {"type": "string",
                   "description": "The repo's folder, if it is not the one this "
                                  "session started in (e.g. a project just created "
                                  "by /cassandra:new-project). Default: the cwd."},
      },
      required=("name",))
def project_new(name: str, description: str = "", repo: str = "", path: str = "") -> str:
    target = Path(path).expanduser().resolve() if path else Path.cwd()
    if not target.is_dir():
        raise RuntimeError(f"{target} is not a folder")
    cfg = load_config()
    machine_id = cfg.get("machine_id", "")
    body: dict[str, Any] = {
        "name": name, "description": description,
        "machine_id": machine_id, "cwd": str(target),
    }
    if not repo:
        # Ask git rather than the user: the remote is already configured in the
        # repo you are standing in, and a link retyped by hand is a link that
        # can be wrong.
        repo = _git_remote(target)
    if repo:
        body["code"] = {"kind": "git", "url": repo, "machine_id": machine_id}
    project = call_brain("POST", "/api/projects", body)
    written = _write_scaffold(project.get("scaffold") or {}, target)
    code = (project.get("code") or {})
    lines = [f"Created project '{project['slug']}' ({project['name']}).",
             *([f"Code: {code['url']}"] if code.get("url") else []),
             f"Linked {cfg.get('machine_id', '?')}:{target} — transcripts "
             f"from here now file themselves, including ones already uploaded."]
    if written:
        lines.append("Wrote: " + ", ".join(written))
    skipped = sorted(set(project.get("scaffold") or {}) - set(written))
    if skipped:
        lines.append("Left alone (already present): " + ", ".join(skipped))
    lines.append("Commit these — .claude/cassandra.json is what identifies this "
                 "repo, so cloning it elsewhere needs no further setup.")
    return "\n".join(lines)


@tool("project_link",
      "Connect the repository you are in to a project Cassandra ALREADY knows "
      "about — use this instead of project_new when the project exists, which "
      "it does for anything being migrated or cloned onto another machine. "
      "Writes .claude/cassandra.json and .mcp.json, and registers this machine "
      "and directory so its transcripts file themselves. Run from the repo root.",
      params={"slug": SLUG,
          "path": {"type": "string",
                   "description": "The repo's folder, if it is not the one this "
                                  "session started in (e.g. a project just created "
                                  "by /cassandra:new-project). Default: the cwd."},
      }, required=("slug",))
def project_link(slug: str, path: str = "") -> str:
    target = Path(path).expanduser().resolve() if path else Path.cwd()
    if not target.is_dir():
        raise RuntimeError(f"{target} is not a folder")
    cfg = load_config()
    project = call_brain("POST", f"/api/projects/{slug}/link", {
        "machine_id": cfg.get("machine_id", ""), "cwd": str(target),
    })
    written = _write_scaffold(project.get("scaffold") or {}, target)
    lines = [f"Linked this repo to '{project['slug']}' ({project['name']}).",
             f"{cfg.get('machine_id', '?')}:{target} is now a transcript "
             f"source — anything already uploaded from here has been re-filed."]
    if written:
        lines.append("Wrote: " + ", ".join(written))
    skipped = sorted(set(project.get("scaffold") or {}) - set(written))
    if skipped:
        lines.append("Left alone (already present): " + ", ".join(skipped))
    lines.append("Commit .claude/cassandra.json — it is what identifies this "
                 "repo, so other clones of it need no setup at all.")
    return "\n".join(lines)


# ---- checking and maintaining a project ------------------------------------

def _git(*args: str, folder: Path | None = None) -> str:
    """Output of a git command in `folder` (the cwd), or "" if it fails."""
    import subprocess
    try:
        done = subprocess.run(["git", "-C", str(folder or Path.cwd()), *args],
                              capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _marker(start: Path | None = None) -> tuple[Path | None, dict]:
    """The nearest `.claude/cassandra.json` above `start` (the cwd), and what it says."""
    here = (start or Path.cwd()).resolve()
    for folder in (here, *here.parents):
        found = folder / ".claude" / "cassandra.json"
        if found.is_file():
            try:
                return folder, json.loads(found.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return folder, {}
    return None, {}


def _newest_session(root: Path) -> tuple[str, str, str]:
    """(session_id, sha256, dirname) of the newest transcript for `root`, or blanks.

    Claude Code stores a folder's sessions under ~/.claude/projects/ in a
    directory named after the path with every non-alphanumeric turned into '-'.
    """
    import hashlib
    import re
    dirname = re.sub(r"[^A-Za-z0-9]", "-", str(root))
    folder = Path.home() / ".claude" / "projects" / dirname
    files = sorted(folder.glob("*.jsonl"), key=lambda f: f.stat().st_mtime) if folder.is_dir() else []
    if not files:
        return "", "", dirname
    newest = files[-1]
    return newest.stem, hashlib.sha256(newest.read_bytes()).hexdigest(), dirname


MARK = {"ok": "✓", "warn": "!", "fail": "✗"}


@tool("project_check",
      "Check that the folder you are in is properly connected to Cassandra, on "
      "both ends: linked to a project, MCP and CLAUDE.md set up, git remote "
      "recorded, transcripts arriving, roadmap current, project doc linked. "
      "Returns a checklist with a suggested fix for anything missing. Takes no "
      "arguments unless you are checking a folder other than the one this "
      "session started in.",
      params={"path": {"type": "string", "description": "Folder to check. Default: the cwd."}})
def project_check(path: str = "") -> str:
    target = Path(path).expanduser().resolve() if path else Path.cwd()
    if not target.is_dir():
        raise RuntimeError(f"{target} is not a folder")
    cfg = load_config()
    root, marker = _marker(target)
    local: list[tuple[str, str, str, str | None]] = []   # (status, name, detail, fix)

    repo_root = Path(_git("rev-parse", "--show-toplevel", folder=target) or target)
    if root is None:
        local.append(("fail", "linked", "no .claude/cassandra.json — this folder is not "
                      "linked to a Cassandra project",
                      "project_link(slug=...) if the project exists, project_new(...) if not"))
    else:
        local.append(("ok", "linked", f"marker for '{marker.get('slug', '?')}' in {root}", None))

    base = root or repo_root
    mcp = base / ".mcp.json"
    has_mcp = mcp.is_file() and "cassandra" in mcp.read_text(encoding="utf-8", errors="replace")
    local.append(("ok" if has_mcp else "warn", ".mcp.json",
                  "lists the cassandra server" if has_mcp else
                  "does not list the cassandra server (it still works if it is set up "
                  "for your user, but the repo is not self-contained)",
                  None if has_mcp else "project_link(slug=...) writes it"))
    claude_md = base / "CLAUDE.md"
    text = claude_md.read_text(encoding="utf-8", errors="replace") if claude_md.is_file() else ""
    local.append(("ok" if "Cassandra" in text else "warn", "CLAUDE.md",
                  "mentions Cassandra" if "Cassandra" in text else
                  ("missing" if not text else "never mentions Cassandra, so sessions here "
                   "will not keep the roadmap current"),
                  None if "Cassandra" in text else
                  "add the '## Cassandra' section from a project created by project_new"))

    remote = _git("remote", "get-url", "origin", folder=target)
    branch = _git("branch", "--show-current", folder=target)
    if not _git("rev-parse", "--git-dir", folder=target):
        local.append(("warn", "git", "not a git repository", "git init, then gh repo create"))
    else:
        dirty = len([l for l in _git("status", "--porcelain", folder=target).splitlines() if l.strip()])
        ahead = _git("rev-list", "--count", "@{u}..HEAD", folder=target)
        bits = [f"on {branch or 'a detached HEAD'}"]
        bits.append(f"{dirty} uncommitted file(s)" if dirty else "clean")
        if ahead and ahead != "0":
            bits.append(f"{ahead} commit(s) not pushed")
        elif not ahead and remote:
            bits.append("branch has no upstream")
        local.append(("ok", "git", ", ".join(bits), None))

    session_id, session_hash, dirname = _newest_session(base)

    lines = [f"Cassandra check — {base}", "", "This machine:"]
    lines += [f"  {MARK[s]} {n}: {d}" + (f"\n      fix: {f}" if f else "") for s, n, d, f in local]

    slug = marker.get("slug")
    projects = call_brain("GET", "/api/projects").get("projects", [])
    if marker.get("id"):
        # The id is authoritative; a project can be renamed and its slug with it.
        for p in projects:
            if p.get("id") == marker["id"]:
                slug = p["slug"]
    else:
        # No marker, but the server may still route this folder by its path —
        # that is how older projects were linked. Check that project anyway,
        # and say how to make the link travel with the repo.
        machine = cfg.get("machine_id", "")
        for p in projects:
            if any(src.get("machine_id") == machine and str(base).startswith(src.get("cwd") or "\0")
                   for src in p.get("transcript_sources") or []):
                slug = p["slug"]
                local[0] = ("warn", "linked",
                            f"routed to '{slug}' by its path only — no .claude/cassandra.json, "
                            "so a clone or a renamed folder loses the link",
                            f"project_link(slug='{slug}')")
                lines = [f"Cassandra check — {base}", "", "This machine:"]
                lines += [f"  {MARK[s]} {n}: {d}" + (f"\n      fix: {f}" if f else "")
                          for s, n, d, f in local]
                break
    if slug:
        try:
            report = call_brain("GET", f"/api/projects/{slug}/health", params={
                "machine_id": cfg.get("machine_id", ""), "cwd": str(base), "remote": remote,
                "session_id": session_id, "session_hash": session_hash, "dirname": dirname})
        except RuntimeError as exc:
            lines += ["", f"Cassandra: could not check '{slug}': {exc}"]
        else:
            lines += ["", f"Cassandra ({report['name']}, `{slug}`):"]
            for name, c in report["checks"].items():
                lines.append(f"  {MARK.get(c['status'], '?')} {name}: {c['detail']}"
                             + (f"\n      fix: {c['fix']}" if c.get("fix") else ""))
    problems = sum(l.lstrip().startswith(("✗", "!")) for l in lines)
    lines += ["", "All connected." if not problems else
              f"{problems} item(s) to look at. Offer to apply the fixes; do not apply "
              "them without asking."]
    return "\n".join(lines)


@tool("project_doc_add",
      "Link a document to a project — a Claude Docs link (claude.ai/artifact/...), "
      "a Google Doc, or any https link. primary=true marks the project's living "
      "document, the one kept up to date as the project grows; there is at most "
      "one. Re-adding a URL updates its title or primary flag.",
      params={"slug": SLUG,
              "url": {"type": "string", "description": "The document's https link."},
              "title": {"type": "string", "description": "What the doc is, in a few words."},
              "primary": {"type": "boolean", "description": "Make this the living doc."}},
      required=("slug", "url"))
def project_doc_add(slug: str, url: str, title: str = "", primary: bool = False) -> str:
    docs = call_brain("POST", f"/api/projects/{slug}/docs",
                      {"url": url, "title": title, "primary": primary})["docs"]
    return f"Linked to '{slug}'. Docs now:\n" + "\n".join(
        f"- {'[primary] ' if d.get('primary') else ''}{d.get('title') or '(untitled)'} — {d['url']}"
        for d in docs)


@tool("project_tool_add",
      "Record a dev tool for a project — a small web app that runs beside it on "
      "a dev machine, like a tuning editor or a scene viewer. The project page "
      "then shows it, whether it is running, and an Open link over the tailnet. "
      "The tool must listen on the machine's Tailscale address (and localhost), "
      "not only on localhost, or it cannot be reached. Same name again replaces it.",
      params={"slug": SLUG,
              "name": {"type": "string", "description": "e.g. 'Tuning editor'."},
              "port": {"type": "integer", "description": "The port it listens on."},
              "path": {"type": "string",
                       "description": "Repo-relative script that starts it, e.g. tools/tuning-ui/open.sh."},
              "description": {"type": "string", "description": "One line: what it is for."},
              "machine_id": {"type": "string",
                             "description": "Which machine runs it. Default: this one."}},
      required=("slug", "name", "port"))
def project_tool_add(slug: str, name: str, port: int, path: str = "", description: str = "",
                     machine_id: str = "") -> str:
    machine = machine_id or load_config().get("machine_id", "")
    tools = call_brain("POST", f"/api/projects/{slug}/tools", {
        "name": name, "port": port, "path": path, "description": description,
        "machine_id": machine})["tools"]
    return f"Recorded. '{slug}' tools:\n" + "\n".join(
        f"- {t['name']} — {t['machine_id']}:{t['port']}" + (f" ({t['path']})" if t.get("path") else "")
        for t in tools)


@tool("project_set_repo",
      "Record the git repository a project's code lives in, e.g. "
      "https://github.com/you/thing.git. Use when project_check says the repo "
      "is missing, or after a project moves to a new repository.",
      params={"slug": SLUG,
              "url": {"type": "string", "description": "The repo's URL (git remote get-url origin)."}},
      required=("slug", "url"))
def project_set_repo(slug: str, url: str) -> str:
    cfg = load_config()
    project = call_brain("PUT", f"/api/projects/{slug}", {
        "code": {"kind": "git", "url": url, "machine_id": cfg.get("machine_id", "")}})
    return f"'{project['slug']}' now records its code at {project['code']['url']}."


@tool("module_new",
      "Start a new module — a durable area of work inside a project, like "
      "'pixel simulation' or 'world generation'. Registers it and writes its "
      "reference, decisions and checkpoints scaffold plus a /start-<module> "
      "command into this repo.",
      params={"slug": SLUG,
              "title": {"type": "string",
                        "description": "The module's name, in your words."},
              "description": {"type": "string",
                              "description": "One line on what it covers."}},
      required=("slug", "title"))
def module_new(slug: str, title: str, description: str = "") -> str:
    module = call_brain("POST", f"/api/projects/{slug}/modules",
                        {"title": title, "description": description})
    written = _write_scaffold(module.get("scaffold") or {})
    return "\n".join([
        f"Module '{module['slug']}' ({module['title']}) registered on {slug}.",
        ("Wrote: " + ", ".join(written)) if written else "No files written.",
        f"Ideas can now be filed against it: "
        f"project_note(slug='{slug}', module='{module['slug']}', text=...).",
    ])


@tool("module_list",
      "The modules of a project — the areas of work it is divided into.",
      params={"slug": SLUG}, required=("slug",))
def module_list(slug: str) -> str:
    modules = call_brain("GET", f"/api/projects/{slug}/modules").get("modules", [])
    if not modules:
        return f"{slug} has no modules yet. Create one with module_new."
    lines = []
    for m in modules:
        detail = f"{m['checkpoints']} checkpoint(s)"
        if m.get("description"):
            detail += f" — {m['description']}"
        lines.append(f"{m['slug']:<22} {detail}")
    return "\n".join(lines)


# ---- work in flight ---------------------------------------------------------
# One feature = one branch = one worktree = one session, several at once across
# two machines. Cassandra is the only shared, live store: git holds the code,
# and tracked markdown written by N parallel branches conflicts at merge time.
# Everything about in-flight state belongs here rather than in `.claude/`.
#
# `slug` is the primary key throughout — worktree directory name == branch slug
# == work slug. `/land` and `/try` already depend on that on the git side.

WORK_SLUG = {"type": "string",
             "description": "The worktree/branch slug, e.g. 'biome-tuning'."}


def _work_line(w: dict[str, Any]) -> str:
    bits = [f"{w['slug']:<20} {w.get('branch', ''):<28} {w.get('machine', '')}"]
    if w.get("module"):
        bits.append(f"module:{w['module']}")
    if w.get("state") == "landed":
        bits.append(f"landed {(w.get('landed_at') or '')[:10]}")
    return "  ".join(bits)


@tool("work_start",
      "Register a unit of work when a feature branch and worktree are created. "
      "Idempotent — call it on resume as well as on create.",
      params={"project": SLUG, "slug": WORK_SLUG,
              "branch": {"type": "string",
                         "description": "Full branch name, e.g. feature/biome-tuning."},
              "machine": {"type": "string",
                          "description": "Which dev machine. Omit to use this one."},
              "goal": {"type": "string",
                       "description": "Goal id from roadmap_read, e.g. gol-1e0f953bd454."},
              "module": {"type": "string", "description": "From module_list."},
              "roadmap": {"type": "string",
                          "description": "Sub-roadmap holding this branch's steps."}},
      required=("project", "slug", "branch"))
def work_start(project: str, slug: str, branch: str, machine: str = "",
               goal: str = "", module: str = "", roadmap: str = "") -> str:
    # Recorded, never inferred: worktrees do not cross machines but branches do,
    # and the one real hazard in this workflow is the same branch active on two
    # machines at once. Defaulting to *this* machine is the honest default.
    machine = machine or load_config().get("machine_id", "")
    record = call_brain("POST", f"/api/projects/{project}/work", {
        "slug": slug, "branch": branch, "machine": machine,
        "goal": goal, "module": module, "roadmap": roadmap})
    lines = [f"Work '{record['slug']}' registered on {project}: "
             f"{record['branch']} @ {record['machine']}."]
    if record.get("warning"):
        lines.append(f"Warning: {record['warning']} — two branches in one "
                     f"module collide in code and in .claude/modules/.")
    return "\n".join(lines)


@tool("work_list",
      "What is currently in flight — which branches are being worked on, on "
      "which machines. Call this with no arguments to answer 'what was I doing?' "
      "after time away.",
      params={"project": {"type": "string",
                          "description": "One project's slug. Omit for all."},
              "machine": {"type": "string", "description": "Filter to one machine."},
              "state": {"type": "string", "enum": ["active", "landed", "all"],
                        "description": "Default active. 'landed' reads as a changelog."}})
def work_list(project: str = "", machine: str = "", state: str = "active") -> str:
    params: dict[str, Any] = {"state": state or "active"}
    if project:
        params["project"] = project
    if machine:
        params["machine"] = machine
    found = call_brain("GET", "/api/work", params=params).get("work", [])
    if not found:
        return f"Nothing {state or 'active'}."
    return "\n".join(_work_line(w) for w in found)


@tool("work_get",
      "Everything needed to brief a session on one branch: the goal it serves "
      "and the steps still outstanding. This is the call /feature makes.",
      params={"project": SLUG, "slug": WORK_SLUG},
      required=("project", "slug"))
def work_get(project: str, slug: str) -> str:
    w = call_brain("GET", f"/api/projects/{project}/work/{slug}")
    out = [f"# {w['slug']} — {w.get('branch', '')} on {w.get('machine', '')}",
           f"state: {w.get('state', 'active')}"]
    if w.get("module"):
        out.append(f"module: {w['module']}")
    if w.get("goal_text"):
        out.append(f"\n## Goal ({w.get('goal')})\n{w['goal_text']}"
                   + (f"\nnote: {w['goal_note']}" if w.get("goal_note") else ""))
    remaining = w.get("remaining") or []
    if remaining:
        out.append("\n## Remaining steps")
        out += [f"- [ ] {s['text']}   {s['id']}" for s in remaining]
    elif w.get("steps"):
        out.append("\nAll steps are done.")
    return "\n".join(out)


@tool("work_finish",
      "Called after a branch is merged. Marks the work landed — it is not "
      "deleted, because landed work is the project history. Marking the "
      "roadmap steps done is a separate roadmap_set call, so a branch can land "
      "without claiming its goal is finished.",
      params={"project": SLUG, "slug": WORK_SLUG,
              "commit": {"type": "string", "description": "The merge commit on main."},
              "note": {"type": "string", "description": "One line on what landed."}},
      required=("project", "slug"))
def work_finish(project: str, slug: str, commit: str = "", note: str = "") -> str:
    w = call_brain("POST", f"/api/projects/{project}/work/{slug}/finish",
                   {"commit": commit, "note": note})
    return (f"'{w['slug']}' landed"
            + (f" as {w['commit'][:8]}" if w.get("commit") else "")
            + ". Its roadmap steps are unchanged — use roadmap_set for those.")


# ---- the transcript corpus --------------------------------------------------
# Every conversation Cassandra holds, whatever it came from: Claude Code
# sessions synced off each machine, and claude.ai history imported from an
# account export. One corpus with a `source` facet, so a search spans all of it
# by default (migration 0006).
#
# Deliberately *not* project-scoped, unlike everything above. Most of a web
# history is not project work, and making the corpus reachable only through a
# project would hide the majority of it.
#
# If these ever need to be handed to something that must not touch project
# state, this section is the seam to lift into a read-only server of its own —
# the split is about write permissions, not about topic.

@tool("search_transcripts",
      "Search every past conversation — Claude Code sessions from any machine, "
      "and claude.ai chat history. Use this to check whether a problem, "
      "decision or idea has come up before, and to find what was concluded. "
      "Returns the best-matching conversations with a snippet of the match; "
      "read_transcript opens one in full.",
      params={
          "query": {"type": "string",
                    "description": "Words to look for. Supports SQLite FTS5 "
                                   "syntax: quote a phrase, AND/OR/NOT, "
                                   "trailing * to match a prefix."},
          "source": {"type": "string", "enum": ["claude_code", "claude_web"],
                     "description": "Restrict to one source. Omit to search everything."},
          "project": {"type": "string",
                      "description": "Restrict to one project's slug. Most "
                                     "claude.ai chats belong to no project."},
          "since": {"type": "string",
                    "description": "Only conversations on or after this date, "
                                   "as YYYY-MM-DD."},
          "limit": {"type": "integer", "description": "Max results (default 10)."},
      },
      required=("query",))
def search_transcripts(query: str, source: str = "", project: str = "",
                       since: str = "", limit: int = 10) -> str:
    params: dict[str, Any] = {"q": query, "limit": limit}
    for key, value in (("source", source), ("project", project), ("since", since)):
        if value:
            params[key] = value
    found = call_brain("GET", "/api/transcripts/search", params=params)
    hits = found.get("results", [])
    if not hits:
        return f"No conversation mentions {query!r}."

    lines = [f"{len(hits)} conversation(s) matching {query!r}:", ""]
    for hit in hits:
        when = (hit.get("started_at") or hit.get("received_at") or "")[:10]
        where = hit.get("project_slug") or "unfiled"
        title = hit.get("title") or "(untitled)"
        lines.append(f"[{hit['id']}] {when}  {hit['source']}  {where}")
        lines.append(f"  {title}")
        # The snippet carries « » around the terms that matched, which is how
        # you tell a real hit from an incidental one without opening the file.
        lines.append(f"  {(hit.get('snippet') or '').strip()}")
        lines.append("")
    lines.append("Open one in full with read_transcript(id='tsc-...').")
    return "\n".join(lines)


def _lineage_lines(rel: dict) -> list[str]:
    """Forks and copies, so a reader knows this is not the whole conversation.

    Said up front because the failure it prevents is quiet: a fork opens with
    its parent's history, and without this it reads as one session that changed
    its mind halfway through.
    """
    def ids(key: str) -> str:
        return ", ".join(f"{r['id']} ({(r.get('cwd') or r.get('dirname') or '').rstrip('/').split('/')[-1]})"
                         for r in rel.get(key) or [])
    lines = []
    if rel.get("parent_session"):
        where = ids("parents") or f"session {rel['parent_session'][:8]}, not synced"
        lines.append(f"Forked from {where}; everything before the split is the parent's history.")
    for key, label in (("forks", "Forks of this session"),
                       ("siblings", "Other forks of the same parent"),
                       ("copies", "Same session continued in another folder"),
                       ("branches", "Shares its opening with")):
        if rel.get(key):
            lines.append(f"{label}: {ids(key)}")
    return lines


@tool("read_transcript",
      "Read one past conversation, by the id search_transcripts returned. "
      "Long conversations are paged — pass offset to continue.",
      params={
          "id": {"type": "string", "description": "The 'tsc-...' id from search_transcripts."},
          "offset": {"type": "integer", "description": "First turn to return (default 0)."},
          "limit": {"type": "integer", "description": "How many turns (default 40)."},
      },
      required=("id",))
def read_transcript(id: str, offset: int = 0, limit: int = 40) -> str:
    got = call_brain("GET", f"/api/fleet/transcripts/{id}",
                     params={"offset": offset, "limit": limit})
    turns = got.get("turns", [])
    if not turns:
        return f"No turns at offset {offset}."

    out = [f"{got.get('title') or '(untitled)'} — turns {offset}–{offset + len(turns)} "
           f"of {got.get('total', '?')}"]
    out += _lineage_lines(got.get("relations") or {}) if offset == 0 else []
    out.append("")
    for turn in turns:
        said = []
        for block in turn.get("blocks", []):
            kind = block.get("kind")
            if kind in ("text", "thinking") and block.get("text"):
                said.append(block["text"])
            elif kind == "tool_use":
                said.append(f"[tool: {block.get('name')}]")
        if said:
            out.append(f"--- {turn.get('role')}")
            out.append("\n".join(said))
    if offset + len(turns) < got.get("total", 0):
        out.append("")
        out.append(f"… continue with read_transcript(id='{id}', offset={offset + len(turns)}).")
    return "\n".join(out)


# ---- JSON-RPC ---------------------------------------------------------------

def handle(message: dict) -> dict | None:
    """One request in, one response out. None for notifications."""
    method = message.get("method")
    mid = message.get("id")

    if method == "initialize":
        asked = (message.get("params") or {}).get("protocolVersion")
        return _ok(mid, {
            "protocolVersion": asked if asked in SUPPORTED_PROTOCOLS else FALLBACK_PROTOCOL,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "cassandra", "version": VERSION},
        })

    # Notifications carry no id and must not be answered at all.
    if mid is None:
        return None

    if method == "ping":
        return _ok(mid, {})

    if method == "tools/list":
        return _ok(mid, {"tools": [{k: v for k, v in t.items() if k != "fn"}
                                   for t in TOOLS]})

    if method == "tools/call":
        params = message.get("params") or {}
        name = params.get("name")
        found = next((t for t in TOOLS if t["name"] == name), None)
        if found is None:
            return _err(mid, -32602, f"unknown tool: {name}")
        try:
            text = found["fn"](**(params.get("arguments") or {}))
        except TypeError as exc:
            return _ok(mid, _content(f"Bad arguments for {name}: {exc}", error=True))
        except Exception as exc:      # noqa: BLE001
            # A tool failure is a result the model should see and can act on,
            # not a protocol error that kills the session.
            log(f"{name} failed: {exc!r}")
            return _ok(mid, _content(f"{name} failed: {exc}", error=True))
        return _ok(mid, _content(text))

    return _err(mid, -32601, f"method not found: {method}")


def _content(text: str, *, error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": error}


def _ok(mid: Any, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _err(mid: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def main() -> None:
    log(f"v{VERSION} ready, {len(TOOLS)} tools")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            log(f"ignoring unparseable line: {line[:120]}")
            continue
        try:
            response = handle(message)
        except Exception as exc:      # noqa: BLE001 — never die on one bad message
            log(f"handler crashed: {exc!r}")
            response = _err(message.get("id"), -32603, str(exc))
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
