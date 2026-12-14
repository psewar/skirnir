"""OpenAI-compatible nodes: a node whose agent fronts an inference server with the OpenAI API instead of Ollama
(agent `tunnel.upstream_api: openai`, agent fact `upstream_api: "openai"`), e.g. Strata.

What the router does differently for such a node:
- Models come from /v1/models. The agent reports them in the OLLAMA frame as Ollama-shaped entries (agent
  ollamawatch.go openAIEntries); `models_to_ollama` is the same conversion for the router's own poll (poll.poll_node).
  Sizes stay 0: the server's GPU memory is counted once, as the agent's child (children_vram_mib).
- Chat and generate requests go to /v1/chat/completions through the tunnel, translated by the cloud adapter's OpenAI path
  (cloud.openai_exchange) - the answer reaches every client format (Ollama, /v1, Anthropic) as Ollama chunks, like a
  cloud answer does.
- No Ollama-only calls: no /api/show (capabilities come from the catalog: models.<name>.capabilities), no /api/version,
  no preloading or unloading through /api/generate.
- Freeing the GPU (router 0.11.0, agent 0.22.0, agent fact upstream_release): the server cannot unload its model, so
  when the node turns busy (a game) the router orders the agent to stop it ("hold"), and when the node is free again
  (where Ollama nodes get their prewarm) or a request needs the model, it orders a start ("release"). The agent reports
  the server's state as a fact (OLLAMA frame upstream_state: held / starting). Without the fact a busy node keeps its
  model and is merely skipped.
- Embeddings go to /v1/embeddings (cloud.openai_embed). A server without that endpoint answers 404; the request then
  takes the next candidate and the node keeps its chat model (Strata 0.1.46 has no embeddings).
- Managed session turns are served too (router 0.11.0): the translated chunks are native Ollama chunks, so the proxy
  captures and commits them as on an Ollama node. Cloud tiers stay excluded from managed turns (data class, not technique).
- Standby Ollama (router 0.12.0, agent 0.23.0, agent fact upstream_fallback): while the server is held, the agent can run
  an Ollama in its place. The OLLAMA frame then says serving "ollama" and lists Ollama's models plus the held server's
  (digest "openai:<id>"). The node is an Ollama node meanwhile (`speaks_openai` false: poll, unload and busy_ok models as
  usual); only a request for the server's model goes the OpenAI way (`serves_openai`) and releases it, and prewarm
  releases it instead of loading anything into the standby. The agent stops the standby before the server starts.
- No hold while the server is starting with its models unknown (router 0.59.0, ADR-0174): the agent learns the
  server's models from its first /v1/models answer and keeps listing them while it is held or starting again. A hold
  before that answer left them unknown (an agent start without remembered models), and no request could name the model
  to release it again. `order` refuses such a hold; `ensure_standby` and the request path (proxy.switch_wait) wait until
  the server answers (hold_waits_for). A start after a release lists the server's models, so a hold is not held up.
- llama-server in router mode (router 0.66.0, agent 0.44.0, ADR-0187, llama_server.py): a server that loads and unloads
  single models (agent fact OLLAMA model_load_api, `Node.loads_single_models`) is not held when the node turns busy. The
  router unloads its models one by one except the busy_ok ones, preloads with /models/load when the node is free, and a
  request for an unloaded model loads it (ensure_loaded). The hold stays for plain servers and for the orders an operator
  configured explicitly (standby switch, upstream window).
"""

import asyncio
import time

from aiohttp import ClientTimeout

from . import cloud, llama_server, nodes, state
from .common import log

API = "openai"
PATHS = ("/api/chat", "/api/generate", *cloud.EMBED_PATHS)   # what an OpenAI-compatible node serves
CHAT_PATH = "/v1/chat/completions"
EMBED_PATH = "/v1/embeddings"
MODELS_PATH = "/v1/models"
HELD, STARTING = "held", "starting"      # agent report OLLAMA.upstream_state
ANSWERING = "answering"   # hold_waits_for: requests run on the server (0.16.4)
SERVING_OLLAMA = nodes.openai_node_serving_ollama   # agent report OLLAMA.serving: the standby Ollama stands in (agent 0.23.0)
START_WAIT_S = 180   # how long a request waits for a released server; a large model loads in ~25-60 s (Strata, 2026-10-23)


