// Control UI script (ADR-0128): served as /ui.js, so the Content-Security-Policy needs no 'unsafe-inline' for script.
// Concept: design/control-ui.md. A start page with key figures and deep links as URL fragments (ADR-0163); every view is
// built from DOM nodes by h(), never from HTML strings, so names from agents, nodes and clients stay text (ADR-0164, TM-03);
// configuration changes are saved from one bar, actions confirm in a page dialog (ADR-0165).
// Elements name their action in data-click / data-change / data-input (arguments as JSON in data-args); the delegated
// listeners at the end of this file call ACTIONS. No inline handler, no string evaluated as code.
// Expected conditions are values here too (AGENTS.md, explicit control flow): api() returns {ok, status, data, error};
// try/catch only at the browser's boundaries (fetch, JSON of a response, localStorage), each marked.

// ---- Language: skirnir.lang in the browser, else navigator.language. Source strings are German; t() is the identity for German ----
let LANG = '';
try { LANG = localStorage.getItem('skirnir.lang') || ''; } catch { /* boundary: storage may be blocked */ }
if (LANG !== 'de' && LANG !== 'en') LANG = String(navigator.language || 'de').toLowerCase().startsWith('de') ? 'de' : 'en';
document.documentElement.lang = LANG;
const LOCALE = LANG === 'de' ? 'de-CH' : 'en-GB';
const I18N_EN = {   // German source -> English; 'tag>Text' = only for text nodes in that element
  "Alle Modelle →": "All models →",
  "Alle Rollen →": "All roles →",
  "Einstellungen und Aktionen: Knoten anklicken": "Settings and actions: open the node",
  "Entscheidungen zu diesem Modell →": "Decisions for this model →",
  "Entscheidungen zu dieser Rolle →": "Decisions for this role →",
  "Experimente": "Experiments",
  "GPU {u} %": "GPU {u} %",
  "Messen, Benchmark und Preise: Modell anklicken": "Measure, benchmark and prices: open the model",
  "Noch keine Rolle. Lege unten eine an.": "No role yet. Add one below.",
  "Preis je 1 Mio. Tokens": "Price per 1M tokens",
  "Preise und Kontext": "Prices and context",
  "Stufe {n}": "Tier {n}",
  "Stufen": "Tiers",
  "VRAM-Bedarf": "VRAM need",
  "Wo es läuft": "Where it runs",
  "global ({v})": "global ({v})",
  "jetzt bereit": "ready now",
  "kein Knoten": "no node",
  "nach Umschalten (Stufe {n})": "after switching (tier {n})",
  "ohne Agent (statisch)": "no agent (static)",
  "{f} frei von {t} · fremd {o}": "{f} free of {t} · foreign {o}",
  "{i} / {m}": "{i} / {m}",
  "{i} / {o} je 1 Mio. Tokens": "{i} / {o} per 1M tokens",
  "Ändern: Rolle anklicken": "To change one, open the role",
  "noch nie": "never",
  "vor {n} s": "{n} s ago",
  "vor {n} min": "{n} min ago",
  "vor {n} h": "{n} h ago",
  "Router nicht erreichbar": "Router unreachable",
  "Lädt …": "Loading …",
  "Router nicht erreichbar – letzte Daten {a}": "Router unreachable – last data {a}",
  "versuche erneut": "retrying",
  "Veraltet – letzte Daten {a}": "Stale – last data {a}",
  "Live": "Live",
  "Deploy": "Deploy",
  "Die Seite kam ohne TLS; Passwort und Daten gehen im Klartext": "This page came without TLS; password and data travel in plain text",
  "KEIN TLS": "NO TLS",
  "Client-Authentifizierung am API-Port": "Client authentication on the API port",
  "Client-Auth": "Client auth",
  "{n} aktive Probleme": "{n} active problems",
  "{n} Agenten warten auf Freigabe": "{n} agents waiting for approval",
  "ungespeicherte Änderungen": "unsaved changes",
  "Budget fast oder ganz aufgebraucht": "Budget nearly or fully used",
  "auf System nachsehen": "check System",
  "Übersicht": "Overview",
  "Knoten": "Nodes",
  "Knoten {n}": "Node {n}",
  "Rollen": "Roles",
  "Rolle {n}": "Role {n}",
  "Ausprobieren": "Try it",
  "Client {n}": "Client {n}",
  "Modelle": "Models",
  "Modell {n}": "Model {n}",
  "Verkehr": "Traffic",
  "Entscheidungen": "Decisions",
  "Einstellungen": "Settings",
  "Probleme": "Problems",
  "Problem {n}": "Problem {n}",
  "Router nicht erreichbar: {e}": "Router unreachable: {e}",
  "Unterbereiche": "Sub-sections",
  "Nicht abrufbar: {e}": "Unavailable: {e}",
  "Messruhe": "quiet",
  "Messruhe bis {u} ({r}): kein Entladen, kein Vorwärmen": "quiet until {u} ({r}): no unloading, no prewarming",
  "schläft": "asleep",
  "schläft seit {t} (vom Agenten gemeldet)": "asleep since {t} (reported by the agent)",
  "leert sich": "draining",
  "nimmt keine neuen Anfragen an, bis die laufenden fertig sind": "takes no new requests until the running ones are done",
  "GPU-Schutz": "GPU guard",
  "Speicherdruck": "memory pressure",
  "wenig freier Arbeitsspeicher auf dem Rechner": "little free RAM on the machine",
  "VRAM: {l} GiB Modelle, {f} GiB fremd, {r} GiB frei von {t} GiB": "VRAM: {l} GiB models, {f} GiB foreign, {r} GiB free of {t} GiB",
  "GPU {u} % · {f} frei von {t} · fremd {o}": "GPU {u} % · {f} free of {t} · foreign {o}",
  "keine GPU": "no GPU",
  "keine GPU-Werte (kein Agent)": "no GPU values (no agent)",
  "{g} GiB im RAM": "{g} GiB in RAM",
  "ein Teil liegt im Arbeitsspeicher und läuft auf der CPU: jede Anfrage ist viel langsamer": "part of it sits in system RAM and runs on the CPU: every request is much slower",
  "nichts geladen": "nothing loaded",
  "Anfragen {i} / {m}": "Requests {i} / {m}",
  "{n} wartend": "{n} waiting",
  "kritisch": "critical",
  "Warnung": "warning",
  "Freigabe": "Approval",
  "Agent {n} wartet auf Freigabe": "Agent {n} is waiting for approval",
  "Braucht Aufmerksamkeit": "Needs attention",
  "Alle Probleme →": "All problems →",
  "Alles in Ordnung: keine aktiven Probleme, kein Agent wartet auf Freigabe.": "All clear: no active problems, no agent waiting for approval.",
  "{f} frei · {b} belegt · {o} offline": "{f} free · {b} busy · {o} offline",
  "Alle Knoten →": "All nodes →",
  "Noch kein Knoten: Agenten melden sich selbst an und erscheinen unter Knoten zur Freigabe.": "No node yet: agents register themselves and appear under Nodes for approval.",
  "Letzte Ereignisse": "Recent events",
  "Alle Ereignisse →": "All events →",
  "Anfragen jetzt": "Requests now",
  "laufend": "running",
  "wartend": "waiting",
  "sammelt …": "collecting …",
  "{r} / min · {s} Tokens/s": "{r} / min · {s} tokens/s",
  "Anfragen pro Minute, letzte 10 Minuten: {v}": "Requests per minute, last 10 minutes: {v}",
  "Fehleranteil": "Error share",
  "in den letzten 30 s": "in the last 30 s",
  "heute {e} von {r} ({p})": "today {e} of {r} ({p})",
  "Fehleranteil, letzte 10 Minuten: {v}": "Error share, last 10 minutes: {v}",
  "Cloud im Monat": "Cloud this month",
  "keine Cloud-Anbieter konfiguriert (router.cloud)": "no cloud providers configured (router.cloud)",
  "von {b} Budget ({p})": "of {b} budget ({p})",
  "kein Budget": "no budget",
  "am vollsten: {n} {p}": "fullest: {n} {p}",
  "fehlgeschlagen": "failed",
  "offen": "open",
  "Agent {v} hinterlegt · {n} offen": "Agent {v} staged · {n} open",
  "kein Agent-Update hinterlegt": "no agent update staged",
  "Ollama {v} · {n} offen": "Ollama {v} · {n} open",
  "Ollama-Versionsprüfung fehlgeschlagen": "Ollama version check failed",
  "Ollama-Version noch nicht geprüft": "Ollama version not checked yet",
  "Ollama-Rollout angehalten": "Ollama rollout held",
  "{n} Update(s) laufen": "{n} update(s) running",
  "Gedächtnis": "Memory",
  "Outbox aus": "Outbox off",
  "Hindsight: {s}": "Hindsight: {s}",
  "Outbox {s} · älteste {a}": "Outbox {s} · oldest {a}",
  "{n} warten auf Prüfung": "{n} awaiting review",
  "nichts wartet auf Prüfung": "nothing awaits review",
  "{n} tot": "{n} dead",
  "{n} Löschungen hängen": "{n} deletions stuck",
  "keine Ereignisse in den letzten Einträgen": "no events in the latest entries",
  "Jeder Agent meldet sich mit seinem Schlüssel; neue warten auf Freigabe. Fakten (GPU, VRAM, MAC) kommen vom Agenten, die Policy setzt du in der Ansicht des Knotens.": "Every agent registers with its key; new ones wait for approval. Facts (GPU, VRAM, MAC) come from the agent; you set the policy in the node's view.",
  "Warten auf Freigabe": "Waiting for approval",
  "Im Betrieb": "In service",
  "verbunden": "connected",
  "nicht verbunden": "not connected",
  "Noch kein Knoten. Ein Agent meldet sich nach der Installation selbst an (docs/install-agent.md) und wartet hier auf Freigabe.": "No node yet. An agent registers itself after installation (docs/install-agent.md) and waits here for approval.",
  "Gesperrt": "Revoked",
  "wieder freigeben": "approve again",
  "löschen": "delete",
  "wartet auf Freigabe": "awaiting approval",
  "Rechner": "Machine",
  "Schlüssel": "Key",
  "von": "from",
  "seit": "since",
  "freigeben": "approve",
  "gesperrt": "revoked",
  "Diesen Knoten gibt es nicht (mehr).": "This node does not exist (any more).",
  "Zustand": "State",
  "Entscheidungen zu diesem Knoten →": "Decisions for this node →",
  "Betrieb": "Operations",
  "Anfragen": "requests",
  "{i} von {m} laufend": "{i} of {m} running",
  "nicht beachtet": "ignored",
  "Schlaf": "Sleep",
  "Verbindung": "Connection",
  "Tunnel": "Tunnel",
  "Heartbeat {a}": "heartbeat {a}",
  "Auslastung": "Utilisation",
  "{f} frei · {u} belegt · {t} gesamt": "{f} free · {u} used · {t} total",
  "fremd": "foreign",
  "Baseline {b}": "baseline {b}",
  "Kindprozesse": "Child processes",
  "Arbeitsspeicher": "System RAM",
  "{a} frei von {t}": "{a} free of {t}",
  "Ollama-Runner": "Ollama runners",
  "{c} Prozesse · {m} MiB": "{c} processes · {m} MiB",
  "Ollama-Einstellungen": "Ollama settings",
  "keine gesetzt": "none set",
  "Server-Profil": "Server profile",
  "nicht gesetzt": "not set",
  "Digest {d}": "digest {d}",
  "Hinweise zum Knoten": "Notes on the node",
  "Schlüsselaustausch des Tunnels": "Tunnel key exchange",
  "{v} VRAM · {r} RAM": "{v} VRAM · {r} RAM",
  "Geladen": "Loaded",
  "Auf dem Knoten": "On the node",
  "geladen": "loaded",
  "Standby-Ollama": "Standby Ollama",
  "Der Router führt diesen Knoten nicht im Betrieb: er wartet auf Freigabe oder ist gesperrt.": "The router does not run this node: it is waiting for approval or revoked.",
  "sperren": "revoke",
  "auf {v} aktualisieren": "update to {v}",
  "Ollama auf {v} aktualisieren": "update Ollama to {v}",
  "Agent": "Agent",
  "Status": "Status",
  "freigegeben": "approved",
  "Agent-Version": "Agent version",
  "neue Version hinterlegt": "new version staged",
  "Ollama-Version": "Ollama version",
  "Agent ≥ 0.12.1 nötig": "agent ≥ 0.12.1 needed",
  "Der Agent meldet erst ab 0.12.1, ob er Ollama steuert; bis dahin schickt der Router keine Ollama-Updates": "the agent reports from 0.12.1 on whether it controls Ollama; until then the router sends no Ollama updates",
  "neuere Ollama-Version verfügbar": "newer Ollama release available",
  "{g} GiB gelernt ({n} Proben)": "{g} GiB learned ({n} samples)",
  "noch nichts gelernt": "nothing learned yet",
  "Policy": "Policy",
  "Wirkt sofort beim Ändern eines Felds.": "Takes effect as soon as a field changes.",
  "Wake-on-LAN, wenn der Router den Knoten braucht": "Wake-on-LAN when the router needs the node",
  "Gewicht": "Weight",
  "Anteil bei gleich guten Knoten": "share among equally good nodes",
  "gleichzeitig": "concurrent",
  "gleichzeitige Anfragen (Admission); leer = Default aus der Konfiguration; sollte OLLAMA_NUM_PARALLEL des Rechners entsprechen": "concurrent requests (admission); empty = default from the configuration; should match the machine's OLLAMA_NUM_PARALLEL",
  "busy ab GPU": "busy from GPU",
  "busy ab dieser GPU-Auslastung in % (mit >= 1 GiB fremdem VRAM); leer = global (Einstellungen › Busy-Erkennung)": "busy from this GPU utilisation in % (with >= 1 GiB foreign VRAM); empty = global (Settings › Busy detection)",
  "busy ab fremd": "busy from foreign",
  "busy ab so viel fremdem VRAM über der Baseline in GiB; leer = global. Kleine Karten brauchen kleinere Werte: auf 16 GiB neben 8 GiB Ollama bleibt einem Spiel nie 6 GiB": "busy from this much foreign VRAM above the baseline in GiB; empty = global. Small cards need smaller values: on 16 GiB next to 8 GiB of Ollama a game never gets 6 GiB",
  "GPU-Schutz beachten": "Honour GPU guard",
  "Router beachtet den GPU-Schutz-Status dieses Agenten: Deckel 1 in Stufe 2, Score-Abzug bei Hochlast, Probleme an HA. Aus z. B. für Karten ohne 12V-2x6-Stecker; der Agent setzt sein Power-Limit trotzdem": "router honours this agent's GPU guard status: cap 1 in stage 2, score penalty under high load, problems to HA. Off e.g. for cards without a 12V-2x6 connector; the agent still sets its power limit",
  "MQTT-Gerät in HA": "MQTT device in HA",
  "Auto-Update": "Auto-update",
  "Router bringt diesen Agenten selbsttätig auf die hinterlegte Version (Kanarienvogel zuerst, dann die anderen nach der Wartezeit); nur im Leerlauf": "router updates this agent automatically to the staged version (canary first, then the others after the waiting time); only when idle",
  "Ollama-Auto-Update": "Ollama auto-update",
  "Nicht verfügbar: {r}": "Not available: {r}",
  "Router bringt Ollama auf diesem Knoten selbsttätig auf die neueste Version: nur im Nachtfenster, Kanarienvogel zuerst, nur im Leerlauf. Voraussetzung: Ollama läuft als Kind des Agenten": "router updates Ollama on this node automatically to the latest release: only in the night window, canary first, only when idle. Requires Ollama running as a child of the agent",
  "Baseline aus der Policy: {g} GiB": "Baseline from the policy: {g} GiB",
  "Agent-Update": "Agent update",
  "hinterlegt": "staged",
  "Dateien": "Files",
  "Signatur": "Signature",
  "signiert": "signed",
  "unsigniert": "unsigned",
  "Hybrid-Signatur (ML-DSA-65)": "Hybrid signature (ML-DSA-65)",
  "nur Ed25519": "Ed25519 only",
  "an": "on",
  "aus": "off",
  "Kanarienvogel": "Canary",
  "Kanarienvogel {c}, danach {h} h warten": "canary {c}, then wait {h} h",
  "kein Kanarienvogel": "no canary",
  "kein Agent-Update hinterlegt (deploy.py --agent legt Binaries und Manifest auf den Router)": "no agent update staged (deploy.py --agent puts binaries and manifest on the router)",
  "Ollama-Update": "Ollama update",
  "neueste Ollama-Version": "latest Ollama release",
  "geprüft {t}": "checked {t}",
  "Versionsprüfung fehlgeschlagen: {e}": "version check failed: {e}",
  "noch nicht geprüft": "not checked yet",
  "Fenster": "Window",
  "Fenster {a}–{b}": "window {a}–{b}",
  "jetzt offen": "open now",
  "jederzeit": "any time",
  "Rollout von {v} wartet, mehr im Arbeitsspeicher als vorher: {n}": "rollout of {v} holds, more in system RAM than before: {n}",
  "jetzt prüfen": "check now",
  "Je Knoten": "Per node",
  "noch kein Agent registriert": "no agent registered yet",
  "erst nach Umschalten: der Router hält den OpenAI-Server an und der Standby-Ollama übernimmt (1–3 min)": "only after switching: the router holds the OpenAI server and the standby Ollama takes over (1–3 min)",
  "kein Knoten kann dieses Modell gerade bedienen": "no node can serve this model right now",
  "Clients sehen jede Rolle als <rolle>:latest. Die Rangliste gilt für Kaltstarts und als Qualitätsobergrenze; ein geladenes Modell der Liste gewinnt (warm zuerst), Rang 1 wird nach einer Spielphase wieder vorgeladen; busy_ok darf auf einem Spiel-Rechner laufen; ☁ = Cloud-Stufe, ↻ = erst nach Umschalten, ✕ = gerade kein Knoten.": "Clients see every role as <role>:latest. The ranking applies to cold starts and as a quality ceiling; a loaded model of the list wins (warm first), rank 1 is preloaded again after a game phase; busy_ok may run on a gaming machine; ☁ = cloud tier, ↻ = only after switching, ✕ = no node right now.",
  "Die Rolle {r} gibt es nicht (mehr).": "The role {r} does not exist (any more).",
  "neue Rolle, z. B. vision": "new role, e.g. vision",
  "neue Rolle": "new role",
  "+ Rolle": "+ role",
  "konkrete Modellnamen auch an Clients anbieten": "also offer concrete model names to clients",
  "geändert": "changed",
  "neu": "new",
  "leer = globale Einstellung (warm_first={v})": "empty = global setting (warm_first={v})",
  "warm zuerst": "warm first",
  "warm zuerst: global ({v})": "warm first: global ({v})",
  "warm zuerst: an": "warm first: on",
  "warm zuerst: aus (strikt nach Rang)": "warm first: off (strictly by rank)",
  "Prioritätsklasse beim Warten auf einen vollen Knoten: interactive vor normal vor batch (Alterung verhindert Verhungern)": "priority class when waiting for a full node: interactive before normal before batch (aging prevents starvation)",
  "Priorität": "Priority",
  "HA-Voice/AI-Task brauchen tools": "HA Voice/AI Task need tools",
  "⚠ eine Stufe ohne tools": "⚠ one tier without tools",
  "Cloud-Stufe(n): greift, wenn kein lokaler Knoten kann, eine Fähigkeit fehlt oder der Client execution: cloud verlangt - Datenklasse, Scan und Budget begrenzen": "cloud tier(s): used when no local node can, a capability is missing or the client demands execution: cloud - data class, scan and budget limit it",
  "Cloud-Stufen": "cloud tiers",
  "Cloud-Stufe": "cloud tier",
  "Rolle löschen": "Delete role",
  "Modell": "Model",
  "Modell der Stufe {n}": "Model of tier {n}",
  "Cloud: kein busy, kein VRAM": "cloud: no busy, no VRAM",
  "Stufe nach oben": "Move tier up",
  "Stufe nach unten": "Move tier down",
  "Stufe entfernen": "Remove tier",
  "+ Stufe": "+ tier",
  "Anteil der Anfragen läuft auf diesem Modell (auch kalt), Ergebnis geht an den Client - Kandidat mit echtem Verkehr messen": "a share of requests runs on this model (even cold), the result goes to the client - measure a candidate with real traffic",
  "Anteil der Anfragen läuft NACH der Antwort noch einmal auf diesem Modell; der Client merkt nichts, Tempo/Fehler/Usage (Client shadow) zeigen den Kandidaten": "a share of requests is run again on this model AFTER the answer; the client notices nothing, speed/errors/usage (client shadow) show the candidate",
  "+ einrichten": "+ set up",
  "Prozent der Anfragen": "percent of requests",
  "entfernen": "remove",
  "Rolle": "Role",
  "Eine Anfrage durch den Router: gewählter Knoten, Stufe, Modell, Kontext, Dauer, übersprungene Stufen mit Grund, Antwort.": "One request through the router: chosen node, tier, model, context, duration, skipped tiers with reason, answer.",
  "Rolle oder Modell": "Role or model",
  "num_ctx (optional)": "num_ctx (optional)",
  "routing.execution: auto = Rollenreihenfolge, local = nie Cloud, cloud = Cloud-Stufen zuerst": "routing.execution: auto = role order, local = never cloud, cloud = cloud tiers first",
  "routing.data_class: Deklaration; Cloud nur bis zur konfigurierten Grenze": "routing.data_class: declaration; cloud only up to the configured limit",
  "Datenklasse": "Data class",
  "Priorität: Rolle": "Priority: role",
  "thinking-Modelle (glm, qwen3.6, gpt-oss, granite) erzeugen sonst hunderte unsichtbare Denk-Token vor der Antwort": "thinking models (glm, qwen3.6, gpt-oss, granite) otherwise produce hundreds of invisible thinking tokens before the answer",
  "Nachdenken (think)": "Thinking (think)",
  "Prompt": "Prompt",
  "… läuft": "… running",
  "Senden": "Send",
  "Ergebnis erscheint hier: gewählter Knoten, Stufe, Modell, Kontext, Dauer, übersprungene Stufen mit Grund, Antwort.": "Result appears here: chosen node, tier, model, context, duration, skipped tiers with reason, answer.",
  "Lasttest": "Load test",
  "Modell und Prompt von oben, n Anfragen mit Parallelität c durch den Router; Sonden mit Priorität interactive alle 2 s zeigen, ob Sprachbefehle den Stau überholen.": "Model and prompt from above, n requests with concurrency c through the router; probes with priority interactive every 2 s show whether voice commands overtake the queue.",
  "parallel": "parallel",
  "alle 2 s eine Anfrage mit routing.priority interactive - ihre Wartezeit im Vergleich zeigt die Prioritätswirkung": "one request with routing.priority interactive every 2 s - its wait time in comparison shows the priority effect",
  "Priorität prüfen": "Check priority",
  "Lasttest starten": "Start load test",
  "Durchsatz, Latenz (Median / p95 / max), Wartezeit normal vs. interactive, Modellzeit, Verteilung auf Knoten.": "Throughput, latency (median / p95 / max), wait normal vs. interactive, model time, distribution across nodes.",
  "Wer den API-Port rufen darf. Identität über Secret (Bearer) und/oder Quell-IP; Rollen, Datenklasse und Cloud-Freigabe je Client. Ein neues Secret zeigt der Router genau einmal im Klartext, gespeichert wird nur der Hash.": "Who may call the API port. Identity by secret (Bearer) and/or source IP; roles, data class and cloud permission per client. The router shows a new secret exactly once in plain text; only its hash is stored.",
  "Neuer Client": "New client",
  "neuer Client, z. B. pi-voice (a-z, 0-9, -, _)": "new client, e.g. pi-voice (a-z, 0-9, -, _)",
  "Name": "Name",
  "Quell-IP(s), optional, Komma-getrennt": "source IP(s), optional, comma-separated",
  "Quell-IP(s)": "Source IP(s)",
  "Notiz, optional": "note, optional",
  "Notiz": "Note",
  "+ Client anlegen & Secret erzeugen": "+ create client & generate secret",
  "Den Client {n} gibt es nicht (mehr).": "The client {n} does not exist (any more).",
  "Alle Clients →": "All clients →",
  "Ändern: Client anklicken": "To change one, open the client",
  "Grenzen": "Limits",
  "zuletzt gesehen": "Last seen",
  "Standard": "default",
  "Modelle: {m}": "Models: {m}",
  "Budget {b}": "budget {b}",
  "{n}/min": "{n}/min",
  "{n} gleichzeitig": "{n} at once",
  "max. {n} MiB": "max {n} MiB",
  "Priorität bis {p}": "priority up to {p}",
  "Entscheidungen zu diesem Client →": "Decisions for this client →",
  "Interner Client des Routers: keine Einstellungen.": "Internal client of the router: no settings.",
  "keine Clients konfiguriert (client_auth.clients)": "no clients configured (client_auth.clients)",
  "noch nie gesehen": "never seen",
  "Start-Zufall im Speicher": "random at start, in memory only",
  "Secret (sha256 {p}…{r})": "Secret (sha256 {p}…{r})",
  "rotiert": "rotated",
  "intern": "internal",
  "aus der UI": "from the UI",
  "neues zufälliges Secret; das alte gilt sofort nicht mehr": "new random secret; the old one stops working immediately",
  "🔑 Secret erneuern": "🔑 Renew secret",
  "🔑 Secret erzeugen": "🔑 Generate secret",
  "Client löschen": "Delete client",
  "{n} Anfragen": "{n} requests",
  "{n} verboten": "{n} forbidden",
  "{n} gedrosselt": "{n} rate-limited",
  "Identität": "Identity",
  "kein Secret": "no secret",
  "befristet": "temporary",
  "Befristete Freigabe bis {u} ({r}): {m}": "Temporary grant until {u} ({r}): {m}",
  "Neues Secret – nur jetzt sichtbar:": "New secret – visible only now:",
  "kopieren": "copy",
  "In den Client eintragen (HA: API-Key im Ollama-Eintrag, Node-RED: apiKey der llm-config, sonst Authorization: Bearer …) und im Secret-Store ablegen. Der Router kennt nur den Hash; das alte Secret ist ab sofort ungültig.": "Enter it in the client (HA: API key in the Ollama entry, Node-RED: apiKey of the llm-config, otherwise Authorization: Bearer …) and keep it in the secret store. The router only knows the hash; the old secret is invalid from now on.",
  "kein Benchmark": "no benchmark",
  "Fehler": "errors",
  "{ph} je 1 Mio. Tokens": "{ph} per 1M tokens",
  "Kontext": "Context",
  "Katalog": "Catalog",
  "aus dem Katalog entfernen (nur Einträge aus der UI)": "remove from the catalog (UI entries only)",
  "unbekannt → Dateigröße +20 %": "unknown → file size +20 %",
  "gemessen": "measured",
  "auf {n}": "on {n}",
  "geschätzt": "estimated",
  "lädt das Modell bei 8k und 32k Kontext auf einem freien Knoten (~1 Min.)": "loads the model at 8k and 32k context on a free node (~1 min)",
  "neu messen": "re-measure",
  "Messen": "Measure",
  "standardisierter Warm-Benchmark (~30 s)": "standardised warm benchmark (~30 s)",
  "Token": "tokens",
  "VRAM-Bedarf = Gewichte + Kontext-Kosten × Kontextgröße + {o} GiB Reserve; gemessen wird bei 8k und 32k Kontext auf einem freien Knoten. Cloud-Modelle (☁) brauchen kein VRAM; ihre Preise (je 1 Mio. Tokens) speisen Budget und Usage.": "VRAM need = weights + context cost × context size + {o} GiB reserve; measured at 8k and 32k context on a free node. Cloud models (☁) need no VRAM; their prices (per 1M tokens) feed budget and usage.",
  "Das Modell {m} kennt der Router nicht (mehr).": "The router does not know the model {m} (any more).",
  "Neues Cloud-Modell": "New cloud model",
  "Cloud-Modell in den Katalog aufnehmen: Name im Router (z. B. openai:gpt-5.4), Anbieter, Name beim Anbieter (leer = Teil nach dem Doppelpunkt), Preise je 1 Mio. Tokens, Kontext": "Add a cloud model to the catalog: name in the router (e.g. openai:gpt-5.4), provider, name at the provider (empty = part after the colon), prices per 1M tokens, context",
  "☁ neues Cloud-Modell, z. B. openai:gpt-5.4": "☁ new cloud model, e.g. openai:gpt-5.4",
  "Name im Router": "Name in the router",
  "Anbieter": "Provider",
  "Name beim Anbieter (optional)": "name at the provider (optional)",
  "Name beim Anbieter": "Name at the provider",
  "+ aufnehmen": "+ add",
  "Speicher des Modells ohne Kontext": "memory of the model without context",
  "Gewichte": "Weights",
  "Zuwachs pro 1000 Token Kontext (KV-Cache)": "growth per 1000 tokens of context (KV cache)",
  "Kontext-Kosten": "Context cost",
  "Gewichte + Kontext + Reserve; bei Cloud: Preis in / out": "weights + context + reserve; for cloud: price in / out",
  "Quelle": "Source",
  "Benchmark: gen tok/s · prompt tok/s · TTFT | passiv: EWMA der letzten Anfragen · Fehlerrate": "benchmark: gen tok/s · prompt tok/s · TTFT | passive: EWMA of recent requests · error rate",
  "Tempo (warm)": "Speed (warm)",
  "Modelle im Katalog (☁), Stufe nur in Rollen, die es erlauben; Datenklasse, Credential-Scan und Budget begrenzen.": "Models in the catalog (☁), a tier only in roles that allow it; data class, credential scan and budget set the limits.",
  "Cloud global": "Cloud overall",
  "Datenklasse Standard": "Default data class",
  "Datenklasse max. für Cloud": "Highest data class for the cloud",
  "Credential-Scan": "Credential scan",
  "Ausgaben Monat / Budget": "Spend month / budget",
  "Region · Datenklasse max.": "Region · data class max.",
  "deaktiviert": "disabled",
  "kein Schlüssel": "no key",
  "aktiv": "active",
  "Cloud global aus": "cloud globally off",
  "institutionell (ADR-0099): eigene Datenklassen-Grenze statt der globalen": "institutional (ADR-0099): own data class limit instead of the global one",
  "institutionell": "institutional",
  "Je Client im Monat": "Per client this month",
  "Aus /metrics alle 3 s; die Verläufe der letzten 10 Minuten entstehen im Browser, „gesamt“ = seit Beginn der Aufzeichnung (überlebt Neustarts), Tage aus usage.json.": "From /metrics every 3 s; the histories of the last 10 minutes are built in the browser, “total” = since recording began (survives restarts), days from usage.json.",
  "Anfragen / min": "Requests / min",
  "Antwort-Tokens / s": "Response tokens / s",
  "GPU-Auslastung %": "GPU utilisation %",
  "VRAM frei GiB": "VRAM free GiB",
  "Laufend · wartend": "Running · waiting",
  "Anfragen je Tag": "Requests per day",
  "30 Tage, Fehler rot, Linie = Tokens (k)": "30 days, errors red, line = tokens (k)",
  "Antwortzeiten gesamt": "Response times, total",
  "Sekunden je Anfrage": "seconds per request",
  "Anfragen gesamt nach Knoten": "Requests, total, by node",
  "… nach Rolle": "… by role",
  "… nach Client": "… by client",
  "Tempo je Modell": "Speed per model",
  "EWMA tok/s, Modell @ Knoten": "EWMA tok/s, model @ node",
  "Effektiv genutzte Modelle": "Models actually used",
  "Anfragen/min je konkretem Modell, letzte 10 Minuten, gestapelt; Legende = Anteil im 30-s-Fenster": "requests/min per concrete model, last 10 minutes, stacked; legend = share in the 30-s window",
  "Anfragen gesamt nach Modell": "Requests, total, by model",
  "Antwort-Tokens gesamt nach Modell": "Response tokens, total, by model",
  "noch keine Anfragen im 30-s-Fenster": "no requests in the 30-s window yet",
  "☁ Cloud · 🐤 Canary · 👥 Client · Grund: warm-first / rank / affinity / canary / cloud. Der Filter steht in der Adresse, ein Link öffnet die Liste so gefiltert.": "☁ cloud · 🐤 canary · 👥 client · reason: warm-first / rank / affinity / canary / cloud. The filter is part of the address; a link opens the list filtered the same way.",
  "Umfang": "Scope",
  "nur Ereignisse (ohne Routen)": "events only (no routes)",
  "Filter": "Filter",
  "z. B. gpu_guard, busy, Knotenname": "e.g. gpu_guard, busy, node name",
  "{a} von {b} Einträgen": "{a} of {b} entries",
  "noch keine": "none yet",
  "kalt": "cold",
  "{n} übersprungen": "{n} skipped",
  "kein Knoten verfügbar": "no node available",
  "keine Stufe kann": "no tier can",
  "Warteschlange: {r} ({p}) wartet auf {n} ({i} aktiv)": "Queue: {r} ({p}) waiting for {n} ({i} active)",
  "{r} wartet, bis {n} {m} geladen hat": "{r} waiting until {n} has loaded {m}",
  "Deadline: {r} ({p}) nach {ms} ms abgewiesen": "Deadline: {r} ({p}) rejected after {ms} ms",
  "🌒 Shadow {r} → {m} auf {n}: {s}": "🌒 Shadow {r} → {m} on {n}: {s}",
  "prewarm {m} auf {n} ({r})": "prewarm {m} on {n} ({r})",
  "🧪 Lasttest {n} × {c} parallel: {s} s, {tp} Anfragen/s": "🧪 Load test {n} × {c} parallel: {s} s, {tp} requests/s",
  "Auto-Rolle": "Auto role",
  "Abstand": "margin",
  "keine": "none",
  "leer": "empty",
  "zurück auf config.yaml": "back to config.yaml",
  "Alles, was der Router zur Laufzeit liest; blau = in der UI geändert (roles.yaml), ↺ = zurück auf config.yaml. Ports, TLS, Logins, MQTT, Identitäten und Anbieter-Endpunkte bleiben Deploy-Sache; die Einstellungen der Clients stehen bei den Clients.": "Everything the router reads at runtime; blue = changed in the UI (roles.yaml), ↺ = back to config.yaml. Ports, TLS, logins, MQTT, identities and provider endpoints stay a deployment matter; the clients' settings are with the clients.",
  "Einstellung suchen": "Search settings",
  "Gruppen": "Groups",
  "Die Gruppe {g} gibt es nicht.": "There is no group {g}.",
  "keine Einstellung passt zu „{q}“": "no setting matches “{q}”",
  "keine Einstellungen": "no settings",
  "Zugang": "Access",
  "Diese Seite": "This page",
  "konfiguriert: {m}": "configured: {m}",
  "Clients →": "Clients →",
  "Adresse": "Address",
  "Statistik seit": "Statistics since",
  "Context Gateway und Gedächtnis": "Context gateway and memory",
  "Session-Store": "Session store",
  "Context Manager": "Context manager",
  "Outbox-Aufträge": "Outbox jobs",
  "ältester Auftrag": "oldest job",
  "warten auf Prüfung": "awaiting review",
  "hängende Löschungen": "stuck deletions",
  "Recall übersprungen, weil die Anfragen Tools tragen (ADR-0059): {l}": "Recall skipped because the requests carry tools (ADR-0059): {l}",
  "Nutzung heute": "Usage today",
  "Tokens": "tokens",
  "Warteschlange": "Queue",
  "niemand wartet": "nobody waiting",
  "Score: warm {warm} · Anfrage −{inflight} · voll −{saturated} · VRAM ×{vram} · Gewicht ×{weight} · Tempo ×{speed} · Fehler −{errors}": "Score: warm {warm} · request −{inflight} · full −{saturated} · VRAM ×{vram} · weight ×{weight} · speed ×{speed} · errors −{errors}",
  "Breaker: {f} Fehler / {w} s → {o} s offen": "Breaker: {f} failures / {w} s → {o} s open",
  "Admission: {n} je Knoten · Alterung {a} s · max. Wartezeit {w} s": "Admission: {n} per node · aging {a} s · max. wait {w} s",
  "{n} Dateien (SHA-256)": "{n} files (SHA-256)",
  "kein Manifest": "no manifest",
  "{n} Modelle": "{n} models",
  "Dieselben wie das HA-Attribut problems und skirnir_problem in /metrics; jedes mit dem Ort, an dem man handelt.": "The same as the HA attribute problems and skirnir_problem in /metrics; each with the place where you act on it.",
  "Das Problem {c} ist nicht (mehr) aktiv.": "The problem {c} is not active (any more).",
  "keine aktiven Probleme": "no active problems",
  "Antworte in einem Satz: Was ist ein Router?": "Answer in one sentence: What is a router?",
  "{n} ungespeicherte Änderung(en):": "{n} unsaved change(s):",
  "Meldung schließen": "Close message",
  "Nicht gespeichert: {e}": "Not saved: {e}",
  "gespeichert ({r} Rollen{s}), Router neu konfiguriert": "saved ({r} roles{s}), router reconfigured",
  "{n} Einstellung(en)": "{n} setting(s)",
  "gespeichert – {n} Einstellung(en) weichen von config.yaml ab": "saved – {n} setting(s) differ from config.yaml",
  "Änderungen verwerfen?": "Discard changes?",
  "{n} ungespeicherte Änderung(en) gehen verloren; die Seite lädt die Konfiguration neu.": "{n} unsaved change(s) will be lost; the page reloads the configuration.",
  "Verwerfen": "Discard",
  "Änderungen verworfen": "Changes discarded",
  "Name der Rolle: a-z, 0-9, - und _": "Role name: a-z, 0-9, - and _",
  "Die Rolle {r} gibt es schon": "The role {r} already exists",
  "Rolle {r} löschen?": "Delete role {r}?",
  "HA-Subentries, die sie nutzen, bekommen dann 404.": "HA subentries that use it then get 404.",
  "Wirksam erst mit „Speichern & live schalten“.": "Takes effect only with “Save & go live”.",
  "Name: a-z, 0-9, - und _": "Name: a-z, 0-9, - and _",
  "Den Client {n} gibt es schon": "The client {n} already exists",
  "{n} angelegt – Secret jetzt kopieren; Rollen/Datenklasse unten anpassen und speichern": "{n} created – copy the secret now; adjust roles/data class below and save",
  "{n} angelegt, aber kein Secret erzeugt: {e}": "{n} created, but no secret generated: {e}",
  "Client {n} löschen?": "Delete client {n}?",
  "Sein Secret und seine Einstellungen verfallen.": "Its secret and its settings are dropped.",
  "{n} gelöscht": "{n} deleted",
  "Secret für {n} erneuern?": "Renew the secret for {n}?",
  "Das bisherige Secret gilt sofort nicht mehr – der Client muss danach umgestellt werden.": "The current secret stops working at once – the client has to be switched over afterwards.",
  "Secret erneuern": "Renew secret",
  "Secret für {n} erzeugt – jetzt kopieren": "Secret for {n} generated – copy it now",
  "Kopieren geht hier nicht (nur über HTTPS oder localhost): Secret von Hand markieren": "Copying does not work here (only over HTTPS or localhost): select the secret by hand",
  "kopiert": "copied",
  "Kopieren nicht erlaubt: Secret von Hand markieren": "Copying not allowed: select the secret by hand",
  "Name und Anbieter angeben": "enter name and provider",
  "Name als anbieter:modell, z. B. openai:gpt-5.4": "name as provider:model, e.g. openai:gpt-5.4",
  "{n} vorgemerkt – Speichern nicht vergessen": "{n} queued – remember to save",
  "{m} entfernen?": "Remove {m}?",
  "Rollen, die es benutzen, blockieren das Speichern.": "Roles that use it block saving.",
  "Entfernen": "Remove",
  "Messung von {m} läuft auf {n} …": "Measurement of {m} running on {n} …",
  "Benchmark von {m} läuft auf {n} …": "Benchmark of {m} running on {n} …",
  "(davon Laden {s} s)": "(of which loading {s} s)",
  "Router/Netz": "Router/network",
  "Dauer": "Duration",
  "(davon unsichtbares Nachdenken: ~{tok} Token ≈ {s} s)": "(of which invisible thinking: ~{tok} tokens ≈ {s} s)",
  "Stufe": "Tier",
  "Kaltstart": "cold start",
  "Grund": "Reason",
  "Tempo": "Speed",
  "übersprungen": "skipped",
  "Fehler: {e}": "Error: {e}",
  "{l}: {ok}/{n} ok   Latenz p50 {p50} · p95 {p95} · max {max}   Wartezeit ∅ {qm} · max {qx}   Modell ∅ {mm}": "{l}: {ok}/{n} ok   latency p50 {p50} · p95 {p95} · max {max}   wait ∅ {qm} · max {qx}   model ∅ {mm}",
  "{n} Anfragen, {c} parallel, {m}: {s} s gesamt → {tp} Anfragen/s": "{n} requests, {c} parallel, {m}: {s} s total → {tp} requests/s",
  "→ interactive wartete im Mittel {d} {cmp} als normal": "→ interactive waited {d} {cmp} than normal on average",
  "kürzer": "less",
  "länger": "longer",
  " – Priorität wirkt": " – priority works",
  " – kein messbarer Unterschied (Schlange zu kurz?)": " – no measurable difference (queue too short?)",
  " – ⚠ Priorität wirkt nicht": " – ⚠ priority has no effect",
  "Lasttest starten?": "Start the load test?",
  "{n} Anfragen mit {c} parallel an {m} schicken? Das belegt die GPU für einige Sekunden.": "Send {n} requests with {c} in parallel to {m}? This occupies the GPU for a few seconds.",
  "… läuft ({n} Anfragen, {c} parallel)": "… running ({n} requests, {c} parallel)",
  "Agent {n} freigeben?": "Approve agent {n}?",
  "Schlüssel {fp}. Danach schickt der Router Anfragen an diesen Knoten und vertraut seinen Meldungen.": "Key {fp}. Afterwards the router sends requests to this node and trusts its reports.",
  "Freigeben": "Approve",
  "{n} freigegeben": "{n} approved",
  "Knoten {n} sperren?": "Revoke node {n}?",
  "Der Tunnel wird getrennt; der Router schickt keine Anfragen mehr an diesen Knoten.": "The tunnel is disconnected; the router sends no more requests to this node.",
  "„wieder freigeben“ macht es rückgängig.": "“approve again” undoes it.",
  "Sperren": "Revoke",
  "{n} gesperrt": "{n} revoked",
  "Registereintrag {n} löschen?": "Delete the registry entry {n}?",
  "Der Eintrag mit dem Schlüssel {fp} wird gelöscht.": "The entry with the key {fp} is deleted.",
  "Löschen": "Delete",
  "Policy gespeichert": "Policy saved",
  "Agent {n} aktualisieren?": "Update agent {n}?",
  "Agent auf {v} aktualisieren? Der Dienst startet neu, Ollama und STT auf dem Knoten damit auch.": "Update agent to {v}? The service restarts, and so do Ollama and STT on the node.",
  "Aktualisieren": "Update",
  "Update angestoßen": "Update started",
  "Ollama auf {n} aktualisieren?": "Update Ollama on {n}?",
  "Ollama auf {v} aktualisieren? Der Agent lädt das Release-Archiv (ca. 1,4 GB), hält Ollama an, tauscht die Dateien und startet es neu. Geladene Modelle gehen dabei verloren.": "Update Ollama to {v}? The agent downloads the release archive (about 1.4 GB), stops Ollama, swaps the files and restarts it. Loaded models are lost.",
  "noch keine Daten": "no data yet",
  "noch keine Anfragen": "no requests yet",
  "noch keine Messung": "no measurement yet",
  "noch keine Anfragen im Fenster": "no requests in the window yet",
  "Farbschema: {v} (wechseln)": "Colour scheme: {v} (switch)",
  "kein Kind des Agenten": "not an agent child",
  "Ollama ist kein Kind des Agenten (Tray-App oder eigener Dienst) und wird dort aktualisiert, wo es installiert wurde": "Ollama is not a child of the agent (tray app or its own service) and is updated where it was installed",
  "kein Ollama": "no Ollama",
  "Auf diesem Knoten bedient kein Ollama: OpenAI-kompatibler Server ohne Standby-Ollama": "no Ollama serves this node: OpenAI-compatible server without a standby Ollama",
  "Inferenzserver": "Inference server",
  "OpenAI-kompatibler Server": "OpenAI-compatible server",
  "llama-server, lädt und entlädt Modelle einzeln": "llama-server, loads and unloads models one by one",
  "Ollama-Update aus": "Ollama update off",
  "Der Agent hat Ollama-Updates abgeschaltet (ollama_update.enabled: false)": "the agent has Ollama updates switched off (ollama_update.enabled: false)",
  "Plattform nicht unterstützt": "platform not supported",
  "Der Agent kann auf dieser Plattform keine Ollama-Releases installieren": "the agent cannot install Ollama releases on this platform",
  "unbekannter Grund": "unknown reason",
  "Der Agent aktualisiert Ollama nicht; seinen Grund kennt dieser Router noch nicht": "the agent does not update Ollama; this router does not know its reason yet",
  "Tray-App": "tray app",
  "Agent vor 0.38.0 ohne Grund: vermutlich läuft Ollama hier als Tray-App unter dem Benutzer und aktualisiert sich selbst": "agent before 0.38.0 without a reason: Ollama probably runs here as a tray app under the user and updates itself",
  "Auto": "Auto",
  "Hell": "Light",
  "Dunkel": "Dark",
  "Farbschema: Auto / Hell / Dunkel": "Colour scheme: Auto / Light / Dark",
  "Sprache / Language": "Sprache / Language",
  "Bereiche": "Sections",
  "Zum Inhalt springen": "Skip to content",
  "Speichern & live schalten": "Save & go live",
  "Abbrechen": "Cancel",
};
// Router 0.48.0 (ADR-0158): why the router sends no Ollama updates to a node, [badge, explanation]. The agent reports the
// reason itself from 0.38.0 on; 'tray' is only the router's guess for older agents.
const OLLAMA_UNMANAGED = {
  not_a_child: ['kein Kind des Agenten', 'Ollama ist kein Kind des Agenten (Tray-App oder eigener Dienst) und wird dort aktualisiert, wo es installiert wurde'],
  no_ollama: ['kein Ollama', 'Auf diesem Knoten bedient kein Ollama: OpenAI-kompatibler Server ohne Standby-Ollama'],
  update_disabled: ['Ollama-Update aus', 'Der Agent hat Ollama-Updates abgeschaltet (ollama_update.enabled: false)'],
  unsupported_platform: ['Plattform nicht unterstützt', 'Der Agent kann auf dieser Plattform keine Ollama-Releases installieren'],
  unknown: ['unbekannter Grund', 'Der Agent aktualisiert Ollama nicht; seinen Grund kennt dieser Router noch nicht'],
  tray: ['Tray-App', 'Agent vor 0.38.0 ohne Grund: vermutlich läuft Ollama hier als Tray-App unter dem Benutzer und aktualisiert sich selbst'],
};
function ollamaUnmanaged(ou) { return Object.hasOwn(OLLAMA_UNMANAGED, (ou || {}).unmanaged_reason || '') ? OLLAMA_UNMANAGED[ou.unmanaged_reason] : null; }
function t(s, vars) {   // translation (fallback: the German text) and {name} placeholders from vars, as text
  let r = LANG === 'de' ? s : (I18N_EN[s] ?? s);
  if (vars) for (const k of Object.keys(vars)) r = r.split('{' + k + '}').join(String(vars[k]));
  return r;
}
function tn(s, vars) {   // like t(), but a placeholder may be a node (e.g. a bold role name); returns children for h()
  const r = LANG === 'de' ? s : (I18N_EN[s] ?? s);
  const out = []; const re = /\{(\w+)\}/g; let last = 0, m;
  while ((m = re.exec(r))) { out.push(r.slice(last, m.index)); out.push(Object.hasOwn(vars, m[1]) ? vars[m[1]] : m[0]); last = re.lastIndex; }
  out.push(r.slice(last));
  return out;
}
// Runtime values (states, reasons, steps) come in English since router 0.9.0 (design/english-names.md); the German view
// shows them in German, the English one readable without underscores.
const VALUE_DE = {
  off: 'aus', unavailable: 'nicht verfügbar', normal: 'normal', high_load: 'Hochlast', throttled: 'gedrosselt', recovery: 'Erholung',
  deselected: 'abgewählt', start: 'Start', warmup: 'aufwärmen', done: 'fertig', error: 'Fehler',
  game_light: 'Spiel leicht', game_ended: 'Spiel vorbei', memory_ok: 'Speicher wieder frei', fallback: 'ausweichen', cloud_skipped: 'Cloud übersprungen', no_node: 'kein Knoten',
  free: 'frei', busy: 'belegt', offline: 'offline', disabled: 'deaktiviert', available: 'verfügbar', enabled: 'aktiv', unknown: 'unbekannt',
  foreign_vram: 'fremdes VRAM', gpu_util: 'GPU-Last', game: 'Spiel', memory_pressure: 'Speicherdruck',
};
const STEP_DE = [[/^run (\d+)\/2$/, 'Messlauf $1/2'], [/^unloading for /, 'entlade für '], [/^loading /, 'lade ']];
function tv(v) {
  if (v == null || v === '') return '';
  const s = String(v);
  if (LANG !== 'de') return s.replace(/_/g, ' ');
  if (Object.hasOwn(VALUE_DE, s)) return VALUE_DE[s];
  for (const [re, de] of STEP_DE) if (re.test(s)) return s.replace(re, de);
  return s;
}
function setLang(l) { try { localStorage.setItem('skirnir.lang', l); } catch { /* boundary: storage may be blocked */ } location.reload(); }
function translateDom() {   // the static frame once: text nodes (trimmed) and title/placeholder in header, nav, footer, dialog
  document.querySelectorAll('#lang button').forEach(b => { b.classList.toggle('active', b.dataset.lang === LANG); b.setAttribute('aria-pressed', String(b.dataset.lang === LANG)); });
  if (LANG === 'de') return;
  for (const root of document.querySelectorAll('body > .skip, header, nav, main, footer, dialog')) {
    const w = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    for (let n = w.currentNode; n; n = w.nextNode()) {
      if (n.nodeType === Node.TEXT_NODE) {
        const raw = n.nodeValue, key = raw.trim().replace(/\s+/g, ' ');
        if (!key) continue;
        const v = I18N_EN[n.parentElement.tagName.toLowerCase() + '>' + key] ?? I18N_EN[key];
        if (v === undefined) continue;
        n.nodeValue = raw.slice(0, raw.length - raw.trimStart().length) + v + raw.slice(raw.trimEnd().length);
      } else {
        for (const a of ['title', 'placeholder', 'aria-label']) if (n.hasAttribute(a)) n.setAttribute(a, t(n.getAttribute(a)));
      }
    }
  }
}

