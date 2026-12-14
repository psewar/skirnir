# Memory: Betriebsfestigkeit und Qualität

> Entscheidungen (warum): [ADR-0030](../docs/adr/0030-shared-memory-scopes-and-agent-interoperability.md)

[English reference](memory-reliability.md). Ergänzt die
[Shared-Memory-Anleitung](shared-memory-interoperability.de.md).

Neue Defaults bewahren das bisherige Verhalten: `hindsight.outbox_workers: 1`,
`hindsight.outbox_client_capacity: 0`, `context_manager.tool_result_strategy: prefix`.
Alle Verbindungswerte und Schlüssel bleiben extern.

## Kapazität und Wiederaufnahme

Eine positive Client-Kapazität begrenzt aktive Aufträge je authentifiziertem Owner
über alle Projekte. Sie sollte kleiner als die globale `outbox_capacity` sein.
Das schützt freie Plätze vor einem einzelnen Client, garantiert aber keine strikte
Round-Robin-Verarbeitung oder Reservierung für jeden Client. Globale Grenze und
aktuelle Rechte gelten weiterhin. Transaktionale Aufnahme und Retry können die
Grenzen auch bei konkurrierenden Anfragen nicht überschreiten; Replays brauchen
keinen zusätzlichen Platz.

`outbox_workers` erlaubt 1..16 parallele Worker. HTTP bleibt durch `max_inflight`
begrenzt. PostgreSQL-Leases und dieselbe Hindsight-Operations-ID sichern den
Wiederanlauf. Shutdown beendet alle Worker; abgebrochene Aufträge werden nach
Lease-Ablauf wieder übernommen. Das ist keine Exactly-once-Transportzusage.
Alle Router-Instanzen müssen dieselben aktuellen Rechte und Einstellungen nutzen.

`POST /v1/skirnir/memory/operations/{uuid}/retry` erhält zum Beispiel
`{"retry_id":"synthetic-recovery-1"}`. Nur eigene Dead Letters werden unter derselben
UUID und demselben Inhalt erneut eingeplant. Retain verlangt aktuelle Schreibrechte,
aktivierte Retention und weiterhin zulässigen Inhalt; Lösch-Retry verlangt den
separaten Delete-Grant und wartet weiterhin auf tatsächlichen Upstream-Abschluss.
Bank-Bindung und Kapazität werden erneut geprüft. Abgebrochene, entzogene oder
gelöschte Aufträge werden nicht wiederbelebt; bereinigte Retain-Payloads sind nicht
wiederherstellbar. Höchstens drei explizite Recovery-Runden sind möglich, jeweils
mit dem konfigurierten Retry-Limit und Backoff.

Dieselbe Retry-ID für Wiederholungen derselben Aktion verwenden. Alle drei IDs
bleiben im begrenzten Ledger: Auch eine verspätete alte Anfrage eröffnet keine neue
Runde. HTTP 202 bestätigt nur den lokalen dauerhaften Zustand. Die Gesamtzahl der
Versandversuche wird nie zurückgesetzt. Ein früher versendeter Auftrag wird dadurch
nicht fälschlich als unversendet abbrechbar. Neue fachliche Absicht braucht ein neues
Event, keine Löschung bestehender Idempotenzdaten.

Der Status ergänzt `last_error`, `retry_rounds` und `upstream_attempts` (Neueinreichungen
nach gescheiterter Upstream-Extraktion, siehe geprüfte Zustellung in der Shared-Memory-
Anleitung). Fehler werden ausschließlich als feste Kategorien gespeichert: unavailable,
timeout, transport, upstream_auth, upstream_rejected, protocol, remote_pending,
policy_changed, lease_expired, upstream_failed, remote_unknown.
Keine Fehlertexte, Endpunkte, Credentials oder Upstream-Bodies werden persistiert.
Die Kategorie beweist nicht, dass der Upstream noch keine Arbeit ausgeführt hat.

## Lebenszyklus beim Löschen

Entscheidung: [ADR-0076](../docs/adr/0076-deletion-lifecycle-across-stores-and-restores.md). Wo Inhalte liegen und wie sie
verschwinden:

