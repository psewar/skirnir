---
status: proposed
date: 2026-12-07
decision-makers: maintainer (asked for the redesign; drafted by Claude while the maintainer was away)
---

# The control UI is a start page with deep links

> Design: [design/control-ui.md](../../design/control-ui.md). Related: [ADR-0164](0164-the-control-ui-builds-its-markup-from-dom-nodes.md)
> (markup from DOM nodes), [ADR-0165](0165-the-control-ui-saves-configuration-changes-from-one-bar.md) (one save bar),
> [ADR-0153](0153-the-router-can-run-behind-a-reverse-proxy-on-one-loopback-port.md) and
> [ADR-0157](0157-the-router-can-run-under-a-base-path-behind-a-proxy.md) (proxy prefix and base path).

## Context and Problem Statement

The control UI had six tabs. Its overview put problems, memory service tiles and fifteen charts before the node table
and the queue; several figures appeared twice; a node's runtime state (overview) and its registration, policy and updates
(Agents tab) lived apart; nothing linked to anything, and the address held only the tab. The maintainer asked that
every place one wants to reach is a few clicks away, and that the start page shows the key figures for live operation
at once, with links to the details instead of the details themselves.

## Decision Drivers

* The first question during live operation (is everything working, does something need me) is answered without
  scrolling, also on a phone.
* From any figure or problem to its details or to where one acts: one click; to any place in the UI: at most two.
* A detail can be addressed, bookmarked and sent as a link.
* The UI works unchanged at the port's root, under a proxy prefix and under a base path.
* No new endpoint, no server-side rendering, no build step, no dependency; the same three files.

## Considered Options

* **A start page with key figures, one view per object, and addresses as URL fragments** (`#node/<name>`,
  `#role/<name>`, `#client/<name>`, `#model/<name>`, `#problem/<code>`, `#decisions?q=…`).
* **Path routes** (`/control/node/big`) with the History API. Rejected: the server would have to answer every such path
  with the page, under every prefix and base path, and a reload or bookmark would depend on that; relative requests
  from a deeper path would resolve against the wrong folder.
* **Keep the tabs, reorder the overview, add anchors.** Rejected: it fixes the order but not the split of a node over two
  tabs, and anchors inside a tab do not address an object whose content is rendered from data.
* **A configurable dashboard** (operator picks the tiles). Rejected for now: one operator, one set of key figures; the
  cost (layout state, editing UI) buys little.

## Decision Outcome

Chosen option: "a start page with key figures, one view per object, addresses as fragments", because it meets every
driver with client-side code only.

* Sections: Overview, Nodes (with Updates), Roles (with Try it), Clients, Models, Cloud, Traffic, Decisions, Settings,
  System; Problems reached from the start page. The route table is in the design document.
* The start page shows an attention band (problems, agents waiting for approval), five key figure cards (requests,
  errors, cloud, updates, memory), a card per node and the recent events, each a link.
* A node has one view (`#node/<name>`) that joins `/admin/state` (by name) and `/admin/nodes` (registry by
  fingerprint, matched by name): runtime state, agent facts, policy, updates and actions.
* Routes are fragments with names through `encodeURIComponent`; every link is relative; requests keep using the page's
  folder. The previous tab fragments map to their new sections.

### Consequences

* Good, because the key figures fit one screen and every one of them leads to its details in one click.
* Good, because a problem, a node or a pre-filtered decision log can be sent as a link that opens exactly there.
* Good, because nothing on the server changes: the fragment never reaches it, so prefixes and base paths need no
  handling.
* Bad, because the page now has more views to keep consistent; one rendering helper per object (node card, problem line)
  is reused wherever the object appears.
* Bad, because a node name is not unique in the registry while an agent waits for approval; the node view shows every
  registry entry with that name.
* Neutral: the charts moved from the start page to *Traffic*; nothing was removed.

### Confirmation

`test/selftest_browser.py` checks that the routes the design document names are handled, that links are built only by
the route helper, and that the previous tab fragments are mapped. In a browser against `test/dev_env.py`: every route,
every link on the start page, the previous fragments, at 1400 px and 375 px, light and dark, without a CSP violation.
