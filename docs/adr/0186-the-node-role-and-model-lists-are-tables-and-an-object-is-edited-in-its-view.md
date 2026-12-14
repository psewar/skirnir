---
status: proposed
date: 2026-12-13
decision-makers: maintainer (asked to review the control UI for places that work as poorly as the former client cards and to rework them; drafted by Claude)
---

# The node, role and model lists are tables, and an object is edited in its own view

> Design: [design/control-ui.md](../../design/control-ui.md#detail-views). Extends
> [ADR-0178](0178-the-client-list-is-a-table-and-a-client-is-edited-in-its-view.md) (client table, client view) to the
> other lists of the control UI. Related: [ADR-0163](0163-the-control-ui-is-a-start-page-with-deep-links.md) (one object,
> one view), [ADR-0165](0165-the-control-ui-saves-configuration-changes-from-one-bar.md) (one save bar).

## Context and Problem Statement

ADR-0178 turned the client cards into a table and moved the editors into the client's view. Three other sections still
had the shape that made the client cards hard to use:

* **Nodes** (`#nodes`) showed one card per node, the same card as on the start page. Every node has the same properties
  (state, GPU and VRAM, loaded models, requests, agent), so comparing them meant reading card by card.
* **Roles** (`#roles`) showed every role as a full tier editor, one below the other. With a handful of roles the page was
  several screens long, and the question asked most often (which tier serves this role now?) was answered nowhere;
  `#role/<name>` only scrolled the stack to one editor.
* **Models** (`#models`) was a table already, but its cells held price and context inputs and the *Measure* and
  *Benchmark* buttons, so a row was a summary and an editor at once, and `#model/<name>` only scrolled to the row. Which
  roles use a model was not shown at all.

## Decision Drivers

* One object, one view (ADR-0163): editing or acting on an object should not happen in the middle of the others.
* The lists are for comparing; the same columns for every object.
* The same layout rules as the client table (ADR-0178): phone width without horizontal scrolling, every value as text.
* No new endpoint and no change to the saved configuration.

## Considered Options

* **Read-only tables at `#nodes`, `#roles` and `#models`; the editors and actions in `#node/<name>`, `#role/<name>` and
  `#model/<name>`.**
* **Keep the current sections.** Rejected for the reasons above.
* **Tables with inline editors.** Rejected as in ADR-0178: a tier list or a price pair makes a row as tall as a card and
  hard to scan.
* **Also turn the start page's node cards into a table.** Rejected: the start page is for the glance (ADR-0163); a card
  per node with its VRAM bar is the summary there, and the start page links to the node table.

## Decision Outcome

Chosen option: "read-only tables, the editors and actions in the object's view".

* **Nodes:** one row per node, ordered by name, columns node (name, state, flags, GPU name, busy reason), GPU & VRAM
  (utilisation, the VRAM bar, free of total and foreign use), loaded models (with memory and any part in system RAM),
  requests (running of limit, waiting) and agent (version, connected, a pending update). A node with an open breaker, a
  GPU guard problem or offline is marked at the start of its row. Agents waiting for approval keep their cards above the
  table, because each needs an action. Policy, facts and actions stay in `#node/<name>`, as before.
* **Roles:** one row per role, columns role (with ● for unsaved changes), tiers (model, context and busy_ok in order,
  with the reach marks ☁ ↻ ✕), ready now (the first tier a node or a cloud provider can serve now, by the same reach the
  editor marks; else "after switching" or "no node"), priority, warm first and experiments (canary, shadow). The tier
  editor of one role is `#role/<name>`; its edits go to the one save bar. Adding a role opens its view; deleting one
  returns to the list.
* **Models:** one row per model, columns model (with ● for unsaved changes and a running measurement), weights, context
  cost, VRAM need, source, speed, capabilities, nodes and roles (which tier of which role names it). `#model/<name>`
  shows where the model runs and is loaded, its roles, capabilities and speed per node, and, for a local model, its VRAM
  need with *Measure* and *Benchmark*; for a cloud model its provider, price and context editors and the removal of a
  model added in the UI. The form for a new cloud model stays in the list section.
* All three tables use the client table's markup (`ctable`, a `data-label` per cell), so at phone width each row
  becomes label: value lines.

### Consequences

* Good, because nodes, roles and models can be compared at a glance; the roles section shows whether every role can be
  served now without opening anything.
* Good, because every object of the control UI now has a view that holds everything about it.
* Bad, because changing a role's tiers or a cloud model's price takes one click more (open it first), and editing several
  roles means switching between their views; the save bar still collects all pending changes in one save.
* Neutral: the API, the saved configuration and the actions are unchanged.

### Confirmation

`test/selftest_browser.py` (`test_nodes_roles_and_models_are_compared_in_tables_and_acted_on_in_their_views`): `#node`,
`#role` and `#model` have their own view functions; the list views build a `ctable`; the row functions build one keyed
row per object with no input, select, button or action; every column has a cell; the role view holds the tier editor and
the model view the measure, benchmark and price actions. In a browser against the local development router: compare
the three lists, open a node, a role and a model, edit a tier (● in the list, count in the save bar), save, measure and
benchmark, edit a cloud price, a name that does not exist, both themes, both languages, desktop and 375 px without
horizontal scrolling.
