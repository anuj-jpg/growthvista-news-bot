
import os
import re
import json
import time
import sqlite3
import logging
import hashlib
import html

from datetime import datetime, timedelta, timezone

import feedparser
import requests
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s | %(levelname)s | %(message)s"
)

log = logging.getLogger("growthvista-news")

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHANNEL = os.getenv("TELEGRAM_CHANNEL_ID", "").strip()
OPENAI_KEY = os.getenv("OPENAI_API_KEY", "").strip()
MODEL = os.getenv("OPENAI_MODEL", "gpt-5.5")

DB = os.getenv("DB_PATH", "news_seen.sqlite3")
MAX_POSTS = int(os.getenv("MAX_POSTS_PER_CYCLE", "5"))

if not TOKEN or not CHANNEL:
    raise SystemExit("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHANNEL_ID")

session = requests.Session()
session.headers.update({
    "User-Agent": "GrowthVistaNewsBot/1.0"
})


def clean(s, n=700):
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()[:n]


def summary(title, excerpt, source):

    fallback = clean(excerpt, 250)

    if not OPENAI_KEY:
        return fallback or "Read the original report for more details."

    try:
        from openai import OpenAI

        client = OpenAI(api_key=OPENAI_KEY)

        response = client.responses.create(
            model=MODEL,
            instructions="""
You are the financial news editor for GrowthVista.

Write a short and clear description in simple English.

Rules:
- Maximum 2 short sentences.
- Maximum 35 words.
- Explain the main news clearly.
- Do not repeat the headline.
- No bullet points.
- No category headings.
- No emojis.
- No unnecessary details.
- Never invent facts or figures.
- Return only the description.
""",
            input=(
                f"Source: {source}\n"
                f"Headline: {title}\n"
                f"News: {excerpt}"
            )
        )

        result = clean(response.output_text, 350)

        return result or fallback or "Read the original report for more details."

    except Exception:
        log.exception("AI summary failed")
        return fallback or "Read the original report for more details."


def send(text):

    response = session.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        json={
            "chat_id": CHANNEL,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": False
        },
        timeout=25
    )

    response.raise_for_status()

    data = response.json()

    if not data.get("ok"):
        raise RuntimeError(data.get("description", "Telegram API error"))


def main():

    conn = sqlite3.connect(DB)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS seen (
            item_key TEXT PRIMARY KEY,
            posted_at TEXT
        )
    """)

    conn.commit()

    with open("feeds.json", encoding="utf-8") as f:
        feeds = [
            feed for feed in json.load(f)
            if feed.get("enabled") and feed.get("url")
        ]

    sent = 0

    for feed in feeds:

        if sent >= MAX_POSTS:
            break

        try:

            parsed = feedparser.parse(feed["url"])

            log.info(
                "Feed: %s | Entries: %s",
                feed.get("name"),
                len(parsed.entries)
            )

            for entry in reversed(parsed.entries[:30]):

                if sent >= MAX_POSTS:
                    break

                title = clean(entry.get("title", ""), 220)
                link = (entry.get("link") or "").strip()

                if not title or not link.startswith(("http://", "https://")):
                    continue

                key = hashlib.sha256(
                    link.split("?")[0].encode()
                ).hexdigest()

                exists = conn.execute(
                    "SELECT 1 FROM seen WHERE item_key=?",
                    (key,)
                ).fetchone()

                if exists:
                    continue

                published = (
                    entry.get("published_parsed")
                    or entry.get("updated_parsed")
                )

                if published:

                    published_date = datetime(
                        *published[:6],
                        tzinfo=timezone.utc
                    )

                    if published_date < (
                        datetime.now(timezone.utc) - timedelta(hours=24)
                    ):

                        conn.execute(
                            "INSERT OR IGNORE INTO seen VALUES (?,?)",
                            (key, datetime.now(timezone.utc).isoformat())
                        )

                        conn.commit()
                        continue

                excerpt = clean(
                    entry.get("summary", "")
                    or entry.get("description", ""),
                    900
                )

                body = summary(
                    title,
                    excerpt,
                    feed["name"]
                )

                # GROWTHVISTA NEWS FORMAT

                msg = (
                    f"<b>{html.escape(title)}</b>\n\n"
                    f"{html.escape(body)}\n\n"
                    f"🔗 <a href=\"{html.escape(link, quote=True)}\">Read Full News</a>\n"
                    f"Source: {html.escape(feed['name'])}\n\n"
                    f"<b>GrowthVista | Transforming Research to Wealth</b>\n"
                    f"<i>For information only. Not investment advice.</i>"
                )

                try:

                    send(msg)

                    conn.execute(
                        "INSERT OR IGNORE INTO seen VALUES (?,?)",
                        (key, datetime.now(timezone.utc).isoformat())
                    )

                    conn.commit()

                    sent += 1

                    log.info("Posted: %s", title)

                    time.sleep(1)

                except Exception:
                    log.exception("Telegram send failed")

        except Exception:
            log.exception(
                "Feed failed: %s",
                feed.get("name")
            )

    conn.close()

    log.info("Finished. Posts sent: %s", sent)


if __name__ == "__main__":
    main()
