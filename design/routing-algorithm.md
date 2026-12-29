# Routing-Algorithmus – Entwurf v0.1 (2026-09-04)

> Entscheidungen (warum): [ADR-0002](../docs/adr/0002-central-router-in-front-of-gpu-nodes.md), [ADR-0003](../docs/adr/0003-roles-with-ranked-tiers-as-model-names.md), [ADR-0004](../docs/adr/0004-busy-detection-is-a-first-class-scheduler-input.md), [ADR-0006](../docs/adr/0006-go-agent-on-gpu-nodes.md), [ADR-0012](../docs/adr/0012-scheduling-and-admission-in-the-router.md), [ADR-0025](../docs/adr/0025-measured-vram-instead-of-estimates.md)

> **Stand 2026-09-25:** Entwurf vor dem ersten Produktivbetrieb. Umgesetzt und seither erweitert (Score mit Gewichten,
> Breaker-Zustände, Admission, Residenz, Tunnel statt Direktzugriff); die Messvorschrift in Abschnitt 5 ist das Verfahren
> hinter dem Knopf „Messen“ im Modellkatalog. Abschnitt 6 ist entschieden: Go-Agent (seit 0.3.0 mit NVML), der
> PowerShell-Task ist entfernt.

Gehört zur Beispielkonfiguration (`router/config.example.yaml`). Drei Teile: Zustandsermittlung pro Knoten,
Auswahl pro Anfrage, Weiterleitung inkl. WOL. Am Ende: was gemessen werden muss.

## 1. Knotenzustand (läuft dauernd, unabhängig von Anfragen)

Quellen pro Knoten:
- Router pollt selbst `GET /api/tags` (vorhandene Modelle) und `GET /api/ps`
  (geladene Modelle mit `size_vram`) alle `ollama_poll_s`.
- Agent (optional) schickt Heartbeat an `control_listen`:
  `{ts, gpu_util_pct, vram_total_mb, vram_free_mb}`. Sonst nichts. Keine Bewertung im Agent.
- Router kennt seine eigenen laufenden Anfragen pro Knoten (`inflight[node]`).

Ableitungen:
```
ollama_vram      = sum(size_vram über /api/ps)
foreign_vram     = vram_total - vram_free - ollama_vram          # was nicht Ollama gehört
gpu_unknown      = kein Heartbeat seit heartbeat_stale_s
```

Zustandsautomat:
```
offline  <- /api/tags offline_after_misses mal in Folge fehlgeschlagen (Netzfehler, ein Status außer 2xx und 503,
            keine JSON-Antwort; 503 = Knoten voll: letzter Zustand bleibt, kein Fehlversuch, Router 0.68.2, ADR-0195)
free     <- Ollama erreichbar, nicht busy
busy     <- (gpu_util_pct >= busy_enter.gpu_util_pct  seit sustain_s
             UND inflight[node] == 0 während des ganzen Fensters)
            ODER foreign_vram >= or_foreign_vram_gb
            ODER Agent meldet ein Spiel seit busy_enter.game_sustain_s (0.7.0)
busy -> free   erst wenn beide Bedingungen busy_exit.below_for_s lang nicht erfüllt
               (Grund game: busy_exit.game_quiet_s nach dem Spielende, falls laenger)
Speicherdruck  RAM verfuegbar oder Commit frei < memory_pressure.min_free_gib, memory_pressure.polls
               Heartbeats lang: kein Kaltladen, kein Prewarm, nichts entladen (Zustand bleibt free/busy)
               Ein deshalb ausgelassener Prewarm wird free_delay_s nach dem Ende des Drucks nachgeholt, wenn der
               Knoten noch free ist (0.80.1, ADR-0221; die Residenz-Regel fragt selbst wieder)
```
Warum `inflight == 0`: Ollama-Last, die der Router selbst erzeugt hat, darf den
Knoten nicht als "fremd belegt" erscheinen lassen. Fremde Ollama-Nutzung (z. B. direkt
vom Desktop) fällt damit auch unter "busy", was gewollt ist.

Übergang free -> busy und `unload_on_busy`:
```
für jedes geladene Modell m auf node:
    wenn m in keinem Tier mit busy_ok vorkommt und inflight[node][m] == 0:
        POST node/api/generate {model: m, keep_alive: 0}    # entlädt sofort
```

Messruhe je Knoten (Router 0.21.0, ADR-0061, `router/skirnir_router/quiet.py`): Ein Prüfstand, der Modelle direkt über
Ollama lädt, setzt `POST /admin/nodes/{fp}/quiet {"until": <epoch s>, "reason": "..."}`. Bis `until` gilt für diesen
Knoten:
```
busy_unload_check, Übergang -> busy   entlädt nichts (Logzeile mit Grund, einmal je unload_on_busy_interval_s)
prewarm, residency_check              übersprungen (Logzeile mit Grund)
Belegt-Erkennung                       unverändert: das Messmodell macht den Knoten busy, echter Verkehr bleibt weg
Ende                                   until vorbei (tick_loop) oder DELETE /admin/nodes/{fp}/quiet;
                                       DELETE lehnt mit 409 + would_unload ab, solange busy und das Sicherheitsnetz
                                       dann entlüde, ausser mit {"accept_unload": true}
nach dem Ende                          free -> einmal prewarm (Grund quiet_end); busy -> Sicherheitsnetz wie sonst
```
Der Zustand steht in `/admin/state` (`nodes.<name>.quiet`) und im Journal (`quiet`, `quiet_end`); er lebt nur im
Speicher, ein Router-Neustart beendet ihn.
Misst ein Client über den Router, startet die befristete Freigabe (unten, ADR-0173) die Messruhe mit demselben `until`.

