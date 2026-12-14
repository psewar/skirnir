---
status: proposed
date: 2026-12-13
decision-makers: maintainer (proposed by Claude)
---

# llama-server in router mode is an upstream whose models the router loads and unloads

> Builds on [ADR-0032](0032-openai-compatible-server-as-node-backend.md) (OpenAI-compatible server as node backend),
> [ADR-0033](0033-standby-ollama-while-the-server-is-held.md) (standby Ollama while the server is held),
> [ADR-0073](0073-close-router-paths-to-host-privileges.md) (the agent forwards only allowed paths) and
> [ADR-0149](0149-an-admin-unload-answers-once-the-runner-memory-is-released.md) (admin unload). A first piece of
> [ADR-0111](0111-the-agent-talks-to-its-inference-server-through-a-runtime-interface.md) (runtime interface, proposed),
> without the interface itself; ADR-0111 keeps its status.

## Context and Problem Statement

llama.cpp's `llama-server` started without a model runs as a router of its own ("router mode"): its `/v1/models` (in
router mode the same answer as `/models`) lists every model of its cache, `--models-dir` or `--models-preset` with a
status (`unloaded`, `loading`, `loaded`, `sleeping`, `downloading`, `incomplete`), and it loads and unloads single models
on request with `POST /models/load` and `POST /models/unload` (`{"model": id}`; `?wait=1` answers once the model's
process has exited). Each model runs in a child process of the server. `POST /models` downloads a model and
`DELETE /models` deletes one. `/models/load` refuses a model whose process runs (loaded, loading or sleeping).

Skirnir knows such a server only as a plain OpenAI-compatible upstream (`upstream_api: openai`, ADR-0032): one that
cannot unload a model. When the node turns busy, the router stops the whole server through the agent's hold
(`upstream_child`, ADR-0033), the small `busy_ok` models included, and serves them only from a standby Ollama. The
admin unload refuses such a node. A server that can unload single models loses everything it could do: keep the voice
assistant's small model loaded during a game, free exactly the big ones, and load a model when a request needs it.

## Decision Drivers

* Use what the server can do: unload the big models and keep `busy_ok` models serving during a game, without a standby
  Ollama and without stopping the server.
* The model-management surface stays closed to the router (ADR-0073, TM-14): a compromised router must not download,
  delete or replace models on the node.
* The router acts on a fact the agent reports, not on a configured name or a guess (report state as a fact).
* Nothing changes for an existing node: plain OpenAI-compatible servers keep the hold, old agents and old routers keep
  working together.

## Considered Options

1. **`upstream_api: llama-server` plus a fact; the router calls `/models/load` and `/models/unload` through the
   passthrough.** The agent forwards exactly these two paths, only for this upstream kind, and reports router mode as
   an OLLAMA field; the router decides what to load and unload, as it does for Ollama.
2. **An agent-side order** (a new control message "unload model m", the agent calls the server). Keeps the HTTP surface
   at today's list.