def models_unknown(node):
    """The agent reports the server starting and lists none of its models (digest "openai:<id>"): an agent start without
    remembered models, before the server's first answer (router 0.59.0, ADR-0174). Held now, they would stay unknown. A
    start after a release keeps listing the models the agent saw before, so it is not this case."""
    return node.upstream_state == STARTING and not any((d or "").startswith("openai:") for d in node.digest_of.values())


def hold_waits_for(node):
    """What a hold of the node's server has to wait for now, as a fact: STARTING - the agent reports the server starting
    and has not seen its models yet (models_unknown; router 0.59.0, ADR-0174: held now, they could stay unknown);
    ANSWERING - answers run on the server, and the hold would break them off (0.16.4, ADR-0036); None - nothing."""
    if models_unknown(node):
        return STARTING
    if node.server_inflight():
        return ANSWERING
    return None


async def order(node, what, reason):
    """Send "hold" or "release" to the node's agent. False if this node cannot (no tunnel, agent without the fact
    upstream_release) or, for a hold, while the server is starting with its models unknown (models_unknown, ADR-0174;
    the callers wait for it or try again on their next check). The agent ignores a repeated order, so sending again while
    its report lags is harmless."""
    if not node.upstream_releasable or node.tunnel is None:
        return False
    if what == "hold" and models_unknown(node):
        log.info("node %s: no upstream-hold while the server is starting and its models are unknown (%s)", node.name, reason)
        return False
    from .registry import send_ctl   # registry imports poll, which imports this module
    await send_ctl(node.tunnel, {"t": f"upstream-{what}"})
    node.upstream_order, node.upstream_order_at = what, time.time()
    log.info("node %s: upstream-%s (%s)", node.name, what, reason)
    state.remember({"event": f"upstream_{what}", "node": node.name, "reason": reason})
    return True


def server_allowed(node, now):
    """Router 0.16.0: may the node's OpenAI-compatible server run on its own (prewarm, release after a game, the night
    window)? Always without modes.upstream_window; with it only inside the window. A request for the server's model starts
    it at any time (ensure_loaded), and upstream_window_check holds it again once it is idle outside the window."""
    w = state.CFG.upstream_window
    if not w["enabled"] or not node.can_switch_to_standby:
        return True
    from .ollamaupdate import in_window   # same window semantics as the Ollama update (HH:MM, across midnight, timezone)
    return in_window(w, now)


def holdable(node):
    """Loaded models the busy node should give up: everything except busy_ok models (those may stay during a game)."""
    return [m for m in node.loaded if not any(node.same_blob(m, ok) for ok in state.CFG.busy_ok_models)]


async def ensure_loaded(node, model, timeout_s=START_WAIT_S):
    """A request needs the model of a held or starting server: release it if needed and wait until the agent reports the
    model loaded - the way Ollama loads a model on the first request. False = not loaded in time (next candidate).
    Router 0.66.0 (ADR-0187): a server that loads single models (llama-server in router mode) answers and lists the model
    unloaded; it gets /models/load instead of a release, which would do nothing for a server that runs."""
    if node.is_loaded(model):
        return True
    if node.loads_single_models:
        return await llama_server.load_and_wait(node, model, timeout_s)
    if node.upstream_state != STARTING and not await order(node, "release", "request"):
        return False   # cannot be started by the router: nothing to wait for
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if node.is_loaded(model):
            return True
        if node.state == "offline":
            return False
        if node.upstream_blocked:   # 0.17.0: the agent refused the release (RAM) and said so - nothing to wait for
            log.info("node %s: agent keeps %s held (%s)", node.name, model, node.upstream_blocked.get("reason"))
            return False
        await asyncio.sleep(1)
    log.warning("node %s: %s not loaded %d s after release", node.name, model, timeout_s)
    return False


