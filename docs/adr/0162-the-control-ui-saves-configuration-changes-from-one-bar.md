---
status: proposed
date: 2026-12-07
decision-makers: maintainer (asked for the redesign; drafted by Claude while the maintainer was away)
---

# The control UI saves configuration changes from one bar and confirms actions in the page

> Design: [design/control-ui.md](../../design/control-ui.md#changing-things). Related:
> [ADR-0160](0160-the-control-ui-is-a-start-page-with-deep-links.md) (start page and deep links).

## Context and Problem Statement

Configuration edits (roles, clients' settings, model catalog, settings) are collected in the browser and saved with one
`PUT /admin/config` that carries all of them. The previous UI had a *Save & go live* button on each of four tabs, and
each saved everything pending on all four; a dot on a tab was the only hint that another tab's edits would go live too.
Immediate actions (approve, revoke, updates, secrets) asked with `window.confirm()`, which cannot be styled, names no
action on its button and is suppressed by some browsers after repeated dialogs; errors of node actions used `alert()`,
and results of measure, benchmark and updates were written into another tab's message line where the operator could
not see them.

## Decision Drivers

* What goes live with a save is visible before the click.
* One save, one place; editing a value back to what is stored is not a pending change.
* Every action that changes live behaviour or cannot be undone says what it does and asks first.
* Every outcome is shown where the operator is.

## Considered Options

* **One save bar for all pending configuration changes, a confirmation dialog in the page, one notice area.**
* **Save per section** (each section sends only its own part). Rejected: the endpoint applies a whole configuration
  atomically and reloads the router once; partial saves would multiply reloads and could leave roles referring to a
  catalog entry that another section has not saved yet.
* **Keep a save button per tab with a warning of other tabs' changes.** Rejected: four buttons that do the same thing
  remain confusing, however they are labelled.
* **Keep `window.confirm()`.** Rejected for the reasons above.

## Decision Outcome

Chosen option: "one save bar, a dialog in the page, one notice area".

* The save bar appears at the bottom of the window as soon as anything is pending. It lists the pending areas with
  counts (each a link to the area), *Discard* (asks first) and *Save & go live*. It is the only save button. Pending
  changes are found by comparing with the configuration as loaded.
* Leaving the page with pending changes (also through the language switch, which reloads) asks first (`beforeunload`).
* The confirmation dialog is a `<dialog>` in `ui.html`: title with action and object, the consequence in one or two
  sentences, *Cancel* focused, the confirm button labelled with the verb. Escape cancels; focus returns to where it was.
* Outcomes appear in one notice area at the bottom (`role="status"`, errors `role="alert"`).

### Consequences

* Good, because what a save sends is visible and reachable before the click, from every section.
* Good, because confirmations name their effect and look like the rest of the page in both themes.
* Bad, because the bar covers a strip of the page while changes are pending; the page leaves room for it.
* Neutral: what is saved and how (one `PUT /admin/config`) is unchanged.

### Confirmation

`test/selftest_browser.py`: `ui.js` calls neither `confirm(` nor `alert(` as functions of the window, the page has the
dialog and the notice area, and there is exactly one element naming the `save` action. In a browser against
`test/dev_env.py`: edits in roles, clients, models and settings counted in the bar, editing back clears the count, discard
restores, save applies all, each confirmation cancels and confirms as labelled.
