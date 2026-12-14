---
name: pixel-art
description: Generate or edit game art with Retro Diffusion in a standard, reproducible way for any of the user's projects, using the shared art kit at ~/assets (per-project STYLE.md, workflows, palettes, sidecars). Use when the user asks to generate sprites, trees, plants, tiles, items, clouds, characters or other pixel art, wants to try or save a style/prompt, or starts an art session or pivots to art in a project.
---

# Pixel art with Retro Diffusion

All art goes through the **art kit at `~/assets`**. It is where prompts, seeds and
lessons are saved so that every session matches the ones before it. The kit is the
source of truth; this skill is how to use it.

## 1. Load the context (every time, before spending anything)

0. If `~/assets` does not exist on this machine, say so and stop: the kit lives on
   bazzite (and the Mac, if it has been copied there). Do not generate without it,
   since nothing would be recorded.
1. Read `~/assets/CLAUDE.md` (kit rules) and `~/assets/docs/retro-diffusion.md`
   (measured API behaviour: sizes, prices, lost-image bugs, prompting).
2. Work out the project: the current repo's name, or ask. Look in
   `~/assets/projects/<project>/` and read **`STYLE.md`** in full, plus `workflows/*.json`.
   Look at a few images in `references/` and `sprites/` so you know the target look.
3. If the project has no folder yet, create one like `projects/pixelcraft/`
   (`project.json`, `STYLE.md`, `workflows/`, `palettes/`, `references/`, `sprites/`),
   copy the project's existing art into `references/`, and ask the user for the
   prompts/seeds/styles behind it (web-UI "API code" snippets are ideal) to record as
   proven recipes.
4. Check the balance (`mcp__retro-diffusion__get_balance`) and tell the user what you
   found: the project's settled style, its proven recipes, open questions.

**Never re-derive what STYLE.md already settles.** A project's proven recipe beats the
kit's general rules; if they disagree, follow the project and note it.

## 2. Generate

Prefer the kit script, because it writes the sidecar (the saved prompt) and survives
slow jobs:

```bash
cd ~/assets && python3 tools/rd-generate.py --project <p> --category <c> --slug <name> \
  --style <style> --width W --height H --count N --seed <n> --prompt "…" [--palette …] [--remove-bg]
```

- Run `--dry-run` first (free) and say the price. Ask before a batch over ~$0.50.
- Run real generations with `run_in_background` and no outer `timeout`; collect a stalled
  job with `--resume <task_id>` (`--pending` lists them).
- **Always a seed.** Vary one thing at a time against a fixed seed when testing a phrase.
- Old-tier styles (`rd_fast__*`, `rd_plus__*`) are API-only and still work. The MCP
  selector lists rd_fast styles under internal ids such as `game_asset:rd_flux`; both
  spellings are accepted.
- The MCP tools (`mcp__retro-diffusion__*`) are for discovery and one-off work:
  `list_available_styles`, `get_style_usage`, estimates, `run_edit_tool`
  (background_remover, palette_converter, k_centroid_downscale…), `fix_pixel_art`,
  animation jobs. If you generate through the MCP instead of the script, download the
  image into `projects/<p>/sprites/<category>/<slug>.png` and write a matching
  `<slug>.json` sidecar yourself (style, size, seed, prompt, palette, flags, request_id).
- Prompt expansion: the kit says turn it off (`--no-expand`) for consistency; the MCP says
  leave it on. Follow the project's STYLE.md; if it is silent, leave it on and note it.

## 3. Look, then save

- Read every generated PNG and show the user (a contact sheet in the scratchpad at 2–3x
  nearest-neighbour, next to a reference, is the quickest way).
- Keepers stay in `~/assets/projects/<p>/sprites/` with their sidecars. Only on the
  user's approval, cut/crop/export into the game repo following the project's export
  notes (the workflow's `export.game_path`).
- Rejects can stay in `sprites/` — they are evidence; mention them in the findings.

## 4. Write it down (what makes the kit worth having)

Before finishing, add to `projects/<p>/STYLE.md` → *Findings log*: the phrase or setting,
the seed, and **what it did** (good and bad). Promote a recipe the user liked into the
"Proven recipes" section or a `workflows/*.json`. Findings about the API itself go in
`~/assets/docs/retro-diffusion.md`.
