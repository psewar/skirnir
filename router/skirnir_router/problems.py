"""Problems as structured records (router 0.35.0, ADR-0101).

A problem is a condition the operator should know about although the router keeps running: no node online, a role
that cannot be served, a silent agent, a model partly in system RAM, the GPU guard, failed or stalled updates, the cloud
budget; since router 0.71.0 also storage it cannot use or write (node register, audit log, deletion journal, a cloud
secrets_file) and a node that did not wake (ADR-0200). Until router 0.34 the only channel was a list of German sentences in the Home Assistant state. This module
computes the problems independently of MQTT, as records with a stable code; Home Assistant, `/metrics`,
`GET /admin/problems` and the web UI all read them from here.

Record: {"code", "severity", "node", "subject", "params", "message"}
- `code` is fixed snake_case English from CATALOGUE; it never carries a value.
- `severity` is fixed per code: `critical` when requests fail or a configured tier drops out right now, `warning` when
  the router still serves but degraded or blind (ADR-0101).
- `node` is the node the problem is about (None if none), `subject` the second identity where one code can occur several
  times on the same node or without one: the role, the cloud provider, the model. Both come from the configuration, the
  agent registry or the models a node reports, so the label set of `skirnir_problem` stays bounded.
- `params` are the values of the message; free text from elsewhere (an agent's update message, the version check error)
  stays here and never becomes a metric label.
- `message` is the text in the requested language (`router.problem_language`, default `de` = the texts Home Assistant
  automations have matched since router 0.1).

Not to be confused with `outcome.Problem`, the expected outcome of a single request.
"""

import time

from . import state

SEVERITIES = ("warning", "critical")
LANGUAGES = ("de", "en")

