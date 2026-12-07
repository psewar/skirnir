---
status: proposed
date: 2026-12-07
decision-makers: maintainer (asked for the redesign; drafted by Claude while the maintainer was away)
---

# The control UI builds its markup from DOM nodes

> Builds on [ADR-0128](0128-the-control-ui-runs-no-inline-script.md) and
> [ADR-0130](0130-the-control-ui-uses-no-inline-style.md), whose policy and named actions stay. Design:
> [design/control-ui.md](../../design/control-ui.md#security-tm-03). Threat: TM-03.

## Context and Problem Statement

The control UI built every view as an HTML string and passed every value through `esc()`. Names and messages in those
strings come from agents (host facts, model names, update messages), nodes (Ollama model lists), clients (names, notes)
and the router's own records of them. Since ADR-0128 and ADR-0130 injected markup cannot run script or carry style, but
one missed `esc()` still lets a crafted name add elements to the operator's page: a fake button or link, a hidden or
forged warning, a misleading form. The redesign rewrites every view, which is the moment to remove the string path
instead of auditing hundreds of new interpolations.

## Decision Drivers

* A value from an agent, node or client can never become markup, whatever it contains, without relying on every call
  site remembering an escape.
* The rule is checkable by a static test.
* No framework, no build step, no dependency; the CSP stays as it is.

## Considered Options

* **Build elements with DOM calls**: a small helper `h(tag, attributes, ...children)` creates the element, sets each
  attribute by name and turns every child string into a text node; no HTML parsing of data anywhere.
* **Keep HTML strings with `esc()`.** Rejected: safe only as long as every interpolation is escaped, and the static test
  can only check the helper, not that it was used.
* **Tagged template literals that escape automatically.** Rejected: still a string parsed as HTML, with escaping rules
  per context (attribute, URL) that a small helper gets wrong easily; the Trusted Types API would need a policy and is
  not available in every browser the operator uses.
* **A UI framework.** Rejected: a dependency and a build step for a page of this size, against ADR-0128's drivers.

## Decision Outcome

Chosen option: "build elements with DOM calls", because it removes the HTML parser from the data path entirely.

* `h()` creates every element of the views; attribute values are set with `setAttribute` (or the element's property for
  `value`, `checked`, `disabled`), children are appended as nodes or text nodes.
* `ui.js` assigns no `innerHTML`, `outerHTML` or `insertAdjacentHTML`, calls no `document.write`, sets no `style`
  attribute and no `on…` attribute; views are replaced with `replaceChildren`.
* Links are built only by the route helper from route parts encoded with `encodeURIComponent`; no `href` takes a value
  as a whole, so no `javascript:` or foreign URL can be formed from data.
* Actions stay named as in ADR-0128: `h()` writes the action name to `data-click`, `data-change` or `data-input` and its
  arguments as JSON to `data-args` through `dataset` (no HTML escaping needed, the value never passes the parser); the one
  capturing listener per event type calls only the actions listed in `ACTIONS`.

### Consequences

* Good, because a crafted name, model, note or message renders as the text it is.
* Good, because the static test checks the absence of the string path, not the discipline of every call site.
* Bad, because building views in code is longer than a template string; `h()` keeps it readable.
* Neutral: the one place that showed markup from a translation (the hint under a new client secret) is now plain text.

### Confirmation

`test/selftest_browser.py`: no `innerHTML`, `outerHTML`, `insertAdjacentHTML` or `document.write` in `ui.js`, no
`setAttribute` of `style`, `on…`, `href` or `src` outside the route helper; every action named in `ui.html` and `ui.js`
exists in `ACTIONS` and every action is named; nothing is evaluated as code. In a browser against `test/dev_env.py`
with an agent and a client whose names and notes contain markup (`<img src=x>`, `<b>`): the text is shown literally, no
element is created, no CSP violation is reported.
