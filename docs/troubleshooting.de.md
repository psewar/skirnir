# Fehlersuche

**Deutsch** · [English](troubleshooting.md) · [README](../README.de.md)

Mit den Logs und der Posture anfangen:

```bash
journalctl -u skirnir-router -f                                         # Router-Log; Posture-Befunde beim Start (Zeilen "posture …")
python3 /opt/skirnir-router/router.py --check /etc/skirnir-router/config.yaml --files
python3 /opt/skirnir-router/router.py --posture /etc/skirnir-router/config.yaml
```

Jede Antwort trägt `X-Skirnir-Request-Id`; dieselbe ID steht im Entscheidungsprotokoll (`/admin/state`, Web-UI *Entscheidungen*, nach der ID filtern)
und bei Abweisungen im Audit-Log (`client_auth.audit_log`, z. B. `/var/log/skirnir-router/audit.jsonl`).

Was der Router selbst für falsch hält, steht auf der Startseite der Web-UI unter *Braucht Aufmerksamkeit*, in `GET /admin/problems` und als
`skirnir_problem` in `/metrics`, mit einem festen Code je Fall ([operations.de.md](operations.de.md#probleme)).

## Steuer-Port (11435)

| Symptom | Ursache und Abhilfe |
|---|---|
| **503** auf jeder Seite, auch über Loopback | Keine `control_auth.users`. Bei einer Neuinstallation `router.py --init` ausführen, sonst einen Benutzer mit einem Hash aus `router.py --hash` eintragen ([ADR-0053](adr/0053-control-port-requires-users-even-on-loopback.md)). |
| **401** | Falscher Benutzer oder falsches Passwort. Nach wiederholten Fehlversuchen von einer Adresse antwortet der Router eine Minute lang mit **429**. |
| **403** „CSRF protection“ | Eine Nicht-GET-Anfrage an `/admin/*` ohne den Header `X-Skirnir-UI: 1` ([ADR-0042](adr/0042-admin-writes-require-a-custom-header.md)); Skripte müssen ihn senden, die Web-UI tut es. |
| **403** „admin access is not allowed from this address“ | Die Adresse liegt außerhalb von `router.admin_networks` ([ADR-0143](adr/0143-the-admin-part-of-the-control-port-answers-only-configured-networks.md)). In `config.yaml` ergänzen (die Web-UI kann die Liste nicht ändern) und neu laden; hinter einem Reverse-Proxy sieht der Router dessen Adresse. |
| Von einem anderen Rechner nicht erreichbar | `control_listen` ist nicht gesetzt (Standard `127.0.0.1:11435`), oder eine Firewall sperrt 11435. |

## API-Port (11434)

| Status | Ursache und Abhilfe |
|---|---|
| **401** | Unter `client_auth.mode: enforce` hat die Anfrage keine gültige Identität: kein Token, ein falsches Token (Audit `auth_denied`, gezählt als `bad_token`; ein falsches Token fällt nie auf die Quell-IP zurück) oder eine nicht eingetragene Adresse. Den Header prüfen (`Authorization: Bearer <token>`, bei Anthropic-Clients `x-api-key`). |
| **403** | Der Client ist bekannt, darf das aber nicht: Rolle nicht in `roles`, ein konkreter Modellname ohne `models: true`, oder `inference: false` (Audit `forbidden`). |
| **429** | `requests_per_minute` überschritten (Audit `rate_limited`) oder mehr als `max_concurrent` laufende Anfragen (Audit `concurrency_limited`, `Retry-After: 1`). Die Grenze für diesen Client anheben. |
| **413** | Body über dem `max_body_mib` des Clients (Standard 16, Audit `body_too_large`) oder über den globalen Grenzen (`max_images` 16, `max_tools` 128, `max_messages` 1000, Body 64 MiB). |
| **400** mit Klartext | Keine Stufe der Rolle hat eine Fähigkeit aus `routing.require`. |
| **400** `context_too_large` | Die Rolle hat die [Kontext-Passung](configuration.de.md#rollen-und-stufen) an, und keine Stufe, die die Anfrage nutzen darf, fasst Prompt und Antwortreserve; der Text nennt die Zahlen. Verlauf kürzen oder verdichten, ein `num_ctx`, das der Client selbst schickt, erhöhen oder weglassen (es begrenzt die lokalen Stufen) oder der Rolle eine Stufe mit größerem Kontext geben. |
| **404** | Unbekannte Rolle oder unbekanntes Modell, oder ein konkreter Cloud-Modellname (nur über Rollen aufrufbar). |
| **503** mit Grund-Code | Kein Platz: kein Knoten online, `gpu_busy`, `vram_full`, `memory_pressure` (`Retry-After` 60 s), `server_busy` und `server_starting` (`Retry-After` 30 s), `node_measuring` (auf dem Knoten des angehaltenen Servers läuft eine Messung oder ein Benchmark, `Retry-After` 60 s), Warteschlange voll (`max_queue`) oder Wartebudget überschritten. Anthropic-Clients bekommen stattdessen **529** `overloaded_error`. |
| **503** `model_failing`, oder Anfragen gehen plötzlich an eine tiefere Stufe | Ein Modell scheitert auf einem Knoten wiederholt, zum Beispiel mit HTTP 500 bei einer bestimmten Art Anfrage; sein Breaker auf diesem Knoten ist offen (`Retry-After` 30 s), und das Problem `model_failing` nennt Knoten und Modell. Die übrigen Modelle des Knotens bedienen weiter. Das Server-Log des Knotens für dieses Modell prüfen (ADR-0219). |
| **424** `rerank_unavailable` | Gerade kann kein Knoten reranken ([reference.de.md](reference.de.md#optionaler-rerank-endpunkt)). |
| **501** auf `/v1/embeddings` | Das Modell ist ein Chat-Modell; Embeddings brauchen ein Embedding-Modell auf dem Knoten. |

Im observe-Modus werden Unbekannte bedient und als `auth_missing` protokolliert; auf `enforce` umstellen, sobald jeder Client
sein Token hat.

## GPU-Knoten und Agenten

| Symptom | Ursache und Abhilfe |
|---|---|
| Agent bleibt *wartend* | Noch nicht freigegeben. Den Fingerprint mit `skirnir-agent identity` auf dem Knoten vergleichen (Administrator/root), dann in der Web-UI unter *Knoten* freigeben. |
| Agent erscheint gar nicht | Der Tunnel scheitert: `skirnir-agent status`, das Agent-Log (Windows `C:\ProgramData\skirnir-agent\logs\agent.log`, Linux `journalctl -u skirnir-agent`), die Router-Adresse in der Konfiguration und die Firewall für 11435 prüfen. |
| TLS- oder Zertifikatsfehler auf einem Agenten | Der Knoten vertraut dem Zertifikat des Routers nicht. Ein öffentliches Zertifikat nutzen oder `router.ca_file` auf die private CA setzen ([install-agent.de.md](install-agent.de.md#dem-router-zertifikat-vertrauen)); `skirnir-agent check-config` lehnt eine unbrauchbare CA-Datei ab. |
| TLS-Fehler in Home Assistant oder anderen Clients | Dieselbe Ursache: Der Client muss dem Zertifikat auf 11434 vertrauen (öffentliches Zertifikat oder die private CA im Zertifikatsspeicher des Clients). |
| Agent lehnt nach einem Update seine Konfiguration ab | Ein unbekannter Schlüssel auf oberster Ebene; `skirnir-agent check-config` nennt ihn ([ADR-0051](adr/0051-agent-rejects-unknown-top-level-configuration-keys.md)). Seit Agent 0.44.2 auch eine `router.url` mit `http://`: auf `https://` umstellen oder den Grund in `router.allow_plain_http` nennen ([install-agent.de.md](install-agent.de.md#dem-router-zertifikat-vertrauen), [ADR-0192](adr/0192-the-agent-refuses-a-plain-http-router-url-unless-a-reason-is-configured.md)). |
| Anfragen an einen Knoten weichen mit 503 `request_limit_on_node` aus | Der Agent des Knotens trägt schon 128 Anfragen oder Anfragekörper von 256 MiB zugleich (Agent 0.44.2, [ADR-0191](adr/0191-the-agent-bounds-the-requests-it-carries-through-the-tunnel.md)); `refused_at_limit` in `skirnir-agent status` zählt sie. Weit über dem, was die Zulassung einem Knoten schickt: nach einem sehr hohen `max_inflight` oder einem Client suchen, der den Router flutet. |
| Ollama-Update abgelehnt, Art `installed_unknown` | Der Agent kennt die installierte Ollama-Version nicht (läuft nicht, sein Programm wird nicht gefragt, weil andere es ändern können). Ollama einmal starten, seinen Ordner nur für die Administratoren beschreibbar machen oder `ollama_update.allow_downgrade` setzen ([ADR-0193](adr/0193-the-agent-refuses-an-ollama-update-when-it-does-not-know-the-installed-version.md)). |
| Update abgelehnt, „ungültige Manifest-Signatur“ | Der Knoten vertraut dem Signierschlüssel nicht; mit `Set-UpdateKey.cmd` oder `update.public_keys` ergänzen ([operations.de.md](operations.de.md#schlüsselwechsel)). Art `downgrade`: Das Release ist älter als der laufende Agent. |
| Knoten zeigt keine Modelle / Rolle nicht bedienbar | Ollama auf `127.0.0.1:11434` nicht erreichbar, oder die Modelle der Rolle sind auf diesem Knoten nicht geladen. |
| Knoten bleibt `busy` | Ein Spiel oder fremde GPU-Last; `skirnir-agent game` zeigt die Spielerkennung, `skirnir-agent gpu` die Sensoren, `/admin/state` `game_heavy` und seinen Grund. |
| Modell langsam | Ein Teil liegt im Arbeitsspeicher: Problem `ram_spill`, Home Assistant `binary_sensor.skirnir_node_<knoten>_ram_spill` ([operations.de.md](operations.de.md#home-assistant-entitäten)), der Header `X-Skirnir-Offload` der Antwort und je Modell `loaded_memory` in `/admin/state`. `ollama_env` und `posture` (`ollama_parallel_large_context`) des Knotens zeigen dort, ob `OLLAMA_NUM_PARALLEL` einen großen Kontext vervielfacht. |
| Messungen eines OpenAI-kompatiblen Knotens widersprechen sich | Der Server lief vielleicht in zwei Konfigurationen (Experten-Budget, Kontext, Cache-Typ). `X-Skirnir-Upstream-Profile` der Antworten oder `upstream_profile` in `/admin/state` vergleichen: Label, aufgeführte Startargumente, Digest; ein anderer Digest ist eine andere Konfiguration. `null` oder kein Header: `tunnel.upstream_profile` im Agenten angeben ([reference.de.md](reference.de.md#optionaler-openai-kompatibler-knoten)). Lehnt der Agent dann seine Konfiguration ab, hat ein aufgeführter Wert nicht seine angegebene Art (`number`, `flag`, Liste erlaubter Werte: die Art korrigieren oder eine Option ohne Wert als `flag` angeben), oder ein aufgeführter Name oder Wert sieht wie ein Geheimnis, ein Pfad oder eine Adresse aus und verließe den Knoten; ihn weglassen und das Label nutzen. |
| Leere Antwort, nur Denken oder ein Tool-Call als Text | Das Modell hat sein Token-Limit fürs Denken verbraucht (Ollama verwirft den Denktext: `done_reason: length` ohne Text) oder einen Aufruf geschrieben, den die Rettung nicht herauslösen kann (Protokoll `toolcall_lost`). Für die Rolle das [Wiederholen einer Antwort](configuration.de.md#rollen-und-stufen) einschalten (`answer_retry`, nur nicht gestreamte Antworten): Der Router fragt einmal das Modell einer späteren Stufe; `X-Skirnir-Retry` und das Protokollereignis `answer_retry` zeigen es. Sonst `num_predict` erhöhen oder das Denken für dieses Modell ausschalten. |
| Eine gestreamte Antwort endet mit `ended the stream before its final chunk`, `connection lost before the final chunk` oder `timed out before the final chunk` | Der Knoten oder Anbieter hat vor seinem letzten Chunk aufgehört zu senden, oder die Verbindung ist abgerissen (Router 0.72.0, [ADR-0201](adr/0201-a-relayed-stream-that-ends-before-its-final-chunk-is-an-error.md)). Das Protokollereignis `stream_cut` nennt Knoten und Art (`incomplete`, `dropped`, `timeout`), und der Circuit Breaker des Knotens zählt es. Den Knoten ansehen: Log des Agenten und `skirnir-agent status` (Tunnel neu aufgebaut, Ollama abgestürzt oder ohne Speicher), das Log von Ollama; `timeout` heißt, `request_timeout_s` lief mitten in der Antwort ab. Der Client kann neu fragen; der Router wiederholt keine gestreamte Antwort ([clients.de.md](clients.de.md#abgebrochene-stream-antworten)). |
| Eine JSON-Antwort ist kein JSON oder passt nicht zum Schema | Das Modell hat `format` / `response_format` nicht beachtet (eine Antwort in Code-Zäunen oder mit Begleittext, ein fehlendes Feld), oder der bedienende Knoten setzt das Schema nicht durch. Ist für die Rolle das [Wiederholen einer Antwort](configuration.de.md#rollen-und-stufen) an, wird eine solche nicht gestreamte Antwort als `format_invalid` beurteilt (Router 0.56.0) und einmal dem Modell einer späteren Stufe gestellt; `X-Skirnir-Answer-Check` oder `X-Skirnir-Retry` zeigen es. Regeln, die der Router nicht kennt (`pattern`, `format`, `$ref`), werden nicht geprüft. Eine Antwort, die das Token-Limit abgeschnitten hat (`done_reason: length`, `finish_reason: length`), wird nicht gegen das Format beurteilt und nicht wiederholt, weil eine spätere Stufe dasselbe Limit bekäme: `num_predict` / `max_tokens` erhöhen. Ein `anthropic`-Anbieter bekommt das Format gar nicht, darum wird auch seine Antwort nicht dagegen beurteilt. Sonst der Rolle ein Modell geben, das Schemas folgt, oder das Modell (auch ein `anthropic`-Modell) im Katalog mit `capabilities: {structured: false}` markieren, damit Schema-Anfragen es überspringen. |
| Jeder Turn eines Agenten-Gesprächs startet langsam | Die Turns landen auf verschiedenen Knoten mit demselben Modell, und jeder berechnet den ganzen Prompt neu (`X-Skirnir-Node` wechselt). `routing.session_id` schicken oder für die Rolle die [Präfix-Affinität](configuration.de.md#rollen-und-stufen) einschalten (`prefix_affinity`): Der `routing`-Block sagt dann `affinity: "prefix"`, und `reason: affinity`, wenn der Knoten des Gesprächs wieder bedient hat. Ein Systemprompt, der sich jeden Turn ändert (ein Zeitstempel darin), ist jedes Mal ein neues Gespräch. |
| Ollama-Rollout bleibt nach dem Kanarienvogel stehen | Probleme `ollama_rollout_held` und `ollama_update_spill`: Seit dem Update liegt ein Modell mehr im Arbeitsspeicher als unter der vorigen Version; Umgebung des Knotens prüfen (z. B. `OLLAMA_NUM_PARALLEL`, Kontextgrösse) oder die anderen von Hand aktualisieren ([operations.de.md](operations.de.md#ollama-updates)). |
| Ollama-Rollout bleibt nach dem Kanarienvogel stehen, keine Auslagerung | Problem `ollama_update_quality`: Ein Modell scheitert unter der neuen Version an mehr Proben der Qualitätsschranke (`kinds` sagt wie, etwa `no_call` für einen verlorenen Tool-Call); die Probe von Hand auf dem Kanarienvogel versuchen. `ollama_update_quality_unclear`: Der Durchgang überschritt sein Zeitbudget (`budget`), die Probendatei änderte sich nach der Basislinie (`probes_changed`) oder ein Modell ließ sich nicht vergleichen (`nothing_compared`, etwa nach dem Update verschwunden); `baseline_budget`: Die Basislinie des Kanarienvogels wurde nicht rechtzeitig fertig, darum wird er nicht aktualisiert (`quality_pass_budget_min` erhöhen oder den Probensatz kürzen; die Übersteuerung gilt hier nicht); `no_reference`: Der Kanarienvogel fährt eine Version, die die Schranke angehalten hat, und die Proben haben sich seit der Basislinie davor geändert (diese Version übersteuern, wenn ihre Antworten stimmen). Sind die Antworten in Ordnung, `POST /admin/ollama-update/quality/override` mit Version und Begründung ([operations.de.md](operations.de.md#ollama-updates)). |

Agent-Befehle zur Diagnose: `skirnir-agent check-config` (Konfiguration), `status` (Dienst und `/health`), `gpu` (Messquelle und
Sensoren), `identity` (Fingerprint), `game` (Spielerkennung und Speicher).

## Gedächtnis-Zustände

Anfragen mit Gedächtnis-Recall tragen `X-Skirnir-Memory-State` ([design/hindsight-memory.md](../design/hindsight-memory.md)):

| Zustand | Bedeutung |
|---|---|
| `available` | Das Gedächtnis hat geantwortet; keine Fakten heißt kein passendes Wissen. |
| `bank_missing` | Unter diesem Scope und Namespace-Schlüssel wurde nie etwas gespeichert (auch nach einem Wechsel des Namespace-Schlüssels). |
| `skipped:tools` | Die Anfrage trägt Werkzeuge, und die Projektfreigabe setzt `recall_into_tools: true` nicht ([ADR-0059](adr/0059-no-automatic-recall-into-requests-with-tools.md)). Weitere `skipped:<grund>`: `no_messages`, `last_not_user`, `content_not_text`. |
| `query_filtered` | Der Filter für sensible Daten hat die Abfrage nicht hinausgelassen; expliziter Recall antwortet 403. |
| `unavailable`, `unavailable:<art>` | Keine brauchbare Antwort (`timeout`, `transport`, `protocol`, `upstream_auth`, `upstream_rejected`). Mit `fail_open: true` läuft die Inferenz ohne Fakten weiter, sonst 503. |

Ein Client, der den Header nicht liest, fällt trotzdem auf, wenn sein Recall wegen Werkzeugen übersprungen wird, etwa
ein Home-Assistant-Eintrag, nachdem dort eine Werkzeug-API eingeschaltet wurde
([ADR-0090](adr/0090-report-recall-skipped-for-tools-per-client.md)): Die Übersicht und `/admin/context`
(`recall_skipped_for_tools`) nennen den Client, sein Projekt, seit wann und wie viele Anfragen, bis eine Stunde nach
seiner letzten solchen Anfrage. `skirnir_memory_recall_skipped_for_tools_clients` zählt diese Clients, und das Log meldet
einmal je Client und Stunde, dass es geschehen ist, ohne Namen. Soll der Client die Fakten bekommen,
`recall_into_tools: true` in seiner Freigabe setzen; damit erreichen Fakten ein Modell, das Werkzeuge aufrufen kann.
Sonst seinen Recall abschalten oder es so lassen.

Ein Eintrag in einen gemeinsamen Bereich mit `review: true` antwortet mit 202 und dem Zustand `awaiting_review` und
wird von niemandem abgerufen, bis ein Prüfer ihn freigibt ([ADR-0145](adr/0145-writes-into-a-shared-memory-scope-can-wait-for-a-reviewer.md)): als Prüfer mit
`python tools/memory_review.py list --project <alias>` auflisten und entscheiden. Ein 429 auf einen solchen Eintrag
heißt, dass dieser Schreiber schon `review_max_held` wartende Einträge im Bereich hat; andere Schreiber sind nicht
betroffen. `/admin/context` zeigt die wartenden Einträge je Bereich als `review_held`.

Gemeinsame Skills (`kind: skills`, [ADR-0198](adr/0198-agents-share-reviewed-skills-through-a-skills-scope.md)) antworten
mit einem `kind`, wo der Aufrufer etwas tun kann: 409 `proposal_open` (für diesen Namen wartet schon ein Vorschlag; ihn
zurückziehen oder einen Prüfer entscheiden lassen), 409 `skills_full` (`skills_max` freigegebene Namen), 429
`review_backlog_full` (von diesem Schreiber warten `review_max_held` Vorschläge), 403 `self_approval` (ein anderer Prüfer
muss freigeben), 403 `published` (nur ein Prüfer zieht einen freigegebenen Skill zurück), 409 `not_open` (schon
entschieden). Ein 400 oder 413 nennt die Regel, gegen die ein `SKILL.md` verstößt
([ADR-0199](adr/0199-a-proposed-skill-is-refused-never-repaired.md)); den Text korrigieren und neu vorschlagen, der
Router repariert ihn nie. Ein Skill, den `skill_list` unter `withheld` nennt, besteht den Inhaltsfilter nicht mehr und wird
nicht ausgeliefert. Ein 403 bei Recall, Retain oder einem `memory_*`-Werkzeug für ein Projekt, das an einen Skills-Scope
gebunden ist, ist erwartet: Ein Skills-Projekt bedient nur die Skill-Aufrufe, ein Fakten-Projekt nie.
