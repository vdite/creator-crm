<img src="assets/icon.png" alt="" width="96" align="right">

# Creator CRM

**English** · [Deutsch](README.de.md)

A lean, self-hosted CRM for small content creators. It collects contacts. You simply forward an email, and the contact is created along with the context. In the background, an AI (via OpenRouter) looks up the company's website, legal notice (Impressum) and billing address.

Deliberately small: no pipelines, no deals, no multi-user setup. Just contacts, history and company details.

Step-by-step article with screenshots and a YAML generator (in German): [Twenty CRM zu überladen? Meine kostenlose Alternative für Content Creator](https://mizine.de/homeserver/crm-fuer-content-creator/)

The web interface is available in English and German (`LANGUAGE=en` or `de`). AI summaries follow that language, or any other you set with `AI_LANGUAGE`. The company research is built around the *Impressum*, the legal notice that websites in Germany, Austria and Switzerland must publish. It also finds "Imprint" and "Legal Notice" pages and falls back to web search.

- **Contacts & companies**: name, email, phone, position, tags, notes. Companies are matched automatically by email domain (except for Gmail, GMX & co.).
- **Forward an email → contact**: detects forwards from Gmail, Apple Mail, Outlook and Thunderbird (inline or as an attachment), BCC when replying, uploaded `.eml` files and pasted text. The email is added to the contact's history with an AI summary. Hashtags in your forwarding note become tags.
- **Research in the background**: website → find the Impressum → fill in legal company name, billing address, VAT ID, commercial register, managing directors, phone and a short description. Uses web search if no website is known or the Impressum can't be read. If the email signature contains a company address, it serves as a provisional billing address.
- **Your edits win**: fields filled in automatically carry a `KI` (AI) badge. The AI never overwrites anything you changed by hand.
- Search, tag filter, CSV export (Excel-compatible), copy the billing address with one click.
- One SQLite file in a Docker volume, one container, no other services.

![Contact list with tags, companies and tag filter](docs/screenshots/en/contacts.png)

![Contact from an imported email: AI summary in the history, company details and billing address ready to copy](docs/screenshots/en/contact.png)

![Import: forward an email, upload an .eml file or paste text](docs/screenshots/en/import.png)

*The data in the screenshots is made up.*

## Quick start

```bash
cp .env.example .env
# edit .env: LANGUAGE, at least BASIC_AUTH_*, OPENROUTER_API_KEY for AI, IMAP_* + ALLOWED_SENDERS for email
docker compose up -d --build
```

The app then runs at <http://localhost:8090>. The **Status** page shows whether AI and mailbox work, what came in and what the AI cost over the last 30 days.

By default, Compose binds the port to `127.0.0.1` only. For access from your LAN, change the port line to `8090:8000` and be sure to set `BASIC_AUTH_*`. For home servers there are ready-made files for [ZimaOS/CasaOS and Portainer](#installing-on-a-home-server).

## Getting emails into the CRM

### Option 1: forward to a dedicated mailbox (recommended)

1. Create a mailbox just for the CRM, e.g. `crm@yourdomain.com`. Pick an address nobody can guess, because senders can be forged.
2. Enter the credentials as `IMAP_HOST`, `IMAP_USER`, `IMAP_PASSWORD` (port 993/SSL is the default).
3. Put the addresses you forward from into `ALLOWED_SENDERS`, e.g. `me@gmail.com,@mycompany.com`. **If the list is empty, nothing is accepted.**
4. Forward an email. The contact shows up within `IMAP_POLL_SECONDS` (2 minutes by default). **Status → Fetch now** does it immediately.

![Status page: polling a catch-all mailbox, verified senders accepted, a forged email rejected](docs/screenshots/en/status.png)

This also works when replying: put the CRM address in **BCC**, and the recipient becomes a contact with your reply saved in the history.

Processed emails are marked as read. With `IMAP_MOVE_TO=CRM` they are moved to that folder instead. If the folder doesn't exist, the CRM creates it (as `INBOX.CRM` on some servers). If that fails, polling stops before any email is touched.

**Protection for your regular mailbox:** Without `IMAP_RECIPIENT`, the CRM assumes the mailbox exists only for the CRM. If it finds more than 25 unprocessed emails, it stops and changes nothing, because your regular mailbox was probably entered by mistake. The message appears on the **Status** page.

**Can't create a separate mailbox because everything lands in one catch-all mailbox (`*@yourdomain.com`)?** Make up a hard-to-guess address (e.g. `crm-k7@yourdomain.com`) and set:

```
IMAP_USER=<your catch-all mailbox>
IMAP_RECIPIENT=crm-k7@yourdomain.com
IMAP_MOVE_TO=CRM
```

The CRM then only processes emails sent to this address and moves them to the `CRM` folder. It leaves every other email in your mailbox alone: no fetching, no marking as read, no moving. It keeps track of its own progress, so you can safely read those emails in your mail app first. Without `IMAP_RECIPIENT`, the CRM would treat the whole mailbox as its own. The safeguard above catches that for full mailboxes, but always set the variable for a catch-all mailbox anyway.

### Rejecting forged senders

The sender of an email can be forged. On its own, `ALLOWED_SENDERS` only protects you as long as nobody knows your CRM address. But your mail server checks every incoming email (SPF, DKIM, DMARC) and records the result at the very top of the headers:

```
Authentication-Results: mx.yourprovider.com; dkim=pass header.d=yourdomain.com; dmarc=pass header.from=yourdomain.com; spf=pass …
```

If you enter the server from this header, or just its domain, the CRM only accepts emails that this server confirmed as genuine (`dmarc=pass` or a matching DKIM signature):

```
MAIL_AUTH_SERVER=yourprovider.com
```

Only the topmost header is trusted, and only if it comes from this server. Headers a forger writes into the email themselves don't count.

**Finding the value:** The easiest way is to run the CRM without this setting first and forward an email. **Status → Incoming** then shows something like "Verification: dmarc=pass according to mx.yourprovider.com". That is the server, and you can see right away whether your forwards get confirmed. Alternatively, open the source of a received email in your mail app and look for the topmost `Authentication-Results:` line. The server is the part before the first semicolon.

| Provider | Server in the header | Value |
|---|---|---|
| Hostinger | `fr-int-smtpin31.hostinger.io` (number varies) | `hostinger.io` |
| Gmail / Google Workspace | `mx.google.com` | `mx.google.com` |
| Microsoft 365 / Outlook | – (header has no server name) | not usable |

The check applies to the mailbox and the webhook. Files you upload yourself under **Import** are protected by the login and are not checked.

It's also worth enabling DKIM for your domain and raising your DMARC policy from `p=none` to `p=quarantine` (later `p=reject`). Then your mail server already rejects forged emails, not just for the CRM but for every recipient. Before you do, make sure everything that sends email from your domain (mail app, newsletter tool, contact forms, WordPress) is confirmed by DKIM or SPF, or your own emails will end up in spam.

### Option 2: upload or paste

Upload `.eml` files under **Import** (drag them from Apple Mail/Outlook to your desktop). This works with the original email as well as with a forward. Or paste text, e.g. an email including its headers, or a DM with a signature. The AI finds the contact in it.

### Option 3: webhook (no IMAP)

`POST /api/inbound` with `Authorization: Bearer <INBOUND_TOKEN>` and the raw email as the body. The same rules apply (`ALLOWED_SENDERS`, `MAIL_AUTH_SERVER`). In this case, add the CRM address itself to `OWN_ADDRESSES`. Example for Cloudflare Email Routing with an Email Worker:

```js
export default {
  async email(message, env) {
    const res = await fetch("https://crm.yourdomain.com/api/inbound", {
      method: "POST",
      headers: { Authorization: `Bearer ${env.INBOUND_TOKEN}` },
      body: message.raw,
    });
    if (!res.ok) message.setReject("CRM unreachable");
  },
};
```

The app must be reachable from the internet for this (reverse proxy with HTTPS). The webhook path is exempt from Basic Auth and protected only by the token.

## AI (OpenRouter)

Create an API key at <https://openrouter.ai/settings/keys>, ideally with a spending limit, and enter it as `OPENROUTER_API_KEY`. The default model is `anthropic/claude-haiku-5.5` (`OPENROUTER_MODEL`). It's cheap and more than good enough for extraction. Any other model from <https://openrouter.ai/models> works too. The AI writes summaries, tags and descriptions in the interface language, or in the language set with `AI_LANGUAGE`.

What the AI is used for:

| Step | Input | Result |
|---|---|---|
| Email analysis | forwarded email (max. 15,000 characters) | name, position, phone, company, website, company address from the signature, summary, tags |
| Impressum | text of the Impressum and the home page | legal company name, address, VAT ID, register, managing directors … |
| Web search (optional) | company name/domain | website, Impressum details + sources |

**Against made-up data:** email address, phone, website, postal code and VAT ID are only accepted if they appear verbatim in the source text. The contact itself is determined mainly by rule-based parsing of the email headers. The AI fills in the rest.

**Cost:** With Haiku, analysing an email or an Impressum costs a fraction of a cent. According to OpenRouter, web search adds about 0.5–1 cent per search. It only runs if no website is known or the Impressum couldn't be read. Turn it off with `AI_WEB_SEARCH=false`. The actual costs are shown on the **Status** page.

**Privacy:** Email content and contact details are sent to OpenRouter and the respective model provider. `AI_DATA_COLLECTION=deny` (the default) restricts OpenRouter to providers that neither store inputs nor use them for training. Whether you also need a data processing agreement for your contacts is up to you to assess. Without `OPENROUTER_API_KEY`, everything runs without AI: contacts, forwarding, history, website and Impressum link work, the summary and billing address don't.

## How the research works

1. New company (from email domain, company name or website) → research is scheduled.
2. Load the home page, look for the Impressum link (Impressum > Imprint > Legal Notice …, otherwise common paths like `/impressum`).
3. The AI reads the Impressum and home page and fills empty fields or replaces earlier AI values.
4. No Impressum found or no website known → web search (if enabled).
5. On temporary errors (OpenRouter overloaded or similar), up to three attempts with a pause in between. **Research again** starts over at any time.

Requests only go to public addresses (standard ports, every redirect is checked). So a crafted email can't make the server probe devices on your internal network.

## All settings

Locally in `.env` (template: `.env.example`), on a server as stack environment variables in Portainer.

| Variable | Default | Purpose |
|---|---|---|
| `LANGUAGE` | `en` (existing installations: `de`) | language of the web interface and messages: `en` or `de` |
| `BASE_URL` | – | URL you open the app at (origin check behind proxies) |
| `BASIC_AUTH_USER`, `BASIC_AUTH_PASSWORD` | – | login for the web interface, always set it on a LAN |
| `TZ` | `Europe/Berlin` | time zone for display |
| `OPENROUTER_API_KEY` | – | turns AI on/off |
| `OPENROUTER_MODEL` | `anthropic/claude-haiku-5.5` | model for all AI steps |
| `AI_WEB_SEARCH` | `true` | web search when no website/Impressum is found |
| `AI_DATA_COLLECTION` | `deny` | only providers that don't store inputs or train on them |
| `AI_LANGUAGE` | same as `LANGUAGE` | language for summaries, e.g. `English` or `Deutsch` |
| `IMAP_HOST`, `IMAP_PORT`, `IMAP_SECURITY` | –, `993`, `ssl` | mail server (`ssl`, `starttls` or `none`) |
| `IMAP_USER`, `IMAP_PASSWORD` | – | mailbox login |
| `IMAP_FOLDER` | `INBOX` | folder that is polled |
| `IMAP_MOVE_TO` | – | move processed emails to this folder (e.g. `CRM`) |
| `IMAP_POLL_SECONDS` | `120` | polling interval (min. 30) |
| `IMAP_RECIPIENT` | – | catch-all mailbox: only process emails sent to this address |
| `ALLOWED_SENDERS` | – | who may send emails to the CRM, e.g. `@mycompany.com,me@gmx.de`; empty = nobody |
| `OWN_ADDRESSES` | – | more of your own addresses that never become contacts |
| `MAIL_AUTH_SERVER` | – | sender verification: server from the `Authentication-Results` header (see above) |
| `INBOUND_TOKEN` | – | turns the `/api/inbound` webhook on/off |

Only in the Portainer stack: `APP_PORT` (`8090`), `DATA_DIR` (`/DATA/AppData/creator-crm`) and `CREATOR_CRM_IMAGE` (`ghcr.io/vdite/creator-crm:latest`).

## Installing on a home server

Every push to `main` builds a ready-made image for amd64 and arm64: `ghcr.io/vdite/creator-crm:latest`.

### ZimaOS / CasaOS

1. Download [`zimaos.docker-compose.yml`](zimaos.docker-compose.yml) and change `BASIC_AUTH_PASSWORD` (no `$` character). Optionally fill in `LANGUAGE` (`en`/`de`), `OPENROUTER_API_KEY`, the `IMAP_*` settings and `ALLOWED_SENDERS`, or do that later in the app settings of ZimaOS.
2. App Store → *Custom App* → **Import** → select the file → install.
3. Open `http://<zimaos>:8090`, user `admin`.

The file takes the quirks of the ZimaOS import into account: fixed values instead of `${VARIABLES}` and one shared network for all services. Data is stored in `/DATA/AppData/creator-crm`.

### Portainer

1. *Stacks* → *Add stack* → name `creator-crm` → paste the contents of [`portainer-stack.yml`](portainer-stack.yml) into the web editor.
2. Below it, under *Environment variables* → *Advanced mode*, paste the contents of [`portainer.env.example`](portainer.env.example) and adjust it (`NAME=value` lines, no indentation). At least change `BASIC_AUTH_PASSWORD`. The filled-in version contains your passwords, so keep it out of Git.
3. *Deploy the stack*. The app then runs at `http://<server-ip>:8090`.

**Updating:** *Update the stack* with **Re-pull image**. If a new setting was added, also replace the YAML with the current `portainer-stack.yml`. Otherwise the variable won't reach the container, even if it's entered below. The running version is shown in the top right of the **Status** page.

The data lives in `/DATA/AppData/creator-crm/crm.db` (`DATA_DIR`). To back up, just copy this file, ideally with the container stopped.

**Building the image yourself** (without the GitHub registry): the image must match the server's architecture (Mac = arm64, most NAS/mini PCs = amd64):

```bash
docker buildx build --platform linux/amd64 --target runtime -t creator-crm:local --load .
docker save creator-crm:local -o dist/creator-crm-amd64.tar
```

Upload it in Portainer under *Images* → **Import** (not "Build a new image", which expects source code with a Dockerfile), set `CREATOR_CRM_IMAGE=creator-crm:local` in the stack, and leave **Re-pull image** off when updating.

## Tests

```bash
docker build --target test -t creator-crm-test .
docker run --rm creator-crm-test
```

Without Docker: `pip install -r requirements.txt`, then `DATA_DIR=/tmp/crm-test python -m unittest discover -s tests`. On GitHub, the tests run on every push.

## License

[MIT](LICENSE)
