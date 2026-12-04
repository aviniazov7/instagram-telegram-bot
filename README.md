# Instagram → Telegram watcher bot

A standalone Telegram bot: send it a link to an Instagram profile and it forwards every new post or reel that profile uploads to the chat. It runs on its own in the background, with no connection to Muse.

## Current architecture

Two parts, both free:

1. **Cloudflare Worker — `instawatch`** (code in `worker/worker.js`)
   - Receives messages from the Telegram bot (webhook) and shows a menu with buttons: Add profile, My profiles, Remove profile, Status, Help.
   - The 🕐 Last 5 posts button resends the 5 latest posts and reels of a watched profile (posts and reels only, no stories).
   - Stores the profile list and state in KV (the binding is named `STATE`).
   - Receives reports from GitHub Actions and sends the new posts to Telegram.
   - Worker URL: `https://instawatch.aviniazov7.workers.dev`
   - Worker secrets (never in code!):
     - `TELEGRAM_TOKEN` — the bot token from BotFather.
     - `WORKER_KEY` — any shared secret (a random string) that protects the internal `/watchlist` and `/report` endpoints and is also used as the Telegram webhook secret.

2. **GitHub Actions — Instagram check once an hour** (`.github/workflows/check-instagram.yml`)
   - Runs every hour (`cron: "0 * * * *"`; can also be triggered manually from the Actions tab).
   - Fetches the profile list from the Worker, checks each profile on Instagram (anonymously, with instaloader, downloading nothing), and reports the 12 latest posts of each profile to the Worker.
   - Needs a repository secret: `WORKER_KEY` — the same value as in the Worker.
   - Why not directly from the Worker? Instagram blocks (429) requests from Cloudflare's network, so the check itself runs from GitHub Actions.
   - The checker sends a browser User-Agent header: Cloudflare's edge blocks Python's default urllib User-Agent with error 1010.

### Setup

1. On Telegram: open @BotFather → `/newbot` → give it a name → get the token.
2. On Cloudflare: create a Worker named `instawatch` from the code in `worker/worker.js`, create a KV namespace and bind it as `STATE`, and enable workers.dev.
3. In the Worker, add two secrets:
   - `TELEGRAM_TOKEN` — the token from BotFather.
   - `WORKER_KEY` — any random string you choose.
4. In GitHub (this repo): Settings → Secrets and variables → Actions → New repository secret named `WORKER_KEY`, with the same value as in the Worker.
5. Connect the Telegram webhook to the Worker — open in a browser (replace `<TOKEN>` and `<WORKER_KEY>` with the real values):
   `https://api.telegram.org/bot<TOKEN>/setWebhook?url=https://instawatch.aviniazov7.workers.dev/webhook&secret_token=<WORKER_KEY>`
6. Send `/start` to the bot, add a profile with ➕ Add profile, and the hourly check will start sending new posts.

### Notes

- Posts and reels only. **Stories require an Instagram login**, so they are not watched.
- When you add a profile, the first check quietly snapshots the current state — only new items from that moment on are sent, not the whole history.
- Each check sends at most 5 new items per profile.
- No secrets in the repo: the token lives only as a Worker secret, and the shared key only as a Worker secret and a GitHub repo secret.

## The old bot — local Python (legacy, not in use)

The first version was a Python bot running on a server (code in `bot.py`). It was replaced by the architecture above; the code is kept here for reference only.

- The bot checked each watched profile every `CHECK_INTERVAL_MINUTES` minutes (default 10).
- A new post/reel → sent as media with a link to the post.
- A new story → sent as media. **Stories require an Instagram login** (see below).
- When you add a profile, the bot snapshots the current state — only new items from that moment on are sent, not the whole history.

### Setup (legacy)

1. On Telegram: open @BotFather → `/newbot` → give it a name → get the token.
2. `cp bot.env.example bot.env` and put the token in `TELEGRAM_BOT_TOKEN`. `chmod 600 bot.env`.
3. `python3 -m venv venv && venv/bin/pip install -r requirements.txt`
4. To keep it running: `keep-alive.sh` checks that the bot is running and restarts it if it stopped. To run manually: `./keep-alive.sh`. For permanent supervision, add a recurring check every 5 minutes (cron) that runs `keep-alive.sh` — that way the bot comes back even after a server restart. The systemd file (`instagram-telegram-bot.service`) is another option for a regular Linux host with a user bus available.

### Stories (optional, requires login)

Without a login, the bot only watches posts and reels of public profiles. For stories (and private profiles you follow):

```
venv/bin/instaloader --login <your_instagram_username>
```

Then add to `bot.env`: `IG_SESSION_USER=<your_instagram_username>` and restart the service.

### Bot commands (legacy)

- `/add <link or username>` — start watching (you can also just send a link as a regular message)
- `/list` — watched profiles
- `/remove <username>` — stop watching
- `/status` — when it was last checked
- `/help` — help

### Limitations worth knowing

- Instagram rate-limits frequent anonymous checks — if it blocks, the bot skips that round and tries again in the next one. A logged-in account is more reliable.
- Private profile: only if the logged-in account follows it and was approved.
- The bot sends at most 5 new items per profile per check.