| Speicher | Inhalt | Aufbewahrung | Löschen | Nach einem Restore |
|---|---|---|---|---|
| Sessions (Session-Store: PostgreSQL oder SQLite, ADR-0114) | Nachrichten, Checkpoints, Verdichtungen, Handoff-Importe | `session_store.retention_days`, `archived_retention_days` (0 = bleibt) | Besitzer `DELETE /v1/skirnir/sessions/{id}` (Kaskade) | im Journal; der Router löscht sie beim Start erneut |
| Memory-Outbox (Session-Store) | Retain-Inhalt bis zum Ende des Jobs; ein zur Prüfung zurückgehaltener Eintrag (ADR-0145), bis er freigegeben, abgelehnt, zurückgezogen wird oder nach `review_expire_days` verfällt, Ablehnung und Verfall verwerfen ihn sofort | `hindsight.outbox_retention_days` entfernt Inhalte beendeter Jobs; die Zeile bleibt als Tombstone | `POST .../memory/operations/{id}/delete` (Grant `delete`); mit `session_store.delete_memory_with_session` auch jede Operation aus den Antworten der gelöschten Session | im Journal; beim Start erneut markiert, bevor etwas gesendet wird |
| Gemeinsame Skills (Session-Store, `memory_skills`, ADR-0198) | Beschreibung und Text des `SKILL.md`, solange eine Version vorgeschlagen oder freigegeben ist | eine ohne Freigabe geschlossene Version wird `review_expire_days` nach dem Schließen gelöscht; ersetzte und zurückgezogene veröffentlichte Versionen behalten Name, Digest, Vorschlagenden und Freigebenden ohne Text | das Zurückziehen durch einen Prüfer (`POST .../memory/skills/{id}/withdraw`) verwirft den Text sofort | nicht im Journal: Ein zurückgespielter älterer Store liefert Skills wieder aus, die nach dem Backup zurückgezogen wurden; sie erneut zurückziehen |
| Hindsight | Dokumente und abgeleitete Fakten (`document_id` = Operations-ID) | Hindsights eigene | aus der Outbox (`delete_document`), sobald die Extraktion beendet ist | `POST /admin/memory/reconcile-deletions` löscht das Dokument jeder gelöschten Operation erneut |
| `deletions.jsonl` neben `config.yaml` | IDs abgeschlossener Löschungen (kein Inhalt) | bleibt | - | darf nicht älter als die Datenbank zurückgespielt werden |
| `decisions.jsonl` (Entscheidungsaufzeichnung, opt-in) | anonymisierte Prompt-Auszüge | höchstens 64 MiB plus eine rotierte Datei | Aufzeichnung abschalten und Dateien entfernen | - |
| Journal `events.jsonl`, Metriken | kein Inhalt | Ring / größenbegrenzt | - | - |
| Audit-Log (`client_auth.audit_log`) | kein Inhalt | mit `client_auth.audit_log_max_mib` nach Größe rotiert, `audit_log_keep` Generationen ([ADR-0132](../docs/adr/0132-the-router-rotates-its-audit-log-by-size.md)); ohne die Einstellung unbegrenzt, außer ein externes Werkzeug begrenzt es | - | - |

Eine Inferenz, deren Antwort gespeichert werden kann, nennt ihre Operation in `X-Skirnir-Memory-Operation`, damit der
Besitzer sie später löschen kann. `skirnir_memory_deletions_stuck` zählt Löschungen, deren Job tot oder widerrufen endete
(Grant weg, Bank geändert): Dieses Wissen kann noch in Hindsight liegen. Der Posture-Bericht nennt Sessions ohne
Aufbewahrungsgrenze, beim Session-Löschen behaltenes Gedächtnis und Outbox-Inhalte ohne Aufbewahrungsgrenze (Info) sowie
ein Audit-Log, das der Router nicht rotiert (`audit_log_unrotated`, Info,
[ADR-0205](../docs/adr/0205-the-posture-report-names-an-audit-log-the-router-does-not-rotate.md)): Ein externes logrotate
sieht der Router nicht, darum bleibt der Befund bei jedem Start, bis `audit_log_max_mib` gesetzt ist.

Lässt sich `deletions.jsonl` nicht schreiben, wartet die Zeile einer abgeschlossenen Löschung im Speicher (höchstens
10000) und wird mit der nächsten Löschung oder einem neuen Versuch aus der periodischen Schleife des Routers alle 60 s
geschrieben; bis dahin nennt das Problem `deletion_journal_not_writable`, wie viele warten, und Zeilen über der Grenze
zählt `deletion_journal_incomplete` bis zum Neustart
([ADR-0200](../docs/adr/0200-storage-failures-are-reported-as-problems.md)). Ein unlesbares Journal beim Start hält den
Router weiterhin an, bevor etwas gesendet wird.

