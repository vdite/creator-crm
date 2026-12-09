<img src="assets/icon.png" alt="" width="96" align="right">

# Creator CRM

[English](README.md) · **Deutsch**

Schlankes, selbst gehostetes CRM für kleine Content Creator. Es sammelt Kontakte. Du leitest Mails einfach weiter, und Kontakt samt Kontext werden übernommen. Website, Impressum und Rechnungsadresse der Firma sucht eine KI (über OpenRouter) im Hintergrund.

Bewusst klein: keine Pipelines, keine Deals, kein Mehrbenutzer-Betrieb – nur Kontakte, Verlauf und Firmendaten.

Ausführlicher Beitrag mit Schritt-für-Schritt-Screenshots und YAML-Generator: [Twenty CRM zu überladen? Meine kostenlose Alternative für Content Creator](https://mizine.de/homeserver/crm-fuer-content-creator/)

Die Oberfläche gibt es auf Deutsch und Englisch (`LANGUAGE=de` bzw. `en`). Die KI schreibt ihre Zusammenfassungen in derselben Sprache oder in der, die du mit `AI_LANGUAGE` festlegst.

- **Kontakte & Firmen**: Name, E-Mail, Telefon, Position, Tags, Notizen. Firmen werden automatisch über die Mail-Domain zugeordnet (nicht bei Gmail, GMX & Co.).
- **Mail weiterleiten → Kontakt**: erkennt Weiterleitungen aus Gmail, Apple Mail, Outlook und Thunderbird (inline oder als Anhang), BCC beim Antworten, hochgeladene `.eml`-Dateien und eingefügten Text. Die Mail landet mit KI-Zusammenfassung im Verlauf; Hashtags in deiner Weiterleitungs-Notiz werden zu Tags.
- **Recherche im Hintergrund**: Website → Impressum finden → Firmierung, Rechnungsadresse, USt-IdNr., Handelsregister, Geschäftsführung, Telefon und Kurzbeschreibung eintragen. Ohne bekannte Website oder mit unlesbarem Impressum per Websuche. Steht eine Firmenadresse in der Mail-Signatur, dient sie als vorläufige Rechnungsadresse.
- **Deine Eingaben haben Vorrang**: Automatisch ermittelte Felder tragen ein `KI`-Badge. Was du von Hand änderst, überschreibt die KI nie.
- Suche, Tag-Filter, CSV-Export (Excel-tauglich), Rechnungsadresse mit einem Klick kopieren.
- Eine SQLite-Datei im Docker-Volume, ein Container, keine weiteren Dienste.

![Kontaktliste mit Tags, Firmen und Tag-Filter](docs/screenshots/kontakte.png)

![Kontakt aus einer importierten Mail: Daten aus der Signatur, KI-Zusammenfassung im Verlauf, Rechnungsadresse zum Kopieren](docs/screenshots/kontakt.jpg)

![Import: Mail weiterleiten, .eml-Datei hochladen oder Text einfügen](docs/screenshots/import.jpg)

*Die Daten in den Screenshots sind erfunden.*

## Schnellstart

```bash
cp .env.example .env
# .env anpassen: LANGUAGE=de, mindestens BASIC_AUTH_*, für KI OPENROUTER_API_KEY, für Mail IMAP_* + ALLOWED_SENDERS
docker compose up -d --build
```

Danach läuft die App unter <http://localhost:8090>. Unter **Status** siehst du, ob KI und Postfach funktionieren, was eingegangen ist und was die KI in den letzten 30 Tagen gekostet hat.

Der Compose-Standard bindet den Port nur an `127.0.0.1`. Für Zugriff aus dem LAN die Portzeile auf `8090:8000` ändern und unbedingt `BASIC_AUTH_*` setzen. Für den Homeserver gibt es fertige Dateien für [ZimaOS/CasaOS und Portainer](#installation-auf-dem-homeserver).

## Mails ins CRM bringen

### Variante 1: Weiterleiten an ein eigenes Postfach (empfohlen)

1. Ein eigenes Postfach nur fürs CRM anlegen, z. B. `crm@deinedomain.de`. Nimm eine Adresse, die niemand errät, denn Absender lassen sich fälschen.
2. Zugangsdaten als `IMAP_HOST`, `IMAP_USER`, `IMAP_PASSWORD` eintragen (Port 993/SSL ist Standard).
3. In `ALLOWED_SENDERS` deine eigenen Adressen eintragen, von denen du weiterleitest, z. B. `ich@gmail.com,@meinefirma.de`. **Ist die Liste leer, wird nichts angenommen.**
4. Mail weiterleiten. Nach spätestens `IMAP_POLL_SECONDS` (Standard 2 Minuten) ist der Kontakt da. Unter **Status → Jetzt abrufen** geht es sofort.

![Status: Postfach-Abruf aus dem Sammelpostfach, jede Mail mit bestätigtem Absender übernommen](docs/screenshots/status.png)

Das funktioniert auch beim Antworten: Setz die CRM-Adresse in **BCC**, dann wird der Empfänger als Kontakt übernommen und deine Antwort im Verlauf gespeichert.

Verarbeitete Mails werden als gelesen markiert. Mit `IMAP_MOVE_TO=CRM` werden sie stattdessen in diesen Ordner verschoben. Fehlt der Ordner, legt das CRM ihn an (bei manchen Servern als `INBOX.CRM`). Klappt das nicht, bricht der Abruf ab, bevor eine Mail angefasst wird.

**Schutz für dein normales Postfach:** Ohne `IMAP_RECIPIENT` geht das CRM davon aus, dass das Postfach nur fürs CRM da ist. Liegen dort mehr als 25 offene Mails, bricht es ab und verändert nichts – dann ist vermutlich versehentlich dein normales Postfach eingetragen. Die Meldung steht unter **Status**.

**Kein eigenes Postfach möglich, alles landet in einem Sammelpostfach (Catch-all `*@deinedomain.de`)?** Dann eine beliebige, schwer zu erratende Adresse ausdenken (z. B. `crm-k7@deinedomain.de`) und setzen:

```
IMAP_USER=<dein Sammelpostfach>
IMAP_RECIPIENT=crm-k7@deinedomain.de
IMAP_MOVE_TO=CRM
```

Das CRM verarbeitet dann nur Mails an diese Adresse und verschiebt sie in den Ordner `CRM`. Alle anderen Mails in deinem Postfach rührt es nicht an: kein Abholen, kein Gelesen-Markieren, kein Verschieben. Den Fortschritt merkt es sich selbst, du kannst die Mails im Mailprogramm also ruhig vorher lesen. Ohne `IMAP_RECIPIENT` würde das CRM das ganze Postfach als CRM-Postfach behandeln. Die Sicherung oben fängt das bei vollen Postfächern ab – bei einem Sammelpostfach die Variable aber trotzdem immer setzen.

### Gefälschte Absender abweisen

Der Absender einer Mail lässt sich fälschen. `ALLOWED_SENDERS` allein schützt deshalb nur, solange niemand deine CRM-Adresse kennt. Dein Mailserver prüft aber jede eingehende Mail (SPF, DKIM, DMARC) und vermerkt das Ergebnis ganz oben im Kopf:

```
Authentication-Results: mx.deinprovider.de; dkim=pass header.d=deinedomain.de; dmarc=pass header.from=deinedomain.de; spf=pass …
```

Trägst du den Server aus diesem Vermerk ein – oder nur seine Domain –, nimmt das CRM nur noch Mails an, die er als echt bestätigt hat (`dmarc=pass` bzw. passende DKIM-Signatur):

```
MAIL_AUTH_SERVER=deinprovider.de
```

Vertraut wird nur dem obersten Vermerk und nur, wenn er von diesem Server stammt – Vermerke, die ein Fälscher selbst in die Mail schreibt, zählen nicht.

**Den Wert herausfinden:** Am einfachsten das CRM erst ohne die Einstellung laufen lassen und eine Mail weiterleiten. Unter **Status → Eingang** steht dann z. B. „Prüfvermerk: dmarc=pass laut mx.deinprovider.de“ – das ist der Server, und du siehst gleich, ob deine Weiterleitungen bestätigt werden. Alternativ im Mailprogramm den Quelltext einer empfangenen Mail öffnen und die oberste Zeile `Authentication-Results:` suchen; der Server steht vor dem ersten Semikolon.

| Anbieter | Server im Vermerk | Wert |
|---|---|---|
| Hostinger | `fr-int-smtpin31.hostinger.io` (Nummer wechselt) | `hostinger.io` |
| Gmail / Google Workspace | `mx.google.com` | `mx.google.com` |
| Microsoft 365 / Outlook | – (Vermerk ohne Servernamen) | nicht nutzbar |

Die Prüfung gilt für Postfach und Webhook; was du selbst unter **Import** hochlädst, ist durch den Login geschützt und wird nicht geprüft.

Zusätzlich lohnt es sich, für deine Domain DKIM zu aktivieren und die DMARC-Richtlinie von `p=none` auf `p=quarantine` (später `p=reject`) zu stellen. Dann weist schon dein Mailserver gefälschte Mails ab – nicht nur beim CRM, sondern für alle Empfänger. Vorher prüfen, dass alles, was mit deiner Domain Mails verschickt (Mailprogramm, Newsletter-Tool, Kontaktformulare, WordPress), per DKIM oder SPF bestätigt wird – sonst landen deine eigenen Mails im Spam.

### Variante 2: Hochladen oder einfügen

Unter **Import** `.eml`-Dateien hochladen (aus Apple Mail/Outlook auf den Schreibtisch ziehen). Das geht mit der Originalmail wie mit einer Weiterleitung. Alternativ Text einfügen, z. B. eine Mail mit Kopfzeilen oder eine DM samt Signatur. Den Kontakt darin findet die KI.

### Variante 3: Webhook (ohne IMAP)

`POST /api/inbound` mit `Authorization: Bearer <INBOUND_TOKEN>` und der rohen Mail als Body. Es gelten dieselben Regeln (`ALLOWED_SENDERS`, `MAIL_AUTH_SERVER`). Die CRM-Adresse selbst dann in `OWN_ADDRESSES` eintragen. Beispiel für Cloudflare Email Routing mit einem Email Worker:

```js
export default {
  async email(message, env) {
    const res = await fetch("https://crm.deinedomain.de/api/inbound", {
      method: "POST",
      headers: { Authorization: `Bearer ${env.INBOUND_TOKEN}` },
      body: message.raw,
    });
    if (!res.ok) message.setReject("CRM nicht erreichbar");
  },
};
```

Dafür muss die App aus dem Internet erreichbar sein (Reverse Proxy mit HTTPS). Der Webhook-Pfad ist von Basic Auth ausgenommen und nur durch das Token geschützt.

## KI (OpenRouter)

API-Key unter <https://openrouter.ai/settings/keys> anlegen, am besten mit Ausgabenlimit, und als `OPENROUTER_API_KEY` eintragen. Standardmodell ist `anthropic/claude-haiku-5.5` (`OPENROUTER_MODEL`). Es ist günstig und für Extraktion mehr als gut genug. Jedes andere Modell von <https://openrouter.ai/models> funktioniert auch. Zusammenfassungen, Tags und Beschreibungen schreibt die KI in der Sprache der Oberfläche oder in der, die du mit `AI_LANGUAGE` festlegst.

Wofür die KI genutzt wird:

| Schritt | Eingabe | Ergebnis |
|---|---|---|
| Mail-Auswertung | weitergeleitete Mail (max. 15.000 Zeichen) | Name, Position, Telefon, Firma, Website, Firmenadresse aus der Signatur, Zusammenfassung, Tags |
| Impressum | Text von Impressum und Startseite | Firmierung, Adresse, USt-IdNr., Register, Geschäftsführung … |
| Websuche (optional) | Firmenname/Domain | Website, Impressum-Angaben + Quellen |

**Gegen erfundene Angaben:** Mail-Adresse, Telefon, Website, PLZ und USt-IdNr. werden nur übernommen, wenn sie wörtlich im Quelltext stehen. Den Kontakt bestimmt in erster Linie die Regel-Erkennung aus den Mail-Kopfzeilen; die KI ergänzt.

**Kosten:** Mit Haiku liegt eine Mail- oder Impressum-Auswertung im Bereich von Zehntel-Cent. Die Websuche kostet laut OpenRouter zusätzlich etwa 0,5–1 Cent pro Suche und läuft nur, wenn keine Website bekannt ist oder das Impressum nicht lesbar war. Abschalten mit `AI_WEB_SEARCH=false`. Die tatsächlichen Kosten stehen unter **Status**.

**Datenschutz:** Mailinhalte und Kontaktdaten gehen an OpenRouter und den jeweiligen Modellanbieter. `AI_DATA_COLLECTION=deny` (Standard) beschränkt OpenRouter auf Anbieter, die Eingaben weder speichern noch zum Training nutzen. Ob du für deine Kontakte zusätzlich einen AV-Vertrag brauchst, musst du selbst einschätzen. Ohne `OPENROUTER_API_KEY` läuft alles ohne KI: Kontakte, Weiterleitung, Verlauf, Website- und Impressum-Link funktionieren, Zusammenfassung und Rechnungsadresse nicht.

## Wie die Recherche abläuft

1. Neue Firma (über Mail-Domain, Firmenname oder Website) → Recherche wird eingeplant.
2. Startseite laden, Impressum-Link suchen (Impressum > Imprint > Legal Notice …, sonst übliche Pfade wie `/impressum`).
3. KI liest Impressum + Startseite und füllt leere Felder bzw. frühere KI-Werte.
4. Kein Impressum gefunden oder keine Website bekannt → Websuche (falls aktiv).
5. Bei vorübergehenden Fehlern (OpenRouter überlastet o. Ä.) bis zu drei Versuche mit Pause. **Neu recherchieren** startet jederzeit von vorn.

Die Abrufe gehen nur an öffentliche Adressen (Standard-Ports, jede Weiterleitung wird geprüft). Eine präparierte Mail kann den Server also nicht dazu bringen, Geräte im internen Netz abzufragen.

## Alle Einstellungen

Lokal in der `.env` (Vorlage: `.env.example`), auf dem Server als Stack-Variablen in Portainer.

| Variable | Standard | Wofür |
|---|---|---|
| `LANGUAGE` | `en` (bestehende Installationen: `de`) | Sprache der Oberfläche und Meldungen: `de` oder `en` |
| `BASE_URL` | – | Adresse, unter der du die App aufrufst (Origin-Schutz hinter Proxies) |
| `BASIC_AUTH_USER`, `BASIC_AUTH_PASSWORD` | – | Login für die Weboberfläche – im LAN unbedingt setzen |
| `TZ` | `Europe/Berlin` | Zeitzone für die Anzeige |
| `OPENROUTER_API_KEY` | – | KI an/aus |
| `OPENROUTER_MODEL` | `anthropic/claude-haiku-5.5` | Modell für alle KI-Schritte |
| `AI_WEB_SEARCH` | `true` | Websuche, wenn keine Website/kein Impressum gefunden wird |
| `AI_DATA_COLLECTION` | `deny` | nur Anbieter, die Eingaben nicht speichern/zum Training nutzen |
| `AI_LANGUAGE` | wie `LANGUAGE` | Sprache für Zusammenfassungen, z. B. `Deutsch` oder `English` |
| `IMAP_HOST`, `IMAP_PORT`, `IMAP_SECURITY` | –, `993`, `ssl` | Mailserver (`ssl`, `starttls` oder `none`) |
| `IMAP_USER`, `IMAP_PASSWORD` | – | Login des Postfachs |
| `IMAP_FOLDER` | `INBOX` | abgerufener Ordner |
| `IMAP_MOVE_TO` | – | verarbeitete Mails hierhin verschieben (z. B. `CRM`) |
| `IMAP_POLL_SECONDS` | `120` | Abrufintervall (mind. 30) |
| `IMAP_RECIPIENT` | – | Sammelpostfach: nur Mails an diese Adresse verarbeiten |
| `ALLOWED_SENDERS` | – | wer Mails einliefern darf, z. B. `@meinefirma.de,ich@gmx.de` – leer = niemand |
| `OWN_ADDRESSES` | – | weitere eigene Adressen, die nie Kontakt werden |
| `MAIL_AUTH_SERVER` | – | Echtheitsprüfung: Server aus dem Kopf `Authentication-Results` (siehe oben) |
| `INBOUND_TOKEN` | – | Webhook `/api/inbound` an/aus |

Nur im Portainer-Stack: `APP_PORT` (`8090`), `DATA_DIR` (`/DATA/AppData/creator-crm`) und `CREATOR_CRM_IMAGE` (`ghcr.io/vdite/creator-crm:latest`).

## Installation auf dem Homeserver

Bei jedem Push auf `main` baut GitHub ein fertiges Image für amd64 und arm64: `ghcr.io/vdite/creator-crm:latest`.

### ZimaOS / CasaOS

1. [`zimaos.docker-compose.yml`](zimaos.docker-compose.yml) herunterladen und `BASIC_AUTH_PASSWORD` ändern (ohne `$`-Zeichen). Für die deutsche Oberfläche `LANGUAGE: de` setzen. `OPENROUTER_API_KEY`, die `IMAP_*`-Einstellungen und `ALLOWED_SENDERS` gleich mit eintragen oder später in den App-Einstellungen von ZimaOS.
2. App Store → *Custom App* → **Import** → Datei auswählen → installieren.
3. `http://<zimaos>:8090` öffnen, Benutzer `admin`.

Die Datei berücksichtigt die Eigenheiten des ZimaOS-Imports: feste Werte statt `${VARIABLEN}` und ein gemeinsames Netzwerk für alle Dienste. Die Daten liegen in `/DATA/AppData/creator-crm`.

### Portainer

1. *Stacks* → *Add stack* → Name `creator-crm` → Inhalt von [`portainer-stack.yml`](portainer-stack.yml) in den Web editor.
2. Darunter bei *Environment variables* → *Advanced mode* den Inhalt von [`portainer.env.example`](portainer.env.example) einfügen und anpassen (`NAME=Wert`-Zeilen, ohne Einrückung). Mindestens `BASIC_AUTH_PASSWORD` ändern, für die deutsche Oberfläche `LANGUAGE=de`. Die ausgefüllte Fassung enthält deine Passwörter – nicht ins Git.
3. *Deploy the stack*. Die App läuft dann unter `http://<server-ip>:8090`.

**Update:** *Update the stack* mit **Re-pull image**. Ist eine neue Einstellung dazugekommen, auch die YAML durch die aktuelle `portainer-stack.yml` ersetzen – sonst kommt die Variable nicht im Container an, selbst wenn sie unten eingetragen ist. Die laufende Version steht unter **Status** oben rechts.

Die Daten liegen in `/DATA/AppData/creator-crm/crm.db` (`DATA_DIR`). Für ein Backup reicht es, diese Datei zu kopieren, am besten bei gestopptem Container.

**Image selbst bauen** (ohne GitHub-Registry): Das Image muss zur Architektur des Servers passen (Mac = arm64, die meisten NAS/Mini-PCs = amd64):

```bash
docker buildx build --platform linux/amd64 --target runtime -t creator-crm:local --load .
docker save creator-crm:local -o dist/creator-crm-amd64.tar
```

In Portainer unter *Images* → **Import** hochladen (nicht „Build a new image“ – das erwartet Quellcode mit Dockerfile), im Stack `CREATOR_CRM_IMAGE=creator-crm:local` setzen und beim Update **Re-pull image** auslassen.

## Tests

```bash
docker build --target test -t creator-crm-test .
docker run --rm creator-crm-test
```

Ohne Docker: `pip install -r requirements.txt`, dann `DATA_DIR=/tmp/crm-test python -m unittest discover -s tests`. Auf GitHub laufen die Tests bei jedem Push.

## Lizenz

[MIT](LICENSE)
