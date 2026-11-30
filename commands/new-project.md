---
description: Start a new project — folder, private GitHub repo, Cassandra project, roadmap and Claude Doc
argument-hint: <project name> [what it is]
---

Create a new project. The user said: $ARGUMENTS

If that is empty, ask what the project is called and what it is, in a sentence, and stop until
they answer.

## 1. Confirm the plan — one message, then wait

Propose, and ask the user to confirm or change, in one message:

- **Name**: as they said it.
- **Folder**: `~/Desktop/<Name-With-Dashes>` (dashes, no spaces — a space breaks the Remote Control
  service name). If that folder exists and is not empty, say so and ask.
- **GitHub repo**: `<Name-With-Dashes>`, **private**, on the account `gh` is logged into.
- **Description**: one or two sentences, from what they said.
- **First roadmap steps**: two or three concrete first steps you suggest from the description.

Do nothing until they confirm.

## 2. Create it

Run these in order and stop at the first failure, saying what failed:

1. `mkdir -p <folder>` and `git -C <folder> init -b main`.
2. `project_new(name=..., description=..., path=<folder>)` — registers the project, links the
   folder so its transcripts file themselves, and writes `.claude/cassandra.json`, `.mcp.json`,
   `CLAUDE.md` (with the Cassandra section) and `.gitignore`.
3. Commit those: `git -C <folder> add -A && git -C <folder> commit -m "Start <Name>"`.
4. `gh repo create <repo> --private --source <folder> --remote origin --push`.
5. `project_set_repo(slug=..., url=<the remote>)` so Cassandra records it.
6. `roadmap_add` for each first step the user confirmed.
7. **The project doc.** Create a Claude Doc titled `<Name>` with sections: *What it is*, *How it's
   built*, *Where it stands*, *What's next* — filled from the description and the confirmed steps;
   short is fine, it grows with the project. Then `project_doc_add(slug=..., url=..., title=<Name>,
   primary=true)`. This is the living doc: later sessions update it as the project grows. If the
   Claude Docs tools are not available in this session, say so and skip this step.

## 3. Prove it

Run `project_check(path=<folder>)` and show the result. Then tell the user, briefly:

- the folder, the repo URL, the project page (`/projects/<slug>` on the panel), and the doc link;
- to start working there, open a session in that folder. On bazzite, a phone-reachable session for
  it is one command: `systemctl --user enable --now claude-rc@<Folder-Name>` — but the folder has to
  be trusted first, by running `claude` in it once.
- that they can mark it **Focus** on the project page to get its morning brief.
