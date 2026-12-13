"""llama-server in router mode as a node's upstream (router 0.66.0, agent 0.44.0, ADR-0187).

llama.cpp's llama-server started without a model (no -m; models from its cache, --models-dir or --models-preset) runs as
a router: its /v1/models (the same answer as /models) lists every model it knows with a status (unloaded, loading,
loaded, sleeping, ...), and it loads and unloads single models on request (POST /models/load, POST /models/unload with
{"model": id}), each in a child process of its own. The agent (tunnel.upstream_api: llama-server) reports such a server
as a fact, OLLAMA `model_load_api: "llama-server"`, and forwards exactly these two calls to it (ADR-0073); it never
forwards /models itself (download, delete). For such a node (`Node.loads_single_models`) the router:

- unloads the models a game must not share the card with, one by one, when the node turns busy (`unload_busy`, from
  poll.unload_big_models with openai_node.holdable), instead of stopping the whole server (the hold of
  openai_node.order). busy_ok models and models with a request in flight stay loaded, so the node keeps serving the small
  models during a game, as an Ollama node does, without a standby Ollama (ADR-0033);
- preloads the roles' rank-1 models when the node turns free (poll.prewarm), one after the other within the prewarm budget;
- loads a model a request needs and waits until the agent reports it loaded (`load_and_wait`, from
  openai_node.ensure_loaded), as Ollama loads a model on the first request;
- unloads every model for the admin unload (unload.py, ADR-0149) and answers once the server runs none.

Chat stays the OpenAI path of openai_node. Sizes stay 0 as for every OpenAI-compatible server: the model instances are
the agent's grandchildren when the server is its child and count as its children's GPU memory (Windows), not twice.
Everything here returns values; a failed call is a Problem (502) that the caller logs.
"""

import asyncio
import time

from aiohttp import ClientError, ClientTimeout

from . import nodes
from .common import log
from .outcome import bad_gateway, failed

API = nodes.model_load_llama_server
LOAD_PATH = "/models/load"
UNLOAD_PATH = "/models/unload?wait=1"   # answers once the model's process has exited, so its memory is free
MODELS_PATH = "/v1/models"
LOAD_TIMEOUT_S = 60     # the answer to /models/load; whether the model is loaded comes from the agent's report
UNLOAD_TIMEOUT_S = 60   # a model's process exits within seconds
LIST_TIMEOUT_S = 10
WAIT_STEP_S = 0.5
# /v1/models status values. The server runs a process for a model that is loaded, loading or sleeping (memory freed, the
# next request reloads it); /models/load refuses such a model ("already running"), so a load checks the status first.
LOADED, LOADING_ST, SLEEPING, UNLOADED = "loaded", "loading", "sleeping", "unloaded"
RUNNING = (LOADED, LOADING_ST, SLEEPING)
NODE_FAULTS = (ClientError, asyncio.TimeoutError, OSError, ValueError, RecursionError)   # tunnel, network, the server's JSON (ValueError, RecursionError when nested too deep)

# (node name, model) with a load or unload the router has under way. In memory only. A request and a prewarm that want the
# same model share one /models/load; the busy safety net, which runs every unload_on_busy_interval_s, does not stack
# a second unload of the same model on one that is still waiting for its process to exit.
LOADING = set()
UNLOADING = set()


async def call(node, path, model, timeout_s):
    """POST {"model": model} to `path` on the node's server through the tunnel. True when it answered 2xx, else a Problem
    502 that names the call and the HTTP status or the kind of fault."""
    what = f"llama-server {path.split('?', 1)[0]} {model}"
    try:
        async with nodes.nreq(node, "post", path, json={"model": model}, timeout=ClientTimeout(total=timeout_s)) as r:
            await r.read()
            status = r.status
    except NODE_FAULTS as e:  # exception-ok: network boundary to the node (tunnel, agent, server); a Problem for the caller
        return bad_gateway(f"{what}: {type(e).__name__}")
    if status >= 400:
        return bad_gateway(f"{what}: HTTP {status}")
    return True


async def load(node, model):
    """Ask the node's server to load the model (POST /models/load)."""
    return await call(node, LOAD_PATH, model, LOAD_TIMEOUT_S)


async def unload(node, model):
    """Unload the model; the server answers once the model's process has exited (POST /models/unload?wait=1)."""
    return await call(node, UNLOAD_PATH, model, UNLOAD_TIMEOUT_S)


