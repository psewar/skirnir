# Gemeinsames Gedächtnis, Agent-Übergaben und Zuverlässigkeit

> Entscheidungen (warum): [ADR-0030](../docs/adr/0030-shared-memory-scopes-and-agent-interoperability.md),
> [ADR-0145](../docs/adr/0145-writes-into-a-shared-memory-scope-can-wait-for-a-reviewer.md) (Prüfung, bevor ein Eintrag eine gemeinsame Bank erreicht),
> [ADR-0150](../docs/adr/0150-report-the-aggregate-state-of-multi-project-recall.md) (Gesamtzustand eines projektübergreifenden Recalls),
> [ADR-0151](../docs/adr/0151-verification-of-an-accepted-memory-write-ends-at-its-deadline-also-when-its-status-is-unreadable.md) (Prüffrist auch bei unlesbarem Status),
> [ADR-0152](../docs/adr/0152-a-deletion-does-not-proceed-after-an-upstream-cancellation.md) (kein Löschen nach einem Abbruch im Backend, verworfen),
> [ADR-0188](../docs/adr/0188-agents-reach-the-memory-through-an-mcp-endpoint-on-the-api-port.md) (Gedächtnis-Werkzeuge über einen MCP-Endpunkt auf dem API-Port),
> [ADR-0198](../docs/adr/0198-agents-share-reviewed-skills-through-a-skills-scope.md) (geprüfte gemeinsame Skills in einem Skills-Scope),
> [ADR-0199](../docs/adr/0199-a-proposed-skill-is-refused-never-repaired.md) (wie ein vorgeschlagener Skill aussehen muss),
> [ADR-0202](../docs/adr/0202-recall-passes-on-hindsights-fact-dates-and-proof-count.md) (welche Felder eines abgerufenen Fakts weitergegeben werden)

[Englische Referenz mit vollständigem Konfigurationsbeispiel](shared-memory-interoperability.md).
Die Erweiterung nutzt den bestehenden Session Store, den Hindsight-Adapter und die
extraktive Context Engine. Ein neues Agent-Framework oder zusätzliche Modellaufrufe
werden nicht eingeführt.

## Aktivierung und Berechtigungen

Alle neuen Schalter sind standardmäßig aus. Bestehende private Bank-IDs behalten
exakt ihre bisherige HMAC-Ableitung aus Principal, Projekt und Datenklasse.
Bestehende Memory-Konfiguration nutzt weiterhin `strategy: legacy` und explizites
`routing.memory`. Normale Inferenz benötigt weder PostgreSQL noch Hindsight.

Für persistente Funktionen `router/requirements-session.txt` installieren. DSN,
Hindsight-HTTPS-Endpunkt, Backend-Token und unabhängige zufällige Namespace- und
Handoff-Signaturschlüssel ausschließlich extern setzen. Die YAML enthält nur
Umgebungsvariablennamen. Der Namespace-Schlüssel muss stabil bleiben; seine Rotation
ändert Bank-Identitäten. Alte Outbox-Aufträge werden dabei verworfen (`revoked`),
statt in eine neue Bank umgeleitet zu werden. Rotation des Handoff-Schlüssels macht
bestehende Übergabepakete ungültig.

Gemeinsame Scopes werden unter `router.memory_scopes` definiert, beispielsweise
`shared-research: {data_class: personal, allow_cloud: false, writers: [agent-a]}`. Ein Client erhält in
`memory.projects.example-project` einen serverseitigen Verweis
`scope: shared-research`, dieselbe Datenklasse und getrennte boolesche Freigaben
`read`, `write`, `delete`, `allow_cloud`. Ohne `scope` bleibt die Bank privat.
Mehrere Clients beziehungsweise Projekt-Aliase können denselben Scope verwenden;
ein Client kann mehrere Grants besitzen. Es gibt keine freie physische Bank-Auswahl.

Schreiben braucht beide Seiten (ADR-0060, Router 0.20.0): Der Scope nennt seine Schreiber in `writers`; die
Schreibfreigabe eines dort nicht genannten Clients bricht das Laden mit einer Meldung ab, die Client und Scope
nennt. Fehlt `writers` oder ist die Liste leer, darf niemand schreiben; der Router prüft die Liste bei jeder
Anfrage erneut. Lese- und Löschfreigaben brauchen keinen Eintrag.

Kein automatischer Recall in Anfragen mit Werkzeugen (ADR-0059, Router 0.20.0): Ein Fakt im gemeinsamen Scope
kann von einem anderen Schreiber stammen. Bringt eine Inferenzanfrage eine nicht leere `tools`-Liste mit, fügt der
Router keine Fakten ein und meldet `skipped:tools` (Header `X-Skirnir-Memory-State`, Journal, Zähler
`outcome="skipped_tools"`). Ein Projekt-Grant kann das mit `recall_into_tools: true` ausdrücklich erlauben
(erfordert `read`); die Fakten kommen dann wie bisher als nicht vertrauenswürdige Daten, und die Werkzeugaufrufe
dieses Clients sollte der Client bestätigen oder begrenzen. Explizite Recall-Schnittstellen sind nicht betroffen.

Das Überspringen ist auch ein Zustand des Clients (ADR-0090, Router 0.29.0; `recall_skips.py`). Eine Serie beginnt mit
dem ersten wegen Werkzeugen übersprungenen Recall eines Clients und endet mit seinem nächsten Recall, der die
Werkzeugprüfung besteht; sie hält das Projekt der letzten Anfrage, `since`, `last` und die Zahl der Anfragen.
`/admin/context` listet die Serien unter `recall_skipped_for_tools`, solange ihre letzte Anfrage höchstens eine Stunde
alt ist, und die Übersicht zeigt sie in einer Kachel. `skirnir_memory_recall_skipped_for_tools_clients` zählt sie ohne
Client-Label. Die erste Anfrage einer Serie schreibt eine Warnung ohne Client- oder Projektnamen, höchstens eine je
Client und Stunde. Der Zustand liegt nur im Speicher.