Entladen mit Freigabe-Nachweis (Router 0.44.0, Agent 0.37.0, ADR-0148/0149, `router/skirnir_router/unload.py`): Der
Agent meldet im Heartbeat `ollama_runners: {count, private_mib}`, die Runner-Prozesse im Prozessbaum seines Ollama-Kinds;
der Router zeigt sie nur bei frischem Heartbeat (`Node.runners_known`). `POST /admin/nodes/{fp}/unload` läuft so:
```
Vorbedingung     offline, OpenAI-Upstream, kein Runner-Fakt, schon ein Entladen, Messung/Benchmark auf dem Knoten
                 -> 409, nichts entladen; Body kein JSON-Objekt -> 400
entladen         /api/ps lesen, je Modell {model, keep_alive: 0}
warten           bis /api/ps leer (t_leer), dann bis ein Heartbeat mit hb_ts > t_leer count 0 meldet -> 200 released
Abbruch          timeout_s (Standard 120, höchstens 600) -> 503 reason timeout (+ loaded); Fakt verschwunden ->
                 not_reported; Knoten offline -> offline; Ollama nicht erreichbar -> 502
```
Ein Heartbeat mit count 0 von vor dem leeren `/api/ps` zählt nicht: Er kann vor dem Start eines Runners entstanden sein.

A node whose upstream loads single models (llama-server in router mode, router 0.66.0, ADR-0187, section 3 below) takes
another path through the same handler, without the runner fact:
```
precondition     offline, an unload already runs, measurement/benchmark -> 409 as above; no runner fact needed
unload           GET /v1/models; every model with status loaded or sleeping -> POST /models/unload?wait=1 {model}
                 (once per model; a loading one once it is loaded); list again at once after unloading
wait             until the server lists no model loaded, loading or sleeping -> 200 released (ollama_runners null)
abort            timeout_s -> 503 reason timeout (+ loaded = still listed); offline -> offline;
                 listing or an unload fails -> 502
```

Knoten ohne GPU (Router/Agent 0.36.0, [ADR-0102](../docs/adr/0102-the-agent-starts-without-a-gpu.md)): Der Agent meldet
`gpu_present: false` in den Fakten und jedem Heartbeat (fehlt das Feld, gilt der Knoten als GPU-Knoten) und schickt keine
GPU-Werte. Der Knoten rechnet im Hauptspeicher:
```
ollama_held   = sum(size über /api/ps)            # statt size_vram, das dort 0 ist; kein ram_spill
reserve       = max(vram_reserve_gib[state], memory_pressure.min_free_gib)
budget        = memory.ram_available_gib + ollama_held - reserve      # ohne frischen Heartbeat: nichts passt
capacity      = memory.ram_total_gib              # fuer model_too_large und "Rolle frei moeglich"
busy          nur ueber ein gemeldetes Spiel; keine Auslastung, kein fremdes VRAM
GPU-Schutz    Zustand not_applicable: kein Problem, keine Deckelung
```
Prewarm nimmt dasselbe Budget. Die VRAM-Messung des Katalogs braucht weiter eine GPU.

Per-model offload and the Ollama child's settings (router 0.51.0, agent 0.39.0,
[ADR-0161](../docs/adr/0161-the-router-reports-each-loaded-models-share-in-system-ram.md),
[ADR-0162](../docs/adr/0162-the-agent-reports-an-allowlist-of-its-ollama-childs-runtime-settings.md)):
```
plausible_ps(entry)     size, size_vram as numbers 0..4 TiB, size_vram <= size + 256 MiB, context_length 1..16 Mi;
                        otherwise None and named ps.<field> in implausible_fields (warning at most every 10 min)
loaded_memory[model]    {size_gib, vram_gib, ram_gib = max(0, size - size_vram)}, null when unknown
X-Skirnir-Offload       ram_gib of the answering model (or loaded alias) >= 0.05 GiB on a GPU node,
                        read from the router's /api/ps view when the node answers; also in the "done" log line
ollama_env              heartbeat: OLLAMA_NUM_PARALLEL, _KV_CACHE_TYPE, _FLASH_ATTENTION, _CONTEXT_LENGTH
                        of the child that serves the node, as it started; absent = unknown, {} = none set
node_findings           NUM_PARALLEL > 1 and a local tier's model on the node with num_ctx >= 32768
                        -> posture ollama_parallel_large_context (info, risk performance), logged once per change
```

Profile of an OpenAI-compatible server (router 0.57.0, agent 0.40.0,
[ADR-0172](../docs/adr/0172-the-agent-reports-a-declared-profile-of-its-openai-compatible-upstream.md)):
```
upstream_profile        heartbeat: {label, args {name: value | null}, digest} as declared in the agent's
                        tunnel.upstream_profile (each value a number, a listed word or "" for a flag, as the
                        agent's declaration says), from the upstream child's last start; absent = None (unknown)
note_upstream_profile   keeps label, each argument and digest only when they follow the agent's rules (value <= 64
                        chars of [A-Za-z0-9._,:+=*-], no run of 25+ letters/digits; name -x/--name <= 48 chars, not
                        naming a secret, path or address; <= 16 args; digest 16 hex); else upstream_profile in
                        implausible_fields
X-Skirnir-Upstream-Profile  compact JSON (sorted keys) of node.upstream_profile on answers of the node's
                        OpenAI-compatible server (_via_openai_node), the same object as routing.upstream_profile;
                        none on the standby Ollama, on Ollama nodes or when the profile is None or {}
```

## 2. Auswahl pro Anfrage

Eingang: `POST /api/chat | /api/generate | /api/embed`, Body mit `model`, optional
`options.num_ctx`, `keep_alive`, `stream`, `tools`, `format`.