// ---- DOM building (ADR-0164): elements, attributes one by one, every child string a text node ----
// Attributes that could carry script or a foreign address are refused: links come only from href() (route parts), styles
// only through CSSOM (pct). A refused name is a programming error in this file, not something data can reach.
const FORBIDDEN_ATTR = /^(on.*|style|href|src|srcdoc|action|formaction|xlink:href)$/i;
function h(tag, a, ...kids) {
  const el = document.createElement(tag);
  if (a) for (const k of Object.keys(a)) {
    const v = a[k];
    if (v == null || v === false) continue;
    if (k === 'class') el.className = Array.isArray(v) ? v.filter(Boolean).join(' ') : v;
    else if (k === 'click' || k === 'change' || k === 'input') {   // named action (ADR-0128): [name, ...arguments]
      el.dataset[k] = v[0];
      if (v.length > 1) el.dataset.args = JSON.stringify(v.slice(1));
    }
    else if (k === 'route') el.setAttribute('href', href(...v));   // the only way to a link
    else if (k === 'sec') el.dataset.sec = v;                      // patch key (see patch())
    else if (k === 'fk') el.dataset.fk = v;                        // focus key, kept across a refresh
    else if (k === 'pct') el.style.width = `${Math.max(0, Math.min(100, Number(v) || 0))}%`;   // CSSOM, allowed by style-src 'self'
    else if (FORBIDDEN_ATTR.test(k)) throw new Error(`h(): attribute ${k} is not allowed`);   // programming error
    else el.setAttribute(k, v === true ? '' : String(v));
  }
  add(el, kids);
  return el;
}
function add(el, kids) {
  for (const c of kids) {
    if (c == null || c === false || c === '') continue;
    if (Array.isArray(c)) add(el, c);
    else el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}
// Routes (ADR-0163): '#section', '#kind/name', optional '?q=...&events=1'. Relative, so they work under any prefix or base path.
function href(...parts) {
  const last = parts.length && typeof parts[parts.length - 1] === 'object' ? parts.pop() : null;
  // ':' and '@' may stand in a fragment as they are (RFC 3986), so model names such as qwen3:8b stay readable
  let r = '#' + parts.map((p, i) => i === 0 ? String(p) : encodeURIComponent(String(p)).replace(/%3A/gi, ':').replace(/%40/g, '@')).join('/');
  if (last) { const q = new URLSearchParams(); for (const [k, v] of Object.entries(last)) if (v != null && v !== '' && v !== false) q.set(k, String(v)); if ([...q].length) r += '?' + q.toString(); }
  return r;
}
const link = (route, ...kids) => h('a', { route }, ...kids);
const badge = (cls, text, title) => h('span', { class: ['badge', cls], title }, text);
const $ = s => document.querySelector(s);

// Update the page in place (design/control-ui.md, "Data and refresh"): the freshly built view is morphed into the one on
// screen. Elements that are still there stay (only changed attributes and texts are written), so focus, selection, an open
// list and a value being typed survive the 3-s refresh. Lists whose children carry data-sec are matched by that key;
// everything else by position. A subtree holding the field the operator types in is never replaced, and a text field
// with focus keeps its value. If an element had to be replaced, focus returns to the element with the same key.
const focusKey = el => el && el.dataset ? (el.dataset.fk || el.id || el.getAttribute('href') || '') : '';
const typing = el => !!el && (el.tagName === 'TEXTAREA' || (el.tagName === 'INPUT' && !['checkbox', 'radio', 'button', 'submit'].includes(el.type)));
const keyOf = x => x.nodeType === Node.ELEMENT_NODE && x.dataset.sec ? x.tagName + ':' + x.dataset.sec : null;
function morph(o, n) {
  if (o.nodeType !== Node.ELEMENT_NODE) { if (o.nodeValue !== n.nodeValue) o.nodeValue = n.nodeValue; return; }
  const canvas = o.tagName === 'CANVAS';   // a drawn canvas keeps its bitmap size
  for (const at of [...o.attributes]) if (!n.hasAttribute(at.name) && !(canvas && (at.name === 'width' || at.name === 'height'))) o.removeAttribute(at.name);
  for (const at of n.attributes) if (o.getAttribute(at.name) !== at.value) o.setAttribute(at.name, at.value);
  const focused = o === document.activeElement;
  if (o.tagName === 'INPUT') {
    if (o.type === 'checkbox' || o.type === 'radio') o.checked = n.hasAttribute('checked');
    else if (!focused) { const v = n.getAttribute('value') ?? ''; if (o.value !== v) o.value = v; }
    return;
  }
  morphChildren(o, n);
  if (o.tagName === 'TEXTAREA' && !focused && o.value !== n.value) o.value = n.value;
  if (o.tagName === 'SELECT' && o.value !== n.value) o.value = n.value;
}
function morphChildren(o, n) {
  const oc = [...o.childNodes], nc = [...n.childNodes];
  if (nc.length && oc.length && nc.every(keyOf) && oc.every(keyOf)) {   // keyed list: reuse by key, keep order of the new one
    const map = new Map(oc.map(c => [keyOf(c), c]));
    let cursor = o.firstChild;
    for (const c of nc) {
      const k = keyOf(c), old = map.get(k);
      if (old) {
        map.delete(k);
        if (old !== cursor) o.insertBefore(old, cursor); else cursor = cursor.nextSibling;
        morph(old, c);
      } else o.insertBefore(c, cursor);
    }
    for (const rest of map.values()) if (!(rest.contains(document.activeElement) && typing(document.activeElement))) rest.remove();
    return;
  }
  for (let i = 0; i < Math.max(oc.length, nc.length); i++) {
    const a = oc[i], b = nc[i];
    if (!b) { if (!(a.contains(document.activeElement) && typing(document.activeElement))) a.remove(); continue; }
    if (!a) { o.appendChild(b); continue; }
    if (a.nodeType === b.nodeType && (a.nodeType !== Node.ELEMENT_NODE || (a.tagName === b.tagName && keyOf(a) === keyOf(b)))) morph(a, b);
    else if (!(a.contains(document.activeElement) && typing(document.activeElement))) a.replaceWith(b);
  }
}
function update(root, next) {
  const ae = document.activeElement, key = ae && ae !== document.body && root.contains(ae) ? focusKey(ae) : '';
  if (!root.isEqualNode(next)) morph(root, next);
  if (key && !root.contains(document.activeElement)) {
    const f = [...root.querySelectorAll('a, button, input, select, textarea, [tabindex]')].find(e => focusKey(e) === key);
    if (f) f.focus({ preventScroll: true });
  }
}

// ---- formatting ----
const fmtN = v => v >= 1000 ? (v / 1000).toFixed(1) + 'k' : String(Math.round(v * 10) / 10);
const gib = v => v == null || isNaN(v) ? '–' : `${Number(v).toFixed(1)} GiB`;
const pctText = v => v == null || !isFinite(v) ? '–' : `${v < 10 ? v.toFixed(1) : Math.round(v)} %`;
const tsText = s => String(s || '').replace('T', ' ');
const ago = s => s == null ? t('noch nie') : s < 90 ? t('vor {n} s', { n: Math.round(s) }) : s < 5400 ? t('vor {n} min', { n: Math.round(s / 60) }) : t('vor {n} h', { n: Math.round(s / 3600) });
// amounts in the currency of the catalog prices (router.cloud.currency, ADR-0105; the router does not convert)
const currency = () => ((D.state && D.state.cloud_config) || {}).currency || 'CHF';
const fmtCost = v => (v ?? 0).toLocaleString(LOCALE, { minimumFractionDigits: 2, maximumFractionDigits: 4 }) + ' ' + currency();

// ---- data: one result value per request, never an exception (AGENTS.md) ----
// Where the control app is mounted: '' on its own port, '/control' behind a reverse proxy (ADR-0153), with a base path
// before it (ADR-0157). The page is served at the control app's root, so its folder is the base of every control path.
const BASE = location.pathname.replace(/\/[^/]*$/, '');
async function api(path, opts) {
  // Same-origin administrative requests opt into the CSRF guard.
  if (opts && opts.method && !['GET', 'HEAD', 'OPTIONS'].includes(opts.method.toUpperCase()) && path.startsWith('/admin/')) {
    opts = { ...opts, headers: { ...(opts.headers || {}), 'X-Skirnir-UI': '1' } };
  }
  let r, text;
  try { r = await fetch(BASE + path, opts); text = await r.text(); }
  catch (e) { return { ok: false, status: 0, data: null, error: t('Router nicht erreichbar') }; }   // boundary: network
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = null; }   // boundary: a response body that is no JSON
  const error = r.ok ? '' : ((data && typeof data.error === 'string' && data.error) || text.slice(0, 300) || r.statusText || `HTTP ${r.status}`);
  return { ok: r.ok, status: r.status, data, error, text };
}
const post = (path, body) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body ?? {}) });
const put = (path, body) => api(path, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

const D = { state: null, problems: null, nodes: null, context: null, agentUpdate: null, ollamaUpdate: null, usage: null };   // last good answer per endpoint
const ERR = {};   // endpoint -> error text of its last request ('' = fine)
let CFG = null, CFG0 = null;   // the configuration being edited, and as loaded (to find what changed)
let METRICS = null, LAST_OK = 0, DOWN = false, TICK = 0, TIMER = null, BUSY = false;
async function fetchInto(key, path) {
  const r = await api(path);
  ERR[key] = r.ok ? '' : r.error;
  if (r.ok) D[key] = r.data;
  return r;
}
async function loadConfig() {
  const r = await api('/admin/config?lang=' + LANG);
  ERR.config = r.ok ? '' : r.error;
  if (!r.ok) return r;
  CFG = r.data; CFG0 = JSON.parse(JSON.stringify({ roles: CFG.roles, expose: !!CFG.expose_concrete_models }));
  SET_CHANGES = {}; MODEL_CHANGES = {}; MODEL_DELETES = [];
  return r;
}
async function loadMetrics() {
  const r = await api('/metrics');
  ERR.metrics = r.ok ? '' : r.error;
  if (r.ok) METRICS = parseMetrics(r.text || '');
}
function stateUrl() { return '/admin/state' + (DEC.n !== 50 ? `?decisions=${DEC.n}` : ''); }
async function tick() {
  if (BUSY) return;
  BUSY = true;
  const jobs = [fetchInto('state', stateUrl()), fetchInto('problems', '/admin/problems?lang=' + LANG), loadMetrics(),
                fetchInto('nodes', '/admin/nodes'), fetchInto('context', '/admin/context')];
  if (TICK % 5 === 0) jobs.push(fetchInto('agentUpdate', '/admin/agent-update'), fetchInto('ollamaUpdate', '/admin/ollama-update'));
  if (TICK % 5 === 0 && CFG && !pendingCount()) jobs.push(loadConfig());   // the configuration changes rarely
  if (TICK % 10 === 0 || (ROUTE.view === 'traffic' && !D.usage)) jobs.push(fetchInto('usage', '/admin/usage'));
  if (!CFG) jobs.push(loadConfig());
  const [st] = await Promise.all(jobs);
  if (st.ok) { LAST_OK = Date.now(); DOWN = false; sampleLive(); } else DOWN = true;
  TICK++;
  BUSY = false;
  render();
}
function schedule(delay) { clearTimeout(TIMER); TIMER = setTimeout(async () => { if (!document.hidden) await tick(); schedule(3000); }, delay); }
document.addEventListener('visibilitychange', () => { if (!document.hidden) schedule(0); });   // polling pauses while the tab is hidden
setInterval(renderChrome, 1000);   // the "last data" age counts on between refreshes

// ---- routing (ADR-0163) ----
const VIEWS = ['overview', 'nodes', 'node', 'updates', 'roles', 'role', 'try', 'clients', 'client', 'models', 'model', 'cloud',
               'traffic', 'decisions', 'settings', 'system', 'problems', 'problem'];
const NAV_OF = { node: 'nodes', updates: 'nodes', role: 'roles', try: 'roles', client: 'clients', model: 'models', problems: 'overview', problem: 'overview' };
const LEGACY = { uebersicht: 'overview', agenten: 'nodes', rollen: 'roles', katalog: 'models', einstellungen: 'settings' };   // tabs before ADR-0163
let ROUTE = { view: 'overview', arg: '', query: new URLSearchParams() };
function parseHash(hash) {
  const raw = String(hash || '').replace(/^#/, '');
  const qi = raw.indexOf('?');
  const path = qi < 0 ? raw : raw.slice(0, qi), query = new URLSearchParams(qi < 0 ? '' : raw.slice(qi + 1));
  const slash = path.indexOf('/');
  let view = slash < 0 ? path : path.slice(0, slash);
  let arg = slash < 0 ? '' : path.slice(slash + 1);
  if (/^[^%]*(%[0-9A-Fa-f]{2}[^%]*)*$/.test(arg)) arg = decodeURIComponent(arg); else arg = '';   // check first: a malformed escape is no name
  if (Object.hasOwn(LEGACY, view)) view = LEGACY[view];
  if (!VIEWS.includes(view)) view = 'overview';
  return { view, arg, query };
}
function rememberedRoute() { try { return localStorage.getItem('skirnir.route') || ''; } catch { return ''; } }   // boundary: storage
function onRoute() {
  const prev = ROUTE;
  ROUTE = parseHash(location.hash || rememberedRoute() || '#overview');
  try { localStorage.setItem('skirnir.route', location.hash || '#overview'); } catch { /* boundary: storage may be blocked */ }
  if (ROUTE.view === 'decisions') { DEC.q = ROUTE.query.get('q') || ''; DEC.events = ROUTE.query.get('events') === '1'; }
  if (ROUTE.view === 'traffic' && !D.usage) fetchInto('usage', '/admin/usage').then(render);
  const changed = prev.view !== ROUTE.view || prev.arg !== ROUTE.arg;
  render();
  if (changed) {
    const target = $('#view .target');
    if (target) target.scrollIntoView({ block: 'center' }); else window.scrollTo(0, 0);
    const h1 = $('#view h1'); if (h1) h1.focus({ preventScroll: true });
  }
}
window.addEventListener('hashchange', onRoute);

// ---- frame: live status, meta, navigation badges, save bar ----
let META_SIG = '';
function renderChrome() {
  const age = LAST_OK ? (Date.now() - LAST_OK) / 1000 : null;
  const live = $('#live'), lt = $('#live-text');
  const mode = !LAST_OK && !DOWN ? 'load' : DOWN ? 'down' : age > 10 ? 'stale' : 'ok';
  live.className = 'live ' + (mode === 'load' ? '' : mode);
  lt.textContent = mode === 'load' ? t('Lädt …') : mode === 'down' ? (LAST_OK ? t('Router nicht erreichbar – letzte Daten {a}', { a: ago(age) }) : t('Router nicht erreichbar')) + ' · ' + t('versuche erneut')
    : mode === 'stale' ? t('Veraltet – letzte Daten {a}', { a: ago(age) }) : t('Live') + ' · ' + new Date(LAST_OK).toLocaleTimeString(LOCALE);
  $('#main').classList.toggle('stale', mode === 'down' || mode === 'stale');
  const st = D.state;
  if (st) {
    const b = st.build || {}, ca = st.client_auth || {};
    const sig = JSON.stringify([st.version, b.deployed_at, location.protocol, ca.mode, LANG]);
    if (sig !== META_SIG) {
      META_SIG = sig;
      $('#meta').replaceChildren(
        h('span', null, 'v' + st.version, b.deployed_at ? ' · ' + t('Deploy') + ' ' + tsText(b.deployed_at) : ''),
        location.protocol === 'https:' ? h('span', null, 'TLS') : h('span', { class: 'bad', title: t('Die Seite kam ohne TLS; Passwort und Daten gehen im Klartext') }, t('KEIN TLS')),
        h('a', { route: ['system'], title: t('Client-Authentifizierung am API-Port') }, t('Client-Auth') + ' ', h('b', null, ca.mode || '?')));
    }
  }
  const nav = NAV_OF[ROUTE.view] || ROUTE.view;
  for (const a of document.querySelectorAll('nav.nav a')) {
    if (a.dataset.nav === nav) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  }
  const probs = (D.problems && D.problems.problems) || [];
  const crit = probs.filter(p => p.severity === 'critical').length;
  const pend = pendingAgents().length;
  const pc = pendingByArea();
  const cloudHot = Object.values((st && st.cloud) || {}).some(c => (c.budget_percent ?? 0) >= (c.warn_at_percent ?? 80));
  const ctx = D.context || {};
  setBadge('overview', probs.length, crit ? 'bad' : '', t('{n} aktive Probleme', { n: probs.length }));
  setBadge('nodes', pend, 'acc', t('{n} Agenten warten auf Freigabe', { n: pend }));
  for (const area of ['roles', 'clients', 'models', 'settings']) setBadge(area, pc[area] ? '●' : 0, 'acc', t('ungespeicherte Änderungen'));
  setBadge('cloud', cloudHot ? '!' : 0, 'bad', t('Budget fast oder ganz aufgebraucht'));
  setBadge('system', ctx.outbox === 'unavailable' || (ctx.outbox_stuck_deletions || 0) > 0 ? '!' : 0, '', t('auf System nachsehen'));
  renderSaveBar();
  document.title = (Object.hasOwn(VIEW_TITLE, ROUTE.view) ? VIEW_TITLE[ROUTE.view](ROUTE.arg) + ' · ' : '') + 'Skirnir';
}
function setBadge(name, value, cls, title) {
  const b = document.querySelector(`[data-badge="${name}"]`); if (!b) return;
  b.hidden = !value; b.textContent = value ? String(value) : ''; b.className = 'nb' + (cls ? ' ' + cls : ''); b.title = title;
  if (value) b.setAttribute('aria-label', title); else b.removeAttribute('aria-label');
}
const VIEW_TITLE = {
  overview: () => t('Übersicht'), nodes: () => t('Knoten'), node: a => t('Knoten {n}', { n: a }), updates: () => 'Updates',
  roles: () => t('Rollen'), role: a => t('Rolle {n}', { n: a }), try: () => t('Ausprobieren'), clients: () => 'Clients',
  client: a => t('Client {n}', { n: a }), models: () => t('Modelle'), model: a => t('Modell {n}', { n: a }), cloud: () => 'Cloud',
  traffic: () => t('Verkehr'), decisions: () => t('Entscheidungen'), settings: () => t('Einstellungen'), system: () => 'System',
  problems: () => t('Probleme'), problem: a => t('Problem {n}', { n: a }),
};

// ---- render: only the current view; patch() keeps what did not change ----
function render(force) {
  renderChrome();
  let sections;
  if (!D.state) sections = [h('div', { sec: 'loading', class: ERR.state ? 'card err' : 'muted' }, ERR.state ? t('Router nicht erreichbar: {e}', { e: ERR.state }) : t('Lädt …'))];
  else sections = (Object.hasOwn(VIEW_FN, ROUTE.view) ? VIEW_FN[ROUTE.view] : viewOverview)(ROUTE.arg).filter(Boolean);
  const root = h('div', { id: 'view', 'data-view': ROUTE.view + ':' + ROUTE.arg }, ...sections);
  const old = $('#view');
  if (force || old.dataset.view !== root.dataset.view) old.replaceWith(root); else update(old, root);
  drawCharts();
}
function viewHead(title, opts = {}) {
  return h('div', { sec: 'head' },
    opts.crumbs ? h('div', { class: 'crumbs' }, opts.crumbs) : null,
    h('div', { class: 'view-head' }, h('h1', { tabindex: '-1' }, title), opts.badges || null,
      opts.sub ? h('nav', { class: 'subnav', 'aria-label': t('Unterbereiche') }, opts.sub.map(([route, label]) =>
        h('a', { route, 'aria-current': route[0] === ROUTE.view ? 'page' : null }, label))) : null),
    opts.intro ? h('p', { class: 'intro' }, opts.intro) : null);
}
const sec = (key, title, more, ...kids) => h('section', { sec: key, class: 'sec' },
  title || more ? h('div', { class: 'sec-head' }, title ? h('h2', null, title) : null, more ? h('span', { class: 'more' }, more) : null) : null, ...kids);
const card = (a, ...kids) => h('div', { class: ['card', a && a.class], sec: a && a.sec }, ...kids);
const empty = text => h('p', { class: 'empty' }, text);
const errLine = key => ERR[key] ? h('p', { class: 'err', role: 'alert' }, t('Nicht abrufbar: {e}', { e: ERR[key] })) : null;
const kv = rows => h('dl', { class: 'kv' }, rows.filter(Boolean).map(([k, v]) => [h('dt', null, k), h('dd', null, v ?? '–')]));

// ---- shared pieces: nodes, problems ----
const registry = () => ((D.nodes && D.nodes.nodes) || []);
const pendingAgents = () => registry().filter(r => r.state === 'pending');
const nodeNames = () => Object.keys((D.state && D.state.nodes) || {}).sort((a, b) => a.localeCompare(b));
const STATE_CLS = { free: 'ok', busy: 'warn', offline: 'bad' };
const stateBadge = n => badge(Object.hasOwn(STATE_CLS, n.state) ? STATE_CLS[n.state] : '', tv(n.state) || '?');
const when = ts => ts ? new Date(ts * 1000).toLocaleString(LOCALE) : '?';
function nodeFlags(n) {
  const out = [];
  const gg = n.gpu_guard || {};
  if (n.quiet) out.push(badge('warn', '🔇 ' + t('Messruhe'), t('Messruhe bis {u} ({r}): kein Entladen, kein Vorwärmen', { u: when(n.quiet.until), r: n.quiet.reason || '' })));
  if (n.power === 'asleep') out.push(badge('', '💤 ' + t('schläft'), t('schläft seit {t} (vom Agenten gemeldet)', { t: when(n.power_since) })));
  if (n.draining) out.push(badge('warn', t('leert sich'), t('nimmt keine neuen Anfragen an, bis die laufenden fertig sind')));
  if (n.breaker && n.breaker !== 'closed') out.push(badge(n.breaker === 'open' ? 'bad' : 'warn', 'Breaker ' + n.breaker, 'Circuit Breaker'));
  if (gg.state && gg.state !== 'normal') out.push(badge(gg.problem ? 'bad' : 'warn', t('GPU-Schutz') + ' ' + tv(gg.state),
    t('GPU-Schutz') + ': ' + (tv(gg.reason) || (gg.warnings || []).join(', ') || tv(gg.state)) + (gg.limit_w ? ` · Limit ${gg.limit_w} W` : '')));
  if (n.memory_pressure) out.push(badge('warn', t('Speicherdruck'), t('wenig freier Arbeitsspeicher auf dem Rechner')));
  return out;
}
function nodeCard(name, n, extra) {
  const loaded = Object.entries(n.loaded || {});
  const spill = n.ram_spill_gib || {};
  const waiting = ((D.state.admission || {}).by_node || {})[name] || 0;
  const total = n.vram_total_gib || 0;
  const cls = n.state === 'offline' ? 'attn-bad' : (n.breaker === 'open' || (n.gpu_guard || {}).problem) ? 'attn-warn' : '';
  return h('article', { class: ['card', 'node', cls], sec: 'node:' + name },
    h('header', null, h('h3', null, h('a', { class: 'stretch', route: ['node', name] }, name)), stateBadge(n), nodeFlags(n)),
    h('div', { class: 'sub' }, [n.gpu, n.busy_reason ? tv(n.busy_reason) : '', n.wol ? 'WOL' : ''].filter(Boolean).join(' · ') || ' '),
    vramMeter(n),
    h('div', { class: 'sub' }, n.gpu_known
      ? t('GPU {u} % · {f} frei von {t} · fremd {o}', { u: n.gpu_util ?? '–', f: gib(n.vram_free_gib), t: gib(total), o: gib(n.foreign_vram_gib) })
      : n.gpu_present === false ? t('keine GPU') : t('keine GPU-Werte (kein Agent)')),
    loaded.length ? h('ul', { class: 'models-loaded' }, loaded.map(([m, g]) => h('li', null,
      h('a', { class: 'lift', route: ['model', m] }, m), h('span', { class: 'muted' }, gib(g)),
      Object.hasOwn(spill, m) ? badge('bad', t('{g} GiB im RAM', { g: Number(spill[m]).toFixed(1) }), t('ein Teil liegt im Arbeitsspeicher und läuft auf der CPU: jede Anfrage ist viel langsamer')) : null)))
      : h('div', { class: 'sub' }, t('nichts geladen')),
    h('div', { class: 'sub' }, t('Anfragen {i} / {m}', { i: n.inflight ?? 0, m: n.max_inflight ?? '?' }), waiting ? h('span', { class: 'warn' }, ' · ' + t('{n} wartend', { n: waiting })) : null),
    extra || null);
}
// Where one acts on a problem (ADR-0101 records: code, node, subject).
function problemTargets(p) {
  const out = [];
  if (p.node) out.push([['node', p.node], t('Knoten {n}', { n: p.node })]);
  if (p.code === 'role_not_servable' && p.subject) out.push([['role', p.subject], t('Rolle {n}', { n: p.subject })]);
  if (/^(agent_update|ollama_)/.test(p.code)) out.push([['updates'], 'Updates']);
  if (/^cloud_/.test(p.code)) out.push([['cloud'], 'Cloud']);   // budget, secrets_file (ADR-0200)
  if (p.code === 'no_node_online' || /^node_register_/.test(p.code)) out.push([['nodes'], t('Knoten')]);
  if (p.code === 'audit_log_not_writable' || /^deletion_journal_/.test(p.code)) out.push([['system'], 'System']);   // ADR-0200
  if (p.code === 'ram_spill' && p.subject) out.push([['model', p.subject], t('Modell {n}', { n: p.subject })]);
  return out;
}
const sevBadge = p => badge(p.severity === 'critical' ? 'bad' : 'warn', p.severity === 'critical' ? t('kritisch') : t('Warnung'));
function problemItem(p, full) {
  return h('li', { sec: 'p:' + p.code + ':' + (p.node || '') + ':' + (p.subject || ''), class: full && ROUTE.arg === p.code ? 'target' : '' },
    sevBadge(p), full ? h('code', null, p.code) : null,
    full ? h('span', null, p.message) : link(['problem', p.code], p.message),
    problemTargets(p).map(([route, label]) => h('a', { route, class: 'small lift' }, '→ ' + label)));
}

// ---- start page (design/control-ui.md, "Start page") ----
function viewOverview() {
  const st = D.state;
  const probs = ((D.problems && D.problems.problems) || []).slice().sort((a, b) => (b.severity === 'critical') - (a.severity === 'critical'));
  const pend = pendingAgents();
  const attn = [];
  if (ERR.problems) attn.push(h('li', { sec: 'perr' }, errLine('problems')));
  for (const p of probs) attn.push(problemItem(p, false));
  for (const r of pend) attn.push(h('li', { sec: 'pend:' + r.fp }, badge('acc', t('Freigabe')),
    link(['node', r.name], t('Agent {n} wartet auf Freigabe', { n: r.name })), h('span', { class: 'muted small' }, (r.facts || {}).hostname || '', r.remote ? ' · ' + r.remote : '')));
  const nodes = nodeNames();
  const counts = { free: 0, busy: 0, offline: 0 };
  for (const n of nodes) counts[st.nodes[n].state] = (counts[st.nodes[n].state] || 0) + 1;
  return [
    viewHead(t('Übersicht')),
    sec('attn', attn.length ? t('Braucht Aufmerksamkeit') : null, attn.length ? link(['problems'], t('Alle Probleme →')) : null,
      attn.length ? card({ class: probs.some(p => p.severity === 'critical') ? 'attn-bad' : 'attn-warn' }, h('ul', { class: 'plain lines' }, attn))
        : h('p', { class: 'allclear' }, '✓ ' + t('Alles in Ordnung: keine aktiven Probleme, kein Agent wartet auf Freigabe.'))),
    sec('kpi', null, null, h('div', { class: 'grid kpis' }, kpiRequests(), kpiErrors(), kpiCloud(), kpiUpdates(), kpiMemory())),
    sec('nodes', t('Knoten'), [h('span', { class: 'muted small' }, t('{f} frei · {b} belegt · {o} offline', { f: counts.free, b: counts.busy, o: counts.offline })), ' ', link(['nodes'], t('Alle Knoten →'))],
      nodes.length ? h('div', { class: 'grid' }, nodes.map(n => nodeCard(n, st.nodes[n]))) : empty(t('Noch kein Knoten: Agenten melden sich selbst an und erscheinen unter Knoten zur Freigabe.'))),
    sec('events', t('Letzte Ereignisse'), link(['decisions', { events: 1 }], t('Alle Ereignisse →')), recentEvents()),
  ];
}
function kpi(key, title, route, value, subs, canvasId, label) {
  return h('div', { class: 'card kpi', sec: 'kpi:' + key },
    h('h3', null, h('a', { class: 'stretch', route }, title)),
    h('div', { class: 'big' }, value), subs.filter(Boolean).map(s => h('div', { class: 'sub' }, s)),
    canvasId ? h('canvas', { class: 'spark', id: canvasId, role: 'img', 'aria-label': label || title }) : null);
}
const last = a => a.length ? a[a.length - 1] : null;
function kpiRequests() {
  const st = D.state;
  const running = Object.values(st.nodes).reduce((a, n) => a + (n.inflight || 0), 0) + Object.values(st.cloud || {}).reduce((a, c) => a + (c.inflight || 0), 0);
  const waiting = (st.admission || {}).waiting || 0;
  const rpm = last(LIVE.rpm), tps = last(LIVE.tps);
  return kpi('req', t('Anfragen jetzt'), ['traffic'],
    [String(running), h('span', { class: 'unit' }, t('laufend')), ' · ', h('span', { class: waiting ? 'warn' : '' }, String(waiting)), h('span', { class: 'unit' }, t('wartend'))],
    [rpm == null ? t('sammelt …') : t('{r} / min · {s} Tokens/s', { r: fmtN(rpm), s: fmtN(tps || 0) })], 'sp-ov-rpm', t('Anfragen pro Minute, letzte 10 Minuten: {v}', { v: rpm == null ? '–' : fmtN(rpm) }));
}
function kpiErrors() {
  const u = D.state.usage_today || {};
  const e = last(LIVE.err);
  const todayPct = u.requests ? 100 * (u.errors || 0) / u.requests : null;
  return kpi('err', t('Fehleranteil'), ['decisions', { events: 1 }],
    h('span', { class: e ? (e >= 5 ? 'bad' : 'warn') : '' }, e == null ? '–' : pctText(e)),
    [t('in den letzten 30 s'), t('heute {e} von {r} ({p})', { e: u.errors ?? 0, r: u.requests ?? 0, p: pctText(todayPct) })], 'sp-ov-err', t('Fehleranteil, letzte 10 Minuten: {v}', { v: pctText(e) }));
}
function kpiCloud() {
  const cl = Object.entries(D.state.cloud || {});
  if (!cl.length) return kpi('cloud', t('Cloud im Monat'), ['cloud'], h('span', { class: 'muted' }, '–'), [t('keine Cloud-Anbieter konfiguriert (router.cloud)')]);
  const spend = cl.reduce((a, [, c]) => a + (c.spend_month_chf || 0), 0), budget = cl.reduce((a, [, c]) => a + (c.budget_month_chf || 0), 0);
  const [hotName, hot] = cl.slice().sort((a, b) => (b[1].budget_percent ?? -1) - (a[1].budget_percent ?? -1))[0];
  const pct = budget ? 100 * spend / budget : null, hp = hot.budget_percent;
  const cls = hp >= 100 ? 'bad' : hp >= (hot.warn_at_percent ?? 80) ? 'warn' : '';
  return h('div', { class: 'card kpi', sec: 'kpi:cloud' },
    h('h3', null, h('a', { class: 'stretch', route: ['cloud'] }, t('Cloud im Monat'))),
    h('div', { class: 'big' }, h('span', { class: cls }, fmtCost(spend))),
    h('div', { class: 'sub' }, budget ? t('von {b} Budget ({p})', { b: fmtCost(budget), p: pctText(pct) }) : t('kein Budget')),
    budget ? h('div', { class: ['bar', cls], role: 'img', 'aria-label': pctText(pct) }, h('i', { pct })) : null,
    hp != null ? h('div', { class: 'sub' }, t('am vollsten: {n} {p}', { n: hotName, p: pctText(hp) })) : null);
}
function updateCounts() {
  const regs = registry().filter(r => r.state === 'approved');
  const st = x => (x || {}).state;
  return {
    agentPending: regs.filter(r => (r.update || {}).pending).length,
    ollamaPending: regs.filter(r => (r.ollama_update || {}).pending && !ollamaUnmanaged(r.ollama_update)).length,
    failed: regs.filter(r => ['failed', 'stalled'].includes(st(r.update)) || ['failed', 'stalled'].includes(st(r.ollama_update))).length,
    running: regs.filter(r => [st(r.update), st(r.ollama_update)].some(s => s && !['done', 'failed', 'stalled', 'manual'].includes(s))).length,
  };
}
function kpiUpdates() {
  const au = D.agentUpdate || {}, ou = D.ollamaUpdate || {}, c = updateCounts();
  const m = au.manifest, lv = (ou.latest || {}).version;
  const open = c.agentPending + c.ollamaPending;
  return kpi('upd', 'Updates', ['updates'],
    [h('span', { class: c.failed ? 'bad' : open ? 'warn' : 'ok' }, c.failed ? String(c.failed) : String(open)), h('span', { class: 'unit' }, c.failed ? t('fehlgeschlagen') : t('offen'))],
    [m ? t('Agent {v} hinterlegt · {n} offen', { v: m.version, n: c.agentPending }) : t('kein Agent-Update hinterlegt'),
     lv ? t('Ollama {v} · {n} offen', { v: lv, n: c.ollamaPending }) : (ou.latest || {}).error ? h('span', { class: 'bad' }, t('Ollama-Versionsprüfung fehlgeschlagen')) : t('Ollama-Version noch nicht geprüft'),
     ou.hold ? h('span', { class: 'bad' }, t('Ollama-Rollout angehalten')) : null,
     c.running ? h('span', { class: 'warn' }, t('{n} Update(s) laufen', { n: c.running })) : null]);
}
const OUTBOX_DONE = new Set(['verified', 'delivered', 'deleted', 'cancelled', 'rejected', 'done', 'dead']);
function kpiMemory() {
  const c = D.context || {};
  if (ERR.context && !D.context) return kpi('mem', t('Gedächtnis'), ['system'], '–', [errLine('context')]);
  const counts = c.outbox_counts || {};
  const open = Object.entries(counts).filter(([k]) => !OUTBOX_DONE.has(k)).reduce((a, [, v]) => a + v, 0);
  const held = Object.values(c.review_held || {}).reduce((a, v) => a + v, 0);
  if (c.outbox === 'disabled' || !c.outbox) return kpi('mem', t('Gedächtnis'), ['system'], h('span', { class: 'muted' }, tv('disabled')),
    [t('Outbox aus'), t('Hindsight: {s}', { s: tv(c.hindsight || 'disabled') })]);
  return kpi('mem', t('Gedächtnis'), ['system'],
    [h('span', { class: c.outbox === 'unavailable' ? 'bad' : (counts.dead ? 'warn' : '') }, String(open)), h('span', { class: 'unit' }, t('offen'))],
    [t('Outbox {s} · älteste {a}', { s: tv(c.outbox), a: c.outbox_oldest_seconds ? ago(c.outbox_oldest_seconds) : '–' }),
     held ? h('span', { class: 'warn' }, t('{n} warten auf Prüfung', { n: held })) : t('nichts wartet auf Prüfung'),
     counts.dead ? h('span', { class: 'bad' }, t('{n} tot', { n: counts.dead })) : null,
     c.outbox_stuck_deletions ? h('span', { class: 'bad' }, t('{n} Löschungen hängen', { n: c.outbox_stuck_deletions })) : null]);
}
function recentEvents() {
  const ev = (D.state.decisions || []).filter(d => d.event !== 'route' && d.event !== 'decision').slice(-6).reverse();
  return ev.length ? card(null, h('div', { class: 'decisions' }, ev.map(decisionLine))) : empty(t('keine Ereignisse in den letzten Einträgen'));
}

// ---- nodes, one node, updates ----
const nodeSub = () => [[['nodes'], t('Knoten')], [['updates'], 'Updates']];
function viewNodes() {
  const st = D.state, regs = registry();
  const pend = regs.filter(r => r.state === 'pending'), revoked = regs.filter(r => r.state === 'revoked');
  const names = nodeNames();
  const byName = {}; for (const r of regs) (byName[r.name] = byName[r.name] || []).push(r);
  return [
    viewHead(t('Knoten'), { sub: nodeSub(), intro: t('Jeder Agent meldet sich mit seinem Schlüssel; neue warten auf Freigabe. Fakten (GPU, VRAM, MAC) kommen vom Agenten, die Policy setzt du in der Ansicht des Knotens.') }),
    ERR.nodes ? sec('err', null, null, errLine('nodes')) : null,
    pend.length ? sec('pending', t('Warten auf Freigabe'), null, h('div', { class: 'grid wide' }, pend.map(agentPendingCard))) : null,
    sec('list', t('Im Betrieb'), names.length ? h('span', { class: 'muted small' }, t('Einstellungen und Aktionen: Knoten anklicken')) : null,
      names.length ? card(null, h('div', { class: 'scroll-x' }, h('table', { class: 'ctable' },
        h('thead', null, h('tr', null, NODE_COLS().map(c => h('th', { scope: 'col' }, c)))),
        h('tbody', null, names.map(n => nodeRow(n, st.nodes[n], byName[n] || []))))))
      : empty(t('Noch kein Knoten. Ein Agent meldet sich nach der Installation selbst an (docs/install-agent.md) und wartet hier auf Freigabe.'))),
    revoked.length ? sec('revoked', t('Gesperrt'), null, card(null, h('ul', { class: 'plain lines' }, revoked.map(r => h('li', { sec: 'rv:' + r.fp },
      link(['node', r.name], r.name), h('span', { class: 'muted small mono' }, r.fp.slice(0, 16) + '…'),
      h('button', { class: 'small', click: ['nodeApprove', r.fp, r.name], fk: 'ra:' + r.fp }, t('wieder freigeben')),
      h('button', { class: 'small', click: ['nodeDel', r.fp, r.name], fk: 'rd:' + r.fp }, t('löschen'))))))) : null,
  ];
}
// The node list is a table to compare nodes at a glance (ADR-0186, as the client table of ADR-0178): one row per node in
// the order of its name, every value as text as well; policy, actions and facts live in the node's view.
const NODE_COLS = () => [t('Knoten'), 'GPU & VRAM', t('Geladen'), t('Anfragen'), 'Agent'];
function vramMeter(n) {
  const total = n.vram_total_gib || 0, used = Object.values(n.loaded || {}).reduce((a, g) => a + (Number(g) || 0), 0);
  if (!n.gpu_known || !total) return null;
  return h('div', { class: 'meter', role: 'img', 'aria-label': t('VRAM: {l} GiB Modelle, {f} GiB fremd, {r} GiB frei von {t} GiB', { l: used.toFixed(1), f: (n.foreign_vram_gib || 0).toFixed(1), r: (n.vram_free_gib ?? 0).toFixed(1), t: total.toFixed(1) }) },
    h('i', { class: 'loaded', pct: 100 * used / total }), h('i', { class: 'foreign', pct: 100 * (n.foreign_vram_gib || 0) / total }));
}
function nodeRow(name, n, regs) {
  const [L1, L2, L3, L4, L5] = NODE_COLS();
  const loaded = Object.entries(n.loaded || {}), spill = n.ram_spill_gib || {};
  const waiting = ((D.state.admission || {}).by_node || {})[name] || 0;
  const agents = regs.filter(r => r.state === 'approved');
  const flags = nodeFlags(n);
  return h('tr', { sec: 'n:' + name, class: n.state === 'offline' ? 'row-bad' : (n.breaker === 'open' || (n.gpu_guard || {}).problem) ? 'row-warn' : null },
    td(L1, h('span', { class: 'nowrap' }, link(['node', name], h('b', null, name)), ' ', stateBadge(n)),
      flags.length ? h('div', null, flags) : null,
      h('div', { class: 'muted' }, [n.gpu, n.busy_reason ? tv(n.busy_reason) : '', n.wol ? 'WOL' : ''].filter(Boolean).join(' · ') || null)),
    td(L2, n.gpu_known
      ? [t('GPU {u} %', { u: n.gpu_util ?? '–' }), vramMeter(n), h('div', { class: 'muted' }, t('{f} frei von {t} · fremd {o}', { f: gib(n.vram_free_gib), t: gib(n.vram_total_gib), o: gib(n.foreign_vram_gib) }))]
      : h('span', { class: 'muted' }, n.gpu_present === false ? t('keine GPU') : t('keine GPU-Werte (kein Agent)'))),
    td(L3, loaded.length ? h('ul', { class: 'models-loaded' }, loaded.map(([m, g]) => h('li', null,
      link(['model', m], m), h('span', { class: 'muted' }, gib(g)),
      Object.hasOwn(spill, m) ? badge('bad', t('{g} GiB im RAM', { g: Number(spill[m]).toFixed(1) }), t('ein Teil liegt im Arbeitsspeicher und läuft auf der CPU: jede Anfrage ist viel langsamer')) : null)))
      : h('span', { class: 'muted' }, t('nichts geladen'))),
    td(L4, t('{i} / {m}', { i: n.inflight ?? 0, m: n.max_inflight ?? '?' }), waiting ? h('div', { class: 'warn' }, t('{n} wartend', { n: waiting })) : null),
    td(L5, agents.length ? agents.map(r => h('div', null, (r.facts || {}).agent_version || '?',
      r.connected ? h('span', { class: 'muted' }, ' · ' + t('verbunden')) : h('span', { class: 'warn' }, ' · ' + t('nicht verbunden')),
      (r.update || {}).pending ? [' ', badge('warn', '→ ' + r.update.available)] : null))
      : h('span', { class: 'muted' }, t('ohne Agent (statisch)'))));
}
function agentPendingCard(r) {
  const f = r.facts || {};
  return h('div', { class: 'card attn-warn', sec: 'pa:' + r.fp },
    h('header', null, h('h3', null, link(['node', r.name], r.name)), badge('acc', t('wartet auf Freigabe'))),
    kv([[t('Rechner'), [f.hostname, f.manufacturer, f.model].filter(Boolean).join(' · ')], ['GPU', [f.gpu, f.vram_total_mib ? (f.vram_total_mib / 1024).toFixed(1) + ' GiB' : ''].filter(Boolean).join(' · ')],
        [t('Schlüssel'), h('span', { class: 'mono' }, r.fp)], [t('von'), r.remote || '–'], [t('seit'), tsText(r.first_seen)]]),
    h('div', { class: 'row' }, h('button', { class: 'primary', click: ['nodeApprove', r.fp, r.name], fk: 'ap:' + r.fp }, t('freigeben')),
      h('button', { click: ['nodeDel', r.fp, r.name], fk: 'dl:' + r.fp }, t('löschen'))));
}
// Router 0.66.0 (ADR-0187): the node's inference server as the router acts on it. No upstream block = Ollama; a server
// that loads and unloads single models (agent fact model_load_api) is a llama-server in router mode.
function upstreamKind(n) {
  const u = n.upstream;
  if (!u) return 'Ollama';
  return u.model_load_api === 'llama-server' ? t('llama-server, lädt und entlädt Modelle einzeln') : t('OpenAI-kompatibler Server');
}
function viewNode(name) {
  const st = D.state, n = Object.hasOwn(st.nodes, name) ? st.nodes[name] : null, regs = registry().filter(r => r.name === name);
  const head = viewHead(name, { crumbs: link(['nodes'], t('Knoten')), sub: nodeSub(),
    badges: n ? [stateBadge(n), ...nodeFlags(n)] : regs.map(r => badge(r.state === 'pending' ? 'acc' : 'bad', r.state === 'pending' ? t('wartet auf Freigabe') : t('gesperrt'))) });
  if (!n && !regs.length) return [head, sec('nf', null, null, empty(t('Diesen Knoten gibt es nicht (mehr).')), link(['nodes'], t('Alle Knoten →')))];
  const out = [head];
  if (n) {
    const waiting = ((st.admission || {}).by_node || {})[name] || 0;
    const gg = n.gpu_guard || {};
    out.push(sec('run', t('Zustand'), link(['decisions', { q: name }], t('Entscheidungen zu diesem Knoten →')), h('div', { class: 'grid wide' },
      card({ sec: 'state' }, h('h3', null, t('Betrieb')), kv([
        [t('Zustand'), [tv(n.state), n.busy_reason ? ' – ' + tv(n.busy_reason) : '']],
        [t('Anfragen'), [t('{i} von {m} laufend', { i: n.inflight ?? 0, m: n.max_inflight ?? '?' }), waiting ? h('span', { class: 'warn' }, ' · ' + t('{n} wartend', { n: waiting })) : null]],
        ['Breaker', n.breaker || '–'],
        [t('GPU-Schutz'), gg.state ? [tv(gg.state), gg.limit_w ? ` · ${gg.limit_w} W` : '', gg.reason ? ' · ' + tv(gg.reason) : ''] : (gg.policy === false ? t('nicht beachtet') : '–')],
        [t('Schlaf'), n.power === 'asleep' ? t('schläft seit {t} (vom Agenten gemeldet)', { t: when(n.power_since) }) : n.power || '–'],
        [t('Messruhe'), n.quiet ? t('Messruhe bis {u} ({r}): kein Entladen, kein Vorwärmen', { u: when(n.quiet.until), r: n.quiet.reason || '' }) : '–'],
        [t('Verbindung'), [n.tunnel ? t('Tunnel') : 'HTTP', n.tls ? ' · TLS' : '', ' · Ollama ' + (n.ollama_source || '?'), n.heartbeat_age_s != null ? ' · ' + t('Heartbeat {a}', { a: ago(n.heartbeat_age_s) }) : '']],
        [t('Inferenzserver'), upstreamKind(n)],
        // the declared configuration of the node's OpenAI-compatible server (ADR-0172): label, listed start arguments
        // (null = not given, '' = given without a value) and the keyed digest; null = the agent reports none
        n.upstream_profile ? [t('Server-Profil'), [n.upstream_profile.label || null,
          ...Object.entries(n.upstream_profile.args || {}).map(([k, v]) => v === null ? `${k} ${t('nicht gesetzt')}` : v === '' ? k : `${k}=${v}`),
          n.upstream_profile.digest ? t('Digest {d}', { d: n.upstream_profile.digest }) : null].filter(Boolean).join(' · ') || '–'] : null,
      ])),
      card({ sec: 'gpu' }, h('h3', null, 'GPU & VRAM'), kv([
        ['GPU', n.gpu || (n.gpu_present === false ? t('keine GPU') : '–')],
        [t('Auslastung'), n.gpu_known ? `${n.gpu_util} %` : t('keine GPU-Werte (kein Agent)')],
        ['VRAM', n.gpu_known ? t('{f} frei · {u} belegt · {t} gesamt', { f: gib(n.vram_free_gib), u: gib(n.vram_used_gib), t: gib(n.vram_total_gib) }) : gib(n.vram_total_gib)],
        [t('fremd'), [gib(n.foreign_vram_gib), n.baseline_gib ? ' · ' + t('Baseline {b}', { b: gib(n.baseline_gib) }) : '']],
        n.children_vram_gib ? [t('Kindprozesse'), gib(n.children_vram_gib)] : null,
        n.memory ? [t('Arbeitsspeicher'), t('{a} frei von {t}', { a: gib(n.memory.ram_available_gib), t: gib(n.memory.ram_total_gib) })] : null,
        n.ollama_runners ? [t('Ollama-Runner'), t('{c} Prozesse · {m} MiB', { c: n.ollama_runners.count, m: n.ollama_runners.private_mib })] : null,
        // the allowlisted settings of the node's Ollama child (ADR-0162); null = the agent cannot tell, {} = none set
        n.ollama_env ? [t('Ollama-Einstellungen'), Object.keys(n.ollama_env).length
          ? Object.entries(n.ollama_env).map(([k, v]) => `${k}=${v}`).join(' · ') : t('keine gesetzt')] : null,
        // the TLS key exchange group the agent reports for its tunnel (ADR-0209); null = the agent cannot tell
        n.tunnel_key_exchange ? [t('Schlüsselaustausch des Tunnels'), n.tunnel_key_exchange] : null,
      ])))));
    // findings on the node: its Ollama settings (e.g. parallel slots with a large context) and its tunnel's key exchange
    const posture = Array.isArray(n.posture) ? n.posture : [];
    if (posture.length) out.push(sec('posture', t('Hinweise zum Knoten'), null, card(null, h('ul', { class: 'plain lines' },
      posture.map((f, i) => h('li', { sec: 'pf:' + i }, badge(f.severity === 'warning' || f.severity === 'critical' ? 'warn' : '', tv(f.severity || 'info')),
        ' ', f.text || f.code, f.next_step ? h('div', { class: 'muted small' }, f.next_step) : null))))));
    const memOf = m => Object.hasOwn(n.loaded_memory || {}, m) ? n.loaded_memory[m] : null;   // ADR-0161: size, VRAM and RAM per model
    // only where part of the model is in system RAM (from 0.05 GiB, the threshold of X-Skirnir-Offload); a node without a
    // GPU always computes in RAM, so the split says nothing there
    const split = m => { const x = memOf(m); return x && n.gpu_present !== false && x.vram_gib != null && x.ram_gib >= 0.05
      ? h('span', { class: 'muted small' }, t('{v} VRAM · {r} RAM', { v: gib(x.vram_gib), r: gib(x.ram_gib) })) : null; };
    const loaded = Object.entries(n.loaded || {}), spill = n.ram_spill_gib || {};
    const lset = new Set([...loaded.map(([m]) => m), ...(n.loaded_names_by_digest || [])]);
    out.push(sec('models', t('Modelle'), null, card(null,
      h('h3', null, t('Geladen')),
      loaded.length ? h('ul', { class: 'models-loaded' }, loaded.map(([m, g]) => h('li', null, link(['model', m], m), h('span', { class: 'muted' }, gib(g)),
        split(m), Object.hasOwn(spill, m) ? badge('bad', t('{g} GiB im RAM', { g: Number(spill[m]).toFixed(1) })) : null))) : empty(t('nichts geladen')),
      h('h3', { class: 'mt-10' }, t('Auf dem Knoten')),
      h('div', null, (n.models || []).map(m => h('a', { route: ['model', m], class: ['badge', lset.has(m) ? 'loaded' : ''], title: lset.has(m) ? t('geladen') : null }, m))),
      (n.standby_models || []).length ? [h('h3', { class: 'mt-10' }, t('Standby-Ollama')), h('div', null, n.standby_models.map(m => badge('', m)))] : null)));
  } else out.push(sec('nostate', null, null, empty(t('Der Router führt diesen Knoten nicht im Betrieb: er wartet auf Freigabe oder ist gesperrt.'))));
  for (const r of regs) out.push(agentSection(r), policySection(r));
  return out;
}
function updateLine(label, u) {
  if (!u || !u.state) return null;
  const cls = u.state === 'failed' || u.state === 'stalled' ? 'bad' : u.state === 'done' ? 'ok' : u.state === 'manual' ? 'muted' : 'warn';
  return h('div', { class: ['small', cls] }, `${label}${label ? ' ' : ''}${u.version || ''}: ${u.state}`, u.message ? ' – ' + u.message : '', u.ts ? h('span', { class: 'muted' }, ' ' + u.ts.slice(11)) : null);
}
function agentButtons(r) {
  const u = r.update || {}, ou = r.ollama_update || {};
  const acts = r.state === 'pending' ? [h('button', { class: 'primary', click: ['nodeApprove', r.fp, r.name], fk: 'ap:' + r.fp }, t('freigeben')), h('button', { click: ['nodeDel', r.fp, r.name], fk: 'dl:' + r.fp }, t('löschen'))]
    : r.state === 'approved' ? [h('button', { click: ['nodeRevoke', r.fp, r.name], fk: 'rv:' + r.fp }, t('sperren'))]
    : [h('button', { click: ['nodeApprove', r.fp, r.name], fk: 'ap:' + r.fp }, t('wieder freigeben')), h('button', { click: ['nodeDel', r.fp, r.name], fk: 'dl:' + r.fp }, t('löschen'))];
  if (r.state === 'approved' && u.pending && r.connected) acts.push(h('button', { click: ['nodeUpdate', r.fp, String(u.available ?? ''), r.name], fk: 'up:' + r.fp }, t('auf {v} aktualisieren', { v: u.available })));
  if (r.state === 'approved' && ou.pending && ou.managed === true && r.connected) acts.push(h('button', { click: ['nodeOllamaUpdate', r.fp, String(ou.available ?? ''), r.name], fk: 'ou:' + r.fp }, t('Ollama auf {v} aktualisieren', { v: ou.available })));
  return acts;
}
function agentSection(r) {
  const f = r.facts || {}, u = r.update || {}, ou = r.ollama_update || {};
  const why = ollamaUnmanaged(ou);
  const host = [f.manufacturer, f.model].filter(Boolean).join(' ');
  return sec('agent:' + r.fp, t('Agent'), null, card({ class: r.state === 'pending' ? 'attn-warn' : '' },
    kv([
      [t('Status'), [r.state === 'approved' ? t('freigegeben') : r.state === 'pending' ? t('wartet auf Freigabe') : t('gesperrt'), ' · ', r.connected ? t('verbunden') : t('nicht verbunden')]],
      [t('Schlüssel'), h('span', { class: 'mono' }, r.fp)],
      [t('seit'), [tsText(r.first_seen), r.remote ? ' · ' + r.remote : '']],
      [t('Rechner'), [f.hostname || '', host ? ' · ' + host : '', f.os ? ` · ${f.os}/${f.arch || ''}` : '']],
      ['GPU / VRAM', [f.gpu || '–', f.vram_total_mib ? ' · ' + (f.vram_total_mib / 1024).toFixed(1) + ' GiB' : '']],
      ['MAC (WOL)', [f.mac || '–', f.local_ip ? ' · ' + f.local_ip : '']],
      [t('Agent-Version'), [f.agent_version || '?', ' ', u.pending ? badge('warn', '→ ' + u.available, t('neue Version hinterlegt')) : null]],
      [t('Ollama-Version'), [ou.current || f.ollama_version || '?', ' ', why ? badge('', t(why[0]), t(why[1])) : ou.unmanaged_reason === 'agent' && ou.pending ? badge('', t('Agent ≥ 0.12.1 nötig'), t('Der Agent meldet erst ab 0.12.1, ob er Ollama steuert; bis dahin schickt der Router keine Ollama-Updates')) : null,
        ou.pending ? badge('warn', '→ ' + ou.available, t('neuere Ollama-Version verfügbar')) : null]],
      ['Baseline', r.learned && r.learned.baseline_gib != null ? t('{g} GiB gelernt ({n} Proben)', { g: r.learned.baseline_gib, n: r.learned.samples || 0 }) : t('noch nichts gelernt')],
    ]),
    updateLine('Update', u), updateLine('Ollama', ou),
    h('div', { class: 'row' }, agentButtons(r))));
}
function policySection(r) {
  const p = r.policy || {}, why = ollamaUnmanaged(r.ollama_update);
  const num = (field, label, title, conv, a, unit) => h('label', { title }, label + ' ',
    h('input', { type: 'number', class: 'w-70', value: p[field] ?? '', change: ['nodePolicy', r.fp, field, conv], fk: 'pol:' + r.fp + ':' + field, ...a }), unit ? ' ' + unit : '');
  const chk = (field, label, title, on, disabled) => h('label', { title, class: disabled ? 'muted' : null },
    h('input', { type: 'checkbox', checked: on, disabled, change: ['nodePolicy', r.fp, field, 'checked'], fk: 'pol:' + r.fp + ':' + field }), ' ' + label);
  return sec('policy:' + r.fp, t('Policy'), null, card(null,
    h('p', { class: 'sub' }, t('Wirkt sofort beim Ändern eines Felds.')),
    h('div', { class: 'formgrid' },
      chk('wol', 'WOL', t('Wake-on-LAN, wenn der Router den Knoten braucht'), !!p.wol),
      num('weight', t('Gewicht'), t('Anteil bei gleich guten Knoten'), 'num', { min: 1, max: 10, value: p.weight ?? 1 }),
      num('max_inflight', t('gleichzeitig'), t('gleichzeitige Anfragen (Admission); leer = Default aus der Konfiguration; sollte OLLAMA_NUM_PARALLEL des Rechners entsprechen'), 'numIfSet', { min: 1, max: 32, placeholder: 'def' }),
      num('busy_gpu_util_pct', t('busy ab GPU'), t('busy ab dieser GPU-Auslastung in % (mit >= 1 GiB fremdem VRAM); leer = global (Einstellungen › Busy-Erkennung)'), 'numIfSet', { min: 1, max: 100, placeholder: 'glob' }, '%'),
      num('busy_foreign_gib', t('busy ab fremd'), t('busy ab so viel fremdem VRAM über der Baseline in GiB; leer = global. Kleine Karten brauchen kleinere Werte: auf 16 GiB neben 8 GiB Ollama bleibt einem Spiel nie 6 GiB'), 'numIfSet', { min: 0.1, max: 64, step: 0.5, placeholder: 'glob' }, 'GiB'),
      chk('gpu_guard', t('GPU-Schutz beachten'), t('Router beachtet den GPU-Schutz-Status dieses Agenten: Deckel 1 in Stufe 2, Score-Abzug bei Hochlast, Probleme an HA. Aus z. B. für Karten ohne 12V-2x6-Stecker; der Agent setzt sein Power-Limit trotzdem'), p.gpu_guard !== false),
      chk('mqtt', t('MQTT-Gerät in HA'), null, p.mqtt !== false),
      chk('auto_update', t('Auto-Update'), t('Router bringt diesen Agenten selbsttätig auf die hinterlegte Version (Kanarienvogel zuerst, dann die anderen nach der Wartezeit); nur im Leerlauf'), !!p.auto_update),
      chk('ollama_auto_update', t('Ollama-Auto-Update'), why ? t('Nicht verfügbar: {r}', { r: t(why[1]) }) : t('Router bringt Ollama auf diesem Knoten selbsttätig auf die neueste Version: nur im Nachtfenster, Kanarienvogel zuerst, nur im Leerlauf. Voraussetzung: Ollama läuft als Kind des Agenten'), !!p.ollama_auto_update && !why, !!why)),
    p.foreign_vram_baseline_gib != null ? h('p', { class: 'sub' }, t('Baseline aus der Policy: {g} GiB', { g: p.foreign_vram_baseline_gib })) : null));
}
function viewUpdates() {
  const au = D.agentUpdate || {}, ou = D.ollamaUpdate || {}, m = au.manifest, l = ou.latest || {};
  const regs = registry().filter(r => r.state === 'approved').sort((a, b) => a.name.localeCompare(b.name));
  return [
    viewHead('Updates', { crumbs: link(['nodes'], t('Knoten')), sub: nodeSub() }),
    sec('agent', t('Agent-Update'), null, card(null, errLine('agentUpdate'),
      m ? kv([[t('hinterlegt'), h('b', null, m.version)], [t('Dateien'), (m.files || []).map(f => f.os + '/' + f.arch).join(', ')],
              [t('Signatur'), au.signed ? h('span', { class: 'ok' }, t('signiert')) : h('span', { class: 'bad' }, t('unsigniert'))],
              // ADR-0213: the post-quantum half of the hybrid signature; nodes with update.mldsa_public_keys require it
              [t('Hybrid-Signatur (ML-DSA-65)'), au.signed_mldsa65 ? h('span', { class: 'ok' }, t('signiert')) : h('span', { class: 'muted' }, t('nur Ed25519'))],
              ['Rollout', t(au.enabled ? 'an' : 'aus')], [t('Kanarienvogel'), au.canary ? t('Kanarienvogel {c}, danach {h} h warten', { c: au.canary, h: au.canary_clean_h }) : t('kein Kanarienvogel')]])
        : empty(t('kein Agent-Update hinterlegt (deploy.py --agent legt Binaries und Manifest auf den Router)')))),
    sec('ollama', t('Ollama-Update'), null, card(null, errLine('ollamaUpdate'),
      kv([[t('neueste Ollama-Version'), l.version ? [h('b', null, l.version), h('span', { class: 'muted' }, ' (' + t('geprüft {t}', { t: tsText(l.checked_ts) }) + ')')]
            : l.error ? h('span', { class: 'bad' }, t('Versionsprüfung fehlgeschlagen: {e}', { e: l.error })) : t('noch nicht geprüft')],
          ['Rollout', t(ou.enabled ? 'an' : 'aus')],
          [t('Fenster'), ou.window_start && ou.window_end ? t('Fenster {a}–{b}', { a: ou.window_start, b: ou.window_end }) + (ou.in_window ? ' · ' + t('jetzt offen') : '') : t('jederzeit')],
          [t('Kanarienvogel'), ou.canary ? t('Kanarienvogel {c}, danach {h} h warten', { c: ou.canary, h: ou.canary_clean_h }) : t('kein Kanarienvogel')]]),
      ou.hold ? h('p', { class: 'bad' }, t('Rollout von {v} wartet, mehr im Arbeitsspeicher als vorher: {n}', { v: ou.hold.version,
        n: Object.entries(ou.hold.nodes || {}).map(([nd, rs]) => nd + ' (' + rs.map(x => `${x.model} ${x.gib} GiB / ${x.baseline_gib} GiB`).join(', ') + ')').join('; ') })) : null,
      h('div', { class: 'row' }, h('button', { click: ['ollamaCheck'], fk: 'ocheck' }, t('jetzt prüfen'))))),
    sec('nodes', t('Je Knoten'), null, regs.length ? card(null, h('div', { class: 'scroll-x' }, h('table', null,
      h('thead', null, h('tr', null, [t('Knoten'), 'Agent', '', 'Ollama', ''].map(x => h('th', null, x)))),
      h('tbody', null, regs.map(r => {
        const u = r.update || {}, o = r.ollama_update || {}, why = ollamaUnmanaged(o), f = r.facts || {};
        return h('tr', null, h('td', null, link(['node', r.name], r.name), r.connected ? null : h('div', { class: 'sub warn' }, t('nicht verbunden'))),
          h('td', null, f.agent_version || '?', ' ', u.pending ? badge('warn', '→ ' + u.available) : null, updateLine('', u)),
          h('td', null, u.pending && r.connected ? h('button', { class: 'small', click: ['nodeUpdate', r.fp, String(u.available ?? ''), r.name], fk: 'up:' + r.fp }, t('auf {v} aktualisieren', { v: u.available })) : null),
          h('td', null, o.current || f.ollama_version || '?', ' ', why ? badge('', t(why[0]), t(why[1])) : null, o.pending ? badge('warn', '→ ' + o.available) : null, updateLine('', o)),
          h('td', null, o.pending && o.managed === true && r.connected ? h('button', { class: 'small', click: ['nodeOllamaUpdate', r.fp, String(o.available ?? ''), r.name], fk: 'ou:' + r.fp }, t('Ollama auf {v} aktualisieren', { v: o.available })) : null));
      }))))) : empty(t('noch kein Agent registriert'))),
  ];
}

// ---- roles and Try it ----
const isCloud = m => !!((CFG && Object.hasOwn(CFG.models, m) && CFG.models[m]) || {}).cloud;
function allModels() {
  const s = new Set(Object.keys((CFG && CFG.models) || {}));
  if (D.state) for (const n of Object.values(D.state.nodes)) for (const m of n.models || []) s.add(m);
  return [...s].sort((a, b) => (isCloud(a) - isCloud(b)) || a.localeCompare(b));
}
// Router 0.15.0: can a node serve the model now, only after switching to a standby Ollama (OpenAI-compatible server held),
// or not at all? Shown in the model lists so a choice that cannot be served is visible as such.
function modelReach(m) {
  if (!D.state || isCloud(m)) return 'now';
  const nodes = Object.values(D.state.nodes).filter(n => n.state !== 'offline');
  if (nodes.some(n => (n.models || []).includes(m))) return 'now';
  if (nodes.some(n => (n.standby_models || []).includes(m))) return 'switch';
  return 'none';
}
const REACH_MARK = { now: '', switch: ' ↻', none: ' ✕' };
const modelLabel = m => (isCloud(m) ? '☁ ' : '') + m + REACH_MARK[modelReach(m)];
const modelTitle = m => ({ now: null, switch: t('erst nach Umschalten: der Router hält den OpenAI-Server an und der Standby-Ollama übernimmt (1–3 min)'),
                           none: t('kein Knoten kann dieses Modell gerade bedienen') })[modelReach(m)];
const modelOptions = sel => allModels().map(m => h('option', { value: m, title: modelTitle(m), selected: m === sel }, modelLabel(m)));
const roleSub = () => [[['roles'], t('Rollen')], [['try'], t('Ausprobieren')]];
// The role list is a table to compare roles (ADR-0186): its tiers in order, which tier can serve now, priority, warm
// first and experiments; a role is edited in its own view (#role/<name>), whose changes feed the one save bar.
const ROLE_COLS = () => [t('Rolle'), t('Stufen'), t('jetzt bereit'), t('Priorität'), t('warm zuerst'), t('Experimente')];
const roleChanged = rname => !CFG0 || JSON.stringify(CFG0.roles[rname]) !== JSON.stringify(CFG.roles[rname]);
function roleReady(r) {   // the first tier a node or a cloud provider can serve now, by the same reach as the editor's marks
  const i = r.tiers.findIndex(tr => modelReach(tr.model) === 'now');
  if (i >= 0) return [t('Stufe {n}', { n: i + 1 }), h('div', { class: 'muted' }, modelLabel(r.tiers[i].model))];
  const sw = r.tiers.findIndex(tr => modelReach(tr.model) === 'switch');
  if (sw >= 0) return h('span', { class: 'warn', title: modelTitle(r.tiers[sw].model) }, t('nach Umschalten (Stufe {n})', { n: sw + 1 }));
  return h('span', { class: 'bad' }, t('kein Knoten'));
}
function roleRow(rname, r) {
  const [L1, L2, L3, L4, L5, L6] = ROLE_COLS();
  const lf = r.latency_first, exps = ['canary', 'shadow'].filter(k => r[k]);
  return h('tr', { sec: 'r:' + rname },
    td(L1, h('span', { class: 'nowrap' }, link(['role', rname], h('code', null, rname + ':latest')),
      roleChanged(rname) ? h('span', { class: 'warn', title: t('ungespeicherte Änderungen') }, ' ●') : null)),
    td(L2, h('ol', { class: 'tiers' }, r.tiers.map(tr => h('li', { title: modelTitle(tr.model) }, link(['model', tr.model], modelLabel(tr.model)),
      h('span', { class: 'muted' }, ' @' + Math.round((tr.num_ctx || 0) / 1024) + 'k' + (tr.busy_ok ? ' · busy_ok' : '')))))),
    td(L3, roleReady(r)),
    td(L4, r.priority || 'normal'),
    td(L5, lf == null ? h('span', { class: 'muted' }, t('global ({v})', { v: t(CFG.warm_first ? 'an' : 'aus') })) : t(lf ? 'an' : 'aus')),
    td(L6, exps.length ? exps.map(k => h('div', null, (k === 'canary' ? '🐤 ' : '🌒 ') + r[k].model + ' · ' + r[k].percent + ' %'))
      : h('span', { class: 'muted' }, '–')));
}
function viewRoles() {
  if (!CFG) return [viewHead(t('Rollen')), sec('l', null, null, errLine('config') || empty(t('Lädt …')))];
  const names = Object.keys(CFG.roles);
  return [
    viewHead(t('Rollen'), { sub: roleSub(), intro: t('Clients sehen jede Rolle als <rolle>:latest. Die Rangliste gilt für Kaltstarts und als Qualitätsobergrenze; ein geladenes Modell der Liste gewinnt (warm zuerst), Rang 1 wird nach einer Spielphase wieder vorgeladen; busy_ok darf auf einem Spiel-Rechner laufen; ☁ = Cloud-Stufe, ↻ = erst nach Umschalten, ✕ = gerade kein Knoten.') }),
    sec('list', null, names.length ? h('span', { class: 'muted small' }, t('Ändern: Rolle anklicken')) : null,
      names.length ? card(null, h('div', { class: 'scroll-x' }, h('table', { class: 'ctable' },
        h('thead', null, h('tr', null, ROLE_COLS().map(c => h('th', { scope: 'col' }, c)))),
        h('tbody', null, names.map(r => roleRow(r, CFG.roles[r]))))))
        : empty(t('Noch keine Rolle. Lege unten eine an.'))),
    sec('add', null, null, card(null, h('div', { class: 'row' },
      h('input', { type: 'text', class: 'w-200', placeholder: t('neue Rolle, z. B. vision'), value: FORMS.role.name, input: ['field', 'role', 'name', 'text'], fk: 'newrole', 'aria-label': t('neue Rolle') }),
      h('button', { click: ['addRole'], fk: 'addrole' }, t('+ Rolle')),
      h('label', { class: 'ml-auto' }, h('input', { type: 'checkbox', checked: !!CFG.expose_concrete_models, change: ['exposeConcrete'], fk: 'expose' }), ' ' + t('konkrete Modellnamen auch an Clients anbieten'))))),
  ];
}
function viewRole(name) {
  name = name.replace(/:latest$/, '');  // clients name a role standard:latest; the link may carry it
  const head = viewHead(name + ':latest', { crumbs: link(['roles'], t('Rollen')), sub: roleSub() });
  if (!CFG) return [head, sec('l', null, null, errLine('config') || empty(t('Lädt …')))];
  if (!Object.hasOwn(CFG.roles, name)) return [head, sec('nf', null, null, empty(t('Die Rolle {r} gibt es nicht (mehr).', { r: name })), link(['roles'], t('Alle Rollen →')))];
  return [head, sec('edit', null, link(['decisions', { q: name }], t('Entscheidungen zu dieser Rolle →')), roleCard(name, CFG.roles[name], false))];
}
function roleCard(rname, r, isTarget) {
  const capsEff = D.state.capabilities_effective || {};
  const caps = r.tiers.map(tr => capsEff[tr.model] || (D.state.capabilities || {})[tr.model]);
  const cloudTiers = r.tiers.filter(tr => isCloud(tr.model)).length;
  const lf = r.latency_first, prio = r.priority || 'normal';
  const changed = roleChanged(rname);
  return h('div', { class: ['card', 'role', isTarget ? 'target' : ''], sec: 'role:' + rname, id: 'role-' + rname.replace(/[^\w-]/g, '_') },
    h('header', null, h('h3', null, h('code', null, rname + ':latest')), changed ? badge('acc', CFG0 && CFG0.roles[rname] ? t('geändert') : t('neu')) : null,
      h('select', { class: 'w-auto', title: t('leer = globale Einstellung (warm_first={v})', { v: CFG.warm_first }), change: ['roleField', rname, 'latency_first', 'flagOrNull'], fk: 'lf:' + rname, 'aria-label': t('warm zuerst') },
        h('option', { value: '', selected: lf == null }, t('warm zuerst: global ({v})', { v: t(CFG.warm_first ? 'an' : 'aus') })),
        h('option', { value: '1', selected: lf === true }, t('warm zuerst: an')),
        h('option', { value: '0', selected: lf === false }, t('warm zuerst: aus (strikt nach Rang)'))),
      h('select', { class: 'w-auto', title: t('Prioritätsklasse beim Warten auf einen vollen Knoten: interactive vor normal vor batch (Alterung verhindert Verhungern)'), change: ['roleField', rname, 'priority', 'text'], fk: 'pr:' + rname, 'aria-label': t('Priorität') },
        ['interactive', 'normal', 'batch'].map(p => h('option', { value: p, selected: p === prio }, t('Priorität') + ': ' + p))),
      caps.some(c => c && !c.includes('tools')) ? h('span', { class: 'warn small', title: t('HA-Voice/AI-Task brauchen tools') }, t('⚠ eine Stufe ohne tools')) : null,
      cloudTiers ? h('span', { class: 'cloudc small', title: t('Cloud-Stufe(n): greift, wenn kein lokaler Knoten kann, eine Fähigkeit fehlt oder der Client execution: cloud verlangt - Datenklasse, Scan und Budget begrenzen') }, `☁ ${cloudTiers} ` + t(cloudTiers > 1 ? 'Cloud-Stufen' : 'Cloud-Stufe')) : null,
      h('button', { class: 'small ml-auto', click: ['delRole', rname], fk: 'dr:' + rname }, t('Rolle löschen'))),
    h('div', { class: 'tier head' }, h('span'), h('span', null, t('Modell')), h('span', null, 'num_ctx max'), h('span', null, 'busy_ok'), h('span')),
    r.tiers.map((tr, i) => h('div', { class: 'tier' }, h('span', { class: 'muted' }, `${i + 1}.`),
      h('select', { change: ['tierField', rname, i, 'model', 'text'], fk: `tm:${rname}:${i}`, 'aria-label': t('Modell der Stufe {n}', { n: i + 1 }) }, modelOptions(tr.model)),
      h('input', { type: 'number', value: tr.num_ctx, step: 1024, min: 1024, change: ['tierField', rname, i, 'num_ctx', 'num'], fk: `tc:${rname}:${i}`, 'aria-label': 'num_ctx' }),
      isCloud(tr.model) ? h('span', { class: 'cloudc small', title: t('Cloud: kein busy, kein VRAM') }, '☁ Cloud')
        : h('label', null, h('input', { type: 'checkbox', checked: !!tr.busy_ok, change: ['tierField', rname, i, 'busy_ok', 'checked'], fk: `tb:${rname}:${i}` }), ' busy_ok'),
      h('span', null, h('button', { class: 'small', click: ['moveTier', rname, i, -1], fk: `tu:${rname}:${i}`, disabled: i === 0, 'aria-label': t('Stufe nach oben') }, '↑'), ' ',
        h('button', { class: 'small', click: ['moveTier', rname, i, 1], fk: `td:${rname}:${i}`, disabled: i === r.tiers.length - 1, 'aria-label': t('Stufe nach unten') }, '↓'), ' ',
        h('button', { class: 'small', click: ['delTier', rname, i], fk: `tx:${rname}:${i}`, 'aria-label': t('Stufe entfernen') }, '✕')))),
    h('div', { class: 'row' }, h('button', { class: 'small', click: ['addTier', rname], fk: 'at:' + rname }, t('+ Stufe'))),
    expEditor(rname, 'canary', r), expEditor(rname, 'shadow', r));
}
function expEditor(rname, kind, r) {
  const v = r[kind];
  const label = kind === 'canary' ? '🐤 Canary' : '🌒 Shadow';
  const tip = t(kind === 'canary' ? 'Anteil der Anfragen läuft auf diesem Modell (auch kalt), Ergebnis geht an den Client - Kandidat mit echtem Verkehr messen'
    : 'Anteil der Anfragen läuft NACH der Antwort noch einmal auf diesem Modell; der Client merkt nichts, Tempo/Fehler/Usage (Client shadow) zeigen den Kandidaten');
  if (!v) return h('div', { class: 'exp' }, h('span', { class: 'muted', title: tip }, label), h('span', null, h('button', { class: 'small', click: ['expAdd', rname, kind], fk: `ea:${rname}:${kind}` }, t('+ einrichten'))));
  return h('div', { class: 'exp' }, h('span', { class: 'muted', title: tip }, label),
    h('select', { change: ['expField', rname, kind, 'model', 'text'], fk: `em:${rname}:${kind}`, 'aria-label': label }, modelOptions(v.model)),
    h('input', { type: 'number', value: v.num_ctx, step: 1024, min: 1024, title: 'num_ctx', change: ['expField', rname, kind, 'num_ctx', 'num'], fk: `ec:${rname}:${kind}` }),
    h('span', { class: 'row' }, h('input', { type: 'number', value: v.percent, min: 0, max: 100, class: 'w-70', title: t('Prozent der Anfragen'), change: ['expField', rname, kind, 'percent', 'num'], fk: `ep:${rname}:${kind}` }), '%',
      h('button', { class: 'small', title: t('entfernen'), click: ['expDel', rname, kind], fk: `ex:${rname}:${kind}`, 'aria-label': t('entfernen') }, '✕')));
}
function viewTry() {
  const T = FORMS.try, L = FORMS.lt, cc = D.state.cloud_config || {};
  const models = CFG ? [...Object.keys(CFG.roles).map(r => [r + ':latest', t('Rolle') + ' ' + r, null]), ...allModels().filter(m => !isCloud(m)).map(m => [m, modelLabel(m), modelTitle(m)])] : [];
  if (!T.model && models.length) T.model = models[0][0];
  const sel = (key, title, opts) => h('select', { title, change: ['field', 'try', key, 'text'], fk: 'try:' + key, 'aria-label': title }, opts.map(([v, l]) => h('option', { value: v, selected: T[key] === v }, l)));
  return [
    viewHead(t('Ausprobieren'), { crumbs: link(['roles'], t('Rollen')), sub: roleSub(), intro: t('Eine Anfrage durch den Router: gewählter Knoten, Stufe, Modell, Kontext, Dauer, übersprungene Stufen mit Grund, Antwort.') }),
    sec('try', null, null, card(null,
      h('div', { class: 'formgrid' },
        h('select', { change: ['field', 'try', 'model', 'text'], fk: 'try:model', 'aria-label': t('Rolle oder Modell'), class: 'wide2' }, models.map(([v, l, ti]) => h('option', { value: v, title: ti, selected: T.model === v }, l))),
        h('input', { type: 'number', placeholder: t('num_ctx (optional)'), value: T.ctx, input: ['field', 'try', 'ctx', 'text'], fk: 'try:ctx', 'aria-label': 'num_ctx' }),
        sel('exec', t('routing.execution: auto = Rollenreihenfolge, local = nie Cloud, cloud = Cloud-Stufen zuerst'), [['', 'execution: auto'], ['local', 'execution: local'], ['cloud', 'execution: cloud']]),
        sel('cls', t('routing.data_class: Deklaration; Cloud nur bis zur konfigurierten Grenze'), [['', t('Datenklasse') + ': Default (' + (cc.default_data_class || 'personal') + ')'], ...(cc.data_classes || []).map(d => [d, t('Datenklasse') + ': ' + d])]),
        sel('prio', 'routing.priority', [['', t('Priorität: Rolle')], ['interactive', 'interactive'], ['normal', 'normal'], ['batch', 'batch']]),
        h('label', { class: 'muted', title: t('thinking-Modelle (glm, qwen3.6, gpt-oss, granite) erzeugen sonst hunderte unsichtbare Denk-Token vor der Antwort') },
          h('input', { type: 'checkbox', checked: T.think, change: ['field', 'try', 'think', 'checked'], fk: 'try:think' }), ' ' + t('Nachdenken (think)'))),
      h('textarea', { rows: 3, input: ['field', 'try', 'prompt', 'text'], fk: 'try:prompt', 'aria-label': t('Prompt'), class: 'mt-10' }, T.prompt),
      h('div', { class: 'row' }, h('button', { class: 'primary', click: ['tryIt'], fk: 'try:send', disabled: T.running }, T.running ? t('… läuft') : t('Senden'))),
      h('pre', { class: T.out ? '' : 'muted', 'aria-live': 'polite' }, T.out || t('Ergebnis erscheint hier: gewählter Knoten, Stufe, Modell, Kontext, Dauer, übersprungene Stufen mit Grund, Antwort.')))),
    sec('load', t('Lasttest'), null, card(null,
      h('p', { class: 'sub' }, t('Modell und Prompt von oben, n Anfragen mit Parallelität c durch den Router; Sonden mit Priorität interactive alle 2 s zeigen, ob Sprachbefehle den Stau überholen.')),
      h('div', { class: 'row' },
        h('label', { class: 'muted' }, 'n ', h('input', { type: 'number', value: L.n, min: 1, max: 300, class: 'w-70', input: ['field', 'lt', 'n', 'num'], fk: 'lt:n' })),
        h('label', { class: 'muted' }, t('parallel') + ' ', h('input', { type: 'number', value: L.c, min: 1, max: 16, class: 'w-60', input: ['field', 'lt', 'c', 'num'], fk: 'lt:c' })),
        h('label', { class: 'muted', title: t('alle 2 s eine Anfrage mit routing.priority interactive - ihre Wartezeit im Vergleich zeigt die Prioritätswirkung') },
          h('input', { type: 'checkbox', checked: L.probe, change: ['field', 'lt', 'probe', 'checked'], fk: 'lt:probe' }), ' ' + t('Priorität prüfen')),
        h('button', { class: 'primary', click: ['loadTest'], fk: 'lt:go', disabled: L.running }, L.running ? t('… läuft') : t('Lasttest starten'))),
      h('pre', { class: L.out ? '' : 'muted', 'aria-live': 'polite' }, L.out || t('Durchsatz, Latenz (Median / p95 / max), Wartezeit normal vs. interactive, Modellzeit, Verteilung auf Knoten.')))),
  ];
}

// ---- clients: a table to compare them, the client view to edit one (ADR-0178) ----
const NEW_TOKENS = {};   // client -> secret shown once (only in this page's memory)
const isClientPath = p => p.startsWith('router.client_auth.clients.');
const clientPrefix = name => `router.client_auth.clients.${name}.`;
const clientItems = name => ((CFG.settings || {}).items || []).filter(it => it.group === 'Clients' && it.entity === name);
const clientPending = name => Object.keys(SET_CHANGES).some(p => p.startsWith(clientPrefix(name)));
const sourceBadge = c => badge('', c.source === 'intern' ? t('intern') : c.source === 'ui' ? t('aus der UI') : 'config.yaml');
function clientIdent(c) {
  if (c.source === 'intern') return t('Start-Zufall im Speicher');
  const parts = [c.has_token ? t('Secret (sha256 {p}…{r})', { p: c.token_prefix, r: c.token_rotated ? ', ' + t('rotiert') + ' ' + tsText(c.token_rotated) : '' }) : null,
                 (c.ip || []).length ? 'IP ' + c.ip.join(', ') : null].filter(Boolean);
  return parts.length ? parts.join(' · ') : h('span', { class: 'warn' }, t('kein Secret'));
}
const grantLine = g => t('Befristete Freigabe bis {u} ({r}): {m}', { u: when(g.until), r: g.reason || '', m: (g.models || []).join(', ') });   // ADR-0173
// The value the router uses now for one per-client setting: what config.yaml or the UI set, else the schema default.
// An empty nullable value means something different per setting (unlimited, 4, the global default), so it stays null
// here and the table shows "Standard" with the router's own help text. Pending edits show only in the client view.
function clientValue(items, name, key) {
  const it = items.find(x => x.path === clientPrefix(name) + key);
  if (!it) return null;
  const v = it.set ? it.value : null;
  return v ?? (it.nullable ? null : it.default ?? null);
}
const stdCell = (items, name, ...keys) => h('span', { class: 'muted', title: items.filter(it => keys.some(k => it.path === clientPrefix(name) + k))
  .map(it => `${it.label}: ${it.help || ''}`).join('\n') || null }, t('Standard'));
const CLIENT_COLS = () => ['Client', t('Identität'), t('Rollen'), t('Datenklasse'), 'Cloud', t('Grenzen'), t('Anfragen'), t('zuletzt gesehen')];
// one cell: its column name travels along as data-label, so at phone width each row becomes label: value lines
const td = (label, ...kids) => h('td', { 'data-label': label }, h('div', null, ...kids));
function clientRow(name, c, s, items) {
  const internal = c.source === 'intern', [L1, L2, L3, L4, L5, L6, L7, L8] = CLIENT_COLS(), val = key => clientValue(items, name, key);
  const none = () => h('span', { class: 'muted' }, '–');   // a fresh node per cell: one node can stand in one place only
  const roles = val('roles'), models = grantText(val('models')), dataClass = val('data_class'), budget = val('cloud_budget_month');
  const limits = [val('requests_per_minute') != null ? t('{n}/min', { n: val('requests_per_minute') }) : null,
                  val('max_concurrent') != null ? t('{n} gleichzeitig', { n: val('max_concurrent') }) : null,
                  val('max_body_mib') != null ? t('max. {n} MiB', { n: val('max_body_mib') }) : null,
                  val('max_priority') != null ? t('Priorität bis {p}', { p: val('max_priority') }) : null].filter(Boolean);
  return h('tr', { sec: 'c:' + name },
    td(L1, h('span', { class: 'nowrap' }, internal ? '🐦 ' : '👥 ', link(['client', name], name),
      clientPending(name) ? h('span', { class: 'warn', title: t('ungespeicherte Änderungen') }, ' ●') : null), ' ', sourceBadge(c),
      c.note ? h('div', { class: 'muted' }, c.note) : null),
    td(L2, clientIdent(c)),
    td(L3, internal ? none() : roles ? roles.join(', ') : stdCell(items, name, 'roles'),
      !internal && models ? h('div', { class: 'muted' }, t('Modelle: {m}', { m: models })) : null,
      s.temporary_grant ? h('div', null, badge('warn', '⏳ ' + t('befristet'), grantLine(s.temporary_grant))) : null),
    td(L4, internal ? none() : dataClass ?? stdCell(items, name, 'data_class')),
    td(L5, internal ? none() : t(val('cloud') ? 'an' : 'aus'),
      !internal && budget > 0 ? h('div', { class: 'muted' }, t('Budget {b}', { b: fmtCost(budget) })) : null),
    td(L6, internal ? none() : limits.length ? limits.join(' · ') : stdCell(items, name, 'requests_per_minute', 'max_concurrent', 'max_body_mib', 'max_priority')),
    td(L7, String(s.total ?? 0),
      s.forbidden ? h('div', { class: 'warn' }, t('{n} verboten', { n: s.forbidden })) : null,
      s.rate_limited ? h('div', { class: 'warn' }, t('{n} gedrosselt', { n: s.rate_limited })) : null),
    td(L8, s.last_seen_s != null ? ago(s.last_seen_s) : h('span', { class: 'muted' }, t('noch nie gesehen')), s.via ? h('div', { class: 'muted' }, 'via ' + s.via) : null));
}
function viewClients() {
  if (!CFG) return [viewHead('Clients'), sec('l', null, null, errLine('config') || empty(t('Lädt …')))];
  const cls = CFG.clients || {}, stats = (D.state.client_auth || {}).clients || {};
  const N = FORMS.nc;
  return [
    viewHead('Clients', { intro: t('Wer den API-Port rufen darf. Identität über Secret (Bearer) und/oder Quell-IP; Rollen, Datenklasse und Cloud-Freigabe je Client. Ein neues Secret zeigt der Router genau einmal im Klartext, gespeichert wird nur der Hash.') }),
    sec('new', t('Neuer Client'), null, card(null, h('div', { class: 'formgrid' },
      h('input', { type: 'text', placeholder: t('neuer Client, z. B. pi-voice (a-z, 0-9, -, _)'), value: N.name, input: ['field', 'nc', 'name', 'text'], fk: 'nc:name', 'aria-label': t('Name') }),
      h('input', { type: 'text', placeholder: t('Quell-IP(s), optional, Komma-getrennt'), value: N.ip, input: ['field', 'nc', 'ip', 'text'], fk: 'nc:ip', 'aria-label': t('Quell-IP(s)') }),
      h('input', { type: 'text', placeholder: t('Notiz, optional'), value: N.note, input: ['field', 'nc', 'note', 'text'], fk: 'nc:note', 'aria-label': t('Notiz') }),
      h('button', { class: 'primary', click: ['addClient'], fk: 'nc:add' }, t('+ Client anlegen & Secret erzeugen'))))),
    sec('list', null, Object.keys(cls).length ? h('span', { class: 'muted small' }, t('Ändern: Client anklicken')) : null,
      Object.keys(cls).length ? card(null, h('div', { class: 'scroll-x' }, h('table', { class: 'ctable' },
        h('thead', null, h('tr', null, CLIENT_COLS().map(c => h('th', { scope: 'col' }, c)))),
        h('tbody', null, Object.entries(cls).map(([name, c]) => clientRow(name, c, stats[name] || {}, clientItems(name)))))))
        : empty(t('keine Clients konfiguriert (client_auth.clients)'))),
  ];
}
function viewClient(name) {
  const head = (badges) => viewHead(name, { crumbs: link(['clients'], 'Clients'), badges });
  if (!CFG) return [head(null), sec('l', null, null, errLine('config') || empty(t('Lädt …')))];
  const cls = CFG.clients || {};
  if (!Object.hasOwn(cls, name)) return [head(null), sec('nf', null, null, empty(t('Den Client {n} gibt es nicht (mehr).', { n: name })), link(['clients'], t('Alle Clients →')))];
  const c = cls[name], s = ((D.state.client_auth || {}).clients || {})[name] || {}, internal = c.source === 'intern';
  return [
    head([sourceBadge(c), s.temporary_grant ? badge('warn', '⏳ ' + t('befristet')) : null]),
    NEW_TOKENS[name] ? sec('tok', null, null, h('div', { class: 'tok', role: 'alert' }, h('b', { class: 'warn' }, t('Neues Secret – nur jetzt sichtbar:')), ' ', h('code', null, NEW_TOKENS[name]), ' ',
      h('button', { class: 'small', click: ['copyToken', name], fk: 'copy:' + name }, t('kopieren')),
      h('div', { class: 'muted' }, t('In den Client eintragen (HA: API-Key im Ollama-Eintrag, Node-RED: apiKey der llm-config, sonst Authorization: Bearer …) und im Secret-Store ablegen. Der Router kennt nur den Hash; das alte Secret ist ab sofort ungültig.')))) : null,
    sec('state', t('Betrieb'), link(['decisions', { q: name }], t('Entscheidungen zu diesem Client →')), card(null,
      kv([
        [t('Identität'), clientIdent(c)],
        c.note ? [t('Notiz'), c.note] : null,
        [t('Anfragen'), [t('{n} Anfragen', { n: s.total ?? 0 }),
          s.forbidden ? h('span', { class: 'warn' }, ' · ' + t('{n} verboten', { n: s.forbidden })) : null,
          s.rate_limited ? h('span', { class: 'warn' }, ' · ' + t('{n} gedrosselt', { n: s.rate_limited })) : null]],
        [t('zuletzt gesehen'), [s.last_seen_s != null ? ago(s.last_seen_s) : t('noch nie gesehen'), s.via ? ' · via ' + s.via : '']],
        s.temporary_grant ? [t('befristet'), grantLine(s.temporary_grant)] : null,
      ]),
      internal ? null : h('div', { class: 'row mt-10' },
        h('button', { click: ['rotateToken', name], fk: 'rot:' + name, title: t('neues zufälliges Secret; das alte gilt sofort nicht mehr') }, t(c.has_token ? '🔑 Secret erneuern' : '🔑 Secret erzeugen')),
        c.source === 'ui' ? h('button', { class: 'danger', click: ['delClient', name], fk: 'del:' + name }, t('Client löschen')) : null))),
    internal ? sec('int', null, null, empty(t('Interner Client des Routers: keine Einstellungen.')))
      : sec('settings', t('Einstellungen'), null, card(null, clientItems(name).map(settingRow))),
  ];
}

// ---- models ----
// The model list is a table that only shows (ADR-0186): memory need, source, speed, capabilities, nodes and roles. The
// prices and context of a cloud model, measuring and the benchmark live in the model's view (#model/<name>).
const MODEL_COLS = () => [t('Modell'), t('Gewichte'), t('Kontext-Kosten'), 'VRAM @8k / @32k / @64k', t('Quelle'), t('Tempo (warm)'), 'Capabilities', t('Knoten'), t('Rollen')];
const MODEL_TIPS = () => [null, t('Speicher des Modells ohne Kontext'), t('Zuwachs pro 1000 Token Kontext (KV-Cache)'),
  t('Gewichte + Kontext + Reserve; bei Cloud: Preis in / out'), null,
  t('Benchmark: gen tok/s · prompt tok/s · TTFT | passiv: EWMA der letzten Anfragen · Fehlerrate'), null, null, null];
const modelNodes = m => Object.entries((D.state && D.state.nodes) || {}).filter(([, n]) => (n.models || []).includes(m)).map(([k]) => k).sort((a, b) => a.localeCompare(b));
const modelRoles = m => Object.entries((CFG && CFG.roles) || {}).map(([r, x]) => [r, x.tiers.map((tr, i) => tr.model === m ? i + 1 : 0).filter(Boolean)]).filter(([, ns]) => ns.length);
function modelInfo(m) {   // what the list and the view both show about a model, computed once per render
  const st = D.state, ovh = st.fit_overhead_gib ?? 0.8;
  const c = (st.catalog_effective || {})[m] || CFG.models[m] || {};
  const caps = ((st.capabilities_effective || {})[m] || (st.capabilities || {})[m] || []).filter(x => x !== 'completion');
  const perf = Object.values(st.perf || {}).filter(p => p.model === m).sort((a, b) => a.node.localeCompare(b.node));
  const known = c.weights_gib != null;
  const need = k => known ? (c.weights_gib + (c.kv_gib_per_1k || 0) * k + ovh).toFixed(1) : '?';
  return { c, caps, perf, known, need, ovh, cloud: isCloud(m) };
}
function modelSource(c, known) {
  return !known ? h('span', { class: 'warn' }, t('unbekannt → Dateigröße +20 %'))
    : (c.source || '').startsWith('measured') ? [h('span', { class: 'ok' }, t('gemessen')), h('span', { class: 'muted' }, ' ' + (c.measured_at || '') + (c.measured_on ? ' ' + t('auf {n}', { n: c.measured_on }) : '')), c.partial_offload ? h('span', { class: 'bad' }, ' ⚠ partial offload') : null]
    : (c.source || '').startsWith('Alias') ? h('span', { class: 'muted' }, c.source) : h('span', { class: 'warn' }, t('geschätzt'));
}
const kvCost = c => (c.kv_gib_per_1k || 0) * 1000 < 10 ? '≈ 0' : (c.kv_gib_per_1k * 1024).toFixed(0) + ' MiB';
function perfLine(p, withNode) {   // one node's speed: benchmark, else EWMA; the passive average and error share below
  const b = p.bench, a = p.passive, e = p.ewma, o = p.outcomes || {};
  const n = (o.recent || []).length, err = n ? Math.round(100 * (o.recent || []).filter(x => x !== 'ok').length / n) : 0;
  return h('div', { title: p.node + (b ? ', Benchmark ' + b.at + ' @' + b.num_ctx : '') }, withNode ? h('span', { class: 'muted' }, p.node + ': ') : null,
    b ? [h('b', null, String(b.gen_tps)), ` tok/s · ${b.prompt_tps ?? '–'} prompt · ${b.ttft_ms} ms`] : e ? [h('b', null, String(e.gen_tps)), ' tok/s ', h('span', { class: 'muted' }, '(EWMA)')] : h('span', { class: 'muted' }, t('kein Benchmark')),
    a ? h('div', { class: 'muted' }, `∅ ${a.n}: ${a.gen_tps} tok/s · ${a.prompt_tps || '–'} prompt · ${a.ttft_ms} ms`, n ? h('span', { class: err ? 'warn' : '' }, ` · ${err} % ` + t('Fehler')) : null) : null);
}
const capBadges = caps => caps.length ? caps.map(x => badge('cap', x)) : h('span', { class: 'muted' }, '?');
const nodeLinks = ns => ns.length ? ns.map((n, i) => [i ? ', ' : '', link(['node', n], n)]) : h('span', { class: 'muted' }, '–');
const roleLinks = rs => rs.length ? rs.map(([r, ns], k) => [k ? ', ' : '', link(['role', r], r), h('span', { class: 'muted' }, ' ' + t('Stufe {n}', { n: ns.join('/') }))]) : h('span', { class: 'muted' }, '–');
function modelRow(m) {
  const [L1, L2, L3, L4, L5, L6, L7, L8, L9] = MODEL_COLS(), x = modelInfo(m), c = x.c;
  const pending = Object.hasOwn(MODEL_CHANGES, m) ? h('span', { class: 'warn', title: t('ungespeicherte Änderungen') }, ' ●') : null;
  const none = () => h('span', { class: 'muted' }, '–');
  const busy = (D.state.measuring || {})[m] || (D.state.benching || {})[m];
  const name = td(L1, h('span', { class: 'nowrap' }, x.cloud ? h('span', { class: 'cloudc' }, '☁ ') : null, link(['model', m], m), pending),
    x.cloud && c.provider_model ? h('div', { class: 'muted' }, c.provider_model) : null,
    busy ? h('div', { class: 'warn' }, tv(busy.step)) : null);
  if (x.cloud) {
    const pr = c.price_per_m || c.price_chf_per_m || {};   // price_chf_per_m: the old name (ADR-0105)
    return h('tr', { sec: 'm:' + m }, name, td(L2, none()), td(L3, none()),
      td(L4, h('span', { class: 'cloudc' }, t('{i} / {o} je 1 Mio. Tokens', { i: pr.input ?? '–', o: pr.output ?? '–' })), c.context_tokens ? h('div', { class: 'muted' }, t('Kontext') + ' ' + c.context_tokens) : null),
      td(L5, h('span', { class: 'muted' }, t('Katalog'))), td(L6, x.perf.length ? x.perf.map(p => perfLine(p, x.perf.length > 1)) : none()),
      td(L7, capBadges(x.caps)), td(L8, h('span', { class: 'cloudc' }, 'cloud:' + c.cloud)), td(L9, roleLinks(modelRoles(m))));
  }
  return h('tr', { sec: 'm:' + m }, name, td(L2, x.known ? c.weights_gib + ' GiB' : '–'),
    td(L3, x.known ? kvCost(c) + ' / 1k ' + t('Token') : '–'), td(L4, `${x.need(8)} / ${x.need(32)} / ${x.need(64)} GiB`),
    td(L5, modelSource(c, x.known)), td(L6, x.perf.length ? x.perf.map(p => perfLine(p, x.perf.length > 1)) : none()),
    td(L7, capBadges(x.caps)), td(L8, nodeLinks(modelNodes(m))), td(L9, roleLinks(modelRoles(m))));
}
function viewModels() {
  if (!CFG) return [viewHead(t('Modelle')), sec('l', null, null, errLine('config') || empty(t('Lädt …')))];
  const st = D.state, ovh = st.fit_overhead_gib ?? 0.8, M = FORMS.nm;
  if (!M.prov && (CFG.cloud_providers || []).length) M.prov = CFG.cloud_providers[0];
  return [
    viewHead(t('Modelle'), { intro: t('VRAM-Bedarf = Gewichte + Kontext-Kosten × Kontextgröße + {o} GiB Reserve; gemessen wird bei 8k und 32k Kontext auf einem freien Knoten. Cloud-Modelle (☁) brauchen kein VRAM; ihre Preise (je 1 Mio. Tokens) speisen Budget und Usage.', { o: ovh }) }),
    sec('table', null, h('span', { class: 'muted small' }, t('Messen, Benchmark und Preise: Modell anklicken')), card(null, h('div', { class: 'scroll-x' }, h('table', { class: 'ctable' },
      h('thead', { sec: 'h' }, h('tr', null, MODEL_COLS().map((x, i) => h('th', { scope: 'col', title: MODEL_TIPS()[i] }, x)))),
      h('tbody', { sec: 'b' }, allModels().map(modelRow)))))),
    sec('new', t('Neues Cloud-Modell'), null, card(null, h('div', { class: 'formgrid', title: t('Cloud-Modell in den Katalog aufnehmen: Name im Router (z. B. openai:gpt-5.4), Anbieter, Name beim Anbieter (leer = Teil nach dem Doppelpunkt), Preise je 1 Mio. Tokens, Kontext') },
      h('input', { type: 'text', placeholder: t('☁ neues Cloud-Modell, z. B. openai:gpt-5.4'), value: M.name, input: ['field', 'nm', 'name', 'text'], fk: 'nm:name', 'aria-label': t('Name im Router'), class: 'wide2' }),
      h('select', { change: ['field', 'nm', 'prov', 'text'], fk: 'nm:prov', 'aria-label': t('Anbieter') }, (CFG.cloud_providers || []).map(p => h('option', { value: p, selected: p === M.prov }, p))),
      h('input', { type: 'text', placeholder: t('Name beim Anbieter (optional)'), value: M.pm, input: ['field', 'nm', 'pm', 'text'], fk: 'nm:pm', 'aria-label': t('Name beim Anbieter') }),
      h('input', { type: 'number', placeholder: 'in /1M', step: 0.01, min: 0, value: M.in, input: ['field', 'nm', 'in', 'text'], fk: 'nm:in', 'aria-label': t('{ph} je 1 Mio. Tokens', { ph: 'in' }) }),
      h('input', { type: 'number', placeholder: 'out /1M', step: 0.01, min: 0, value: M.out, input: ['field', 'nm', 'out', 'text'], fk: 'nm:out', 'aria-label': t('{ph} je 1 Mio. Tokens', { ph: 'out' }) }),
      h('input', { type: 'number', placeholder: t('Kontext'), step: 1000, min: 1000, value: M.ctx, input: ['field', 'nm', 'ctx', 'text'], fk: 'nm:ctx', 'aria-label': t('Kontext') }),
      h('label', { class: 'muted', title: 'think: false -> reasoning_effort minimal' }, h('input', { type: 'checkbox', checked: M.reason, change: ['field', 'nm', 'reason', 'checked'], fk: 'nm:reason' }), ' reasoning'),
      h('button', { click: ['addCloudModel'], fk: 'nm:add' }, t('+ aufnehmen'))))),
  ];
}
function viewModel(m) {
  const head = badges => viewHead(m, { crumbs: link(['models'], t('Modelle')), badges });
  if (!CFG) return [head(null), sec('l', null, null, errLine('config') || empty(t('Lädt …')))];
  if (!allModels().includes(m)) return [head(null), sec('nf', null, null, empty(t('Das Modell {m} kennt der Router nicht (mehr).', { m })), link(['models'], t('Alle Modelle →')))];
  const st = D.state, x = modelInfo(m), c = x.c;
  const measuring = st.measuring || {}, benching = st.benching || {}, busyAny = Object.keys(measuring).length || Object.keys(benching).length;
  const where = sec('where', t('Wo es läuft'), link(['decisions', { q: m }], t('Entscheidungen zu diesem Modell →')), card(null, kv([
    x.cloud ? [t('Anbieter'), h('span', { class: 'cloudc' }, 'cloud:' + c.cloud + (c.provider_model ? ' · ' + c.provider_model : ''))]
      : [t('Knoten'), nodeLinks(modelNodes(m))],
    x.cloud ? null : [t('Geladen'), nodeLinks(modelNodes(m).filter(n => Object.hasOwn(st.nodes[n].loaded || {}, m)))],
    [t('Rollen'), roleLinks(modelRoles(m))],
    ['Capabilities', capBadges(x.caps)],
    [t('Tempo (warm)'), x.perf.length ? x.perf.map(p => perfLine(p, true)) : h('span', { class: 'muted' }, t('kein Benchmark'))],
  ])));
  if (x.cloud) {
    const pr = c.price_per_m || c.price_chf_per_m || {}, uiModel = (CFG.ui_models || []).includes(m), pend = MODEL_CHANGES[m] || {};
    const prices = pend.price_per_m || pr;
    const ed = (k, v, ph) => h('input', { class: 'inl', type: 'number', step: 0.01, min: 0, value: v ?? '', placeholder: ph, title: t('{ph} je 1 Mio. Tokens', { ph }), change: ['modelField', m, k], fk: `mf:${m}:${k}`, 'aria-label': t('{ph} je 1 Mio. Tokens', { ph }) });
    return [head([badge('cloud', '☁ Cloud'), uiModel ? badge('', t('aus der UI')) : null]), where,
      sec('price', t('Preise und Kontext'), null, card(null, kv([
        [t('Preis je 1 Mio. Tokens'), h('span', { class: 'cloudc' }, ed('input', prices.input, 'in'), ' / ', ed('output', prices.output, 'out'))],
        [t('Kontext'), h('input', { class: 'inl', type: 'number', step: 1000, min: 1000, value: (pend.context_tokens ?? c.context_tokens) ?? '', change: ['modelField', m, 'context_tokens'], fk: `mf:${m}:ctx`, 'aria-label': t('Kontext') })],
      ]), h('p', { class: 'muted small' }, t('Wirksam erst mit „Speichern & live schalten“.')),
      uiModel ? h('div', { class: 'row mt-10' }, h('button', { class: 'danger', click: ['delCloudModel', m], fk: 'dm:' + m }, t('aus dem Katalog entfernen (nur Einträge aus der UI)'))) : null))];
  }
  const mst = measuring[m], bst = benching[m];
  return [head(null), where,
    sec('need', t('VRAM-Bedarf'), null, card(null, kv([
      [t('Gewichte'), x.known ? c.weights_gib + ' GiB' : '–'],
      [t('Kontext-Kosten'), x.known ? kvCost(c) + ' / 1k ' + t('Token') : '–'],
      ['VRAM @8k / @32k / @64k', `${x.need(8)} / ${x.need(32)} / ${x.need(64)} GiB`],
      [t('Quelle'), modelSource(c, x.known)],
    ]), mst ? h('p', { class: 'warn' }, tv(mst.step), mst.error ? ': ' + mst.error : '')
      : bst ? h('p', { class: 'warn' }, 'Benchmark: ', tv(bst.step), bst.error ? ': ' + bst.error : '') : null,
    h('div', { class: 'row mt-10' },
      h('button', { click: ['measure', m], fk: 'me:' + m, disabled: !!busyAny, title: t('lädt das Modell bei 8k und 32k Kontext auf einem freien Knoten (~1 Min.)') }, t((c.source || '').startsWith('measured') ? 'neu messen' : 'Messen')),
      h('button', { click: ['bench', m], fk: 'be:' + m, disabled: !!busyAny, title: t('standardisierter Warm-Benchmark (~30 s)') }, 'Benchmark'))))];
}

// ---- cloud ----
function viewCloud() {
  const st = D.state, cc = st.cloud_config || {}, entries = Object.entries(st.cloud || {});
  const clients = Object.entries((st.client_auth || {}).clients || {}).filter(([, c]) => c.cloud_spend_month || c.cloud_budget_month);
  return [
    viewHead('Cloud', { intro: t('Modelle im Katalog (☁), Stufe nur in Rollen, die es erlauben; Datenklasse, Credential-Scan und Budget begrenzen.') }),
    sec('config', null, null, card(null, kv([
      [t('Cloud global'), cc.enabled === false ? h('span', { class: 'warn' }, t('aus')) : t('an')],
      [t('Datenklasse Standard'), cc.default_data_class || '–'], [t('Datenklasse max. für Cloud'), cc.max_cloud_data_class || '–'],
      [t('Credential-Scan'), cc.credential_scan || '–'],
    ]))),
    sec('providers', t('Anbieter'), null, entries.length ? card(null, h('div', { class: 'scroll-x' }, h('table', null,
      h('thead', null, h('tr', null, [t('Anbieter'), t('Status'), t('Modelle'), t('Ausgaben Monat / Budget'), 'Breaker', t('Region · Datenklasse max.')].map(x => h('th', null, x)))),
      h('tbody', null, entries.map(([name, c]) => {
        const pct = c.budget_percent ?? 0, cls = pct >= 100 ? 'bad' : pct >= (c.warn_at_percent ?? 80) ? 'warn' : '';
        return h('tr', null,
          h('td', null, h('b', null, '☁ ' + name), h('div', { class: 'muted' }, c.kind + ' · ' + c.base_url)),
          h('td', null, !c.enabled ? h('span', { class: 'muted' }, t('deaktiviert')) : !c.key ? h('span', { class: 'bad' }, t('kein Schlüssel')) : h('span', { class: 'ok' }, t('aktiv')),
            cc.enabled === false ? h('div', { class: 'muted' }, t('Cloud global aus')) : null),
          h('td', null, (c.models || []).length ? c.models.map(m => h('a', { route: ['model', m], class: 'badge cloud' }, m)) : h('span', { class: 'muted' }, '–')),
          h('td', null, h('b', { class: cls }, fmtCost(c.spend_month_chf)), h('span', { class: 'muted' }, ' / ' + (c.budget_month_chf ? fmtCost(c.budget_month_chf) : t('kein Budget')) + (c.budget_percent != null ? ` (${c.budget_percent} %)` : '')),
            c.budget_month_chf ? h('div', { class: ['bar', cls] }, h('i', { pct })) : null),
          h('td', null, c.breaker === 'closed' ? h('span', { class: 'ok' }, 'closed') : badge(c.breaker === 'open' ? 'bad' : 'warn', c.breaker), c.inflight ? ` · ${c.inflight} ` + t('aktiv') : ''),
          h('td', { class: 'muted' }, (c.region || '–') + ' · ' + (c.ceiling || c.max_data_class || cc.max_cloud_data_class || '–'),
            c.trust === 'institutional' ? h('span', { title: t('institutionell (ADR-0099): eigene Datenklassen-Grenze statt der globalen') }, ' · ' + t('institutionell')) : null));
      }))))) : empty(t('keine Cloud-Anbieter konfiguriert (router.cloud)'))),
    clients.length ? sec('clients', t('Je Client im Monat'), null, card(null, h('ul', { class: 'plain lines' }, clients.map(([n, c]) =>
      h('li', null, link(['client', n], n), h('span', null, fmtCost(c.cloud_spend_month)), h('span', { class: 'muted' }, c.cloud_budget_month ? ' / ' + fmtCost(c.cloud_budget_month) : ''))))) ) : null,
  ];
}

// ---- traffic: live tiles and charts ----
function viewTraffic() {
  const st = D.state, nodes = nodeNames(), rpm = last(LIVE.rpm), tps = last(LIVE.tps);
  const legend = (vals) => h('div', { class: 'legend' }, nodes.length ? nodes.map((n, i) => h('span', null, h('span', { class: palClass(i), 'aria-hidden': 'true' }, '● '), n + ' ', h('b', null, vals(st.nodes[n])))) : '–');
  const tile = (key, title, value, cid, label) => h('div', { class: 'card kpi', sec: 'lt:' + key }, h('h3', null, title), value, h('canvas', { class: 'spark', id: cid, role: 'img', 'aria-label': label || title }));
  const chart = (key, title, note, cid, extra) => h('div', { class: ['card', extra], sec: 'ch:' + key }, h('h3', null, title, note ? h('span', { class: 'muted fw-normal' }, ' – ' + note) : null), h('canvas', { class: 'chart', id: cid, role: 'img', 'aria-label': title }));
  return [
    viewHead(t('Verkehr'), { intro: t('Aus /metrics alle 3 s; die Verläufe der letzten 10 Minuten entstehen im Browser, „gesamt“ = seit Beginn der Aufzeichnung (überlebt Neustarts), Tage aus usage.json.') }),
    errLine('metrics') ? sec('err', null, null, errLine('metrics')) : null,
    sec('live', null, null, h('div', { class: 'grid kpis' },
      tile('rpm', t('Anfragen / min'), h('div', { class: 'big' }, rpm == null ? '–' : fmtN(rpm)), 'sp-rpm'),
      tile('tps', t('Antwort-Tokens / s'), h('div', { class: 'big' }, tps == null ? '–' : fmtN(tps)), 'sp-tps'),
      tile('err', t('Fehleranteil'), h('div', { class: 'big' }, pctText(last(LIVE.err))), 'sp-err'),
      tile('gpu', t('GPU-Auslastung %'), legend(n => n.gpu_known ? n.gpu_util + ' %' : '–'), 'sp-gpu'),
      tile('vram', t('VRAM frei GiB'), legend(n => n.gpu_known ? (n.vram_free_gib ?? 0).toFixed(1) : '–'), 'sp-vram'),
      tile('inflight', t('Laufend · wartend'), h('div', { class: 'big' }, String(last(LIVE.inflight) ?? 0), h('span', { class: 'unit' }, t('laufend')), ' · ',
        h('span', { class: last(LIVE.waiting) ? 'warn' : '' }, String(last(LIVE.waiting) ?? 0)), h('span', { class: 'unit' }, t('wartend'))), 'sp-inflight'))),
    sec('charts', null, null, h('div', { class: 'grid wide' },
      chart('days', t('Anfragen je Tag'), t('30 Tage, Fehler rot, Linie = Tokens (k)'), 'ch-days'),
      chart('dur', t('Antwortzeiten gesamt'), t('Sekunden je Anfrage'), 'ch-dur'),
      chart('node', t('Anfragen gesamt nach Knoten'), null, 'ch-node'),
      chart('role', t('… nach Rolle'), null, 'ch-role'),
      chart('client', t('… nach Client'), null, 'ch-client'),
      chart('tps', t('Tempo je Modell'), t('EWMA tok/s, Modell @ Knoten'), 'ch-tps'),
      h('div', { class: 'card', sec: 'ch:models' }, h('h3', null, t('Effektiv genutzte Modelle'), h('span', { class: 'muted fw-normal' }, ' – ' + t('Anfragen/min je konkretem Modell, letzte 10 Minuten, gestapelt; Legende = Anteil im 30-s-Fenster'))),
        modelsLegend(), h('canvas', { class: 'chart', id: 'ch-models', role: 'img', 'aria-label': t('Effektiv genutzte Modelle'), hidden: !activeModels().length })),
      chart('share', t('Anfragen gesamt nach Modell'), null, 'ch-model-share'),
      chart('tokens', t('Antwort-Tokens gesamt nach Modell'), null, 'ch-model-tokens'))),
  ];
}
function activeModels() {
  return Object.entries(LIVE.models).filter(([, a]) => a.some(v => v > 0))
    .sort((a, b) => (last(b[1]) || 0) - (last(a[1]) || 0) || b[1].reduce((x, y) => x + y, 0) - a[1].reduce((x, y) => x + y, 0));
}
function modelsLegend() {
  const active = activeModels(), totalNow = active.reduce((a, [, v]) => a + (last(v) || 0), 0);
  return h('div', { class: 'legend' }, active.length ? active.map(([m, v], i) => h('span', null, h('span', { class: palClass(i), 'aria-hidden': 'true' }, '● '), m + ' ',
    h('b', null, totalNow ? Math.round(100 * (last(v) || 0) / totalNow) + ' %' : '–'), h('span', { class: 'muted' }, ` ${fmtN(last(v) || 0)}/min`)))
    : h('span', { class: 'muted' }, t('noch keine Anfragen im 30-s-Fenster')));
}

// ---- decisions ----
function viewDecisions() {
  const all = D.state.decisions || [];
  const q = DEC.q.trim().toLowerCase();
  const shown = all.slice().reverse().filter(d => !(DEC.events && d.event === 'route')).filter(d => !q || JSON.stringify(d).toLowerCase().includes(q));
  return [
    viewHead(t('Entscheidungen'), { intro: t('☁ Cloud · 🐤 Canary · 👥 Client · Grund: warm-first / rank / affinity / canary / cloud. Der Filter steht in der Adresse, ein Link öffnet die Liste so gefiltert.') }),
    sec('ctl', null, null, h('div', { class: 'row' },
      h('label', null, t('Umfang') + ' ', h('select', { change: ['setDecN'], fk: 'dec:n' }, [50, 200, 500, 1000, 2000].map(n => h('option', { value: n, selected: n === DEC.n }, String(n))))),
      h('label', null, h('input', { type: 'checkbox', checked: DEC.events, change: ['decEvents'], fk: 'dec:ev' }), ' ' + t('nur Ereignisse (ohne Routen)')),
      h('label', null, t('Filter') + ' ', h('input', { type: 'search', class: 'w-200', placeholder: t('z. B. gpu_guard, busy, Knotenname'), value: DEC.q, input: ['decFilter'], fk: 'dec:q' })),
      h('span', { class: 'muted small' }, t('{a} von {b} Einträgen', { a: shown.length, b: all.length }) + (all.length ? ' · ' + t('seit') + ' ' + tsText(all[0].ts) : '')))),
    sec('list', null, null, card(null, shown.length ? h('div', { class: 'decisions' }, shown.map(decisionLine)) : empty(t('noch keine')))),
  ];
}
function decisionLine(d) {
  const today = new Date().toISOString().slice(0, 10);
  const ts = (d.ts || '').startsWith(today) ? d.ts.slice(11) : (d.ts || '').slice(5, 10) + ' ' + (d.ts || '').slice(11);
  const b = x => h('b', null, x), m = x => h('span', { class: 'muted' }, x);
  const nodeL = n => n && !String(n).startsWith('cloud:') && D.state.nodes[n] ? link(['node', n], n) : String(n ?? '–');
  const roleL = r => r ? link(['role', String(r).replace(/:latest$/, '')], r) : '–';
  const row = (cls, ...kids) => h('div', { class: cls || null }, ts + ' ', ...kids);
  const st = d.state, upCls = st === 'failed' || st === 'stalled' ? 'bad' : st === 'done' ? 'ok' : 'warn';
  switch (d.event) {
    case 'route': return row('', b(roleL(d.role)), ' → ', d.cloud || String(d.node).startsWith('cloud:') ? h('span', { class: 'cloudc' }, '☁ ') : null, nodeL(d.node), ` · ${d.model} · tier ${d.tier} · ctx ${d.ctx ?? 'default'} · `,
      d.warm ? h('span', { class: 'ok' }, 'warm') : t('kalt'), d.canary ? ' · 🐤' : '', d.reason ? [' · ', m(tv(d.reason))] : null,
      d.skipped ? [' · ', h('span', { class: 'warn' }, t('{n} übersprungen', { n: d.skipped }))] : null, d.client ? [' · 👥 ', link(['client', d.client], d.client)] : null, d.via && d.via !== 'ollama' ? ' · ' + d.via : '');
    // gpu_busy (a game, foreign VRAM) is intended and passes by itself -> amber instead of red; reason since router 0.3.4
    case 'no_node': return row(d.code === 'gpu_busy' ? 'warn' : 'bad', b(roleL(d.role)), ' → ' + t('kein Knoten verfügbar'), d.code ? [' · ', b(d.code)] : null, d.detail ? [' · ', m(d.detail)] : null);
    case 'unsatisfiable': return row('bad', b(roleL(d.role)), ' → ' + t('keine Stufe kann') + ': ' + (d.reasons || ''));
    case 'breaker': return row(d.state === 'closed' ? 'ok' : 'bad', 'Breaker ', nodeL(d.node), ` → ${d.state} ${d.reason || ''}`);
    case 'agent_update': return row(upCls, t('Agent-Update') + ' ', nodeL(d.node), ` → ${d.state} ${d.version || ''} ${d.reason || ''}`);
    case 'ollama_update': return row(upCls, t('Ollama-Update') + ' ', nodeL(d.node), ` → ${d.state} ${d.version || ''} ${d.reason || ''}`);
    case 'gpu_guard': return row(d.problem ? 'bad' : d.state === 'normal' ? 'ok' : 'warn', t('GPU-Schutz') + ' ', nodeL(d.node), ` → ${tv(d.state)}${d.limit_w ? ` (${d.limit_w} W)` : ''} ${tv(d.reason)}`);
    case 'queued': return row('warn', tn('Warteschlange: {r} ({p}) wartet auf {n} ({i} aktiv)', { r: b(roleL(d.role)), p: d.priority ?? '', n: nodeL(d.node), i: d.inflight ?? '' }));
    case 'wait_load': return row('warn', tn('{r} wartet, bis {n} {m} geladen hat', { r: b(roleL(d.role)), n: nodeL(d.node), m: d.model ?? '' }));
    case 'admission_timeout': return row('bad', tn('Deadline: {r} ({p}) nach {ms} ms abgewiesen', { r: b(roleL(d.role)), p: d.priority ?? '', ms: d.waited_ms ?? '' }));
    case 'shadow': return row('muted', tn('🌒 Shadow {r} → {m} auf {n}: {s}', { r: b(roleL(d.role)), m: d.model ?? '', n: d.node ? nodeL(d.node) : '–', s: tv(d.status) }), d.ms ? ` · ${d.ms} ms` : '');
    case 'prewarm': return row('muted', tn('prewarm {m} auf {n} ({r})', { m: d.model ?? '', n: nodeL(d.node), r: tv(d.reason) }));
    case 'loadtest': return row('muted', t('🧪 Lasttest {n} × {c} parallel: {s} s, {tp} Anfragen/s', { n: d.n, c: d.concurrency, s: d.seconds, tp: d.throughput }));
    case 'decision': return row('', '🧭 ' + t('Auto-Rolle') + `: ${d.engine} → `, b(roleL(d.selected)), ' ', m(`p ${d.top} · ` + t('Abstand') + ` ${d.margin} · ${d.latency_ms} ms` + ((d.fallback || []).length ? ' · Fallback: ' + d.fallback.join(' | ') : '')), d.client ? [' · 👥 ', link(['client', d.client], d.client)] : null);
    default: return row('warn', `${d.event} `, d.node ? nodeL(d.node) : '', ' ' + (d.reason || d.state || ''));
  }
}

// ---- settings ----
// clients.<c>.models (ADR-0140): true = "*", false = empty, an allowlist = its names
const grantText = v => v === true ? '*' : Array.isArray(v) ? v.join(', ') : '';
function fmtVal(it, v) {
  if (it.type === 'modelgrant') return grantText(v) || t('keine');
  if (v === null || v === undefined) return it.nullable ? t('leer') : String(it.default ?? '–');
  if (Array.isArray(v)) return v.join(', ');
  return String(v);
}
function settingInput(it) {
  let v = Object.hasOwn(SET_CHANGES, it.path) ? SET_CHANGES[it.path] : (it.set ? it.value : null);
  if (Object.hasOwn(SET_CHANGES, it.path) && v === null) v = it.base_set ? it.base : null;   // reset pending: show the base value
  const shown = v === null || v === undefined ? (it.nullable ? null : it.default) : v;
  const fk = 'set:' + it.path, label = it.label;
  switch (it.type) {
    case 'bool': return h('label', null, h('input', { type: 'checkbox', checked: !!shown, change: ['setChange', it.path, 'checked'], fk, 'aria-label': label }), ' ' + t(shown ? 'an' : 'aus'));
    case 'int': case 'float': return h('input', { type: 'number', value: shown ?? '', min: it.min, max: it.max, step: it.step ?? (it.type === 'int' ? 1 : 'any'), placeholder: it.nullable ? t('leer') : null, change: ['setChange', it.path, 'numOrNull'], fk, 'aria-label': label });
    case 'choice': return h('select', { change: ['setChange', it.path, 'textOrNull'], fk, 'aria-label': label }, it.nullable ? h('option', { value: '', selected: shown == null }, t('leer')) : null, (it.choices || []).map(c => h('option', { value: c, selected: c === shown }, c)));
    case 'tristate': return h('select', { change: ['setChange', it.path, 'boolOrNull'], fk, 'aria-label': label }, h('option', { value: 'false', selected: shown === false }, 'false'), h('option', { value: 'true', selected: shown === true }, 'true'), h('option', { value: '', selected: shown == null }, t('leer')));
    case 'list': { const cur = new Set(shown || []); return h('div', { class: 'chk', role: 'group', 'aria-label': label }, (it.choices || []).map(c => h('label', null, h('input', { type: 'checkbox', checked: cur.has(c), change: ['listToggle', it.path, c], fk: fk + ':' + c }), ' ' + c))); }
    case 'modelgrant': return h('input', { type: 'text', value: grantText(shown), placeholder: t('keine'), change: ['setChange', it.path, 'text'], fk, 'aria-label': label });
    default: return h('input', { type: 'text', value: shown ?? '', placeholder: it.nullable ? t('leer') : null, change: ['setChange', it.path, 'textOrNull'], fk, 'aria-label': label });
  }
}
function settingRow(it) {
  const pending = Object.hasOwn(SET_CHANGES, it.path), over = it.overridden || (pending && SET_CHANGES[it.path] !== null);
  return h('div', { class: ['srow', over ? 'over' : ''], title: it.help || null, sec: 's:' + it.path },
    h('div', null, h('span', { class: 'lbl' }, it.label), pending ? h('span', { class: 'warn', title: t('ungespeicherte Änderungen') }, ' ●') : null,
      h('div', { class: 'base' }, 'config.yaml: ' + fmtVal(it, it.base_set ? it.base : null) + (it.note ? ' · ' + it.note : ''))),
    h('div', null, settingInput(it)),
    h('div', null, it.overridden || pending ? h('button', { class: 'small', title: t('zurück auf config.yaml'), click: ['resetSetting', it.path], fk: 'rs:' + it.path, 'aria-label': t('zurück auf config.yaml') }, '↺') : null));
}
function viewSettings(target) {
  if (!CFG) return [viewHead(t('Einstellungen')), sec('l', null, null, errLine('config') || empty(t('Lädt …')))];
  const s = CFG.settings || { groups: [], items: [] };
  const q = FORMS.set.q.trim().toLowerCase();
  const byGroup = {}; for (const it of s.items) if (!q || (it.label + ' ' + it.path + ' ' + (it.entity || '')).toLowerCase().includes(q)) (byGroup[it.group] = byGroup[it.group] || []).push(it);
  const groups = s.groups.filter(g => g !== 'Clients' && byGroup[g]);
  return [
    viewHead(t('Einstellungen'), { intro: t('Alles, was der Router zur Laufzeit liest; blau = in der UI geändert (roles.yaml), ↺ = zurück auf config.yaml. Ports, TLS, Logins, MQTT, Identitäten und Anbieter-Endpunkte bleiben Deploy-Sache; die Einstellungen der Clients stehen bei den Clients.') }),
    sec('ctl', null, null, h('div', { class: 'row' },
      h('input', { type: 'search', class: 'w-200', placeholder: t('Einstellung suchen'), value: FORMS.set.q, input: ['field', 'set', 'q', 'text'], fk: 'set:q', 'aria-label': t('Einstellung suchen') }),
      h('nav', { class: 'index', 'aria-label': t('Gruppen') }, groups.map(g => h('a', { route: ['settings', g] }, g))))),
    target && !groups.includes(target) && !q ? sec('nf', null, null, empty(t('Die Gruppe {g} gibt es nicht.', { g: target }))) : null,
    sec('groups', null, null, groups.length ? h('div', { class: 'grid wide' }, groups.map(g => {
      const items = byGroup[g].slice().sort((a, b) => (a.entity || '').localeCompare(b.entity || ''));   // per provider together (stable: allowlist order stays)
      let lastEntity;
      const rows = [];
      for (const it of items) {
        if (it.entity !== lastEntity) { lastEntity = it.entity; if (it.entity) rows.push(h('div', { class: 'entity', sec: 'e:' + it.entity }, '☁ ' + it.entity)); }
        rows.push(settingRow(it));
      }
      return h('div', { class: ['card', g === target ? 'target' : ''], sec: 'g:' + g }, h('h3', null, g), h('div', { sec: 'rows' }, rows));
    })) : empty(q ? t('keine Einstellung passt zu „{q}“', { q: FORMS.set.q }) : t('keine Einstellungen'))),
  ];
}

// ---- system ----
function viewSystem() {
  const st = D.state, c = D.context || {}, u = st.usage_today || {}, adm = st.admission || {}, sch = st.scheduler || {}, b = st.build || {}, sc = st.supply_chain || {}, ca = st.client_auth || {};
  const w = sch.score || {};
  const skipped = Object.entries(c.recall_skipped_for_tools || {});
  return [
    viewHead('System'),
    sec('sec', t('Zugang'), null, card(null, kv([
      [t('Diese Seite'), location.protocol === 'https:' ? 'TLS' : h('span', { class: 'bad' }, t('KEIN TLS'))],
      [t('Client-Auth'), [h('b', null, ca.mode || '?'), ca.configured_mode && ca.configured_mode !== ca.mode ? ' (' + t('konfiguriert: {m}', { m: ca.configured_mode }) + ')' : '', ' · ', link(['clients'], t('Clients →'))]],
      [t('Adresse'), st.public_url || '–'], ['Version', st.version], [t('Statistik seit'), tsText(st.metrics_since) || '–'],
    ]))),
    sec('mem', t('Context Gateway und Gedächtnis'), null, card(null, errLine('context'), kv([
      [t('Session-Store'), tv(c.session_store || 'unknown')], [t('Context Manager'), tv(c.context_manager || 'unknown')], ['Hindsight', tv(c.hindsight || 'unknown')],
      ['Outbox', tv(c.outbox || 'unknown')],
      [t('Outbox-Aufträge'), Object.keys(c.outbox_counts || {}).length ? Object.entries(c.outbox_counts).map(([k, v]) => `${k}: ${v}`).join(' · ') : '–'],
      [t('ältester Auftrag'), c.outbox_oldest_seconds ? ago(c.outbox_oldest_seconds) : '–'],
      [t('warten auf Prüfung'), Object.keys(c.review_held || {}).length ? Object.entries(c.review_held).map(([k, v]) => `${k}: ${v}`).join(' · ') : '0'],
      [t('hängende Löschungen'), c.outbox_stuck_deletions ? h('span', { class: 'bad' }, String(c.outbox_stuck_deletions)) : '0'],
    ]), skipped.length ? h('p', { class: 'warn' }, t('Recall übersprungen, weil die Anfragen Tools tragen (ADR-0059): {l}', { l: skipped.map(([cl, r]) => `${cl} → ${r.project}, ${r.requests} ` + t('seit') + ' ' + when(r.since)).join(' · ') })) : null)),
    sec('ops', t('Betrieb'), null, h('div', { class: 'grid wide' },
      card({ sec: 'usage' }, h('h3', null, t('Nutzung heute')), h('div', { class: 'big' }, String(u.requests ?? 0), h('span', { class: 'unit' }, t('Anfragen'))),
        h('div', { class: 'sub' }, `${((u.prompt_tokens ?? 0) + (u.completion_tokens ?? 0)).toLocaleString(LOCALE)} ` + t('Tokens') + ` · ${u.errors ?? 0} ` + t('Fehler') + ' · ', h('span', { class: 'cloudc' }, fmtCost(u.cost_chf)), ' Cloud'),
        h('div', { class: 'sub' }, `Sessions ${st.sessions ?? 0} · Idempotency ${(st.idempotency || {}).entries ?? 0}`)),
      card({ sec: 'queue' }, h('h3', null, t('Warteschlange')), h('div', { class: ['big', adm.waiting ? 'warn' : ''] }, String(adm.waiting ?? 0), h('span', { class: 'unit' }, t('wartend'))),
        (adm.entries || []).length ? (adm.entries || []).map(e => h('div', { class: 'sub' }, `${e.priority} · `, roleLink(e.role), ' → ', D.state.nodes[e.node] ? link(['node', e.node], e.node) : e.node, ` · ${e.waiting_s} s`)) : h('div', { class: 'sub' }, t('niemand wartet'))),
      card({ sec: 'sched' }, h('h3', null, 'Scheduler'),
        h('div', { class: 'sub' }, t('Score: warm {warm} · Anfrage −{inflight} · voll −{saturated} · VRAM ×{vram} · Gewicht ×{weight} · Tempo ×{speed} · Fehler −{errors}', { warm: w.warm, inflight: w.inflight, saturated: w.saturated, vram: w.vram_free, weight: w.weight, speed: w.speed, errors: w.errors })),
        h('div', { class: 'sub' }, t('Breaker: {f} Fehler / {w} s → {o} s offen', { f: (sch.breaker || {}).failures, w: (sch.breaker || {}).window_s, o: (sch.breaker || {}).open_s })),
        h('div', { class: 'sub' }, t('Admission: {n} je Knoten · Alterung {a} s · max. Wartezeit {w} s', { n: (sch.admission || {}).max_inflight_default, a: (sch.admission || {}).aging_s, w: (sch.admission || {}).max_wait_s }))),
      card({ sec: 'build' }, h('h3', null, 'Build & Supply Chain'),
        h('div', { class: 'sub' }, b.present ? `Deploy ${tsText(b.deployed_at)}${b.router_version ? ' · Router ' + b.router_version : ''} · ` + t('{n} Dateien (SHA-256)', { n: Object.keys(b.files || {}).length }) : t('kein Manifest')),
        Object.entries(sc).map(([n, v]) => h('div', { class: 'sub' }, D.state.nodes[n] ? link(['node', n], n) : n, `: Ollama ${v.ollama_version || '?'} · ` + t('{n} Modelle', { n: Object.keys(v.models || {}).length })))))),
  ];
}
const roleLink = r => r ? link(['role', String(r).replace(/:latest$/, '')], r) : '–';

// ---- problems ----
function viewProblems(code) {
  const probs = ((D.problems && D.problems.problems) || []).slice().sort((a, b) => (b.severity === 'critical') - (a.severity === 'critical'));
  return [
    viewHead(t('Probleme'), { crumbs: link(['overview'], t('Übersicht')), intro: t('Dieselben wie das HA-Attribut problems und skirnir_problem in /metrics; jedes mit dem Ort, an dem man handelt.') }),
    errLine('problems') ? sec('err', null, null, errLine('problems')) : null,
    code && !probs.some(p => p.code === code) ? sec('nf', null, null, h('p', { class: 'allclear' }, '✓ ' + t('Das Problem {c} ist nicht (mehr) aktiv.', { c: code }))) : null,
    sec('list', null, null, probs.length ? card(null, h('ul', { class: 'plain lines' }, probs.map(p => problemItem(p, true))))
      : h('p', { class: 'allclear' }, '✓ ' + t('keine aktiven Probleme'))),
  ];
}
const VIEW_FN = {
  overview: viewOverview, nodes: viewNodes, node: viewNode, updates: viewUpdates, roles: viewRoles, role: viewRole, try: viewTry,
  clients: viewClients, client: viewClient, models: viewModels, model: viewModel, cloud: viewCloud, traffic: viewTraffic,
  decisions: viewDecisions, settings: viewSettings, system: viewSystem, problems: viewProblems, problem: viewProblems,
};

// ---- changes (ADR-0165): roles are edited in CFG itself; settings and catalog changes are collected until saved ----
let SET_CHANGES = {}, MODEL_CHANGES = {}, MODEL_DELETES = [];
let SAVING = false;
const FORMS = {   // values of the forms that are not configuration, kept across a re-render
  try: { model: '', ctx: '', exec: '', cls: '', prio: '', think: false, prompt: t('Antworte in einem Satz: Was ist ein Router?'), out: '', running: false },
  lt: { n: 60, c: 6, probe: true, out: '', running: false },
  role: { name: '' },
  nc: { name: '', ip: '', note: '' },
  nm: { name: '', prov: '', pm: '', in: '', out: '', ctx: '', reason: true },
  set: { q: '' },
};
// The decision log: the router keeps 2000 entries, /admin/state returns ?decisions=N (default 50); the choice stays in the browser.
const DEC = { n: 50, q: '', events: false };
try { DEC.n = Number(localStorage.getItem('skirnir.decN')) || 50; } catch { /* boundary: storage may be blocked */ }

// Unsaved changes are what differs from the configuration as loaded, so editing a value back clears it. null and a
// missing key mean the same (an emptied override, a removed canary).
const canon = v => JSON.stringify(v, (k, x) => x === null ? undefined : x);
function rolesChanged() {
  if (!CFG || !CFG0) return 0;
  let n = 0;
  for (const r of new Set([...Object.keys(CFG.roles), ...Object.keys(CFG0.roles)])) if (canon(CFG.roles[r]) !== canon(CFG0.roles[r])) n++;
  if (!!CFG.expose_concrete_models !== CFG0.expose) n++;
  return n;
}
function pendingByArea() {
  const keys = Object.keys(SET_CHANGES);
  return { roles: rolesChanged(), clients: keys.filter(isClientPath).length, models: Object.keys(MODEL_CHANGES).length + MODEL_DELETES.length,
           settings: keys.filter(p => !isClientPath(p)).length };
}
function pendingCount() { const p = pendingByArea(); return p.roles + p.clients + p.models + p.settings; }
const AREA_LABEL = { roles: () => t('Rollen'), clients: () => 'Clients', models: () => t('Modelle'), settings: () => t('Einstellungen') };
let SAVEBAR_SIG = '';
function renderSaveBar() {
  const p = pendingByArea(), n = p.roles + p.clients + p.models + p.settings;
  $('#savebar').hidden = !n;
  const sig = JSON.stringify([p, SAVING, LANG]);
  if (sig === SAVEBAR_SIG) return;
  SAVEBAR_SIG = sig;
  $('#pending').replaceChildren(h('b', null, t('{n} ungespeicherte Änderung(en):', { n })),
    ...Object.keys(AREA_LABEL).filter(a => p[a]).map(a => h('a', { route: [a] }, `${AREA_LABEL[a]()} (${p[a]})`)));
  for (const b of document.querySelectorAll('#savebar button')) b.disabled = SAVING;
}
window.addEventListener('beforeunload', ev => { if (pendingCount()) ev.preventDefault(); });   // the browser asks before leaving

// ---- outcomes and confirmation (ADR-0165): a notice wherever the operator is; a dialog in the page, never window.confirm ----
function notify(text, kind) {
  const box = $('#notices');
  const n = h('div', { class: ['notice', kind], role: kind === 'bad' ? 'alert' : 'status' }, h('span', null, text),
    h('button', { class: 'small link', click: ['closeNotice'], 'aria-label': t('Meldung schließen') }, '✕'));
  box.append(n);
  while (box.children.length > 4) box.firstElementChild.remove();
  if (kind !== 'bad') setTimeout(() => n.remove(), 8000);   // an error stays until dismissed
}
const report = (r, okText) => notify(r.ok ? okText : r.error, r.ok ? 'ok' : 'bad');
function ask(title, text, verb, danger = true) {
  const dlg = $('#dlg');
  if (dlg.open) return Promise.resolve(false);   // one question at a time
  $('#dlg-title').textContent = title;
  $('#dlg-text').textContent = text;
  const ok = $('#dlg-ok');
  ok.textContent = verb; ok.className = danger ? 'danger' : 'primary';
  dlg.returnValue = '';
  return new Promise(resolve => {
    dlg.addEventListener('close', () => resolve(dlg.returnValue === 'ok'), { once: true });   // Escape and Cancel: not 'ok'
    dlg.showModal();
  });
}
function go(...parts) { const r = href(...parts); if (location.hash === r) render(); else location.hash = r; }

// ---- save and discard: the one save bar ----
async function save() {
  if (SAVING || !CFG) return;
  const roles = {};
  for (const [n, r] of Object.entries(CFG.roles)) {
    roles[n] = { tiers: r.tiers, latency_first: r.latency_first, priority: r.priority || 'normal' };
    if (r.canary) roles[n].canary = r.canary;
    if (r.shadow) roles[n].shadow = r.shadow;
  }
  const body = { roles, expose_concrete_models: !!CFG.expose_concrete_models };
  const n = Object.keys(SET_CHANGES).length;
  if (n) body.settings = SET_CHANGES;
  if (Object.keys(MODEL_CHANGES).length) body.models = MODEL_CHANGES;
  if (MODEL_DELETES.length) body.delete_models = MODEL_DELETES;
  SAVING = true; renderSaveBar();
  const r = await put('/admin/config', body);
  SAVING = false;
  if (!r.ok) { notify(t('Nicht gespeichert: {e}', { e: r.error }), 'bad'); renderSaveBar(); return; }
  const d = r.data || {};
  notify(t('gespeichert ({r} Rollen{s}), Router neu konfiguriert', { r: d.roles ?? Object.keys(roles).length, s: n ? ', ' + t('{n} Einstellung(en)', { n }) : '' })
    + (n ? '\n' + t('gespeichert – {n} Einstellung(en) weichen von config.yaml ab', { n: d.settings ?? 0 }) : ''), 'ok');
  await loadConfig();
  render();
}
async function discard() {
  const n = pendingCount();
  if (!n || !(await ask(t('Änderungen verwerfen?'), t('{n} ungespeicherte Änderung(en) gehen verloren; die Seite lädt die Konfiguration neu.', { n }), t('Verwerfen')))) return;
  await loadConfig();
  render();
  notify(t('Änderungen verworfen'), 'ok');
}
// After an immediate action on clients: the server's clients and settings, the operator's other edits kept.
async function reloadConfig() {
  if (!pendingCount()) return loadConfig();
  const r = await api('/admin/config?lang=' + LANG);
  ERR.config = r.ok ? '' : r.error;
  if (r.ok) { CFG.clients = r.data.clients; CFG.settings = r.data.settings; }
  return r;
}

// ---- roles ----
const newTier = () => ({ model: allModels()[0], num_ctx: 8192, busy_ok: true });
function addRole() {
  const n = FORMS.role.name.trim().toLowerCase().replace(/[^a-z0-9_-]/g, '');
  if (!n) { notify(t('Name der Rolle: a-z, 0-9, - und _'), 'bad'); return; }
  if (Object.hasOwn(CFG.roles, n)) { notify(t('Die Rolle {r} gibt es schon', { r: n }), 'bad'); return; }
  CFG.roles[n] = { latency_first: false, priority: 'normal', tiers: [newTier()] };
  FORMS.role.name = '';
  go('role', n);
}
async function delRole(r) {
  if (!(await ask(t('Rolle {r} löschen?', { r }), t('HA-Subentries, die sie nutzen, bekommen dann 404.') + ' ' + t('Wirksam erst mit „Speichern & live schalten“.'), t('Rolle löschen')))) return;
  delete CFG.roles[r];
  go('roles');
}
function moveTier(r, i, d) {
  const tiers = CFG.roles[r].tiers, j = i + d;
  if (j < 0 || j >= tiers.length) return;
  [tiers[i], tiers[j]] = [tiers[j], tiers[i]];
  render();
}

// ---- clients: immediate actions ----
async function addClient() {
  const N = FORMS.nc, name = N.name.trim().toLowerCase(), ip = N.ip.trim(), note = N.note.trim();
  if (!/^[a-z0-9][a-z0-9_-]{0,40}$/.test(name)) { notify(t('Name: a-z, 0-9, - und _'), 'bad'); return; }
  if (Object.hasOwn(CFG.clients || {}, name)) { notify(t('Den Client {n} gibt es schon', { n: name }), 'bad'); return; }
  const spec = { roles: ['*'] };
  if (ip) spec.ip = ip;
  if (note) spec.note = note;
  const c = await put('/admin/config', { clients: { [name]: spec } });
  if (!c.ok) { notify(c.error, 'bad'); return; }
  const r = await post(`/admin/clients/${encodeURIComponent(name)}/token`);
  if (r.ok) NEW_TOKENS[name] = (r.data || {}).token;
  FORMS.nc = { name: '', ip: '', note: '' };
  await reloadConfig();
  if (r.ok) notify(t('{n} angelegt – Secret jetzt kopieren; Rollen/Datenklasse unten anpassen und speichern', { n: name }), 'ok');
  else notify(t('{n} angelegt, aber kein Secret erzeugt: {e}', { n: name, e: r.error }), 'bad');
  go('client', name);
}
async function delClient(name) {
  if (!(await ask(t('Client {n} löschen?', { n: name }), t('Sein Secret und seine Einstellungen verfallen.'), t('Client löschen')))) return;
  const r = await put('/admin/config', { delete_clients: [name] });
  if (!r.ok) { notify(r.error, 'bad'); return; }
  delete NEW_TOKENS[name];
  const prefix = `router.client_auth.clients.${name}.`;
  for (const p of Object.keys(SET_CHANGES)) if (p.startsWith(prefix)) delete SET_CHANGES[p];   // nothing left to save for it
  await reloadConfig();
  notify(t('{n} gelöscht', { n: name }), 'ok');
  go('clients');
}
async function rotateToken(name) {
  if (!(await ask(t('Secret für {n} erneuern?', { n: name }), t('Das bisherige Secret gilt sofort nicht mehr – der Client muss danach umgestellt werden.'), t('Secret erneuern')))) return;
  const r = await post(`/admin/clients/${encodeURIComponent(name)}/token`);
  if (!r.ok) { notify(r.error, 'bad'); return; }
  NEW_TOKENS[name] = (r.data || {}).token;
  await reloadConfig();
  notify(t('Secret für {n} erzeugt – jetzt kopieren', { n: name }), 'ok');
  go('client', name);
}
function copyToken(name) {
  if (!navigator.clipboard || !Object.hasOwn(NEW_TOKENS, name)) { notify(t('Kopieren geht hier nicht (nur über HTTPS oder localhost): Secret von Hand markieren'), 'bad'); return; }
  navigator.clipboard.writeText(NEW_TOKENS[name]).then(() => notify(t('kopiert'), 'ok'), () => notify(t('Kopieren nicht erlaubt: Secret von Hand markieren'), 'bad'));
}

// ---- model catalog ----
function modelField(m, k, v) {
  const c = CFG.models[m] || {};
  const e = MODEL_CHANGES[m] || { cloud: c.cloud, provider_model: c.provider_model, price_per_m: { ...(c.price_per_m || c.price_chf_per_m || {}) }, context_tokens: c.context_tokens,
                                  reasoning: c.reasoning, reasoning_off: c.reasoning_off, think_levels: c.think_levels, think_budget: c.think_budget,
                                  think_off: c.think_off, capabilities: c.capabilities };
  if (k === 'context_tokens') e.context_tokens = v ? Number(v) : undefined; else e.price_per_m[k] = Number(v);
  MODEL_CHANGES[m] = e;
  render();
}
function addCloudModel() {
  const M = FORMS.nm, name = M.name.trim(), prov = M.prov;
  if (!name || !prov) { notify(t('Name und Anbieter angeben'), 'bad'); return; }
  if (!name.includes(':')) { notify(t('Name als anbieter:modell, z. B. openai:gpt-5.4'), 'bad'); return; }
  MODEL_CHANGES[name] = { cloud: prov, provider_model: M.pm.trim() || undefined, price_per_m: { input: Number(M.in) || 0, output: Number(M.out) || 0 },
    context_tokens: Number(M.ctx) || undefined, reasoning: !!M.reason, capabilities: { tools: true, vision: true, structured: prov !== 'anthropic', thinking: false } };
  CFG.models[name] = { ...MODEL_CHANGES[name] };
  Object.assign(M, { name: '', pm: '', in: '', out: '', ctx: '' });
  notify(t('{n} vorgemerkt – Speichern nicht vergessen', { n: name }), 'ok');
  go('model', name);
}
async function delCloudModel(m) {
  if (!(await ask(t('{m} entfernen?', { m }), t('Rollen, die es benutzen, blockieren das Speichern.') + ' ' + t('Wirksam erst mit „Speichern & live schalten“.'), t('Entfernen')))) return;
  MODEL_DELETES.push(m); delete MODEL_CHANGES[m]; delete CFG.models[m];
  render();
}
async function measure(m) {
  const r = await post('/admin/measure', { model: m });
  report(r, t('Messung von {m} läuft auf {n} …', { m, n: (r.data || {}).node }));
  schedule(0);
}
async function bench(m) {
  const r = await post('/admin/bench', { model: m });
  report(r, t('Benchmark von {m} läuft auf {n} …', { m, n: (r.data || {}).node }));
  schedule(0);
}

// ---- settings ----
const settingItem = path => ((CFG && CFG.settings && CFG.settings.items) || []).find(x => x.path === path);
function setChange(path, v) {   // v null = back to config.yaml
  const it = settingItem(path);
  const same = !!it && (v === null ? !it.overridden : canon(v) === canon(it.value));   // what the router uses now: no change
  if (same) delete SET_CHANGES[path]; else SET_CHANGES[path] = v;
  render();
}
function listToggle(path, item, on) {
  const it = settingItem(path) || {};
  const cur = new Set(Object.hasOwn(SET_CHANGES, path) && SET_CHANGES[path] ? SET_CHANGES[path] : (it.set ? it.value : it.default) || []);
  if (on) cur.add(item); else cur.delete(item);
  if (item === '*' && on) { cur.clear(); cur.add('*'); } else if (on) cur.delete('*');
  setChange(path, [...cur]);
}
function setDecQuery() {   // the filter lives in the address, so a link opens the list filtered (ADR-0163)
  const r = href('decisions', { q: DEC.q, events: DEC.events ? 1 : null });
  history.replaceState(null, '', r);
  try { localStorage.setItem('skirnir.route', r); } catch { /* boundary: storage may be blocked */ }
}

// ---- Try it and load test ----
function durationLine(r) {   // total time split: queue (admission) + model (Ollama) + rest (router, network, tunnel)
  const total = r.seconds || 0, q = (r.queued_ms || 0) / 1000, m = (r.backend_ms || 0) / 1000, rest = Math.max(0, total - q - m);
  const f = v => v.toFixed(v < 10 ? 2 : 1) + ' s';
  const parts = [`${q >= 0.5 ? '⚠ ' : ''}${t('Warteschlange')} ${f(q)}`, `${t('Modell')} ${f(m)}${r.load_ms > 100 ? ' ' + t('(davon Laden {s} s)', { s: (r.load_ms / 1000).toFixed(1) }) : ''}`, `${t('Router/Netz')} ${f(rest)}`];
  return `${t('Dauer')}: ${f(total)} = ${parts.join(' + ')}`;
}
function tryText(r) {
  if (r.status !== 200) return `HTTP ${r.status}: ${r.answer}`;
  const d = r.decision || {}, ri = r.routing || {};
  const think = r.thinking_chars ? ' ' + t('(davon unsichtbares Nachdenken: ~{tok} Token ≈ {s} s)', { tok: Math.round(r.thinking_chars / 4), s: (r.thinking_chars / 4 / (r.perf ? r.perf.gen_tps : 1)).toFixed(1) }) : '';
  const skipped = (ri.skipped || []).map(s => `  - ${t('Stufe')} ${s.tier} ${s.model}@${s.ctx}: ${s.reason}`).join('\n');
  return `${t('Knoten {n}', { n: d.node })} (${d.node_state})${ri.cloud ? ' ☁ Cloud' : ''}   ${t('Stufe')}: ${d.tier}   ${t('Modell')}: ${d.model}   ctx: ${d.ctx ?? 'default'}   ${d.warm ? 'warm' : t('Kaltstart')}   ${t('Grund')}: ${ri.reason || d.reason || '–'}   ${t('Priorität')}: ${ri.priority || '–'}${ri.data_class ? '   ' + t('Datenklasse') + ': ' + ri.data_class : ''}\n`
    + durationLine(r) + (r.perf ? `\n${t('Tempo')}: ${r.perf.gen_tps} tok/s gen · ${r.perf.prompt_tps ?? '–'} tok/s prompt · ${r.perf.tokens} ${t('Token')}${think}` : '')
    + (skipped ? '\n' + t('übersprungen') + ':\n' + skipped : '') + `\n\n${r.answer}`;
}
async function tryIt() {
  const T = FORMS.try;
  if (T.running) return;
  const body = { model: T.model, prompt: T.prompt, think: !!T.think, routing: { execution: T.exec || undefined, data_class: T.cls || undefined, priority: T.prio || undefined } };
  if (T.ctx) body.num_ctx = Number(T.ctx);
  T.running = true; T.out = t('… läuft'); render();
  const r = await post('/admin/try', body);
  T.running = false; T.out = r.ok ? tryText(r.data || {}) : t('Fehler: {e}', { e: r.error });
  render(); schedule(0);
}
function loadTestText(r) {
  const f = v => v == null ? '–' : v.toFixed(2) + ' s';
  const s = r.normal || {}, p = r.interactive;
  const line = (label, x) => t('{l}: {ok}/{n} ok   Latenz p50 {p50} · p95 {p95} · max {max}   Wartezeit ∅ {qm} · max {qx}   Modell ∅ {mm}', { l: label, ok: x.ok, n: x.count, p50: f(x.wall_p50), p95: f(x.wall_p95), max: f(x.wall_max), qm: f(x.queue_mean), qx: f(x.queue_max), mm: f(x.model_mean) });
  let txt = t('{n} Anfragen, {c} parallel, {m}: {s} s gesamt → {tp} Anfragen/s', { n: r.n, c: r.concurrency, m: r.model, s: r.seconds, tp: r.throughput }) + '\n' + line('normal     ', s)
    + `\n${t('Knoten')}: ${Object.entries(s.nodes || {}).map(([k, v]) => k + ' ' + v).join(', ')}`;
  if (p && p.count) {
    txt += '\n' + line('interactive', p);
    const gain = s.queue_mean != null && p.queue_mean != null ? s.queue_mean - p.queue_mean : null;
    if (gain != null) txt += '\n' + t('→ interactive wartete im Mittel {d} {cmp} als normal', { d: f(Math.abs(gain)), cmp: t(gain > 0 ? 'kürzer' : 'länger') })
      + t(gain > 0.2 ? ' – Priorität wirkt' : gain > -0.2 ? ' – kein messbarer Unterschied (Schlange zu kurz?)' : ' – ⚠ Priorität wirkt nicht');
  }
  if ((s.errors || []).length) txt += '\n' + t('Fehler: {e}', { e: s.errors.join(' | ') });
  return txt;
}
async function loadTest() {
  const L = FORMS.lt, T = FORMS.try, n = Number(L.n) || 20, c = Number(L.c) || 4;
  if (L.running) return;
  if (!(await ask(t('Lasttest starten?'), t('{n} Anfragen mit {c} parallel an {m} schicken? Das belegt die GPU für einige Sekunden.', { n, c, m: T.model }), t('Lasttest starten'), false))) return;
  const body = { model: T.model, prompt: T.prompt, n, concurrency: c, probe_interactive: !!L.probe };
  if (T.ctx) body.num_ctx = Number(T.ctx);
  L.running = true; L.out = t('… läuft ({n} Anfragen, {c} parallel)', { n, c }); render();
  const r = await post('/admin/loadtest', body);
  L.running = false; L.out = r.ok ? loadTestText(r.data || {}) : t('Fehler: {e}', { e: r.error });
  render(); schedule(0);
}

// ---- nodes: immediate actions ----
const nodePath = (fp, rest) => `/admin/nodes/${encodeURIComponent(fp)}${rest ? '/' + rest : ''}`;
async function refreshNodes() { await fetchInto('nodes', '/admin/nodes'); schedule(0); }
async function nodeApprove(fp, name) {
  if (!(await ask(t('Agent {n} freigeben?', { n: name }), t('Schlüssel {fp}. Danach schickt der Router Anfragen an diesen Knoten und vertraut seinen Meldungen.', { fp }), t('Freigeben'), false))) return;
  report(await post(nodePath(fp, 'approve')), t('{n} freigegeben', { n: name }));
  await refreshNodes();
}
async function nodeRevoke(fp, name) {
  if (!(await ask(t('Knoten {n} sperren?', { n: name }), t('Der Tunnel wird getrennt; der Router schickt keine Anfragen mehr an diesen Knoten.') + ' ' + t('„wieder freigeben“ macht es rückgängig.'), t('Sperren')))) return;
  report(await post(nodePath(fp, 'revoke')), t('{n} gesperrt', { n: name }));
  await refreshNodes();
}
async function nodeDel(fp, name) {
  if (!(await ask(t('Registereintrag {n} löschen?', { n: name }), t('Der Eintrag mit dem Schlüssel {fp} wird gelöscht.', { fp }), t('Löschen')))) return;
  report(await api(nodePath(fp), { method: 'DELETE' }), t('{n} gelöscht', { n: name }));
  await refreshNodes();
}
async function nodePolicy(fp, pol) {   // acts at once, field by field (as before); the field keeps focus
  report(await post(nodePath(fp, 'policy'), pol), t('Policy gespeichert'));
  await refreshNodes();
}
async function nodeUpdate(fp, v, name) {
  if (!(await ask(t('Agent {n} aktualisieren?', { n: name }), t('Agent auf {v} aktualisieren? Der Dienst startet neu, Ollama und STT auf dem Knoten damit auch.', { v }), t('Aktualisieren'), false))) return;
  const r = await post(nodePath(fp, 'update'));
  report(r, (r.data || {}).message || t('Update angestoßen'));
  await refreshNodes();
}
async function nodeOllamaUpdate(fp, v, name) {
  if (!(await ask(t('Ollama auf {n} aktualisieren?', { n: name }), t('Ollama auf {v} aktualisieren? Der Agent lädt das Release-Archiv (ca. 1,4 GB), hält Ollama an, tauscht die Dateien und startet es neu. Geladene Modelle gehen dabei verloren.', { v }), t('Aktualisieren'), false))) return;
  const r = await post(nodePath(fp, 'ollama-update'));
  report(r, (r.data || {}).message || t('Update angestoßen'));
  await refreshNodes();
}
async function ollamaCheck() {
  const r = await post('/admin/ollama-update/check');
  const l = (r.data || {}).latest || {};
  if (r.ok && l.version) notify('Ollama ' + l.version, 'ok'); else notify(l.error || r.error || '?', 'bad');
  await fetchInto('ollamaUpdate', '/admin/ollama-update');
  render();
}

// ---- live figures: /metrics parsed, histories kept in the browser, drawn on canvas (no external library) ----
// Palette: at least 3:1 against the card background in both themes (design/control-ui.md, "Layout, theme and accessibility").
const PAL = ['#3b82f6', '#16a34a', '#d97706', '#a855f7', '#ef4444', '#0891b2', '#db2777', '#4d7c0f'];
const palClass = i => `pal${i % PAL.length}`;   // legend colour as a class (.pal0 ... in ui.css), not a style attribute (ADR-0130)
const LIVE = { rpm: [], tps: [], err: [], gpu: {}, vram: {}, inflight: [], waiting: [], models: {}, modelHist: [], hist: [], prevT: null };
function parseMetrics(txt) {
  const out = {};
  for (const line of txt.split('\n')) {
    if (!line || line[0] === '#') continue;
    const m = line.match(/^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{([^}]*)\})?\s+(\S+)/);
    if (!m) continue;
    const labels = {};
    if (m[3]) for (const pair of m[3].match(/[a-zA-Z_][a-zA-Z0-9_]*="(?:[^"\\]|\\.)*"/g) || []) { const i = pair.indexOf('='); labels[pair.slice(0, i)] = pair.slice(i + 2, -1); }
    (out[m[1]] = out[m[1]] || []).push({ l: labels, v: parseFloat(m[4]) });
  }
  return out;
}
const msum = (name, pred) => ((METRICS && METRICS[name]) || []).filter(s => !pred || pred(s.l)).reduce((a, s) => a + (isNaN(s.v) ? 0 : s.v), 0);
function groupBy(name, key, pred) {
  const g = {};
  for (const s of (METRICS && METRICS[name]) || []) { if ((pred && !pred(s.l)) || isNaN(s.v)) continue; const k = s.l[key] || '–'; g[k] = (g[k] || 0) + s.v; }
  return g;
}
function sampleLive() {
  if (!METRICS || !D.state) return;
  const now = Date.now() / 1000, MAX = 200, st = D.state;
  const req = msum('skirnir_requests_total'), tok = msum('skirnir_tokens_total', l => l.kind === 'completion');
  const err = msum('skirnir_requests_total', l => l.outcome !== 'ok');
  // rates over a 30-s window (smoother than sample to sample); a counter going back = router restart
  LIVE.hist = LIVE.hist.filter(x => now - x.t <= 30).concat([{ t: now, req, tok, err }]);
  const base = LIVE.hist[0];
  if (LIVE.prevT != null && now - base.t >= 2) {
    const dt = now - base.t, dreq = req - base.req;
    let rpm = dreq * 60 / dt, tps = (tok - base.tok) / dt, ep = dreq > 0 ? 100 * (err - base.err) / dreq : null;
    if (rpm < 0 || tps < 0) { rpm = 0; tps = 0; ep = null; LIVE.hist = [{ t: now, req, tok, err }]; }
    LIVE.rpm.push(rpm); LIVE.tps.push(tps); LIVE.err.push(ep == null ? null : Math.max(0, ep));
    for (const [n, node] of Object.entries(st.nodes)) {
      (LIVE.gpu[n] = LIVE.gpu[n] || []).push(node.gpu_known ? node.gpu_util : null);
      (LIVE.vram[n] = LIVE.vram[n] || []).push(node.gpu_known ? node.vram_free_gib : null);
    }
    LIVE.inflight.push(Object.values(st.nodes).reduce((a, n) => a + (n.inflight || 0), 0) + Object.values(st.cloud || {}).reduce((a, c) => a + (c.inflight || 0), 0));
    LIVE.waiting.push((st.admission || {}).waiting || 0);
    sampleModels(now, dt);
    for (const k of ['rpm', 'tps', 'err', 'inflight', 'waiting']) LIVE[k] = LIVE[k].slice(-MAX);
    for (const o of [LIVE.gpu, LIVE.vram, LIVE.models]) for (const k of Object.keys(o)) o[k] = o[k].slice(-MAX);
  } else {
    LIVE.modelHist = LIVE.modelHist.filter(x => now - x.t <= 30).concat([{ t: now, per: groupBy('skirnir_requests_total', 'model') }]);
  }
  LIVE.prevT = now;
}
// requests/min per concrete model in the 30-s window; new models get zeros for the past so all series are equally long
function sampleModels(now, dt) {
  const per = groupBy('skirnir_requests_total', 'model');
  LIVE.modelHist = LIVE.modelHist.filter(x => now - x.t <= 30).concat([{ t: now, per }]);
  const base = LIVE.modelHist[0].per, len = Math.max(0, ...Object.values(LIVE.models).map(a => a.length));
  for (const m of new Set([...Object.keys(per), ...Object.keys(LIVE.models)])) {
    const arr = LIVE.models[m] || (LIVE.models[m] = new Array(len).fill(0));
    const rate = Math.max(0, ((per[m] || 0) - (base[m] || 0)) * 60 / dt);
    arr.push(Number.isFinite(rate) ? rate : 0);
  }
}
// Colours come from the theme's custom properties, so the charts follow light and dark.
const cssVar = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim() || '#808080';
function cv(id) {
  const c = $(id);
  if (!c || c.hidden) return null;
  const r = c.getBoundingClientRect();
  if (!r.width || !r.height) return null;
  const dpr = window.devicePixelRatio || 1;
  c.width = Math.round(r.width * dpr); c.height = Math.round(r.height * dpr);
  const g = c.getContext('2d');
  g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, r.width, r.height); g.font = '11px system-ui, sans-serif'; g.textBaseline = 'alphabetic';
  return { g, w: r.width, h: r.height, muted: cssVar('--muted'), fg: cssVar('--fg'), line: cssVar('--line-soft') };
}
function spark(id, series, opts = {}) {
  const x = cv(id); if (!x) return;
  const { g, w, h } = x;
  const all = series.flatMap(s => s.v).filter(v => v != null && !isNaN(v));
  if (!all.length) { g.fillStyle = x.muted; g.fillText(t('sammelt …'), 4, h / 2 + 4); return; }
  const min = opts.min ?? 0, max = Math.max(opts.max ?? 0, ...all, min + 1e-9);
  const n = Math.max(2, ...series.map(s => s.v.length));
  const X = i => 1 + (i / (n - 1)) * (w - 2), Y = v => h - 2 - ((v - min) / (max - min)) * (h - 14);
  for (const s of series) {
    g.strokeStyle = s.c; g.lineWidth = 1.5; g.beginPath();
    let on = false;
    s.v.forEach((v, i) => { if (v == null || isNaN(v)) { on = false; return; } if (on) g.lineTo(X(i), Y(v)); else g.moveTo(X(i), Y(v)); on = true; });
    g.stroke();
    if (opts.fill && series.length === 1 && s.v.length) { g.lineTo(X(s.v.length - 1), h - 2); g.lineTo(X(0), h - 2); g.closePath(); g.fillStyle = s.c + '33'; g.fill(); }
  }
  g.fillStyle = x.muted; g.fillText(fmtN(max) + (opts.unit || ''), 2, 10);
}
function bars(id, labels, series, opts = {}) {
  const x = cv(id); if (!x) return;
  const { g, w, h } = x, padL = 30, padB = 18, padT = 10, cw = w - padL - 6, ch = h - padB - padT;
  if (!labels.length) { g.fillStyle = x.muted; g.fillText(t('noch keine Daten'), padL, h / 2); return; }
  const totals = labels.map((_, i) => series.reduce((a, s) => a + (s.v[i] || 0), 0)), max = Math.max(1, ...totals);
  g.strokeStyle = x.line;
  for (const f of [0, 0.5, 1]) { const y = padT + ch - f * ch; g.beginPath(); g.moveTo(padL, y); g.lineTo(w - 6, y); g.stroke(); g.fillStyle = x.muted; g.fillText(fmtN(max * f), 0, y + 4); }
  const bw = cw / labels.length, step = Math.ceil(labels.length / 12);
  labels.forEach((lab, i) => {
    let y = padT + ch;
    for (const s of series) { const v = s.v[i] || 0, bh = v / max * ch; g.fillStyle = s.c; g.fillRect(padL + i * bw + bw * 0.15, y - bh, Math.max(1, bw * 0.7), bh); y -= bh; }
    if (i % step === 0) { g.fillStyle = x.muted; g.textAlign = 'center'; g.fillText(lab, padL + i * bw + bw / 2, h - 4); g.textAlign = 'left'; }
  });
  if (opts.line && opts.line.v.some(v => v > 0)) {
    const lmax = Math.max(1e-9, ...opts.line.v);
    g.strokeStyle = opts.line.c; g.lineWidth = 1.5; g.beginPath();
    opts.line.v.forEach((v, i) => { const px = padL + i * bw + bw / 2, py = padT + ch - v / lmax * ch; if (i) g.lineTo(px, py); else g.moveTo(px, py); });
    g.stroke(); g.fillStyle = opts.line.c; g.textAlign = 'right'; g.fillText(fmtN(lmax) + 'k', w - 6, padT + 10); g.textAlign = 'left';
  }
}
function donut(id, parts) {
  const x = cv(id); if (!x) return;
  const { g, h } = x;
  const entries = Object.entries(parts).filter(([, v]) => v > 0).sort((a, b) => b[1] - a[1]), total = entries.reduce((a, [, v]) => a + v, 0);
  if (!total) { g.fillStyle = x.muted; g.fillText(t('noch keine Anfragen'), 8, h / 2); return; }
  const r = Math.min(h / 2 - 8, 72), cx = r + 10, cy = h / 2;
  let a0 = -Math.PI / 2;
  entries.forEach(([, v], i) => { const a1 = a0 + v / total * 2 * Math.PI; g.beginPath(); g.arc(cx, cy, r, a0, a1); g.arc(cx, cy, r * 0.62, a1, a0, true); g.closePath(); g.fillStyle = PAL[i % PAL.length]; g.fill(); a0 = a1; });
  g.fillStyle = x.fg; g.textAlign = 'center'; g.font = 'bold 15px system-ui, sans-serif'; g.fillText(fmtN(total), cx, cy + 5); g.font = '11px system-ui, sans-serif'; g.textAlign = 'left';
  entries.slice(0, 9).forEach(([lab, v], i) => { const y = 16 + i * 17; g.fillStyle = PAL[i % PAL.length]; g.fillRect(cx + r + 14, y - 8, 9, 9); g.fillStyle = x.fg; g.fillText(`${lab}  ${Math.round(100 * v / total)} %  (${fmtN(v)})`, cx + r + 28, y); });
}
function hbars(id, rows) {
  const x = cv(id); if (!x) return;
  const { g, w, h } = x;
  if (!rows.length) { g.fillStyle = x.muted; g.fillText(t('noch keine Messung'), 8, h / 2); return; }
  const max = Math.max(1e-9, ...rows.map(r => r.v)), rh = Math.min(24, (h - 4) / rows.length), labW = Math.min(200, w * 0.45);
  rows.forEach((r, i) => {
    const y = 2 + i * rh; g.fillStyle = x.muted; g.fillText(r.label.length > 30 ? r.label.slice(0, 29) + '…' : r.label, 2, y + rh * 0.68);
    const bw = Math.max(1, (w - labW - 48) * r.v / max); g.fillStyle = r.c; g.fillRect(labW, y + 4, bw, rh - 8); g.fillStyle = x.fg; g.fillText(fmtN(r.v), labW + bw + 5, y + rh * 0.68);
  });
}
function stacked(id, series) {
  const x = cv(id); if (!x) return;
  const { g, w, h } = x;
  const n = Math.max(2, ...series.map(s => s.v.length)), tot = Array.from({ length: n }, (_, i) => series.reduce((a, s) => a + (s.v[i] || 0), 0));
  const max = Math.max(1e-9, ...tot);
  if (!series.length || !tot.some(v => v > 0)) { g.fillStyle = x.muted; g.fillText(t('noch keine Anfragen im Fenster'), 8, h / 2); return; }
  const X = i => 1 + (i / (n - 1)) * (w - 2), Y = v => h - 2 - (v / max) * (h - 16);
  const acc = new Array(n).fill(0);
  for (const s of series) {
    const lo = acc.slice();
    for (let i = 0; i < n; i++) acc[i] += s.v[i] || 0;
    g.beginPath(); for (let i = 0; i < n; i++) g.lineTo(X(i), Y(acc[i])); for (let i = n - 1; i >= 0; i--) g.lineTo(X(i), Y(lo[i]));
    g.closePath(); g.fillStyle = s.c + 'cc'; g.fill();
  }
  g.fillStyle = x.muted; g.fillText(fmtN(max) + ' /min', 2, 10);
}
// Draws the canvases of the current view; cv() skips those that are not on the page.
function drawCharts() {
  if (!D.state) return;
  const st = D.state, nodes = nodeNames(), col = i => PAL[i % PAL.length];
  spark('#sp-ov-rpm', [{ v: LIVE.rpm, c: PAL[0] }], { fill: true });
  spark('#sp-ov-err', [{ v: LIVE.err, c: PAL[4] }], { fill: true, max: 5, unit: ' %' });
  if (ROUTE.view !== 'traffic') return;
  spark('#sp-rpm', [{ v: LIVE.rpm, c: PAL[0] }], { fill: true });
  spark('#sp-tps', [{ v: LIVE.tps, c: PAL[1] }], { fill: true });
  spark('#sp-err', [{ v: LIVE.err, c: PAL[4] }], { fill: true, max: 5, unit: ' %' });
  spark('#sp-gpu', nodes.map((n, i) => ({ v: LIVE.gpu[n] || [], c: col(i) })), { max: 100 });
  spark('#sp-vram', nodes.map((n, i) => ({ v: LIVE.vram[n] || [], c: col(i) })), { max: Math.max(1, ...nodes.map(n => st.nodes[n].vram_total_gib || 0)) });
  spark('#sp-inflight', [{ v: LIVE.inflight, c: PAL[0] }, { v: LIVE.waiting, c: PAL[2] }]);
  const days = Object.entries((D.usage || {}).days || {}).sort();
  bars('#ch-days', days.map(([d]) => d.slice(8) + '.' + d.slice(5, 7)), [{ v: days.map(([, d]) => (d.requests || 0) - (d.errors || 0)), c: PAL[0] }, { v: days.map(([, d]) => d.errors || 0), c: PAL[4] }],
       { line: { v: days.map(([, d]) => ((d.prompt_tokens || 0) + (d.completion_tokens || 0)) / 1000), c: PAL[2] } });
  const bk = {};
  for (const s of (METRICS && METRICS.skirnir_request_duration_seconds_bucket) || []) bk[s.l.le] = (bk[s.l.le] || 0) + s.v;
  const les = Object.keys(bk).filter(k => k !== '+Inf').sort((a, b) => Number(a) - Number(b));
  let prev = 0;
  const per = les.map(le => { const c = bk[le] - prev; prev = bk[le]; return c; });
  if (les.length) per.push((bk['+Inf'] ?? prev) - prev);
  bars('#ch-dur', les.length ? [...les.map(l => '≤' + l), '>' + les[les.length - 1]] : [], [{ v: per, c: PAL[3] }]);
  donut('#ch-node', groupBy('skirnir_requests_total', 'node'));
  donut('#ch-role', groupBy('skirnir_requests_total', 'role'));
  donut('#ch-client', groupBy('skirnir_requests_total', 'client'));
  hbars('#ch-tps', ((METRICS && METRICS.skirnir_perf_gen_tps) || []).filter(s => s.v > 0).sort((a, b) => b.v - a.v).slice(0, 8).map((s, i) => ({ label: `${s.l.model} @ ${s.l.node}`, v: s.v, c: col(i) })));
  const active = activeModels();
  if (active.length) stacked('#ch-models', active.map(([, v], i) => ({ v, c: col(i) })));
  donut('#ch-model-share', groupBy('skirnir_requests_total', 'model'));
  donut('#ch-model-tokens', groupBy('skirnir_tokens_total', 'model', l => l.kind === 'completion'));
}