Cloud-Verarbeitung erfordert beim Shared Scope sowohl die globale als auch die
clientseitige Freigabe und sämtliche bestehenden Routing-Prüfungen. Authentifizierung
über Bearer, Basic oder API-Key ist erforderlich; reine IP-Zuordnung reicht nicht.
Berechtigungen werden pro Anfrage und direkt vor jedem HTTP-Versuch innerhalb des
Concurrency-Slots erneut geprüft. Entzug stoppt wartende Aufträge, kann aber bereits
versendete Daten nicht zurückholen. Maßgeblich ist die aktuell geladene Konfiguration
nach einem Reload. Pool-/Backend- und Lifecycle-Änderungen erfordern einen Neustart.
Mehrere Worker müssen dieselben aktuellen Grants und Secrets verwenden.

| Strategie | Verhalten |
| --- | --- |
| `legacy` | Bisheriger Default: explizites `routing.memory`, Router als Memory-Verantwortlicher. |
| `off` | Kein Memory-Zugriff, auch nicht über Tools oder Gateway. |
| `manual` | Nur explizite REST-/Gateway-Zugriffe; auch mit `owner: client`. |
| `auto` | Automatischer Recall; Output-Retention nur mit zusätzlichem `auto_retain: true` und Schreibfreigabe. |
| `hybrid` | Automatischer Recall und explizite Tools, keine automatische Output-Retention. |

Für `auto` und `hybrid` sind `owner: skirnir` und ein freigegebenes `default_project`
erforderlich. Bei gleichzeitiger Session-/Memory-Nutzung müssen die Projekte
übereinstimmen. Neue scoped Strategien umgehen den gemeinsamen Antwortcache und
Shadow-/Observation-Inferenz. Inhalte werden nicht als gewöhnliche Fehlerlogs
weitergereicht. Bestehende unbeteiligte Inferenzpfade bleiben unverändert.

## Hermes sicher anbinden

