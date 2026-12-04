// InstaWatch Worker — Telegram bot front-end + report receiver.
// State lives in KV (binding STATE). Secrets (env): TELEGRAM_TOKEN, WORKER_KEY.
// Endpoints:
//   GET  /            — health check
//   POST /webhook     — Telegram updates (checks X-Telegram-Bot-Api-Secret-Token == WORKER_KEY when set)
//   POST /report      — GitHub Action reports latest items (header X-InstaWatch-Key == WORKER_KEY)
//   GET  /watchlist   — GitHub Action fetches watched usernames (same header auth)

const TG = "https://api.telegram.org";

const MENU_KEYBOARD = {
  inline_keyboard: [
    [
      { text: "➕ Add profile", callback_data: "menu:add" },
      { text: "📋 My profiles", callback_data: "menu:list" },
    ],
    [
      { text: "➖ Remove profile", callback_data: "menu:remove" },
      { text: "📊 Status", callback_data: "menu:status" },
    ],
    [{ text: "🕐 Last 5 posts", callback_data: "menu:last5" }],
    [{ text: "❓ Help", callback_data: "menu:help" }],
  ],
};

const MENU_TEXT = "👋 Hi! I watch Instagram profiles for you.\nChoose what to do:";
const HELP_TEXT =
  "How to use me:\n" +
  "• Send me an Instagram profile link (or tap ➕ Add profile) and I'll watch it.\n" +
  "• I check Instagram every hour and forward new posts and reels here.\n" +
  "• /list — your watched profiles\n" +
  "• /remove — stop watching a profile\n" +
  "• /status — bot status\n" +
  "• 🕐 Last 5 posts — resend the latest posts and reels from a profile\n\n" +
  "Note: stories need an Instagram login, so I watch posts and reels only.";

async function tg(token, method, body) {
  const r = await fetch(`${TG}/bot${token}/${method}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return r.json().catch(() => ({}));
}

async function getProfiles(env) {
  const raw = await env.STATE.get("profiles");
  return raw ? JSON.parse(raw) : [];
}

async function saveProfiles(env, list) {
  await env.STATE.put("profiles", JSON.stringify(list));
}

function parseUsername(text) {
  if (!text) return null;
  const m = text.match(/instagram\.com\/([A-Za-z0-9._]+)/);
  if (m) return m[1].replace(/\/$/, "");
  return null;
}

async function statusText(env) {
  const profiles = await getProfiles(env);
  const last = await env.STATE.get("last_check");
  const lines = [
    "📊 Status",
    `Profiles watched: ${profiles.length}`,
    `Last Instagram check: ${last ? new Date(last).toLocaleString("en-GB") : "never yet"}`,
    "Next check: about once an hour",
    `Bot token: ${env.TELEGRAM_TOKEN ? "✅ set" : "❌ missing"}`,
    `Worker key: ${env.WORKER_KEY ? "✅ set" : "❌ missing"}`,
  ];
  return lines.join("\n");
}

async function listText(env) {
  const profiles = await getProfiles(env);
  if (!profiles.length) return "You're not watching any profiles yet.\nTap ➕ Add profile or send me a profile link.";
  return "📋 Watched profiles:\n" + profiles.map((p) => `• @${p.username}`).join("\n");
}

async function addProfile(env, chatId, username) {
  const profiles = await getProfiles(env);
  if (profiles.some((p) => p.username.toLowerCase() === username.toLowerCase())) {
    return `You're already watching @${username}.`;
  }
  profiles.push({ username, added_at: new Date().toISOString() });
  await saveProfiles(env, profiles);
  // No "seen:<username>" key yet: the next report baselines current posts silently.
  return (
    `✅ Now watching @${username}.\n` +
    "I'll forward new posts and reels here. Current posts are the starting point — only new ones will be sent."
  );
}