```
def route(request):
    name = request.model
    if name in roles (über exposed_as):
        tiers = roles[name].tiers
    elif expose_concrete_models and name in catalog:     # client needs models: true (ADR-0052)
        tiers = [ {model: name, num_ctx: request.num_ctx or default} ]
    else:
        return 404 {"error": "model 'X' not found"}          # Ollama-Fehlerformat

    client_ctx = request.options.num_ctx  (None = kein Limit vom Client)

    for tier in tiers:                                        # strenge Reihenfolge
        ctx = min(client_ctx, tier.num_ctx) if client_ctx else tier.num_ctx
        need_gb = weights(tier.model) + kv_per_1k(tier.model) * ctx/1000 + 0.8

        candidates = []
        for node in nodes:
            if node.state == offline:                 continue
            if tier.model not in node.models:         continue
            if node.state == busy and not tier.busy_ok: continue
            budget = node.vram_free_gb + node.ollama_vram_gb - vram_reserve_gb[node.state]
                     (alles, was Ollama selbst hält, ist verdrängbar bzw. wird per
                      Runner-Sharing wiederverwendet; fremdes VRAM zählt nicht)
            if gpu_unknown(node): budget = node.vram_total_gb - vram_reserve_gb.free
            if need_gb > budget:                      continue
            candidates.append(node)

        if candidates:
            return dispatch(pick(candidates, tier, role), tier, ctx)

    # kein Tier auf keinem Knoten bedienbar -> Weckversuch
    return try_wake_and_retry(request, tiers)


def pick(candidates, tier, role):
    sortiere nach:
      1. tier.model bereits geladen (True zuerst)
      2. inflight[node]                (weniger zuerst)
      3. vram_free_gb                  (mehr zuerst)
      4. node.weight                   (höher zuerst)
    return erster

    # UPDATE 2026-09-04: "warm zuerst" ist jetzt GLOBAL Standard (modes.warm_first), latency_first pro Rolle nur
    # noch Override. Gegenmaßnahme gegen das Absinken der Liste: prewarm der Rang-1-Modelle bei online/busy->free.
    # latency_first: Kriterium 1 gilt sogar TIER-übergreifend:
    # ist irgendwo ein Modell eines niedrigeren Tiers bereits geladen und der
    # höhere Tier wäre nur per Kaltstart erreichbar, gewinnt das geladene Modell.
    # Für Sprachbefehle zählt die Sekunde mehr als die Modellgröße.
```

Eigenschaften:
- Qualität vor Ort: Tier-Reihenfolge ist strikt (außer bei `latency_first`). Ein kleines
  Modell wird nur gewählt, wenn kein Knoten den größeren Tier tragen kann. Bei `gross`
  gibt es bewusst keinen kleinen Fallback -> 503 statt schlechter Triage.
- Kontext wird nur nach unten angepasst, nie über den Client-Wert erhöht.
- HA schickt pro Turn die volle Historie, daher keine Session-Affinität nötig.
  Kriterium 1 (geladen) sorgt trotzdem für faktische Stabilität.
- Eine 8-GB-Karte trägt rechnerisch nur die 8b/4b-Tiers. Wird also automatisch
  zum "busy-Ausweich- und Assist-Knoten", ohne Sonderregel.

### Node assessment as implemented (router 0.37.1, ADR-0108)

The draft above has grown; this is how the code decides today. One pure function, `scheduler.assess(node, tier, ctx,
now)`, judges whether a local node that offers the tier's model can serve it and returns `(None, {})` or a base code
with the facts for the client. `candidates_for` keeps the nodes without a code, `blockers()`/`unavailable()` turn the
codes into the 503 reason (`code`, `retry_after_s`, `blockers`, `detail`), so selection and explanation cannot differ.

```
assess(node, tier, ctx, now):
    offline                                   -> node_offline
    draining (agent update)                   -> node_draining
    busy and not tier.busy_ok                 -> gpu_busy (busy_reason, game name)
    breaker does not allow (open, or a half-open probe running)
                                              -> node_failing
    the model's breaker on the node does not allow (ADR-0219)
                                              -> model_failing (breaker: its state)
    release of the held server (standby serves, the server's model is asked for):
        measurement or benchmark on the node  -> node_measuring (running: the models)
        memory pressure                       -> memory_pressure (node RAM figures)
        agent keeps the server held for RAM   -> memory_pressure (agent's figures, agent: true)
        else                                  -> ok, no budget (the server sizes itself to the card)
    switch to the standby (server answers, the standby's store has the model):
        memory pressure                       -> memory_pressure
        else fit against card_budget_gib(node.state)
    loaded with enough context                -> ok, no budget
    memory pressure                           -> memory_pressure
    fit against budget_gib (free VRAM + Ollama's own - reserve; without a GPU, ADR-0102: available RAM + Ollama's
                            own - the larger of reserve and memory_pressure.min_free_gib)

fit(need, budget):
    need <= budget                            -> ok
    need > empty_room_gib(free)               -> model_too_large (waiting does not help)
    foreign VRAM > 0 and need <= budget + foreign
                                              -> gpu_busy (busy_reason foreign_vram)
    else                                      -> vram_full
```

The selection changes no node. Its one former side effect, moving an expired open breaker to `half_open` (one probe)
with a journal entry, is a separate step, `probe_breakers(tiers, now, exclude, req)`, that the request path
(`proxy._Acquire`) and a shadow run call right before they select; it reaches the same targets the selection judges
(tiers the request does not block, targets not excluded, nodes past the state gate; a model's breaker once its node's
breaker lets requests through). Views (Home Assistant, `/metrics`, availability, fallback observation) never call it.

### Breakers of the node and of its models (router 0.79.0, ADR-0219)

