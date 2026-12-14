# Control UI

> How the operator web UI on the control port is organised and why it looks the way it does. Decisions:
> [ADR-0163](../docs/adr/0163-the-control-ui-is-a-start-page-with-deep-links.md) (start page and deep links),
> [ADR-0164](../docs/adr/0164-the-control-ui-builds-its-markup-from-dom-nodes.md) (markup from DOM nodes, TM-03),
> [ADR-0165](../docs/adr/0165-the-control-ui-saves-configuration-changes-from-one-bar.md) (one save bar, confirmation
> in the page), [ADR-0178](../docs/adr/0178-the-client-list-is-a-table-and-a-client-is-edited-in-its-view.md) (client
> table, client view), [ADR-0186](../docs/adr/0186-the-node-role-and-model-lists-are-tables-and-an-object-is-edited-in-its-view.md)
> (node, role and model tables, their views). Earlier and still valid: [ADR-0128](../docs/adr/0128-the-control-ui-runs-no-inline-script.md) and
> [ADR-0130](../docs/adr/0130-the-control-ui-uses-no-inline-style.md) (no inline script or style),
> [ADR-0153](../docs/adr/0153-the-router-can-run-behind-a-reverse-proxy-on-one-loopback-port.md) and
> [ADR-0157](../docs/adr/0157-the-router-can-run-under-a-base-path-behind-a-proxy.md) (proxy prefix and base path).
> Code: `router/ui.html`, `router/ui.js`, `router/ui.css`. Operator guide: [docs/operations.md](../docs/operations.md#web-ui).

## Who uses it, and for what

One operator, three situations, in this order of frequency:

1. **A glance during live operation.** Is everything working? Does something need me? Which node is busy, what is
   loaded, is anything waiting, are we within the cloud budget? This must be answered by the start page without
   scrolling on a laptop screen, and on a phone.
2. **Diagnosis.** A problem shows up (in the UI, in Home Assistant, in `/metrics`): what is it about, and where do I
   act? Why did a request go to that node, why was a tier skipped, which node is slow? The way from a figure or a
   problem to its details is one click.
3. **Configuration.** Roles and tiers, clients and their secrets, the model catalog, runtime settings, node policy,
   agent and Ollama updates. Rare, deliberate, and every change that alters live behaviour is confirmed.

## The previous UI (router 0.49.0)

One page with six tabs; every tab's markup was built as HTML strings and re-rendered every 3 s.

| Tab | Content | Endpoints | Actions |
|---|---|---|---|
| Overview | problems; context gateway tiles; five live tiles and ten charts; node table; cloud providers; operations tiles (usage today, queue, scheduler, build); decision log with scope, filter, events-only | `GET /admin/state`, `/admin/problems`, `/admin/context`, `/admin/usage`, `/metrics` | decision scope, filter |
| Agents | agent update and Ollama update status lines; registry table with facts, baseline, a policy column of nine controls, approve/revoke/delete, update buttons | `GET /admin/nodes`, `/admin/agent-update`, `/admin/ollama-update` | approve, revoke, delete, policy fields, agent update, Ollama update, check Ollama version |
| Roles | tier editor per role (model, num_ctx, busy_ok, order, warm-first, priority, canary, shadow); *Try it*; load test | `PUT /admin/config`, `POST /admin/try`, `/admin/loadtest` | add/delete role and tier, move tier, save, try, load test |
| Clients | new client form; one card per client with stats, identity, its settings; secret rotation | `PUT /admin/config`, `POST /admin/clients/{name}/token` | add, delete, rotate secret, copy secret, settings, save |
| Model catalog | cloud model form; one row per model with weights, context cost, VRAM need, source, speed, capabilities, nodes | `PUT /admin/config`, `POST /admin/measure`, `/admin/bench` | add/remove cloud model, prices, context, measure, benchmark, save |
| Settings | every runtime setting by group with its config.yaml value and reset | `GET /admin/config`, `PUT /admin/config` | change, reset, save |

What an operator met there:

1. **The overview was overloaded and its order did not follow importance.** Problems came first, then memory service
   tiles and fifteen charts; the node table, the figure most often wanted, came after the charts, the queue and the
   cloud spend near the end.
2. **The same figure in several places.** GPU and VRAM per node in a live tile and in the node table; the queue in a live
   tile and in an operations tile; the cloud spend in an operations tile and in the provider table.
3. **One node, two tabs.** Runtime state (overview, keyed by name) and registration, facts, policy and updates (Agents,
   keyed by fingerprint) lived apart; from a problem about a node to its policy took a tab switch and a search.
4. **No links.** A problem named a node, role or provider in text only; node names, loaded models and roles linked
   nowhere. The tab was in the URL hash, nothing deeper.
5. **Four save buttons for one save.** Roles, Clients, Model catalog and Settings each had *Save & go live*, and each saved
   everything pending on all four tabs in one `PUT /admin/config`. A dot on the tab was the only hint that another tab's
   edits would go live with this click.
6. **Feedback in the wrong place.** Measure, benchmark and update results were written into the message line of the Roles
   tab, invisible from the Model catalog or Agents tab; node action errors used `alert()`.
7. **No stale or error state.** A failed refresh was dropped silently; the header clock just stopped. The context tiles
   showed raw service states, untranslated.
8. **Live re-rendering fought the operator.** Tables were rebuilt every 3 s: keyboard focus, text selection and a half
   typed value were lost (the registry skipped a refresh while focused, the others did not).
9. **Desktop and dark only.** Wide tables pushed the phone layout sideways; there was no light theme; state was often
   shown by colour alone; tabs had no tab semantics; charts had no text alternative.
10. **A static hint in the header** named an example host (`router.example.net`) that is not the installation's.
11. **Markup from strings.** All views were HTML strings with `esc()` on every value. The CSP (ADR-0128, ADR-0130) stops
    injected script and style, but one missed `esc()` still meant injected markup (a fake button, a hidden warning).

## Principles

* **Glance first, details one click away.** The start page holds key figures only; every figure is a link to the place
  that explains it or where one acts on it.
* **One home per fact.** Each fact has one view where it lives in full; the start page summarises and links to it.
* **One object, one view.** A node, role, client, model or problem has an address; everything about it is there.
* **Live data never disturbs input.** Refreshing does not move focus, reset a field being edited or jump the page.
* **Say what changes before it changes.** Every action that alters live behaviour names its effect and asks first;
  every outcome is reported where the operator is.
* **Untrusted text stays text.** Names and messages from agents, nodes and clients are never parsed as markup.

## Information architecture and navigation

A top bar with the sections below, always visible (a horizontally scrollable strip at phone width). The active
section carries `aria-current="page"`; a badge shows what needs attention (active problems on *Overview*, agents
waiting for approval on *Nodes*, unsaved changes on the section that holds them).

| Section | Route | Lives here |
|---|---|---|
| Overview | `#overview` | start page (below) |
| Nodes | `#nodes`, `#node/<name>`, `#updates` | runtime state, registration, facts, policy, actions per node; agent and Ollama update rollout |
| Roles | `#roles`, `#role/<name>`, `#try` | tier editor; *Try it* and the load test |
| Clients | `#clients`, `#client/<name>` | clients, identities, secrets, per-client settings and statistics |
| Models | `#models`, `#model/<name>` | catalog, VRAM need, speed, capabilities, measure and benchmark, cloud models and prices |
| Cloud | `#cloud` | providers, spend against budget, breaker, data class ceilings |
| Traffic | `#traffic` | live tiles and charts from `/metrics` and `/admin/usage` |
| Decisions | `#decisions` | the decision and event log with scope and filter |
| Settings | `#settings`, `#settings/<group>` | every runtime setting with its config.yaml value, filter by name |
| System | `#system` | context gateway and memory, operations (usage today, scheduler, admission, breaker), build and supply chain, TLS and client authentication |
| (Problems) | `#problems`, `#problem/<code>` | every active problem with where to act; reached from the start page and the *Overview* badge |

Sub-views (*Updates* under Nodes, *Try it* under Roles) are links in the section's header, so they are two clicks from
anywhere and one from their section.

## Start page

Top to bottom, in the order an operator asks:

1. **Attention band** — only what needs the operator now, each line a link:
   * active problems, critical first, with their message in the UI language → `#problem/<code>` (and the node, role or
     provider named in it → its own view);
   * agents waiting for approval → `#node/<name>`, where the facts and fingerprint are visible before approving;
   * a calm "All clear" line when there is nothing, so an empty band is never ambiguous.
2. **Key figures**, one card each, every card a link:

   | Card | Shows | Source | Link |
   |---|---|---|---|
   | Requests | running and waiting now, requests/min, response tokens/s, a 10-minute sparkline | `/admin/state` (inflight, admission), `/metrics` (`requests_total`, `tokens_total`) | `#traffic` |
   | Errors | error share in the last 30 s, errors today of requests today | `/metrics` (`requests_total{outcome}`), `usage_today` | `#decisions?events=1` |
   | Cloud | spend this month against the summed budget, the fullest provider | `/admin/state` `cloud` | `#cloud` |
   | Updates | staged agent version and nodes still to update; latest Ollama, nodes pending, a held rollout | `/admin/agent-update`, `/admin/ollama-update`, `/admin/nodes` | `#updates` |
   | Memory | outbox state, open jobs, age of the oldest, writes held for review, stuck deletions | `/admin/context` | `#system` |

3. **Nodes** — one card per node in a stable order (by name, so cards do not jump): state as a word and a colour
   (free, busy, offline, quiet, asleep, draining, waiting for approval), GPU utilisation, a VRAM bar split into loaded
   models, foreign use and free, the loaded models with their memory (and any part in system RAM), running/limit and
   waiting requests. The card links to `#node/<name>`, each model to `#model/<name>`.
4. **Recent events** — the last few events that are not plain routes (no node, breaker, queue timeouts, updates, GPU
   guard) → `#decisions?events=1`.

Deliberately not on the start page: the fifteen charts (→ *Traffic*), the full decision log (→ *Decisions*), scheduler
and build details (→ *System*), anything editable.

## Detail views

Every list of objects is a table that only shows, one row per object, and every object has its own view where it is
edited and acted on (ADR-0178 for clients, ADR-0186 for nodes, roles and models). The tables share one markup
(`ctable`, a `data-label` per cell), so at phone width each row becomes label: value lines.

* **Nodes** (`#nodes`): agents waiting for approval as cards (each needs an action), then a table with one row per node
  in the order of its name: node (name, state, flags, GPU name, busy reason), GPU & VRAM (utilisation, VRAM bar, free of
  total, foreign use), loaded models (memory, any part in system RAM), requests (running of limit, waiting) and agent
  (version, connected, pending update). An offline node, an open breaker or a GPU guard problem marks the start of the
  row. Revoked agents below. The name links to the node's view.
* **Node** (`#node/<name>`): status with busy reason, breaker, GPU guard, quiet, sleep; loaded models with memory and RAM
  spill (a model partly in system RAM also shows its VRAM/RAM split from `loaded_memory`, ADR-0161); the Ollama child's
  settings (`ollama_env`, ADR-0162) and the notes on them (`posture`), as text; the declared profile of an
  OpenAI-compatible server (`upstream_profile`, ADR-0172: label, start arguments, digest) as text; models available; GPU, VRAM and foreign use; requests running/limit and waiting; the agent: fingerprint,
  connection, host facts, agent and Ollama versions, update state with the update buttons; the policy form (WOL,
  weight, concurrent requests, busy thresholds, GPU guard, MQTT, auto-updates); approve, revoke, delete. A node
  configured statically without an agent shows the runtime part only; several registry entries claiming the same name
  are all shown. Links: decisions for this node (`#decisions?q=<name>`).
* **Updates** (`#updates`): staged agent version (files, signature, rollout, canary), latest Ollama release (window,
  canary, check now, held rollout with the models that spilled), and per node the versions, update state and button.
* **Roles** (`#roles`): a table with one row per role: role (● for unsaved changes), tiers in order (model, context,
  busy_ok, the reach marks ☁ ↻ ✕), ready now (the first tier that can be served now, else "after switching" or "no
  node"), priority, warm first, experiments (canary, shadow); below it the form for a new role and the switch that offers
  concrete model names. The hint that clients see each role as `<role>:latest` sits in the section's intro.
* **A role** (`#role/<name>`): its tier editor (models, context, busy_ok, order, warm first, priority, canary, shadow) and
  a link to its decisions; edits feed the save bar. A new role opens its view, a deleted one returns to the list.
* **Try it** (`#try`) keeps role or model, num_ctx,
  execution, data class, priority, think, and the load test below it.
* **Clients** (`#clients`): the form for a new client and a table with one row per client to compare them (ADR-0178):
  client (name, source, note, ● for unsaved changes), identity, roles (model grant, temporary grant ⏳), data class,
  cloud (monthly budget), limits, requests (forbidden, rate-limited), last seen. The table only shows; it shows what
  the router uses now (set in `config.yaml` or the UI, else the schema default), and an empty value whose meaning
  differs per setting reads *default* with the router's help text as tooltip. At phone width every row becomes
  label: value lines (`data-label` on each cell).
* **A client** (`#client/<name>`): a new secret once, identity, note, requests, last seen, temporary grant, renew the
  secret, delete (clients created in the UI), decisions for this client (`#decisions?q=<name>`), and its settings as
  editable rows that feed the save bar. A router-internal client has no settings.
* **Models** (`#models`): a table with one row per model: model (● for unsaved changes, a running measurement),
  weights, context cost, VRAM need at 8k/32k/64k (the price for a cloud model), source, speed per node, capabilities,
  nodes, roles (and which tier); below it the form for a new cloud model.
* **A model** (`#model/<name>`): where it runs and is loaded, the roles and tiers that name it, capabilities, speed per
  node, a link to its decisions; a local model with its VRAM need, *Measure* and *Benchmark*; a cloud model with its
  provider, the price and context editors (feeding the save bar) and the removal of a model added in the UI.
* **Problems** (`#problems`, `#problem/<code>`): every active problem with severity, code, message and links to where one
  acts: the node, the role, the provider, the update view; the node list for a damaged node register and the system view
  for the audit log and the deletion journal ([ADR-0200](../docs/adr/0200-storage-failures-are-reported-as-problems.md)).
* **Decisions** (`#decisions?q=<text>&events=1`): the log with scope, text filter and events-only; the filter is part of
  the address, so a link can open it pre-filtered.
* **Settings** (`#settings/<group>`): groups with an index and a filter by label or path.

## Deep links

* The address is the URL fragment: `#<section>` or `#<kind>/<name>`, optional `?<query>` (`q`, `events`). Names are
  encoded with `encodeURIComponent` and decoded once; an unknown section or a name that no longer exists shows the
  section with a "not found" line instead of an empty page.
* Every link in the page is relative (`href="#node/big"`), and every request uses the folder the page was loaded from
  (`BASE`), so the UI works unchanged at the port's root, under the proxy prefix `/control/` (ADR-0153) and under a base
  path such as `/skirnir/dev/control/` (ADR-0157). The fragment never reaches the server.
* The tab names of the previous UI (`#uebersicht`, `#agenten`, `#rollen`, `#clients`, `#katalog`, `#einstellungen`) map
  to their new sections, so bookmarks keep working. The last section is remembered in the browser for a visit without
  a fragment.
* A route change sets the document title (`Node big · Skirnir`), moves focus to the view's heading and scrolls to the
  top, or to the addressed entry.

## Data and refresh

* Every 3 s while the page is visible: `/admin/state`, `/admin/problems`, `/metrics`, `/admin/nodes`, `/admin/context`.
  Every 15 s: `/admin/agent-update`, `/admin/ollama-update`, and `/admin/config` while nothing is unsaved. Every 30 s and
  on entering *Traffic*: `/admin/usage`. Requests run in parallel; one failing endpoint marks only its own cards.
* Polling pauses while the tab is hidden and runs at once when it becomes visible again.
* Only the current view is rendered. A rendered view is compared with what is on screen (`isEqualNode`) and replaced only
  where it differs; a section in which a form field has focus is not replaced until focus leaves it; after a
  replacement, focus returns to the element with the same key. So a refresh neither steals focus nor discards a value
  being typed.
* No new endpoint: the UI uses the existing admin endpoints only.

## States

| State | What the operator sees |
|---|---|
| Loading | each view shows "Loading …" until its first data; the layout does not jump when it arrives |
| Empty | a sentence that says why and what to do, e.g. "No agent registered yet — install an agent", "No cloud providers configured (router.cloud)", "No active problems" |
| Error | the failing part says it is unavailable and why; the rest of the page keeps its data |
| Stale | the header's status turns from "Live" to "Stale — last data N s ago" after 10 s without fresh state, and to "Router not reachable — retrying" on a failed request; the content is marked as stale |
| Unsaved | the save bar (below) and a badge on the section that holds the changes; leaving the page asks first |

## Changing things

* **Configuration** (roles, clients' settings, model catalog, settings) is collected in the browser and saved together in
  one `PUT /admin/config`, as before. One bar at the bottom of the window shows what is pending per area (with links to
  it), *Discard* and *Save & go live*; it is the only save button (ADR-0165). Unsaved changes are found by comparing with
  the loaded configuration, so editing a value back clears it.
* **Immediate actions** (approve, revoke and delete a node, policy changes, agent and Ollama update, version check,
  create and delete a client, rotate a secret, remove a cloud model from the pending changes, measure, benchmark, load
  test) act at once. Those that change live behaviour or cannot be undone open a confirmation dialog in the page: a
  title naming the action and the object, one or two sentences on the consequence, *Cancel* focused, and a confirm
  button labelled with the verb (*Revoke node*, *Delete client*). Escape cancels.
* **Outcomes** appear as a notice at the bottom of the window (`role="status"`, errors `role="alert"`), wherever the
  operator is; success fades after a few seconds, an error stays until dismissed.
* A new client secret is shown once, at the top of the client's view, with a copy button; creating a client opens
  its view.

## Layout, theme and accessibility

* **Responsive:** a grid of cards from one column (phone) to three or four (wide screens); the navigation becomes a
  horizontal strip under the title at phone width; tables scroll inside their card, never the page; editors stack
  their fields. Touch targets are at least 32 px (40 px on coarse pointers). Checked at 375 px and 1400 px.
* **Theme:** light and dark from `prefers-color-scheme`, with an *Auto / Light / Dark* switch in the header kept in the
  browser. Colours are custom properties; the charts read them, so they follow the theme.
* **Contrast:** text at least 4.5:1, chart lines and bars at least 3:1 in both themes; state is always also a word or a
  symbol, never colour alone. Chart legends colour the marker only, the label stays in the text colour.
* **Keyboard:** everything is a link, button or form field in reading order; a *Skip to content* link; a visible focus
  ring; the confirmation dialog traps focus and returns it. Charts carry `role="img"` with a label naming the current
  value; every figure a chart shows is also in text.
* **Language:** as before: German source strings, English through `t()`, chosen by `skirnir.lang` in the browser or the
  browser language, switched in the header. Values the router sends in English (states, reasons) are shown through
  `tv()`.

## Security (TM-03)

* The CSP stays `script-src 'self'; style-src 'self'` with no `'unsafe-inline'` (ADR-0128, ADR-0130). `ui.js` and
  `ui.css` stay the only script and style sheet, so installation, deployment, the image and the IIS package ship the
  same files.
* Markup is built with DOM calls (`h()` creates elements, sets attributes one by one and turns every child string into a
  text node). `ui.js` assigns no `innerHTML`, `outerHTML` or `insertAdjacentHTML` and writes no document, so a name or
  message from an agent, node or client cannot become markup, whatever it contains (ADR-0164). Links are built only
  from route parts through `encodeURIComponent`, never from a value as a whole.
* Actions stay named (`data-click`, `data-change`, `data-input` with the arguments as JSON in `data-args`, ADR-0128); the
  one capturing listener per event type calls only actions listed in `ACTIONS`.
* `test/selftest_browser.py` checks all of this statically; the browser check (no CSP violation while using every view)
  is part of each UI pull request.

## Not changed, and later

* Endpoints, their payloads and the configuration format are unchanged; so are the three files and how they are served.
* Possible later additions, each needing nothing from the server: quiet and unload buttons on the node view (the
  endpoints exist, ADR-0061 and ADR-0149), the decision engine's status (`/admin/decision`) on *System*, per-model RAM
  offload and Ollama settings on the node view once the router reports them.
