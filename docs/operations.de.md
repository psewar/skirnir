# Betrieb

**Deutsch** · [English](operations.md) · [README](../README.de.md)

## Web-UI

![Startseite der Web-UI: Aufmerksamkeitsband, fünf Kennzahlen, Knotenkarten](../design/ui-uebersicht.png)

*Startseite in der lokalen Entwicklungsumgebung (`test/dev_env.py`) mit Fake-Knoten und synthetischem Verkehr. Die UI gibt es auf Englisch und Deutsch (Umschalter in der Kopfzeile).*

`https://<name>:11435/`, Anmeldung mit einem Benutzer aus `control_auth.users`. Eine Seite ([router/ui.html](../router/ui.html) mit ihrem Skript [router/ui.js](../router/ui.js) und ihren Styles [router/ui.css](../router/ui.css), kein Inline-Skript und kein Inline-Style),
ohne externe Bibliotheken, Schriften oder CDNs. Wie sie aufgebaut ist und warum: [design/control-ui.md](../design/control-ui.md)
und ADR-0163 bis ADR-0165.

Die **Startseite** beantwortet „Ist alles in Ordnung, und wenn nicht, wo greife ich ein?“: zuerst, was Aufmerksamkeit
braucht (aktive **Probleme**, kritische zuerst, in der Sprache der UI, [unten](#probleme), jedes verlinkt auf den Knoten,
Client, die Rolle, das Modell oder die Einstellung, um die es geht; Agenten, die auf Freigabe warten), sonst eine Zeile,
dass alles in Ordnung ist; dann fünf Kennzahlen (laufende und wartende Anfragen mit Anfragen/min und Tokens/s,
Fehleranteil der letzten 30 s und von heute, Cloud-Ausgaben im Monat gegen das Budget, offene und fehlgeschlagene
Agent- und Ollama-Updates, die Gedächtnis-Outbox), die Knotenkarten und die letzten Ereignisse.

Zehn Bereiche in der Kopfleiste, mit einem Zähler, wo etwas Aufmerksamkeit braucht:

- **Knoten** (`#nodes`, `#node/<name>`, `#updates`): eine Tabelle zum Vergleichen der Knoten (Zustand, GPU und VRAM,
  geladene Modelle, Anfragen, Agent), darüber die Agenten, die auf Freigabe warten; die Ansicht eines Knotens zeigt
  seinen Laufzeitzustand, VRAM aufgeteilt in Modelle, fremde Nutzung und frei, geladene Modelle (mit ihrer Aufteilung
  auf VRAM und RAM, wenn ein Teil im Arbeitsspeicher liegt), die Einstellungen des Ollama-Kindprozesses und Hinweise
  dazu, die Fakten des Agenten, die Policy je Knoten (WOL, Gewicht, Busy-Schwellen, GPU-Schutz, MQTT, Auto-Update),
  Widerrufen und Löschen; *Updates*: hinterlegte Agent-Version, Ollama-Versionsprüfung und Rollout je Knoten.
- **Rollen** (`#roles`, `#role/<name>`, `#try`): eine Tabelle der Rollen (Stufen, welche Stufe jetzt bedienen würde,
  Priorität, warm zuerst, Experimente); die Ansicht einer Rolle hält den Stufen-Editor mit Priorität, Canary, Shadow
  ([ADR-0186](adr/0186-the-node-role-and-model-lists-are-tables-and-an-object-is-edited-in-its-view.md)); **Ausprobieren** (Rolle oder
  Modell, num_ctx, execution, Datenklasse, Priorität, think) mit Knoten, Stufe, Grund, übersprungenen Stufen, Dauer
  aufgeteilt in Warteschlange / Modell / Router; **Lasttest** (n Anfragen mit Parallelität c, dazu Sonden mit
  `interactive`).
- **Clients** (`#clients`, `#client/<name>`): eine Tabelle zum Vergleichen der Clients (Identität, Rollen, Datenklasse,
  Cloud, Grenzen, Anfragen, zuletzt gesehen); in der Ansicht eines Clients wird sein Secret erzeugt und rotiert,
  und seine Quell-IPs, Rollen und Grenzen werden dort bearbeitet
  ([ADR-0178](adr/0178-the-client-list-is-a-table-and-a-client-is-edited-in-its-view.md)).
- **Modelle** (`#models`, `#model/<name>`): eine Katalogtabelle nur zum Lesen mit Gewichten, Kontext-Kosten,
  VRAM-Bedarf, Quelle, Tempo, Fähigkeiten, Knoten und Rollen; die Ansicht eines Modells zeigt, wo es läuft, und bietet
  Messen und Benchmark, für ein Cloud-Modell seine Preise und seinen Kontext.
- **Cloud** (`#cloud`): Anbieter, Ausgaben gegen Budget, Breaker, Obergrenzen der Datenklassen.
- **Verkehr** (`#traffic`): **Live-Grafiken** (Canvas aus `/metrics` und `/admin/usage`): Anfragen/min, Tokens/s, GPU und
  VRAM je Knoten, Tage-Verlauf, Latenz-Histogramm, Anteile nach Knoten/Rolle/Client, effektiv genutzte Modelle.
- **Entscheidungen** (`#decisions?q=...&events=1`): das Entscheidungs- und Ereignisprotokoll mit einem Filter, der in der
  Adresse bleibt.
- **Einstellungen** (`#settings`, `#settings/<gruppe>`): alles, was der Router zur Laufzeit liest (Allowlist in
  [settings.py](../router/skirnir_router/settings.py)), mit config.yaml-Wert, Markierung geänderter Werte und Rücksetzen.
- **System** (`#system`): Kontext-Gateway und Gedächtnis, Betrieb (Nutzung heute, Scheduler, Zulassung, Breaker), Build
  und Lieferkette, TLS und Client-Authentifizierung.

Jedes Objekt hat eine eigene Adresse im URL-Fragment, so öffnet ein Link in einem Chat oder Ticket genau diesen Knoten,
Client, diese Rolle, dieses Modell oder Problem (`#problem/<code>`). Die Adressen sind relativ und funktionieren auch
hinter einem Proxy-Präfix oder Basispfad. Lesezeichen der früheren Tabs (`#uebersicht`, `#agenten`, `#rollen`,
`#katalog`, `#einstellungen`) öffnen weiterhin den passenden Bereich.

Änderungen an Rollen, Client-Einstellungen, dem Modellkatalog und den Einstellungen sammelt **eine Leiste** am unteren
Rand (*Speichern & live schalten* oder *Verwerfen*, mit einer Zahl je Bereich); ein Wert, der auf den laufenden Stand
zurückgesetzt wird, zählt nicht mehr, und wer die Seite mit ungespeicherten Änderungen verlässt, wird vorher gefragt.
Einen Client anlegen oder löschen, ein Secret erneuern und Knoten-Aktionen wirken sofort. Was löscht, widerruft oder
ungültig macht, fragt vorher im eigenen Dialog der Seite und nennt die Folge. Farbschema Auto/Hell/Dunkel in der
Kopfzeile; die Seite funktioniert in Telefonbreite und mit der Tastatur (Sprunglink, sichtbarer Fokus); sie aktualisiert
sich alle 3 s, ohne Fokus oder Eingaben zu verlieren, und pausiert, solange der Tab verborgen ist. Der Browser behält vier
Vorlieben in `localStorage` (Sprache, letzter Bereich, Farbschema, Länge des Entscheidungsprotokolls), keine Daten.

Lokal ansehen ohne echte Knoten: `python test/dev_env.py` startet Fake-Knoten, Fake-Cloud, Fake-Agent und den Router ohne TLS
und Login auf `http://127.0.0.1:21435/`.

Einen einzelnen Knoten für eine Messung ruhigstellen (bis zu einer Zeit kein Entladen und kein Vorwärmen):
`POST /admin/nodes/{fp}/quiet`, vorzeitig beendet mit `DELETE` ([ADR-0061](adr/0061-quiet-a-single-node-for-a-measurement.md);
Endpunkte in [reference.de.md](reference.de.md#schnittstellen)). Misst ein Client über den Router, gibt ihm ein Aufruf die gemessenen Modelle bis zur selben Zeit frei und stellt die
Knoten dabei ruhig: [befristete Freigaben](configuration.de.md#befristete-freigaben-für-ein-messfenster) ([ADR-0173](adr/0173-a-client-gets-a-temporary-grant-of-concrete-models-with-the-measuring-quiet.md)).

### Einen Knoten vor einem großen Auftrag entladen

Nach `keep_alive: 0` verschwindet ein Modell sofort aus `/api/ps`, aber Ollamas Runner-Prozess hält den Hauptspeicher des
Modells noch einige Sekunden, bis er beendet ist. Ein großer Auftrag, der in dieser Lücke startet (etwa eine VM), kann den
Knoten fast an die volle RAM-Grenze bringen. Seit Agent 0.37.0 meldet der Agent die Runner-Prozesse in jedem Heartbeat,
wenn Ollama unter Windows sein Kind ist; die Knotenansicht in `/admin/state` zeigt sie als
`ollama_runners: {count, private_mib}` (`null`, wo der Agent es nicht sagen kann), und `/metrics` als `node_ollama_runners`
und `node_ollama_runner_private_gib` ([ADR-0148](adr/0148-the-agent-reports-ollamas-runner-processes-and-their-memory.md)).
`count` 0 heißt, kein Runner lebt mehr, der Speicher ist also frei.

`POST /admin/nodes/{fp}/unload` (optionaler Body `{"timeout_s": 1..600}`, Standard 120) erledigt den ganzen Ablauf: Es
entlädt jedes Modell, das `/api/ps` nennt, wartet auf ein leeres `/api/ps` und danach auf einen später empfangenen
Heartbeat mit `count` 0 ([ADR-0149](adr/0149-an-admin-unload-answers-once-the-runner-memory-is-released.md)).

| Antwort | Bedeutung |
|---|---|
| 200 `released: true` | Der Speicher ist frei; `unloaded` nennt die Modelle, `waited_s` die Dauer. |
| 409 | Abgelehnt, bevor etwas entladen wurde: Der Knoten ist offline, sein Upstream ist ein OpenAI-kompatibler Server, der keine einzelnen Modelle entladen kann, sein Agent meldet keine Runner (älter als 0.37.0, Linux, Ollama nicht sein Kind), ein Entladen läuft schon, oder eine Messung oder ein Benchmark läuft darauf. `error` und `next` sagen, was davon und was zu tun ist. |
| 503 `released: false` | `reason` ist `timeout` (zur Frist ist noch ein Modell gelistet oder ein Runner lebt; siehe `loaded` und `ollama_runners`), `not_reported` (der Agent meldet keine Runner mehr, etwa weil Ollama neu startete) oder `offline`. |
| 502 | Ollama auf dem Knoten war nicht zu fragen. |

Einen Knoten, dessen Upstream ein llama-server im Router-Modus ist (Router 0.66.0,
[ADR-0187](adr/0187-llama-server-in-router-mode-is-an-upstream-whose-models-the-router-loads-and-unloads.md)), entlädt
der Router über den Server selbst: Jedes Modell, das dieser als geladen oder schlafend führt, bekommt
`POST /models/unload?wait=1`, das antwortet, sobald der Prozess des Modells beendet ist, und die Antwort ist 200, sobald
der Server keines mehr laufen lässt. Es gibt keine Ollama-Runner, auf die zu warten wäre, deshalb bleibt `ollama_runners`
`null`, und der Agent muss sie nicht melden; `timeout` heißt dann, dass noch ein Modell geführt wird, und 502, dass der
Server nicht zu fragen war oder ein Entladen ablehnte.

Die Antwort ist ein Moment: Eine Anfrage, die danach kommt, lädt wieder ein Modell. Die Messruhe hält das Vorwärmen des
Routers an, nicht Anfragen.

## Observability

`GET /metrics` (Steuer-Port, Basic Auth) liefert Prometheus-Text ohne `prometheus_client`, Präfix `skirnir_`:
`requests_total{role,node,model,client,via,outcome}`, `tokens_total{kind,…}`, Histogramme `request_duration_seconds`,
`ttft_seconds`, `queue_wait_seconds`, `events_total{event,node}`, je Knoten `node_up`, `node_state`, `node_inflight`,
`node_gpu_util_percent`, `node_vram_*_gib`, `node_breaker`, `node_ollama_runners` und `node_ollama_runner_private_gib`
(nur für Knoten, deren Agent sie meldet), je Modell `model_loaded_gib`, `perf_gen_tps`, `perf_error_rate`, dazu `decision_*`, `cloud_*`, `usage_today_*`, `info` sowie die aktiven Probleme als `problem{code,severity,node,subject}`
und `problems_active` ([unten](#probleme)).

```yaml
scrape_configs:
  - job_name: skirnir
    scheme: https
    metrics_path: /metrics
    basic_auth: { username: metrics, password_file: /etc/prometheus/skirnir.pass }
    static_configs: [{ targets: ["router.example.net:11435"] }]
```

`usage.json` führt 90 Tage lang je Tag und Client Anfragen, Tokens, Fehler und Cloud-Kosten (`GET /admin/usage`). Die Zähler
und Histogramme hinter `/metrics` liegen persistent in `metrics.json` neben der Konfiguration (geschrieben eine Minute nach einer
Änderung und beim Stopp), ein Deploy setzt sie also nicht mehr auf null; die UI nennt sie „gesamt“ seit Beginn der Aufzeichnung.
Für Verläufe über Tage und Wochen gehört ein Prometheus vor `/metrics` (Scrape-Konfiguration oben); der Router ist keine
Zeitreihendatenbank. Genau das liefert [monitoring/](../monitoring/): Prometheus mit 90 Tagen Verlauf und ein Grafana-Dashboard
als zwei Container auf dem Router-Host.

Das Entscheidungsprotokoll (`/admin/state`, 2000 Einträge, persistiert in `events.jsonl` neben der Konfiguration und damit über
Neustarts hinweg; `?decisions=N` wählt die gelieferte Menge, Standard 50) hält die letzten Routen und Ereignisse (busy/free, WOL,
Breaker, Warteschlange, Shadow, Decision). `/admin/state` zeigt außerdem `build` (Deploy-Manifest) und `supply_chain`
(Ollama-Version und Modell-Digests je Knoten). Abgewiesene und begrenzte Anfragen stehen im Audit-Log (`client_auth.audit_log`).

### Probleme

Zustände, um die sich der Betreiber kümmern sollte, während der Router weiter bedient (Router 0.35.0,
[ADR-0101](adr/0101-problems-are-structured-records-exported-as-metrics.md)). Sie entstehen ohne MQTT und erreichen jeden
Kanal aus derselben Liste: `GET /admin/problems[?lang=de|en]` (Steuer-Port, Basic Auth; Einträge mit `code`, `severity`,
`node`, `subject`, `params`, `message`), die Übersicht der Web-UI, `/metrics` und das Home-Assistant-Attribut `problems`.

| Code | Schwere | Wann |
|---|---|---|
| `no_node_online` | critical | Kein Knoten ist online. |
| `role_not_servable` | critical | Kein Knoten online könnte die Rolle (`subject`) bedienen, auch frei nicht; eine Rolle, die nur auf einen belegten Knoten wartet, ist kein Problem. |
| `agent_heartbeat_missing` | warning | Der Agent des Knotens hat schon gemeldet und schweigt länger als `router.agent_missing_problem_s`. |
| `ram_spill` | warning | Ein geladenes Modell (`subject`) liegt mit mindestens `router.ram_spill_problem_gib` im Arbeitsspeicher. |
| `agent_free_vram_mismatch` | warning | Drei Heartbeats in Folge meldete der Agent mehr freien VRAM, als neben den von ihm gemeldeten geladenen Modellen auf seine Karte passt (ADR-0142). Knoten prüfen; widerrufen, wenn sich die Meldungen nicht erklären lassen. |
| `agent_idle_while_generating` | warning | Drei Heartbeats in Folge meldete der Agent rund 0 % GPU-Last, während der Router Ausgabe vom Knoten empfing (ADR-0142). Erscheint auch, wenn Ollama auf einer zweiten GPU rechnet, die der Agent nicht meldet. |
| `gpu_guard` | warning | Der Agent meldet ein Problem des GPU-Schutzes (nicht verfügbar, abgewählt, Hardware-Warnung), und der Router beachtet den Schutz. Nie für einen Knoten ohne GPU (`gpu_present: false`, ADR-0102). |
| `agent_update_failed`, `agent_update_stalled` | warning | Ein Agent-Update ist fehlgeschlagen oder meldet sich zu lange nicht. |
| `ollama_update_failed`, `ollama_update_stalled` | warning | Dasselbe für ein Ollama-Update. |
| `ollama_update_spill` | warning | Seit dem letzten Ollama-Versionswechsel liegt ein Modell (`subject`) um mindestens `modes.ollama_update.spill_gate_gib` mehr im Arbeitsspeicher als unter der vorigen Version; der Parameter `holds_rollout` ist auf dem Kanarienvogel wahr, dessen Befund den Rollout anhält ([Ollama-Updates](#ollama-updates), ADR-0159). |
| `ollama_rollout_held` | warning | Der Rollout der neuesten Ollama-Version wartet wegen `ollama_update_spill` auf dem Kanarienvogel; Parameter `version` und `nodes`. |
| `ollama_update_quality` | warning | Auf dem Kanarienvogel scheitert ein Modell (`subject`) unter der neuen Ollama-Version an mindestens `modes.ollama_update.quality_min_lost` Proben mehr als unter der vorigen; der Rollout wartet. Parameter `model`, `version`, `baseline_version`, `lost`, `gained`, `compared`, `kinds` ([Ollama-Updates](#ollama-updates)). |
| `ollama_update_quality_unclear` | warning | Die Qualitätsprüfung der neuen Ollama-Version auf dem Kanarienvogel ist unklar (`reason`: `budget`, `probes_changed` oder `nothing_compared`, der Rollout wartet, bis sie neu versucht oder übersteuert wird; `baseline_budget`, solange der Kanarienvogel auf seine Basislinie wartet, was ein größeres Zeitbudget oder ein kürzerer Probensatz behebt; `no_reference`, solange der Kanarienvogel eine angehaltene Version fährt und sich die Proben geändert haben, was eine Übersteuerung dieser Version behebt). |
| `ollama_version_check_failing` | warning | Die Ollama-Versionsprüfung scheitert seit drei Tagen (oder hat nie geklappt). |
| `cloud_budget_warning` | warning | Ein Anbieter (`subject`) liegt über `warn_at_percent` seines Monatsbudgets. |
| `prefix_affinity_without_clients` | warning | Die [Präfix-Affinität](configuration.de.md#rollen-und-stufen) ist für die Rollen im Parameter `roles` an, aber `client_auth.clients` ist leer: Keine Anfrage hat eine Client-Identität, der Schalter wirkt also nicht (Router 0.62.0, ADR-0175). |
| `cloud_budget_exhausted` | critical | Das Monatsbudget eines Anbieters ist aufgebraucht; er fällt als Stufe weg. |
| `node_register_damaged` | critical | `nodes.json` ließ sich nicht lesen oder hat keine Zuordnung `nodes`; der Router hat die Datei in `nodes.json.corrupt-<UTC-Zeit>` umbenannt (Parameter `copy`) und läuft mit leerem Register. Router stoppen, die Kopie (oder eine Sicherung) als `nodes.json` zurücklegen und starten, oder die Knoten neu freigeben. Bleibt bis zum Neustart ([ADR-0200](adr/0200-storage-failures-are-reported-as-problems.md)). |
| `node_register_damaged_not_moved` | critical | Dasselbe, aber das Umbenennen scheiterte (Parameter `error`): Der Router speichert sein Register gar nicht, damit die beschädigte Datei bleibt, wie sie ist. Reparieren oder zurückspielen und neu starten. |
| `node_register_not_writable` | warning | Das letzte Speichern von `nodes.json` scheiterte (Parameter `reason`); Freigaben, Policies und gelernte Grundlasten seit dem letzten Speichern gehen bei einem Neustart verloren. Verschwindet mit dem nächsten Speichern, das klappt. |
| `audit_log_not_writable` | warning | Das letzte Ereignis ließ sich nicht in `client_auth.audit_log` schreiben (Parameter `reason`); Ereignisse stehen nur im Journal (Zeilen `AUDIT`). Verschwindet mit der nächsten geschriebenen Zeile (TM-15). |
| `deletion_journal_not_writable` | warning | `deletions.jsonl` lässt sich nicht schreiben; die Löschungen im Parameter `pending` warten im Speicher und werden mit der nächsten Löschung oder einem neuen Versuch alle 60 s geschrieben, womit das Problem verschwindet. Ein Neustart vorher verliert sie fürs Journal, und eine Datenbank-Wiederherstellung brächte die gelöschten Daten zurück (TM-12, [ADR-0076](adr/0076-deletion-lifecycle-across-stores-and-restores.md)). |
| `deletion_journal_incomplete` | warning | Mehr als 10000 Löschungen warteten aufs Journal; die im Parameter `dropped` fehlen darin endgültig. Sobald das Journal schreibbar ist, eine neue Datenbanksicherung anlegen. Bleibt bis zum Neustart. |
| `cloud_secrets_file_unreadable` | critical | Ein eingeschalteter Anbieter (`subject`) hat keinen Schlüssel in seiner `api_key_env`, und seine `secrets_file` existiert, lässt sich aber nicht lesen (Parameter `reason`: Rechte, kein UTF-8-Text); er fällt als Stufe weg. Verschwindet beim nächsten Neuladen der Konfiguration oder Start, der den Schlüssel liest. Eine fehlende Datei ist kein Problem; die Cloud-Tabelle zeigt „kein Schlüssel“. |
| `node_wake_failed` | warning | Der letzte Weckversuch eines Knotens, der noch offline ist, scheiterte: Das Signal ging nicht hinaus (Parameter `kind` ist der des Weckers, z. B. `wake_send_failed`, `wake_unreachable`, `wake_no_mac`) oder der Knoten kam nicht innerhalb von `router.wol.wait_up_s` hoch (`wake_timeout`). Verschwindet mit einem Weckversuch, der klappt, oder sobald der Knoten online ist. |
| `model_failing` | warning | Der Breaker eines Modells (`subject`) auf dem Knoten ist offen oder prüft: Dieses Modell scheiterte dort wiederholt (Parameter `reason`, der eigene Text des Routers wie `HTTP 500`; `breaker`: `open` oder `half_open`). Der Knoten und seine übrigen Modelle bedienen weiter, Rollen nehmen ihre nächste Stufe ([ADR-0219](adr/0219-a-model-failure-opens-the-breaker-of-that-model-on-its-node-not-the-node.md)). Verschwindet mit der nächsten guten Antwort des Modells nach seiner Probe oder wenn der Knoten wieder online kommt. Der Breaker des Knotens selbst steht im Zustand des Knotens (`breaker`), nicht als Problem. |

`critical` heißt, Anfragen scheitern oder eine konfigurierte Stufe fällt jetzt weg; `warning` heißt, der Router bedient
weiter, aber langsamer, ohne eine Schutzfunktion oder ohne frische Fakten. In `/metrics` hat `skirnir_problem` eine Reihe je
aktivem Problem (Wert 1, oder die Zahl der Probleme mit denselben Labels) und keine, solange nichts ist; leeres `node` oder
`subject` heißt keiner. Labels tragen nie freien Text; die Werte hinter der Meldung (Minuten, GiB, der Fehler eines Agenten)
stehen in `/admin/problems`. Eine Alarmregel ohne Home Assistant:

```yaml
groups:
  - name: skirnir
    rules:
      - alert: SkirnirProblem
        expr: skirnir_problem > 0
        for: 5m
        annotations: { summary: "{{ $labels.code }} {{ $labels.node }} {{ $labels.subject }}" }
```

## Home-Assistant-Entitäten

Home Assistant ist optional. Ohne `mqtt:`-Abschnitt, oder wenn `paho-mqtt` fehlt, veröffentlicht der Router nichts. Routing,
UI, `/admin/*`, `/metrics` und alle Fakten der Agenten funktionieren genauso: GPU, Spiel, Speicher, Schlaf. Auch das eigene
MQTT-Gerät des Agenten ist optional (`mqtt:` in der Agent-Konfiguration). Der Router veröffentlicht über MQTT mit TLS (Port
8883), das Passwort kommt aus `secrets.env`. Ein mit `install.sh --without-mqtt` installierter Router hat keine MQTT-Bibliothek
und veröffentlicht ebenfalls nichts; vor einem `mqtt:`-Abschnitt ohne die Option erneut installieren (das Skript lehnt die
Option ab, solange einer gesetzt ist).

Der Router meldet sich per MQTT-Discovery als Gerät **Skirnir** an: Sensoren für Knoten online/belegt, verfügbare Modelle,
bereite Rollen (Attribut: welcher Knoten und welches Modell jetzt gewählt würde), Anfragen und Tokens heute, Cloud-Kosten
im Monat, letzte Zuweisung, je Knoten Zustand / GPU-Auslastung / freies VRAM, ein `binary_sensor` **Problem** mit Attribut
`problems` (die Texte der [Probleme](#probleme) in `router.problem_language`: standardmäßig `de`, die Sätze, auf die
Automationen seit Router 0.1 prüfen, oder `en`) und ein Sensor **Knoten wartet auf
Freigabe** für neue Agenten. Last-Will `ollama-router/status=offline` (MQTT-Thema und Entitäts-IDs behalten absichtlich den
alten Namen); fehlende Messwerte sind `unavailable`, nicht `unknown`. Knoten-Entitäten werden nachgeführt: Gesperrte oder
gelöschte Knoten verschwinden aus HA, auch wenn sie während eines Router-Neustarts verschwanden. Home Assistant als Client
anbinden: [clients.de.md](clients.de.md#home-assistant).

**Langsamkeits-Signale** (Router 0.9.2). Wenn ein Modell langsam läuft, schlägt nichts fehl; darum meldet der Router es je
Knoten als Fakt: `binary_sensor.skirnir_node_<knoten>_ram_spill` **Modell teilweise im RAM** ist an, solange Ollama einen Teil
eines geladenen Modells in den Arbeitsspeicher legen musste (`/api/ps`: `size` größer als `size_vram`; diese Schichten rechnen
auf der CPU, jede Anfrage ist vielfach langsamer), mit Modellen und GiB als Attribut; ab `router.ram_spill_problem_gib`
(0,5 GiB, 0 = aus) ist es auch ein **Problem**. Seit Router 0.51.0 zeigt `/admin/state` je Knoten `loaded_memory`,
für jedes geladene Modell `size_gib`, `vram_gib` und `ram_gib` (`null`, wenn unbekannt), und eine Antwort eines Modells mit
mindestens 0,05 GiB im RAM trägt `X-Skirnir-Offload`
([ADR-0161](adr/0161-the-router-reports-each-loaded-models-share-in-system-ram.md)). Die übliche Ursache steht seit Agent
0.39.0 in derselben Ansicht: `ollama_env`, die Werte von `OLLAMA_NUM_PARALLEL`, `OLLAMA_KV_CACHE_TYPE`,
`OLLAMA_FLASH_ATTENTION` und `OLLAMA_CONTEXT_LENGTH`, mit denen das Ollama-Kind des Agenten gestartet ist (`null` =
unbekannt, z. B. Ollama kein Kind des Agenten), und `posture`, wo `ollama_parallel_large_context` sagt, dass mehr als ein
paralleler Platz auf eine Rollen-Stufe mit großem `num_ctx` auf diesem Knoten trifft; Ollama reserviert den KV-Cache dann
einmal je Platz. Der Router loggt diesen Befund einmal, wenn er auftritt, und einmal, wenn er weg ist
([ADR-0162](adr/0162-the-agent-reports-an-allowlist-of-its-ollama-childs-runtime-settings.md)).
Auf einem Knoten mit OpenAI-kompatiblem Server zeigt dieselbe Ansicht seit Agent 0.40.0 (Router 0.57.0) `upstream_profile`:
die Konfiguration, mit der der Server gestartet ist, soweit `tunnel.upstream_profile` des Agenten sie angibt (Label,
aufgeführte Startargumente, Digest; `null` = nichts angegeben oder noch nicht gestartet), und die Antworten des Servers
tragen sie als `X-Skirnir-Upstream-Profile`, sodass sich Messungen zweier Konfigurationen unterscheiden lassen
([ADR-0172](adr/0172-the-agent-reports-a-declared-profile-of-its-openai-compatible-upstream.md)).
`sensor.skirnir_node_<knoten>_gen_tps` und `_prompt_tps` tragen die Erzeugungs-
und Prompt-Rate (tok/s) der letzten warmen Anfrage auf dem Knoten, mit dem Modell als Attribut; eine Antwort unter 20 Token, ein
Prompt unter 200 neuen Token und Benchmarks zählen nicht. Neu sind die Token, die Ollama nicht aus seinem Prompt-Cache bedient
hat (`prompt_eval_cached_count`, Router 0.34.1,
[ADR-0100](adr/0100-the-prompt-rate-counts-only-the-tokens-ollama-processed.md)); über sie wird die Prompt-Rate berechnet, und
ein Knoten, dessen Ollama den Cache-Anteil nicht meldet, sendet keine Prompt-Rate. Die Rohwerte sind für eine Grundlinie in Home
Assistant gedacht (etwa ein Statistik-Helfer mit dem Median einer Woche).

## Agent-Updates und Rollout

Agenten aktualisieren sich über den Router. Die Binaries kommen mit einem Manifest, signiert mit einem Betreiber-Schlüssel (nie
vom Router); die Agenten holen sie über ihre ausgehende Verbindung, prüfen Signatur und Hash, tauschen sich selbst und starten
neu. Ein Release veröffentlichen:

- mit dem eigenständigen Werkzeug: `python deploy/agent_keys.py --keys <ordner> sign-release <dist> --version <v>` schreibt das
  Manifest und die nach dem Release benannten Binaries (`skirnir-agent-<version>-linux-amd64`,
  `skirnir-agent-<version>-windows-amd64.exe`), die nach `/etc/skirnir-router/agent/` auf den Router kopiert werden
  ([ADR-0068](adr/0068-standalone-agent-key-and-release-tool.md));
- in der Deploy-Umgebung des Betreuers: `deploy.py --agent` legt sie direkt auf den Router.

Danach Knopf je Knoten in der Web-UI oder Rollout-Schleife mit Policy je Knoten und einem Kanarienvogel-Knoten, der neue
Versionen zuerst bekommt (`modes.agent_update`: `canary`, `canary_clean_h`). Fehler und Hänger werden HA-Probleme.

Eine signierte Version, die älter ist als die laufende, lehnt der Agent ab (Update-Art `downgrade`); ein bewusster Rückschritt
braucht `update.allow_downgrade: true` in der Konfiguration des Knotens
([ADR-0054](adr/0054-agent-refuses-signed-downgrades.md)). Die Windows-Release-Binary ist nicht Authenticode-signiert
([ADR-0179](adr/0179-the-windows-agent-binary-stays-unsigned-for-now.md)), darum kann Smart App Control sie blockieren. Der
alte Agent läuft dann weiter, das Update wird als `failed` mit der Art `app_control` gemeldet, und bei einem Knoten mit
automatischen Updates versucht es der Router alle 30 Minuten erneut
([was tun](install-agent.de.md#wenn-windows-die-datei-blockiert)). Mit einem eigenen Code-Signing-Zertifikat lässt sich die eigene Kopie vor dem Manifest signieren (`agent/sign.ps1`; `deploy.py --agent`
verweigert eine unsignierte Binary, sobald ein Signier-Thumbprint konfiguriert ist).

**Hybride Signatur (Post-Quanten).** Ein Release kann eine zweite Signatur über dasselbe Manifest tragen, erzeugt mit
einem ML-DSA-65-Schlüssel (FIPS 204); ein gefälschtes Update müsste dann Ed25519 und ML-DSA brechen
([ADR-0213](adr/0213-agent-updates-can-require-a-hybrid-ed25519-and-ml-dsa-65-signature.md)). Der ML-DSA-Schlüssel ist
freiwillig und liegt neben dem Ed25519-Schlüssel:

```bash
python deploy/agent_keys.py --keys <ordner> create --mldsa   # braucht den Ed25519-Schlüssel und cryptography 48 oder neuer
python deploy/agent_keys.py --keys <ordner> state            # beide öffentlichen Teile
```

Danach signieren `sign-release` und `deploy.py --agent` mit beiden Schlüsseln; die Update-Ansicht der Weboberfläche zeigt
*Hybrid-Signatur (ML-DSA-65): signiert*. Ein Knoten verlangt die hybride Signatur, sobald seine Konfiguration den
öffentlichen ML-DSA-Schlüssel in `update.mldsa_public_keys` nennt (Agent 0.46.0, siehe
[install-agent.de.md](install-agent.de.md#updates-und-der-update-schlüssel)); er meldet dann
`update_signatures: ["ed25519", "mldsa65"]`. Der Router (0.76.0) schickt einem solchen Knoten kein Release ohne die
ML-DSA-Signatur und sagt, warum. Schlüsselwechsel und ein verlorener Schlüssel gehen wie beim Ed25519-Schlüssel, mit
`--mldsa` (`next --mldsa`, `use-next --mldsa`, `replace-lost --mldsa "<grund>"`); während eines Wechsels nennt der
Knoten beide ML-DSA-Schlüssel. Das Werkzeug signiert nicht, wenn der ML-DSA-Schlüssel existiert, das installierte
`cryptography` ihn aber nicht nutzen kann.

## Ein Release prüfen

Wird ein Release veröffentlicht, baut der Workflow *Release provenance* die Agent-Binaries aus dem Tag nach (sauberer
Export von `agent/`, die im veröffentlichten Binary vermerkte Go-Version, CGO aus, `-trimpath`) und vergleicht sie Byte
für Byte mit den Release-Dateien. Nur wenn sie gleich sind, bestätigt GitHub ihre Herkunft (Attestierung), und das Release
bekommt CycloneDX-SBOMs: eine je Agent-Binary (Go-Version, Module mit `go.sum`-Hash, Build-Einstellungen) und eine für die
Python-Abhängigkeiten des Routers (`skirnir-router-<version>.cdx.json`). Ein Unterschied lässt den Workflow mit beiden
Hashes scheitern (ADR-0075). Ein Release, das den Agent eines früheren Releases mitbringt, wird aus dem Release
nachgebaut, das diese Agent-Version zuerst veröffentlicht hat, wenn sein eigener Tag ihn nicht nachbildet (etwa nach
einem Abhängigkeits-Update in `agent/` ohne neuen Agent); die Zusammenfassung des Laufs nennt die Quelle (ADR-0141).
Ein heruntergeladenes Binary prüfen:

```bash
gh attestation verify skirnir-agent-<version>-windows-amd64.exe --repo psewar/skirnir
```

Der Router erscheint als Quelltext. Derselbe Workflow hängt `skirnir-router-<version>.tar.gz` an, den Ordner `router/` des
Tags, wie `git archive` ihn schreibt, und attestiert seine Build-Provenienz (ADR-0139). Um daraus statt aus einem Klon zu
installieren:

```bash
gh attestation verify skirnir-router-<version>.tar.gz --repo psewar/skirnir
tar -xzf skirnir-router-<version>.tar.gz && sudo bash skirnir-router-<version>/router/install.sh
```

Vertrauensanker des Agent-Selbstupdates bleibt die Ed25519-Signatur des Betreibers am Update-Manifest; die Attestierung
zeigt, dass die veröffentlichten Bytes aus dem getaggten Quelltext stammen. Für ein früheres Release den Workflow von
Hand mit dessen Tag starten.

## Ollama-Updates

Router 0.3.0, Agent 0.12.0. Läuft Ollama als Kind des Agent-Dienstes, greift der Updater der Tray-App nicht mehr (er läuft
unter dem Desktop-Benutzer, der Installer ist ein Pro-Benutzer-Installer). Der Router prüft alle paar Stunden das neueste
Ollama-Release und zeigt es je Knoten unter *Knoten* › *Updates*; die Policy *Ollama-Auto-Update* je Knoten lässt die Rollout-Schleife
Knoten im Nachtfenster nachziehen (`modes.ollama_update`, Standard 02:00 bis 05:00 Ortszeit des Routers), Kanarienvogel zuerst,
nur wenn der Knoten frei ist. Der Agent lädt das Release-Archiv (`ollama.exe` plus `lib/ollama`, kein Installer) von seiner
eigenen festen Quelle und prüft es gegen die `sha256sum.txt` des Releases, während Ollama weiter Anfragen bedient. Erst dann
meldet er *ready*; der Router nimmt den Knoten aus dem Routing, wartet, bis keine Anfrage mehr läuft, und gibt den Tausch frei
(Agent 0.15.0). Der Agent hält Ollama an, tauscht die Dateien, startet neu und setzt zurück, wenn die neue Version nicht
antwortet. Während eines Updates wärmt der Router den Knoten nicht vor, danach einmal. Der Router wählt also nur die Version,
nie den Code, und seit Agent 0.31.0 keine ältere: Ein Auftrag unter dem installierten Ollama (oder eine Vorabversion) wird
abgelehnt, ausser die Konfiguration des Knotens setzt `ollama_update.allow_downgrade: true` für ein bewusstes Zurückgehen
(ADR-0073). Seit Agent 0.44.2 (ADR-0193) gilt dasselbe, wenn der Agent die installierte Version nicht kennt (Ollama
antwortet nicht, und sein Programm wird nicht gefragt, weil andere es ändern können): Der Auftrag wird mit der Art
`installed_unknown` im Bericht abgelehnt. Ollama einmal starten, seinen Ordner nur für die Administratoren beschreibbar
machen oder `allow_downgrade` setzen. Eine installierte Vorabversion (`0.14.0-rc2`) zählt nach ihrem Release-Teil.
Vorerst nur Windows-Knoten; die Linux-Archive sind tar.zst.

**Welches Ollama, und warum nicht** (Router 0.48.0, Agent 0.38.0, ADR-0158): Auf einem Knoten, dessen Upstream ein
OpenAI-kompatibler Server mit Standby-Ollama ist (`tunnel.upstream_fallback`), aktualisiert der Agent das Standby-Kind; der
Heartbeat meldet dessen Version (von seiner eigenen URL, solange es bedient, sonst die zuletzt gesehene oder eingesetzte;
die Binärdatei selbst fragt er nur, wenn ausser System und Administratoren niemand sie ändern kann). Der Tausch achtet
auf den Wechsel zwischen Server und Standby: Er wartet, bis ein laufendes Anhalten oder Freigeben fertig ist, und kein
Wechsel beginnt, bevor Tausch und Prüfung fertig sind. Ein bedienendes Standby wird angehalten, getauscht, gestartet und
geprüft wie jedes Ollama. Ein angehaltenes Standby bleibt angehalten (der Server hat die Karte): Der Agent tauscht seine
Dateien in dieser Lücke, prüft, dass an Ort und Stelle die geprüfte Binärdatei liegt, behält die Sicherung und prüft die Version beim
nächsten Start des Standby noch einmal; antwortet es dort nicht mit der neuen Version, kommt die Sicherung zurück und das
Update gilt als fehlgeschlagen. Ein Knoten, dessen Ollama der Agent nicht aktualisiert, meldet den Grund
(`ollama_unmanaged_reason`): `not_a_child` (Ollama ist eine Tray-App oder ein eigener Dienst), `no_ollama` (ein
OpenAI-kompatibler Server ohne Standby), `update_disabled` (`ollama_update.enabled: false`), `unsupported_platform` (kein
Archiv, das der Agent installieren kann, vorerst Linux). Die Knotenansicht der Web-UI und das HA-Knotenattribut
`ollama_unmanaged_reason` zeigen diesen Code, und ein Auftrag wird damit abgelehnt, auch mit *force*. Agenten vor 0.38.0
melden keinen Grund; für sie vermutet der Router weiterhin `tray` aus `ollama_managed: false` (Altlast).

**Sperre bei RAM-Auslagerung** (Router 0.49.0, ADR-0159): Eine neue Ollama-Version kann bei gleicher Umgebung mehr von
einem Modell in den Arbeitsspeicher legen als die alte (etwa wenn sie jeden parallelen Slot mit dem vollen Kontext
anlegt), und der Knoten rechnet dann vielfach langsamer, ohne dass etwas fehlschlägt. Der Router merkt sich je Knoten
und Ollama-Version, wie viel jedes geladene Modell im Arbeitsspeicher hatte, solange der Knoten frei war; wechselt die
Version (Auftrag des Routers oder von Hand installiert), wird die Aufzeichnung der alten Version zur Vergleichsbasis.
Liegt ein Modell jetzt um mindestens `modes.ollama_update.spill_gate_gib` (Standard 0,5 GiB) mehr im Arbeitsspeicher
als höchstens unter der alten Version, ist das ein Rückschritt, gemeldet als Problem `ollama_update_spill` mit Knoten,
Modell und GiB. Auf dem Kanarienvogel heisst das, er gilt nicht als sauber: Der Rollout dieser Version beauftragt keinen
weiteren Knoten, und das Problem `ollama_rollout_held` sagt es. Ein Rückschritt auf einem anderen Knoten (etwa einem
von Hand aktualisierten) wird gemeldet, hält aber nichts an, damit ein einzelner Agent nicht die Updates aller Knoten
aufhalten kann; ohne Kanarienvogel meldet die Sperre deshalb nur. `GET /admin/ollama-update` zeigt die Sperre unter
`hold`, der Knoten unter `ollama_update.spill_regression`, das Entscheidungsprotokoll als Ereignis `ollama_update` mit
Zustand `spill`. Ein Modell, das schon immer gleich viel auslagerte, eine Auslagerung während eines Spiels und ein
Versionswechsel ohne Beobachtungen der alten Version zählen nicht. Seit Router 0.77.0 ([ADR-0216](adr/0216-the-spill-gate-compares-only-models-seen-before-and-forgets-removed-ones.md))
zählt auch ein Modell nicht, das unter der alten Version nie geladen war: Es gibt nichts zum Vergleichen, und ein grosses
Modell lagert unter jeder Version aus. Die Knotenansicht führt es als `ollama_update.spill_without_baseline`, nur als
Hinweis; das Problem `ram_spill` meldet seine Auslagerung wie bisher. Die Sperre endet, wenn das Modell wieder ohne den
zusätzlichen Arbeitsspeicher lädt (etwa nach kleinerem `OLLAMA_NUM_PARALLEL`), wenn es vom Knoten gelöscht wird (Router
0.77.0) oder wenn ein neueres Release erscheint. Wer
den zusätzlichen Arbeitsspeicher hinnimmt, aktualisiert die anderen Knoten über ihren Knopf oder setzt
`spill_gate_gib: 0` (aus, wie vor Router 0.49.0). Der Router setzt Ollama nicht von sich aus zurück.

**Qualitätsschranke** (Router 0.61.0, ADR-0176, standardmässig aus): Die Sperre bei RAM-Auslagerung bemerkt ein Modell,
das langsamer wurde; diese Schranke bemerkt eines, das schlechter antwortet, etwa einen Tool-Call, den eine neue
Ollama-Version still verliert. `modes.ollama_update.quality_probes` nennt eine Probendatei neben `config.yaml` (Vorlage:
`quality-probes.example.yaml` im Ordner des Routers); sie braucht einen Kanarienvogel. Jede Probe nennt ein Modell, sagt,
ob es denkt, und hat ein bekanntes Ergebnis: einen Tool-Call mit bestimmten Argumenten, keinen Tool-Call oder eine
Antwort, die ein regulärer Ausdruck, ein Text, enthaltene Texte oder ein JSON-Wert trifft. Bevor der Kanarienvogel eine
neue Version bekommt, lässt der Router den ganzen Satz zweimal unter der laufenden Version auf ihm laufen
(A/A-Basislinie: Eine Probe, deren zwei Läufe sich widersprechen, ist verrauscht und fällt aus dem Vergleich); nach dem
Update, sobald der Kanarienvogel frei ist und die neue Version fünf Minuten läuft, noch einmal. Je Modell zählt er die
Proben, die vorher bestanden und jetzt scheitern (`lost`), und umgekehrt (`gained`); eine Probe, die sich in der Basislinie
nicht messen ließ (Prompt auf den Kontext gekürzt, siehe `min_prompt_tokens`, oder leer am Token-Limit) oder deren
Modell fehlt, wird nicht bewertet, eine, die beide Läufe der Basislinie bestand und jetzt gekürzt oder leer am Limit
zurückkommt, zählt mit dieser Art als verloren: Geändert hat sich nur die Version. Erreicht `lost` den Wert
`quality_min_lost` (Standard 4, so angewandt, wie er gerade eingestellt ist, auch auf gespeicherte Zahlen; ein Modell, das nicht
verglichen werden konnte, macht das Ergebnis dann unklar, wenn nichts mehr anhält) und
übersteigt `gained` um mindestens so viel, gilt
der Kanarienvogel nicht als sauber, der Rollout beauftragt keinen weiteren Knoten, und das Problem
`ollama_update_quality` nennt Knoten, Modell, die Zahlen und die Art der Fehler. Ein Durchgang muss in
`quality_pass_budget_min` (Standard 15 Minuten; die Basislinie braucht das Doppelte) und in den Rest des Nachtfensters
passen: Einer, der nicht passt, beginnt nicht; einer, der länger dauert, geänderte Proben oder ein Modell, von dessen
Proben sich keine vergleichen ließ, machen das Ergebnis unklar (Problem `ollama_update_quality_unclear`), was ebenfalls
nicht sauber ist und nach 12 Stunden oder gleich nach einer Änderung des Zeitbudgets neu versucht wird. Eine Basislinie,
die länger dauert, hält den Kanarienvogel ebenso auf seiner Version (Grund `baseline_budget`); dort gilt die
Übersteuerung nicht: das Zeitbudget erhöhen oder den Probensatz kürzen. Die Konfiguration lehnt ein Nachtfenster ab,
das kürzer ist als das doppelte Zeitbudget plus 10 Minuten, weil die Basislinie nie hineinpassen würde. Ein Durchgang,
während dessen der Kanarienvogel nicht mehr frei ist (ein Spiel beginnt, er geht offline), wird abgebrochen: Seine
Antworten zählen nicht, und eine spätere Runde beginnt ihn neu. Während eines Ollama-Updates auf dem Kanarienvogel
beginnt kein Durchgang; Proben laden ihr Modell mit dem `keep_alive` einer Anfrage auf dem freien Knoten, und nach den
Durchgängen werden die Rang-1-Modelle des Kanarienvogels wieder vorgeladen. Eine Version, die die Schranke angehalten
oder unklar gefunden hat, ist kein Bezug: Kommt ein neueres Release, während der Kanarienvogel sie noch fährt, bekommt
er das neuere Release ohne neue Basislinie, und es wird mit der Basislinie der Version davor verglichen, sodass ein
Rückschritt, der darin bleibt, weiter anhält. Dasselbe gilt für eine Version, die die Schranke noch nicht beurteilt
hat, wenn das nächste Release vor ihrem Durchgang kommt. Haben sich die Proben seit dieser Basislinie geändert, bleibt der
Kanarienvogel auf seiner Version (Grund `no_reference`), bis seine laufende Version übersteuert wird. Wird die Schranke erst nach dem Update des Kanarienvogels
eingeschaltet, fehlt die Basislinie (`no_baseline`), und nichts wartet. Damit eine angehaltene oder unklare Version
weiterläuft, `POST /admin/ollama-update/quality/override` mit `{"version": "<Version des Kanarienvogels>", "reason":
"<Begründung>"}` senden; die Begründung steht im Protokoll. `GET /admin/ollama-update` zeigt die Schranke unter
`quality_gate`, den Knoten unter `ollama_update.quality`, das Entscheidungsprotokoll als Ereignis `ollama_quality`.
Gespeichert werden nur Probennamen und Ergebniscodes, nie Prompts oder Antworten. Ein Durchgang zählt auf dem
Kanarienvogel als laufende Anfrage, wie ein Benchmark; Anfragen erreichen ihn weiterhin. Wie die Sperre bei
RAM-Auslagerung hält sie nur den automatischen Rollout an.

**Release-Quelle** (Router 0.41.0, ADR-0117): `modes.ollama_update.release_source` wählt, woher der Router die neueste
Version erfährt. `github` (Standard) liest wie bisher die GitHub-API unter `release_url`. `document` liest unter
`release_url` ein neutrales Release-Dokument, etwa von einem Spiegel oder einem internen Verzeichnis ohne GitHub-Zugang:

```json
{"version": "0.35.1",
 "files": {"windows/amd64": {"url": "https://mirror.example.net/ollama/v0.35.1/ollama-windows-amd64.zip",
                             "sha256": "<64 Hex-Ziffern>", "size": 1900000000}}}
```

Die Regeln sind streng (ADR-0124): endgültige HTTPS-URL (einfaches HTTP nur an `127.0.0.1`/`::1`), keine Umleitung,
höchstens 64 KiB, 20 s, `version` in der Versionsschreibweise des Agenten, `sha256` mit 64 Hex-Ziffern, `size` in Byte,
und jede `url` endet auf den Archivnamen, den der Agent für diese Plattform erwartet. Plattformen ohne Agent-Archiv werden
übersprungen; ein fehlerhafter Eintrag für eine bekannte Plattform verwirft das ganze Dokument, und der Router behält die
zuletzt bekannte Version (Problem `ollama_version_check_failing` nach drei Tagen ohne erfolgreiche Prüfung). Das Dokument nennt nur die Version
und die erwarteten Hashes. Der Agent lädt weiterhin von seiner eigenen Quelle `ollama_update.source` im Layout
`<source>v<version>/<archiv>` und `<source>v<version>/sha256sum.txt` und lehnt einen Auftrag ab, dessen Hash nicht zur
`sha256sum.txt` dieser Quelle passt. Für einen Spiegel zeigen also beide Seiten auf ihn: der Router auf das Dokument, jeder
Agent mit `ollama_update.source` auf das Verzeichnis. Am Agenten ändert sich nichts.

**Wecken im Protokoll:** Jeder Weckversuch erscheint im Entscheidungsprotokoll als Ereignis `wol` mit dem Feld `waker`
(`wol` oder dem Namen aus `router.wakers`); das Journal schreibt `WOL <knoten> (<mac>)` oder `wake via <wecker> <knoten>
(<host> HTTP <status>)`. Konnte ein Wecker nichts senden, steht dort `wake <knoten> via <wecker>: ... (<art>)` mit einer festen
Art: `wake_no_mac`, `wake_send_failed`, `wake_unknown_waker`, `wake_secret_missing`, `wake_unreachable`, `wake_redirect`,
`wake_refused`; dann wartet der Router nicht, sondern antwortet sofort mit 503. Konfiguration:
[configuration.de.md](configuration.de.md#knoten-wecken).

## Secrets-Renderer

`render-env.sh` rendert `secrets.env` vor jedem Start des Routers (`skirnir-router-secrets.service`) und mit dem optionalen
Timer täglich (`skirnir-router-secrets-refresh.service`, startet den Router neu, wenn sich die Datei geändert hat). Seine
Ausgabe steht im Journal: `journalctl -u skirnir-router-secrets -u skirnir-router-secrets-refresh`. Jeder Lauf endet mit einer
Zustandszeile ([install-router.de.md](install-router.de.md#secrets), ADR-0104, ADR-0180):

| Zustand | Bedeutung | Nächster Schritt |
|---|---|---|
| `STATE: written` | Die Datei wurde ersetzt; die Zeile davor nennt, wie viele der Namen vorhanden waren. | Keiner. Als `missing in the source` gemeldete Namen stehen einfach nicht in der Datei. |
| `STATE: unchanged` | Gleicher Inhalt wie bisher. | Keiner. |
| `STATE: kept` | Die bestehende Datei bleibt: Der Secret-Store hat die Anmeldung abgelehnt oder mit einem anderen Status unter 500 beantwortet (`refused the login (HTTP ...)`), `SECRET_FILE` fehlt, ein Name liess sich aus einem Grund nicht abrufen, den ein neuer Versuch nicht ändert (`fetch failed (HTTP 4xx)`, ein 200 ohne Wert), oder die Quelle enthält keinen der Namen. | Beheben, was die Zeile davor nennt; der nächste Lauf oder `systemctl start skirnir-router-secrets` rendert erneut. Um die Datei bewusst zu leeren, sie von Hand löschen. |
| `STATE: not-ready` | Die bestehende Datei bleibt: Der Secret-Store hat nicht geantwortet (`secret store not reachable`) oder mit einem 5xx-Status geantwortet, bei der Anmeldung oder für einen Namen (`secret store not ready ...`; ein vorübergehender Fehler lässt nichts wegfallen). Typisch für einen Secret-Store, der nach dem Router-Host startet. Der Lauf endet mit Exit-Code 75; jeder andere Zustand endet mit 0. | Zunächst keiner: Die Unit des Timers versucht es alle 30 s erneut, höchstens 40-mal je Stunde; danach gilt der Lauf als fehlgeschlagen (`systemctl status skirnir-router-secrets-refresh`), und der nächste Timer-Lauf beginnt von vorn. Bleibt es dabei, den Store und `SECRET_STORE_DOMAIN` prüfen. |
| `STATE: not-configured` | Keine `render-env.conf`: `secrets.env` wird von Hand gepflegt. | Keiner, oder eine Quelle einrichten. |
| `STATE: refused` | `render-env.conf`, `SECRET_STORE_AUTH_FILE` oder `SECRET_FILE` hat eine Prüfung nicht bestanden (Besitzer, Modus, ein Pfad, den der Router schreiben darf), die Konfiguration ist unvollständig, oder `SECRET_SOURCE` ist unbekannt. | Die Datei beheben, die die Zeile davor nennt. |

Die beiden Units behandeln `not-ready` verschieden (ADR-0180). `skirnir-router-secrets.service`, die vor dem Start des
Routers läuft, wertet Exit-Code 75 als Erfolg (`SuccessExitStatus=75`) und versucht nie erneut: Der Router startet sofort
mit der `secrets.env`, die er hat. `skirnir-router-secrets-refresh.service`, die der Timer 40 s nach dem Booten und täglich
startet, versucht es erneut (`Restart=on-failure`, `RestartSec=30`, `StartLimitBurst=40` in `StartLimitIntervalSec=3600`)
und startet den Router neu, sobald ein Lauf eine geänderte Datei geschrieben hat. Ohne den Timer gibt es keinen neuen
Versuch.

Ein Wert mit Zeilenumbruch wird nie geschrieben (er würde eine weitere Variable in der Umgebung der Router-Unit beginnen);
der Name wird gemeldet und übersprungen. Kein Secret-Wert erscheint in der Ausgabe.

## Schlüsselwechsel

Der Signierschlüssel der Agenten lässt sich ohne Lücke wechseln
([ADR-0058](adr/0058-rotate-the-agent-signing-key-with-several-trusted-keys.md)):

1. Den nächsten Schlüssel erzeugen: `python deploy/agent_keys.py --keys <ordner> next` (oder `deploy.py --new-agent-key`); er
   zeigt den öffentlichen Teil.
2. Ihn auf allen Knoten in `update.public_keys` eintragen. Auf Windows-Knoten erledigt
   `agent\Set-UpdateKey.cmd -Step Add -Key <öffentlicher Schlüssel>` das als Administrator, mit Sicherung, `check-config` und
   Rückweg.
3. Das Signieren umstellen: `python deploy/agent_keys.py --keys <ordner> use-next` (oder `deploy.py --use-next-agent-key`); der
   alte Schlüssel wird als ausgemustert aufbewahrt.
4. Jeden Knoten eine mit dem neuen Schlüssel signierte Version installieren lassen. Ein Knoten, der ihm noch nicht vertraut,
   behält seine Binary und meldet eine ungültige Manifest-Signatur.
5. Den alten öffentlichen Schlüssel von den Knoten entfernen: `Set-UpdateKey.cmd -Step Complete -Key <neuer öffentlicher Schlüssel>`
   (der neue Schlüssel wird `update.public_key`).

**Signierschlüssel verloren** ([ADR-0066](adr/0066-explicit-agent-key-creation-and-lost-key-recovery.md)):
`python deploy/agent_keys.py --keys <ordner> replace-lost "<grund>"` (oder `deploy.py --replace-lost-agent-key "<grund>"`)
erzeugt einen neuen samt Protokoll, und jeder Knoten braucht `Set-UpdateKey.cmd -Step Replace -Key <neuer öffentlicher Schlüssel>`
(unter Linux `update.public_key` von Hand setzen), bevor er wieder ein Release annimmt. Keines der Werkzeuge legt stillschweigend
einen Schlüssel an: `create` (oder `deploy.py --create-agent-key`) ist nur für eine neue Installation.

## Was sichern

Skirnir hat keine eigene Backup-Funktion; diese Dateien mit dem Werkzeug sichern, das ohnehin läuft. Die Pfade sind die
Standards von `install.sh` und vom `setup` des Agenten; ein anderes `--config-dir`, `router.state_dir` oder `identity.dir`
verschiebt sie.

**Router**

| Was | Standardpfad | Warum |
|---|---|---|
| Konfigurationsordner | `/etc/skirnir-router/` | `config.yaml` (schreiben nur Root-Werkzeuge, nie der Router), die Zertifikate in `certs/` (oder `tls/` bei älteren Installationen) und der Release-Ordner `agent/` (`manifest.json` und die signierten Agent-Binaries; lassen sich auch erneut aus einem Release kopieren). |
| Quelle der Secrets | der eigene Secret-Store und `/etc/skirnir-router-secrets/render-env.conf` mit dem Zugang dazu (mit `SECRET_SOURCE=file`: statt des Stores die Datei, die `SECRET_FILE` nennt) | `secrets.env` wird daraus erzeugt und lässt sich neu erzeugen: die Quelle sichern, nicht die erzeugte Datei. Wer `secrets.env` von Hand pflegt, hat sie als Quelle. Die Zugangsdatei enthält ein Geheimnis; ihr Backup so geschützt halten wie die Datei selbst. |
| Zustandsordner (`router.state_dir`) | `/var/lib/skirnir-router/` | Alles, was der Router selbst schreibt, siehe nächste Tabelle. Ohne `state_dir` liegen diese Dateien neben der `config.yaml`. |
| Session-Datenbank (optional) | die PostgreSQL-Datenbank oder die SQLite-Datei, die `SKIRNIR_SESSION_DSN` (`session_store.dsn_env`) nennt (ADR-0114) | Sessions (Ereignisse, verwaltete Turns, Verdichtungen, Übergabe-Importe) und die Memory-Outbox. PostgreSQL: mit dessen eigenen Werkzeugen sichern. SQLite: siehe `sessions.db` unten. |
| Gedächtnis-Backend (optional) | ausserhalb von Skirnir (Hindsight) | Dort liegt das Langzeitgedächtnis; sichern, wie dieser Dienst es beschreibt. |
| Logs | `/var/log/skirnir-router/` | `audit.jsonl` (`client_auth.audit_log`) und, mit `audit_log_max_mib`, seine rotierten Generationen `audit.jsonl.1` ... (ADR-0132), falls der Audit-Verlauf gebraucht wird. |

Dateien im Zustandsordner:

| Datei | Inhalt | Wenn sie fehlt |
|---|---|---|
| `nodes.json` | Knotenregister: öffentlicher Schlüssel, Freigabezustand, Policy und Fakten je Agent | jeder Knoten erscheint als wartend und muss neu freigegeben werden. Eine Datei, die der Router nicht lesen kann, bleibt als `nodes.json.corrupt-<UTC-Zeit>` erhalten und wird nie überschrieben (Problem `node_register_damaged`, ADR-0200) |
| `roles.yaml` | was die Web-UI geändert hat: Rollen, Modelle, Einstellungen, in der UI angelegte Clients (Token-Hashes) | die UI-Änderungen sind weg; es gilt nur die `config.yaml` |
| `deletions.jsonl` | Löschjournal, nur IDs (ADR-0076) | eine zurückgespielte Datenbank bringt gelöschte Sessions und Gedächtnis zurück; siehe unten |
| `sessions.db` (bei `sqlite:///sessions.db`; der Name ist frei) | der SQLite-Session-Store: Session-Inhalte und die Memory-Outbox, nur für den Besitzer lesbar (0600). Bei laufendem Router nur mit `sqlite3 sessions.db ".backup /backup/sessions.db"` kopieren; eine einfache Kopie kann verpassen, was noch in `sessions.db-wal` steht. Bei gestopptem Router genügt eine Kopie der Datei | gespeicherte Sessions und offene Memory-Aufträge sind weg; der Router legt einen leeren Store an |
| `usage.json` | Nutzung je Client und Monat, auch die Cloud-Ausgaben je Anbieter | das monatliche Cloud-Budget beginnt wieder bei null |
| `metrics.json`, `perf.json` | kumulierte Zähler; gemessene Geschwindigkeit je Modell und Knoten für den Katalog | Zähler und Geschwindigkeitswerte beginnen von vorn |
| `events.jsonl` | das Ereignis- und Entscheidungsprotokoll, das die Web-UI zeigt | nur Verlauf |
| `requests.jsonl` | Entscheidungsbeobachtung (`decision_engine.observe_all`) | nur Beobachtungsdaten |
| `ollama-latest.json` | zuletzt bekanntes Ollama-Release | nichts, wird neu geholt |
| `temporary_grants.json` | die gerade laufenden befristeten Client-Freigaben, nur damit ihr Ende nach einem Absturz ins Audit-Log kommt (ADR-0173) | nichts: Freigaben werden daraus nie wiederhergestellt; nur dieser Ende-Eintrag fehlt |

Die optionale Entscheidungsaufzeichnung schreibt an ihren eigenen Pfad (`decision_engine.capture.path`, Standard
`/var/lib/skirnir-router/decisions.jsonl`), standardmässig also in den Zustandsordner.

**Knoten und Betreiber**

| Was | Standardpfad | Warum |
|---|---|---|
| Agent-Konfiguration | Windows `C:\ProgramData\skirnir-agent\config.yaml`, Linux `/etc/skirnir-agent/config.yaml` | Router-URL, `update.public_key(s)`, Kinder und lokale Einstellungen |
| Agent-Identität | das `identity.dir`: Windows `C:\ProgramData\skirnir-agent\identity\`, Linux (nach `setup`) `/var/lib/skirnir-agent/identity/` | `agent-identity.key` ist die Identität des Knotens gegenüber dem Router; `provisioned.json` ist das letzte Paket vom Router und kommt bei der nächsten Verbindung wieder. Unter Windows sind beide per DPAPI an die Maschine gebunden und lassen sich nur auf dieselbe Windows-Installation zurückspielen; nach einer Neuinstallation erzeugt der Agent einen neuen Schlüssel und der Knoten wird neu freigegeben. |
| Update-Signierschlüssel | der Schlüsselordner des Betreibers (`deploy/agent_keys.py --keys <ordner>`), nicht auf dem Router | `agent-update.key`, ein vorbereiteter `agent-update.next.key` und die ausgemusterten Schlüssel. Ohne ihn nimmt kein Knoten ein neues Release an, bis jeder Knoten einem Ersatz vertraut (siehe [Schlüsselwechsel](#schlüsselwechsel), Signierschlüssel verloren). Das Backup offline und verschlüsselt aufbewahren. |

## Ein Backup zurückspielen

Löschungen stehen ausserhalb der Datenbank, nur als IDs, in `deletions.jsonl` im Zustandsordner des Routers
(`router.state_dir`, sonst neben der `config.yaml`; ADR-0076):

1. **Session-Datenbank zurückgespielt** (PostgreSQL, oder die SQLite-Datei bei gestopptem Router zurückkopiert und ihre
   `-wal`- und `-shm`-Dateien entfernt): den Router wie gewohnt starten. Bevor die Outbox etwas
   sendet, wendet er das Journal erneut an; das Log nennt, wie viele Sessions und Operationen wieder da waren und erneut
   gelöscht sind. `deletions.jsonl` nie älter als die Datenbank zurückspielen - aus dem Datenbank-Restore heraushalten.
2. **Hindsight zurückgespielt**: Dokumente gelöschter Operationen sind wieder da. Seitenweise erneut löschen:

   ```bash
   curl -u admin -X POST https://<router>:11435/admin/memory/reconcile-deletions -H 'Content-Type: application/json' \
     -d '{"after": "00000000-0000-0000-0000-000000000000", "limit": 500}'
   ```

   Mit `"after": <next>` wiederholen, bis `next` null ist. `unavailable` zählt Dokumente, für die Hindsight nicht
   antwortete; später erneut laufen lassen.
3. `skirnir_memory_deletions_stuck` beobachten: Löschungen, deren Job tot oder widerrufen endete, brauchen einen Blick.

## Namen

Seit Router 0.2.0 / Agent 0.11.0 folgen die technischen Namen dem Produkt: Paket `skirnir_router`, Dienst und Pfade
`skirnir-router` (`/opt/skirnir-router`, `/etc/skirnir-router`), Agent-Binary `skirnir-agent`, Windows-Dienst `SkirnirAgent`
(„Skirnir Agent“). `deploy.py` zieht eine bestehende Router-Installation einmalig um (Verzeichnisse, Units), das `setup` des
Agenten einen bestehenden Knoten (Verzeichnisse, Dienst, Relay-Aufgabe). Ein Agent, der sich unter dem alten Dateinamen
selbst aktualisiert hat, läuft weiter: Alter Konfigurationspfad, Dienst- und Aufgabenname werden als Rückfall gefunden, bis
`setup` gelaufen ist. Auch die MQTT-Seite ist umgezogen: Basisthema `skirnir-router`, Discovery-Node-ID `skirnir_router`,
unique_ids `skirnir_router_*`, Entitäts-IDs `<domain>.skirnir_*` (seit Router 0.9.0 englisch über `default_entity_id`, siehe
[design/english-names.md](../design/english-names.md)); die retained Themen der alten Namen räumt der Router beim ersten
Connect weg. Home Assistant führt Registereinträge je unique_id, darum müssen angepasste Entitäts-IDs der alten Entitäten einmal
übertragen werden (Betriebsskript über die WebSocket-API); die Recorder-Historie wandert nicht mit.

## Messwerte als Anhaltspunkt

VRAM-Bedarf nach der Formel in [configuration.de.md](configuration.de.md#rollen-und-stufen), gemessen auf einer 32-GB-GPU
(31,8 GiB nutzbar, KV-Cache f16, Ollama 0.33/0.34); Tempo aus dem UI-Benchmark (200 Token, temperature 0, Median aus zwei
Läufen, Kontext 8k).

| Modell | Gewichte GiB | Kontext-Kosten MiB/1k | VRAM @8k / @32k / @64k GiB | gen tok/s | prompt tok/s | Fähigkeiten |
|---|---|---|---|---|---|---|
| qwen3.6:35b-a3b | 20,6 | 1 | 21,4 / 21,4 / 21,5 | 254 | 1219 | vision, tools, thinking |
| qwen3-coder:30b | 17,3 | 98 | 18,9 / 21,2 / 24,2 | 285 | 5964 | tools |
| glm-4.7-flash | 17,7 | 50 | 18,9 / 20,1 / 21,7 | 224 | 10689 | tools, thinking |
| granite4.2:30b | 16,8 | 248 | 19,5 / 25,3 / 33,1 ✗ | 76 | 3478 | tools, thinking |
| gemma4:26b | 16,1 | 12 | 17,0 / 17,3 / 17,7 | 233 | 1822 | vision, tools, thinking |
| gpt-oss:20b | 12,0 | 2 | 12,8 / 12,8 / 12,9 | 270 | 6712 | tools, thinking (kein `structured`) |
| gemma4:12b (kleinere zweite GPU) | 7,8 | 2 | 8,6 / 8,6 / 8,7 | 71 | 1277 | vision, tools, thinking |
| granite4.2:8b | 5,0 | 162 | 7,0 / 10,8 / 15,9 | 213 | 7919 | tools, thinking |

Modelle mit hybrider Attention (qwen3.6, gemma4, gpt-oss) kosten pro Kontext-Token praktisch kein VRAM; granite und die
Coder-Modelle zahlen spürbar. Thinking-Modelle erzeugen ohne `think: false` unsichtbare Denk-Token – die Antwortdauer ist dann
kein Maß für das Tempo. Neu messen, wenn Ollama, Treiber oder KV-Cache-Typ wechseln.
