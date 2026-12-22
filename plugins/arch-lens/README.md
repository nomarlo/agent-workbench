# arch-lens

*Part of [agent-workbench](../../README.md).*

**A generated architecture view of one git branch, set against the plan it was built from.**

Hand-drawn architecture diagrams go stale the day they are drawn, and they show what the
author thinks the code does. arch-lens draws the diagrams *from* the code: the flows that
reach what a branch changed, and the tables it changes. It also compares the branch with
the plan written before the code, and reports what was built without being planned, what was
planned but never built, and which imports break the layer order.

![Flows: a sequence diagram from the nightly job through the service to the database and the gateway](docs/images/flows.png)

It is also a **Claude Code plugin**. The part worth borrowing may be the workflow rather
than the tool: an agent generates the view at design sign-off from the plan alone,
generates it again from the code when the work is done, and reports every unplanned or
missing file.

> This repository is a generalised extraction of an internal tool, published as a working
> example to adapt, not as a product. Fork it and bend it to your codebase.

## What the page shows

| Tab | Where it comes from |
|---|---|
| **Flows** | Sequence diagrams walked from entrypoints (HTTP routes, queue consumers, commands) through the call graph, across interfaces to their implementation, showing database queries, enqueues and outbound HTTP calls (`POST host/path`) with their payload keys. The plan's own sequence diagrams appear next to them. |
| **Data model** | The tables a branch changes, column by column against the merge-base, and the operations of each migration it adds (SQLAlchemy and alembic). A plan's ORM classes are compared too. |
| **Sketches** | Only with `--sketch`: hand-made SVGs next to the generated views, labelled as drawn by hand. |
| **Overview** | A stable, hand-maintained C4 map of the system, from the config. |

Every diagram zooms (buttons, ctrl/⌘ + wheel, Fit) and pans by dragging.

## What it reports

The plan comparison and the layer check are text, printed by every run and kept in `--json`:

```
[arch-lens] changed files 14 · flows 5 (+1 planned) · layer violations 1
  violation  backend/shop/orders/models.py -> backend/shop/orders/services.py (models -> services): REFUND_WINDOW_DAYS
[arch-lens] plan overlay: 1 unplanned, 1 missing, 1 deleted as planned
  unplanned  backend/shop/orders/money.py
  missing    backend/shop/orders/emails.py
  deleted    backend/shop/payments/manual_refunds.py
```

<p>
<img src="docs/images/plan-only.png" alt="Plan-only view: the flow a plan draws, before any code exists" width="49%">
<img src="docs/images/data-model.png" alt="Data model: the changed columns of two tables and the operations of the migration" width="49%">
</p>

## Live examples