A failure before the first byte counts for one breaker, chosen by facts, never by error text:

```
_Relay._fail(outcome, reason, scope)          # scope from where the failure happened
    connection failure, timeout, lost tunnel, cut stream       -> NODE
    HTTP status the node's server answered with (5xx except 501; 404 = model missing, no breaker case):
        502, 503, 504 (server-wide, nodes.SERVER_WIDE_STATUSES) -> NODE
        any other                                               -> MODEL
    cloud provider                                              -> its one breaker (scope ignored), left out as a whole

Node.failed(model, now, reason, scope) -> whose failure it counted (NODE | MODEL):
    NODE  -> node.breaker_fail                                  -> NODE   # as before router 0.79.0
    MODEL -> model_breakers[model].breaker_fail                 # ModelBreaker: same states and modes.breaker thresholds
             model_fails += (now, model); drop those older than window_s
             one model in model_fails                           -> MODEL
             two or more -> node.breaker_fail for each not yet counted (once each)   -> NODE
Node.answered(model)  (an answer that ended well):
    node.breaker_ok; model_breakers[model].breaker_ok; model_fails = []   # the node works: earlier failures stay apart
```

The request remembers what failed: `_Acquire.exclude` holds a node's name once a request went there, replaced by
`(node, model)` when the attempt failed for its model (`req.failed_scope`, what `Node.failed` returned, is MODEL), so the
next tier on the same node can answer in the same request; `scheduler.excluded(exclude, node, model)` reads both forms. The node's breaker is
judged before the model's, so an open node breaker still reads `node_failing`. Journal: `breaker` for the node,
`model_breaker` (node, model, state, reason) for a model; the node snapshot lists `model_breakers`; the problem
`model_failing` names node and model while a model's breaker is not closed.

Budgets share helpers: `nodes.empty_room_gib(node, state)` is the empty node minus that state's reserve, the card or,
on a node without a GPU, its main memory (`budget_gib` without a fresh report, the residency room, the too-large test);
`Node.card_budget_gib(state)` is the card minus reserve, desktop baseline and foreign VRAM (standby switch with the
node's own reserve); `Node.prewarm_budget_gib(now)` is that with the free reserve on a GPU node, and the request budget
from available RAM on a node without one. `role_possible_when_free` uses only the too-large test, since it asks past busy, draining and the breaker.
`test/selftest_node_assessment.py` asserts over a matrix of node states that selection, explanation, blockers and probe
agree.

### Context fit before the selection (router 0.50.0, ADR-0160)

Off by default (`modes.context_fit.enabled`, per role `context_fit`). When on, the request is measured once, before any
tier is judged, and a tier that cannot hold it is left out before its nodes are assessed. Why: [ADR-0160](../docs/adr/0160-tier-selection-skips-tiers-too-small-for-the-prompt.md).

```
_prepare(request):                                   # after recall, canary and cloud order: final body and tiers
    need = context_check.fit_need(body, path, role, tiers, client num_ctx, managed=req.session)
        None when: role has context fit off, managed session, path not /api/chat|/api/generate,
                   or upper_bound(body) + reserve <= smallest tier context     # most requests: no estimate at all
        else {prompt_tokens: estimate_body(body),     # digits 1 token, rest UTF-8 bytes / 3.5; images not counted
              reserve_tokens: num_predict > 0 ? min(num_predict, max_output_reserve_tokens) : output_reserve_tokens,
              client_ctx}
    if every tier not blocked by tier_blocked() is short(tier, need):
        journal context_too_large, metric refused
        -> 400 {code: context_too_large, blockers: one per tier (node null), no Retry-After}

tier_context(tier, client_ctx) = tier.cloud ? tier.num_ctx : min(client_ctx, tier.num_ctx)   # num_ctx never reaches a provider
short(tier, need) = need.prompt_tokens + need.reserve_tokens > tier_context(tier, need.client_ctx)

choose(): per tier, after tier_blocked():
    short(tier, need)       -> skipped {tier, model, ctx, reason: context_too_large, prompt_tokens, reserve_tokens}
probe_breakers(), loading_for(), tier_loading(), wakeable_for(): only tiers that are not short
blockers(..., need): a short tier (local or cloud) is one entry {code: context_too_large, node: null} instead of its nodes
unavailable(..., need): code from the other blockers (gpu_busy first, as before); context_too_large only when none is
                        left; the detail appends which tiers were too small for how many tokens
```

Views without a request (availability, Home Assistant, `/metrics`, problems) pass no need and are unchanged. The context
check after the answer (`before_request`/`after_request`, journal `context_truncated`) still runs for every request; with
context fit on it should only fire near the boundary, where the estimate's error (real count up to 1.26 times the
estimate) decides. `test/selftest_context_tiers.py` covers selection, refusal, explanation, images, cloud tiers and the
configuration.

### Temporary client grants for a measuring window (router 0.58.0, ADR-0173)

The concrete-model check of a request (`auth.client_grant`, also behind every listing) takes the client's permanent
`models` and, while one runs, its temporary grant (`grants.py`):

```
allowed(client, model, now) = model_granted(model, permanent models)
                              or (grant(client) exists and now < grant.until and model_granted(model, grant.models))
```

The second line compares the time itself, so a grant authorizes nothing after `until` even before the tick
(`grants.expire`, every second) writes its end. Roles are not part of a grant, and a concrete name always resolves to one
local tier (`scheduler.resolve_tiers`), so the cloud checks (`cloud.request_block_reason`) never see a request that only a
temporary grant allowed.