Das offizielle Hindsight-Plugin gemäß
[Integrationsanleitung](https://hindsight.vectorize.io/sdks/integrations/hermes)
installieren (`hermes plugins install hindsight`) und `memory.provider: hindsight`
auswählen. Im separaten `hindsight/config.json`:

```json
{
  "mode": "local_external",
  "api_url": "https://router.example.net/v1/skirnir/hindsight",
  "bank_id": "example-project",
  "recall_prefetch_method": "recall",
  "recall_types": ["observation"],
  "auto_recall": true,
  "auto_retain": false,
  "memory_mode": "hybrid"
}
```

Den Skirnir-Client-Token über den externen Secret-Mechanismus des Plugins
(`HINDSIGHT_API_KEY`) bereitstellen, niemals den administrativen Backend-Token.
Für diesen Client in Skirnir `memory.owner: client`, `memory.strategy: manual`
setzen; dadurch injiziert und speichert Skirnir dieselben Inhalte nicht zusätzlich.
Die Inferenz-URL bleibt der normale Skirnir-Endpunkt. Zusätzliche Banks müssen
ebenfalls freigegebene Projekt-Aliase sein.

Der Reverse Proxy muss das Gateway-Präfix zu Skirnir routen, HTTPS und Auth-Header
erhalten und darf keinen unkontrollierten direkten Hindsight-Zugang veröffentlichen.
Hindsight per Firewall/Service-Authentifizierung nur für den Router freigeben.
Wer unabhängig uneingeschränkte Backend-Zugangsdaten besitzt, kann Skirnir-Grants
umgehen; das lässt sich nicht im Router verhindern.

Der Adapter unterstützt unter `/v1/skirnir/hindsight` die nativen Recall-/Retain-
und Operationsstatus-Pfade sowie eine versionslose Capability-Antwort. Native
Retain-Antworten verwenden HTTP **200** mit `durable: true` und UUID, weil der
offizielle SDK nur dafür `RetainResponse` deserialisiert. Mit `async: true` bedeutet
das lokale Annahme, keine abgeschlossene Extraktion. Mit `async: false` (Hindsight-
Standard, so ruft das Hermes-Werkzeug `hindsight_retain` in Plugin 1.0.0 auf) wird der
Auftrag genauso dauerhaft angenommen, die Antwort wartet aber auf die **geprüfte
Fertigstellung**, höchstens `sync_wait_s` (20 s). Danach kommt **504** mit der
Operations-UUID: Der Auftrag läuft weiter, identisches erneutes Senden liefert dieselbe
Operation. Höchstens `sync_max_waiting` synchrone Aufträge warten gleichzeitig, darüber
503 ohne Annahme. Skirnirs eigene Retain-API nutzt 202.

Bewusst begrenzt: ein kurzer Texteingang pro Retain, keine freie Tenant-/Bank-
Administration, kein Reflect, Append, Entity-/Chunk-Expansion, Trace oder nicht
unterstützte Filter/Extraktionsstrategien. Solche Optionen werden abgelehnt.
Recall bleibt serverseitig begrenzt und nutzt upstream das niedrige Suchbudget. `rerank`, wie
hindsight-client 1.x es sendet (null, oder prune/dedup null = Vorgaben der Bank), wird angenommen (seit
Router 0.42.7; vorher ein unbekanntes Feld und 400); ein gesetztes `rerank` wird mit `error.reason`
`unsupported gateway recall option: rerank` abgelehnt.
Plugin-Metadaten können keine Bestätigung von Assistentenaussagen erzwingen.
Jedes Recall-Ergebnis trägt `id`, `text`, `metadata` (Herkunft) und, wo Hindsight sie hat, dessen `mentioned_at`,
`occurred_start`, `occurred_end` und `proof_count` unter Hindsights Namen (ADR-0202). So zeigt das Hermes-Plugin, wann
eine Erinnerung ausgesagt wurde und wann ihr Ereignis stattfand. Die Felder sind so unvertrauenswürdig wie der Text, und
`proof_count` ist die eigene Zählung des Gedächtnisses, wie viele Fakten eine Beobachtung stützen, kein Beweis
([hindsight-memory.md](hindsight-memory.md#dates-and-proof-count)).

Identische Dokument-/Inhalts-Snapshots deduplizieren. Geänderte Snapshots werden
separate unverifizierte Quellen; ein fortlaufendes Ersetzen oder Anhängen eines
vollständigen Transkripts wird nicht zugesichert. Deshalb Hermes `auto_retain`
auslassen und kurze Wissenseinträge gezielt speichern. Zu große Eingänge scheitern
explizit. Ein vom Upstream entfernter Operationsstatus liefert im nativen Gateway
404 entsprechend dem Plugin-Verhalten; Skirnirs Status-API nennt `not_found`.
Das ist kein Nachweis erfolgreicher Extraktion oder vollständiger Löschung.

Die englische Referenz dokumentiert die geprüften offiziellen API-/Plugin-
Quellversionen. Ein Test verwendet den echten Python-SDK (`>=0.10.1,<2`, CI-Lock 1.3.0, auch 0.10.3 getestet) gegen
einen synthetischen HTTP-Server. Ein echter Hindsight-Modelltest und ein vollständiger
Hermes-Agent-Lauf sind damit ausdrücklich nicht durchgeführt.

## MCP-Endpunkt

Standardmäßig aus (`router.hindsight.mcp_enabled`, braucht `hindsight.enabled`; [ADR-0188](../docs/adr/0188-agents-reach-the-memory-through-an-mcp-endpoint-on-the-api-port.md)).
`POST /v1/skirnir/mcp` auf dem API-Port bietet das Gedächtnis Agenten-Werkzeugen, die das Model Context Protocol
sprechen, als MCP-Werkzeuge an, ohne eigenen REST-Code. Es ist eine zweite Tür zu denselben Räumen, kein neuer Weg:
`memory_mcp.py` ruft die Funktionen der REST-API auf und sonst nichts.

* **Grants.** `grants_of` fragt `memory.scope_for_principal` für jedes Projekt der Grants des Clients: lesbare Projekte
  kommen in die Aufzählung von `memory_recall`, schreibbare private (mit `retention_enabled`) in die von
  `memory_retain`, schreibbare gemeinsame in die von `memory_share`. Ein Werkzeug ohne Projekt wird nicht gelistet; ein
  Aufruf ist dann ein unbekanntes Werkzeug (-32602). Beim Aufruf prüft `scope_for` den Grant erneut, ein zwischen
  Auflisten und Aufruf entzogener Grant wird also abgelehnt. Ein Projekt, das an einen Scope mit `kind: skills`
  gebunden ist, kommt nur in `skill_list` und `skill_get` (lesen) und `skill_propose` (schreiben), nie in die
  `memory_*`-Werkzeuge, und ein Fakten-Projekt nie in die Skill-Werkzeuge (ADR-0198).
* **Gemeinsames Lernen.** Ein Agent ruft `memory_share` mit einer verallgemeinerten Lehre auf. In einem Scope mit
  `review: true` (und Schreibern, die keine Prüfer sind) wartet der Eintrag als `awaiting_review`; das Werkzeug meldet
  das mit der Operations-ID. Ein Prüfer gibt ihn über `POST /v1/skirnir/memory/review` frei, die Outbox liefert ihn aus,
  und jeder Client, der den Scope lesen darf, erhält ihn über `memory_recall` oder den automatischen Recall. Ein
  Prüfwerkzeug gibt es über MCP nicht.
* **Herkunft.** MCP-Einträge sind `confirmed: false`, Art `assistant_derivation`, `source_refs: ["mcp:<werkzeug>"]`.
  Die Event-ID ist `mcp-` plus SHA-256 des Inhalts: Ein wiederholter Aufruf ist dieselbe Operation (idempotent), und eine
  vom Prüfer abgelehnte Lehre wird mit demselben Text nicht erneut gespeichert.
* **Protokoll.** Zustandsloses Streamable HTTP mit JSON-Antworten: Revision 2026-07-28 (Version in `_meta` jeder
  Anfrage, die Header `MCP-Protocol-Version`, `Mcp-Method` und `Mcp-Name`, `server/discover`, `resultType`) und die
  Revisionen 2025-11-25 und 2025-06-18 mit `initialize`. Keine Session-ID, kein SSE; GET und DELETE antworten 405;
  eine Nachricht je POST.
* **Nicht vertrauenswürdige Ausgabe.** Abgerufene Fakten erreichen das aufrufende Modell hinter demselben Hinweis und
  derselben Maskierung wie bei der Inferenz (`memory.packed`). Eine Lehre in einem gemeinsamen Scope ist Text, den der
  Agent eines anderen Clients geschrieben hat; gemeinsame Scopes, die über MCP erreichbar sind, sollten darum
  `review: true` setzen, sonst meldet der Posture-Bericht `memory_mcp_unreviewed_scope`.

Einrichtung im Client, Werkzeuge und Statustabelle: [docs/clients.de.md](../docs/clients.de.md#mcp-clients-gedächtnis-werkzeuge).
Tests: `test/selftest_memory_mcp.py` (synthetisches Hindsight auf Loopback, SQLite-Prüfspeicher).

## Geprüfte gemeinsame Skills

Standardmäßig aus: ein Scope mit `kind: skills` (Router 0.70.0). Agenten teilen Abläufe im Format Agent Skills: eine
Datei `SKILL.md` mit Front Matter (`name`, `description`) und Anweisungen in Markdown. Ein Skill ist eine Anweisung, der
andere Agenten folgen. Darum erreicht nichts, was ein Schreiber vorschlägt, einen anderen Client, bevor ein anderer
Client, ein Prüfer des Scopes, genau diesen Text freigegeben hat. Warum es so gebaut ist: ADR-0198; das angenommene
Format: ADR-0199.

```yaml
router:
  memory_scopes:
    team-skills: {kind: skills, data_class: personal, writers: [agent-a, agent-b], review: true, reviewers: [curator-a],
                  review_expire_days: 14, review_max_held: 100, skill_max_bytes: 16384, skills_max: 100}
  client_auth:
    clients:
      agent-a:
        memory: {owner: skirnir, projects: {skills: {scope: team-skills, data_class: personal, read: true, write: true}}}
      curator-a:
        memory: {owner: client, strategy: manual, projects: {skills: {scope: team-skills, data_class: personal, read: true}}}
```

* **Keine Gedächtnisbank.** Skills sind Zeilen von `memory_skills` im Session Store (PostgreSQL-Migration 8,
  SQLite-Migration 3). Der Router schickt einen Skill nie an das Gedächtnis-Backend, in eine Inferenzanfrage oder an
  einen Cloud-Anbieter; er gibt Skills nur an Clients heraus, die den Scope lesen. `memory.scope_for_principal(kind=...)`
  verweigert ein Skills-Projekt auf jedem Faktenpfad (Recall, Retain, Gateway, automatischer Recall, `memory_*`-Werkzeuge,
  Kuratierung, Prüfung zurückgehaltener Einträge) und ein Faktenprojekt auf jedem Skills-Pfad.
* **Laden** verlangt `review: true` mit Prüfern, `hindsight.enabled` (den Gedächtnisdienst, seine Identität und den
  Namespace-Schlüssel) und `session_store.enabled`, nicht die Outbox. Es verweigert `allow_cloud: true` am Scope sowie
  `delete`, `recall_into_tools`, `allow_cloud: true`, `recall_with` (in beide Richtungen) und `default_project` an einem
  daran gebundenen Projekt. `skill_max_bytes` (1024 bis 65536) und `skills_max` (1 bis 1000) gibt es nur bei
  `kind: skills`.
* **Rollen.** `writers` mit `write`-Grant schlagen vor; jeder Vorschlag beginnt als `proposed`, auch der eines Prüfers.
  Ein Prüfer gibt frei, nie seinen eigenen Vorschlag (403 `self_approval`): ein Client allein kann nichts
  veröffentlichen. Prüfer lehnen ab und ziehen zurück; wer vorgeschlagen hat, zieht seinen eigenen offenen Vorschlag
  zurück. Die Freigabe prüft den Schreib-Grant des Vorschlagenden erneut (`revoked`, wenn er weg ist). Für alle anderen
  gibt es eine Version nicht (404). Kein MCP-Werkzeug entscheidet.
* **Versionen.** Der Name ist die Identität im Scope. Ein Vorschlag für einen veröffentlichten Namen ist dessen nächste
  Version; Leser bekommen die freigegebene Version, bis die neue freigegeben ist, die die alte auf `superseded` setzt.
  Ein offener Vorschlag je Name (409 `proposal_open`); derselbe Text vom selben Vorschlagenden ist derselbe Vorschlag,
  der veröffentlichte Text nochmals erzeugt nichts. Versionsnummern zählen veröffentlichte Versionen.
* **Lebensdauer des Texts.** Beschreibung und Text gibt es, solange eine Version `proposed` oder `approved` ist. Eine
  Version, die ohne Freigabe endet (abgelehnt, abgelaufen, zurückgezogen, widerrufen), wird `review_expire_days` nach
  ihrem Ende gelöscht; freigegebene, ersetzte und nach Veröffentlichung zurückgezogene Versionen bleiben ohne Text als
  Nachweis dessen, was ausgeliefert wurde (Name, Digest, Vorschlagender, Prüfer, Zeiten). Ein unentschiedener Vorschlag
  läuft nach `review_expire_days` ab.
* **Grenzen.** `review_max_held` offene Vorschläge je Schreiber (429 `review_backlog_full`), `skills_max` freigegebene
  Namen (409 `skills_full`), `skill_max_bytes` je Text (413), `offset` 0 bis 100000 bei jeder Auflistung. Ein Vorschlag
  nach Ablauf seiner Frist wird nicht mehr freigegeben (409 `not_open`), auch bevor die Wartung ihn verfallen ließ.
* **Wettläufe.** Jede Entscheidung prüft den Zustand der Version unter der Sperre des Stores erneut, auch das engere
  Recht eines Vorschlagenden (nur sein offener Vorschlag): Zieht ein Vorschlagender zurück, während ein Prüfer freigibt,
  bleibt die veröffentlichte Version bestehen.

```text
Schreiber --POST /skills/propose--> skills.parse (ADR-0199) -> Inhaltsfilter -> memory_skills (Zustand proposed)
Prüfer --POST /skills/review--> Vorschläge mit vollem Text, Vorschlagendem und der Version, die sie ersetzen
Prüfer --POST /skills/{id}/approve--> nicht der Vorschlagende? Vorschlagender noch Schreiber? -> approved (alte superseded)
Leser --POST /skills/list--> Name, Beschreibung, Version, Digest, Vorschlagender, Prüfer (nur freigegeben, ohne Text)
Leser --POST /skills/get--> die ganze SKILL.md mit Herkunft und festem Hinweis (Inhaltsfilter erneut geprüft)
```

REST unter `/v1/skirnir/memory/skills` (JSON-Rümpfe, in der URL nur eine Versions-ID):

| Aufruf | Wer | Antwort |
|---|---|---|
| `POST /list` `{project, limit?, offset?}` | Leser | freigegebene Skills mit Herkunft, `withheld`-Namen, `total` |
| `POST /get` `{project, name}` | Leser | `skill` mit `content` (die ganze `SKILL.md`), `digest`, Herkunft, `notice` |
| `POST /propose` `{project, content}` | Schreiber | 202 `{id, name, version, state: proposed, expires_at}`; 200 mit `approved`, wenn der Text schon veröffentlicht ist |
| `POST /review` `{project, limit?, offset?}` | Prüfer | offene Vorschläge mit `content`, `proposed_by`, `replaces` |
| `POST /{id}/approve`, `/reject`, `/withdraw` `{}` | Prüfer; der Vorschlagende zieht seinen eigenen Vorschlag zurück | `{id, state}`, mit `superseded` bei einer Freigabe, die eine Version ersetzt hat |
| `GET /{id}` | Vorschlagender, Prüfer | Zustand und Herkunft ohne Text |

Eine Ablehnung antwortet mit einer festen Meldung je Status; ungültige Eingaben nennen ihren Grund, und die Fälle
`proposal_open`, `skills_full`, `review_backlog_full`, `self_approval`, `published` und `not_open` tragen `kind`. Eine
Ablehnung durch den Inhaltsfilter sagt nur „skill access or content policy denied“, wie die Gedächtnis-API. Ein
ausgelieferter Skill, dessen Text den Inhaltsfilter nicht mehr passiert (etwa nach neuen `deny_terms`), wird
zurückgehalten (`get` 403, `list` nennt ihn unter `withheld`).

**Herkunft und was sie beweist.** Jeder Skill trägt `id`, `name`, `version`, `digest` (`sha256:` des Texts), `size`,
`proposed_by`, `proposed_at`, `approved_by`, `approved_at` und den Hinweis. Die Freigabe beweist, dass ein als Prüfer
eingetragener Client genau den Text mit diesem Digest zu dieser Zeit freigegeben hat und dass der Router ihn geprüft
hat; nicht, dass er richtig oder sicher ist, nicht, dass ein Mensch ihn gelesen hat, und sie erteilt keine Berechtigung.
Clients bestätigen Werkzeugaufrufe wie bisher.

**MCP.** `skill_list` und `skill_get` für Leser, `skill_propose` für Schreiber, von `tools/list` nur genannt, wo die
Grants sie erlauben. `skill_get` antwortet mit einer Herkunftszeile samt Hinweis und der `SKILL.md` unverändert als
zweitem Textteil. Prüfer nutzen `tools/memory_review.py` (`skills`, `skill-show`, `skill-approve`, `skill-reject`,
`skill-withdraw`); es zeigt den Text genau so, wie Leser ihn bekommen.

**Betrieb.** `/admin/context` zeigt `skills` (vorgeschlagen und freigegeben je Scope, nur Zahlen, nur abgefragt, solange
ein Skills-Scope eingerichtet ist);
`skirnir_memory_events_total{operation="skill"}` zählt `proposed`, `approved`, `rejected`, `withdrawn`, `revoked`,
`superseded`, `expired`, `deleted`, `listed`, `served`, `invalid` und `filtered`. Entscheidungen werden mit Prüfer,
Vorschlagendem, Scope und Versions-ID protokolliert, ohne Name oder Text. Rückzüge werden nicht außerhalb der Datenbank
protokolliert: Wird ein älterer Session Store zurückgespielt, liefert er Skills wieder aus, die nach der Sicherung
zurückgezogen wurden; nach einer Wiederherstellung also erneut zurückziehen. Die Skills eines Scopes vor dem Entfernen
oder vor dem Ändern seiner Datenklasse oder des Namespace-Schlüssels zurückziehen: Danach sind seine Zeilen über die API
nicht mehr erreichbar und behalten freigegebene Texte, bis ein Datenbank-Administrator sie löscht. Ein Rollback auf einen Router ohne
Migration 8 (PostgreSQL) oder 3 (SQLite) verweigert das neuere Schema, wie bei jeder Migration.

Tests: `test/selftest_memory_skills.py` (Prüfung, Konfiguration, Migration, REST, MCP und das Prüfwerkzeug gegen SQLite
immer und PostgreSQL in der CI).

## Persistente Outbox und Wiederanlauf

`router.hindsight.outbox_enabled: true` erfordert aktiviertes Hindsight und den
Session Store (PostgreSQL oder auf einem einzelnen Host SQLite; ADR-0114). Ohne Opt-in bleibt die bisherige flüchtige Queue verfügbar.
Im persistenten Modus wird der Auftrag vor der 202-Antwort von
`POST /v1/skirnir/memory/retain` im Session Store committet. Ohne Datenbank gibt es
503 und keine falsche Dauerhaftigkeitszusage. Automatische Output-Erfassung bleibt
Best Effort: Eine erfolgreiche Inferenzantwort allein bestätigt keine Retention.
Für verbindliche Speicherung die explizite API und den Operationsstatus verwenden.

Stabile UUIDs und Inhalts-Fingerprints machen identische Wiederholungen idempotent;
abweichende Inhalte bei derselben Event-ID liefern 409. Shared-Operationen enthalten
die authentifizierte Owner-Identität. Worker verwenden `FOR UPDATE SKIP LOCKED`
und ablaufende UUID-Leases. Nach einem Absturz wird dieselbe Hindsight-Operation-ID
wiederverwendet. Das verhindert doppelte Verarbeitung mit der offiziellen Upstream-
Idempotenz; es ist keine verteilte Transaktion oder Exactly-once-Transportgarantie.

Defaults: Kapazität 1024, maximal fünf Claims, Lease 120 Sekunden, exponentielle
Wartezeit ab zwei Sekunden bis höchstens 3600 Sekunden. Danach `dead`.
Rechte-/Klassifikations-/Bank-Bindungsänderungen führen zu `revoked`.

Unter `/v1/skirnir/memory/operations/{uuid}`:

| Aktion | Bedeutung |
| --- | --- |
| `GET` | Nur eigener Status, Versuche und Zeitpunkte; nach Annahme tatsächlicher Upstream-Status. Kein Payload/Scope. |
| `DELETE` | Nur nie versendeten Auftrag abbrechen. Unklarer/in-flight Versand liefert 409. |
| `POST .../delete` mit `{}` | Separater `delete`-Grant, persistente gezielte Quellenlöschung. 202 wartend, 200 gelöscht. |

**Kuratoren eines gemeinsamen Bereichs.** Wer auf einem Projekt mit gemeinsamem `scope`
sowohl `read` als auch `delete` hat, kuratiert diesen Bereich:
- `POST /v1/skirnir/memory/list` mit `{project, type?, query?, limit?, offset?}` liefert eine
  Seite (1-50, Standard 20) aller Gedächtniseinheiten mit `document_id` (die Operation, aus der
  sie stammen), `source_memory_ids` und Herkunft. Was der Inhaltsfilter ablehnt, steht nur mit
  ID unter `withheld`.
- Status abfragen und Löschen gehen für jede Operation in der Bank dieses Bereichs, auch für
  fremde (nur REST; nie abbrechen oder neu senden, nie eine private Bank). Für alle anderen
  bleibt eine Operation besitzergebunden, eine fremde liefert 404.
- Jede Kurator-Löschung wird mit Kurator, Besitzer und Bereich protokolliert und als
  `outcome="curated"` gezählt. Der Lösch-Auftrag läuft danach unter dem Recht des Kurators;
  wird es entzogen, stoppen offene Löschungen.
- „Ändern“ heißt: korrigierten Fakt schreiben, alte Operation löschen. Hindsights
  direktes Bearbeiten ist nicht freigegeben.

**Prüfung, bevor ein Eintrag eine gemeinsame Bank erreicht (ADR-0145, Router 0.43.0).** Kuratieren wirkt erst,
wenn ein Fakt vielleicht schon abgerufen wurde. Ein Bereich kann Einträge stattdessen zurückhalten, bis ein Prüfer
sie gesehen hat:

```yaml
memory_scopes:
  shared-research: {data_class: personal, writers: [agent-a, agent-b], review: true, reviewers: [curator-a],
                    review_expire_days: 14, review_max_held: 100}
```

- `review` ist standardmäßig aus. Mit `review` sind `reviewers` nötig (konfigurierte Clients, jeder mit `read` auf
  einem Projekt dieses Bereichs) und `hindsight.outbox_enabled`: Ein zurückgehaltener Eintrag muss einen Neustart
  überstehen. Alles andere lehnt das Laden ab, auch Prüf-Einstellungen ohne `review: true`.
- Ein Eintrag eines Schreibers, der nicht Prüfer ist (REST-Retain, Gateway-Retain, automatische Erfassung), wird als
  `awaiting_review` angenommen und erst zugestellt, wenn ein Prüfer ihn freigibt. Einträge eines Prüfers selbst
  werden nicht zurückgehalten.
- `POST /v1/skirnir/memory/review` mit `{project, limit?, offset?}` (das Projekt des Prüfers in diesem Bereich) liefert
  eine Seite (1-50, Standard 20) zurückgehaltener Einträge, die ältesten zuerst: `operation_id`, `writer`,
  `created_at`, `expires_at` und genau den `content`, `context` und die `provenance`, aus denen das Backend
  extrahieren würde. Was der Inhaltsfilter ablehnt, steht nur mit ID unter `withheld`. Wer nicht Prüfer des Bereichs
  ist, bekommt 403.
- `POST /v1/skirnir/memory/operations/{uuid}/approve` oder `/reject` mit `{}` entscheidet über einen Eintrag. Die
  Freigabe setzt ihn auf `pending`, der Worker stellt ihn zu; vorher prüft sie das Recht des Schreibers erneut, und
  ein Schreiber ohne dieses Recht bekommt stattdessen `revoked` (`reason: policy_changed`). Die Ablehnung ergibt
  `rejected` (`review_rejected`) und verwirft den Text. Wer nicht Prüfer dieser Bank ist, bekommt 404, auch der
  Schreiber selbst. Ein nicht mehr zurückgehaltener Eintrag antwortet mit 409 und seinem `state`. Jede Entscheidung
  wird mit Prüfer, Schreiber und Bereich protokolliert, ohne Inhalt.
- `tools/memory_review.py` (`list`, `show`, `approve`, `reject`) erledigt dasselbe für einen Menschen. Es liest die
  Router-Adresse und das Token des Prüfers aus `SKIRNIR_REVIEW_URL` und `SKIRNIR_REVIEW_TOKEN` (optional
  `SKIRNIR_REVIEW_CA`) und lehnt unverschlüsseltes http ab, außer zu Loopback.
- Der Schreiber sieht im Operationsstatus `awaiting_review` (das Gateway meldet `pending`) und kann den Eintrag mit
  `DELETE` zurückziehen. Eine Wiederholung desselben Events liefert die bestehende Operation, ein abgelehnter Eintrag
  bleibt also abgelehnt.
- Ein zurückgehaltener Eintrag verfällt nach `review_expire_days` (ab dem Schreiben): `rejected` mit
  `review_expired`, Text verworfen, beim nächsten Wartungslauf. Ein geändertes `review_expire_days` gilt für neue
  Einträge.
- Zurückgehaltene Einträge zählen nicht gegen `outbox_capacity`. Jeder Schreiber darf je Bereich höchstens
  `review_max_held` zurückgehaltene Einträge haben; darüber bekommt nur dieser Schreiber für weitere Einträge in den
  Bereich 429.
- `/admin/context` zeigt `review_held` (Anzahl je Bereich, kein Inhalt); das Gauge `skirnir_memory_outbox_jobs` hat
  die Zustände `awaiting_review` und `rejected`; `skirnir_memory_events_total{operation="review"}` zählt
  `approved`, `rejected`, `revoked` und `expired`.
- Die Prüfung wirkt nicht rückwirkend: Fakten, die schon in der Bank sind, bleiben, bis ein Kurator sie löscht. Wird
  `review` abgeschaltet, gibt das nichts frei: Zurückgehaltene Einträge haben dann keinen Prüfer und verfallen, wenn
  ihre Schreiber sie nicht vorher zurückziehen. Die Prüfung hält nur Einträge über den Router zurück; direkter
  Zugriff auf das Backend umgeht sie wie jede Freigabe (TM-11).

Zustände: `pending`, `processing`, `accepted`, `completed`, `dead`, `revoked`,
`cancelled`, `delete_pending`, `deleted`, mit Prüfung zusätzlich `awaiting_review` und `rejected`. `accepted` bestätigt den Upstream-Eingang,
der Auftrag wird noch geprüft; `completed` heißt, Hindsight meldet die Extraktion fertig.

**Geprüfte Zustellung.** Hindsight wiederholt einen gescheiterten LLM-Aufruf nur kurz
(Standard drei Versuche, höchstens 60 s Abstand) und markiert die Operation dann
`failed`; ein stundenlang belegtes lokales Modell (Spiel auf dem GPU-Knoten) verliert so
die Extraktion. Die Outbox prüft jeden angenommenen Auftrag, zuerst nach
`verify_delay_s`, dann verdoppelt bis `verify_max_delay_s`. `completed` beendet ihn,
`failed`/`cancelled` reiht ihn nach `upstream_backoff_s` (verdoppelt, höchstens 6 h) unter
einer **neuen Upstream-Operations-ID** mit **gleicher Dokument-ID** neu ein, weil
Hindsight eine bekannte Operations-ID nur mit ihrem alten Zustand beantwortet. Höchstens
`upstream_attempts` Neueinreichungen je Runde, danach `dead` mit `upstream_failed`.
Unbekannte Operation: `dead` (`remote_unknown`); `verify_timeout_s` lang unbestätigt:
`dead`, mit `remote_pending` bei lesbarem wartendem Zustand, sonst mit dem letzten Abfragefehler (ADR-0151). Auch ein
dauerhaft unlesbarer Status endet so; er löst nie selbst eine Neueinreichung aus. Der Payload eines angenommenen Auftrags bleibt bis zur
Fertigstellung erhalten.

Vor gezielter Löschung muss Hindsight `completed` melden (oder `failed`, danach folgt
kein Schreiben mehr). Nicht nach `cancelled`: Hindsight bricht laufende Arbeit kooperativ ab, sein Worker kann danach
noch schreiben (ADR-0152); eine solche Löschung wartet weiter und wird, wenn sich der Status nie ändert, ein Dead
Letter, gezählt in `skirnir_memory_deletions_stuck`. Erst dann wird das
eigene unveränderliche UUID-Dokument gelöscht. Fehlender/unklarer Status bleibt
wartend beziehungsweise Dead Letter. Andere Quellen und die gemeinsame Bank werden
nicht pauschal gelöscht; die Rekonsolidierung verbleibender Quellen übernimmt
Hindsight. Backups, externe Kopien oder semantisch gleiche andere Quellen sind
von dieser Zusage nicht umfasst.

## Lebenszyklus und Aufbewahrung

`DELETE /v1/skirnir/sessions/{id}` entfernt nur die eigene Session samt Ereignissen,
Compactions, Import-Ledger und Scope-Referenzen; Erinnerungen werden separat verwaltet.
Alle Aufbewahrungsfristen sind mit null deaktiviert:

- `session_store.retention_days`: Alter seit letztem Session-Update.
- `session_store.archived_retention_days`: zusätzliche Frist für archivierte Sessions.
- `hindsight.outbox_retention_days`: Payloads abgeschlossener/terminaler Aufträge entfernen.

Die Wartung verarbeitet höchstens 100 Zeilen je Sweep und überspringt aktive
Managed-Turns. Outbox-Owner/Projekt, opaque IDs, Fingerprints, Scope-Bindung und
Zeitpunkte bleiben als Replay-Tombstones erhalten, damit Wiederholungen gelöschtes
Wissen nicht erneut anlegen. Die TTL löscht weder Upstream-Memory noch Backups.
Dafür separate dokumentierte Aufbewahrungs- und Wiederherstellungsregeln festlegen.
Tombstones nicht entfernen, solange alte Events erneut gesendet werden könnten.

## Session-Suche und Handoff v1

`GET /v1/skirnir/sessions` listet ausschließlich eigene Sessions in freigegebenen
Projekten. Filter: `project`, `status=active|archived`, `updated_since` mit Zeitzone,
`q` als Projekt-Teilstring, `limit` 1..100 (Default 50), `before` als zurückgegebener
Cursor. Listings enthalten keine Gesprächsinhalte oder Metadaten. `next_before`
führt zur nächsten Seite, absteigend nach `(updated_at,id)`; gleichzeitige Updates
können Einträge zwischen Seiten verschieben.

`session_store.handoff_enabled` separat aktivieren und einen externen Signaturschlüssel
mit mindestens 32 Bytes setzen. `GET /v1/skirnir/sessions/{id}/handoff` exportiert:

| Feld | Inhalt |
| --- | --- |
| `schema_version`, `kind` | `1`, `skirnir-agent-handoff` |
| `source` | Herkunfts-Client, Session, Projekt, Datenklasse, Modus, Aktualisierung |
| `context` | Aktiver Verlauf, Zusammenfassung, Compaction-Version, Original-Cursor, Checkpoint |
| `work` | Offene Schritte, Repo/Branch/Commit/Artefaktreferenzen, beobachtete Memory Scopes, offene Tool-Aufrufe |
| `observed` | Letzter persistierter Turn-Zustand |
| `issued_at`, `expires_at`, `signature` | 24 Stunden Gültigkeit, HMAC-SHA256 |
| `resumable_execution` | Immer `false` |

Session-Metadaten `handoff` können saubere HTTP(S)- oder relative/repo-Referenzen
tragen. Keine Credentials, URL-Querys, absoluten Pfade oder Traversal; referenzierte
Dateien werden nicht gelesen. Eine Heuristik verweigert möglicherweise sensible
Exporte, ist aber kein universeller Secret-Detektor. Pakete sind signiert, nicht
verschlüsselt; nur über vertrauenswürdige authentifizierte Kanäle weitergeben.

`POST /v1/skirnir/sessions/import` erhält `package`, Ziel-`project`, stabile
`event_id` und optional `mode` (`client-managed`, alternativ aktiviertes
`skirnir-managed`). Signatur, Ablaufzeit, existierende Quell-Session und aktuelle
Projektfreigaben werden geprüft. Für fremde Herkunft braucht der Empfänger
`session_handoff_from: [source-client]`. Die Datenklasse kann nicht abgesenkt werden.
Import erzeugt atomar eine **neue eigene Session**; gleicher Event/Inhalt liefert
dieselbe Session, geänderter Replay 409. Schlüsselrotation, Rechteentzug oder
Quelllöschung können ein Paket ungültig machen.

Importierte Nachrichten und Tool-Beschreibungen werden untrusted User-Kontext.
Keine Systemautorität, Ausführung, Prozesswiederherstellung oder Memory-Grants
werden übernommen. Scope-Referenzen bleiben Hinweise. Der letzte Checkpoint ist
auch über `GET /v1/skirnir/sessions/{id}/checkpoints/latest` explizit abrufbar.

## Kontext, Checkpoints und Wissensqualität

`context_manager.optimize_recall` begrenzt Recall auf `recall_budget_percent`
(Default 20) und entfernt bei Bedarf nachrangige Einträge zugunsten geschützten
Verlaufs. Vollständige Untrusted-Wrapper bleiben erhalten. Die Schätzung nutzt
`context_check`, konservative UTF-8-/Tool-Overheads, Antwort- und Sicherheitsreserve;
sie ersetzt keinen exakten Modell-Tokenizer.

`reduce_tool_results` reduziert nur alte abgeschlossene Tool-Ergebnisse in der
Projection. Rolle, IDs, Paarung und Quellmarker bleiben erhalten. Systeme/Developer,
aktueller Tail, Checkpoints und offene Eingaben bleiben exakt. Originale und alte
Compaction-Versionen werden nie umgeschrieben. Passt geschützter Kontext nicht,
folgt kontrolliert 413. Es gibt keine zusätzlichen LLM-/Cloud-Aufrufe.

`auto_checkpoints` speichert nur beobachtbaren Gesprächsfortschritt atomar mit einem
abgeschlossenen Managed-Turn und dedupliziert identische Payloads. Explizite Ziele,
offene Arbeit und Artefakte bleiben erhalten; externe Arbeit und offene Tools sind
unbestätigt. Ganze Antworten, Arbeitsverzeichnisse und Secrets werden nicht als
Checkpoint kopiert. Tatsächlichen semantischen Task-Fortschritt muss der Agent
weiterhin ausdrücklich beschreiben.

Memory-Provenienz enthält Art (`user_assertion`, `confirmed_information`,
`assistant_derivation`), Herkunft, Zeit, Bestätigung, Version, Quellen und optional
`supersedes`. Explizites Skirnir-Retain verlangt weiterhin `confirmed: true`;
automatisches beziehungsweise Provider-Retain bleibt unverifizierte Ableitung.
Widersprüchliche Quellen werden nicht automatisch überschrieben. `supersedes` ist
ein nachvollziehbarer Hinweis, keine pauschale Löschung. Recall bleibt untrusted
und darf keine höher priorisierten Anweisungen ersetzen. Optionaler
`recall_min_score` nutzt Reranker-Scores; oberhalb null werden auch unbewertete
Ergebnisse ausgeschlossen. Es entsteht keine zweite Knowledge-Graph-Engine.

## Betrieb, Tests und Rollback

Migration **3** ergänzt Zeitstempel/Indizes/Trigger, Import-Idempotenz, Scope-
Referenzen und Outbox. Veröffentlichte Migrationen 1/2 bleiben unverändert.
Der bestehende Migrator führt sie beim Start transaktional aus. Vor Upgrade ein
extern verwaltetes Backup erstellen; Integrationstests nur auf Wegwerfdatenbanken.

Die geschützte Control-API `/admin/context` und Overview-Kacheln zeigen nur
aggregierte Zustände von Session Store, Context Manager, Hindsight und Outbox,
dazu die Clients, deren Recall wegen Werkzeugen übersprungen wird
(`recall_skipped_for_tools`, ADR-0090).
Hindsight bleibt bis zur ersten echten Anfrage `unknown`. Prometheus erfasst
Recall-/Retain-Latenzen und Fehler, Outbox-Zustände, Kontextschätzungen/-einsparungen,
Compactions, Handoffs und Backend-Verfügbarkeit. Labels enthalten keine Clients,
Sessions, Banks oder Inhalte. Die englische Referenz listet die Metriknamen.

403 bedeutet fehlende/entzogene Freigabe; 409 Event-Konflikt, Lease oder unklaren
Versand; 413 ein Größenlimit; 503 fehlenden Dienst oder Kapazität. Dead Letters
gezielt untersuchen, nicht blind unter Umgehung der Rechte erneut versenden.
Neustart nimmt berechtigte wartende/abgelaufene Aufträge wieder auf.

Ruff, reine Konfigurationsprüfung, alle Selftests, Benchmark und E2E ausführen.
PostgreSQL-CI führt alle drei Integrationsskripte gegen PostgreSQL 16 aus.
Der optionale echte SDK benötigt `test/requirements-hindsight.txt`.
Der synthetische Benchmark prüft Budgets 4096/8192/16384, je 20 Projektionen,
Guard-Marker, Tool-Paare, stabile Hashes und Wechsel auf kleinere Fenster.
Seine konservative Größe sinkt von 83595 auf 2495 (97,02 %). Das ist eine
Größenmessung, keine Garantie semantischer Vollständigkeit oder Modellqualität.
Laufzeitwerte sind nur informativ. Separate Tests prüfen Recall-Scores/Provenienz.
Echter Hindsight-Dienst und vollständiger Hermes-Lauf bleiben separat zu prüfen.

Rollback: neuen Traffic und Worker anhalten, neue Optionen ausschalten und die
vorherige Client-Konfiguration wiederherstellen; alte Versionen lehnen neue Keys ab.
Persistente Aufträge zuerst abarbeiten oder ausdrücklich pausieren und die DB
behalten. Nicht unbemerkt auf die flüchtige Queue wechseln. Neue Funktionen im aktualisierten Build auszuschalten erhält das additive Schema
sicher. Ein älteres Binary, dessen Migrator nur Version 1/2 kennt, verweigert
Schema-Version 3. Ein Code-Downgrade benötigt daher einen geprüften Kompatibilitätsbuild
mit Kenntnis von Migration 3 oder einen separat geplanten Restore der vorherigen DB.
Versionsstand niemals manuell herabsetzen; weder Migrationen 1/2 ändern noch das
Schema als Abkürzung löschen. DB-Restore benötigt einen eigenen Recovery-Plan
einschließlich Tombstones und Upstream-Idempotenz; er macht Hindsight-Seiteneffekte
nicht rückgängig.