**https://nomarlo.github.io/agent-workbench/arch-lens/**: [as-built](https://nomarlo.github.io/agent-workbench/arch-lens/examples/add-refunds.html)
and [plan only](https://nomarlo.github.io/agent-workbench/arch-lens/examples/add-refunds-plan-only.html).
Both are regenerated from the current code on every push to `main`.

## Try it on the example

```bash
git clone https://github.com/nomarlo/agent-workbench && cd agent-workbench/plugins/arch-lens
python3 examples/build_demo.py          # builds a throwaway git repo, writes examples/shop/output/
open examples/shop/output/add-refunds.html
```

The example is a toy shop: a layered Python backend and a TypeScript web client, plus a
"refunds" feature branch with a plan. The branch has three planted problems for
arch-lens to find: a model that imports from the service layer (a layer violation), a helper file the
plan never mentions (unplanned), and an email module the plan promised but nobody wrote
(missing). It also has what the flows and the data model need to show something: a nightly
job that reaches the database through an interface, and a migration. The generated pages are also committed in
[`examples/shop/output/`](examples/shop/output/).

## Use it on your repository

Requirements: Python 3.11+ (stdlib only) and git. TypeScript extraction also needs node
and the workspace's own `typescript` package; arch-lens never installs anything into the
analysed project.

```bash
pip install "git+https://github.com/nomarlo/agent-workbench#subdirectory=plugins/arch-lens"
cp arch-lens.example.toml /path/to/your/repo/arch-lens.toml   # then edit it
cd /path/to/your/repo

arch-lens                                          # the branch vs its merge-base
arch-lens --plan docs/plans/my-feature.md          # + the plan overlay
arch-lens --plan docs/plans/my-feature.md --plan-only   # before any code exists
arch-lens --sketch "The idea=docs/idea.svg"        # + a hand-made SVG (repeatable)
arch-lens --slug my-feature                        # page title and file name
```

The page lands in `.arch-lens/<slug>.html`: one self-contained file that loads mermaid and
fonts from CDNs and works offline otherwise.

**The config is the whole adaptation.** [`arch-lens.example.toml`](arch-lens.example.toml)
documents every key. In short:

- `[[layers]]`: path globs per layer, top to bottom, with a `rank` that sets the allowed
  dependency direction. A layer without a rank (a task queue that goes both ways) is
  exempt from the check.
- `[python]` / `[typescript]`: where the code lives and which packages are internal.
- `[python.flows]`: what counts as an entrypoint in your framework (decorators, file
  paths, method names), and which calls are database, queue or HTTP hops.
- `[data_model]`: where SQLAlchemy models and alembic revisions live.

The plan format (a file table, mermaid sequence diagrams, ORM classes) is in
[`docs/plan-format.md`](docs/plan-format.md).

## As a Claude Code plugin

```
/plugin marketplace add nomarlo/agent-workbench
/plugin install arch-lens@agent-workbench
```

The plugin adds an `arch-lens` skill: Claude runs the generator, reads the unplanned and
missing lists back to you, publishes the page when the host can, and writes an
`arch-lens.toml` for a repository that has none by reading its structure. See
[`skills/arch-lens/SKILL.md`](skills/arch-lens/SKILL.md).

The workflow it was built for:

1. **Design sign-off.** The plan exists and the code does not. `--plan-only` shows the
   plan's flows and tables, so the reviewer approves a shape rather than prose.
2. **Implementation.** Nothing to do.
3. **As-built.** `--plan` again on the finished branch. Every unplanned file is scope
   nobody agreed to, and every missing file is a promise that was not kept; both are
   reported, not silently absorbed. Layer violations are listed.

## How it works

```
extractors (per language)  ──►  model (schema/model.schema.json)  ──►  viewer (one HTML page)
```

- **Python** (`arch_lens/python_extractor.py`, `python_flows.py`): the stdlib `ast`,
  including relative imports. Flows follow calls across modules, methods of typed
  parameters and attributes, inherited methods, an abstract class to its implementation,
  and `.send()`-style enqueues or published messages to their consumer. ORM and
  HTTP-client calls are recognised by configurable markers.
- **Data model** (`arch_lens/data_model.py`): the same `ast`, over the models at the
  merge-base and now. Nothing is imported or run.
- **TypeScript** (`arch_lens/extractors/typescript/extract.js`): the compiler API and its
  type checker, so a call through an interface (`method.confirmRefund`) resolves to the
  interface member and then fans out to every implementation.
- **The viewer** knows nothing about languages; it renders the model.

Adding a language means writing one extractor that emits the model; see
[`docs/writing-an-extractor.md`](docs/writing-an-extractor.md).

## Limits, stated

- Python flows follow statically resolvable calls: a dependency is followed when its type is
  written down. An interface with several implementations is followed only when the branch
  changes some of them, and then through one, with a note naming the rest. Untyped
  injection, dynamic dispatch and framework indirections (a view handing off to a serializer's `save()`)
  need `method_entries` in the config or a hand-written flow (`--extra-flows`).
- Flows stop at a depth and a number of steps; the deepest calls are the first to go, and the
  page says so. It draws at most `max_flows` flows and names the ones left out.
- The data model reads SQLAlchemy declarative classes and alembic only, not Django models.
  Columns inherited from a mixin are not resolved, and a rename is a guess: one column
  dropped and one added with the same definition.
- The page has no component or class diagram. A generated one repeats the file list of the
  diff; when a feature needs that picture, draw it and add it with `--sketch`.
- The layer check covers the imports of the changed Python files and the resolved calls of
  the TypeScript ones, not the whole repository.

## Development

```bash
python3 -m unittest discover tests      # end to end on the example; TS tests need npm
python3 examples/build_demo.py          # regenerate the committed example pages
```

## License

MIT, see [LICENSE](LICENSE).