```
POST /admin/clients/{name}/temporary-grant {models, until, reason, quiet: [fp]}
  check   client configured (404), not inference: false (409), expose_concrete_models on (409),
          body: only these fields, until/reason as the quiet, models a list of concrete local names (400),
          each fp approved and active (404/409)
  record  temporary_grants.json with the new grant; not writable -> 503, nothing changed
  act     grant (replaces a running one, keeps since), audit + journal temporary_grant,
          quiet.start(node, until, reason) for each fp
end       until passed (tick) -> expired; DELETE -> revoked (never refused, quiet left to its own end);
          client gone (tick) -> client_removed; each: audit + journal temporary_grant_end, record rewritten
start     grants.end_after_restart(): each grant in the record -> temporary_grant_end why router_restart, record emptied;
          nothing is restored
```

`test/selftest_temporary_grants.py` covers the accepted call, every refusal, the combination with the permanent
setting, the ends and a restart in a new process.

### Prefix affinity without a session id (router 0.60.0, ADR-0175)

Off by default (`modes.prefix_affinity`, per role `prefix_affinity`). Until then only `routing.session_id` kept a
conversation on the node whose prompt cache holds its start. Why, and the options left out: [ADR-0175](../docs/adr/0175-a-conversation-without-session-id-keeps-its-warm-node-by-a-keyed-prefix-hash.md).

```
_prepare(request):                                   # after role and grant, before managed session and recall
    req.prefix_key = request.prefix_key(body, path, role, client, req)
        None when: role.prefix_affinity off (concrete models: no role, no switch), routing.session_id, managed session,
                   no client identity, path not /api/chat, messages not a list, no message with role user
        else PrefixKey(client, HMAC-SHA256(process key, JSON [client, messages[:first user + 1]], keys sorted, ASCII))
             process key: 32 random bytes at start, memory only; the key's repr leaves the hash out

choose(role, tiers, ...):
    per_tier = _per_tier(...)                        # tier_blocked, context fit -> skipped (unchanged)
    pick = _pick(role, per_tier, ...)                # canary, prefer, session affinity, interactive, warm first, rank
    if req.prefix_key: pick = _prefix_node(pick, per_tier, req)

_prefix_node((i, tier, ctx, node), per_tier, req):
    aff = PREFIX_AFFINITY[key.client][key.digest] if not older than router.session_affinity_ttl_s (expired: dropped)
    keep the pick when: tier is cloud, no aff, aff.model != tier.model,
                        aff.node not among tier i's candidates (offline, draining, breaker, already tried),
                        model not loaded there, or admission.saturated(aff.node, model)   # never wait for the cache
                        or loaded at a context the request cannot use as it is (reload)  # the cache would be lost
                        or GPU guard high_load/throttled, breaker half_open, recent errors # the selection's own signals
    else (i, tier, ctx, aff.node), req.reason = affinity                               # same tier, other node

_Relay._begin():                                     # the node that starts serving
    remember_prefix(key, node, model) unless the node is a cloud provider or req.retry (the answer retry's attempt)
        PREFIX_AFFINITY: client -> {digest -> {node, model, t}}, each table ordered oldest first; an update moves to
        the end; above 1000 entries the client's oldest go (one client never pushes out another's); expired entries
        at the front of every client's table are dropped, and a table left empty
    info.affinity = "prefix", route event affinity: "prefix"   # whenever a key was derived; never the key
```

Session affinity (`routing.session_id`) is unchanged: it is checked inside `_pick` and may follow its model to a later
tier and wait at a busy warm node; a request with a session id derives no prefix key. `/admin/state` has
`prefix_affinities` (count), `/metrics` the gauge `skirnir_prefix_affinities`. `test/selftest_prefix_affinity.py` covers
the key, the table, the selection, the request path, the absence of content and hash in every output, and the
configuration.

## 3. Weiterleitung

```
def dispatch(node, tier, ctx):
    body = request.body
    body.model            = tier.model
    body.options.num_ctx  = ctx
    body.keep_alive       = keep_alive[node.state]     # Client-Wert wird überschrieben
    if request is for a role and not tier.cloud:        # Router 0.30.0, ADR-0093
        for key, value in role.options:                # Sampling-Vorgaben der Rolle, nur was der Client nicht schickt
            body.options.setdefault(key, value)        # OpenAI-Knoten: als Felder, repeat_penalty -> repetition_penalty
    if request is for a role and body.messages and role.system_append[tier.model]:   # Router 0.31.0, ADR-0094
        body.messages = with_system_append(body.messages, role.system_append[tier.model])
        # an die fuehrende Systemnachricht angehaengt (sonst neue); nur das Modell, das bedient; Client-Body bleibt
    inflight[node] += 1
    try:
        antwort = stream POST node.ollama + request.path, body
        # Fehler VOR dem ersten Byte: nächsten Kandidaten desselben Tiers probieren
        # Fehler NACH dem ersten Byte: abbrechen, Fehler durchreichen (kein Doppel-Output)
        # /api/chat und /api/generate: NDJSON Chunk für Chunk durchreichen,
        #   Feld "model" in jedem Chunk zurück auf den Rollennamen setzen (HA sieht "standard:latest")
    finally:
        inflight[node] -= 1
```

### A stream that ends before its final chunk (router 0.72.0, ADR-0201)

A streamed answer counts as complete only when its upstream's final chunk arrived; a body that ends earlier, or a
connection that fails while it is read, is a cut and an error. Why, and why the breaker counts it and nothing is
retried: [ADR-0201](../docs/adr/0201-a-relayed-stream-that-ends-before-its-final-chunk-is-an-error.md).