# code -> (severity, {language: template}). Templates use str.format with the record's params; the values are substituted
# once and never expanded again, so a reported name cannot inject a placeholder. The German texts are byte for byte those
# of router 0.34 (Home Assistant automations match them).
CATALOGUE = {
    "no_node_online": ("critical", {
        "de": "kein Knoten online",
        "en": "no node online"}),
    "role_not_servable": ("critical", {
        "de": "Rolle {role} nicht bedienbar",
        "en": "role {role} cannot be served"}),
    "agent_heartbeat_missing": ("warning", {
        "de": "Knoten {node}: kein Agent-Heartbeat seit {minutes} min",
        "en": "node {node}: no agent heartbeat for {minutes} min"}),
    "ram_spill": ("warning", {
        "de": "Knoten {node}: {model} liegt zu {gib:.1f} GiB im Arbeitsspeicher (rechnet langsam auf der CPU)",
        "en": "node {node}: {model} has {gib:.1f} GiB in system RAM (runs slowly on the CPU)"}),
    "agent_free_vram_mismatch": ("warning", {
        "de": "Knoten {node}: meldet {free:.1f} GiB freien VRAM, neben {loaded:.1f} GiB geladenen Modellen passen nur {room:.1f} GiB (Agent-Meldung unplausibel)",
        "en": "node {node}: reports {free:.1f} GiB free VRAM, but only {room:.1f} GiB fit next to {loaded:.1f} GiB of loaded models (agent report implausible)"}),
    "agent_idle_while_generating": ("warning", {
        "de": "Knoten {node}: meldet {util} % GPU-Last, waehrend er Ausgabe fuer den Router erzeugt (Agent-Meldung unplausibel)",
        "en": "node {node}: reports {util} % GPU load while it generates output for the router (agent report implausible)"}),
    "gpu_guard": ("warning", {
        "de": "Knoten {node}: GPU-Schutz {guard_state} ({reason})",
        "en": "node {node}: GPU guard {guard_state} ({reason})"}),
    "agent_update_failed": ("warning", {
        "de": "Agent-Update auf {node} fehlgeschlagen: {message}",
        "en": "agent update on {node} failed: {message}"}),
    "agent_update_stalled": ("warning", {
        "de": "Agent-Update auf {node} haengt ({message})",
        "en": "agent update on {node} is stalled ({message})"}),
    "ollama_update_failed": ("warning", {
        "de": "Ollama-Update auf {node} fehlgeschlagen: {message}",
        "en": "Ollama update on {node} failed: {message}"}),
    "ollama_update_stalled": ("warning", {
        "de": "Ollama-Update auf {node} haengt ({message})",
        "en": "Ollama update on {node} is stalled ({message})"}),
    "ollama_update_spill": ("warning", {
        "de": "Knoten {node}: {model} liegt seit Ollama {version} zu {gib:.1f} GiB im Arbeitsspeicher, unter {baseline_version} {baseline_gib:.1f} GiB",
        "en": "node {node}: {model} has {gib:.1f} GiB in system RAM since Ollama {version}, {baseline_gib:.1f} GiB under {baseline_version}"}),
    "ollama_update_quality": ("warning", {
        "de": "Knoten {node}: {model} beantwortet unter Ollama {version} {lost} von {compared} Proben falsch, die unter {baseline_version} stimmten ({gained} neu richtig; {kinds}); der Rollout wartet",
        "en": "node {node}: {model} fails {lost} of {compared} probes under Ollama {version} that passed under {baseline_version} ({gained} newly passed; {kinds}); the rollout holds"}),
    "ollama_update_quality_unclear": ("warning", {
        "de": "Knoten {node}: Qualitaetspruefung von Ollama {version} unklar ({reason}); der Rollout wartet",
        "en": "node {node}: quality check of Ollama {version} is unclear ({reason}); the rollout holds"}),
    "ollama_rollout_held": ("warning", {
        "de": "Ollama-Rollout von {version} wartet: mehr im Arbeitsspeicher als unter der vorigen Version auf {nodes}",
        "en": "Ollama rollout of {version} holds: more in system RAM than under the previous version on {nodes}"}),
    "ollama_version_check_failing": ("warning", {
        "de": "Ollama-Versionspruefung scheitert: {error}",
        "en": "Ollama version check is failing: {error}"}),
    "prefix_affinity_without_clients": ("warning", {
        "de": "Praefix-Affinitaet ist fuer {roles} an, aber client_auth kennt keine Clients: ohne Client-Identitaet wirkt sie nicht",
        "en": "prefix affinity is on for {roles}, but client_auth has no clients: without a client identity it does nothing"}),
    "cloud_budget_exhausted": ("critical", {
        "de": "Cloud {provider}: Monatsbudget erschoepft ({spend:.2f}/{budget:.2f})",
        "en": "cloud {provider}: monthly budget exhausted ({spend:.2f}/{budget:.2f})"}),
    "cloud_budget_warning": ("warning", {
        "de": "Cloud {provider}: {percent:.0f} % des Monatsbudgets ({spend:.2f}/{budget:.2f})",
        "en": "cloud {provider}: {percent:.0f} % of the monthly budget ({spend:.2f}/{budget:.2f})"}),
    # ADR-0200: storage and wake failures the operator must act on, until then only a journal line each.
    "node_register_damaged": ("critical", {
        "de": "nodes.json war unbrauchbar ({reason}) und liegt jetzt als {copy}; der Router laeuft mit leerem Knotenregister: die Kopie bei gestopptem Router zurueckspielen (oder eine Sicherung) oder die Knoten neu freigeben",
        "en": "nodes.json was unusable ({reason}) and is kept as {copy}; the router runs with an empty node register: restore the copy (or a backup) while the router is stopped, or approve the nodes again"}),
    "node_register_damaged_not_moved": ("critical", {
        "de": "nodes.json ist unbrauchbar ({reason}) und liess sich nicht beiseitelegen ({error}); der Router laeuft mit leerem Knotenregister und speichert es nicht, damit {path} erhalten bleibt: die Datei reparieren oder zurueckspielen und den Router neu starten",
        "en": "nodes.json is unusable ({reason}) and could not be moved aside ({error}); the router runs with an empty node register and does not save it, so {path} stays as it is: repair or restore the file and restart the router"}),
    "node_register_not_writable": ("warning", {
        "de": "Knotenregister {path} nicht schreibbar ({reason}): Freigaben, Richtlinien und gelernte Grundlasten seit dem letzten Speichern gehen bei einem Neustart verloren",
        "en": "node register {path} is not writable ({reason}): approvals, policies and learned baselines since the last save are lost on a restart"}),
    "audit_log_not_writable": ("warning", {
        "de": "Audit-Log {path} nicht schreibbar ({reason}): Sicherheitsereignisse stehen nur im Journal",
        "en": "audit log {path} is not writable ({reason}): security events are only in the journal"}),
    "deletion_journal_not_writable": ("warning", {
        "de": "Loeschjournal {path} nicht schreibbar ({reason}): {pending} Loeschung(en) warten im Speicher; nach einem Neustart braechte eine Datenbank-Wiederherstellung sie zurueck",
        "en": "deletion journal {path} is not writable ({reason}): {pending} deletion(s) wait in memory; after a restart, a database restore would bring them back"}),
    "deletion_journal_incomplete": ("warning", {
        "de": "Loeschjournal {path} fehlen {dropped} Loeschung(en) (mehr als {limit} warteten, waehrend es nicht schreibbar war): eine Datenbank-Wiederherstellung braechte sie zurueck; sobald es schreibbar ist, eine neue Datenbanksicherung anlegen",
        "en": "deletion journal {path} is missing {dropped} deletion(s) (more than {limit} waited while it was not writable): a database restore would bring them back; take a new database backup once it is writable"}),
    "cloud_secrets_file_unreadable": ("critical", {
        "de": "Cloud {provider}: secrets_file {path} nicht lesbar ({reason}), kein API-Schluessel: der Anbieter faellt als Stufe aus",
        "en": "cloud {provider}: secrets_file {path} is not readable ({reason}), no API key: the provider drops out as a tier"}),
    "node_wake_failed": ("warning", {
        "de": "Knoten {node}: Aufwecken ueber {waker} fehlgeschlagen ({reason})",
        "en": "node {node}: wake via {waker} failed ({reason})"}),
    # ADR-0219: one model's breaker on a node is open or probing; the node and its other models keep serving
    "model_failing": ("warning", {
        "de": "Knoten {node}: {model} scheitert wiederholt ({reason}), sein Breaker ist {breaker}; die uebrigen Modelle des Knotens bedienen weiter",
        "en": "node {node}: {model} keeps failing ({reason}), its breaker is {breaker}; the node's other models keep serving"}),
}
CODES = tuple(CATALOGUE)


