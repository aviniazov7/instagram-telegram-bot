# Instagram → Telegram watcher bot

בוט טלגרם עצמאי: שולחים לו קישור לפרופיל באינסטגרם, והוא שולח לצ'אט כל פוסט,
רילס או סטורי חדש שהפרופיל מעלה. רץ לבד ברקע, בלי קשר ל-Muse.

## איך זה עובד

- הבוט בודק כל פרופיל במעקב כל `CHECK_INTERVAL_MINUTES` דקות (ברירת מחדל 10).
- פוסט/רילס חדש → נשלח כמדיה עם קישור לפוסט.
- סטורי חדש → נשלח כמדיה. **סטוריז דורשים חיבור לאינסטגרם** (ראו למטה).
- כשמוסיפים פרופיל, הבוט מצלם את המצב הנוכחי — רק דברים חדשים מאותו רגע יישלחו,
  לא כל ההיסטוריה.

## הקמה

1. בטלגרם: פתח את @BotFather → ‎/newbot‎ → תן שם → קבל טוקן.
2. `cp bot.env.example bot.env` ושים את הטוקן ב-`TELEGRAM_BOT_TOKEN`. `chmod 600 bot.env`.
3. `python3 -m venv venv && venv/bin/pip install -r requirements.txt`
4. להפעלה כשירות (רץ תמיד, גם אחרי הפעלה מחדש):
   ```
   mkdir -p ~/.config/systemd/user
   cp instagram-telegram-bot.service ~/.config/systemd/user/
   systemctl --user daemon-reload
   systemctl --user enable --now instagram-telegram-bot
   systemctl --user status instagram-telegram-bot
   ```
   לוגים: `journalctl --user -u instagram-telegram-bot -f`

## סטוריז (אופציונלי, דורש חיבור)

בלי חיבור, הבוט עוקב אחרי פוסטים ורילס של פרופילים ציבוריים בלבד.
לסטוריז (וגם לפרופילים פרטיים שאתה עוקב אחריהם):

```
venv/bin/instaloader --login <your_instagram_username>
```

ואז להוסיף ל-`bot.env`: `IG_SESSION_USER=<your_instagram_username>` ולהפעיל מחדש את השירות.

## פקודות בבוט

- `/add <קישור או שם משתמש>` — להתחיל לעקוב (אפשר גם לשלוח קישור כהודעה רגילה)
- `/list` — פרופילים במעקב
- `/remove <שם משתמש>` — להפסיק לעקוב
- `/status` — מתי נבדק בפעם האחרונה
- `/help` — עזרה

## מגבלות ששווה לדעת

- אינסטגרם מגבילה בדיקות אנונימיות תכופות — אם היא חוסמת, הבוט מדלג על הסבב
  ומנסה שוב בסבב הבא. חיבור עם חשבון אמין יותר.
- פרופיל פרטי: רק אם החשבון המחובר עוקב אחריו ואושר.
- הבוט שולח עד 5 פריטים חדשים לפרופיל בכל בדיקה.