```
complete when:
    Ollama node:              a chunk with done, or Ollama's own error line (already stream_error, its last line)
    OpenAI-compatible SSE:    data: [DONE], or a finish_reason             (cloud.openai_exchange, also OpenAI nodes)
    Anthropic SSE:            message_stop (read no further), or a stop_reason
    otherwise the generator yields stream_end.incomplete() instead of the final chunk

read boundary (stream_end.guarded around the Ollama lines, managed.lines and the generators):
    ClientError | OSError     -> StreamCut(kind dropped,  fault = class name)
    TimeoutError              -> StreamCut(kind timeout,  fault = class name)
    a write to the client is outside the boundary (a gone client stays the relay's exception, run())

Ollama node (_complete_stream; the client's stream opens with the node's headers):
    cut after the done chunk  -> ignored, the answer stands (chunked terminator lost)
    cut, or body ended without the done chunk -> _stream_cut
translated backends (_cloud_stream; the client's stream opens with the first chunk):
    cut before the first chunk -> _fail(error | timeout, "stream <kind>"): the node's breaker counts, next candidate
    cut after it               -> _stream_cut

_stream_cut(cut):
    outcome  = timeout if cut.kind == timeout else error
    node.breaker_fail(now, "stream <kind>")             # node or network fault; Ollama's error line is not
    log warning (kind, error class; never response text) and journal stream_cut {node, model, role, client,
        request_id, reason: kind, fault}
    _end_with_error(502, "upstream <node>: <fixed text>")  # the format's error event, no normal tail, no managed commit
        Ollama: {"error": ...} line   OpenAI: error object, no [DONE]   Anthropic: event: error, no message_stop
        Responses: error + response.failed
    not retried (part of the answer has reached the client)
```

### Reasoning levels (router 0.53.0, ADR-0166)

One scale for every client format, checked once at the entry and mapped per tier. Why:
[ADR-0166](../docs/adr/0166-reasoning-levels-are-carried-through-the-router.md); context size:
[ADR-0167](../docs/adr/0167-the-request-num-ctx-does-not-reach-an-openai-compatible-node.md).

```
LEVELS = minimal < low < medium < high < xhigh

entry (request.parse for native, openai_api.oa_think for /v1, responses_api.think_of for /v1/responses):
    think := false | true | level            # "none" -> false, null -> absent
    /v1: think (non-standard) wins over reasoning_effort; else router.openai.default_think
    /v1/responses: reasoning.effort; else router.openai.default_think   # router 0.68.0, ADR-0189
    anything else                            -> 400 "think must be ..." / "reasoning_effort must be ...", before routing
    think true or a level                    -> implicit capability thinking

per tier (proxy._backend_body), when think is a level:
    api    = cloud ? provider.kind : (node.serves_openai(model) ? openai : ollama)
    takes  = ollama:    catalog.think_levels or (low, medium, high, xhigh)
             openai:    cloud model without reasoning: true -> ()
                        else keys(catalog.think_budget.tokens) or catalog.think_levels or ()
             anthropic: ()
    think  = level in takes ? level : (takes empty ? true : nearest(level, takes), lower on a tie)
    routing info and journal: think; header X-Skirnir-Think

OpenAI adapter (cloud._oa_body, also for OpenAI-compatible nodes):
    false -> node: think_off ? {think_off.field: think_off.value} : reasoning_effort none   # ADR-0168, field at most a.b
             cloud with reasoning: true: reasoning_off (ADR-0098)
    level -> think_budget ? {field: tokens[level]} : reasoning_effort: level      # field at most a.b
    true / absent -> nothing (server default); num_ctx is never sent (ADR-0167)
```

### Answer retry after a failed answer (router 0.55.0, ADR-0169)

Off by default (`modes.answer_retry`, per role `answer_retry`). Until then the next candidate came only after a failure
before the first byte; an answer with status 200 went out whatever it said. Why: [ADR-0169](../docs/adr/0169-a-failed-answer-is-retried-once-on-a-later-tier.md).

```
_Relay(...): check_answer = role.answer_retry and request is for a role and not streamed
                            and path in (/api/chat, /api/generate) and no memory retain and no managed session

_Relay._answered(j):                               # not streamed: Ollama node, OpenAI-compatible node, cloud
    code = answer_check.verdict(path, body, j, lost) if check_answer
        None when: no messages / no prompt (load, unload call), done_reason load|unload, num_predict 0,
                   a tool call in tool_calls, or text after trimming
        toolcall_lost   when the tool call rescue judged the text a call it could not extract (Ollama nodes)
        thinking_only   when there is a thinking trace, else empty
        format_invalid  (0.56.0, ADR-0171) text present, format asks for JSON ("json" or a schema), the target
                        got the format (cloud.carries_format: not an anthropic provider), done_reason is not length
                        (a cut answer is not judged against its format), and schema_check.verdict is mismatch: not
                        JSON, or a known rule broken. Not judged: unknown rules; a numeric bound past the float
                        range (an integer of 309 digits or more, 0.62.1); items beside prefixItems only past
                        the prefix; additionalProperties beside patternProperties; null under nullable: true; a walk
                        past its bounds (depth 32 also inside const/enum, 20,000 steps counting visits, rule entries
                        and compared values, 4 Mi characters); nesting deeper than the parser follows, an integer
                        longer than Python converts, a number past the float range
    code -> info.answer_check, header X-Skirnir-Answer-Check
    first attempt (req.retry None) and code -> answer_check.Retry(code, response)   # outcome stays ok, breaker untouched

_route_inner loop:
    Retry(code, response) -> first = it
        req.retry = {code, tier, model, node, blocked: ids of tiers at or before the failed one, or with its model}
        acquire.for_retry(): tried = {} (the node is healthy), no wake, fitting without blocked tiers
        choose(): a blocked tier -> skipped {tier, model, ctx, reason: answer_retry}
        the retry's relay: info.retry = code, header X-Skirnir-Retry, route event retry: code
    next_candidate refused (no tier, deadline) or no server gap -> first.response, result no_tier
    retry answered status != 200                              -> first.response, result retry_failed
    retry answered 200                                        -> its response, result bad_again if it was judged failed,
                                                                 else retried (no second retry either way)
    None (node error before the first byte)                   -> next candidate among the tiers left, as always
    journal answer_retry {reason, tier, model, node, result, retry_tier, retry_model, retry_node}
    metric skirnir_answer_retry_total{role, reason, result}
```

