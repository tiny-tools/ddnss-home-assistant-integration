# ddnss.de for Home Assistant

Home Assistant integration for [ddnss.de](https://ddnss.de), the free dynamic DNS (DynDNS) service and DuckDNS
alternative: it keeps your host names pointed at the internet connection of your Home Assistant instance over IPv4
and IPv6 and sets TXT records for Let's Encrypt DNS-01 challenges. It works like the Duck DNS integration of Home
Assistant, plus IPv6 (AAAA record) and status entities, and replaces hand-written `rest_command` or `shell_command`
updates.

The integration is made by the operator of ddnss.de (Tiny Tools Microservices GmbH), not by the Home Assistant
project. It is free and open source (MIT license). Guide on the website:
[ddnss.de/en/docs/home-assistant-integration](https://ddnss.de/en/docs/home-assistant-integration).

[Deutsche Anleitung weiter unten](#deutsch)

## Features

- Setup in the UI: update key, host names (`nas-zuhause.ddnss.de`, several separated by commas, or `all`).
- Updates the A record (IPv4) and the AAAA record (IPv6) every 5 minutes (configurable, at least 5).
- Respects the limits of ddnss.de: at most one request per address family and interval, requests spaced by a few
  seconds, a growing pause after errors and no request at all while ddnss.de blocks the connection.
- Entities: "Update problem" (binary sensor), "Last update" (timestamp), "IPv4/IPv6 update result" (diagnostic).
- Actions `ddnss.update` (update now), `ddnss.set_txt` and `ddnss.clear_txt` (set or delete the TXT record of a
  host, for DNS-01).
- Reauthentication when ddnss.de rejects the update key, reconfiguration of key and host names, diagnostics
  without the key.

## Requirements

- Home Assistant 2026.9 or newer.
- A ddnss.de account. The update key is shown in the ddnss.de Control Center.
- For IPv6: Home Assistant itself needs IPv6 connectivity to the internet (see "How it works").

## Installation

The integration is installed as a custom repository; it is not part of the default catalog.

### Marketplace (Home Assistant 2026.11 and newer)

1. Settings → Marketplace → "Add from link", then enter `tiny-tools/ddnss-home-assistant-integration`. The
   Marketplace asks you to connect a GitHub account for repositories outside its catalog.
2. Install "ddnss.de" and restart Home Assistant.

### HACS (Home Assistant 2026.9 and 2026.10)

1. HACS → three dots → "Custom repositories" → add `https://github.com/tiny-tools/ddnss-home-assistant-integration`
   with the type "Integration".
2. Search for "ddnss.de", install it and restart Home Assistant.

With both you can also
[open the repository in your Home Assistant](https://my.home-assistant.io/redirect/hacs_repository/?owner=tiny-tools&repository=ddnss-home-assistant-integration&category=integration).

### Manual

Copy `custom_components/ddnss` into the `custom_components` folder of your Home Assistant configuration and
restart Home Assistant.

## Configuration

Settings → Devices & services → "Add integration" → "ddnss.de", or
[start the setup directly](https://my.home-assistant.io/redirect/config_flow_start/?domain=ddnss).

| Field | Description |
| --- | --- |
| Update key | The update key of your ddnss.de account. Home Assistant only stores it in its configuration. |
| Host names | Full host names separated by commas, for example `nas-zuhause.ddnss.de`, or `all` for all hosts of the account. |
| Update IPv4 | Sets the A record to the public IPv4 address of the connection (default: on). |
| Update IPv6 | Sets the AAAA record to the IPv6 address Home Assistant uses for outgoing connections (default: on). |
| Update interval | Minutes between two updates, 5 to 1440 (default: 5). |
| Advanced settings → API server | For testing before and after migrations; leave at `ddnss.de`. Two choices: `ddnss.de` (default) or "Use the domain of the host names", which sends hosts in the test domains `ddnss-production.de` and `ddnss-staging.de`, at any depth (`nas.dyn.ddnss-staging.de`), to that domain and all other hosts to ddnss.de. All host names of an entry must then belong to the same domain. No other server can be chosen. Entries from version 0.1.0 with a test domain are switched to the second choice automatically. |

Setup sends one real update and shows an error if the key or a host name is wrong. One update key can be set up
once per API domain. IPv4, IPv6 and the interval can be changed later under "Configure"; key, host names and API
domain under "Reconfigure".

## How it works

- IPv4 goes to `https://ip4.ddnss.de/upd.php`, IPv6 to `https://ip6.ddnss.de/upd.php` (with another API domain
  `https://ip4.<domain>/upd.php` and `https://ip6.<domain>/upd.php`). The integration sends no
  address: ddnss.de takes the sender address of the request, so the A record gets the public IPv4 address of your
  router and the AAAA record the IPv6 address of the Home Assistant host. Unchanged addresses do not change any
  record.
- If IPv6 cannot be reached while IPv4 works, the integration logs this once and keeps updating IPv4. Turn
  "Update IPv6" off if your connection has no IPv6. A TLS certificate error is logged as such and is not a sign
  of missing IPv6.
- ddnss.de answers "updated" as long as at least one of the listed hosts belongs to the account. The integration
  compares the number of updated hosts with the list and reports a host that was not updated (result "Some hosts
  unknown").
- The AAAA record points at the Home Assistant host itself, not at the router. That is what you want for remote
  access to Home Assistant; for other devices in your network use their own host names.
- After an error the next try follows after 1, 5, 15 and then every 30 minutes. If ddnss.de answers with HTTP 503
  (too many requests from your connection) or "disabled" (account suspended), the integration sends nothing for at
  least the update interval. "ucount" (daily update limit of a host reached) only stops the entry itself when it has
  a single host; with several hosts ddnss.de still updates the others, and the result shows "Daily limit reached".

## Entities

| Entity | Meaning |
| --- | --- |
| Update problem | On while the last update failed. |
| Last update | Time of the last successful update. |
| IPv4 update result / IPv6 update result | Result of the last request: updated, connection error, temporarily blocked, update key invalid, unknown host, some hosts unknown, invalid host name, error. Attributes: last attempt, last success, number of updated hosts. Only for the enabled address families. |

## Actions

### `ddnss.update`

Updates now instead of waiting for the next interval. Repeated calls within ten seconds are merged.

```yaml
action: ddnss.update
data:
  config_entry_id: 0123456789abcdef0123456789abcdef
```

### `ddnss.set_txt` and `ddnss.clear_txt`

`ddnss.set_txt` sets the TXT record of a host (`txt`, 1 to 255 printable ASCII characters), `ddnss.clear_txt`
deletes it. ddnss.de keeps one TXT value per host, so setting a value replaces every earlier TXT value of that host
(including SPF or site verification values). It also publishes the value at `_acme-challenge.<host>`, so it can
answer a Let's Encrypt DNS-01 challenge. The request also updates the address of the host over the first enabled
address family.

Give the host name (it must be one of the hosts of the entry), or select an entry that covers exactly one host.
Entries with several hosts or `all` always need a host name, so a single call never changes the TXT records of
every host.

```yaml
action: ddnss.set_txt
data:
  hostname: nas-zuhause.ddnss.de
  txt: "acme-challenge-token"
```

```yaml
action: ddnss.clear_txt
data:
  hostname: nas-zuhause.ddnss.de
```

## Example: notify on a failed update

```yaml
automation:
  - alias: "ddnss.de update failed"
    triggers:
      - trigger: state
        entity_id: binary_sensor.nas_zuhause_ddnss_de_update_problem
        to: "on"
        for: "00:30:00"
    actions:
      - action: notify.notify
        data:
          message: "ddnss.de could not update nas-zuhause.ddnss.de for 30 minutes."
```

## Known limitations

- The integration does not issue certificates. For HTTPS use a reverse proxy or the Let's Encrypt app with
  `ddnss.set_txt` and DNS-01, or the ddnss.de support in acme.sh (`dns_ddnss`).
- ddnss.de counts at most 60 changing updates per host and 24 hours.
- Only the update key is supported, not the update username and password.

## Troubleshooting

- "The update key is invalid": copy the update key again from the ddnss.de Control Center. If it changes later,
  Home Assistant asks for the new one.
- "None of the hosts can be updated with this update key" or "Some hosts unknown": check the spelling and the zone of
  each host name (`ddnss.de`, `dyn-ip24.de`, …), that the host still exists in the account of the key, and that the
  key is allowed for it (an update key can be limited to selected hosts in the Control Center).
- IPv6 result "Connection error": if the log says "could not be reached over IPv6", Home Assistant has no IPv6
  route to the internet. Enable IPv6 in the network settings of Home Assistant or turn "Update IPv6" off. If the
  log says "TLS certificate … not accepted", the problem is the certificate of the server, not your connection.
- Diagnostics (device page → "Download diagnostics") never contain the update key.

## Removal

Settings → Devices & services → ddnss.de → three dots → "Delete". The DNS records at ddnss.de stay as they are.
Then uninstall the integration in the Marketplace or HACS (or delete `custom_components/ddnss`) and restart Home
Assistant.

## Development

```bash
python3.14 -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/python -m pytest
```

The tests mock all requests; nothing is sent to ddnss.de.

## Source and issues

This repository is a mirror of `integrations/home-assistant/` in the ddnss.de monorepo. Issues are welcome here.
Changes are made upstream and arrive here with the next mirror run, so pull requests are not merged directly.

## License

MIT, see [LICENSE](LICENSE).

---

## Deutsch

Die Integration ddnss.de verbindet Home Assistant mit [ddnss.de](https://ddnss.de), dem kostenlosen DynDNS-Dienst
(dynamisches DNS) und einer Alternative zu DuckDNS: Sie hält Ihre Hostnamen über IPv4 und IPv6 auf die Adresse Ihres
Home-Assistant-Anschlusses aktuell und setzt TXT-Records für die DNS-01-Prüfung von Let's Encrypt. Sie funktioniert
wie die Duck-DNS-Integration von Home Assistant, zusätzlich mit IPv6 und Status-Entitäten. Selbst
geschriebene `rest_command`- oder `shell_command`-Updates sind nicht mehr nötig.

Die Integration stammt vom Betreiber von ddnss.de, nicht vom Home-Assistant-Projekt. Sie ist kostenlos und
quelloffen (MIT-Lizenz). Anleitung auf der Website:
[ddnss.de/docs/home-assistant-integration](https://ddnss.de/docs/home-assistant-integration).

### Installation

Die Integration wird als benutzerdefiniertes Repository installiert; sie ist nicht im Standardkatalog enthalten.

- **Marketplace (ab Home Assistant 2026.11):** Einstellungen → Marketplace → "Add from link", dann
  `tiny-tools/ddnss-home-assistant-integration` eintragen, "ddnss.de" installieren und Home Assistant neu starten.
  Für Repositories außerhalb des Katalogs verlangt der Marketplace eine Verbindung mit einem GitHub-Konto.
- **HACS (Home Assistant 2026.9 und 2026.10):** HACS → drei Punkte → "Benutzerdefinierte Repositories" →
  `https://github.com/tiny-tools/ddnss-home-assistant-integration` mit dem Typ "Integration" hinzufügen, "ddnss.de"
  installieren und Home Assistant neu starten.
- **Manuell:** den Ordner `custom_components/ddnss` in den Ordner `custom_components` Ihrer Home-Assistant-
  Konfiguration kopieren und Home Assistant neu starten.

### Einrichtung

Einstellungen → Geräte & Dienste → "Integration hinzufügen" → "ddnss.de" (oder
[Einrichtung direkt starten](https://my.home-assistant.io/redirect/config_flow_start/?domain=ddnss)). Geben Sie
Folgendes ein:

- **Update-Key:** aus dem ddnss.de Control Center.
- **Hostnamen:** vollständig, durch Kommas getrennt, zum Beispiel `nas-zuhause.ddnss.de`, oder `all` für alle
  Hosts des Kontos.
- **IPv4 / IPv6 aktualisieren:** welche Records gesetzt werden (Standard: beide).
- **Update-Intervall:** Minuten zwischen zwei Updates, mindestens 5 (Standard: 5).
- **Erweiterte Einstellungen → API-Domain:** für Tests vor und nach Migrationen; bitte auf `ddnss.de` belassen.
  Wählbar sind nur `ddnss.de` (Standard), `ddnss-production.de` und `ddnss-staging.de`.

Bei der Einrichtung sendet die Integration ein echtes Update und zeigt einen Fehler, wenn der Update-Key nicht
stimmt oder einer der Hostnamen nicht zum Konto gehört.

### Funktionsweise

- IPv4 geht an `https://ip4.ddnss.de/upd.php`, IPv6 an `https://ip6.ddnss.de/upd.php`. ddnss.de übernimmt die
  Absenderadresse der Anfrage: Der A-Record erhält die öffentliche IPv4-Adresse Ihres Routers, der AAAA-Record die
  IPv6-Adresse des Home-Assistant-Hosts.
- Für IPv6 braucht Home Assistant selbst IPv6-Konnektivität. Ist IPv6 nicht erreichbar, IPv4 aber schon,
  protokolliert die Integration das einmal und aktualisiert IPv4 weiter. Ein Fehler beim TLS-Zertifikat wird als
  solcher protokolliert und bedeutet nicht, dass IPv6 fehlt.
- ddnss.de meldet "aktualisiert", sobald mindestens einer der Hosts zum Konto gehört. Die Integration vergleicht
  die Zahl der aktualisierten Hosts mit der Liste und meldet nicht aktualisierte Hosts (Ergebnis "Einige Hosts
  unbekannt").
- Nach Fehlern wartet die Integration 1, 5, 15 und dann jeweils 30 Minuten. Antwortet ddnss.de mit HTTP 503 (zu
  viele Anfragen) oder "disabled" (Konto gesperrt), sendet sie mindestens ein Intervall lang nichts. "ucount"
  (tägliches Update-Limit eines Hosts erreicht) hält nur einen Eintrag mit einem einzigen Host an; bei mehreren Hosts
  aktualisiert ddnss.de die übrigen weiter, das Ergebnis zeigt "Tageslimit erreicht".

### Entitäten und Aktionen

- **Update-Problem** (an, solange das letzte Update fehlgeschlagen ist), **Letztes Update** (Zeitpunkt),
  **IPv4-/IPv6-Update-Ergebnis** (Diagnose).
- `ddnss.update` aktualisiert sofort.
- `ddnss.set_txt` setzt den TXT-Record eines Hosts (1 bis 255 druckbare ASCII-Zeichen), `ddnss.clear_txt` löscht
  ihn, zum Beispiel für eine DNS-01-Challenge von Let's Encrypt. ddnss.de speichert einen TXT-Wert pro Host,
  ersetzt also alle früheren TXT-Werte des Hosts, und veröffentlicht ihn auch unter `_acme-challenge.<host>`.
  Geben Sie den Hostnamen an; ohne Hostnamen wird nur ein Eintrag mit genau einem Host akzeptiert.

### Entfernen

Einstellungen → Geräte & Dienste → ddnss.de → drei Punkte → "Löschen". Die DNS-Records bei ddnss.de bleiben
unverändert. Danach die Integration im Marketplace oder in HACS deinstallieren (oder `custom_components/ddnss`
löschen) und Home Assistant neu starten.