async def holding_models(node):
    """The models whose process the node's server runs (status loaded, loading or sleeping), {id: status}, or a Problem."""
    listed = await statuses(node)
    if failed(listed):
        return listed
    return {m: st for m, st in listed.items() if st in RUNNING}


async def statuses(node):
    """Every model the node's server lists with its status value, {id: status} (GET /v1/models, in router mode the same
    answer as /models), or a Problem. Asked of the server itself, not taken from the agent's last report, for an answer
    that holds at this moment (a load, the admin unload)."""
    try:
        async with nodes.nreq(node, "get", MODELS_PATH, timeout=ClientTimeout(total=LIST_TIMEOUT_S)) as r:
            status = r.status
            data = await r.json(content_type=None) if status < 400 else None
    except NODE_FAULTS as e:  # exception-ok: network boundary to the node and the server's JSON; a Problem for the caller
        return bad_gateway(f"llama-server {MODELS_PATH}: {type(e).__name__}")
    if status >= 400:
        return bad_gateway(f"llama-server {MODELS_PATH}: HTTP {status}")
    entries = data.get("data") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return bad_gateway(f"llama-server {MODELS_PATH}: no model list")
    out = {}
    for m in entries:
        if not isinstance(m, dict) or not isinstance(m.get("id"), str) or not m["id"]:
            continue
        st = m.get("status")
        if isinstance(st, dict) and isinstance(st.get("value"), str):
            out[m["id"]] = st["value"]
    return out


def in_flight(node, model):
    """A request runs on the model (or an alias with its digest) now."""
    return any(cnt > 0 and node.same_blob(model, m) for m, cnt in node.inflight_models.items())


async def unload_busy(node, models):
    """The node turned busy (a game): unload each of `models` (the loaded models that are not busy_ok models,
    openai_node.holdable) that has no request in flight, one at a time. The busy_ok ones stay loaded and serve during the
    game. A model skipped now (a request runs on it, an unload of it is still under way, the call failed) is tried again
    by the next check of the safety net (unload_on_busy_interval_s). Returns the models unloaded."""
    done = []
    for m in models:
        key = (node.name, m)
        if in_flight(node, m) or key in UNLOADING:
            continue
        UNLOADING.add(key)
        try:
            result = await unload(node, m)
        finally:   # also when the task is cancelled: the next check may try again
            UNLOADING.discard(key)
        if failed(result):
            log.warning("unload %s on %s failed: %s", m, node.name, result.message)
            continue
        done.append(m)
        log.info("unloaded %s on %s (busy, llama-server)", m, node.name)
    return done


async def wait_loaded(node, model, timeout_s):
    """Wait until the agent reports the model loaded. False when the time is up, the node went offline, or its server no
    longer loads models on request (held, starting, restarted in single-model mode)."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if node.is_loaded(model):
            return True
        if node.state == "offline" or not node.loads_single_models:
            return False
        await asyncio.sleep(WAIT_STEP_S)
    log.warning("node %s: %s not loaded %d s after /models/load", node.name, model, timeout_s)
    return False


async def load_and_wait(node, model, timeout_s, wake=True):
    """Have the model loaded on the node's server and wait until the agent reports it loaded. Checks the model's status
    first, since the server refuses /models/load for a model whose process runs: loaded or loading = wait for the
    agent's report; sleeping = True at once when `wake` (a request: the server reloads it for that request itself), False
    otherwise (a prewarm leaves what the server put to sleep); unloaded = /models/load, then wait; anything else (not
    listed, downloading, incomplete) = False. A load the router already has under way for this model (another request, a
    prewarm) is waited for, not sent again. True = loaded (or wakes with the request); False = next candidate."""
    if node.is_loaded(model):
        return True
    key = (node.name, model)
    if key in LOADING:
        return await wait_loaded(node, model, timeout_s)
    LOADING.add(key)
    try:
        listed = await statuses(node)
        if failed(listed):
            log.info("node %s: %s", node.name, listed.message)
            return False
        st = listed.get(model)
        if st == SLEEPING:
            return wake
        if st == UNLOADED:
            result = await load(node, model)
            if failed(result):
                log.info("node %s: %s", node.name, result.message)
                return False
        elif st not in (LOADED, LOADING_ST):
            log.info("node %s: %s cannot be loaded (llama-server lists it as %s)", node.name, model, st or "unknown")
            return False
        return await wait_loaded(node, model, timeout_s)
    finally:   # also when the request is cancelled: a later one sends its own load
        LOADING.discard(key)