### Holding an OpenAI-compatible server (router 0.59.0, ADR-0174)

A hold stops the node's OpenAI-compatible server so that its standby Ollama serves. While the server is held, the
agent keeps listing the models it last saw the server answer with. A role's tier and a concrete name both find the node
through that list and release the server (`releases_server_for`, `ensure_loaded`). A hold therefore waits for two
things: answers running on the server, which the hold would break off (ADR-0036), and a server that is still starting
and whose models the agent has not listed yet (ADR-0174). A start after a release keeps the models listed and is not
waited for. Why: [ADR-0174](../docs/adr/0174-no-hold-while-the-openai-compatible-server-is-starting.md).

```
openai_node.hold_waits_for(node):
    upstream_state starting and no model with digest openai:<id> listed (models_unknown) -> starting
    node.server_inflight() > 0               -> answering      # requests waiting to switch do not count
    else                                     -> None

openai_node.order(node, "hold", reason):     # every hold goes through here: standby switch, busy safety net, window
    agent cannot release or no tunnel        -> False
    models_unknown(node)                     -> False, log "no upstream-hold while the server is starting ..."
    else send {"t": "upstream-hold"}, journal upstream_hold

_route_inner, before dispatching a pick that needs Node.standby_switch(model):
    proxy.switch_wait(node, tier, admission deadline, role, request id):
        hold_waits_for None                  -> go ahead
        journal wait_server_start (starting) or wait_server_gap (answering, with inflight)
        wait_until_holdable(node, deadline) True -> go ahead
        deadline or offline, still starting  -> 503 server_starting, Retry-After 30, blockers [{node, model, waited_s}]
        else                                 -> 503 server_busy, Retry-After 30, blockers [{node, model, inflight, waited_s}]

openai_node.ensure_standby(node, model, timeout):   # in the dispatch, after switch_wait
    wait_until_holdable(node, now + timeout) False -> False (next candidate), no hold
    order hold, then wait until the standby serves with the model listed
```

### llama-server in router mode (router 0.66.0, agent 0.44.0, ADR-0187)

llama-server started without a model loads and unloads single models (`POST /models/load`, `POST /models/unload`). The
agent (`tunnel.upstream_api: llama-server`) reports it as the OLLAMA fact `model_load_api: "llama-server"` while the
server answers in router mode, and forwards exactly these two calls to it (passthrough list `passthrough_llama_server`,
ADR-0073). The router reads the fact into `Node.model_load_api`; `Node.loads_single_models` is true only while the node
speaks OpenAI, the fact is there, the server is neither held nor starting, and a tunnel exists. For such a node the
paths that hold or release the whole server act on single models instead (`router/skirnir_router/llama_server.py`).
Why: [ADR-0187](../docs/adr/0187-llama-server-in-router-mode-is-an-upstream-whose-models-the-router-loads-and-unloads.md).

```
apply_ollama_push(node, msg):
    msg.model_load_api == "llama-server" -> node.model_load_api = it, else ""   # any other value counts as none
    up false or go_offline                -> ""                                 # change journalled as model_load_api

busy_unloadable(node):              loads_single_models or upstream_releasable -> openai_node.holdable(node)
                                    (every loaded model that is no busy_ok model), else []
unload_big_models(node):            loads_single_models ->
                                        for m in holdable: skip if a request is in flight on m or an unload of m runs
                                        POST /models/unload?wait=1 {model: m}; a failed call is logged, the next check
                                        (unload_on_busy_interval_s) tries again; no upstream-hold
                                    else as before (hold for a releasable server, /api/generate keep_alive 0 for Ollama)
busy_unload_check:                  unchanged: quiet (ADR-0061) unloads nothing, once per interval

prewarm(node, reason):              loads_single_models and outside the upstream window -> nothing
                                    loads_single_models -> the Ollama plan: rank-1 tiers within the budget; a loaded
                                        model counts with its catalog need (its size is 0), also a loaded model that is
                                        no rank-1 model (the server does not evict on load); for each cold one in turn:
                                        announce_load, load_and_wait(wake=False), finish_load, journal prewarm (api)
                                    else as before (release a held server, or the standby Ollama's plan)

openai_node.ensure_loaded(node, m): is_loaded -> True
                                    loads_single_models -> load_and_wait(node, m, 180 s)
                                    else as before (release order, wait)

llama_server.load_and_wait(node, m, timeout, wake):
    a load of m under way (LOADING) -> wait for it
    GET /v1/models, status of m:    # check first: the server refuses /models/load for a model whose process runs
        loaded or loading -> wait until the agent reports m loaded (2 s report interval)
        sleeping          -> wake (a request: the server reloads it for that request; prewarm: False, left asleep)
        unloaded          -> POST /models/load {model: m}; refused -> False; else wait as above
        else (not listed, downloading, incomplete) -> False
    wait ends False on timeout, offline, or once loads_single_models is false (held, restarted with -m)
```

A node without the fact never gets a `/models/*` call; a plain OpenAI-compatible node keeps the hold. The hold orders
still exist for a llama-server node with `upstream_child`: the standby switch and the upstream window send them as
before, and a held or starting server is reported without the fact, so the router releases it the old way.