3. **Extend the passthrough list of every `openai` upstream** by `/models/load` and `/models/unload`.
4. **Keep stopping the server** (today's hold through `upstream_child`).

## Decision Outcome

Chosen option 1.

**Agent (0.44.0).** `tunnel.upstream_api` takes the new value `llama-server`. It is OpenAI-compatible wherever `openai`
is (chat, embeddings, listing, upstream child, hold, standby, profile, Home Assistant device); the facts keep
`upstream_api: "openai"`, so a router without this change treats the node as before. The watcher polls such a server
every 2 s (instead of 5 s), reports every listed model in `tags` and only `loaded` ones in `ps`, and adds
`model_load_api: "llama-server"` to the OLLAMA frame while the server answers and every listed model carries a status
(router mode). A server started with `-m`, a held or starting server, the standby Ollama and an unreachable server
report no such field. The passthrough allows `POST /models/load` and `POST /models/unload` (any query, such as
`?wait=1`) for this upstream kind only (`passthrough_llama_server` in `docs/protocol/index.json`); `/models` itself
(download, delete), other methods and every other path stay refused with 403.

**Router (0.66.0).** The router reads the field into `Node.model_load_api`; `Node.loads_single_models` holds while the
node speaks OpenAI, the field says `llama-server`, the server is neither held nor starting, and a tunnel exists. Such a
node is handled like an Ollama node instead of being held:

* busy safety net: every loaded model that is not a `busy_ok` model and has no request in flight is unloaded with
  `POST /models/unload?wait=1`, one at a time; no hold; quiet (ADR-0061) stops it as for Ollama;
* prewarm: the rank-1 models are loaded with `POST /models/load`, one after the other, within the Ollama budget, with
  the catalog's need for each model (the server reports size 0);
* a request for a cold model asks the server for the model's status first and loads it if it is unloaded, then waits
  until the agent reports it loaded; a sleeping model is left to the request, which the server reloads it for;
* admin unload (ADR-0149): every model with status loaded or sleeping is unloaded with `?wait=1`; 200 once the server
  lists none running. Plain OpenAI-compatible servers are still refused with 409.

The UI names the node's inference server ("llama-server, loads and unloads models one by one").

### Why not option 2

An order would move the same capability into the control channel without narrowing it: the router would still decide
which model to load or unload, so a compromised router can do exactly what it can with the two paths. It needs a new
message type, a reply and its schema in both programs, and it would duplicate in the agent what the passthrough already
does (streams, cancellation, timeouts). The passthrough keeps the router's view of the server as plain HTTP, which is
what the e2e fakes and the protocol conformance test already cover.

### Why not option 3

A generic OpenAI-compatible server has no such paths, or another meaning behind them (vLLM, LM Studio and others use
other management APIs). Opening them for every `openai` upstream would widen the passthrough on nodes that do not need it,
with unknown effects. The kind is named by the operator and the paths are opened for it alone.

### Why not option 4

It keeps the problem: the small models stop with the big ones, a standby Ollama is needed to serve during a game, and
the server's own load management goes unused.

### Consequences

* Good: a llama-server node keeps its `busy_ok` models during a game and frees exactly the big ones; no standby
  Ollama, no hold, no server restart.
* Good: a request or prewarm loads a model on demand; the admin unload works for such a node.
* Good: everything keys on a reported fact; without it (older agent, `-m`, held, `upstream_api: openai`) nothing
  changes, and the hold stays for plain servers and for the standby switch and window of a llama-server with
  `upstream_child`.
* Bad: the passthrough grows by two paths for this upstream kind. A compromised router can load and unload models on
  such a node (availability: it could also send inference requests that load them). It cannot download, delete or
  replace a model: `/models` itself is never forwarded. TM-14 needs this sentence.
* Bad: the server reports no sizes; the router plans loads with the catalog's `weights_gib` and `kv_gib_per_1k`. A model
  missing from the catalog counts as almost nothing in the prewarm budget.
* Bad: on Linux the agent measures no GPU memory per process (for any child), so the models count as foreign memory and
  a large loaded model can make the node busy, after which the router unloads it. On Windows the model processes sit in
  the child's job object and count as the agent's children's memory. This is the same limitation every
  OpenAI-compatible node has on Linux; it is documented, not solved here.
* Neutral: a load the router does not plan (another client's request with autoload) is the server's own; the
  documentation recommends `--models-memory-margin` so the server makes room by itself.

### Confirmation

* `agent/llamaserver_test.go`: the configuration accepts `llama-server` (also with `upstream_child`) and refuses
  near-misses; the facts say `openai`; the watcher reports all listed models in tags, only loaded ones in ps, and the
  field only in router mode (not in single-model mode, not while held or starting, not when down); the passthrough
  allows exactly `POST /models/load` and `POST /models/unload` (with a query) for `llama-server` and refuses
  `POST /models`, `DELETE /models`, `GET /models/load`, `/models/unload/../x` and both paths for `ollama`, `openai` and
  an empty kind.
* `agent/protocol_conformance_test.go` and `test/selftest_protocol.py`: the schema's `model_load_api` and the index's
  `passthrough_llama_server` match the code.
* `test/selftest_llama_server.py`: the fact is read and ignored when unknown, held or without a tunnel; busy unloads big
  models, not `busy_ok` ones or ones in flight, sends no hold, respects quiet; a plain OpenAI node keeps the hold and gets
  no `/models` call; prewarm loads within the budget and leaves sleeping models asleep; a request loads an unloaded
  model, shares one load, does not load a sleeping or loading one, refuses unknown and downloading ones; the admin unload
  releases, times out on a model loaded again, and returns 502 when the server refuses.
