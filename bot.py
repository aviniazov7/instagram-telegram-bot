#!/usr/bin/env python3
"""Standalone Telegram bot: watch Instagram profiles, forward new posts/reels/stories.

You talk to the bot in Telegram:
    /add <instagram profile link or username>  - start watching a profile
    /list                                      - show watched profiles
    /remove <username>                         - stop watching a profile
    /status                                    - last check time, watched profiles
    /help                                      - this help

Every CHECK_INTERVAL_MINUTES the bot checks each watched profile for new
posts, reels and (when logged in to Instagram) stories, and forwards new
items to the chat that added the profile.

Setup:
    1. Create a bot with @BotFather on Telegram, get the token.
    2. Put TELEGRAM_BOT_TOKEN=<token> in bot.env (chmod 600).
    3. Optional, for stories: log in once with
       venv/bin/instaloader --login <your_instagram_username>
       and set IG_SESSION_USER=<your_instagram_username> in bot.env.
       Without a login the bot watches public posts/reels only.
    4. systemctl --user enable --now instagram-telegram-bot
"""
import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import instaloader
from instaloader import Profile
from instaloader.exceptions import (
    ConnectionException,
    LoginRequiredException,
    ProfileNotExistsException,
)
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

BASE = Path(__file__).resolve().parent
STATE_FILE = BASE / "state.json"
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHECK_INTERVAL_MIN = int(os.environ.get("CHECK_INTERVAL_MINUTES", "10"))
IG_SESSION_USER = os.environ.get("IG_SESSION_USER", "").strip()
MAX_SEEN_PER_PROFILE = 100
MAX_NEW_PER_CHECK = 5

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("ig-watch-bot")

PROFILE_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?instagram\.com/([A-Za-z0-9._]+)/?", re.IGNORECASE
)

_state_lock = asyncio.Lock()
_state = {"chats": {}}


def load_state():
    global _state
    if STATE_FILE.exists():
        try:
            _state = json.loads(STATE_FILE.read_text())
        except Exception as exc:  # noqa: BLE001 - keep running with empty state
            log.warning("Could not read state file, starting fresh: %s", exc)
            _state = {"chats": {}}
    _state.setdefault("chats", {})


def save_state():
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(_state, ensure_ascii=False, indent=2))
    tmp.replace(STATE_FILE)


def chat_state(chat_id: int) -> dict:
    chats = _state.setdefault("chats", {})
    entry = chats.setdefault(str(chat_id), {"usernames": [], "seen": {}, "last_check": None})
    entry.setdefault("usernames", [])
    entry.setdefault("seen", {})
    return entry


def extract_username(text: str) -> str | None:
    text = (text or "").strip()
    m = PROFILE_URL_RE.search(text)
    if m:
        return m.group(1).strip(".")
    if re.fullmatch(r"[A-Za-z0-9._]{1,30}", text.lstrip("@")):
        return text.lstrip("@")
    return None


def make_loader() -> instaloader.Instaloader:
    loader = instaloader.Instaloader(
        download_pictures=True,
        download_videos=True,
        download_video_thumbnails=False,
        download_geotags=False,
        download_comments=False,
        save_metadata=False,
        compress_json=False,
        quiet=True,
    )
    if IG_SESSION_USER:
        session_file = Path.home() / ".config" / "instaloader" / f"session-{IG_SESSION_USER}"
        try:
            loader.load_session_from_file(IG_SESSION_USER, str(session_file))
            log.info("Loaded Instagram session for %s (logged in: %s)",
                     IG_SESSION_USER, loader.context.is_logged_in)
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not load Instagram session %s: %s", session_file, exc)
    return loader


def snapshot_profile(loader, username: str):
    """Return (profile, latest shortcodes) for a readable profile."""
    profile = Profile.from_username(loader.context, username)
    seen = []
    for post in profile.get_posts():
        seen.append(post.shortcode)
        if len(seen) >= MAX_NEW_PER_CHECK:
            break
    return profile, seen


def fetch_new_posts(loader, username: str, seen: set[str]):
    """New posts/reels since `seen`. Returns list of (post, kind), oldest first."""
    profile = Profile.from_username(loader.context, username)
    fresh = []
    for post in profile.get_posts():
        if post.shortcode in seen:
            break
        kind = "reel" if post.is_video and post.typename == "GraphVideo" else "post"
        fresh.append((post, kind))
        if len(fresh) >= MAX_NEW_PER_CHECK:
            break
    fresh.reverse()
    return fresh, profile


def fetch_new_stories(loader, profile, seen: set[str]):
    """New story items since `seen`. Only works when logged in."""
    if not loader.context.is_logged_in:
        return []
    fresh = []
    for story in loader.get_stories(userids=[profile.userid]):
        for item in story.get_items():
            key = f"story:{item.mediaid}"
            if key in seen:
                continue
            fresh.append((item, key))
    fresh.sort(key=lambda pair: pair[0].date_utc)
    return fresh