// ---- theme: Auto follows the system, Light and Dark are kept in the browser ----
const THEMES = ['auto', 'light', 'dark'];
const THEME_LABEL = { auto: 'Auto', light: 'Hell', dark: 'Dunkel' };
let THEME = 'auto';
try { THEME = localStorage.getItem('skirnir.theme') || 'auto'; } catch { /* boundary: storage may be blocked */ }
function applyTheme() {
  if (!THEMES.includes(THEME)) THEME = 'auto';
  if (THEME === 'auto') document.documentElement.removeAttribute('data-theme'); else document.documentElement.setAttribute('data-theme', THEME);
  const b = $('#theme');
  b.textContent = t(THEME_LABEL[THEME]);
  b.setAttribute('aria-label', t('Farbschema: {v} (wechseln)', { v: t(THEME_LABEL[THEME]) }));
}
function cycleTheme() {
  THEME = THEMES[(THEMES.indexOf(THEME) + 1) % THEMES.length];
  try { localStorage.setItem('skirnir.theme', THEME); } catch { /* boundary: storage may be blocked */ }
  applyTheme();
  drawCharts();
}
window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => drawCharts());
window.addEventListener('resize', () => drawCharts());
function skipToMain() { const t1 = $('#view h1'); if (t1) t1.focus(); else $('#main').focus(); }