async function removeProfile(env, username) {
  const profiles = await getProfiles(env);
  const kept = profiles.filter((p) => p.username.toLowerCase() !== username.toLowerCase());
  if (kept.length === profiles.length) return `I wasn't watching @${username}.`;
  await saveProfiles(env, kept);
  await env.STATE.delete("seen:" + username);
  await env.STATE.delete("latest:" + username);
  return `🗑️ Stopped watching @${username}.`;
}

async function handleMessage(env, msg) {
  const chatId = msg.chat.id;
  const token = env.TELEGRAM_TOKEN;
  const text = (msg.text || "").trim();
  if (!token) return; // secrets not set yet; owner can't be messaged anyway

  const ownerRaw = await env.STATE.get("owner");
  if (!ownerRaw) {
    await env.STATE.put("owner", String(chatId));
  } else if (Number(ownerRaw) !== chatId) {
    await tg(token, "sendMessage", { chat_id: chatId, text: "Sorry, this bot is private." });
    return;
  }

  const send = (t, markup) =>
    tg(token, "sendMessage", { chat_id: chatId, text: t, reply_markup: markup });
  const command = text.split(/\s+/)[0].replace(/@\w+$/, "");

  if (command === "/start") {
    await send(MENU_TEXT, MENU_KEYBOARD);
    return;
  }
  if (command === "/help") {
    await send(HELP_TEXT, MENU_KEYBOARD);
    return;
  }
  if (command === "/list") {
    await send(await listText(env), MENU_KEYBOARD);
    return;
  }
  if (command === "/status") {
    await send(await statusText(env), MENU_KEYBOARD);
    return;
  }
  if (command === "/add") {
    const arg = text.split(/\s+/)[1] || "";
    const username = parseUsername(arg) || parseUsername(text);
    if (username) {
      await send(await addProfile(env, chatId, username), MENU_KEYBOARD);
    } else {
      await env.STATE.put("awaiting:" + chatId, "add");
      await send("Send me the Instagram profile link you want to watch.");
    }
    return;
  }
  if (command === "/remove") {
    const arg = text.split(/\s+/)[1] || "";
    const username = parseUsername(arg) || arg;
    if (username) {
      await send(await removeProfile(env, username), MENU_KEYBOARD);
      return;
    }
    const profiles = await getProfiles(env);
    if (!profiles.length) {
      await send("You're not watching any profiles yet.", MENU_KEYBOARD);
      return;
    }
    await send("Which profile should I stop watching?", {
      inline_keyboard: [
        ...profiles.map((p) => [{ text: `🗑️ @${p.username}`, callback_data: `remove:${p.username}` }]),
        [{ text: "⬅️ Back to menu", callback_data: "menu:main" }],
      ],
    });
    return;
  }

  // Plain Instagram link (also works right after tapping ➕ Add profile)
  const username = parseUsername(text);
  if (username) {
    await env.STATE.delete("awaiting:" + chatId);
    await send(await addProfile(env, chatId, username), MENU_KEYBOARD);
    return;
  }
  const awaiting = await env.STATE.get("awaiting:" + chatId);
  if (awaiting === "add") {
    await env.STATE.delete("awaiting:" + chatId);
    await send("That doesn't look like an Instagram profile link. Send a link like:\nhttps://www.instagram.com/nasa/", MENU_KEYBOARD);
    return;
  }
  await send(MENU_TEXT, MENU_KEYBOARD);
}