def download_post_media(loader, post) -> list[Path]:
    tmp = Path(tempfile.mkdtemp(prefix="igpost-"))
    loader.download_post(post, target=tmp)
    return sorted(p for p in tmp.iterdir()
                  if p.suffix.lower() in {".jpg", ".jpeg", ".mp4", ".mov"})


def download_story_media(loader, item) -> list[Path]:
    tmp = Path(tempfile.mkdtemp(prefix="igstory-"))
    loader.download_storyitem(item, target=tmp)
    return sorted(p for p in tmp.iterdir()
                  if p.suffix.lower() in {".jpg", ".jpeg", ".mp4", ".mov"})


async def send_media(context: ContextTypes.DEFAULT_TYPE, chat_id: int,
                     files: list[Path], caption: str):
    tmpdir = files[0].parent if files else None
    try:
        for i, path in enumerate(files):
            try:
                if path.suffix.lower() in {".mp4", ".mov"}:
                    with path.open("rb") as fh:
                        await context.bot.send_video(
                            chat_id=chat_id, video=fh,
                            caption=caption if i == 0 else None)
                else:
                    with path.open("rb") as fh:
                        await context.bot.send_photo(
                            chat_id=chat_id, photo=fh,
                            caption=caption if i == 0 else None)
            except Exception as exc:  # noqa: BLE001 - one failed file must not kill the run
                log.warning("Failed sending %s to %s: %s", path, chat_id, exc)
    finally:
        if tmpdir is not None:
            shutil.rmtree(tmpdir, ignore_errors=True)


async def check_chat(context: ContextTypes.DEFAULT_TYPE, chat_id: int, entry: dict):
    loader = make_loader()
    changed = False
    for username in list(entry["usernames"]):
        seen = set(entry["seen"].get(username, []))
        try:
            new_posts, profile = fetch_new_posts(loader, username, seen)
        except ProfileNotExistsException:
            await context.bot.send_message(
                chat_id=chat_id,
                text=f"⚠️ הפרופיל @{username} לא נמצא יותר — הסרתי אותו מהמעקב.")
            entry["usernames"].remove(username)
            entry["seen"].pop(username, None)
            changed = True
            continue
        except (LoginRequiredException, ConnectionException) as exc:
            log.warning("Skipping @%s this round: %s", username, exc)
            continue
        except Exception as exc:  # noqa: BLE001
            log.warning("Check failed for @%s: %s", username, exc)
            continue

        for post, kind in new_posts:
            label = "רילס חדש" if kind == "reel" else "פוסט חדש"
            link = f"https://www.instagram.com/p/{post.shortcode}/"
            caption = f"@{username} — {label}\n{link}"
            try:
                files = download_post_media(loader, post)
                if files:
                    await send_media(context, chat_id, files, caption)
                else:
                    await context.bot.send_message(chat_id=chat_id, text=caption)
            except Exception as exc:  # noqa: BLE001
                log.warning("Failed forwarding post %s: %s", post.shortcode, exc)
                await context.bot.send_message(chat_id=chat_id, text=caption)
            seen.add(post.shortcode)
            changed = True

        try:
            new_stories = fetch_new_stories(loader, profile, seen)
        except Exception as exc:  # noqa: BLE001
            log.warning("Story check failed for @%s: %s", username, exc)
            new_stories = []
        for item, key in new_stories:
            caption = (f"@{username} — סטורי חדש\n"
                       f"https://www.instagram.com/{username}/")
            try:
                files = download_story_media(loader, item)
                if files:
                    await send_media(context, chat_id, files, caption)
                else:
                    await context.bot.send_message(chat_id=chat_id, text=caption)
            except Exception as exc:  # noqa: BLE001
                log.warning("Failed forwarding story %s: %s", key, exc)
            seen.add(key)
            changed = True

        entry["seen"][username] = sorted(seen)[-MAX_SEEN_PER_PROFILE:]
    entry["last_check"] = datetime.now(timezone.utc).isoformat()
    return changed


async def check_all(context: ContextTypes.DEFAULT_TYPE):
    async with _state_lock:
        for chat_id, entry in list(_state["chats"].items()):
            if not entry.get("usernames"):
                continue
            try:
                changed = await check_chat(context, int(chat_id), entry)
                if changed:
                    save_state()
            except Exception as exc:  # noqa: BLE001
                log.warning("Check failed for chat %s: %s", chat_id, exc)
        save_state()