def make(code, node=None, subject=None, **params):
    """A record without message. `code` must be in CATALOGUE (a programming error otherwise, not an input)."""
    severity, _ = CATALOGUE[code]
    if node is not None:
        params["node"] = node
    return {"code": code, "severity": severity, "node": node, "subject": subject, "params": params}


def message(record, lang):
    """The record's text in `lang` (one of LANGUAGES)."""
    return CATALOGUE[record["code"]][1][lang].format(**record["params"])


def language(cfg=None):
    """The configured language of problem texts (router.problem_language)."""
    return getattr(cfg or state.CFG, "problem_language", "de")


def unservable_roles(now):
    """(unservable, limited): roles no online node could serve at all, and roles not servable now only because their
    nodes are busy (a game), which is intended and not a problem. Pure view, no breaker switching."""
    from . import scheduler   # late: scheduler imports nodes, which pull in much of the router
    unservable, limited = [], []
    for _exposed, role in state.CFG.roles.items():
        if scheduler.choose(role, role["tiers"], None, now):   # view: no probe_breakers (ADR-0108)
            continue
        (limited if scheduler.role_possible_when_free(role) else unservable).append(role["name"])
    return unservable, limited


def compute(now=None, unservable=None, lang=None):
    """All active problems as records with message, in a fixed order (the order of the Home Assistant list since
    router 0.1). `unservable` lets ha_snapshot pass the role verdict it computed anyway; None computes it here."""
    now = now or time.time()
    lang = lang or language()
    online = [n for n in state.NODES.values() if n.state != "offline"]
    if unservable is None:
        unservable, _ = unservable_roles(now)
    out = []
    if not online:
        out.append(make("no_node_online"))
    for name in unservable:
        out.append(make("role_not_servable", subject=name, role=name))
    # Agent failure: node reachable, but the heartbeat agent, which has reported before, is silent.
    # Without an agent, there is no busy detection -> a game would no longer evict the large model.
    for n in online:
        if n.hb_ts and now - n.hb_ts > state.CFG.agent_missing_s:
            out.append(make("agent_heartbeat_missing", node=n.name, minutes=int((now - n.hb_ts) // 60)))
    # Router 0.9.2: a loaded model that Ollama had to place partly in system RAM runs there on the CPU, every request is many
    # times slower. Nothing fails, so without this fact it only shows as slow answers.
    if state.CFG.ram_spill_problem_gib > 0:
        for n in online:
            for m, g in sorted(n.ram_spill.items()):
                if g >= state.CFG.ram_spill_problem_gib:
                    out.append(make("ram_spill", node=n.name, subject=m, model=m, gib=g))
    # ADR-0142 (TM-07): an approved agent's reports contradict each other or what the router observes.
    for n in online:
        m = n.report_mismatch
        if "free_vram" in m:
            out.append(make("agent_free_vram_mismatch", node=n.name, free=m["free_vram"]["free"],
                            loaded=m["free_vram"]["loaded"], room=m["free_vram"]["room"]))
        if "gpu_idle" in m:
            out.append(make("agent_idle_while_generating", node=n.name, util=m["gpu_idle"]["util"]))
    # GPU guard (Agent >= 0.7.0): unavailable (limit not settable), deselected (operator decision: counts as a problem),
    # voltage/temperature/hardware warning. Only if the router should consider this node's status. A node without a GPU
    # (gpu_present false, router 0.36.0, ADR-0102) has nothing to guard: no gpu_guard problem, whatever its agent reports.
    if state.CFG.gpu_guard["enabled"]:
        for n in online:
            g = n.guard or {}
            if n.gpu_present and n.guard_policy and g.get("problem") and n.guard_state(now) is not None:
                reason = g.get("reason") or ", ".join(g.get("warnings") or []) or "?"
                out.append(make("gpu_guard", node=n.name, guard_state=g.get("state"), reason=reason))
    # ADR-0175: the prefix affinity keys a conversation on its client's identity. Without configured clients no request
    # has one, and the switch would do nothing without a word (router 0.62.0, after the follow-up review).
    affinity_roles = sorted(name for name, r in state.CFG.roles.items() if r.get("prefix_affinity"))
    if affinity_roles and not ((getattr(state.CFG, "client_auth", None) or {}).get("clients") or {}):
        out.append(make("prefix_affinity_without_clients", roles=", ".join(affinity_roles)))
    from . import agentupdate, auth, cloud, deletion_journal, ollamaupdate, registry, wakers   # late: they import this one
    out += agentupdate.problems(now)    # failed or hanging agent updates
    out += ollamaupdate.problems(now)   # failed or hanging Ollama updates, persistently failing version check
    out += cloud.budget_problems()      # budget warning/exhaustion
    # ADR-0200: storage and wake failures, after the codes above so the Home Assistant list keeps its order
    out += registry.storage_problems()            # damaged or unwritable nodes.json
    out += auth.audit_problems()                  # audit log not writable (TM-15)
    out += deletion_journal.journal_problems()    # deletion journal not writable or incomplete (TM-12)
    out += cloud.key_problems()                   # secrets_file missing or unreadable
    out += wakers.wake_problems()                 # a node that did not wake
    # ADR-0219: a model whose breaker on a node is not closed (the node's own breaker is in the node's state)
    for n in online:
        for m, mb in sorted(n.model_breakers.items()):
            if mb.breaker != "closed":
                out.append(make("model_failing", node=n.name, subject=m, model=m, breaker=mb.breaker, reason=mb.reason))
    for r in out:
        r["message"] = message(r, lang)
    return out


def metric_rows(records):
    """Rows for the gauge skirnir_problem{code,severity,node,subject}: the number of active problems per label set
    (normally 1; equal label sets are summed so no series appears twice)."""
    counts = {}
    for r in records:
        key = (r["code"], r["severity"], r["node"] or "", r["subject"] or "")
        counts[key] = counts.get(key, 0) + 1
    return [({"code": c, "severity": s, "node": n, "subject": j}, v) for (c, s, n, j), v in sorted(counts.items())]


def view(records):
    """For GET /admin/problems and the UI."""
    return {"problems": records, "count": len(records),
            "by_severity": {s: sum(1 for r in records if r["severity"] == s) for s in SEVERITIES}}