async def wait_until_holdable(node, deadline):
    """Wait until the node's server may be held for the standby (hold_waits_for is None). Router 0.16.4: no request runs
    on it - the hold stops the server at once and broke off running answers (2026-10-24: a memory write's request for an
    Ollama model cut an overnight agent's stream after 5.8 s). Router 0.59.0 (ADR-0174): it has answered since its start,
    so the agent knows its models and keeps them listed while it is held. True = holdable, False = deadline or offline."""
    while hold_waits_for(node) is not None:
        if time.time() >= deadline or node.state == "offline":
            return False
        await asyncio.sleep(0.5)
    return True


async def ensure_standby(node, model, timeout_s=START_WAIT_S):
    """A request needs a model only the node's standby Ollama has (router 0.15.0, node.standby_switch): hold the server
    and wait until the agent reports the standby serving with the model listed. The way back is the existing one: a
    request for the server's model, or prewarm once the node is idle or free again, releases the server. False = not
    serving in time or the hold could not be sent (next candidate)."""
    # 0.16.4: the hold stops the server at once; a request that started on it after the proxy found the gap would be
    # broken off. 0.59.0 (ADR-0174): nor while the server is starting - held before its first answer, its models stay
    # unknown to the agent and no request could release it again.
    if not await wait_until_holdable(node, time.time() + timeout_s):
        log.info("node %s: server %s - no hold for %s", node.name,
                 "still starting" if hold_waits_for(node) == STARTING else f"answering {node.server_inflight()} request(s)", model)
        return False
    if not await order(node, "hold", f"request {model}"):
        return False
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if node.upstream_serving == SERVING_OLLAMA and model in node.models:
            return True
        if node.state == "offline":
            return False
        await asyncio.sleep(1)
    log.warning("node %s: standby Ollama not serving %s %d s after the hold", node.name, model, timeout_s)
    return False


def models_to_ollama(data):
    """/v1/models -> (tags, ps) in the shape poll.apply_ollama_state reads. Mirrors the agent's openAIEntries: a model with
    a status other than "loaded" (Strata's extra field) is installed, not loaded; meta.n_ctx becomes context_length."""
    tags, ps = [], []
    entries = data.get("data") if isinstance(data, dict) else None
    for m in entries if isinstance(entries, list) else []:
        mid = m.get("id") if isinstance(m, dict) else None
        if not isinstance(mid, str) or not mid:
            continue
        digest = f"openai:{mid}"
        tags.append({"name": mid, "model": mid, "size": 0, "digest": digest, "details": {"format": "openai"}})
        status = m.get("status")
        if isinstance(status, dict) and status.get("value") != "loaded":
            continue
        entry = {"name": mid, "model": mid, "size": 0, "size_vram": 0, "digest": digest}
        meta = m.get("meta")
        n_ctx = meta.get("n_ctx") if isinstance(meta, dict) else None
        if isinstance(n_ctx, int) and not isinstance(n_ctx, bool) and n_ctx > 0:
            entry["context_length"] = n_ctx
        ps.append(entry)
    return tags, ps


async def run(node, path, body, model, stream):
    """One request to the node's server. Returns (info, chunks) like cloud.run; HTTP errors raise cloud.CloudError.
    The model name goes out as it is: the server knows it under the name it reported in /v1/models."""
    timeout = ClientTimeout(total=state.CFG.request_timeout_s, sock_read=state.CFG.request_timeout_s)
    target = EMBED_PATH if path in cloud.EMBED_PATHS else CHAT_PATH

    def post(req):
        return nodes.nreq(node, "post", target, json=req, timeout=timeout)
    if target == EMBED_PATH:
        return await cloud.openai_embed(post, body, model, model)
    return await cloud.openai_exchange(post, path, body, model, model, stream, local_server=True)