Outbox, Operationsstatus und Abgleich erreichen das Gedächtnissystem nur über die Schnittstelle für Gedächtnis-Backends
([ADR-0115](../docs/adr/0115-long-term-memory-goes-through-a-memory-backend-interface.md),
[Backend-Schnittstelle](hindsight-memory.md#backend-interface)): `retain` unter der Operations-ID des Jobs, `operation`
für die Prüfung (`OpState`) und `delete_document` über die Operations-ID. Ein Backend, das mit der Outbox angeboten wird,
muss alle drei können, auch das Löschen über die Dokument-ID. Das Auftragsbuch dahinter ist der `OutboxStore` des
Session-Stores auf beiden Engines (PostgreSQL oder SQLite, ADR-0114); jedes Gedächtnis-Backend arbeitet also mit beiden.

## Datenbank und Überwachung

Migration **4** ergänzt Diagnose-/Retry-Felder, partielle Indizes und
`outbox_totals`. Migrationen 1..3 bleiben unverändert. Bestehende Zustände werden
einmal aggregiert; transaktionale Trigger halten die höchstens acht Zählerzeilen
bei Übergängen, Löschung und Rollback korrekt. Ein kurzer Advisory Lock verhindert
unterschiedliche Sperrreihenfolgen. Direkte SQL-Wartung darf diese Trigger nicht
umgehen oder nur die Job-Tabelle unabhängig von den Zählern leeren.

Statusabfragen gruppieren nicht mehr den gesamten historischen Ledger. Indizes
begrenzen die Suche nach dem ältesten aktiven Auftrag, Owner-Quoten und terminalen
Payloads. `/admin/context` liefert den im Hintergrund alle zehn Sekunden aktualisierten
Cache inklusive `checked_at`; Browser-Refreshs lösen keine zusätzlichen DB-Probes aus.
`skirnir_memory_outbox_oldest_seconds` ist das Alter seit Erstellung des ältesten
aktiven Auftrags, keine Extraktionslatenz oder Dauer seit dem letzten Retry.

Die terminale Payload-TTL verdichtet auch den Scope auf seine unveränderliche
Bank-Bindung. Owner/Projekt, UUID, Fingerprint, Retry-IDs und Zeitpunkte bleiben für
Rechte, Status, gezielte Löschung und Replay-Schutz erhalten. Dieser Ledger wächst
weiter: Automatisches Verfallen der IDs könnte alte Inhalte erneut anlegen.
Speicher- und Backup-Aufbewahrung entsprechend planen. Bereinigte Retain-Payloads
lassen sich nicht wiederholen; eine berechtigte Quellenlöschung bleibt möglich.

Rollback: alte Konfigurationswerte im aktualisierten Build setzen. Ältere Binaries
lehnen Schema 4 ab; Code-Downgrade erfordert einen geprüften Kompatibilitätsbuild oder
einen geplanten Restore. Migrationen und Versionsstand nicht nachträglich ändern.
DB-Restore macht Hindsight-Seiteneffekte nicht rückgängig.

## Provenienz und Kontextqualität

Quellenreferenzen werden einzeln geprüft und als vollständige JSON-Liste erhalten:
maximal 16 Referenzen mit je höchstens 256 Zeichen. Kein Abschneiden mitten im JSON.
Fehlerhafte Listen und nicht unterstützte Objektmetadaten werden ausgelassen.
Ein vollständiger Recall-Eintrag muss weiterhin ins bestehende Wrapper-Budget passen;
Provenienz umgeht keine Kontextgrenze. Inhalte bleiben grundsätzlich untrusted.

Mit aktivem `reduce_tool_results` kann `tool_result_strategy: head_tail` den Anfang
und das Ende alter abgeschlossener Tool-Ergebnisse erhalten, mit expliziten
Auslassungs- und Quellmarkern. `prefix` bleibt Default. Systeme/Developer, offene
Eingaben, aktueller Tail und Checkpoints bleiben exakt, Originalereignisse unverändert.
Wiederholte Compaction unter denselben Einstellungen reduziert denselben Tool-Text
nicht erneut. Ein Strategiewechsel kann früher ausgelassenen Text nicht aus einer
alten Projection rekonstruieren; dafür die Originalereignisse abrufen.

Neue synthetische Qualitätstests prüfen Entscheidungen, abschließende Fehler,
offene Aufgaben, Tool-Paare und unveränderte Originale auch bei wiederholter
Compaction und kleinerem Modellfenster. Der bisherige Größenbenchmark bleibt eine
Größen-/Stabilitätsmessung, keine Garantie semantischen Modellverständnisses.

Der Gateway akzeptiert zusätzlich den aktuellen Hermes-Default
`observation_scopes: shared` und übernimmt ihn in Outbox und Upstream-Auftrag.
Andere Scope-/Extraktionsoptionen bleiben gesperrt. Alte Aufträge ohne diese Option
behalten ihre Fingerprints; eine nachträgliche Optionsänderung desselben Events
liefert einen Konflikt statt einer stillen Überschreibung.

## Echte Integrationstests

Normale PR-CI verwendet synthetische HTTP-Dienste, PostgreSQL 16 und SQLite (die Outbox-Tests laufen auf beiden Engines).
`test/integration_live_memory.py` läuft nur mit `SKIRNIR_RUN_LIVE_MEMORY_TEST=1`;
ohne Opt-in werden echte Tests ausdrücklich als übersprungen ausgewiesen.
Bei Opt-in mit fehlender Konfiguration scheitert der Test.

Der separate manuelle Workflow **Opt-in real Hindsight memory smoke** startet
Wegwerf-PostgreSQL und einen ausschließlich über Loopback erreichbaren Hindsight-
Container. Er benötigt offizielles Image (für Reproduzierbarkeit Digest festlegen),
Provider/Modell und das Secret `SKIRNIR_LIVE_TEST_LLM_KEY`. Das Image ist
`images.hindsight.ai/hindsight` (der Name aus Hindsights Doku) oder
`ghcr.io/vectorize-io/hindsight` (wo es veröffentlicht wird); der Workflow löst einen Tag
in seinen Digest auf, prüft für diesen Digest die cosign-Signatur von Hindsights
Release-Workflow und startet genau diesen Digest, weil der Container den Schlüssel
erhält ([ADR-0197](../docs/adr/0197-the-live-memory-smoke-runs-only-a-signed-hindsight-image.md)).
Geprüft werden echte
SDK-Annahme, Extraktionsabschluss, gemeinsamer Recall, verweigerter Fremdzugriff und
gezielte Quellenlöschung einschließlich Dokument-Abwesenheit. Embedding-Modelle
können heruntergeladen werden; synthetische Extraktion kann Providerkosten erzeugen.
Container/Volumes werden anschließend entfernt, Modell-/Containerlogs nicht publiziert.
Normale PR-CI braucht weder diesen Dienst noch Modellschlüssel.

Alternativ extern `SKIRNIR_TEST_SESSION_DSN`, `SKIRNIR_TEST_HINDSIGHT_URL` und bei
Bedarf `SKIRNIR_TEST_HINDSIGHT_TOKEN` für isolierte Dienste bereitstellen und das
Skript mit Opt-in ausführen. Nur Loopback-Hindsight wird akzeptiert. Keine echte
Session-Datenbank verwenden. Testwissen und Bank-Namespace sind zufällig/synthetisch.

Für den **echten offiziellen Hermes-Provider** im installierten Hermes-Environment
zusätzlich `SKIRNIR_TEST_HERMES_PLUGIN` auf dessen Plugin-Verzeichnis setzen.
Der Test importiert den Provider mit seiner echten Runtime und verwendet seine
Retain-/Recall-Tools über den kurzlebigen Skirnir-Gateway. Nur die Konfiguration
wird ersetzt, keine HTTP-/SDK-Antworten. Vertrauenswürdige feste Plugin-Version nutzen.
Ohne Plugin-Verzeichnis meldet dieser Test einen separaten Skip; die manuelle
Container-CI installiert keinen vollständigen Agenten und führt den SDK-Fall aus.
Ein vollständiger modellgesteuerter Hermes-Agent-Lauf ist damit nicht zugesichert.

Vor Cleanup wird tatsächlicher Abschluss abgewartet. Nur eigene UUID-Dokumente
werden entfernt, niemals die ganze Bank. Cleanup-Fehler machen den Test rot;
den isolierten Dienst vor Wiederverwendung prüfen. Fehlende Marker nach stochastischer
Extraktion sind ein Testfehler, kein Erfolg. Ohne isolierten Backend-/Modellzugang
bleiben echte Extraktions- und Provider-Tests ausdrücklich **nicht durchgeführt**.