HELP_TEXT = (
    "אני עוקב אחרי פרופילים באינסטגרם ושולח לכאן כל דבר חדש.\n\n"
    "/add <קישור או שם משתמש> — להתחיל לעקוב אחרי פרופיל\n"
    "/list — הפרופילים שאני עוקב אחריהם\n"
    "/remove <שם משתמש> — להפסיק לעקוב\n"
    "/status — מתי בדקתי בפעם האחרונה\n"
    "אפשר גם פשוט לשלוח קישור לפרופיל בהודעה.\n\n"
    "סטוריז דורשים חיבור לחשבון אינסטגרם — בלי חיבור אני עוקב אחרי פוסטים ורילס של פרופילים ציבוריים."
)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "היי! שלח לי קישור לפרופיל באינסטגרם ואתחיל לעקוב אחריו. "
        "כל פוסט, רילס או סטורי חדש יגיע לכאן.\n\n" + HELP_TEXT)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(HELP_TEXT)


async def add_profile(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    username = extract_username(text)
    if not username:
        await update.message.reply_text(
            "לא הצלחתי להבין איזה פרופיל. שלח קישור כמו "
            "https://www.instagram.com/username/ או פשוט את שם המשתמש.")
        return
    chat_id = update.effective_chat.id
    async with _state_lock:
        entry = chat_state(chat_id)
        if username.lower() in [u.lower() for u in entry["usernames"]]:
            await update.message.reply_text(f"אני כבר עוקב אחרי @{username}.")
            return
        loader = make_loader()
        try:
            profile, latest = snapshot_profile(loader, username)
        except ProfileNotExistsException:
            await update.message.reply_text(f"הפרופיל @{username} לא נמצא. בדוק את השם.")
            return
        except LoginRequiredException:
            await update.message.reply_text(
                f"אי אפשר לקרוא את @{username} בלי חיבור לאינסטגרם — "
                "הפרופיל כנראה פרטי. צריך להתחבר עם חשבון שעוקב אחריו.")
            return
        except Exception as exc:  # noqa: BLE001
            log.warning("Add failed for @%s: %s", username, exc)
            await update.message.reply_text(
                "אינסטגרם לא עונה כרגע, נסה שוב בעוד כמה דקות.")
            return
        entry["usernames"].append(username)
        entry["seen"][username] = latest
        save_state()
    stories_note = "" if loader.context.is_logged_in else " (סטוריז לא יישלחו בלי חיבור לאינסטגרם)"
    await update.message.reply_text(
        f"מעולה, אני עוקב אחרי @{username} ({profile.full_name or username})"
        f"{stories_note}. אשלח לכאן כל פוסט, רילס או סטורי חדש.")


async def cmd_add(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = " ".join(context.args) if context.args else ""
    await add_profile(update, context, text)


async def cmd_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    async with _state_lock:
        entry = chat_state(update.effective_chat.id)
        names = entry["usernames"]
    if not names:
        await update.message.reply_text("אני לא עוקב אחרי אף פרופיל כרגע. שלח /add עם קישור.")
        return
    await update.message.reply_text(
        "פרופילים במעקב:\n" + "\n".join(f"• @{u}" for u in names))


async def cmd_remove(update: Update, context: ContextTypes.DEFAULT_TYPE):
    username = extract_username(" ".join(context.args)) if context.args else None
    if not username:
        await update.message.reply_text("שימוש: /remove <שם משתמש>")
        return
    async with _state_lock:
        entry = chat_state(update.effective_chat.id)
        before = len(entry["usernames"])
        entry["usernames"] = [u for u in entry["usernames"]
                              if u.lower() != username.lower()]
        entry["seen"].pop(username, None)
        save_state()
    if len(entry["usernames"]) < before:
        await update.message.reply_text(f"הפסקתי לעקוב אחרי @{username}.")
    else:
        await update.message.reply_text(f"לא עקבתי אחרי @{username}.")


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    async with _state_lock:
        entry = chat_state(update.effective_chat.id)
        names = entry["usernames"]
        last = entry.get("last_check")
    text = f"פרופילים במעקב: {len(names)}"
    if names:
        text += "\n" + "\n".join(f"• @{u}" for u in names)
    text += f"\nבדיקה אחרונה: {last or 'עדיין לא נבדק'}"
    text += f"\nמרווח בדיקה: כל {CHECK_INTERVAL_MIN} דקות"
    await update.message.reply_text(text)


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message and update.message.text and "instagram.com/" in update.message.text:
        await add_profile(update, context, update.message.text)


def main():
    if not TOKEN:
        raise SystemExit("TELEGRAM_BOT_TOKEN is not set (put it in bot.env).")
    load_state()
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("add", cmd_add))
    app.add_handler(CommandHandler("list", cmd_list))
    app.add_handler(CommandHandler("remove", cmd_remove))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.job_queue.run_repeating(check_all, interval=CHECK_INTERVAL_MIN * 60, first=10)
    log.info("Bot started. Checking every %s minutes.", CHECK_INTERVAL_MIN)
    app.run_polling()


if __name__ == "__main__":
    main()
