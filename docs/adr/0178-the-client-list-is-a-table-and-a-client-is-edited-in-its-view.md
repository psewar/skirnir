---
status: proposed
date: 2026-12-08
decision-makers: maintainer (asked whether a list would suit the clients better than cards, approved the proposal; drafted by Claude)
---

# The client list is a table, and a client is edited in its own view

> Design: [design/control-ui.md](../../design/control-ui.md#detail-views). Related:
> [ADR-0163](0163-the-control-ui-is-a-start-page-with-deep-links.md) (one object, one view),
> [ADR-0164](0164-the-control-ui-builds-its-markup-from-dom-nodes.md) (untrusted text stays text),
> [ADR-0165](0165-the-control-ui-saves-configuration-changes-from-one-bar.md) (one save bar).

## Context and Problem Statement

The *Clients* section showed one card per client, and each card held the client's statistics, identity, secret
buttons and all nine of its settings as editable rows. Every client has the same properties, so the cards repeated the
same labels, and comparing clients (which one may use the cloud, which one has a rate limit, which one was refused)
meant scrolling through cards of a dozen lines each. `#client/<name>` only scrolled the list to the card and marked it.

## Decision Drivers

* Clients have the same columns; comparing them is the main reason to open the section.
* One object, one view (ADR-0163): editing a client should not happen in the middle of the others.
* List-type settings (roles, model grants) do not fit into a table cell as editors.
* The page must stay usable at phone width without horizontal scrolling.
* What a table shows must not guess what an empty value means; the router knows that.

## Considered Options

* **A read-only table at `#clients`, the editors in the client's own view `#client/<name>`.**
* **Keep the cards.** Rejected for the reasons above.
* **An editable table** (inputs in the cells). Rejected: roles and model grants need a checkbox group or a list, which
  would make rows as tall as the cards were; a row that is both a summary and an editor is hard to scan.
* **A table at desktop width and the cards at phone width.** Rejected: two layouts of the same content to keep in step;
  stacking the table's cells as label: value lines gives the phone layout from the same markup.

## Decision Outcome

Chosen option: "a read-only table, the editors in the client view".

* `#clients` keeps the form for a new client and shows one row per client with the columns client (name, source,
  note, a ● for unsaved changes), identity, roles (and a model grant, a temporary grant ⏳), data class, cloud (and a
  monthly budget), limits, requests (forbidden, rate-limited) and last seen. The name links to the client view.
* The table shows what the router uses now: a value set in `config.yaml` or the UI, else the schema default. An empty
  value means something different per setting (unlimited, 4, the global default), so the cell says *default* and
  carries the router's own help text as its tooltip instead of repeating those numbers in the page. Unsaved edits show
  only as the ● in the name cell; their values are in the client view and the save bar.
* `#client/<name>` shows the client: a new secret once, identity, note, requests, last seen, a temporary grant, the
  buttons to renew the secret and to delete a client created in the UI, a link to its decisions, and its settings as
  editable rows. Edits go to the one save bar (ADR-0165). A router-internal client has no settings; a name that does
  not exist shows a "not found" line with a link back to the list.
* At phone width each row becomes a block of label: value lines; every cell carries its column name as `data-label`,
  which the style sheet shows in front of the value.

### Consequences

* Good, because clients can be compared at a glance, and the section is a fraction of its former height.
* Good, because a client's view holds everything about it, as nodes and roles already do.
* Bad, because changing a setting of a client takes one click more (open the client first).
* Neutral: the API, the saved configuration and the actions (create, renew, delete, copy) are unchanged.

### Confirmation

`test/selftest_browser.py` (`test_clients_are_compared_in_a_table_and_edited_in_their_view`): `#client` has its own view
function; neither the list nor its rows use the setting editors, and the client view does; every column has exactly one
cell, in order; each cell carries its column name, and the phone layout hides the header row and shows those names.
In a browser against the local development router: compare, open a client, edit a setting (● in the list, count in the
save bar), save, create a client (its view opens with the new secret), renew, delete, a name that does not exist, both
themes, both languages, desktop and 375 px without horizontal scrolling.
