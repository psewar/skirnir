# Installation des Routers

**Deutsch** · [English](install-router.md) · [README](../README.de.md)

Der Router ist ein Python-Prozess mit einer systemd-Unit. Diese Seite beschreibt eine Neuinstallation unter Debian oder
Ubuntu, das TLS-Zertifikat, die Firewall, Secrets, die optionale Decision Engine und die Kommandozeilenwerkzeuge. Docker,
Podman, Unraid, TrueNAS oder Synology: siehe [Container](#container). GPU-Knoten stehen in
[install-agent.de.md](install-agent.de.md), die Konfiguration in [configuration.de.md](configuration.de.md).

## Voraussetzungen

| Was | Einzelheiten |
|---|---|
| Betriebssystem | Debian 12 oder Ubuntu (oder vergleichbar; `install.sh` unterstützt Debian und Ubuntu, sonst [Installation von Hand](#installation-von-hand)). Ein Systemcontainer (LXC) genügt; für Docker oder Podman das Router-Image ([Container](#container)). Unter Windows läuft der Router mit dem Standard-Event-Loop (Entwicklung). Debian 13 (OpenSSL 3.5) gibt den TLS-Verbindungen zudem einen Post-Quanten-Schlüsselaustausch, Debian 12 (OpenSSL 3.0) einen klassischen ([Post-Quanten-Schlüsselaustausch](#post-quanten-schlüsselaustausch)). |
| Python | 3.11 oder neuer |
| Pakete | `python3`, `python3-venv`, `python3-aiohttp`, `python3-yaml`, `python3-cryptography`, `python3-paho-mqtt`, `python3-uvloop`, `curl`, `jq` (`install.sh` installiert fehlende). `python3-paho-mqtt` braucht es nur für Home Assistant über MQTT (`install.sh --without-mqtt` lässt es weg). Was die Distribution nicht oder zu alt mitbringt (unter Debian 12: `asyncpg` für einen PostgreSQL-Session-Store), kommt nur aus der hash-gesperrten `router/requirements-lock.txt` ins venv (ADR-0074). Ein SQLite-Session-Store (`sqlite:///...`, ADR-0114) nutzt das `sqlite3` von Python und braucht SQLite 3.37 oder neuer (Debian 12 hat 3.40). |
| Ports | **11434** für Clients (Ollama-, OpenAI- und Anthropic-API), **11435** für den Tunnel der Agenten, die Web-UI, `/admin/*` und `/metrics` |
| Name und Zertifikat | Ein DNS-Name, den Clients und Knoten verwenden (`<name>`, z. B. `router.example.net`), und ein TLS-Zertifikat dafür, siehe [TLS-Zertifikat](#tls-zertifikat) |

## Installation mit install.sh

Aus dem Ordner `router/` eines Klons oder Releases ([ADR-0069](adr/0069-router-install-script.md)):

```bash
sudo bash router/install.sh            # installieren oder aktualisieren
sudo bash router/install.sh --check    # nur melden, was fehlt oder falsch ist, nichts ändern
```

Bevor es etwas ändert, prüft das Skript: root, Debian/Ubuntu, Python 3.11 oder neuer, ein vollständiger Quellordner. Dann

1. installiert es fehlende Pakete mit `apt`,
2. ersetzt es die Programmdateien in `/opt/skirnir-router` (`router.py`, das Paket `skirnir_router/`, `ui.html`, `ui.js` und `ui.css`, die
   Beispielkonfigurationen, `decision-tfidf.json`, `render-env.sh` …),
3. legt es das venv `/opt/skirnir-router/venv` an (`--system-site-packages`); `skirnir_router/pydeps.py` nennt die
   Anforderungen aus `requirements-session.txt`, die die Distribution nicht erfüllt, und pip installiert genau diese aus
   `requirements-lock.txt` mit `--require-hashes --no-deps` - feste Versionen, jedes Artefakt gegen seinen SHA-256
   geprüft; eine unerfüllte Anforderung ohne Eintrag in der Sperrdatei bricht die Installation ab (ADR-0074),
4. kopiert es die systemd-Units nach `/etc/systemd/system/` und führt `systemctl daemon-reload` aus,
5. fasst es die Konfiguration nie an: Ohne `/etc/skirnir-router/config.yaml` nennt es den `--init`-Befehl als nächsten Schritt;
   mit einer prüft es sie so, wie der Dienst sie liest (`router.py --check --files` ohne Capabilities, danach `--posture`), und
   sagt, ob der Dienst zu starten oder neu zu starten ist.

Die letzte Zeile ist immer `STATE: installed`, `STATE: checked` oder `STATE: refused` (mit dem Grund darüber).
**Aktualisieren** = das Skript aus dem neuen Release erneut ausführen, danach `systemctl restart skirnir-router`. Optionen:
`--prefix DIR` (Standard `/opt/skirnir-router`), `--config-dir DIR` (Standard `/etc/skirnir-router`); `--without-mqtt` für
einen Router ohne Home Assistant: Die MQTT-Bibliothek (`python3-paho-mqtt`, `paho-mqtt` aus der Sperrdatei) wird nicht
installiert, und das Skript lehnt ab, solange `config.yaml` einen MQTT-Broker nennt (`mqtt.host`); ohne die Option wird sie
wie bisher installiert (ADR-0104). `--root DIR`, `--no-venv` und `--os-release FILE` sind für Paketbau und Tests (`--help`
listet sie).

**Nach einem Upgrade der Distribution** (zum Beispiel von Debian 12 auf 13) `install.sh` erneut ausführen, danach den
Router neu starten. Das Upgrade bringt eine neue Python-Version, und die Pakete im venv gehören zur alten: Bis dahin fehlt
dem Router, was pip dort installiert hatte, etwa `asyncpg` für einen PostgreSQL-Session-Store. Das Skript erkennt ein
solches venv und legt es neu an; `--check` meldet es als `Outdated venv`
([ADR-0214](adr/0214-the-router-install-creates-a-venv-of-another-python-version-again.md)).
Bei einer Installation von Hand `/opt/skirnir-router/venv` löschen und wie dort beschrieben neu anlegen.

## Erste Konfiguration

Am einfachsten ([ADR-0067](adr/0067-guided-first-configuration.md)):

```bash
sudo python3 /opt/skirnir-router/router.py --init /etc/skirnir-router --public-url https://<name>:11435
```

`--init` schreibt `/etc/skirnir-router/config.yaml` aus [router/config.minimal.yaml](../router/config.minimal.yaml):

- fragt das Passwort für Web-UI und Admin-API ohne Echo (auf einem Terminal zweimal, mindestens 12 Zeichen) und speichert nur
  seinen PBKDF2-Hash unter `control_auth.users` (Benutzer `admin` oder `--user <name>`),
- erzeugt ein Client-Token (`--client <name>`, Standard `my-client`), zeigt es **einmal** und speichert nur seinen sha256,
- setzt `client_auth.mode: enforce`, `locked: true`, `api_tls: true` und die Rolle `standard` mit `qwen3:8b`,
- übernimmt die Zertifikatspfade aus `--cert` und `--key` (Standard `/etc/skirnir-router/certs/fullchain.pem` und `privkey.pem`),
- legt die Datei nur für den Eigentümer lesbar an (0600) und verweigert, wenn sie schon existiert; danach laufen dieselben
  Prüfungen wie bei `--check` und `--posture`. Die letzte Zeile ist `INIT: written` oder `INIT: refused`.

Stattdessen von Hand: [router/config.example.yaml](../router/config.example.yaml) (die volle Referenz) oder
`config.minimal.yaml` nach `/etc/skirnir-router/config.yaml` kopieren (Modus 0600) und `public_url`, Zertifikatspfade, Rollen,
Katalog und Clients anpassen. Passwort-Hashes für die UI erzeugt `python3 router.py --hash` (fragt ohne Echo); der Hash eines
Clients ist der sha256 seines Tokens:

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'    # ein neues Token
printf '%s' '<token>' | sha256sum                                # sein token_sha256
```

Was die einzelnen Abschnitte bedeuten: [configuration.de.md](configuration.de.md).

## TLS-Zertifikat

Der Steuer-Port nutzt `router.control_tls` (`cert`, `key`); mit `router.api_tls: true` nutzt der API-Port dasselbe
Zertifikat. `api_tls` steht standardmäßig auf `false`, und ein Steuer-Port ohne `control_tls` spricht Klartext-HTTP; also beides
setzen (`config.minimal.yaml` und `--init` tun es).

Zwei Wege:

- **Ein öffentliches Zertifikat**, z. B. von Let's Encrypt. Ist der Router aus dem Internet nicht erreichbar, die
  DNS-01-Challenge nutzen (ein ACME-Client mit Plugin für den DNS-Anbieter). Agenten, Home Assistant und andere Clients
  vertrauen ihm ohne weitere Schritte.
- **Eine private CA.** Dann braucht jeder Agent `router.ca_file: <pem>` (unter Linux `setup --ca-file`, siehe
  [install-agent.de.md](install-agent.de.md#dem-router-zertifikat-vertrauen)), und jeder Client muss der CA ebenfalls vertrauen
  (Home Assistant, Skripte, Browser).

Der Dienst läuft als root **ohne Capabilities** ([ADR-0044](adr/0044-systemd-hardening-root-kept-for-now.md)): root liest dann
nur Dateien, deren Eigentümerrechte es erlauben, wie jeder andere Benutzer. Den Schlüssel root gehören lassen, Modus 0600 (oder
0640), und die Ordner auf dem Pfad durchlässig halten. Ein Schlüssel, der nur über eine Gruppe oder einen anderen Benutzer
lesbar ist, scheitert beim Start. So prüfen, wie der Dienst liest:

```bash
sudo setpriv --inh-caps=-all --bounding-set=-all /opt/skirnir-router/venv/bin/python \
  /opt/skirnir-router/router.py --check /etc/skirnir-router/config.yaml --files
```

`skirnir-router-cert.path` startet den Router neu, wenn sich die Zertifikatsdatei ändert. Die Unit beobachtet
`/etc/skirnir-router/certs/fullchain.pem`, den Pfad, den `router.py --init` und beide Beispielkonfigurationen nutzen;
liegt `control_tls.cert` anderswo, `PathChanged=` in `/etc/systemd/system/skirnir-router-cert.path` anpassen. Einschalten mit
`systemctl daemon-reload && systemctl enable --now skirnir-router-cert.path`.

Der Router liest Zertifikat und Schlüssel nur. Seine Unit zeigt ihm `/etc/skirnir-router/certs` und `/etc/skirnir-router/tls`
(den Ordner von Installationen, die vor `router.py --init` eingerichtet wurden) nur lesend, ein kompromittierter Router kann
sie also nicht ersetzen ([ADR-0073](adr/0073-close-router-paths-to-host-privileges.md),
[ADR-0082](adr/0082-older-certificate-folder-read-only-for-the-router.md)). Der Rest von `/etc/skirnir-router` bleibt für den
Router beschreibbar: Zertifikat und Schlüssel in einen dieser beiden Ordner legen oder außerhalb der Ordner, die der Router
schreiben darf (`/etc/skirnir-router`, `/var/lib/skirnir-router`, `/var/log/skirnir-router`).
`certs` und `tls` als echte Ordner anlegen, nicht als symbolische Links: systemd schützt das Ziel eines Links, den Link
selbst könnte der Router aber ersetzen.

## Post-Quanten-Schlüsselaustausch

Das TLS des Routers nutzt den Schlüsselaustausch, den sein OpenSSL anbietet. Ab OpenSSL 3.5 bietet er auf Steuer- und
API-Port und auf seinen eigenen Verbindungen (Cloud-Anbieter, Hindsight, Session-Store, MQTT) die hybride Gruppe
X25519MLKEM768 (X25519 kombiniert mit ML-KEM-768) an und bevorzugt sie; eine Gegenstelle ohne sie bekommt eine klassische
Gruppe. Eine aufgezeichnete hybride Sitzung bleibt vertraulich, auch wenn ein Quantencomputer X25519 einmal bricht
([ADR-0207](adr/0207-tls-links-prefer-a-hybrid-post-quantum-key-exchange-with-a-classical-fallback.md)). Dafür ist
nichts einzustellen.

| Laufzeit | OpenSSL | Hybrid als Vorgabe | `hybrid_required` möglich |
|---|---|---|---|
| Router-Image ([Container](#container)) | 3.5 | ja | ja (Python 3.15) |
| Debian 13 (`install.sh`) | 3.5 | ja | nein (Python 3.13) |
| Ubuntu 26.04 LTS | 3.5 | ja | nur mit Python 3.15 oder neuer |
| IIS-Paket | 3.5 für die eigenen Verbindungen des Routers | IIS entscheidet für Clients und Agenten | nein (Reverse-Proxy) |
| Debian 12, Ubuntu 24.04 LTS | 3.0 | nein | nein |

Das Startprotokoll sagt, was die Laufzeit tut, zum Beispiel
`TLS key exchange: hybrid post-quantum X25519MLKEM768 preferred, classical fallback (Python 3.15.2 with OpenSSL 3.5.9 ...)`
oder `TLS key exchange: classical only (...)`. Eine Laufzeit ohne ML-KEM ist außerdem der Posture-Befund
`tls_key_exchange_classical` (mittel), bei jedem Start und in `router.py --posture`.

**Verlangen.** `router.control_tls.key_exchange: hybrid_required` beschränkt beide Ports auf die hybriden Gruppen
X25519MLKEM768, SecP256r1MLKEM768 und SecP384r1MLKEM1024 und damit auf TLS 1.3: Ein Agent, Browser oder Client ohne sie
scheitert am Handshake, bevor er etwas sendet. Das braucht `control_tls`, OpenSSL 3.5 und Python 3.15 (das Router-Image);
auf einer anderen Laufzeit startet der Router nicht (Exit-Code 2) und sagt, was fehlt. Hinter einem Reverse-Proxy lehnt
die Konfiguration es ab, dort entscheidet der Proxy
([ADR-0208](adr/0208-router-and-agent-can-require-the-hybrid-key-exchange-on-their-links.md)). Vor dem Einschalten jeden
Client prüfen: Aktuelle Browser, Go ab 1.24 und curl oder Python mit OpenSSL 3.5 haben die hybride Gruppe, Home Assistant
oder Skripte mit OpenSSL 3.0 nicht. Die Knotenansicht zeigt, was der Tunnel jedes Agenten jetzt bekommt.

```yaml
router:
  control_tls:
    cert: /etc/skirnir-router/certs/fullchain.pem
    key: /etc/skirnir-router/certs/privkey.pem
    key_exchange: hybrid_required   # Vorgabe: hybrid_preferred
```

**Je Knoten.** Ein Agent ab 0.45.0 meldet die Gruppe, die sein Tunnel ausgehandelt hat: `tunnel_key_exchange` in
`/admin/state` und in der Knotenansicht
([ADR-0209](adr/0209-the-key-exchange-of-the-runtime-and-of-each-tunnel-is-reported-as-a-fact.md)). Eine Gruppe ohne
ML-KEM (`X25519`, `CurveP256`, ... von einem Router oder Proxy mit OpenSSL 3.0) ist der Knotenbefund
`tunnel_key_exchange_classical`; `none` heißt, der Tunnel läuft über einfaches `ws://`. Auch ein Agent kann die hybride
Gruppe auf seiner Seite verlangen, siehe [install-agent.de.md](install-agent.de.md#post-quanten-schlüsselaustausch).

**Hinter einem Reverse-Proxy** entscheidet die TLS-Bibliothek des Proxys, und der Posture-Bericht vermerkt
`tls_key_exchange_at_proxy`. nginx oder HAProxy mit OpenSSL 3.5 bieten die hybride Gruppe von sich aus an. IIS nutzt
Schannel von Windows, das sie laut Microsoft unter Windows 11 und Windows Server 2025 mit aktuellen Updates hat, nur für
TLS 1.3 und nicht als Vorgabe eingeschaltet; Microsoft schaltet sie mit
`Enable-TlsEccCurve -Name X25519_MLKEM768 -Position 0` ein.

Zertifikate und die Identitäten der Agenten bleiben klassisch
([ADR-0210](adr/0210-certificates-node-identities-and-pins-stay-classical-for-now.md)): Sie zu fälschen braucht einen
Quantencomputer zum Zeitpunkt des Angriffs, ein aufgezeichneter Schlüsselaustausch lässt sich dagegen später brechen.
Warum und was sich wo ändert: [design/post-quantum-cryptography.md](../design/post-quantum-cryptography.md).

## Dienst starten

```bash
sudo systemctl enable --now skirnir-router
journalctl -u skirnir-router -f
```

Das Startlog listet die Befunde der Posture-Prüfung (Zeilen `posture …`). Danach `https://<name>:11435/` öffnen und anmelden.

| Unit | Zweck |
|---|---|
| `skirnir-router.service` | Der Router. Startet `/opt/skirnir-router/venv/bin/python router.py /etc/skirnir-router/config.yaml` unter eigenem Konto `skirnir-router` ohne Capabilities, `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome=tmpfs`, `PrivateTmp`, `UMask=0077` (ADR-0086); seit Router 0.42.15 auch ohne Geräte, Kernel-Log, Uhr, Hostname, Namespaces und Echtzeit-Scheduling, `/proc` nur mit sich selbst, nur IP-, Unix- und Netlink-Sockets und den Systemaufrufen eines gewöhnlichen Dienstes (ADR-0138; `systemd-analyze security` 1.5 statt 4.9). Schreibt nur seinen Zustandsordner `/var/lib/skirnir-router` (`router.state_dir`) und seinen Log-Ordner `/var/log/skirnir-router`; `/etc/skirnir-router` bleibt root und wird über die Gruppe gelesen. Liest `secrets.env` als Umgebung. `install.sh` und `deploy.py` legen das Konto an und setzen Besitzer und Modi mit `router-layout.sh`. |
| `skirnir-router-cert.path` + `.service` | Optional: Neustart bei erneuertem Zertifikat (siehe oben). |
| `skirnir-router-secrets.service` | Rendert `secrets.env`, bevor der Router startet (`render-env.sh`, aus einem Secret-Store oder einer Datei nur für root); ohne `render-env.conf` tut es nichts. Ein Secret-Store, der nicht bereit ist, hält den Start nicht auf: Der Router startet mit der `secrets.env`, die er hat (ADR-0180). |
| `skirnir-router-secrets.timer` + `-secrets-refresh.service` | Optional: rendert 40 s nach dem Booten und täglich und startet den Router bei geändertem Secret neu. Solange der Secret-Store nicht bereit ist (keine Antwort oder ein 5xx-Status), versucht sie es alle 30 s erneut, höchstens 40-mal je Stunde (ADR-0180). |

## Firewall

- **11435**: nur von den GPU-Knoten (Tunnel der Agenten) und Admin-Rechnern (Web-UI, Prometheus). Die Agenten verbinden sich
  ausgehend dorthin; die Knoten brauchen keine eingehende Regel.
- **11434**: von den Clients (Home Assistant, Node-RED, Arbeitsplätze).
- Ohne Eintrag in der Konfiguration ist `control_listen` `127.0.0.1:11435` ([ADR-0040](adr/0040-authentication-fails-closed-control-port-on-loopback-by-default.md));
  für entfernte Agenten und Browser setzen (`0.0.0.0:11435` in `config.minimal.yaml`).
- **Admin-Teil von 11435**: Die Agenten brauchen den Port, Web-UI, `/admin/*` und `/metrics` müssen ihren Netzen aber
  nicht antworten. Admin-Rechner, Prometheus und die Adresse eines Reverse-Proxys in `router.admin_networks` eintragen
  (CIDR, z. B. `[192.0.2.0/24, 127.0.0.1/32]`). Jede andere Adresse bekommt dann 403 vor der Anmeldung, `/v1/` (Tunnel,
  Agent-Binary, Heartbeat) bleibt erreichbar. `127.0.0.1/32` aufnehmen, wenn `deploy.py` oder ein lokaler Reverse-Proxy
  vom Router-Host aus fragt. Ein einfacher Reverse-Proxy vor den beiden Ports lässt den Router dessen Adresse sehen,
  dann dort segmentieren; mit `router.hosting.mode: proxy` gilt die Liste stattdessen für die weitergereichte
  Client-Adresse (siehe [Hinter einem Reverse-Proxy](#hinter-einem-reverse-proxy)). Leer oder
  fehlend heißt jede Adresse, wie bisher. Ein `control_listen` auf Loopback braucht einen Loopback-Eintrag, sonst wird
  die Konfiguration abgelehnt. In `config.yaml` setzen; die Web-UI kann es nicht ändern ([ADR-0143](adr/0143-the-admin-part-of-the-control-port-answers-only-configured-networks.md), TM-03).

## Secrets

Der Router liest `/etc/skirnir-router/secrets.env` (root, 0640 für seine Gruppe `skirnir-router`) als Umgebung: `MQTT_PASSWORD`, `OPENAI_API_KEY`,
`ANTHROPIC_API_KEY`, die in `EXTRA_SECRET_KEYS` genannten Schlüssel (weitere Cloud-Anbieter, ADR-0080) und für die optionalen
Gedächtnisschichten die Variablen, die deren Konfiguration nennt. Jede davon ist optional: `MQTT_PASSWORD` zählt nur mit
einem `mqtt:`-Abschnitt. Es gibt drei Wege, sie bereitzustellen:

1. **Von Hand**: `secrets.env` selbst schreiben (`KEY=value` je Zeile, root:skirnir-router 0640) und keine
   `render-env.conf` anlegen; `render-env.sh` rendert dann nichts (`STATE: not-configured`).
2. **`render-env.sh` aus einer Datei nur für root** (`SECRET_SOURCE=file`, `SECRET_FILE=...` in `render-env.conf`): Der
   Renderer kopiert die Datei mit denselben Prüfungen wie bei einem Store - nur eingebaute und in `EXTRA_SECRET_KEYS`
   genannte Namen, kein Wert mit Zeilenumbruch, ein doppelt genannter Name wird übersprungen. Die Datei muss root gehören,
   nur für root lesbar sein (0600) und ausserhalb der Pfade des Routers liegen, z. B.
   `/etc/skirnir-router-secrets/secrets.source.env`. Sie wird Zeile für Zeile gelesen, nie per `.` eingelesen.
3. **`render-env.sh` aus einem Secret-Store** mit Universal-Auth-API (`SECRET_SOURCE=store`, der Standard): Die
   Zugangsdaten kommen in `render-env.conf` (`SECRET_STORE_DOMAIN`, `SECRET_STORE_CLIENT_ID`, `SECRET_STORE_CLIENT_SECRET`
   oder `SECRET_STORE_AUTH_FILE`, `PROJECT_ID`, `ENVIRONMENT`).

`render-env.conf` liegt in `/etc/skirnir-router-secrets/` (Ordner 0700 root, Datei 0600; Vorlage
[router/render-env.conf.example](../router/render-env.conf.example)). Der Renderer arbeitet in drei Schritten (ADR-0104):
Er prüft, ob seine Quelle bereit ist, und sagt es (Store: nicht bereit, Anmeldung abgelehnt oder bereit; Datei: fehlt,
abgelehnt oder bereit), holt dann jeden Namen einzeln (vorhanden, fehlt oder Abruf fehlgeschlagen) und schreibt danach jeden
vorhandenen Namen. Die bestehende Datei bleibt, wenn die Quelle nicht bereit ist, wenn ein Abruf fehlschlug (ein
vorübergehender Fehler lässt kein Secret wegfallen) und wenn die Quelle keinen der Namen enthält. Die letzte Zeile ist
`STATE: written`, `unchanged`, `kept`, `not-ready`, `not-configured` oder `refused`
([operations.de.md](operations.de.md#secrets-renderer)). Der tägliche Timer startet den Router neu, wenn sich die Datei
geändert hat. `not-ready` heisst: Der Secret-Store hat nicht oder mit einem 5xx-Status geantwortet, zum Beispiel weil er
nach dem Router-Host startet; nur dieser Zustand endet mit Exit-Code 75, und nur die Unit des Timers versucht es dann
erneut (ADR-0180).

systemd `LoadCredential=` ist eine Alternative für die Werte, die der Router aus einer Datei liest: `mqtt.password_file` oder
das `secrets_file` eines Cloud-Anbieters auf das Credential zeigen lassen (`/run/credentials/skirnir-router.service/<name>`,
eine `KEY=value`-Datei). Die Variablen von Session-Store und Gedächtnis kommen nur aus der Umgebung und brauchen
`secrets.env` (oder ein anderes `EnvironmentFile`). Ein Client für einen weiteren Store (z. B. Vault) ist nicht eingebaut; er
wäre eine weitere Quelle in `render-env.sh`.

`render-env.conf` und `SECRET_STORE_AUTH_FILE` liest root per `.` ein, sie dürfen also nicht in einem Ordner liegen, den der
Router schreiben darf: `render-env.sh` lehnt eine solche Datei (und `SECRET_FILE`) unter `/etc/skirnir-router`,
`/var/lib/skirnir-router` oder `/var/log/skirnir-router` ab, ebenso eine, die nicht root gehört oder für Gruppe oder andere
schreibbar ist, und die Router-Unit sieht `/etc/skirnir-router-secrets` gar nicht. `install.sh` und `deploy.py` verschieben
eine alte `/etc/skirnir-router/render-env.conf` dorthin (ADR-0073).

## Optional: Decision Engine für die Auto-Rolle

Die Auto-Rolle `auto:latest` ([configuration.de.md](configuration.de.md#auto-rolle-die-decision-engine)) nutzt bis zu vier
Engines. Zwei davon brauchen Dateien auf dem Router-Host:

- `tfidf`: `decision-tfidf.json` in `/etc/skirnir-router/` (`install.sh` legt sie nach `/opt/skirnir-router/`; kopieren oder
  `decision_engine.tfidf.model_path` dorthin zeigen lassen).
- `embed`: der Embedding-Container aus [decision-embed/](../decision-embed/) (`compose.yaml`, bindet nur `127.0.0.1:8082`).

`config.example.yaml` liefert `decision_engine.enabled: true` mit der Kette `[embed, local_llm, tfidf, rules]`. Eine fehlende
tfidf-Datei oder ein nicht erreichbarer embed-Container hält den Router nicht auf: Er loggt eine Warnung, und die Kette geht mit
der nächsten Engine weiter. Ohne beides `enabled: false` setzen oder eine kürzere Kette wie `[local_llm, rules]`.
`config.minimal.yaml` enthält keine Decision Engine.

## Befehlsübersicht

| Befehl | Was er tut |
|---|---|
| `router.py [config.yaml]` | Router starten (Standard `/etc/skirnir-router/config.yaml`; Log-Stufe aus `ROUTER_LOG`, Standard `INFO`) |
| `router.py --help` | Befehle auflisten |
| `router.py --init <dir> [--public-url URL] [--user NAME] [--client NAME] [--cert PEM] [--key PEM]` | Erste, sichere Konfiguration schreiben (siehe oben) |
| `router.py --check <config> [--pure] [--files]` | Konfiguration prüfen; unbekannte Schlüssel kommen mit Vorschlag. `--files`: die genannten Dateien sind lesbar. Exit-Code 0 = in Ordnung, 2 = ungültig |
| `router.py --posture <config> [--pure]` | Was die Konfiguration erlaubt, das das Bedrohungsmodell als riskant führt (observe-Modus, entsperrte Policy, geteilte oder Beispiel-Tokens, Clients nur per Adresse, Steuer-Port ohne Login oder TLS oder mit einem Admin-Teil, der jedem Netz antwortet, API-Port ohne TLS, Klartext-Backends, ein Audit-Log, das der Router nicht rotiert (`audit_log_unrotated`, Info, [ADR-0205](adr/0205-the-posture-report-names-an-audit-log-the-router-does-not-rotate.md)) …), je mit Schwere und nächstem Schritt ([ADR-0064](adr/0064-report-the-security-posture-as-facts.md)). Exit-Code 0 auch mit Befunden. Das Startlog meldet zusätzlich TLS-Dateien, die der laufende Router ändern oder ersetzen könnte (`tls_files_changeable`, [ADR-0083](adr/0083-router-reports-tls-files-it-could-change.md)); der Befehl läuft außerhalb der Unit und sieht das nicht. Im Betrieb meldet der Router zusätzlich je Knoten `ollama_parallel_large_context` (Info) aus den Heartbeats seiner Agenten, einmal je Änderung geloggt ([ADR-0162](adr/0162-the-agent-reports-an-allowlist-of-its-ollama-childs-runtime-settings.md)); auch das kann der Befehl ohne Meldungen der Agenten nicht zeigen |
| `router.py --hash` | PBKDF2-Hash für `control_auth.users`; fragt ohne Echo |

`--pure` ignoriert eine danebenliegende `roles.yaml` (Änderungen aus der Web-UI). Die Befehle mit dem Python des venv
(`/opt/skirnir-router/venv/bin/python`) oder dem System-`python3` ausführen; nach `install.sh` haben beide die nötigen Pakete.

## Installation von Hand

Ohne `install.sh` (andere Distribution, oder um jeden Schritt zu sehen):

1. `router/` nach `/opt/skirnir-router/` kopieren (mit dem Paket `skirnir_router/`) und das venv anlegen, das die Unit startet:
   `python3 -m venv --system-site-packages /opt/skirnir-router/venv` und
   `/opt/skirnir-router/venv/bin/pip install -r /opt/skirnir-router/requirements-session.txt`.
2. Konfiguration schreiben ([Erste Konfiguration](#erste-konfiguration)).
3. Prüfen: `python3 /opt/skirnir-router/router.py --check /etc/skirnir-router/config.yaml` und
   `python3 /opt/skirnir-router/router.py --posture /etc/skirnir-router/config.yaml`.
4. systemd-Units aus `router/` nach `/etc/systemd/system/` kopieren: `skirnir-router.service`, optional
   `skirnir-router-cert.path`/`.service` und `skirnir-router-secrets.*`. Die optionalen Units starten Skripte direkt, sie
   müssen ausführbar sein: `chmod 0755 /opt/skirnir-router/render-env.sh /opt/skirnir-router/router-layout.sh`. Danach
   `systemctl daemon-reload`, `systemctl enable --now skirnir-router`.
5. Secrets und, falls gewünscht, die Decision Engine wie oben.
6. Agenten installieren und in der UI freigeben ([install-agent.de.md](install-agent.de.md)).

## Container

Das Router-Image führt dasselbe Programm mit derselben `config.yaml` und denselben Pfaden aus wie `install.sh`
([ADR-0116](adr/0116-an-official-container-image-for-the-router.md),
[ADR-0121](adr/0121-the-router-image-installs-its-own-complete-hash-lock-on-the-official-python-image.md); wie es
funktioniert: [design/router-container.md](../design/router-container.md)). `router/Dockerfile` baut auf dem per Digest
festgelegten `python:3.15-slim-trixie` auf und installiert Python-Pakete nur aus der hash-gesperrten
`router/requirements-container-lock.txt` (nur Wheels, amd64 und arm64). Der Router läuft als uid/gid 10001
(`skirnir-router`) ohne Capabilities; im Image steckt kein Secret. Ein Image in einer Registry gibt es noch nicht: aus
einem Release oder Klon bauen.

```bash
docker build -t skirnir-router router/                  # Podman: podman build --format docker -t skirnir-router router/
```

(`--format docker` behält den Health-Check des Images, den Podmans Standard-Image-Format verwirft; `compose.yaml`
wiederholt ihn.)

| Im Container | Von | Inhalt |
|---|---|---|
| `/etc/skirnir-router` | eigener Ordner `config/`, **nur lesbar** | `config.yaml`, `certs/fullchain.pem`, `certs/privkey.pem` |
| `/var/lib/skirnir-router` | Volume `state` | `router.state_dir`: in der Web-UI geänderte Rollen, Knotenregister, Journale |
| `/var/log/skirnir-router` | Volume `logs` | `client_auth.audit_log` |
| Umgebung | `secrets.env` | die Variablen, die die `*_env`-Schlüssel nennen: `MQTT_PASSWORD`, `OPENAI_API_KEY`, `SKIRNIR_SESSION_DSN` … |
| stdout | `docker compose logs router` | das Log des Routers, mit dem Posture-Bericht beim Start |

**Erster Start.**

1. `router/compose.yaml` in einen eigenen Ordner kopieren (außerhalb des Klons: er wird die Secrets enthalten) und dort
   arbeiten.
2. Erste Konfiguration, von `--init` als root in einem Wegwerf-Container geschrieben, damit `config.yaml` root gehört
   und für die Gruppe des Routers lesbar ist, wie auf einem Host:

   ```bash
   mkdir config
   docker run --rm -it --user 0:0 -v "$PWD/config:/etc/skirnir-router" skirnir-router \
     --init /etc/skirnir-router --public-url https://<name>:11435
   ```

   Es fragt das Passwort der Web-UI, zeigt das Client-Token **einmal** und gibt den Posture-Bericht aus.
3. Zertifikat und Schlüssel für `<name>` nach `config/certs/` legen (`fullchain.pem`, `privkey.pem`) und den Ordner der
   Gruppe 10001 geben, für sie lesbar, nicht schreibbar:
   `sudo chown -R root:10001 config && sudo chmod -R g+rX,g-w,o-rwx config`. Mit rootless Podman ist die Gruppe 10001
   des Containers eine untergeordnete Gruppe des eigenen Benutzers: stattdessen `podman unshare chown -R 0:10001 config`.
4. Secrets: `secrets.env` neben `compose.yaml`, je Zeile ein `KEY=value` für die `*_env`-Schlüssel der Konfiguration;
   die Datei darf leer sein (`touch secrets.env && chmod 600 secrets.env`).
5. `docker compose up -d`, dann `docker compose ps` (Zustand `healthy`) und `docker compose logs router`.

`compose.yaml` startet den Router als uid 10001 auf einem nur lesbaren Root-Dateisystem, ohne Capabilities und ohne
Rechteerweiterung; schreibbar sind nur die beiden Volumes und ein kleines `/tmp`. Beide Ports werden auf allen
Host-Adressen veröffentlicht: per Firewall einschränken wie unter [Firewall](#firewall), oder hinter einem Reverse
Proxy `127.0.0.1:11434:11434` schreiben. Docker leitet veröffentlichte Ports weiter, bevor die üblichen Regeln von ufw
und firewalld sie sehen; in Dockers Kette `DOCKER-USER` einschränken oder auf einer Host-Adresse veröffentlichen
(`192.0.2.10:11435:11435`). Ein Bind-Mount statt eines Volumes für Zustand oder Logs muss uid 10001
gehören (`sudo chown 10001:10001 <ordner>`, Modus 0700). Unraid, TrueNAS und Synology: dieselben Mounts, dieselbe
Umgebung, Benutzer 10001:10001 und die Nur-lesen-Option in deren Container-Einstellungen.

**Befehle** laufen in einem Wegwerf-Container mit den Mounts und dem Konto des Dienstes, z. B.
`docker compose run --rm router --check /etc/skirnir-router/config.yaml --files`, `... --posture
/etc/skirnir-router/config.yaml`, `... --hash`. **Aktualisieren:** das Image des neuen Releases unter demselben Namen
bauen und `docker compose up -d` ausführen; der Zustand bleibt im Volume.

**Was die systemd-Installation erledigt und hier selbst bereitzustellen ist:** Im Image gibt es keinen
Secret-Renderer (`render-env.sh` und sein Timer): `secrets.env` selbst pflegen oder die Secrets des Orchestrators
nutzen, nach einer Änderung `docker compose up -d`. Es gibt keine Zertifikats-Unit (`skirnir-router-cert.path`): auf dem
Host nach `config/certs/` erneuern, dann `docker compose restart router`. `router-layout.sh` läuft nicht: Der nur lesbare
Mount hält den Router davon ab, Konfiguration und Zertifikate zu ändern, deshalb führt der Posture-Bericht sie nicht als
änderbar.

**Optionale Dienste** bleiben aus, solange ihr Profil nicht genannt wird: `docker compose --profile sessions up -d`
fügt PostgreSQL für `router.session_store` hinzu (Passwort in einer eigenen `postgres.env`; der Posture-Bericht behält
`session_store_unverified_tls`, bis PostgreSQL TLS hat), `--profile decision` den Embedding-Entscheidungsdienst (vorher
`docker build -t skirnir-embed decision-embed/`, Endpunkt `http://embed:8082`). Agenten bleiben native Programme auf den
GPU-Knoten und verbinden sich wie bei jedem Router mit `https://<name>:11435`.

Auf einem einzelnen Host braucht der Session-Store kein PostgreSQL: `SKIRNIR_SESSION_DSN=sqlite:///sessions.db` in `secrets.env` legt ihn als nur für den Besitzer lesbare Datei im Volume `state` ab (ADR-0114, das Image hat das `sqlite3` von Python); gesichert wird er wie `sessions.db` in [Betrieb](operations.de.md#was-sichern).

## Hinter einem Reverse-Proxy

Auf einem gemeinsam genutzten Webserver (IIS unter Windows, nginx, ein Kubernetes-Ingress) gehören der öffentliche
Port und das Zertifikat dem Webserver. Mit `router.hosting.mode: proxy` läuft der Router dort als Anwendung auf einem
Loopback-Port ([ADR-0153](adr/0153-the-router-can-run-behind-a-reverse-proxy-on-one-loopback-port.md), Design:
[proxy-hosting](../design/proxy-hosting.md)):

```yaml
router:
  hosting:
    mode: proxy
    listen: 127.0.0.1:18434            # nur Loopback
    # listen_env: HTTP_PLATFORM_PORT   # optional: der Port, den ein Hosting-Modul in dieser Umgebungsvariable übergibt
    control_prefix: /control           # Vorgabe
    # base_path: /skirnir/dev          # optional: der Pfad, unter dem der Proxy den Router veröffentlicht (ADR-0157)
    trusted_proxies: ["127.0.0.1/32", "::1/128"]
    client_address_header: X-Forwarded-For   # Vorgabe
  public_url: https://ai.example.org/control
```

- **Pfade.** Die API bleibt an der Wurzel (`https://ai.example.org/api/...`, `/v1/...`), Clients nutzen also wie bisher
  den Host des Proxys. Web-UI, `/admin/*`, `/metrics` und die Pfade der Agenten liegen unter dem Präfix: die UI unter
  `https://ai.example.org/control/`, Agenten setzen `router.url: https://ai.example.org/control` und brauchen sonst
  keine Änderung. `router.listen`, `router.control_listen` und die TLS-Einstellungen gelten in diesem Modus nicht.
- **Basispfad.** Veröffentlicht der Proxy den Router unter einem Pfad einer bestehenden Site (z. B. als IIS-Anwendung
  `/skirnir/dev`), reicht er diesen Pfad weiter; dann `base_path` auf ihn setzen. Alles liegt darunter:
  `https://www.example.org/skirnir/dev/v1/...` für Clients, `/skirnir/dev/control/` für die UI,
  `router.url: https://www.example.org/skirnir/dev/control` für Agenten, und `public_url` endet nach dem Basispfad mit
  `/control` ([ADR-0157](adr/0157-the-router-can-run-under-a-base-path-behind-a-proxy.md)). Ollama-Clients, die nur
  einen Hostnamen annehmen, brauchen einen eigenen Host.
- **Client-Adresse.** Nur bei einer Anfrage, deren Socket-Gegenstelle in `trusted_proxies` liegt, wird der Header
  gelesen; der Router nimmt darin die Adresse ganz rechts, die kein vertrauenswürdiger Proxy ist. IP-Identitäten,
  `admin_networks`, `agent_enrollment_networks` und der Zähler für Fehlanmeldungen nutzen diese Adresse. Ein Eintrag
  darf den Port des Clients tragen (`203.0.113.9:52786`, `[2001:db8::1]:52786`), wie IIS ihn standardmäßig schreibt
  ([ADR-0155](adr/0155-a-forwarded-client-address-may-carry-a-port.md)). Ein vertrauenswürdiger Proxy ohne Header, oder
  mit einem Eintrag, der keine Adresse ist (ein Hostname, ein Netz, `unknown`), ergibt keine Adresse: Eine solche Anfrage
  passt zu keiner IP-Identität und keiner Netzliste.
- **Was die Konfiguration ablehnt**, in diesem Modus: einen Listener, der nicht wörtlich Loopback ist, `api_tls` oder
  `control_tls`, `control_auth.allow_unauthenticated_loopback`, fehlende `control_auth.users`, leere `trusted_proxies`,
  ein Präfix, das die API nutzt (`/api`, `/v1`, `/rerank`, `/info`), und eine IP-Identität auf Loopback oder einem
  vertrauenswürdigen Proxy.
- **Ein Prozess.** Der Router sperrt `router.lock` in `state_dir` und startet nicht als zweite Instanz auf demselben
  Ordner. Unter Windows beenden Strg+C und Strg+Pause ihn mit seinen Abschlussschritten; ein Stopp ohne Vorwarnung
  verliert höchstens das letzte Speicherintervall von Nutzung und Metriken.
- **Was der Proxy leisten muss** (der Router kann es nicht prüfen): Antworten ungepuffert durchreichen (Streaming),
  Anfragen von mindestens `request_timeout_s` (600 s) erlauben, WebSockets durchreichen (der Agent-Tunnel; IIS braucht
  sein Feature *WebSocket-Protokoll*), die Anfrage zum Router schließen, wenn der Client abbricht, den Header mit der
  Client-Adresse setzen oder anhängen, Bodys bis 64 MiB annehmen und genau einen Router-Prozess ohne
  Leerlauf-Abschaltung und ohne überlappende Neustarts betreiben.
- `router.py --posture` meldet `tls_terminated_by_proxy` mit den vertrauenswürdigen Proxys und `admin_from_any_network`,
  bis `admin_networks` die Admin-Rechner nennt: Der Proxy macht den Admin-Teil für alle erreichbar, die er bedient.

### IIS

Auf IIS läuft der Router als in sich geschlossenes Paket: der Router, ein per SHA-256 festgelegtes eingebettetes
CPython für Windows und seine hash-gesperrten Pakete, ohne Python-Installation auf dem Server
([ADR-0154](adr/0154-the-router-runs-on-iis-as-a-self-contained-package.md)). Bauen lässt es sich auf jedem Rechner mit
Python 3.11+ und pip:

```bash
python router/iis/package.py build --out dist
```

Das schreibt `dist/skirnir-router-iis-<version>-win-amd64/` und ein `.zip` davon, mit `MANIFEST.sha256` (Hash jeder
Datei) und `BUILD-INFO.json` (Router- und Python-Version, die gesperrten Pakete, der Quell-Commit). Die CI baut es
unter Windows und startet den Router aus dem Paket (`test/smoke_iis_package.py`).

**Drei Anbindungen**, alle vom Paket selbst erzeugt:

| Variante | IIS braucht | Der Router |
|---|---|---|
| `ancm` | ASP.NET Core Module V2 (das .NET Hosting Bundle) | von IIS gestartet und neu gestartet, Port in `ASPNETCORE_PORT` |
| `httpplatform` | HttpPlatformHandler | von IIS gestartet und neu gestartet, Port in `HTTP_PLATFORM_PORT` |
| `arr` | URL Rewrite und Application Request Routing | läuft als eigener Dienst auf `router.hosting.listen` |

Alle drei brauchen das IIS-Feature *WebSocket-Protokoll* (Agent-Tunnel).

**Auf dem Server installieren oder aktualisieren:**

1. Ordner außerhalb des Anwendungsordners: die Konfiguration (Ausgangspunkt `iis\config.iis.yaml` im Paket), der
   Datenordner (`router.state_dir`) und ein Log-Ordner; das Konto des Anwendungspools darf die Konfiguration lesen und
   Daten und Logs schreiben.
2. Das Paket in den Anwendungsordner entpacken und prüfen: `python\python.exe iis\package.py verify`.
3. Die Konfiguration prüfen und `web.config` für die Variante erzeugen; der Befehl lehnt eine Konfiguration ab, die nicht
   hinter einem Proxy mit dem Listener läuft, den die Variante braucht:

   ```bash
   python\python.exe router\router.py --check D:\skirnir\config.yaml
   python\python.exe iis\package.py web-config --variant ancm --config D:\skirnir\config.yaml --logs D:\skirnir\logs > web.config
   ```
4. Anwendungspool: *Kein verwalteter Code*, Startmodus *AlwaysRunning*, Leerlauf-Timeout 0, kein periodisches
   Recycling, überlappendes Recycling aus (`disallowOverlappingRotation`); der Router startet nicht als zweite Instanz
   auf demselben Datenordner.
5. Eine Site mit eigenem Hostnamen und Zertifikat (API an der Wurzel des Hosts), oder eine Anwendung unterhalb einer
   bestehenden Site: Dann ist `router.hosting.base_path` der Pfad der Anwendung (z. B. `/skirnir/dev`), und Clients und
   Agenten nutzen URLs mit diesem Pfad. Es gelten Zertifikat und Erneuerung der Site.
6. Für ein Update: Anwendungspool stoppen, Anwendungsordner ersetzen, `verify`, `web.config` neu erzeugen, Pool
   starten. Konfiguration und Daten bleiben, wo sie sind.

Bei `arr` entscheiden die serverweiten Proxy-Einstellungen über Pufferung und Zeitlimits:
`appcmd set config -section:system.webServer/proxy /responseBufferLimit:0 /timeout:00:15:00 /commit:apphost`; ARR setzt
`X-Forwarded-For` selbst (mit dem Port des Clients, außer `includePortInXForwardedFor` ist aus; der Router nimmt
beides an). Der Router braucht dann eine eigene Dienstverwaltung, z. B. eine geplante Aufgabe beim Systemstart, die
`python\python.exe router\router.py <config>` mit Neustart bei Fehlern ausführt.

## Sicherheits-Checkliste

- `client_auth.mode: enforce` und `locked: true` (`--init` schreibt beides).
- Ein Token je Client, kein Beispiel-Token (`--posture` meldet `clients_share_token` und `client_example_token`).
- `control_tls` gesetzt und `api_tls: true`.
- OpenSSL 3.5 oder neuer für einen Post-Quanten-Schlüsselaustausch (Debian 13, das Router-Image); sonst meldet das
  Startprotokoll `tls_key_exchange_classical` ([Post-Quanten-Schlüsselaustausch](#post-quanten-schlüsselaustausch)).
- Zertifikat und Schlüssel in `/etc/skirnir-router/certs`, `/etc/skirnir-router/tls` oder außerhalb der Ordner, die
  der Router schreiben darf; sonst meldet das Startlog `tls_files_changeable`.
- Audit-Log begrenzt: `client_auth.audit_log_max_mib` gesetzt (`--init` schreibt 64) oder ein externes Werkzeug wie
  logrotate; `--posture` meldet `audit_log_unrotated`, solange der Router es nicht rotiert.
- Port 11435 per Firewall auf GPU-Knoten und Admin-Rechner beschränkt.
- Ollama auf jedem Knoten an Loopback gebunden.
- Fingerprint vor der Freigabe eines Knotens mit `skirnir-agent identity` verglichen.
- `router.py --posture` vor jedem Rollout.
- Konfiguration und Schlüssel für das Konto des Routers lesbar (`--check <config> --files` als dieses Konto;
  `router-layout.sh` setzt Gruppe und Modus, `router-layout.sh --check` meldet).
- Kein Passwort auf der Befehlszeile: `router.py --hash` ohne Argument fragt.

## Anhang: LXC-Deploy des Betreuers

Das ist das umgebungsspezifische Deploy des Betreuers, keine Voraussetzung. [deploy/deploy.py](../deploy/deploy.py) kopiert
Code, Konfiguration und Units per SFTP auf einen LXC-Host, von dort per Datei-Push in den Container (Vorlagen
`CT_EXEC`/`CT_PUSH`, Standard LXD), prüft die Konfiguration vor und nach dem Push und startet den Dienst nur bei bestandener
Prüfung neu. Alles Standortspezifische (Host, Container-Nummer, Produktiv-`config.yaml`, Secret-Store-Zugang) liest es aus
einem **Ops-Ordner außerhalb des Repos**, siehe [deploy/ops_env.py](../deploy/ops_env.py). So kann das Repo öffentlich sein,
ohne dass Hashes, IPs oder Hostnamen darin landen. Wer keinen LXC-Host hat, nimmt `install.sh`, kopiert von Hand oder passt
die zwei Vorlagen `CT_EXEC`/`CT_PUSH` in `deploy.env` an. `deploy.py` legt auch signierte Agent-Releases auf den Router
(`--agent`) und verwaltet den Signierschlüssel (`--create-agent-key`, `--new-agent-key`, `--use-next-agent-key`,
`--replace-lost-agent-key`); ohne es dient `deploy/agent_keys.py` ([operations.de.md](operations.de.md#agent-updates-und-rollout)).
