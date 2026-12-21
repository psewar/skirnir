# Referenz

**Deutsch** · [English](reference.md) · [README](../README.de.md)

## Schnittstellen

| Port | Was | Wer |
|---|---|---|
| **11434** | Ollama-API: `GET /api/tags`, `/api/ps`, `/api/version`, `POST /api/show`; Inferenz `POST /api/chat`, `/api/generate`, `/api/embed`, `/api/embeddings` (Streaming wird durchgereicht, `model` in der Antwort trägt den Rollennamen). `/api/pull`, `push`, `create`, `copy`, `delete` → 403. TLS mit dem eigenen Zertifikat, wenn `api_tls: true` (Standard `false`). | Clients |
| **11434 `/v1`** | OpenAI-kompatibel: `GET /v1/models`, `POST /v1/chat/completions` (SSE-Streaming, `tools`, `response_format`, Stufen von `reasoning_effort`), `/v1/completions`, `/v1/embeddings`. Der Router übersetzt selbst nach `/api/chat`, damit Rollen, Kontextstufen und `keep_alive` gelten – Ollamas eigenes `/v1` kennt weder `num_ctx` noch `keep_alive`. `reasoning_effort` (`none`, `minimal` … `xhigh`) erreicht das Modell als Stufe; ein anderer Wert ist 400 ([Denkstufen](clients.de.md#denkstufen), ADR-0166). | OpenAI-Clients |
| **11434 `/v1/messages`** | Anthropic-Messages-API: `POST /v1/messages` (streamend und nicht), `POST /v1/messages/count_tokens`; `GET /v1/models` antwortet in Anthropic-Form, wenn die Anfrage `anthropic-version` trägt. Übersetzung auf `/api/chat` wie bei `/v1`, siehe [Anthropic-Clients](clients.de.md#anthropic-clients-claude-code). | Claude Code, Anthropic-SDKs |
| **11434 `/v1/responses`** | Responses-API von OpenAI, vorgegeben aus (`router.responses.enabled`, gelesen beim Start; Router 0.68.0, [ADR-0189](adr/0189-the-router-speaks-a-stateless-subset-of-the-openai-responses-api.md)): `POST /v1/responses` (streamend und nicht), zustandslos. `previous_response_id`, `conversation`, `background: true`, gespeicherte Prompts, Eintragsverweise und jedes Werkzeug außer einer Funktion → 400 mit `error.code` und `error.param`; Pfade unter `/v1/responses/` → 404. Übersetzung auf `/api/chat` wie bei `/v1`, siehe [Clients der Responses-API](clients.de.md#clients-der-responses-api-codex-cli). | Codex CLI, OpenAI-SDKs (`responses.create`), Agenten-Frameworks |
| **11434 `/rerank`, `/info`** | Optionales TEI-kompatibles Reranking auf einem GPU-Knoten durch den Agent-Tunnel (standardmäßig aus, Client-Recht `rerank`), siehe [Rerank-Endpunkt](#optionaler-rerank-endpunkt). | Gedächtnisdienste |
| **`router.services.<name>.listen`** | Optionaler Wyoming-Listener je Sprachdienst (STT, TTS), bedient von Engines auf den Knoten durch den Agent-Tunnel; ohne `router.services` kein Listener, nur die Adressen aus `allow`, siehe [Sprachdienste](#optionale-sprachdienste-wyoming). | Home Assistant |
| **11434 `/v1/skirnir/…`** | Optionale Sitzungs- und Gedächtnis-APIs, standardmäßig aus ([unten](#optionaler-persistenter-session-speicher)); das Gedächtnis als MCP-Werkzeuge unter `/v1/skirnir/mcp` ([clients.de.md](clients.de.md#mcp-clients-gedächtnis-werkzeuge), [ADR-0188](adr/0188-agents-reach-the-memory-through-an-mcp-endpoint-on-the-api-port.md)). | Agenten-Frameworks, MCP-Clients |
| **11435** | Web-UI (`/`), `GET /admin/state`, `GET/PUT /admin/config`, `GET /admin/roles` (Rolle → Modell@Kontext, nur lesend, [ADR-0147](adr/0147-a-read-only-admin-endpoint-lists-each-role-as-model-at-context.md)), `POST /admin/try`, `/admin/loadtest`, `/admin/measure`, `/admin/bench`, `/admin/decide`, `GET /admin/decision`, `/admin/usage`, `/admin/ha`, `/admin/problems` (aktive Probleme als Einträge, [operations.de.md](operations.de.md#probleme)), `/admin/nodes` (`POST`/`DELETE /admin/nodes/{fp}/quiet`: Messruhe für einen Knoten, bis zu einer Zeit kein Entladen und kein Vorwärmen, [ADR-0061](adr/0061-quiet-a-single-node-for-a-measurement.md); `POST /admin/nodes/{fp}/unload`: alles auf einem Knoten entladen und antworten, sobald sein Agent den Speicher von Ollamas Runnern frei meldet, [operations.de.md](operations.de.md#einen-knoten-vor-einem-großen-auftrag-entladen), [ADR-0149](adr/0149-an-admin-unload-answers-once-the-runner-memory-is-released.md)), `/admin/clients` (`POST`/`DELETE /admin/clients/{name}/temporary-grant`: konkrete Modelle für einen Client bis zu einer Zeit, mit der Messruhe der gemessenen Knoten, [configuration.de.md](configuration.de.md#befristete-freigaben-für-ein-messfenster), [ADR-0173](adr/0173-a-client-gets-a-temporary-grant-of-concrete-models-with-the-measuring-quiet.md)), `GET /metrics`. Basic Auth (PBKDF2-Hashes in der Konfiguration, geprüftes Paar 10 min gecacht). Jede Nicht-GET-Anfrage an `/admin/*` braucht zusätzlich den Header `X-Skirnir-UI: 1` (CSRF-Schutz, [ADR-0042](adr/0042-admin-writes-require-a-custom-header.md); die Web-UI sendet ihn). Standard-Listener `127.0.0.1:11435`; für entfernte Agenten und Browser `control_listen` setzen ([ADR-0040](adr/0040-authentication-fails-closed-control-port-on-loopback-by-default.md)). Ohne `control_auth.users` antwortet der Port mit 503, auch über Loopback; unangemeldeter Loopback-Zugriff nur mit `control_auth.allow_unauthenticated_loopback: true` für die Entwicklung ([ADR-0053](adr/0053-control-port-requires-users-even-on-loopback.md)). TLS mit `control_tls`. Mit `router.admin_networks` erreichen nur die eingetragenen Netze diesen Teil, `/v1/` bleibt für die Agenten offen ([ADR-0143](adr/0143-the-admin-part-of-the-control-port-answers-only-configured-networks.md)). | Browser, Skripte, Prometheus |
| **11435 `/v1/tunnel`** | WebSocket vom Agenten: Anmeldung mit Ed25519-Signatur auf eine Challenge, Heartbeat, Konfigurationspaket, alle Ollama-Aufrufe als multiplexte Streams (REQ/RESP/DATA/END/ERR/CANCEL). Spezifiziert in [protocol.de.md](protocol.de.md) mit JSON-Schemas in `docs/protocol/`. | Agent → Router |
| MQTT 8883 | Discovery und Zustände für Home Assistant (TLS, Passwort aus `secrets.env`). | Router → Broker |

Anfragen dürfen 600 s dauern (`request_timeout_s`). Bricht der Client ab, schließt der Router die Upstream-Antwort, der Tunnel
schickt CANCEL, der Agent beendet die Ollama-Anfrage. Der Inferenz-Port nutzt TCP-Keepalive (erste Probe nach 60 s Stille, dann
alle 15 s, nach 4 ohne Antwort tot): Eine Anfrage ohne Stream kann minutenlang ohne ein Byte laufen, und irgendwo auf dem Weg zum
Client verfällt der Verbindungszustand sonst still. Die Proben halten ihn frisch und lassen eine tote Verbindung als Fehler auffallen.

**Kostenfelder** (Router 0.37.0, [ADR-0105](adr/0105-currency-neutral-cost-keys.md)): Beträge stehen in der Währung der
Katalogpreise, die `router.cloud.currency` nennt; der Router rechnet nie um. Feld- und Metriknamen behalten ihre historische
Endung `_chf`: `spend_month_chf`, `budget_month_chf` und `currency` je Anbieter in `/admin/state` (`cloud`), `cost_chf` in
`/admin/usage`, `skirnir_cloud_spend_month_chf`, `skirnir_cloud_budget_month_chf` und `skirnir_cloud_cost_chf_total` in
`/metrics`, dazu `skirnir_cloud_currency_info{currency="CHF"} 1`. Katalogeinträge in `GET /admin/config` (`models`) und
`/admin/state` (`catalog_effective`) tragen den Preis als `price_per_m` und mit demselben Wert als `price_chf_per_m`.
`PUT /admin/config` nimmt beide Preisnamen und beide Pfade der Budget-Einstellung an.

**Benchmark** (`POST /admin/bench`, [ADR-0106](adr/0106-language-dependent-defaults-live-in-the-configuration.md)): ein
Aufwärmlauf und zwei Messläufe mit `router.benchmark.prompt`, 200 Tokens, Temperatur 0. Jedes Ergebnis in `/admin/state`
(`perf.<modell>@<knoten>.bench`) nennt `prompt_id`, die ersten 12 Hex-Ziffern des SHA-256 des Prompts; ein Ergebnis ohne sie
lief mit dem Standard-Prompt. Tokens pro Sekunde hängen von der Sprache von Prompt und Antwort ab, vergleiche also nur
Ergebnisse mit derselben `prompt_id`.

**Messung** (`POST /admin/measure` mit `{model, node?, contexts?}`, [ADR-0146](adr/0146-a-measurement-takes-the-contexts-the-caller-names.md)): Auf einem Knoten, der
GPU-Werte meldet, lädt der Router das Modell bei jedem Kontext allein und schreibt den echten Verbrauch (nvidia-smi) in den
Katalog (`vram_real_gib`), bei 8k, 32k, jedem Kontext, mit dem eine Rolle es lädt, und den optionalen `contexts` (1 bis
6 verschiedene ganze Zahlen von 2048 bis 1048576). So wird ein Kandidat dort gemessen, wo eine Rolle ihn betriebe, ohne
vorübergehende Rolle. Die Antwort nennt die Kontexte. Ein Knoten ohne GPU-Werte wird nur über `/api/ps` bei 8k und 32k
gemessen; mit `contexts` wird er abgelehnt (409).

Messung und Benchmark sprechen die API von Ollama. Sie laufen darum nur dort, wo ein Knoten das Modell mit Ollama
bedient ([ADR-0170](adr/0170-measuring-and-benchmarking-refuse-models-of-openai-compatible-servers.md), Router 0.55.1).
Ein Modell, das nur ein OpenAI-kompatibler Server hat, wird mit **409** und `reason: "openai_upstream"` abgelehnt, die
Namen stehen in `nodes`. Das geschieht, bevor etwas entladen wird. Es gilt auch für die Modelle des angehaltenen Servers,
solange das Standby-Ollama bedient. Hat auch ein Ollama-Knoten das Modell, laufen Messung und Benchmark dort, auch wenn
ein Server-Knoten die größere Karte hat. Wer in `node` einen Server-Knoten nennt, bekommt dieselbe 409 mit
`reason: "openai_upstream"`, auch wenn ein Ollama-Knoten das Modell hat. Solange auf einem Knoten mit angehaltenem
Server eine Messung oder ein Benchmark läuft, gibt der Router diesen Server nicht frei: Eine Anfrage für das Modell des
Servers geht an einen anderen Knoten oder bekommt 503 mit dem Grund-Code `node_measuring` und `Retry-After` 60 s. So
kann die Freigabe das Standby nicht unter dem Lauf anhalten (Router 0.62.0).

**Rollen** (`GET /admin/roles`, [ADR-0147](adr/0147-a-read-only-admin-endpoint-lists-each-role-as-model-at-context.md)): `{version, roles}`, wobei `roles` die Form von `roles` in
`GET /admin/config` hat, beschränkt auf `exposed_as` und je Stufe in Reihenfolge `model`, `num_ctx` und bei einer
Cloud-Stufe `cloud`. Keine Prompts oder anderen Einstellungen; ein Werkzeug, das die Rollen aus `/admin/config` liest,
wechselt durch eine andere URL.

## GPU-Schutz

Agent 0.7.0, [design/gpu-guard.md](../design/gpu-guard.md). Der Agent setzt ein Power-Limit von 80 % des Standardlimits (460 W
bei einer 575-W-Karte), geht nach 10 Minuten Dauer-Vollast für 5 Minuten auf 70 %, setzt nach Treiber-Resets nach, hebt nie über
den Standard und warnt bei Spannungsabfall am 16-Pin-Stecker, Speichertemperatur und Hardware-Drosselung. Standard an; die
Abwahl (`gpu_guard.enabled: false`) ist eine Entscheidung und wird deshalb als Problem gemeldet. Auf einem Knoten ohne GPU
(Agent 0.36.0, `gpu.probe`, ADR-0102) meldet der Schutz `not_applicable`; das ist kein Problem und deckelt den Knoten nicht. Das Limit zu setzen braucht
unter Windows das Konto LocalSystem. Der Router deckelt einen gedrosselten Knoten auf eine Anfrage, zieht Score ab und reicht
Probleme an Home Assistant (`modes.gpu_guard`, Policy je Knoten im Agenten-Register).

## Optionaler persistenter Session-Speicher

Die API `/v1/skirnir/sessions` kann explizit übermittelte Client-Ereignisse speichern. Sie ist **standardmäßig
deaktiviert**; bestehende Installationen benötigen weder Datenbank noch zusätzliche Abhängigkeiten. Aktivierung über
`router.session_store`, die URL des Stores aus der konfigurierten Umgebungsvariable und Freigabe von `session_projects` je
authentifiziertem Client. Die URL wählt die Engine (ADR-0114): `postgresql://...` für eine PostgreSQL-Datenbank
(`router/requirements-session.txt` installieren; `install.sh` erledigt das) oder `sqlite:///sessions.db` für eine Datei im
Zustandsordner auf einem einzelnen Host, ohne Datenbankserver und ohne zusätzliches Paket.

Unterstützt werden Session-Metadaten/Status, unveränderliche Nachrichten, idempotente Event-IDs, paginierter Verlauf,
versionierte Task-Checkpoints sowie explizite Session-Löschung. Die authentifizierte Client-Identität bestimmt den Owner; eine
Session-ID erteilt keine Berechtigung. Token-Zugangsdaten sind auch im observe-Modus erforderlich, IP-only-Zugriff ist
ausgeschlossen. `routing.session_id` bleibt ausschließlich Knoten-/Modell-Affinität. Inferenz und Streaming bleiben gleich.

`client-managed` speichert weiterhin nur explizite Ereignisse. Hermes verwaltet Compaction und Memory selbst.
[API, Konfiguration, Migration, Rollback und Tests (Englisch)](../design/session-store.md).

## Optionales Hindsight Memory

Ein standardmäßig deaktivierter Hindsight-REST-Adapter ergänzt gezielten Recall und bewusste asynchrone Retention, unabhängig
vom Session Store. Bestehende Clients bleiben unverändert. Service-URL, Token und stabiler Namespace-Schlüssel kommen aus der
Umgebung; Client-/Projekt-Policies vergeben getrennte Lese-/Schreibrechte.

Explizites `routing.memory` nutzt den bestehenden nativen/OpenAI-/Anthropic-Chatpfad. Erinnerungen werden begrenzt, mit
Quellen versehen und als nicht vertrauenswürdige User-Daten eingefügt. Cloud-Nutzung ist pro Memory-Projekt standardmäßig
gesperrt. Retention ist separat aus; unvollständige Streams, Tool-Workflows und erkannte sensible Inhalte werden
ausgeschlossen. Hermes mit eigenem Memory-Provider behält `memory.owner: client`, damit keine doppelte Verarbeitung erfolgt.
[Konfiguration, API und Grenzen (Englisch)](../design/hindsight-memory.md). Gedächtnis-Zustände in Antworten:
[troubleshooting.de.md](troubleshooting.de.md#gedächtnis-zustände).

Der Router spricht das Gedächtnis über eine Backend-Schnittstelle an; Hindsight ist ihr einziger Adapter
(`hindsight.backend: hindsight`, Vorgabe). Grants, Inhaltsfilter, Recall-Budgets, Outbox und Löschablauf gelten für jedes
Backend gleich, und das Hindsight-kompatible Gateway behält sein Format. Weitere Adapter (etwa mem0 oder pgvector) kämen
als Pull-Request mit denselben Vertragstests ([Backend-Schnittstelle](../design/hindsight-memory.md#backend-interface)).

CI prüft neue Zeilen auf gängige identifizierende Angaben und Secrets; die [Repository-Vorgaben](../AGENTS.md) verlangen
zusätzlich eine manuelle Datenschutzprüfung. Tests und Beispiele nutzen synthetische Daten. Echte Verbindungswerte und
Memory-Daten gehören nicht ins Repository.

## Optionaler verwalteter Session-Kontext

`router.context_manager` wird zusammen mit dem Session Store aktiviert. Explizit als `skirnir-managed` angelegte Sessions
speichern neue Nachrichten aus dem bestehenden Ollama-/OpenAI-/Anthropic-Chatpfad. Clients senden nur neue Nachrichten.
Modellabhängige Budgets und unveränderliche, extraktive Compaction-Versionen begrenzen den aktiven Kontext. Systemvorgaben,
Tool-Aufrufe und Ergebnisse bleiben exakt; Ziele und offene Arbeit werden in separaten Task-Checkpoints versioniert. Der
Rohverlauf bleibt über paginierte History und geschützte Suche verfügbar. Snapshots enthalten aktiven Kontext, Version und
Herkunft; laufende Prozesse und Tools werden nicht wiederhergestellt.

Standard bleibt aus; `client-managed` und zustandslose Weiterleitung behalten ihr Verhalten. Verwaltete Inferenz unterstützt
zunächst lokale Text-/Tool-Modelle. Passt geschützter Kontext nicht ins Zielfenster, wird die Anfrage abgewiesen. Erfolg wird
erst nach dauerhafter Speicherung der vollständigen Antwort gemeldet.
[Einrichtung, Delta-/Retry-Vertrag, Grenzen und Migration/Rollback (Englisch)](../design/managed-context.md).

## Optionales gemeinsames Gedächtnis und Agent-Übergaben

Serverseitig freigegebene Memory Scopes, eine persistente Outbox im Session-Store, signierte Agent-Übergaben und Session-Suche
erweitern das optionale Context Gateway. Neue Strategien, Tool-Reduktion, automatische Checkpoints und Aufbewahrungsregeln
bleiben standardmäßig aus. Private Bank-IDs und bestehende Inferenz-Clients bleiben kompatibel. Siehe
[Aktivierung, Hermes-Anbindung, API und Rollback](../design/shared-memory-interoperability.de.md).
MCP-Clients erreichen Recall, Retain und Share über `/v1/skirnir/mcp` mit ihren eigenen Grants; Einträge in einen
gemeinsamen Scope warten auf einen Prüfer, wo der Scope `review: true` hat ([clients.de.md](clients.de.md#mcp-clients-gedächtnis-werkzeuge)).
Ein Scope mit `kind: skills` teilt statt Fakten geprüfte Abläufe im Agent-Skills-Format (`SKILL.md`): Ein Schreiber
schlägt vor, ein anderer als Prüfer eingetragener Client gibt frei, und Leser listen und laden nur freigegebene Skills über
REST oder MCP ([geprüfte gemeinsame Skills](../design/shared-memory-interoperability.de.md#geprüfte-gemeinsame-skills)).

Betriebliche Verbesserungen: [Memory-Zuverlässigkeit, Recovery und echte Smoke-Tests](../design/memory-reliability.de.md).

## Optionaler Rerank-Endpunkt

`POST /rerank` auf dem Inferenz-Port spricht das TEI-Rerank-Protokoll und reicht die Anfrage durch den Agent-Tunnel an einen
Reranker-Dienst auf einem GPU-Knoten weiter (Agent-Route `rerank`, Gesundheit im Heartbeat gemeldet). Standardmäßig aus; ein
Client braucht das Recht `rerank: true` und darf an seiner Quelladresse erkannt werden. Kein WOL, keine Warteschlange, keine
Wiederholung: Kann kein Knoten reranken, antwortet der Router sofort mit `424 rerank_unavailable` und einem Grund, damit ein
Aufrufer mit eigenem CPU-Reranker ohne Verzögerung zurückfällt. Siehe [Konfiguration, Drahtformat und Gründe (Englisch)](../design/rerank.md).
Ein Reranker für Intel-iGPU, CPU oder NPU liegt in [rerank-server/](../rerank-server/).

## Optionale Sprachdienste (Wyoming)

Mit `router.services` bietet der Router Home Assistant Spracherkennung und Sprachausgabe über Wyoming an, ein Listener je
Dienst, bedient von Engines, die als Agent-Kinder auf den Knoten laufen (ADR-0184, ADR-0185). Ein Knoten bietet eine
Engine als Tunnel-Route an, die ihren Dienst meldet (`tunnel.routes[].service: {kind, compat}`, Agent 0.43.0); kein Knoten
braucht dafür eine eingehende Firewall-Regel. Der Router wählt je Äußerung oder Sprachausgabe den ersten nutzbaren
Knoten, weckt nie einen Knoten und weicht auf den nächsten Knoten mit gleichem `compat` aus: STT spielt die gepufferte
Äußerung erneut ab, TTS wiederholt höchstens den abgebrochenen Satz (mit `tts.sentence: hold` nichts) und kann einen
zweiten Knoten mitfragen, wenn der erste langsam ist (`tts.hedge_after_ms`). Kann kein Knoten bedienen, schließt der
Router die Verbindung sofort, und die Home-Assistant-Entität „<Name> verfügbar“ ist AUS, sodass der Ausweichweg des
Clients sofort greift. Jeder Listener nimmt nur die Netze aus `allow` an und begrenzt jede Größe, auch die Zeit, die ein Client zum Lesen
braucht; Wyoming hat weder Authentifizierung noch TLS, darum meldet der Lagebericht einen Listener auf einer
Netzadresse und ein `allow`, das weiter als ein /24 reicht (`speech_listener_on_network`, `speech_allow_broad`).
`tts.text` (Vorgabe `off`, dazu `de` und `ch-de`) schreibt Zahlen, Einheiten und Frankenbeträge um, bevor die Engine sie
bekommt. So liest eine deutsche Engine einen Dezimalpunkt nicht als Datum, und Abkürzungen wie `Fr.` beenden keinen Satz
(ADR-0220). Engines: `skirnir-stt`
(ein kleiner HTTP-Vertrag, den der STT-Dienst eines Knotens umsetzt) und `zonos3`. Siehe
[Konfiguration, Engines und Ausweichen (Englisch)](../design/speech-services.md).

## Optionaler OpenAI-kompatibler Knoten

Ein GPU-Knoten kann statt Ollama einen OpenAI-kompatiblen Inferenz-Server betreiben, zum Beispiel Strata, das ein großes
Mixture-of-Experts-Modell aus einer GPU plus Arbeitsspeicher bedient. Die Agent-Einstellung `tunnel.upstream_api: openai`
(Standard `ollama`) richtet den Tunnel auf diesen Server: Der Agent meldet dessen Modelle aus `/v1/models` und sagt es in
seinen Fakten. Der Router schickt Chat- und Generate-Anfragen dann als `/v1/chat/completions` durch den Tunnel, übersetzt
wie eine Cloud-Anfrage, sodass die Antwort jedes Client-Format erreicht, und lässt weg, was nur Ollama hat: kein
`/api/show` (Fähigkeiten kommen aus dem Katalog), kein Ollama-Update. Den Server als Agent-Kind (`children:`) betreiben
und das Ollama-Kind abschalten, denn beide brauchen die GPU. Sein Grafikspeicher zählt als eigener des Agenten, die
Busy-Erkennung behandelt ihn also wie ein geladenes Modell. Das Modell kommt mit `weights_gib` und seinen `capabilities` in
den Katalog und wie jedes lokale Modell in eine Rollen-Stufe. Embeddings gehen an `/v1/embeddings` (ein Server ohne diesen
Endpunkt wird dafür übersprungen), und verwaltete Session-Züge laufen wie auf einem Ollama-Knoten. Router 0.10.0, Agent 0.21.0.

**Denkstufen und Kontext** (Router 0.53.0, [ADR-0166](adr/0166-reasoning-levels-are-carried-through-the-router.md),
[ADR-0167](adr/0167-the-request-num-ctx-does-not-reach-an-openai-compatible-node.md),
[ADR-0168](adr/0168-an-openai-compatible-node-names-the-field-that-turns-thinking-off.md)): `think: false` geht als
`reasoning_effort: "none"` hinaus, wie seit Router 0.10.0, oder seit Router 0.54.0 als das Feld mit dem Wert, das
`think_off` des Modells nennt (für ein Chat-Template, das das Nachdenken über `chat_template_kwargs.enable_thinking`
schaltet). Eine Stufe (`low`, `high` …, aus einem nativen `think` oder
einem `reasoning_effort` über `/v1`) geht nur hinaus, wenn der Katalogeintrag des Modells sagt, dass der Server sie nimmt:
`think_levels` schickt sie als `reasoning_effort`, `think_budget` als Token-Budget unter einem benannten Feld wie
`chat_template_kwargs.thinking_budget` ([Konfiguration](configuration.de.md#denkstufen-je-modell)). Ohne sie denkt der
Server mit seiner Standardstufe, und `X-Skirnir-Think: true` in der Antwort sagt das. Was Strata über `none` hinaus nimmt,
ist nicht öffentlich dokumentiert; Stufen dafür erst nach einer Prüfung eintragen. Das `num_ctx` einer Anfrage wird nie
gesendet: Der Kontext des Servers steht beim Start fest (Strata meldet ihn als `meta.n_ctx` in `/v1/models`), also das
`num_ctx` der Stufe passend dazu eintragen.

**GPU freigeben fürs Spielen** (Router 0.11.0, Agent 0.22.0): Ein solcher Server kann sein Modell nicht entladen. Nennt
`tunnel.upstream_child` das Kind, das ihn betreibt, hält der Router den Server an, sobald der Knoten busy wird, und startet
ihn wieder, wenn der Knoten frei ist (dort, wo Ollama-Knoten vorgeladen werden) oder eine Anfrage das Modell braucht; diese
Anfrage wartet, bis das Modell geladen ist, höchstens drei Minuten. Der Agent meldet den Server als *angehalten* oder
*startend* statt als nicht erreichbar, und sein Home-Assistant-Gerät nimmt geladene Modelle und Grafikspeicher aus dieser
Meldung. Ohne `upstream_child` behält ein busy Knoten sein Modell und wird nur übersprungen.

**Welche Konfiguration der Server fährt** (Agent 0.40.0, Router 0.57.0,
[ADR-0172](adr/0172-the-agent-reports-a-declared-profile-of-its-openai-compatible-upstream.md)): Derselbe Server kann mit einem Experten-Budget oder mit allen
Experten laufen, mit anderem Kontext oder Cache-Typ, und keine Antwort sagt, womit. Mit `tunnel.upstream_profile` meldet der
Agent, was Sie angeben, und jede Antwort des Servers trägt es als `X-Skirnir-Upstream-Profile` ([Clients](clients.de.md)):

```yaml
tunnel:
  upstream_child: strata
  upstream_profile:                      # ohne den Block aus; {} = nur der Digest
    label: experts-12                    # Ihr Name für diese Konfiguration
    args:                                # Startargumente des Kindes, deren Werte gemeldet werden,
      --n-cpu-moe: number                #   je mit der Art ihres Werts
      --ctx-size|-c: number              #   beide Schreibweisen, gemeldet als --ctx-size
      --flash-attn: [on, off, auto]      #   nur einer dieser Werte
      --no-mmap: flag                    #   ohne Wert angegeben
    run_files: ['D:\models\strata\run.yaml']   # Inhalt zählt in den Digest, verlässt den Knoten nie
```

`args` ordnet bis zu 16 Namen (`-x` oder `--name`) die Art des Werts zu, den sie melden dürfen: `number` (`12`, `-1`,
`0.95`, höchstens 20 Zeichen), `flag` (ohne Wert angegeben) oder eine Liste von 1 bis 16 erlaubten Werten. Ein Name kann
die anderen Schreibweisen desselben Arguments aufführen, die der Server annimmt, getrennt durch `|` (`--ctx-size|-c`);
gemeldet wird der Wert unter der ersten. Der Agent liest die Werte aus den `args` des Kindes (`--name wert` oder
`--name=wert` unter jeder aufgeführten Schreibweise, der letzte zählt; `""` = der Schalter ist gesetzt, `null` = unter
keiner der aufgeführten Schreibweisen angegeben, also jede Schreibweise aufführen, die Sie verwenden); nur ein Wert seiner
angegebenen Art verlässt den Knoten, ein kurzes Geheimnis unter einem harmlosen Namen also nur, wenn es eine Zahl mit
höchstens 20 Zeichen ist. `run_files` nimmt bis zu 8 absolute Pfade von Dateien mit höchstens 1 MiB. Sie werden bei jedem
Start des Servers gelesen: Fehlt eine, ist sie keine reguläre Datei oder größer, fehlt der Digest, bis sie wieder lesbar ist
(Log und `check-config` nennen den Grund); der Agent läuft in jedem Fall. Der Digest ist ein HMAC über Befehl, `cwd`,
Argumente, `env` des Kindes und diese Dateien, mit einem aus der Identität des Agenten abgeleiteten Geheimnis: Er ändert
sich mit jeder Änderung dieser Einstellungen, auch wenn Sie das Label vergessen, und verrät nichts. Er erfasst weder die
Umgebung, die das Kind vom Agenten (oder von LOCAL SERVICE) erbt, noch Dateien, die der Server liest, aber nicht aufgeführt
sind, etwa ein unter demselben Pfad ersetztes Modell: Variablen, die der Server liest (`LLAMA_ARG_*`, `VLLM_*`, ...), in
`env` des Kindes setzen und das Modell im Label nennen, wenn es darauf ankommt. **Die Konfiguration lädt nicht**, wenn ein
Wert nicht seine angegebene Art hat (ein Wort nicht in der Liste, eine Zahl oder ein Wort ohne Wert, eine Zahl mit mehr als
20 Zeichen, ein Schalter mit Wert), wenn ein Label oder Wert länger als 64 Zeichen ist, etwas anderes als
`A-Z a-z 0-9 . _ , : + = * -` enthält (Schrägstrich, Backslash, Leerzeichen oder Anführungszeichen: ein Pfad, eine URL oder
Adresse) oder mehr als 24 Buchstaben und Ziffern am Stück (ein Schlüssel oder Token), oder wenn ein aufgeführter Name oder
eine Schreibweise ein Geheimnis, einen Pfad oder eine Adresse nennt (`--api-key`, `--hf-token`, `--host`, `--model-path`,
`--log-file`, ...): Das verließe den Knoten. Die Meldung nennt das Feld, nie den abgelehnten Wert. Einen solchen Namen
weglassen und das Wichtige im Label sagen. Sie lädt auch nicht, wenn der Block einen anderen Schlüssel als `label`, `args`
und `run_files` hat (ein vertippter Schlüssel bliebe sonst unbeachtet) oder eine Schreibweise zweimal aufgeführt ist. Eine
Option ohne Wert als `flag` angeben: Das Element danach ist dann das nächste Argument des Servers, nicht ihr Wert.

**Ersatz-Ollama während eines Spiels** (Router 0.12.0, Agent 0.23.0): Solange der Server angehalten ist, hat der Knoten
nichts anzubieten, nicht einmal ein kleines `busy_ok`-Modell wie das des Sprachassistenten. Mit `tunnel.upstream_fallback`
startet der Agent an seiner Stelle ein Ollama-Kind, sobald der Server gestoppt ist, und schickt die Anfragen des Tunnels
dorthin:

```yaml
tunnel:
  upstream: http://127.0.0.1:8080
  upstream_api: openai
  upstream_child: strata
  upstream_fallback:
    child: ollama                      # ein eingeschaltetes Ollama-Kind; der Agent hält es bis zum Anhalten gestoppt
    upstream: http://127.0.0.1:11434   # Standard
    max_ram_percent: 90                # Standard; 0 = keine RAM-Prüfung vor dem Start des Servers
```

Der Agent meldet die Modelle von Ollama (OLLAMA `serving: "ollama"`) zusammen mit denen des angehaltenen Servers, und der
Router behandelt den Knoten so lange als Ollama-Knoten: `busy_ok`-Modelle laufen während des Spiels, alles andere wird wie
üblich entladen. Eine Anfrage für das Modell des Servers oder das Vorladen, sobald der Knoten frei ist, gibt den Server
wieder frei; der Agent lässt laufende Antworten auf dem Ersatz fertig laufen (höchstens zwei Minuten), stoppt ihn und
startet erst dann den Server, sodass sich beide nie die Karte teilen. Seit Agent 0.38.0 ist der Ersatz das vom Agenten
verwaltete Ollama und bekommt die Ollama-Updates des Routers; der Tausch wartet auf einen laufenden Wechsel und geschieht,
solange der Ersatz angehalten ist, in dieser Lücke, ohne ihn zu starten (ADR-0158,
[operations.de.md](operations.de.md#ollama-updates)). Vorher blieb der Ersatz aussen vor, und der Knoten meldete
`ollama_managed: false`.

**Angehalten starten, RAM-Prüfung vor dem Start** (Agent 0.26.0, Router 0.17.0): Der Agent merkt sich die Modelle des
Servers und seinen RAM-Bedarf (siehe unten) in `<identity-Ordner>/upstream.json`. Mit dieser Datei startet er mit angehaltenem Server und laufendem Ersatz – ein Neustart
lädt den Server also nicht, nur damit der Router ihn wieder anhält; der Router gibt ihn frei, wenn er ihn will (Anfrage
für sein Modell, Vorladen, Fenster). Ohne die Datei (erster Start, neuer Server) startet der Server einmal wie bisher, und
der Agent lernt beides. Vor jedem Start prüft der Agent, dass belegter RAM plus dieser Bedarf `max_ram_percent` nicht
übersteigt; sonst bleibt der Server angehalten, und der OLLAMA-Frame trägt `upstream_blocked` (Grund `memory`, verfügbar,
gesamt, Bedarf, Grenze), bis wieder Platz ist. Der Router bietet dann keinen Freigabe-Kandidaten an und antwortet mit
`memory_pressure` samt diesen Zahlen; Vorladen und Fenster senden so lange keine Freigabe.

**Was der RAM-Bedarf ist** (Agent 0.35.1, ADR-0092): der größere von zwei Messwerten, plus 10 %. Der eine ist das
höchste private Working Set des Prozessbaums des Servers (seine privaten Seiten im RAM, einschließlich des für die GPU
festgehaltenen Speichers), alle 30 s während er läuft und noch einmal vor dem Anhalten gemessen (nur unter Windows, wo
der Agent den Baum auflistet). Dateiseiten, die der Server gelesen hat, etwa Teile seiner Expertendatei unter einem
RAM-Budget, zählen nicht: Das System holt sie sich bei Bedarf zurück. Der andere ist der RAM, der frei wird, wenn das
Anhalten den Server stoppt, ohne den Teil, der in den Dateicache ging, gelesen gleich nach dem Ende seines Prozessbaums
und noch einmal zwei Sekunden später; er erfasst auch Seiten, die ein Treiber für den Server außerhalb seines Working
Sets hielt. Der Bedarf wächst nur, solange die Startkonfiguration des Servers (Befehl, Arbeitsordner, Argumente,
Umgebung) gleich bleibt, denn der Speicher wächst über Stunden, und ein kurzer Lauf würde ihn sonst senken; eine geänderte
Konfiguration, etwa ein anderes RAM-Budget, lässt den Bedarf neu lernen. Ein anders gemessener Bedarf wird beim ersten
Start von 0.35.1 verworfen, und der nächste Lauf wird neu gemessen, bis dahin ohne RAM-Prüfung: Bis Agent 0.34.x war es
der höchste private Speicher (Commit), der auch reservierten Speicher zählt, der nie im RAM liegt, und in 0.35.0 das ganze
Working Set, das auch die Dateiseiten zählt. Die Datei hält fest, wie der Bedarf zustande kam:

| Feld | Bedeutung |
|---|---|
| `need_bytes` | was die RAM-Prüfung verwendet; 0 = noch nicht gelernt, keine Prüfung |
| `measure` | `private`; fehlt (Commit) oder `resident` (Working Set) = Maß eines älteren Agenten, verworfen |
| `config` | Fingerabdruck der Startkonfiguration des Servers beim Lernen |
| `peak_private_working_set_bytes` | höchstes privates Working Set des Prozessbaums |
| `released_bytes` | größter RAM, der beim Stoppen des Servers frei wurde, ohne den Dateicache |
| `peak_working_set_bytes` | höchstes ganzes Working Set, nur zum Vergleich |
| `released_to_cache_bytes` | Dateicache, der bei diesem Stoppen wuchs, nur zum Vergleich |
| `peak_commit_bytes` | höchster privater Speicher (Commit), nur zum Vergleich |

Jedes Anhalten protokolliert diese Werte (`upstream: run of <child> ended - peak private working set ..., released at the
stop ... (plus ... into the file cache); for comparison peak working set ..., peak commit ...; RAM need ...`). Während der
Server seine Expertendatei liest, kann der belegte RAM über `max_ram_percent` steigen: Die Prüfung begrenzt den
Speicher, den das System nicht zurückholen kann, nicht die als belegt angezeigten Dateiseiten. Eine Änderung, die die
Startkonfiguration nicht zeigt, etwa ein ausgetauschtes Modell hinter derselben Befehlszeile, behält den höheren Bedarf;
`upstream.json` löschen, damit er neu gelernt wird. Unter Linux ergibt allein der beim Stoppen frei gewordene RAM den
Bedarf (der Anstieg von `MemAvailable`, der den Seitencache auslässt).

**Für eine Anfrage auf den Ersatz umschalten** (Router 0.15.0, Agent 0.25.0): Der Agent meldet die Modelle des Ersatzes auch,
solange dieser gestoppt ist (Heartbeat `standby_models`, gelesen aus seinem Modellspeicher `OLLAMA_MODELS/manifests`). Eine
Anfrage, deren Modell nur der Ersatz hat, darf dann den Server anhalten, als konkretes Modell oder als Rollen-Stufe: Der Knoten
ist ein kalter Kandidat mit dem Abzug `modes.score.switch` (Standard 60), sodass jeder Knoten gewinnt, der das Modell ohne
Umschalten hat. Die Anfrage wartet, bis der Ersatz bedient, höchstens drei Minuten, und läuft dann als gewöhnliche
Ollama-Anfrage. Strata kommt auf dem bekannten Weg zurück: mit der nächsten Anfrage für sein Modell oder über die
Residenz-Prüfung, sobald das Modell des Ersatzes `residency_idle_s` lang ungenutzt war. Die UI markiert solche Modelle in
ihren Modelllisten mit ↻ und Modelle, die kein Knoten bedienen kann, mit ✕.
Das Anhalten stoppt den Server sofort, darum wartet eine umschaltende Anfrage seit Router 0.16.4 zuerst, bis auf dem Server
keine Antwort mehr läuft (die Tool-Aufrufe eines Agenten lassen solche Lücken), höchstens so lange wie das Wartebudget ihrer
Priorität (`modes.admission`). Kommt keine Lücke, bekommt sie 503 mit dem Grund-Code `server_busy` und `Retry-After` 30 s.
Seit Router 0.59.0 ([ADR-0174](adr/0174-no-hold-while-the-openai-compatible-server-is-starting.md)) hält der Router einen
Server auch nicht an, solange der Agent ihn als startend meldet und keines seiner Modelle auflistet. Bis zur ersten Antwort
des Servers kennt der Agent dessen Modelle womöglich nicht. Ein dann angehaltener Server würde keine auflisten, und keine
Anfrage könnte ihn wieder freigeben. Das passiert beim ersten Start eines Agenten, bevor er `upstream.json` geschrieben
hat. Ein Start nach einer Freigabe listet die Modelle weiter auf und wird wie bisher angehalten. Eine umschaltende Anfrage wartet,
bis der Server antwortet, im selben Wartebudget. Läuft das Budget vorher ab, bekommt sie 503 mit dem Grund-Code
`server_starting` und `Retry-After` 30 s. Im Journal steht das Warten als `wait_server_start`.

**Nur im Fenster oder auf Anfrage** (Router 0.16.0, `modes.upstream_window`, standardmäßig aus): Ein solcher Server belegt
den größten Teil der Karte. Mit eingeschaltetem Fenster hält der Router ihn für die eingestellten Stunden, zum Beispiel 01:00
bis 07:00 für unbeaufsichtigte Aufgaben in der Nacht. Tagsüber bedient das Ersatz-Ollama und wird wie jeder Ollama-Knoten
vorgewärmt.

- Außerhalb des Fensters startet eine Anfrage für das Modell des Servers, etwa über eine eigene Rolle, ihn trotzdem.
- Außerhalb des Fensters wird ein Server, der `idle_hold_s` (Standard 900 s) lang ungenutzt war, wieder angehalten. Vorwärmen,
  Residenz und das Ende eines Spiels holen ihn nicht mehr zurück. Es zählt die Meldung des Agenten, dass der Server
  antwortet, nicht der letzte Befehl des Routers (Router 0.29.1): Ein Agent, der ohne `upstream.json` neu startete, startet
  den Server einmal, um ihn kennenzulernen, und der Router hält ihn nach `idle_hold_s` wieder an, obwohl sein letzter
  Befehl schon ein Anhalten war. Ein Anhalten gilt 60 s nach dem Senden als unterwegs.
- Innerhalb des Fensters wird ein angehaltener Server freigegeben, sobald der Knoten frei ist und der Ersatz ebenso lange
  ungenutzt war, damit eine bewusste Anfrage an den Ersatz in der Nacht nicht hin und her schaltet.

**llama-server im Router-Modus** (Router 0.66.0, Agent 0.44.0,
[ADR-0187](adr/0187-llama-server-in-router-mode-is-an-upstream-whose-models-the-router-loads-and-unloads.md)): Der
`llama-server` von llama.cpp, ohne Modell gestartet (kein `-m`; die Modelle kommen aus seinem Cache, `--models-dir` oder
`--models-preset`), arbeitet als eigener Router: Er führt in `/v1/models` jedes Modell, das er kennt, mit einem Status (`unloaded`, `loading`, `loaded`,
`sleeping`, ...) und lädt und entlädt einzelne Modelle auf Anfrage, jedes in einem eigenen Prozess. Mit
`tunnel.upstream_api: llama-server` behandelt der Agent ihn als OpenAI-kompatiblen Server, es gilt also alles oben
(Chat, Embeddings, Katalog, Denkstufen, Profil), und zusätzlich:

- Er meldet jedes aufgeführte Modell als installiert und nur die mit dem Status `loaded` als geladen.
- Solange der Server im Router-Modus antwortet (jedes aufgeführte Modell trägt einen Status), sagt sein OLLAMA-Frame das als
  Fakt `model_load_api: "llama-server"` ([Protokoll](protocol.de.md)). Ein mit `-m` gestarteter, ein angehaltener oder
  startender Server und das Ersatz-Ollama melden keinen solchen Fakt.
- Er leitet genau `POST /models/load` und `POST /models/unload` vom Router an diesen Server weiter, nie `/models` selbst
  (Herunterladen, Löschen), und an keine andere Art von Upstream.

Einen Knoten mit dem Fakt (die UI zeigt seinen Inferenzserver als „llama-server, lädt und entlädt Modelle einzeln“)
behandelt der Router wie einen Ollama-Knoten, statt ihn anzuhalten:

- Wird er belegt, entlädt der Router jedes geladene Modell, das kein `busy_ok`-Modell ist und keine laufende Anfrage hat,
  einzeln mit `POST /models/unload?wait=1`, das antwortet, sobald der Prozess des Modells beendet ist. Die `busy_ok`-Modelle
  bleiben geladen und bedienen während des Spiels, ohne Ersatz-Ollama. Ein Modell mit laufender Anfrage folgt bei der
  nächsten Prüfung (`unload_on_busy_interval_s`). Messruhe (ADR-0061) hält das an wie das Entladen bei Ollama.
- Ist er frei, lädt das Vorwärmen die Rang-1-Modelle der Rollen mit `POST /models/load`, eines nach dem anderen, im selben
  Budget wie auf einem Ollama-Knoten. Der Server meldet für seine Modelle die Größe 0, deshalb zählen `weights_gib` und
  `kv_gib_per_1k` aus dem Katalog: Die Modelle des Servers gehören in den Katalog, sonst zählen sie fast nichts. Anders
  als Ollama verdrängt der Server kein Modell, um ein anderes zu laden, deshalb zählen auch die Modelle gegen das Budget,
  die er neben den Rang-1-Modellen geladen hält.
- Eine Anfrage für ein nicht geladenes Modell lädt es mit `POST /models/load` und wartet, bis der Agent es als geladen
  meldet, höchstens drei Minuten; zwei Anfragen für dasselbe Modell teilen sich ein Laden.
- Das Admin-Entladen (`POST /admin/nodes/{fp}/unload`, [Betrieb](operations.de.md)) wirkt auf einem solchen Knoten.

Ohne den Fakt (ein Agent vor 0.44.0, `upstream_api: openai`, ein mit einem Modell gestarteter Server) behandelt der Router
den Knoten wie oben beschrieben, mit dem Anhalten. `tunnel.upstream_child` bleibt freiwillig: Damit wird ein angehaltener
Server wie bisher freigegeben, und Umschalten auf den Ersatz und Fenster wirken weiter. `--sleep-idle-seconds` von
llama-server und `busy_ok` arbeiten zusammen: Der Server gibt ungenutzte Modelle selbst frei, der Router entlädt bei
Spielbeginn die großen und lässt die `busy_ok`-Modelle geladen. Ein Modell, das der Server als schlafend führt, zählt als
nicht geladen: Das Vorwärmen lässt es schlafen, und eine Anfrage dafür geht an den Server, der es für diese Anfrage neu
lädt. Vor einem Laden fragt der Router den Server nach dem Status des Modells, weil der Server `/models/load` für ein Modell
ablehnt, dessen Prozess läuft (geladen, ladend oder schlafend). Läuft der Server als Agent-Kind, sind seine Modellprozesse die eigenen des Kinds: Unter Windows zählt ihr
Grafikspeicher zu dem der Agent-Kinder (`children_vram_mib`). Unter Linux misst der Agent den Grafikspeicher je Prozess für
kein Kind: Dort zählen die Modelle als fremder Speicher, wie bei jedem OpenAI-kompatiblen Server, und ein großes geladenes
Modell kann den Knoten belegt machen, worauf der Router es entlädt. Bis der Agent das unter Linux misst, lässt sich die
Belegt-Schwelle des Knotens für fremden Speicher (`busy_foreign_gib`) über das größte Modell heben, um den Preis, dass ein
kleineres Spiel nicht auffällt. Ein Server, der kein Agent-Kind ist, zählt auf jedem System als fremder Speicher.

## Grenzen und Nicht-Ziele

- Ein Router-Prozess, kein Cluster: Geteilter Zustand (Warteschlange, Breaker, Register) liegt im Speicher und in JSON-Dateien.
- Kein Inhaltsklassifikator für Datenklassen (sie sind Deklarationen; die optionale Inhaltsprüfung schützt nur Cloud-Stufen),
  kein Modell-Signing über Ollamas Digests hinaus, kein OpenTelemetry.
- Die Busy-Erkennung kennt unter Windows kein prozessgenaues VRAM (WDDM liefert `N/A`); sie rechnet mit Summen und gelernten
  Baselines und hat dafür Nachlauf- und Anspruchs-Mechanik gegen Phantomwerte.
- `/v1/embeddings` braucht ein Embedding-Modell auf dem Knoten; Chat-Modelle antworten dort mit 501, das reicht der Router durch.
- Die Deploy-Skripte (`deploy/deploy.py`) setzen LXC voraus; `router/install.sh` deckt Debian und Ubuntu ab.

## Performance

Gemessen ist der Router I/O-gebunden: rund 0,6 ms CPU je weitergeleiteter Anfrage im Messstand, etwa 10 ms je `/api/chat` in
Produktion gegenüber 200–300 ms im Modell. Ein Prozess mit einem Event-Loop reicht, weil die GPU-Knoten 2–4 Anfragen/s liefern
und die eigentliche Grenze `OLLAMA_NUM_PARALLEL` ist.

## Repo-Layout

| Pfad | Inhalt |
|---|---|
| `router/router.py`, `router/skirnir_router/` | Dienst: `app`, `config` (Schema), `proxy` (Ollama-API), `openai_api`, `anthropic_api`, `responses_api` (Responses-API von OpenAI, ADR-0189), `shape` (Antwortformate: nativ, OpenAI, Anthropic, Responses; ADR-0120), `request` (routing-Block), `scheduler`, `admission`, `nodes`, `poll` (Zustandsautomat, Prewarm), `registry` (Agenten-Register), `tunnel`, `auth`, `cloud`, `decision/` (Engines), `metrics`, `perf`, `ops` (Idempotency, Canary, Shadow, Manifest), `ha` (MQTT), `admin`, `settings` (UI-Allowlist), `toolcall_rescue` (Tool-Calls, die Ollamas Parser als Text verliert, werden zurückgeholt), `wol` (Magic Packet), `wakers` (offline Knoten wecken: `wol`, `http_webhook`), `posture`, `process_view` (was der laufende Router ändern könnte), `setup_init` (`--init`) |
| `router/ui.html`, `router/ui.js`, `router/ui.css`, `router/skirnir.png`, `router/favicon.png` | Web-UI (Seite, ihr Skript und ihre Styles, ADR-0128, ADR-0130) und Logo |
| `router/install.sh` | Router unter Debian/Ubuntu installieren oder aktualisieren |
| `router/config.minimal.yaml`, `router/config.example.yaml` | Minimale erste Konfiguration (Vorlage für `--init`) und volle Referenz |
| `router/*.service`, `*.timer`, `*.path`, `render-env.sh`, `render-env.conf.example` | systemd-Einheiten, Secrets-Renderer |
| `router/requirements.txt`, `router/requirements-session.txt` | Laufzeit-Abhängigkeiten (die zweite ergänzt den optionalen Session-Speicher) |
| `router/decision-tfidf.json` | trainiertes TF-IDF-Modell der Auto-Rolle |
| `agent/` | Agent für die GPU-Knoten (Go 1.27, Windows-Dienst / Linux-Binary), `Install-Service.ps1`, `Set-UpdateKey.cmd`, `sign.ps1`, eigenes README |
| `decision-eval/` | Datensatz-Generator (127 Vorlagen, 1216 Beispiele, Gruppen-Split; geprüft von `test/check_training_data.py`), Trainer für TF-IDF und Jevlike, Auswertung (Top-1, Kalibrierung, Ketten, wiederholte Aufteilungen), Ergebnisse |
| `decision-embed/` | Stufe 2 der Auto-Rolle: ONNX-Export, Kopf-Training, Dienst, Container |
| `decision-jevlike/` | Jevlike-Dienst (Prototyp, gemessen, nicht produktiv) |
| `rerank-server/` | Optionaler Cross-Encoder-Reranker mit TEI-Protokoll `/rerank` auf OpenVINO (Intel-iGPU, CPU, NPU), als Kind des Agenten für einen Gedächtnisdienst wie Hindsight; eigenes README |
| `deploy/` | `agent_keys.py` (Signierschlüssel und signierte Agent-Releases, eigenständig), `deploy.py` und `ops_env.py` (LXC-Deploy des Betreuers) |
| `design/` | Entwürfe: `routing-algorithm.md`, `roadmap.md` (Ausbaustufen und Entscheidungen), `decision-engine.md`, `gpu-guard.md`, Entwürfe zu Gedächtnis und Sitzungen; Logos (mit einem Bildmodell erzeugt, Metadaten entfernt) |
| `docs/` | Benutzerdokumentation (dieser Ordner, Englisch und Deutsch), `docs/adr/` (Architecture Decision Records, MADR 4.0, englisch, Verzeichnis in `docs/adr/README.md`), `docs/protocol/` (Schemas des Protokolls zwischen Router und Agent), `docs/security/` (Threat Model, Risikoregister, Reviews) |
| `test/` | Testsuite, Fakes, Dev-Umgebung, Messstand |
| `tools/` | Messskripte für den GPU-Schutz (Lasttest, Nachtlauf Stufe 2) |
| `monitoring/` | Prometheus + Grafana neben dem Router (Compose, Scrape-Konfiguration, provisioniertes Dashboard, Secret-Renderer, `deploy_ct.py`), eigenes README |
| `.github/workflows/ci.yml`, `CHANGELOG.md`, `SECURITY.md`, `AGENTS.md` | CI (Lint, Go vet/test, Windows-Cross-Build, Selbsttests; die End-to-End-Suite nächtlich), Release-Historie, Meldeweg für Sicherheitslücken, Entwicklungsablauf |
