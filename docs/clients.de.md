# Clients anbinden

**Deutsch** · [English](clients.md) · [README](../README.de.md)

Clients sprechen den API-Port **11434** an. Jeder Client bekommt eine eigene Identität und ein eigenes Token (Web-UI, Tab
*Clients*, oder `client_auth.clients` in der Konfiguration, siehe
[configuration.de.md](configuration.de.md#client-identitäten-auf-dem-inferenz-port)); das Token wird einmal angezeigt. Clients
fragen nach einer **Rolle** wie `standard:latest`, nicht nach einem Modell.

| Client | Basis-URL | Modell | Zugangsdaten |
|---|---|---|---|
| Ollama-API (Home Assistant, Node-RED, Skripte) | `https://<name>:11434` | Rolle, z. B. `standard:latest` | `Authorization: Bearer <token>` |
| OpenAI-kompatible Werkzeuge und SDKs | `https://<name>:11434/v1` | Rolle | API-Key = Token |
| Anthropic-SDKs, Claude Code | `https://<name>:11434` | Rolle, z. B. `code:latest` | `ANTHROPIC_AUTH_TOKEN` oder `ANTHROPIC_API_KEY` = Token |
| Clients der Responses-API (Codex CLI, `responses.create` in den OpenAI-SDKs), wenn eingeschaltet | `https://<name>:11434/v1` | Rolle | API-Key = Token |
| Clients, die keinen Header senden können | `https://<name>:11434` | Rolle | Quell-IP (`ip:` im Client-Eintrag) |

Alle Endpunkte: [reference.de.md](reference.de.md#schnittstellen).

## Home Assistant

1. In der Web-UI im Tab *Clients* einen Client `home-assistant` mit den erlaubten Rollen anlegen; das Token kopieren (wird
   einmal angezeigt).
2. In Home Assistant: *Einstellungen → Geräte & Dienste → Integration hinzufügen → Ollama*.
3. URL `https://<name>:11434/`, API-Key = das Client-Token.
4. Modell = der Rollenname, z. B. `standard:latest` (oder `auto:latest` mit der [Auto-Rolle](configuration.de.md#auto-rolle-die-decision-engine)).

Die Integration schickt den Key als `Authorization: Bearer`. Home Assistant muss dem Zertifikat des Routers vertrauen
(öffentlich oder die private CA in seinem Zertifikatsspeicher). Sprachassistenten profitieren von einer Rolle mit
`priority: interactive` und einer `busy_ok`-Stufe, damit sie weiter antworten, während auf einem Knoten gespielt wird. Home
Assistant kann den Router außerdem als Gerät mit Sensoren über MQTT zeigen
([operations.de.md](operations.de.md#home-assistant-entitäten)).

## Node-RED

- Knoten, bei denen sich Header setzen lassen (z. B. *http request*): POST an `https://<name>:11434/api/chat` mit
  `Authorization: Bearer <token>` und einer Rolle als `model`.
- `node-red-contrib-ollama` schickt seinen Key nur an ollama.com und kann sich daher nicht anmelden: Seinem Client stattdessen
  die Quelladresse des Node-RED-Hosts geben (`ip: ["192.0.2.20"]` im Client-Eintrag). Ein falsches Token fällt nie auf die IP
  zurück.

## OpenAI-kompatible Clients und SDKs

```bash
curl https://<name>:11434/v1/chat/completions -H "Authorization: Bearer <client token>" -H "Content-Type: application/json" \
  -d '{"model":"standard:latest","messages":[{"role":"user","content":"Hello"}]}'
curl https://<name>:11434/v1/models -H "Authorization: Bearer <client token>"
```

SDKs: Basis-URL `https://<name>:11434/v1`, API-Key = das Client-Token, Modell = eine Rolle. Der Router übersetzt `/v1` selbst
nach Ollamas `/api/chat`, damit Rollen, Kontextstufen und `keep_alive` gelten; SSE-Streaming, `tools` und `response_format`
funktionieren. `/v1/embeddings` braucht ein Embedding-Modell auf dem Knoten.

Nativ über Ollama:

```bash
curl https://<name>:11434/api/chat -H "Authorization: Bearer <client token>" \
  -d '{"model":"standard:latest","messages":[{"role":"user","content":"Hello"}],"stream":false}'
```

## Anthropic-Clients (Claude Code)

Claude Code und die Anthropic-SDKs sprechen die Messages-API. Zeigen sie auf den Router (`ANTHROPIC_BASE_URL=https://<name>:11434`,
Modell = eine Rolle wie `code:latest`), bekommen sie dasselbe wie alle anderen Clients: die Stufen der Rolle, `num_ctx` der Stufe
(oder den größeren Kontext, mit dem das Modell schon geladen ist), warm zuerst, Warten bei `gpu_busy`, Tool-Call-Rettung,
Client-Identität, Metriken und Entscheidungslog (`via=anthropic`). Ollamas eigenes `/v1/messages` kann das nicht: Es kennt kein
`num_ctx`, das Modell lädt mit Ollamas Default-Kontext neu und verdrängt den Runner, den alle anderen Clients teilen.

| Anthropic | Ollama `/api/chat` |
|---|---|
| `system` (String oder Text-Blöcke, `cache_control` fällt weg) | eine `system`-Nachricht |
| `text`- / `image`-Blöcke (Base64) | `content` / `images`; Bild-URLs → 400 |
| `tool_use` (Assistent) / `tool_result` (Nutzer) | `tool_calls` / je Ergebnis eine `role: tool`-Nachricht, `tool_name` aus der zugehörigen `tool_use`-id; `is_error` → Präfix `Error: ` |
| `thinking` / `redacted_thinking` im Verlauf | fällt weg |
| `role: system` mitten in `messages` (gibt es in der öffentlichen API nicht, Claude Code 2.x schickt es) | eine `system`-Nachricht an derselben Stelle |
| `tools` (`input_schema`) | `tools` als Funktionen; Server-Werkzeuge von Anthropic ohne Schema fallen weg |
| `tool_choice` | `none` lässt die Werkzeuge weg; `any` / `tool` werden zum Systemhinweis (erzwingen kann Ollama keinen Aufruf) |
| `max_tokens`, `temperature`, `top_p`, `top_k`, `stop_sequences` | `num_predict`, `temperature`, `top_p`, `top_k`, `stop` |
| `thinking: {type: enabled\|adaptive}` | `think: true`; fehlend oder `disabled` → `think: false`; `display: omitted` → Denkblöcke ohne Text (mit `ping`-Ereignissen, solange das Modell denkt) |

Antworten tragen `id: msg_<Request-ID>` (wie `X-Skirnir-Request-Id`), die angefragte Rolle als `model`, je einen `thinking`-,
`text`- und pro Aufruf einen `tool_use`-Block und `stop_reason` `tool_use`, `max_tokens` oder `end_turn` (Ollama unterscheidet
Stop-Sequenz und natürliches Ende nicht). Der Stream folgt Anthropics Ereignisfolge: `message_start`, je Block
`content_block_start`/`_delta`/`_stop` (Denken endet mit leerem `signature_delta`, ein Tool-Call ist ein `input_json_delta` mit
den ganzen Argumenten), dann `message_delta` mit den echten Zählern und `message_stop`. Ollama schickt seine Kopfzeilen erst
mit dem ersten Token, bei 196k Kontext bis zu zwei Minuten; nach `router.anthropic.keepalive_s` (15 s) ohne Antwort öffnet der
Router den Stream und schickt `ping`-Ereignisse. Ab dann beendet ein scheiternder Knoten den Stream mit einem `error`-Ereignis,
statt auf den nächsten Kandidaten auszuweichen; schnelle Fehler kommen vorher und behalten den Ausweich.

Fehler in Anthropic-Form `{"type": "error", "error": {"type", "message"}}`. Kein Platz (kein Knoten, `gpu_busy`, `vram_full`,
Wartefrist) ist **HTTP 529 `overloaded_error`** mit `Retry-After`, wo Warten hilft – Claude Code wiederholt 529 von selbst;
Grund-Code und Hindernisse stehen in `error.skirnir`. Ein Prompt, der für jede Stufe einer Rolle mit Kontext-Passung zu
lang ist (`context_too_large`), ist **400** `invalid_request_error`, weil Wiederholen nicht hilft. `count_tokens` liefert eine Schätzung (Zeichen je Token wie die
Kontextprüfung). Claude Code schickt `ANTHROPIC_AUTH_TOKEN` als `Authorization: Bearer` und `ANTHROPIC_API_KEY` als `x-api-key`,
der Router nimmt beides. `anthropic-version` und `anthropic-beta` werden angenommen und nur geloggt.
`router.anthropic.enabled: false` schaltet die Endpunkte ab.

`router.anthropic.think` (auch in den Einstellungen der UI, wirkt ohne Neustart): `auto` folgt dem `thinking`-Block des
Clients, `on` und `off` setzen es fest. Claude Code verlangt bei jedem Zug adaptives Denken; ein Modell, das nur an oder aus
kennt (wie qwen3.8), denkt dann bei jedem Zug, auch beim bloßen Lesen einer Datei. Das Entscheidungslog führt `think` je
Anfrage.

## Clients der Responses-API (Codex CLI)

Codex CLI, `client.responses.create` in den OpenAI-SDKs und Agenten-Frameworks darauf sprechen nur die Responses-API von
OpenAI (`POST /v1/responses`). Mit `router.responses.enabled: true` (vorgegeben aus, gelesen beim Start; Router 0.68.0,
[ADR-0189](adr/0189-the-router-speaks-a-stateless-subset-of-the-openai-responses-api.md)) übersetzt der Router sie wie die
Anthropic-API auf `/api/chat`; Rollen und Stufen, Client-Identität und Rechte, Admission, Memory, die Cloud- und
Datenschutzregeln, Metriken und das Entscheidungslog (`via=responses`) gelten unverändert. Der Router speichert keine
Antworten: Jede Anfrage trägt das ganze Gespräch, wie Codex es mit `store = false` tut.

Codex CLI, `~/.codex/config.toml`:

```toml
model = "code:latest"                   # eine Rolle
model_provider = "skirnir"
model_context_window = 65536            # der Kontext der Rolle, damit Codex rechtzeitig verdichtet
web_search = "disabled"                 # der Router führt keine serverseitigen Werkzeuge aus

[model_providers.skirnir]
name = "Skirnir"
base_url = "https://router.example.org:11434/v1"
env_key = "SKIRNIR_TOKEN"               # das Client-Token, gesendet als Authorization: Bearer
wire_api = "responses"
```

```bash
export SKIRNIR_TOKEN='<client token>'
curl https://router.example.org:11434/v1/responses -H "Authorization: Bearer ${SKIRNIR_TOKEN}" \
  -H "Content-Type: application/json" -d '{"model":"code:latest","input":"Hello"}'
```

| Responses | Ollama `/api/chat` |
|---|---|
| `instructions` und die `system`- / `developer`-Einträge, mit denen `input` beginnt | eine `system`-Nachricht am Anfang; spätere bleiben an ihrer Stelle |
| `input` als String, `message`-Einträge mit `input_text`-, `output_text`- oder `refusal`-Teilen | `user`-, `assistant`-, `system`-Nachrichten |
| `input_image` als Base64-Data-URL (Nutzereingabe, Werkzeugausgabe) | `images`; eine Bild-URL oder `file_id` → 400 |
| `function_call` / `function_call_output` | `tool_calls` der Assistenten-Nachricht davor / je Ergebnis eine `role: tool`-Nachricht, `tool_name` aus dem Aufruf mit derselben `call_id` |
| `reasoning`-Einträge früherer Züge | fallen weg |
| `tools` vom `type: function` | `tools` als Funktionen; jeder andere Typ → 400 |
| `tool_choice` | `none` lässt die Werkzeuge weg; `required` und eine benannte Funktion werden zum Systemhinweis (erzwingen kann Ollama keinen Aufruf); `auto` ändert nichts |
| `parallel_tool_calls: false` | ein Systemhinweis, ein Aufruf je Antwort (durchsetzen kann Ollama es nicht) |
| `max_output_tokens`, `temperature`, `top_p` | `num_predict`, `temperature`, `top_p` |
| `reasoning.effort` | `think` auf der einen Skala ([Denkstufen](#denkstufen)); fehlend → `router.openai.default_think` |
| `text.format` `json_schema` / `json_object` | `format` (das Schema / `json`) |
| `metadata` | in der Antwort wiederholt, nicht ans Modell |
| `store` | angenommen; gespeichert wird nichts, die Antwort sagt `store: false` |
| `include`, `truncation`, `service_tier`, `prompt_cache_key`, `user`, `max_tool_calls`, `top_logprobs`, `text.verbosity`, `reasoning.summary` | angenommen und übergangen |

Abgelehnt mit **400**, fester Meldung, `error.code` und `error.param` (vor dem Routing, nichts erreicht einen Knoten):
`previous_response_id`, `conversation`, `prompt`, `context_management` und `background: true` (`unsupported_parameter`),
jedes Werkzeug außer einer Funktion, etwa `web_search`, `file_search`, `mcp`, `custom` (`unsupported_tool_type`),
`item_reference` und andere Eintragstypen (`unsupported_input_item`), andere Inhaltsteile wie `input_file`
(`unsupported_content`), andere `tool_choice`-Typen (`unsupported_tool_choice`), fehlerhafte Felder (`invalid_value`) und ein
Body, der kein JSON-Objekt ist (`invalid_json`). Pfade unter `/v1/responses/` (abrufen, löschen, abbrechen, Eingabeeinträge,
verdichten, Eingabe-Token) antworten **404** `unsupported_endpoint`. Codex schickt ein `web_search`-Werkzeug, solange nicht
`web_search = "disabled"` gesetzt ist.

Antworten tragen `id: resp_<Request-ID>` (wie `X-Skirnir-Request-Id`), die angefragte Rolle als `model`, `status`
`completed` oder `incomplete` mit `incomplete_details.reason: max_output_tokens`, wenn die Token-Grenze die Antwort
abgeschnitten hat, und in `output` einen `reasoning`-Eintrag mit dem Denken des Modells (`reasoning_text`), eine `message`
mit `output_text` und je Aufruf einen `function_call` (`call_id`, `name`, `arguments` als JSON-Text). `usage` hat Eingabe-,
Ausgabe- und Gesamt-Token; Ollama zählt das Denken in den Ausgabe-Token und meldet keinen Cache, darum sind beide Details 0.
Stream: `response.created`, `response.in_progress`, dann je Eintrag `response.output_item.added`, bei Text und Denken
`response.content_part.added`, die Deltas (`response.output_text.delta`, `response.reasoning_text.delta`), ihr `.done` und
`response.content_part.done`, bei einem Aufruf ein `response.function_call_arguments.delta` mit den ganzen Argumenten und
`.done`, dann `response.output_item.done`; am Ende `response.completed` (oder `response.incomplete`) mit den Zählern. Jedes
Ereignis trägt `sequence_number`, gezählt ab 0. Ein Fehler im Stream und ein Stream, den der Knoten ohne seinen letzten
Chunk beendet, enden mit einem `error`-Ereignis und `response.failed`. Keep-alive-Ereignisse gibt es nicht: Der Stream
öffnet mit dem ersten Token des Knotens, wie bei `/v1/chat/completions`; ein Knoten, der vorher scheitert, weicht also
noch auf den nächsten Kandidaten aus, und das eigene Warten des Clients auf das erste Byte muss einen langen Prompt
abdecken.

Fehler vor dem Stream in OpenAI-Form `{"error": {"message", "type", "param", "code"}}`; kein Platz ist 503 mit dem
Grund-Code in `error.code` und `Retry-After`, wo Warten hilft, wie bei `/v1`. Die Modellliste ist `GET /v1/models`
(`router.openai.enabled`).

## Denkstufen

Seit Router 0.53.0 ([ADR-0166](adr/0166-reasoning-levels-are-carried-through-the-router.md)) kann ein Client festlegen,
wie viel ein Modell nachdenkt, nicht nur ob. Der Router kennt eine Skala und trägt sie bis zum Modell:

| Der Client schickt | Bedeutet |
|---|---|
| nativ `think: false`, `/v1` `reasoning_effort: "none"` | kein Nachdenken |
| nativ `think: true` | Nachdenken mit der Standardstufe des Modells |
| nativ `think` oder `/v1` `reasoning_effort`: `minimal`, `low`, `medium`, `high`, `xhigh` | diese Stufe, die niedrigste zuerst |
| nichts oder `think: null` | kein Wunsch: Standard des Modells (bei `/v1`: `router.openai.default_think`, vorgegeben `false`) |

Bei `/v1` nimmt das nicht standardisierte `think` die nativen Werte und hat Vorrang vor `reasoning_effort`. Alles andere
(`max`, `High`, `"false"` als Text, eine Zahl, ein boolesches `reasoning_effort`) ist **400** mit Begründung, noch vor
dem Routing. Bei `/v1/responses` nimmt `reasoning.effort` die Werte von `reasoning_effort` (Router 0.68.0). Die
Anthropic-API bleibt bei an oder aus (`thinking`, oben); ihr `budget_tokens` ist keine Stufe.

Was das Modell bekommt, hängt davon ab, wer es bedient:

- **Ollama-Knoten:** `think: <Stufe>`. Ollama nimmt `low` bis `xhigh`, aus `minimal` wird daher `low`. Der
  Katalogschlüssel `think_levels` kann das je Modell einschränken ([Konfiguration](configuration.de.md#denkstufen-je-modell)).
- **OpenAI-kompatibler Knoten (Strata, llama-server, vLLM) und OpenAI-Cloud-Modell:** die Stufe nur, wo der Katalog sagt,
  dass das Modell sie nimmt, als `reasoning_effort` oder als Token-Budget (`think_budget`). Ohne einen solchen Schlüssel
  schickt eine Stufe nichts, und der Server denkt wie bisher mit seiner Standardstufe. `false` bleibt
  `reasoning_effort: "none"` auf einem Knoten (oder, seit Router 0.54.0, das Feld, das `think_off` im Katalog nennt, etwa
  `chat_template_kwargs.enable_thinking`) und das `reasoning_off` des Modells in der Cloud.
- **Anthropic-Cloud-Modell:** keine Stufe; der Router schickt dort keine Denk-Einstellungen.

Eine Stufe, die das Modell nicht nimmt, wird zur nächstgelegenen Stufe, die es nimmt (bei Gleichstand die niedrigere),
oder zu Nachdenken an, wenn es keine nimmt. Die Antwort sagt, was hinausging: Header `X-Skirnir-Think` (`false`, `true`
oder die Stufe), derselbe Wert als `think` im `routing`-Block und im Entscheidungslog. Eine Messung, die an eine Stufe
gebunden ist, sollte diesen Header prüfen.

```bash
curl https://<name>:11434/v1/chat/completions -H "Authorization: Bearer <client token>" -H "Content-Type: application/json" \
  -d '{"model":"standard:latest","reasoning_effort":"high","messages":[{"role":"user","content":"Hallo"}]}' -D - -o /dev/null
# X-Skirnir-Think: high
```

## Der routing-Block

Der Client beschreibt, der Router entscheidet. Jeder Inferenz-Request darf einen `routing`-Block tragen. Ollama sieht ihn nie.

```json
{"model": "standard:latest", "messages": [...],
 "routing": {"require": ["tools"], "prefer": ["thinking"], "min_context": 32768,
             "priority": "interactive", "session_id": "unterhaltung-17",
             "data_class": "internal", "execution": "auto", "request_id": "ha-4711"}}
```

| Feld | Wirkung |
|---|---|
| `require` | Pflicht-Fähigkeiten (`tools`, `vision`, `thinking`, `structured`, `embedding`, `insert`, `completion`). Stufen ohne sie fallen weg; kann keine Stufe der Rolle, kommt **400** mit Klartext. |
| `prefer` | Wunsch: Gibt es Stufen mit diesen Fähigkeiten, kommen nur sie in Frage, sonst wird der Wunsch ignoriert. |
| `min_context` | Untergrenze für den Kontext der Stufe. Hat die Rolle die [Kontext-Passung](configuration.de.md#rollen-und-stufen) an, leitet der Router auch selbst eine aus dem Prompt ab und antwortet **400** `context_too_large`, wenn keine Stufe ihn fasst. |
| `priority` | `interactive` < `normal` < `batch` für die Admission; sonst gilt die Rolle, gekappt durch das Client-Maximum. |
| `deadline_ms` | Maximale Wartezeit in der Warteschlange, danach 503 mit Klartext. |
| `session_id` | Affinität: Dieselbe Sitzung bleibt auf ihrem warmen Knoten (`session_affinity_ttl_s`, 30 min). Ohne sie hält eine Rolle mit eingeschalteter [Präfix-Affinität](configuration.de.md#rollen-und-stufen) einen Chat an seinem Anfang auf seinem warmen Knoten (Router 0.60.0); eine `session_id` geht vor. |
| `data_class`, `execution` | Datenklasse (`personal` < `internal` < `public`) und `auto` / `local` / `cloud` für die [Cloud-Stufen](configuration.de.md#cloud-als-stufe-in-rollen). |
| `idempotency_key` | oder Header `Idempotency-Key`: Wiederholungen ohne Stream liefern dieselbe Antwort (`X-Skirnir-Idempotent-Replay: 1`). |
| `request_id` | Wird in Antwort, Header und Protokoll gespiegelt; sonst `X-Request-Id` oder vergeben (`skirnir-…`). |

Auch ohne Block liest der Router den Request: `tools` → tools, Bilder → vision, `think: true` oder eine Stufe → thinking, `format` → structured,
`suffix` → insert. Fähigkeiten stammen aus Ollamas `/api/show`, ergänzt um Katalog-Overrides (`models.<name>.capabilities:
{structured: false}` für Modelle, die ein Schema mit HTTP 500 quittieren). Unbekannte Fähigkeiten blockieren nie.

Die Antwort trägt immer die Header `X-Skirnir-Request-Id`, `-Node`, `-Model`, `-Tier`, `-Warm`; eine Anfrage mit
Gedächtnis-Recall zusätzlich `X-Skirnir-Memory-State` (`available`, `bank_missing`, `query_filtered` oder `unavailable[:<art>]`,
siehe [design/hindsight-memory.md](../design/hindsight-memory.md)); eine Anfrage, deren Antwort gespeichert werden kann,
trägt `X-Skirnir-Memory-Operation` mit der Operations-ID, um sie später zu löschen (ADR-0076). Eine Antwort eines
lokalen Modells, das beim Antworten des Knotens mindestens 0,05 GiB im Arbeitsspeicher hatte, trägt
`X-Skirnir-Offload: <GiB>` (Router 0.51.0,
[ADR-0161](adr/0161-the-router-reports-each-loaded-models-share-in-system-ram.md)): Diese Schichten liefen auf der CPU,
die Antwort war also langsamer als sonst, und eine Messung daraus ist nicht repräsentativ. Fehlt der Header, lag nichts
sichtbar im RAM; die erste Antwort eines Kaltstarts und ein Stream, der schon für Keep-alive-Pings offen ist, können ihn
nicht tragen. Eine Anfrage mit einem `think`-Wert trägt `X-Skirnir-Think`, den Wert, den das bedienende Modell bekam
([Denkstufen](#denkstufen), Router 0.53.0). Ist für die Rolle das
[Wiederholen einer Antwort](configuration.de.md#rollen-und-stufen) an (Router 0.55.0,
[ADR-0169](adr/0169-a-failed-answer-is-retried-once-on-a-later-tier.md)), trägt eine Antwort, die der Router als
gescheitert beurteilt hat, `X-Skirnir-Answer-Check: <code>` (`empty`, `thinking_only`, `toolcall_lost`, seit Router 0.56.0 `format_invalid`), und die
Antwort einer Wiederholung auf einer späteren Stufe trägt `X-Skirnir-Retry: <code>` mit dem Code der ersetzten Antwort;
`-Model` und `-Tier` sind dann die der Wiederholung. Eine Antwort des OpenAI-kompatiblen Servers eines Knotens, dessen
Agent ein Profil angibt (`tunnel.upstream_profile`, Agent 0.40.0, Router 0.57.0,
[ADR-0172](adr/0172-the-agent-reports-a-declared-profile-of-its-openai-compatible-upstream.md)), trägt `X-Skirnir-Upstream-Profile`, die Konfiguration, mit der
der Server gestartet ist, als kompaktes JSON, zum Beispiel `{"args":{"--n-cpu-moe":"12"},"digest":"3f2a9c1b7d4e5f60","label":"experts-12"}`: das Label des Betreibers, die Werte
aufgeführter Startargumente (eine Zahl, eines der vom Betreiber aufgeführten Wörter, `""` = ein Schalter ist gesetzt,
`null` = unter keiner vom Betreiber aufgeführten Schreibweise angegeben) und einen Digest, der sich mit jeder
Änderung von Befehl, Ordner, Argumenten, `env` und aufgeführten Laufdateien des Servers auf diesem Knoten ändert (nicht mit
der Umgebung, die der Server erbt; siehe [Referenz](reference.de.md)). Messungen danach gruppieren; eine Antwort ohne ihn kam
von Ollama, vom Ersatz-Ollama des Knotens oder von einem Knoten ohne angegebenes Profil.
Ist für die Rolle die
[Präfix-Affinität](configuration.de.md#rollen-und-stufen) an (Router 0.60.0,
[ADR-0175](adr/0175-a-conversation-without-session-id-keeps-its-warm-node-by-a-keyed-prefix-hash.md)), trägt ein Chat
ohne `session_id` von einem identifizierten Client `affinity: "prefix"` im `routing`-Block, und `reason: affinity`, wenn
der Knoten, der seinen Anfang bedient hat, wieder bedient hat; der Router hält von diesem Anfang nur einen
geschlüsselten Hash, den keine Antwort, kein Header und kein Log zeigt. Der Block `routing` im Body (Knoten, Modell, Stufe,
`reason`, `skipped` mit Grund je übersprungener Stufe, `candidates` mit Score, `queued_ms`, `decision`, `think`, `retry`,
`answer_check`, `upstream_profile`, `affinity`) kommt nur, wenn der
Client selbst einen `routing`-Block geschickt hat – Altclients sehen einen unveränderten Body. Bei `/v1` steht er im
`chat.completion` bzw. im letzten SSE-Chunk.

Größenlimits vor dem Backend (413): `max_images` 16, `max_tools` 128, `max_messages` 1000, Body 64 MiB. Das eigene
`max_body_mib` eines Clients (Standard 16) greift schon davor.

## Gedächtnis und Sitzungen

Bei erfolgreichem projektübergreifendem Recall über REST oder das Hindsight-Gateway beschreibt `memory_state` die primäre Bank. Für die gesamte Suche gilt `aggregate_state`. Fehlt die private Bank und antwortet die Teambank, lautet der Wert `available`. Fehlen alle Banken, lautet er `bank_missing`. Wird eine zusätzliche Abfrage verweigert oder gefiltert oder ist eine zusätzliche Bank unerreichbar, lautet er `partial`. Das Array `also` nennt die betroffenen Projekte.

Persistente Sitzungen, Langzeitgedächtnis (`routing.memory`), verwalteter Kontext und gemeinsames Gedächtnis sind optional und
standardmäßig aus. Überblick und Links zu den Einrichtungsanleitungen:
[reference.de.md](reference.de.md#optionaler-persistenter-session-speicher).