async function sendPostMessage(env, chatId, username, it, label) {
  // Sends the actual post (photo / video / album) inline in Telegram.
  // Falls back to a link message when Telegram cannot fetch the media.
  const token = env.TELEGRAM_TOKEN;
  const icon = it.type === "video" ? "🎬" : "📸";
  const link = `https://www.instagram.com/p/${it.shortcode}/`;
  const captionText = (it.caption || "").slice(0, 800);
  const caption = `${icon} ${label} from @${username}\n${link}` + (captionText ? `\n\n${captionText}` : "");
  const media = it.media || null;
  const trySend = async (method, body) => {
    const r = await tg(token, method, body);
    return !!(r && r.ok);
  };
  if (media && media.kind === "video" && media.url) {
    if (await trySend("sendVideo", { chat_id: chatId, video: media.url, caption })) return true;
  } else if (media && media.kind === "photo" && media.url) {
    if (await trySend("sendPhoto", { chat_id: chatId, photo: media.url, caption })) return true;
  } else if (media && media.kind === "album" && media.items && media.items.length) {
    const group = media.items.map((m, i) => ({
      type: m.type,
      media: m.media,
      ...(i === 0 ? { caption } : {}),
    }));
    if (await trySend("sendMediaGroup", { chat_id: chatId, media: group })) return true;
  }
  return await trySend("sendMessage", { chat_id: chatId, text: caption });
}

async function last5Items(env, username) {
  const raw = await env.STATE.get("latest:" + username);
  return raw ? JSON.parse(raw) : [];
}

async function handleCallback(env, query) {
  const chatId = query.message.chat.id;
  const messageId = query.message.message_id;
  const token = env.TELEGRAM_TOKEN;
  const data = query.data || "";
  if (!token) return;
  await tg(token, "answerCallbackQuery", { callback_query_id: query.id });

  const edit = (t, markup) =>
    tg(token, "editMessageText", {
      chat_id: chatId,
      message_id: messageId,
      text: t,
      reply_markup: markup,
    });
  const backRow = [[{ text: "⬅️ Back to menu", callback_data: "menu:main" }]];

  if (data === "menu:main") {
    await edit(MENU_TEXT, MENU_KEYBOARD);
    return;
  }
  if (data === "menu:add") {
    await env.STATE.put("awaiting:" + chatId, "add");
    await edit("Send me the Instagram profile link you want to watch.", { inline_keyboard: backRow });
    return;
  }
  if (data === "menu:list") {
    await edit(await listText(env), { inline_keyboard: backRow });
    return;
  }
  if (data === "menu:status") {
    await edit(await statusText(env), { inline_keyboard: backRow });
    return;
  }
  if (data === "menu:help") {
    await edit(HELP_TEXT, { inline_keyboard: backRow });
    return;
  }
  if (data === "menu:remove") {
    const profiles = await getProfiles(env);
    if (!profiles.length) {
      await edit("You're not watching any profiles yet.", { inline_keyboard: backRow });
      return;
    }
    await edit("Which profile should I stop watching?", {
      inline_keyboard: [
        ...profiles.map((p) => [{ text: `🗑️ @${p.username}`, callback_data: `remove:${p.username}` }]),
        [{ text: "⬅️ Back to menu", callback_data: "menu:main" }],
      ],
    });
    return;
  }
  if (data.startsWith("remove:")) {
    const username = data.slice("remove:".length);
    await edit(await removeProfile(env, username), { inline_keyboard: backRow });
    return;
  }
  if (data === "menu:last5") {
    const profiles = await getProfiles(env);
    if (!profiles.length) {
      await edit("You're not watching any profiles yet.", { inline_keyboard: backRow });
      return;
    }
    if (profiles.length === 1) {
      await sendLast5(env, chatId, messageId, profiles[0].username);
      return;
    }
    await edit("Whose last posts do you want to see?", {
      inline_keyboard: [
        ...profiles.map((p) => [{ text: `🕐 @${p.username}`, callback_data: `last5:${p.username}` }]),
        [{ text: "⬅️ Back to menu", callback_data: "menu:main" }],
      ],
    });
    return;
  }
  if (data.startsWith("last5:")) {
    const username = data.slice("last5:".length);
    await sendLast5(env, chatId, messageId, username);
    return;
  }
}