Weitere Endpunkte:
```
GET  /api/tags     -> eine Zeile pro Rolle (exposed_as), Größe/Details vom ersten Tier
GET  /api/show     -> Rolle -> /api/show des ersten Tier-Modells auf irgendeinem Online-Knoten
                      (HA liest hier die Capabilities wie "tools"; deshalb müssen alle Tiers einer
                      Rolle dieselben capabilities haben, sonst Konfigurationsfehler beim Start)
GET  /api/ps       -> Vereinigung aller Knoten, Modellnamen auf Rollen gemappt
GET  /api/version  -> Version des Routers
POST /api/pull     -> 403, Modelle werden pro Knoten manuell verwaltet
GET  /admin/state  -> JSON: Knoten, Zustand, Modelle, inflight, letzte Entscheidungen
```

## 4. Wecken

```
def try_wake_and_retry(request, tiers):
    for tier in tiers:
        for node in nodes:
            if node.state != offline or not node.wol:        continue
            if tier.model not in node.last_known_models:      continue   # aus letztem Poll
            if now - node.last_wake_attempt < cooldown_s:     continue
            send_magic_packet(node.mac); node.last_wake_attempt = now
            deadline = now + wait_up_s
            while now < deadline:
                sleep(1); poll(node)
                if node.state != offline: return route(request)    # von vorn, normale Auswahl
                alle retry_interval_s: send_magic_packet(node.mac)
    return 503 {"error": "no node available for model 'X'"}
```
Beim Messen des Weckens zwei Fallen beachten: ein Magic Packet vor dem ersten Poll gilt nicht als Weckerfolg, und ein
Rechner im Hybrid-Standby antwortet auf Pings, ohne dass Ollama läuft. Ein vorhandenes HA-Weckskript wird danach
überflüssig; erst entfernen, wenn der Router-Weckpfad einmal nachweislich durchgelaufen ist.

**Wakers (router 0.41.0, ADR-0117, ADR-0124).** `send_magic_packet` above is now one implementation of a waker,
`wakers.Waker` with `wake(node) -> Sent | Problem`, chosen per node (`nodes.<name>.waker` or the policy key `waker`, default
`wol`). Eligibility is `node.wol and waker.ready(node)` (for `wol`: a MAC, as before). The wait-and-poll loop above stays the
only judge of whether the node came up and is shared by all wakers (`wakers.wake`); a waker re-sends every
`retry_interval_s` only if it declares `repeat` (`wol` always, `http_webhook` only when configured). A waker that cannot send
returns a `Problem` with a fixed `kind`, and the router answers 503 without waiting. `http_webhook` posts
`{"event": "wake", "node", "mac"}` to a configured final URL under the ADR-0048 transport rules; there is no command waker.

## 5. Messung (vor dem ersten Produktivbetrieb)

Die Zahlen im Modellkatalog sind Platzhalter. Messvorschrift pro Modell, pro GPU-Typ einmal:
```
1. ollama stop <model>; Chat mit options.num_ctx=8192  -> ollama ps -> size_vram = A
2. ollama stop <model>; Chat mit options.num_ctx=32768 -> ollama ps -> size_vram = B
   kv_gb_per_1k = (B - A) / 24            # 24k Kontext Differenz
   weights_gb   = A - kv_gb_per_1k * 8
3. Gegenprobe bei 65536 (auf der größten Karte): Vorhersage vs. size_vram, Abweichung < 5 %?
```
Heute misst der Router selbst (`POST /admin/measure`, seit 0.3.5 mit den GPU-Werten des Agenten per nvidia-smi statt
`size_vram`): je Kontext alles entladen, laden, den echten Zuwachs lesen, bei 8k, 32k, jedem Kontext einer Rolle und seit
0.43.1 den angefragten `contexts` ([ADR-0146](../docs/adr/0146-a-measurement-takes-the-contexts-the-caller-names.md)),
damit ein Kandidat ohne vorübergehende Rolle dort gemessen wird, wo er liefe. Ergebnis im Katalog: `vram_real_gib` je Kontext.
Gemessen und gebencht wird nur, wo ein Knoten das Modell mit Ollama bedient (`perf._free_node_for` überspringt
`serves_openai`). Ein Modell, das nur ein OpenAI-kompatibler Server hat, lehnen beide Endpunkte vorab mit 409 und
`reason: openai_upstream` ab (0.55.1, [ADR-0170](../docs/adr/0170-measuring-and-benchmarking-refuse-models-of-openai-compatible-servers.md)).
Vorbedingung auf allen Knoten identisch: OLLAMA_KV_CACHE_TYPE=q8_0, OLLAMA_FLASH_ATTENTION=1
(seit Agent 0.39.0 in `/admin/state` → `ollama_env` sichtbar, ADR-0162).
Wenn `size_vram` kleiner als `size` ist, läuft Partial-Offload -> Tier passt NICHT, auch
wenn Ollama es lädt. Deshalb Fit-Prüfung im Router, nicht Ollama entscheiden lassen.

## 6. Offene Entscheidungen

- Agent auf Windows: Go-Einzelbinary (NVML) vs. PowerShell-Task mit nvidia-smi.
  Auf gpu-desktop gibt es kein Python. Empfehlung: PowerShell zuerst (kein Build),
  Go wenn sich der Heartbeat als unzuverlässig erweist.
- Schwellen 40 % / 10 s / 2 GB sind Startwerte; nach einer Woche `/admin/state`-Log auswerten.
- WOL für Rechner, die jemand anderem gehören, nur mit Absprache, sonst weckt eine
  nächtliche Automation fremde Rechner.

Cloud tiers send authenticated requests only to the configured final provider URL (ADR-0048). Use HTTPS, or explicitly allowlist literal loopback for local HTTP providers. A redirect is a provider error.
