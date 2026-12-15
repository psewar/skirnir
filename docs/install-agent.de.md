# Einen GPU-Knoten einrichten

**Deutsch** · [English](install-agent.md) · [README](../README.de.md)

Ein GPU-Knoten betreibt Ollama und den Skirnir-Agenten. Der Agent hält einen ausgehenden Tunnel zum Router: kein offener Port
am Knoten, kein Zertifikat, kein Token und keine feste IP. Interna des Agenten: [agent/README.md](../agent/README.md).

## Was ein Knoten braucht

| Was | Einzelheiten |
|---|---|
| GPU | NVIDIA mit funktionierendem Treiber (`nvidia-smi`); ohne läuft der Knoten als CPU-Knoten ([unten](#knoten-ohne-nvidia-gpu)) |
| Ollama | Installiert, an Loopback gebunden (`OLLAMA_HOST=127.0.0.1`), mit den Modellen der Rollen geladen |
| Agent | Release-Datei `skirnir-agent-<version>-windows-amd64.exe` oder `skirnir-agent-<version>-linux-amd64` aus den [Releases](https://github.com/psewar/skirnir/releases) |
| Netz | Ausgehend HTTPS zu `https://<name>:11435`; dem Zertifikat des Routers muss der Knoten vertrauen (öffentlich oder eine private CA in `router.ca_file`) |
| Update-Schlüssel (optional) | Der öffentliche Ed25519-Schlüssel des Betreibers für Selbst-Updates ([unten](#updates-und-der-update-schlüssel)) |
| Wake-on-LAN (optional) | Im BIOS und am Netzwerkadapter eingeschaltet („Wake on Magic Packet“); die MAC kennt der Router vom Agenten, WOL erlaubst du bei der Freigabe |

## Ollama vorbereiten

1. Ollama installieren und die Modelle der Rollen laden, z. B. `ollama pull qwen3:8b` für die Rolle in `config.minimal.yaml`.
   Der Router routet nur Rollen, deren Modelle ein Knoten hat.
2. Ollama an Loopback binden: `OLLAMA_HOST=127.0.0.1`. Der Agent erreicht Ollama über `127.0.0.1:11434`; lauscht Ollama auf
   allen Adressen, ist es am Router vorbei erreichbar (TM-11). Unter Linux mit dem systemd-Dienst von Ollama:
   `sudo systemctl edit ollama`, `[Service]` und `Environment="OLLAMA_HOST=127.0.0.1"` eintragen, dann
   `sudo systemctl restart ollama`. Unter Windows als Umgebungsvariable setzen oder Ollama als Kind des Agenten betreiben
   ([unten](#ollama-als-kind-des-agenten)). Auf einem Windows-Knoten, der schon läuft, erledigt das
   `agent\Set-OllamaLoopback.cmd` in einem Schritt (Doppelklick; fragt selbst nach Administratorrechten): Es erkennt, ob
   Ollama ein Kind des Agenten oder die Desktop-App eines Benutzers ist, setzt `OLLAMA_HOST=127.0.0.1:11434` an der richtigen
   Stelle, startet Ollama neu, prüft, dass es nur noch auf Loopback lauscht (sonst stellt es den alten Stand wieder her), und
   deaktiviert Firewall-Regeln, die nur Ollama öffneten. Es lehnt ab, solange andere Rechner mit Ollama verbunden sind.
   `-Check` meldet nur (ADR-0072). Das Protokoll landet im Log-Ordner des Agenten (`C:\ProgramData\skirnir-agent\logs`,
   ohne Agent im TEMP-Ordner des erhöhten Kontos), nie im Checkout; die Zeile `Log:` nennt die Datei (ADR-0089).
3. `OLLAMA_NUM_PARALLEL` sollte `max_inflight` des Knotens im Router entsprechen (Standard 2,
   [configuration.de.md](configuration.de.md#scheduler-circuit-breaker-admission)).
4. Windows: Der Ollama-Installer legt Firewall-Regeln `ollama.exe` an, die jede Quelle zulassen. Diese entfernen, Ollama braucht
   keinen eingehenden Zugriff: `Get-NetFirewallRule -DisplayName 'ollama.exe' | Remove-NetFirewallRule` in einer
   Administrator-PowerShell, oder `Install-Service.ps1 -RemoveOpenOllamaRules` (siehe [Windows-Sonderfälle](#windows-sonderfälle)).

## Windows: Einrichtung per Doppelklick

Seit Agent 0.10.0: `skirnir-agent-<version>-windows-amd64.exe` laden, doppelklicken (oder mit `setup` aufrufen), UAC
bestätigen und drei Fragen beantworten:

1. Router-Adresse, z. B. `https://<name>:11435`,
2. öffentlicher Update-Schlüssel des Betreibers (base64; leer = Selbst-Update später ergänzen),
3. der Benutzer, der den Dienst ohne Administratorrechte steuern darf.

Danach schreibt setup `C:\ProgramData\skirnir-agent\config.yaml`, kopiert sich nach `C:\Program Files\skirnir-agent\`, richtet
den Dienst *Skirnir Agent* ein (technischer Name `SkirnirAgent`, LocalSystem, Autostart, Neustart nach Absturz), legt die
GPU-Z-Relay-Aufgabe an (bei Anmeldung, ohne Adminrechte), startet den Dienst und zeigt Gesundheit und Fingerprint. Der Schlüssel
entsteht beim ersten Start unter `…\identity\` (DPAPI-geschützt), Logs liegen unter `…\logs\`. Der Knoten erscheint in der
Web-UI unter *Knoten* (und auf der Startseite) zur Freigabe.

Ein erneuter Aufruf von setup aktualisiert an Ort und Stelle. Bei vorhandener Konfiguration bietet es an, einen fehlenden
Update-Schlüssel zu ergänzen und ein altes `NT SERVICE`-Konto auf LocalSystem umzustellen (nötig für den GPU-Schutz);
Identität und Logs bleiben. Das Windows-setup fragt nicht nach einer CA: Für eine private CA `ca_file` unter `router:` in der
Konfiguration ergänzen ([unten](#dem-router-zertifikat-vertrauen)).

### Wenn Windows die Datei blockiert

Die Release-Binary ist nicht Authenticode-signiert ([ADR-0179](adr/0179-the-windows-agent-binary-stays-unsigned-for-now.md)).
Smart App Control blockiert eine unsignierte Datei, solange Microsofts Cloud-Dienst kein Urteil über sie hat, am ehesten kurz
nach einem Release. Eine Ausnahme für eine einzelne App gibt es nicht.

- **Update eines laufenden Knotens:** Zunächst ist nichts zu tun. Der alte Agent läuft weiter, der Knoten meldet das Update als
  `failed` mit der Art `app_control`, und mit automatischen Updates versucht es der Router alle 30 Minuten erneut. Ohne sie das
  Update in der Web-UI noch einmal starten.
- **Erste Installation:** Später noch einmal versuchen. Die Herkunft der Datei lässt sich inzwischen prüfen:
  `gh attestation verify skirnir-agent-<version>-windows-amd64.exe --repo psewar/skirnir`.
- **Bleibt sie blockiert:** Für ein früheres Release gibt es vielleicht schon ein Urteil. Auf verwalteten Geräten kann eine
  App-Control-Richtlinie den Hash der Datei zulassen. Mit einem Code-Signing-Zertifikat einer CA aus dem Microsoft Trusted Root
  Program lässt sich die eigene Kopie signieren (`agent/sign.ps1`), und zwar vor dem Update-Manifest, weil das Manifest den
  Hash der Datei nennt.

Smart App Control auszuschalten hilft auch, nimmt aber jedem Programm auf dem Rechner diesen Schutz.

### Windows-Sonderfälle

`agent/Install-Service.ps1` bleibt nur für Sonderfälle: alte geplante Aufgaben entfernen, die den Agenten betrieben, und die
offenen Firewall-Regeln des Ollama-Installers. Es erwartet eine Konfiguration unter `C:\ProgramData\skirnir-agent\config.yaml`
und eine gebaute `agent\dist\skirnir-agent.exe` daneben; als Administrator ausführen, z. B.
`powershell -ExecutionPolicy Bypass -File agent\Install-Service.ps1 -RemoveOpenOllamaRules`. Weitere Schalter:
`-RemoveOllamaLanRules`, `-SkipGpuzRelay`, `-LegacyTasks <namen>`.

## Linux: setup

Seit Agent 0.30.0 ([ADR-0070](adr/0070-linux-agent-setup-and-private-router-ca.md)):

```bash
chmod +x skirnir-agent-<version>-linux-amd64
sudo ./skirnir-agent-<version>-linux-amd64 setup --router https://<name>:11435 [--update-key <öffentlicher Schlüssel>] [--ca-file <pem>]
```

Ohne `--router` fragt setup Router-Adresse und Update-Schlüssel im Terminal ab. Bevor es handelt, prüft es root, eine
`https://`-Router-Adresse, das Format des Update-Schlüssels (base64, 32 Byte) und die CA-Datei. Dann

- schreibt es `/etc/skirnir-agent/config.yaml` (nur für den Eigentümer; nur wenn keine existiert, eine vorhandene bleibt
  unverändert) mit Router-URL, `router.ca_file`, `tunnel.upstream: http://127.0.0.1:11434`, `update.public_key`,
  `identity.dir` und `logging.dir`,
- legt es `/var/lib/skirnir-agent` (der Knotenschlüssel, Modus 0600, liegt in dessen Ordner `identity`) und
  `/var/log/skirnir-agent` an,
- installiert es die Binary als `/opt/skirnir-agent/skirnir-agent` mit dem Link `/usr/local/bin/skirnir-agent` (die Binary
  einer älteren Installation dort wird zum Link) und die Unit `/etc/systemd/system/skirnir-agent.service`,
- prüft es die Konfiguration wie `check-config`, führt `systemctl daemon-reload`, `systemctl enable` und
  `systemctl restart skirnir-agent` aus (ein erneutes `setup` bringt so auch die Unit eines bestehenden Knotens auf Stand),
- zeigt es den `identity`-Befehl für den Fingerprint-Vergleich. Die letzte Zeile ist `STATE: installed`.

**Stattdessen von Hand:**

```bash
sudo install -D -m 755 skirnir-agent-<version>-linux-amd64 /opt/skirnir-agent/skirnir-agent
sudo ln -sf /opt/skirnir-agent/skirnir-agent /usr/local/bin/skirnir-agent
sudo mkdir -p /etc/skirnir-agent /var/lib/skirnir-agent /var/log/skirnir-agent
sudo cp config.yaml /etc/skirnir-agent/config.yaml    # aus agent/config.example.yaml; identity.dir und logging.dir unter /var setzen
sudo cp agent/skirnir-agent.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now skirnir-agent
```

Die Unit startet `/opt/skirnir-agent/skirnir-agent run --config /etc/skirnir-agent/config.yaml` mit `ProtectSystem=strict`
und `ProtectHome=read-only`; schreiben darf sie nur `/var/lib/skirnir-agent`, `/var/log/skirnir-agent`,
`/opt/skirnir-agent` (das Selbst-Update legt die neue Binary neben die alte) und für ein Ollama-Kind `/root/.ollama`. Sie
behält nur `CAP_SYS_ADMIN`, das der NVIDIA-Treiber für das Power-Limit des GPU-Schutzes verlangt, und einen
Systemaufruf-Filter (`@system-service`) ohne Mount- und Modulaufrufe, damit diese Capability das schreibgeschützte
System nicht wieder öffnen kann (ADR-0084). Ein Knoten, der vor Agent 0.32.0 eingerichtet wurde, bekommt den neuen
Aufbau durch ein erneutes `sudo skirnir-agent setup`.
Prüfen mit `skirnir-agent status --config /etc/skirnir-agent/config.yaml` und `journalctl -u skirnir-agent -f`.

## Ollama als Kind des Agenten

Der Agent kann Ollama als Kind-Prozess führen (`children:` in seiner Konfiguration), damit ein Knoten nach dem Reboot ohne
Anmeldung bereit ist; weitere Dienste beaufsichtigt er auf dieselbe Weise. Unter Windows ersetzt das die Tray-App:

- Benutzer-Umgebungsvariablen gelten für das Dienstkonto nicht, darum kommen `OLLAMA_HOST=127.0.0.1:11434`, `OLLAMA_MODELS`,
  `OLLAMA_NUM_PARALLEL` usw. ins `env` des Kindes.
- Das Programm muss in einem Ordner liegen, den nur Administratoren ändern können (ADR-0085). Der Agent startet es
  als LocalSystem (ein Kind mit `run_as: system` behält diese Rechte); wer `ollama.exe`, dessen Ordner oder einen Ordner darüber ändern darf, liesse damit
  Code als System laufen. Der Benutzer-Installer legt Ollama unter `%LOCALAPPDATA%\Programs\Ollama` ab,
  das diesem Benutzer gehört.
  `agent\Move-OllamaProtected.cmd` zieht es in einem Schritt um (Doppelklick; fragt selbst nach Administratorrechten):
  Es kopiert den Programmordner nach `C:\Program Files\Ollama` (die Kopie übernimmt dessen Rechte), stellt `cmd` des
  Kindes dorthin, lässt `check-config` zustimmen, startet den Dienst neu und prüft, dass Ollama aus der Kopie
  antwortet - sonst stellt es die Konfiguration wieder her. `-Check` meldet nur; das Protokoll landet wie bei
  `Set-OllamaLoopback.cmd` im Log-Ordner des Agenten (ADR-0089). Die Ollama-Updates des Routers ersetzen die Dateien in der Kopie. Sonst startet der Agent das Kind nicht: `check-config` und der Status nennen den Pfad und wer ihn ändern könnte
  (`refused`), und ein Selbst-Update, das ein Kind ablehnen würde, behält die laufende Version. Eine bewusste Ausnahme ist
  `user_writable_reason: "<warum>"` am Kind; der Grund bleibt im Status und im Log sichtbar.
- Die Tray-App `ollama app.exe` darf daneben **nicht** laufen (sie versucht ständig, einen eigenen Server zu starten); ihren
  Autostart abschalten.
- Ollama-Updates kommen dann über den Router ([operations.de.md](operations.de.md#ollama-updates)); der Updater der Tray-App
  greift nicht mehr.

**Kinder ohne Systemrechte messen** (ADR-0087): `skirnir-agent probe-identity` startet jedes aktive Kind einmal unter
jedem Kandidaten-Token - `system` (heutige Rechte, Vergleich), `restricted` (ohne Administratorrechte, Integrität mittel)
und `localservice` - auf einem eigenen Prüf-Port, damit die laufenden Kinder ungestört bleiben. Es meldet, ob das Kind
gesund wird, CUDA zeigt, sein Grafikspeicher ihm zugeordnet wird und es mit seinem Job-Objekt endet, und ob die eigenen
Funktionen des Agenten (Power-Limit des GPU-Schutzes, GPU-Z, Prozesspfade, Benutzer-Hives) unter diesem Token gehen. Aus
einer Administrator-Eingabeaufforderung mit der installierten Binary starten; es läuft dann einmal als LocalSystem und
legt den Bericht neben der Konfiguration ab (`probe\probe-identity-<zeit>.json`). Das Upstream-Kind (ein grosser
Modellserver) bleibt aussen vor, ausser mit `--with-upstream "<grund>"`; `--child` und `--token` grenzen ein. Am laufenden
Dienst ändert sich nichts.

**Kinder laufen als LOCAL SERVICE** (ADR-0088): Unter Windows läuft jedes Kind als eingebautes Konto
`NT AUTHORITY\LOCAL SERVICE` statt mit dem LocalSystem des Dienstes; ein Fehler in Ollama, im STT-Dienst oder in Strata
bringt damit nicht mehr das System. Vor jedem Start leitet der Agent die Ordner, die das Kind braucht, aus `cmd`, `cwd`,
`env` und `args` ab (jeder Wert, der genau ein absoluter Pfad ist), prüft jeden als LOCAL SERVICE und vergibt, was fehlt:
Lesen auf Ordnern ausserhalb des Datenordners des Agenten, Ändern nur auf dem eigenen Ordner des Kindes im
**Datenordner der Kinder** `C:\ProgramData\skirnir-agent-children\<ordner>` (ADR-0091; der Datenordner des Agenten mit
angehängtem `-children`). Diesen Ordner legt der Agent vor dem ersten Start selbst an, lesbar nur für System und
Administratoren (LOCAL SERVICE darf ihn nur auflisten), und lehnt Kinder mit Daten darin ab, wenn jemand anderes ihn
ändern kann - dann den Ordner löschen, der Agent legt ihn neu an. Soll er auf einem anderen Laufwerk liegen, etwa die Modelle auf einer
zweiten NVMe, nennt ihn der Schlüssel `children_data_dir: 'G:\skirnir-agent-children'` auf oberster Ebene (Agent 0.42.0,
ADR-0181): Der Agent behandelt ihn genau wie den Standardordner (legt ihn geschützt an, lehnt ihn ab, solange andere ihn
ändern können), und die Konfigurationsprüfung lehnt Laufwerkswurzeln, Netzwerkpfade, Systemordner und jeden Ordner ab,
der sich mit dem Datenordner des Agenten überschneidet. Löschen auf dem Wurzelordner eines Laufwerks (Datenlaufwerke
geben es `Authentifizierte Benutzer`) zählt nicht gegen einen Ordner darunter. Vorhandene Daten dorthin umziehen: Dienst
stoppen, Ordner als Administrator verschieben, Schlüssel und die Pfade in `env`/`args` setzen, Dienst starten. Die Daten der Kinder (Modelle und Home von Ollama,
Caches, Logs, die ein Kind selbst schreibt) gehören dorthin, nicht in den Ordner des Agenten: LOCAL SERVICE darf den
Ordner des Agenten nicht auflisten, und ein Programm, das seine Pfade auflöst (Ollama, jedes Go-Programm), scheitert
darunter mit "Access is denied", obwohl es die Dateien öffnen dürfte. Daten, die noch im Ordner des Agenten liegen,
funktionieren für andere Programme weiter; Log und `check-config` nennen sie mit `move to <ordner>` - Kind stoppen,
Ordner verschieben, Pfad in der Konfiguration ändern. Für jeden Pfad meldet der Status zudem, ob das Kind ihn auflösen
kann (`children[].access[].resolve`: `ok` oder der Ordner darüber, den das Kind nicht auflisten darf). Eine Laufwerkswurzel,
ein Systemordner oder ein ganzes Benutzerprofil wird nur geprüft, nie freigegeben - dann einen engeren Ordner nennen.
Ebenso ein Pfad hinter einem Link (Junction, symbolischer Link, Cloud-Ordner) - dann den Zielordner nennen -, und
`write_paths` ausserhalb des Datenordners nur, wo ausser System und Administratoren niemand sie ändern kann.
Ordner, die die Befehlszeile nicht nennt (Modelle aus einer Datei, die das Kind liest), gehören in `read_paths` und
`write_paths`. Das Ergebnis steht im Status (`children[].run_as`, `children[].access`) und in `check-config`; jede
Freigabe wird protokolliert. Ein Kind, dessen Zugriff sich nicht herstellen lässt, wird abgelehnt und jede Minute neu
geprüft, nie stattdessen als System gestartet. `run_as: system` lässt ein Kind auf LocalSystem, nur mit
`run_as_reason: "<warum>"`. Freigaben bleiben, wenn ein Kind entfernt wird; entfernen mit
`icacls <ordner> /remove:g *S-1-5-19`. Unter Linux laufen Kinder mit dem Konto des Agenten, die Schlüssel gelten dort nicht.

Der Beispieleintrag `children:` für Ollama samt den nötigen Ordnerrechten steht in
[agent/config.example.yaml](../agent/config.example.yaml). Nach einer Änderung der Konfiguration `skirnir-agent check-config`
ausführen und den Dienst neu starten (`skirnir-agent restart` unter Windows, `systemctl restart skirnir-agent` unter Linux).

## llama-server im Router-Modus hinter dem Agenten

Der `llama-server` von llama.cpp, ohne Modell gestartet (kein `-m`), arbeitet als eigener Router: Er bedient die Modelle
seines Caches, von `--models-dir <ordner>` oder von `--models-preset <datei>` und lädt und entlädt sie einzeln, jedes in
einem eigenen Prozess. Seit Agent 0.44.0 und Router 0.66.0
([ADR-0187](adr/0187-llama-server-in-router-mode-is-an-upstream-whose-models-the-router-loads-and-unloads.md)) steuert der
Skirnir-Router einen solchen Server Modell für Modell, wie er Ollama steuert:

```yaml
tunnel:
  upstream: http://127.0.0.1:8080
  upstream_api: llama-server      # OpenAI-kompatibel; im Router-Modus lädt und entlädt der Router seine Modelle
  # upstream_child: llama         # freiwillig: das Kind, das ihn ausführt, für Ersatz-Umschalten und Fenster
```

- Beginnt ein Spiel, entlädt der Router jedes Modell außer den `busy_ok`-Modellen, eines nach dem anderen; die kleinen
  Modelle bedienen während des Spiels weiter, ohne Ersatz-Ollama. Ist die Karte frei, wärmt er die Rang-1-Modelle der
  Rollen vor, und eine Anfrage lädt das Modell, das sie braucht. Einen mit einem Modell (`-m`) gestarteten Server
  behandelt er wie mit `upstream_api: openai`.
- Den Server als Agent-Kind ausführen (`children:`, wie in [reference.de.md](reference.de.md#optionaler-openai-kompatibler-knoten))
  und das Ollama-Kind abschalten: Beide brauchen die GPU. Unter Windows zählt der Grafikspeicher seiner Modellprozesse dann
  als der eigene des Agenten; unter Linux misst der Agent ihn nicht je Prozess, dort zählt er als fremder Speicher (was das
  bedeutet, steht in der Referenz).
- `tunnel.upstream_child` ist freiwillig. Ohne hält der Router den Server nie an; mit bleibt das Anhalten für das
  Umschalten auf den Ersatz und das Upstream-Fenster verfügbar.
- Jedes Modell mit `weights_gib` (und `kv_gib_per_1k`) in den Katalog des Routers eintragen: Der Server meldet keine
  Größen, und der Router plant sein Laden mit diesen Zahlen.
- Empfohlenes Startargument: `--models-memory-margin <MiB>`. Damit hält der Server so viel Grafikspeicher je Gerät frei und
  entlädt seine am längsten ungenutzten Modelle, bis ein neues passt, sodass ein Laden, das der Router nicht geplant hat,
  etwa die Anfrage eines anderen Clients, nicht an Speichermangel scheitert. `--models-max` (Standard 4) begrenzt, wie
  viele Modelle er geladen hält.
- `--sleep-idle-seconds <s>` und `busy_ok` arbeiten zusammen: Der Server gibt Modelle frei, die so lange ungenutzt waren,
  und lädt eines bei seiner nächsten Anfrage neu, der Router entlädt bei Spielbeginn die großen und behält die
  `busy_ok`-Modelle. Ein schlafendes Modell zählt als nicht geladen, und das Vorwärmen lässt es schlafen.
- Automatisches Laden (`--models-autoload`, Standard) darf an bleiben oder mit `--no-models-autoload` aus sein: Der Router
  lädt ein Modell mit `POST /models/load`, bevor er eine Anfrage dafür schickt.

Der Agent reicht nur `POST /models/load` und `POST /models/unload` an den Server durch, nie `/models` selbst, das Modelle
herunterlädt und löscht; Modelle auf dem Knoten selbst herunterladen.

## Dem Router-Zertifikat vertrauen

Der Agent prüft das Zertifikat des Routers für den Tunnel und für Update-Downloads mit dem Zertifikatsspeicher des
Betriebssystems. Für eine private CA:

```yaml
router:
  url: https://<name>:11435
  ca_file: /etc/skirnir-agent/router-ca.pem   # zusätzlich zum Systemspeicher vertraut
```

(`setup --ca-file` unter Linux schreibt das). `check-config` lehnt eine unlesbare Datei oder eine ohne PEM-Zertifikat ab.

Die Router-Adresse muss `https://` mit einem Host sein. Seit Agent 0.44.2 (ADR-0192) lehnen `check-config` und der Start
`http://` ab: Der Tunnel liefe dann unverschlüsselt, und jeder auf dem Weg könnte Prompts und Antworten lesen und sich als
Router ausgeben. Beide Einrichtungen fragen nur nach `https://`. Für einen Router auf Loopback in einem Test steht der Grund
in der Konfiguration; der Agent nimmt das an und sagt es bei jedem Start:

```yaml
router:
  url: http://127.0.0.1:11435
  allow_plain_http: router on loopback for a local test
```

**Bricht Konfigurationen mit `http://`:** `allow_plain_http` mit dem Grund ergänzen, besser auf `https://` umstellen.

## Post-Quanten-Schlüsselaustausch

Das TLS des Agenten (Go) bietet zuerst die hybriden Post-Quanten-Gruppen X25519MLKEM768, SecP256r1MLKEM768 und
SecP384r1MLKEM1024 an und fällt für einen Router oder Reverse-Proxy ohne sie auf eine klassische Gruppe zurück
([ADR-0207](adr/0207-tls-links-prefer-a-hybrid-post-quantum-key-exchange-with-a-classical-fallback.md)). Die
Protokollzeile des Tunnels nennt das Ergebnis, z. B. `tunnel: connected to wss://..., ... key exchange X25519MLKEM768`,
und ab Agent 0.45.0 meldet der Agent es dem Router (`tunnel_key_exchange`, in der Knotenansicht;
[ADR-0209](adr/0209-the-key-exchange-of-the-runtime-and-of-each-tunnel-is-reported-as-a-fact.md)). Ein Router mit
OpenSSL 3.5 oder neuer bekommt die hybride Gruppe, einer mit OpenSSL 3.0 eine klassische, siehe
[install-router.de.md](install-router.de.md#post-quanten-schlüsselaustausch).

Um einen Router ohne die hybride Gruppe abzulehnen, sie verlangen:

```yaml
router:
  url: https://<name>:11435
  key_exchange: hybrid_required   # Vorgabe: hybrid_preferred
```

Tunnel und Update-Downloads bieten dann nur die hybriden Gruppen und TLS 1.3 an; ein Router oder Proxy ohne sie scheitert
am Handshake, bevor der Agent seine Anmeldung sendet, und der Agent versucht es weiter wie bei einem unerreichbaren Router
([ADR-0208](adr/0208-router-and-agent-can-require-the-hybrid-key-exchange-on-their-links.md)). `check-config` lehnt einen
unbekannten Wert ab und `hybrid_required` mit einer `http://`-Router-Adresse. Verbindungen zu MQTT, zum Secret-Store und
zur Release-Quelle von Ollama behalten die Vorgabe von Go mit Rückfall.

## Knoten freigeben

Ein neuer Agent erzeugt beim ersten Start seinen Ed25519-Schlüssel, meldet sich an und wartet in der Web-UI unter *Knoten*
als *wartend* (Zähler an *Knoten*, eine Zeile auf der Startseite; Home-Assistant-Sensor *Knoten wartet auf Freigabe*). Vor der Freigabe:

1. Auf dem Knoten als Administrator bzw. root `skirnir-agent identity` ausführen (Windows:
   `"C:\Program Files\skirnir-agent\skirnir-agent.exe" identity`; Linux: `sudo skirnir-agent identity`).
2. Den Fingerprint mit dem in der UI vergleichen, über einen anderen Weg als das Netz, über das sich der Knoten angemeldet hat
   (TM-07).
3. Freigeben und Wake-on-LAN, Gewicht und das MQTT-Gerät des Knotens einstellen.

Um neue Agenten nur aus den eigenen Netzen anzunehmen, diese in `router.agent_enrollment_networks` eintragen (CIDR, z. B.
`[192.0.2.0/24, 2001:db8::/32]`). Ein Schlüssel, den der Router noch nicht kennt, wird dann von anderswo abgewiesen, bevor
er als wartend erscheint; bekannte Agenten verbinden sich weiter von überall. Leer oder fehlend heißt jede Adresse, wie
bisher. Hinter einem Proxy sieht der Router die Adresse des Proxys (ADR-0136, TM-07).

Nach der Freigabe bekommt der Agent sein Konfigurationspaket durch den Tunnel (Heartbeat-Takt, optional MQTT-Zugang) und
braucht keine eigenen Secrets. Kein Token, keine Firewall-Regel, keine IP von Hand.

## Was der Agent tut

- Baut den Tunnel zum Router (`wss://…:11435/v1/tunnel`) und hält ihn mit Backoff; ein Router-Neustart kostet 1–2 s.
- Weist sich mit dem beim ersten Start erzeugten **Ed25519-Schlüssel** aus (Windows: DPAPI-geschützt); unbekannte Schlüssel
  warten im Router auf Freigabe.
- Meldet alle 2 s GPU-Auslastung und VRAM (NVML direkt, Rückfall `nvidia-smi`), Hostname, MAC, Versionen; seit Agent 0.6.0 auch
  Temperatur, Leistung und Power-Limit, Lüfter, Drosselgründe und, wenn auf einem Windows-Knoten GPU-Z läuft,
  Speichertemperatur, Hot Spot, GPU-Spannung sowie Leistung und Spannung am 16-Pin-Stecker (alles im Knotenzustand des Routers
  und als Home-Assistant-Sensoren). Außerdem meldet er den Zustand von Ollama, laufende Spiele und freien Hauptspeicher
  ([configuration.de.md](configuration.de.md#rollen-und-stufen)).
- Bekommt nach der Freigabe sein Konfigurationspaket durch den Tunnel: das Heartbeat-Intervall (nur von 1 bis 60 s
  übernommen), den Knotennamen und den MQTT-Zugang samt Home-Assistant-Gerät. Die MQTT-Einstellungen, die zum Knoten gehören,
  bleiben lokal (Agent 0.44.1, ADR-0190): `mqtt.interval_s` (1 bis 3600 s, Standard 30), `ollama_url` (eine http(s)-URL mit
  Host, Standard `http://127.0.0.1:11434`), `discovery_prefix`, `alias_model`, `stt_child`, `stt_fallback_port` und
  `entity_language` kommen nur aus der eigenen Konfiguration des Agenten oder den Standardwerten, nie vom Router;
  `check-config` lehnt Werte außerhalb dieser Bereiche ab, mit oder ohne lokales `mqtt.host`.
- Kann Ollama und weitere Dienste als Kinder führen (oben).
- Reicht an Ollama nur durch, was der Router braucht: `POST /api/chat`, `/api/generate`, `/api/embed`, `/api/embeddings`,
  `/api/show`, `GET /api/tags`, `/api/ps`, `/api/version` und für OpenAI-kompatible Server `POST /v1/chat/completions`,
  `/v1/embeddings`, `GET /v1/models` und für einen llama-server im Router-Modus (`upstream_api: llama-server`, Agent
  0.44.0) `POST /models/load` und `POST /models/unload`. Alles andere - Modellverwaltung wie `/api/pull`, `/api/delete`
  oder `/models` von llama-server (Herunterladen, Löschen), Blob-Uploads - beantwortet er mit 403
  `path_not_allowed_on_node`, ohne Ollama oder den Server zu erreichen, die mit den Dienstrechten des Agenten laufen
  (Agent 0.31.0, ADR-0073). Modelle werden auf dem Knoten selbst geladen.
- Stellt optional einen TLS-Proxy vor Ollama (`ollama_proxy`, Port 11443, Zertifikat per Fingerprint gepinnt) für Router, die
  ohne Tunnel direkt zugreifen sollen. Er verlangt das Router-Token (`X-Router-Token`, in konstanter Zeit verglichen; sonst
  401) und reicht seit Agent 0.44.1 (ADR-0190) dieselben Pfade durch wie der Tunnel vor Ollama und sonst nichts:
  Modellverwaltung, Blob-Uploads, `/models/load` und `/models/unload` von llama-server (ADR-0187, nur über den Tunnel)
  und andere Methoden bekommen 403 `path_not_allowed_on_node`. Die `routes:` des Tunnels gelten für den Proxy
  nicht, er steht nur vor Ollama. Leerlaufende Verbindungen schließt er nach 2 Minuten; eine gestreamte Antwort hat keine
  Zeitgrenze. Jeder Proxy-Knoten sollte ein eigenes Token haben (Router 0.69.0, ADR-0196): Am Router nennt
  `nodes.<name>.proxy_token_env` eine Umgebungsvariable in Großbuchstaben, die auf `_PROXY_TOKEN` endet, eine je Knoten
  (gerendert wie die anderen Geheimnisse, `render-env.sh` `EXTRA_SECRET_KEYS`); ihr Wert ist das `router.token` des Agenten. Der Router
  schickt diesem Knoten dann nur sein eigenes Token; ohne den Schlüssel schickt er das routerweite
  `router.heartbeat_token`, das alle solchen Knoten teilen würden, und der Sicherheitsbericht nennt den Knoten
  (`node_proxy_token_shared`). Ist die Variable nicht gesetzt, erreicht der Router den Knoten nicht über seinen Proxy.
  `/admin/state` zeigt je Knoten, welches Token er bekommt (`proxy_token`).
- **Schützt die GPU** mit einem Power-Limit, standardmäßig an ([reference.de.md](reference.de.md#gpu-schutz)).

## Knoten ohne NVIDIA-GPU

Seit Agent und Router 0.36.0 (ADR-0102) kann auch ein Rechner ohne NVIDIA-GPU Knoten sein: ein CPU-Rechner für Inferenz oder
einer mit AMD-, Intel- oder Apple-GPU (sie laufen als CPU-Knoten, bis der Agent sie messen kann). Das entscheidet `gpu.probe`
in der Agent-Konfiguration:

| `gpu.probe` | Verhalten |
|---|---|
| `auto` (Standard) | Sucht wie bisher eine NVIDIA-GPU (NVML, dann `nvidia-smi`). Nur wo der Agent früher den Start verweigerte (beides fehlt), läuft er ohne GPU |
| `nvidia` | Startet ohne NVIDIA-GPU nicht, wie bis Agent 0.35 |
| `none` | Sucht nicht; der Knoten ist ein CPU-Knoten |

Ohne GPU meldet der Agent bei der Anmeldung und in jedem Heartbeat `gpu_present: false`, schickt keine GPU-Werte, und der
GPU-Schutz meldet `not_applicable` (kein Problem). Der Router bemisst Modelle dann nach dem Hauptspeicher des Knotens:
verfügbarer RAM plus was Ollama hält, abzüglich der Reserve (mindestens `modes.memory_pressure.min_free_gib`), und ein Modell
größer als der gesamte RAM ist `model_too_large`. Eine GPU-busy-Erkennung gibt es für so einen Knoten nicht.
`skirnir-agent status` zeigt `GPU: none (gpu.probe ...)`.

Die Spielerkennung (Windows) lässt sich auf einem Rechner, auf dem nie gespielt wird, mit `game.enabled: false` abschalten
(ADR-0103); unter Linux ist sie ohnehin aus. Die Namen der Home-Assistant-Entitäten des Knotens sind standardmäßig deutsch;
`mqtt.entity_language: en` macht sie englisch, ohne die Entitäts-IDs zu ändern.

Ein Kind kann eine eigene Home-Assistant-Entität haben (Agent 0.43.0, ADR-0183): `ha_entity: {name: 'TTS-Dienst'}` in
seinem `children:`-Eintrag legt den binary_sensor `<gerät>_child_<name>` an. Er ist ON, solange das Kind läuft und seine
Gesundheitsprüfung (`health_tcp_port`) besteht. Eine Automation kann auf einen Ersatzdienst umschalten, solange er OFF
ist. `icon` ist optional (Standard `mdi:application-cog`). Der Name des Kindes wird Teil der Entitäts-ID: klein
geschrieben, andere Zeichen als a-z, 0-9 und `_` werden zu `_`. Wird der Schlüssel später entfernt, bleibt die Entität
in Home Assistant; dort löschen oder vor der Änderung `mqtt-clear` ausführen.

## Updates und der Update-Schlüssel

Agenten aktualisieren sich über den Router: Der Betreiber legt Binaries mit einem Manifest auf den Router, signiert mit einem
**Betreiber-Schlüssel** (nie vom Router); die Agenten holen sie über ihre ausgehende Verbindung, prüfen Signatur und Hash,
tauschen sich selbst und starten neu. Ohne `update.public_key` lehnt ein Agent jeden Update-Auftrag ab.

Den Schlüssel einmal erzeugen, auf einem anderen Rechner als dem Router, nur mit Python und `cryptography`
([ADR-0068](adr/0068-standalone-agent-key-and-release-tool.md)):

```bash
python deploy/agent_keys.py --keys <schlüsselordner> create      # erster Schlüssel; zeigt den öffentlichen Teil für update.public_key
python deploy/agent_keys.py --keys <schlüsselordner> state       # gibt es einen Schlüssel? (öffentlicher Teil)
```

Den öffentlichen Teil an setup geben (Windows Frage 2, Linux `--update-key`). Bei einem Knoten, der ohne ihn eingerichtet
wurde, setup erneut ausführen (Windows fragt danach) oder unter Windows `agent\Set-UpdateKey.cmd -Step Add -Key "<öffentlicher Schlüssel>"`
in einer Administrator-Eingabeaufforderung (mit Sicherung, `check-config` und Rückweg; `-Step Check` zeigt die vertrauten
Schlüssel). Ein Release veröffentlichen:

```bash
python deploy/agent_keys.py --keys <schlüsselordner> sign-release <dist> --version <v> [--out <ordner>]
```

schreibt `manifest.json` und die nach dem Release benannten Binaries (Standard `<dist>/publish`); diese nach
`/etc/skirnir-router/agent/` auf den Router kopieren. Rollout, Schlüsselwechsel (`next`, `use-next`) und ein verlorener
Schlüssel (`replace-lost "<grund>"`): [operations.de.md](operations.de.md#agent-updates-und-rollout).

**Hybride Signatur (Post-Quanten, Agent 0.46.0).** Hat der Betreiber einen ML-DSA-65-Schlüssel (`agent_keys.py create
--mldsa`), kann ein Knoten verlangen, dass jedes Release zusätzlich eine gültige ML-DSA-65-Signatur trägt
([ADR-0213](adr/0213-agent-updates-can-require-a-hybrid-ed25519-and-ml-dsa-65-signature.md)):

```yaml
update:
  public_key: <base64 Ed25519>
  mldsa_public_keys: [<base64 ML-DSA-65, die Zeile aus `agent_keys.py state`>]
```

Der Knoten lehnt dann ein Release mit der Ed25519-Signatur allein ab und behält seine Binary. `check-config` lehnt einen
Schlüssel ab, der kein öffentlicher ML-DSA-65-Schlüssel ist (mit seiner Position), ebenso `mldsa_public_keys` ohne
`public_key`. Ohne die Einstellung ändert sich nichts. `Set-UpdateKey.cmd` kann ML-DSA-Schlüssel noch nicht setzen: unter
Windows die Konfigurationsdatei bearbeiten, `skirnir-agent check-config` ausführen und den Dienst neu starten.

## Agent-Befehle

| Befehl | Was er tut |
|---|---|
| `setup` | Installieren oder aktualisieren (Windows: Standard ohne Verb, Doppelklick; Linux: `sudo skirnir-agent setup [--router URL] [--update-key KEY] [--ca-file PEM]`) |
| `install`, `uninstall`, `apply-rules` | Dienst anlegen oder entfernen, ACLs, Firewall-Regeln und Steuerrecht neu setzen (Windows, Administrator) |
| `start`, `stop`, `restart` | Dienst steuern (Windows; ohne Administratorrechte, sobald `install` das Steuerrecht vergeben hat) |
| `status` | Dienstzustand und `/health` des laufenden Agenten |
| `run` | Im Vordergrund laufen (Konsole/systemd, Strg-C beendet) |
| `identity` | Fingerprint und öffentlicher Schlüssel, zum Vergleich mit der Router-UI vor der Freigabe |
| `check-config` | Konfiguration laden und prüfen |
| `gpu` | Messquelle (NVML/nvidia-smi) und alle Sensoren einmal, GPU-Z eingeschlossen |
| `game` | Spielerkennung und Hauptspeicher einmal (Spielordner, Programmnamen, Treffer) |
| `mqtt-clear` | Die retained Discovery-Konfigurationen dieses Geräts löschen (Testgeräte aufräumen) |
| `gpuz-relay` | GPU-Z-Sensoren aus der Anmeldesitzung an den Dienst reichen (Windows; Aufgabe bei Anmeldung) |
| `version` | Version |

Jedes Verb nimmt `--config <pfad>` (Standard `C:\ProgramData\skirnir-agent\config.yaml` bzw. `/etc/skirnir-agent/config.yaml`).

## Konfigurationsprüfung

Der Agent lehnt eine Konfiguration mit einem Schlüssel auf oberster Ebene ab, den er nicht liest (ein vertippter oder in einer
früheren Version entfernter Block), und nennt den Schlüssel. `skirnir-agent check-config` zeigt das vor einem Neustart; ein
Selbst-Update endet dann als fehlgeschlagener Auftrag, und die alte Binary läuft weiter (Agent 0.28.0,
[ADR-0051](adr/0051-agent-rejects-unknown-top-level-configuration-keys.md)).

[agent/config.example.yaml](../agent/config.example.yaml) nennt jeden Schlüssel, den der Agent liest. Ein Schlüssel, den
das Beispiel nicht setzt, steht als auskommentierte Zeile mit seiner Vorgabe und seiner Wirkung da (`# key: value   # ...`),
im Block, zu dem er gehört. Die Tests des Agenten prüfen das (`agent/config_example_test.go`, Teil von `go test ./...` in
der CI, [ADR-0206](adr/0206-the-agents-example-configuration-lists-every-key-checked-by-a-go-test.md)); bewusst lassen
sie keinen Schlüssel aus. Ein Schalter (`true`/`false`) zeigt den Wert, mit dem der Agent ohne den Schlüssel arbeitet,
und sein Kommentar sagt, was der andere Wert bewirkt; auch das prüft `agent/config_example_defaults_test.go`
([ADR-0212](adr/0212-the-agents-example-configuration-shows-each-switchs-default.md)).
