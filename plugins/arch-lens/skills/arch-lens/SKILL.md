---
name: arch-lens
description: Generate the Arch Lens page for the current branch — call-graph flows and data-model changes — and report its layer violations and how it differs from its plan (unplanned and missing files). Use when the user asks for an architecture view, diagram or "arch lens" of a branch or PR, when a design plan is ready for sign-off (plan-only view), or after implementing a planned change (as-built view to compare against the plan).
---

# Arch Lens

The page is **generated, never drawn**: every flow and table comes from the code or
from the plan. Do not hand-edit the HTML or invent steps; if the picture is wrong, fix the
config (`arch-lens.toml`) or the plan and regenerate.

## Run it

The generator is the `arch_lens` package at the root of this plugin, two directories above
this skill's base directory. From the repository being analysed:

```bash
PYTHONPATH="<plugin root>" python3 -m arch_lens [options]
# or, when installed with pip:  arch-lens [options]
```

Python 3.11+, stdlib only. TypeScript extraction also needs `node` and the workspace's own
`typescript` package (it is never installed by arch-lens).

| Moment | Command |
|---|---|
| Plan ready, no code yet | `--plan docs/plans/<slug>.md --plan-only` |
| Code written | `--plan docs/plans/<slug>.md` |
| Any branch, no plan | no flags |

Also: `--slug <name>` sets the title and file name; `--sketch "Title=file.svg"` (repeatable)
adds a hand-made SVG in its own tab, labelled as hand-made. Use it only for a drawing the
user asked for or already has; it does not replace a generated view.

The output goes to `.arch-lens/<slug>.html`; stdout lists every layer
**violation** and every **unplanned** and **missing** file, deletions included, plus data-model warnings (models
changed without a migration, two alembic heads) and any flow left out by `max_flows`. The page does not show the violations or the plan comparison, so report them to the user: an unplanned file is scope the
plan did not declare, a missing one is a planned piece that was never built.

## Someone else's branch or PR

Do not switch the user's checkout. Use a worktree and name the base the PR targets:

```bash
git fetch origin <branch>
git worktree add --detach <temp dir> FETCH_HEAD
cd <temp dir> && PYTHONPATH="<plugin root>" python3 -m arch_lens --base origin/<target> --slug <name> --out <where the user wants it>
git worktree remove <temp dir>
```

If the branch has no `arch-lens.toml`, pass the one from the user's checkout with `--config`.

## First run in a repository

Without `arch-lens.toml` nothing is extracted. Write one by reading the codebase, not by
guessing: `arch-lens.example.toml` next to this plugin's README documents every key.

1. `[[layers]]`: one entry per architectural layer, top (entrypoints) to bottom (storage),
   with path globs and a `rank`. A dependency pointing to a lower rank is a violation.
   Leave `rank` out for a layer that legitimately goes both ways (task queues).
2. `[python]` `root` and `packages`, or `[typescript]` `root` and `src_dir`.
3. `[python.flows]`: the decorators and paths that mark entrypoints in this framework, and
   `[[python.flows.http_targets]]` to name the systems behind HTTP calls.
4. Generate once and look at the result: participants in an `other` box mean a layer glob is
   missing; a flood of violations usually means the ranks are in the wrong order.

## Plans

The plan format is in `docs/plan-format.md` of this plugin: a **Changes by layer** table
of backticked paths, mermaid `sequenceDiagram` blocks for the planned flows, and ORM classes
in python blocks for the Data model tab.

## Publishing

The page is a single self-contained HTML file (it loads mermaid and fonts from CDNs). When
the host offers an artifact or page-publishing tool, publish the file with it and give the
user the link; otherwise give the path.