async function sendLast5(env, chatId, messageId, username) {
  const token = env.TELEGRAM_TOKEN;
  const items = await last5Items(env, username);
  if (!items.length) {
    await tg(token, "editMessageText", {
      chat_id: chatId,
      message_id: messageId,
      text: `No posts saved yet for @${username} — they'll appear after the next hourly check.`,
      reply_markup: { inline_keyboard: [[{ text: "⬅️ Back to menu", callback_data: "menu:main" }]] },
    });
    return;
  }
  await tg(token, "editMessageText", {
    chat_id: chatId,
    message_id: messageId,
    text: `🕐 Last ${Math.min(5, items.length)} posts from @${username}:`,
    reply_markup: { inline_keyboard: [[{ text: "⬅️ Back to menu", callback_data: "menu:main" }]] },
  });
  const n = Math.min(5, items.length);
  for (let i = 0; i < n; i++) {
    await sendPostMessage(env, chatId, username, items[i], `Post ${i + 1} of ${n}`);
  }
}

async function handleReport(env, body) {
  const owner = await env.STATE.get("owner");
  const token = env.TELEGRAM_TOKEN;
  let forwarded = 0;
  let baselined = 0;
  for (const p of body.profiles || []) {
    const username = p.username;
    // Store the latest items as received (newest first) for the "Last 5" button.
    const latest = (p.items || []).slice(0, 12);
    if (latest.length) {
      await env.STATE.put("latest:" + username, JSON.stringify(latest));
    }
    const items = (p.items || []).slice().sort((a, b) => a.timestamp - b.timestamp);
    const seenRaw = await env.STATE.get("seen:" + username);
    if (!seenRaw) {
      // First sight: snapshot current posts silently, forward nothing.
      await env.STATE.put(
        "seen:" + username,
        JSON.stringify(items.map((i) => i.shortcode).slice(-30))
      );
      baselined++;
      continue;
    }
    const seen = new Set(JSON.parse(seenRaw));
    const fresh = items.filter((i) => !seen.has(i.shortcode)).slice(0, 5);
    for (const it of fresh) {
      if (owner && token) {
        const label = it.type === "video" ? "New reel" : "New post";
        if (await sendPostMessage(env, Number(owner), username, it, label)) forwarded++;
      }
    }
    const merged = [...new Set([...JSON.parse(seenRaw), ...items.map((i) => i.shortcode)])].slice(-30);
    await env.STATE.put("seen:" + username, JSON.stringify(merged));
  }
  await env.STATE.put("last_check", new Date().toISOString());
  return { ok: true, forwarded, baselined };
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (request.method === "GET" && url.pathname === "/") {
      return new Response("InstaWatch is running.", { status: 200 });
    }

    if (request.method === "GET" && url.pathname === "/watchlist") {
      if (!env.WORKER_KEY || request.headers.get("X-InstaWatch-Key") !== env.WORKER_KEY) {
        return new Response(JSON.stringify({ error: "unauthorized" }), { status: 401 });
      }
      const profiles = await getProfiles(env);
      return new Response(JSON.stringify({ profiles: profiles.map((p) => p.username) }), {
        headers: { "Content-Type": "application/json" },
      });
    }

    if (request.method === "POST" && url.pathname === "/report") {
      if (!env.WORKER_KEY || request.headers.get("X-InstaWatch-Key") !== env.WORKER_KEY) {
        return new Response(JSON.stringify({ error: "unauthorized" }), { status: 401 });
      }
      const body = await request.json().catch(() => ({}));
      const result = await handleReport(env, body);
      return new Response(JSON.stringify(result), {
        headers: { "Content-Type": "application/json" },
      });
    }

    if (request.method === "POST" && url.pathname === "/webhook") {
      if (env.WORKER_KEY) {
        const secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token");
        if (secret !== env.WORKER_KEY) {
          return new Response("forbidden", { status: 403 });
        }
      }
      const update = await request.json().catch(() => null);
      if (!update) return new Response("ok");
      if (update.message) await handleMessage(env, update.message);
      if (update.callback_query) await handleCallback(env, update.callback_query);
      return new Response("ok");
    }

    return new Response("not found", { status: 404 });
  },
};