// ---- UI actions (ADR-0128): an element names its action in data-click, data-change or data-input (h() writes them from
// click/change/input) and its arguments in data-args (JSON array) or data-arg (one string, static markup); el is the
// element. VALUE holds the conversions applied to el.value / el.checked.
const VALUE = {
  text: el => el.value,
  num: el => +el.value,
  checked: el => el.checked,
  textOrNull: el => el.value === '' ? null : el.value,
  numOrNull: el => el.value === '' ? null : +el.value,
  boolOrNull: el => el.value === '' ? null : el.value === 'true',
  flagOrNull: el => el.value === '' ? null : el.value === '1',
  numIfSet: el => el.value ? +el.value : null,
};
const conv = (name, el) => Object.hasOwn(VALUE, name) ? VALUE[name](el) : el.value;
const ACTIONS = {
  setLang: (el, lang) => setLang(lang),
  cycleTheme: () => cycleTheme(),
  skipToMain: () => skipToMain(),
  closeNotice: el => el.closest('.notice').remove(),
  save: () => save(),
  discard: () => discard(),
  field: (el, form, key, c) => { FORMS[form][key] = conv(c, el); if (form === 'set') render(); },
  tryIt: () => tryIt(),
  loadTest: () => loadTest(),
  addRole: () => addRole(),
  delRole: (el, rname) => delRole(rname),
  exposeConcrete: el => { CFG.expose_concrete_models = el.checked; render(); },
  roleField: (el, rname, field, c) => { CFG.roles[rname][field] = conv(c, el); render(); },
  tierField: (el, rname, i, field, c) => { CFG.roles[rname].tiers[i][field] = conv(c, el); render(); },
  moveTier: (el, rname, i, d) => moveTier(rname, i, d),
  delTier: (el, rname, i) => { CFG.roles[rname].tiers.splice(i, 1); render(); },
  addTier: (el, rname) => { CFG.roles[rname].tiers.push(newTier()); render(); },
  expAdd: (el, rname, kind) => { CFG.roles[rname][kind] = { model: allModels()[0], num_ctx: 8192, percent: 10 }; render(); },
  expField: (el, rname, kind, field, c) => { CFG.roles[rname][kind][field] = conv(c, el); render(); },
  expDel: (el, rname, kind) => { CFG.roles[rname][kind] = null; render(); },
  addClient: () => addClient(),
  delClient: (el, name) => delClient(name),
  rotateToken: (el, name) => rotateToken(name),
  copyToken: (el, name) => copyToken(name),
  modelField: (el, m, k) => modelField(m, k, el.value),
  addCloudModel: () => addCloudModel(),
  delCloudModel: (el, m) => delCloudModel(m),
  measure: (el, m) => measure(m),
  bench: (el, m) => bench(m),
  setDecN: el => { DEC.n = Number(el.value) || 50; try { localStorage.setItem('skirnir.decN', String(DEC.n)); } catch { /* boundary: storage */ } schedule(0); },
  decEvents: el => { DEC.events = el.checked; setDecQuery(); render(); },
  decFilter: el => { DEC.q = el.value; setDecQuery(); render(); },
  setChange: (el, path, c) => setChange(path, conv(c, el)),
  listToggle: (el, path, item) => listToggle(path, item, el.checked),
  resetSetting: (el, path) => setChange(path, null),
  nodeApprove: (el, fp, name) => nodeApprove(fp, name),
  nodeRevoke: (el, fp, name) => nodeRevoke(fp, name),
  nodeDel: (el, fp, name) => nodeDel(fp, name),
  nodePolicy: (el, fp, field, c) => nodePolicy(fp, { [field]: conv(c, el) }),
  nodeUpdate: (el, fp, v, name) => nodeUpdate(fp, v, name),
  nodeOllamaUpdate: (el, fp, v, name) => nodeOllamaUpdate(fp, v, name),
  ollamaCheck: () => ollamaCheck(),
};
// One listener per event type, in the capture phase on the document: it walks the event's path from the target upwards and
// runs each named action. The path is fixed when the event starts, so an action that re-renders does not cut it short.
for (const type of ['click', 'change', 'input']) {
  document.addEventListener(type, ev => {
    for (const el of ev.composedPath()) {
      if (!(el instanceof HTMLElement) || !el.dataset[type]) continue;
      const name = el.dataset[type];
      // Only the actions listed above: a name such as "constructor" must not reach what objects inherit.
      if (!Object.hasOwn(ACTIONS, name)) { console.error(`unknown UI action: ${name}`); continue; }
      const action = ACTIONS[name];
      action(el, ...(el.dataset.args !== undefined ? JSON.parse(el.dataset.args) : el.dataset.arg !== undefined ? [el.dataset.arg] : []));
    }
  }, true);
}

translateDom();
applyTheme();
onRoute();
schedule(0);
