---
description: Check this project folder is properly connected to Cassandra, and offer fixes
---

Check that the project in this folder is connected to Cassandra on both ends.

1. Call the `project_check` tool (no arguments). Show its checklist to the user as it is — it is
   already formatted.

2. If everything is ✓, say so in one line and stop.

3. Otherwise, go through each ✗ and ! item **in one short list**: what is wrong, and the fix you
   would apply. Then ask which to apply — one question, not one per item. Do not change anything
   before the user answers.

How to apply the common fixes:

- **Not linked, and the project exists in Cassandra** → `project_link(slug=...)`. It writes
  `.claude/cassandra.json` and `.mcp.json`; commit them.
- **Not linked, and there is no project** → suggest `/cassandra:new-project` instead.
- **Repo missing or different** → `project_set_repo(slug=..., url=...)` with this folder's
  `git remote get-url origin`. If the project moved to a new repo on purpose, this is how it
  follows; ask first, since the old one may still matter.
- **CLAUDE.md never mentions Cassandra** → add a `## Cassandra` section near the top, adapted to
  this project. It should say: the repo is registered as `<slug>`; start a session with
  `project_recent` and `roadmap_read`; check goals off with `roadmap_set` and add the next one with
  `roadmap_add` (the 11:30 morning brief is written from the roadmap); ideas go to `project_note`;
  the primary Claude Doc is the living description of the project and is updated when something
  significant changes; `/cassandra:check` verifies the wiring. Keep it short.
- **No roadmap, or a stale one** → ask what we are working on now and what comes next, then
  `roadmap_add` / `roadmap_set` to match. Never invent goals the user did not confirm.
- **No project doc** → offer to create one with Claude Docs: the project's name as the title,
  sections for what it is, how it is built, where it stands, and what is next, filled from the
  code, CLAUDE.md, the roadmap and `project_recent`. Then `project_doc_add(slug=..., url=...,
  title=..., primary=true)`. If the Claude Docs tools are not available in this session, say so and
  skip it.
- **No dev tools recorded** → only matters if the project has one. Look for a small web server
  under `tools/` (a tuner, a viewer). If there is one, check what address it listens on: it should
  listen on this machine's Tailscale address and on localhost, never `0.0.0.0` and not localhost
  alone. Offer to fix the bind if needed, then `project_tool_add(slug=..., name=..., port=...,
  path=<the script that starts it>, description=...)`.
- **Generated images missing** → if images for this project were generated in a session, they
  belong in the art kit at `~/assets/projects/<slug>/` with their `.json` sidecar; they sync to the
  project's Images tab from there. Offer to move any that were saved loose in the repo, keeping
  in the repo only what the game uses.
- **Transcripts not arriving / sync failing** → show the user `systemctl --user status
  cassandra-client` and its recent log; do not try to fix the client from here.

4. After applying fixes, run `project_check` once more and show the result.
