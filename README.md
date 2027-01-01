# 🧄 GarlicBot

Discord moderation and support bot for the [GarlicSaves](https://garlicsaves.com) community.

- **Support**: PlayStation and GarlicTransfer error codes, Priority, network setup, tickets
- **AI answers** in the language of the question, formatted for Discord
- **Live queue** in one channel, updated every five minutes
- **Moderation** with a mod-log, plus `/addemoji` and private save jobs

Every message is a [Components V2](https://discord.com/developers/docs/components/reference) card that reads well on PC and on a phone.

## Quick start

Python 3.10 or newer.

```bash
python3 -m venv .venv
.venv/bin/pip install aiohttp 'discord.py>=2.7,<3' 'Pillow>=11.3,<13'
export DISCORD_BOT_TOKEN=...
.venv/bin/python -m garlicbot
```

`garlic_discord_mod.py` starts the same bot and is kept for existing service files.
Turn on the **Message Content** and **Server Members** intents in the Discord developer portal.

> [!IMPORTANT]
> Keep tokens and keys in the service environment or in files outside the checkout. Never commit them.

## Commands

| Command | Where | Who | What it does |
|---|---|---|---|
| `/help` | anywhere | everyone | Lists the public commands |
| `/priority` | anywhere | everyone | Priority plans and link |
| `/error` | anywhere | everyone | Meaning of a `CE-`, `NW-`, `0x80…`, `SCE_…` or `GT-…` code, with a list while typing. Private, helpers can send it to the chat |
| `/addemoji` | server | Create Expressions | Adds up to 50 emojis at once |
| `/free-save` | DM | everyone | Private save jobs, off by default |
| `/wiki` | server, DM | everyone | Wiki guides and error messages as pictures |
| `/savedb` | saves channel | everyone | Community saves for a game, off without a GarlicSaves key |
| `/manage`, `/cards`, `/autoresponse` | DM | owner, editors | Edit cards, triggers and access |
| `/queue_message` | DM | owner, editors | Text shown when the free queue is closed |
| `/gt_errors` | DM | owner, editors | Edit GarlicTransfer iOS error messages |
| `/ai_status` | DM | owner, editors | Health of each AI provider |

Members can also mention the bot: `@GarlicBot queue` points to the live queue, `@GarlicBot CE-112069-9` explains a code, and anything else goes to the AI.

## Features

### 📊 Live queue

One message in `#queue-status` shows both queues, how full the free queue is, test save times, workers and rates. The bot creates the channel if it is missing.

- `GARLICBOT_QUEUE_MONITOR=1` turns it on.
- `GARLICBOT_QUEUE_CANARY=1` also times a real encrypt, decrypt and resign job at each refresh. It needs a worker key and a test save.
- The **Refresh** button updates the numbers for everyone, at most once every 20 seconds.

See [`poc/70-queue-monitor.conf`](poc/70-queue-monitor.conf) for a systemd example.

### 🔔 Queue alerts

**Notify me**, inside the queue cards, sends one private message when the closed free queue reopens. While the queue is open it only says so, and no message is sent. Pressing it again turns the alert off, and it ends after 24 hours.

### 🤖 AI answers

Providers are tried in order until one answers: Claude CLI, Gemini, Gemini fallback, Kimi, Ollama. A question gets a second try when they fail at once. If none answers, the card has a **Try again** button and links to the wiki pages that fit.

- Answers use the language of the message.
- A short answer is a normal message. An answer with steps, sections or code is a card, with a line between its sections and the links at its end as buttons. Discord allows 2000 characters in a message and 4000 in a card, so a longer answer becomes several cards (`answers.py`).
- The AI gets the question last and apart from everything else, then what this member and the bot said before, and only a few lines of the other members. It reads more of the channel when the question is about others, like "did anyone else get this?" (`conversation.py`).
- `@GarlicBot answer him`, as a reply to a message, answers that message for its author.
- The [wiki](https://wiki.garlicsaves.com/) is read once an hour. The AI gets the topics that fit the question and links to them.
- Claude and Gemini can read screenshots, also from the message a member replies to.
- **Ask GarlicBot** in the menu of any message (Apps) gives an answer only the member sees.
- A hello or a mention without a question gets "What can I do for you?" and does not start the cooldown.
- Members vote on answers with ✅ and ❌. Staff receive a negative vote count and a link to the original Discord message. The feedback database keeps IDs, timestamps and votes for 90 days with hourly cleanup. It stores no question or answer text. Discord controls retention of staff posts. The bot needs **Add Reactions**.
- For staff reports, explicitly deny **View Channel** to @everyone. Only roles with server-wide Manage Messages or Administrator and the bot itself may have explicit grants. Public or ambiguous destinations are skipped.
- Chat and moderation wait in separate lanes, so moderation never delays a question.
- Claude runs with its tools off. For a screenshot it can only read the folder that holds it.

### 😀 `/addemoji`

Paste emojis or Discord emoji links, separated by spaces, static and animated together:

```
<:name:id> <a:name:id> https://cdn.discordapp.com/emojis/ID.gif?size=48 [name](https://cdn.discordapp.com/emojis/ID.webp)
```

A private preview sorts them in **Static** and **Animated** tabs before anything is added. The member and the bot both need **Create Expressions**. Names already used and full slots are skipped, and if Discord limits the server the rest is given back ready to paste.

### 🔐 `/free-save`

Decrypt, encrypt, resign and reregion in the bot's DMs: one job at a time, five per member every 24 hours. Files are not written to disk, and a refused job does not count.

It stays off until `GARLICBOT_FREE_SAVE=1` and a GarlicSaves key are set. See [`poc/71-free-save.conf`](poc/71-free-save.conf).

### 📖 `/wiki`

Shows the pages of the [wiki](https://wiki.garlicsaves.com) as pictures inside a card, with buttons for the steps, the next screen and when something went wrong. It finds guides by name, problem, pasted error message or error code (also a part of it, from the GarlicSaves lookup), while typing and with the Search button of the menu. Error codes get a picture too, with the advice from the wiki and the GarlicSaves lookup. Every link in a picture also has a button: other guides open in the card, with Go back to where the member was. Error codes get the guide that solves them. The steps come from the wiki itself, so they change with it. The bot draws the pictures itself with Pillow (`pictures.py`), without a browser. When that fails the card has the text instead.

Cards are private. Only administrators and roles with Admin, Mod, Helper, Developer or Tester in the name (`GARLICBOT_HELPER_ROLES`) can show a guide to one member or to the channel (with buttons on their card that others don't have), and only where they can write. Limits: one card every 10 seconds per helper, three per minute in a channel, and no second card for the same member or with the same guide within two minutes. A card for one member can only be used by that member. That card stays as it is: its buttons open a private copy for whoever presses them, which closes again with Go back. They keep working after a restart.

### 💾 `/savedb`

Searches the community saves of [Save DB](https://garlicsaves.com/savedb) by name or title ID, with suggestions while typing. Short names and numbers work: `gta 6`, `rdr2`, `bo3`, `spiderman 2` (`games.py` has the list). Without a match it tries typos, the same series and the other console, and only the member who searched sees those. Five saves per page, the best score first, each with a button to its page on the site. Nothing is downloaded or posted as a file.

It only works in the channel of `GARLICBOT_SAVES_CHANNEL` and its threads. Emojis in the channel name don't matter, so `💾・saves` is `saves`. It uses the key of `/free-save`, but `GARLICBOT_FREE_SAVE` can stay off. Without a key the command doesn't exist.

The first two searches of a member in two minutes are for everyone, up to six in the channel. More, repeated searches and searches without a result are only shown to the member who searched. At most four requests go to GarlicSaves at once, and answers are kept for 10 minutes.

To get a key, run `python -m garlicbot.login` as the user of the bot, sign in on the page that opens and approve the installation. The key is saved in `GARLICBOT_FREE_SAVE_KEY_FILE`.

### 🎫 Tickets

A member without a role who writes in the help channel (`GARLICBOT_HELP_CHANNEL`) gets a ticket thread with a category menu and a **Close ticket** button. A number, a category name or `!close` works too. Inactive tickets are archived after 24 hours (queue questions) or 48 hours.

`GARLICBOT_FORUM_CLEANUP=1` also archives forum posts without activity for `GARLICBOT_FORUM_INACTIVE_DAYS` days.

### 📈 Same problem, many members

When five members have the same problem within 15 minutes, the mod-log gets one card with the problem, the members and links. It is updated while more members report it. Error codes and "is it down" messages count from the chat. Problems in screenshots count when the bot was asked about them. Staff messages don't count.

### 🔁 Repeated messages

The same message four times within a minute, in one or several channels, is reported in the mod-log and the bot stops answering it. `GARLICBOT_SPAM_ACTION=mute` also deletes the copies and mutes the member for 5 minutes. Staff and members with a role are not checked.

### 🚦 Limits

- Mentions: one question every 30 seconds per member, staff excepted. Asking sooner gets one note with a countdown that deletes itself.
- Queue and Priority cards: one of a kind per channel in a minute, then a 👆.
- Error codes: three different ones per member in 30 seconds, then a ⏳. The same code again gets a 👆.

### 🧯 Error codes

PlayStation codes are looked up live with the [GarlicSaves error lookup](https://garlicsaves.com/tools/error-lookup) and cached for an hour. A local `error_codes.json` is only used when the site can't be reached.

`GT-…` codes come from the [GarlicTransfer iOS catalogue](https://github.com/jxz4y/GarlicTransfer-iOS/blob/a13b96d7c8866bf51064f47f617d2b6ecec2100e/App/Resources/DiagnosticCatalog.json), with plain-language text in `data/gt_display_guidance.json`.

## Configuration

Only `DISCORD_BOT_TOKEN` is required.

<details>
<summary><b>AI</b></summary>

| Variable | Default | |
|---|---|---|
| `CLAUDE_BIN` | `claude` | Claude CLI, needs the `--tools` option |
| `GEMINI_API_KEY` | none | Gemini is skipped without it |
| `KIMI_BIN` | `kimi` | Kimi CLI |
| `GARLICBOT_GUIDE_ONLY` | `0` | Set to `1` for guide links instead of AI replies |
| `GARLICBOT_AI_RELAY` | `0` | Set to `1` to use a private AI worker |
| `GARLICBOT_AI_RELAY_TOKEN_FILE` | See below | Path to the shared credential outside the repository |
| `GARLICBOT_AI_DEADLINE` | `150` | Seconds for all providers together |
| `GARLICBOT_AI_COLOR` | `#3B82F6` | Colour of the cards with AI answers, error codes and information |
| `GARLICBOT_FEEDBACK_CHANNEL` | `ai-logs` | Where answers marked ❌ are posted |
| `GARLICBOT_FEEDBACK_FILE` | `~/.garlicbot_feedback.sqlite3` | Message IDs and votes |
| `GARLICBOT_AI_CLAIMS_FILE` | `~/.garlicbot_ai_claims.sqlite3` | Prevents two processes from answering twice |

</details>

<details>
<summary><b>Optional AI worker</b></summary>

Run `python -m garlicbot.relay` on a dedicated worker with Claude CLI configured. The worker listens on loopback port 18974. Use a private SSH tunnel from the bot's loopback port 18973 to the worker's loopback port 18974. Set `GARLICBOT_AI_RELAY=1` on the bot.

Configure the same randomly generated secret in a private file on each host. The bot defaults to `/etc/garlicbot-ai/token` and the worker to `~/.config/garlicbot-ai/token`. Restrict access to the service users. Never commit these files. For optional Kimi fallback, configure a text-only agent with no tools in `~/.config/garlicbot-ai/guide.md`.

Claude receives up to four resized screenshots as image data with tools disabled. Kimi receives only text and a notice that the screenshots could not be inspected. With `GEMINI_API_KEY` set on the bot, Gemini is tried after Claude, directly from the bot and with the screenshots. If the worker is unavailable, the bot can offer guides.

</details>

<details>
<summary><b>Server</b></summary>

| Variable | Default | |
|---|---|---|
| `GARLICBOT_HELP_CHANNEL` | `issues-and-help` | Where tickets start. Without this channel there are no tickets |
| `GARLICBOT_HELPER_ROLES` | `helper,developer,tester` | Who can show a `/wiki` guide to others, besides administrators, `Admin` and `Mod`: roles with this in the name, or role IDs |
| `GARLICBOT_SAVES_CHANNEL` | `saves` | The only channel where `/savedb` works |
| `GARLICBOT_WELCOME_CHANNEL_ID` | GarlicSaves channel | Welcome messages |
| `GARLICBOT_MODDED_OUTFITS_CHANNEL_ID` | GarlicSaves forum | Posts need a screenshot |
| `GARLICBOT_MOD_REQUEST_BOTS` | none | Bot IDs allowed to ask for a mute |
| `GARLICBOT_OUTAGE_MEMBERS`, `GARLICBOT_OUTAGE_MINUTES` | `5`, `15` | Members with the same problem, within this time. `0` members turns it off, `1` is for testing: one member is enough and staff count |
| `GARLICBOT_SPAM_ACTION` | `report` | `report`, `mute` or `off` for repeated messages |
| `GARLICBOT_SPAM_REPEATS`, `GARLICBOT_SPAM_SECONDS` | `4`, `60` | Same message this often, within this time |
| `GARLICBOT_FORUM_CLEANUP` | `0` | Archive inactive forum posts |
| `GARLICBOT_FORUM_CLEANUP_CHANNELS` | `troublesome-saves` | Forum names, separated by commas |
| `GARLICBOT_FORUM_CLEANUP_CHANNEL_IDS` | GarlicSaves forum | Forum IDs, separated by commas |
| `GARLICBOT_FORUM_INACTIVE_DAYS` | `7` | |

</details>

<details>
<summary><b>Live queue and free saves</b></summary>

| Variable | Default | |
|---|---|---|
| `GARLICBOT_FREE_QUEUE_LIMIT` | `500` | Size of the free queue for the bar on the cards, `0` hides it |
| `GARLICBOT_QUEUE_MONITOR` | `0` | Live queue message |
| `GARLICBOT_STATUS_CHANNEL_NAME` | `queue-status` | Its channel |
| `GARLICBOT_QUEUE_MONITOR_STATE` | `~/.garlic_queue_monitor.json` | Its state |
| `GARLICBOT_QUEUE_ALERT_TEST` | `0` | `1` acts as if the queue was closed and then reopened, for testing |
| `GARLICBOT_QUEUE_ALERTS_FILE` | `~/.garlicbot_queue_alerts.sqlite3` | Members waiting for an alert |
| `GARLICBOT_QUEUE_CANARY` | `0` | Timed test saves |
| `GARLICBOT_CANARY_KEY_FILE`, `…_SAVE_FILE`, `…_ENCRYPTED_FILE` | see `queue_monitor.py` | Key and test files |
| `GARLICBOT_FREE_SAVE` | `0` | `/free-save` |
| `GARLICBOT_FREE_SAVE_KEY_FILE` | `~/.garlicbot_free_save.key` | GarlicSaves key |
| `GARLICBOT_FREE_SAVE_INSTALLATION_ID` | none | Stable UUID of this deployment |
| `GARLICBOT_FREE_SAVE_USAGE_FILE` | `~/.garlicbot_free_save.sqlite3` | Daily limits |

</details>

<details>
<summary><b>Owners and saved files</b></summary>

| Variable | Default | |
|---|---|---|
| `GARLICBOT_PRIMARY_OWNER_ID` | first ID of the next line | Owner, the only one who can add editors |
| `GT_DIAGNOSTICS_OWNER_IDS` | none | IDs that can edit iOS diagnostics |
| `GT_DIAGNOSTICS_OVERRIDES` | `~/.config/garlicbot/gt-error-overrides.json` | Edited iOS messages |
| `GARLICBOT_AUTORESPONSE_FILE` | `~/.garlicbot_autoresponse.json` | Edited cards and triggers |
| `GARLICBOT_QUEUE_MESSAGE_FILE` | `~/.garlicbot_queue_message.txt` | Closed queue text |
| `GARLICBOT_TICKET_STATE` | `~/.garlic_ticket_state.json` | Open tickets |
| `GARLICBOT_LOG_FILE` | `~/.garlic_discord_mod.log` | |

Keep these files on a persistent volume and run one bot process per set of files.

</details>

### Editing cards

Open `/cards` or `/manage` in a DM with the bot, pick a card, edit a field, preview it, then save or reset. The same settings are available with `/autoresponse edit`, `list`, `test` and `preview`. Notices about a closed queue are only sent when GarlicSaves reports it as closed.

`/gt_errors` works the same way for iOS codes. Bundled codes can be edited and reset, custom `GT-` codes can also be deleted.

### Private files

`garlicbot-source-context.md` and `error_codes.json` are optional and not in the repository. Put them in `data/` or next to `garlic_discord_mod.py`. The AI reads the first one, so it must not contain credentials, customer data or infrastructure details.

## Project layout

```
garlicbot/
  bot.py                 Discord client, slash commands, message routing
  config.py              settings, links, limits
  ui.py                  card builder
  chat.py  answers.py    AI replies and their formatting
  ai.py  prompts.py      providers and prompts
  knowledge.py  wiki.py  guide and wiki loading and search
  feedback.py            votes on AI answers
  queue_monitor.py       live queue channel
  queue_alerts.py        "Notify me" on the queue cards
  status.py              GarlicSaves statistics
  autoresponse.py        automatic queue answers
  response_editor.py     private card editor
  support.py             fixed answers
  emoji_import.py        /addemoji
  free_save.py           /free-save
  guides.py  pictures.py /wiki cards and their pictures
  fonts/                 Inter and Bricolage Grotesque (SIL Open Font License)
  savedb.py  games.py    /savedb and the short names of games
  login.py               gets the GarlicSaves key
  outage.py              same problem reported by many members
  moderation.py  spam.py  members.py  tickets.py
  playstation_errors.py  gt_diagnostics.py  gt_discord.py
data/                    public guide and error catalogues
poc/                     systemd examples
tests/
```

## Tests

```bash
pip install ruff
ruff check .
python -m unittest discover -s tests -v
```

GitHub Actions runs both on every pull request, with Python 3.10, 3.12 and 3.14. No token or network access is needed.

## License

[GPL-3.0](LICENSE)
