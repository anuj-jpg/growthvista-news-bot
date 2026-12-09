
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

# ---------------- CONFIGURATION ----------------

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


# ---------------- TEXT CLEANING ----------------

def clean(s, n=700):
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = html.unescape(s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()[:n]


def normalize_text(s):
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


# ---------------- NEWS SUMMARY ----------------

def summary(title, excerpt, source):

    fallback = clean(excerpt, 350)

    # OpenAI unavailable: use RSS excerpt if useful
    if not OPENAI_KEY:
        if fallback and normalize_text(fallback) != normalize_text(title):
            return fallback

        return "Please read the original report for further details."

    try:
        from openai import OpenAI

        client = OpenAI(api_key=OPENAI_KEY)

        response = client.responses.create(
            model=MODEL,

            instructions="""
You are the professional financial news editor
for GrowthVista, an Indian financial news platform.

Your task is to write a short description for a news headline.

STRICT FORMATTING RULES:

1. Maximum 2 short sentences.
2. Maximum 35 words.
3. Never repeat the headline.
4. Explain the actual news in simple English.
5. Use the supplied excerpt for factual details.
6. If the excerpt repeats the headline, paraphrase
   the information available in the headline.
7. No bullet points.
8. No headings or category labels.
9. No emojis.
10. No investment recommendations.
11. Never invent facts, figures or dates.
12. Return ONLY the description.

Make the description easy to understand
for an ordinary financial news reader.
""",

            input=(
                f"Source: {source}\n"
                f"Headline: {title}\n"
                f"News excerpt: {excerpt}"
            )
        )

        result = clean(response.output_text, 350)

        # Prevent exact headline repetition
        if (
            not result
            or normalize_text(result) == normalize_text(title)
        ):
            if fallback and normalize_text(fallback) != normalize_text(title):
                return fallback

            return "Please read the original report for further details."

        return result

    except Exception:
        log.exception("AI summary failed")

        if fallback and normalize_text(fallback) != normalize_text(title):
            return fallback

        return "Please read the original report for further details."


# ---------------- TELEGRAM SENDER ----------------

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
        raise RuntimeError(
            data.get("description", "Telegram API error")
        )


# ---------------- MAIN NEWS PROCESS ----------------

def main():

    conn = sqlite3.connect(DB)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS seen (
            item_key TEXT PRIMARY KEY,
            posted_at TEXT
        )
    """)

    conn.commit()

    # Load all enabled news sources
    with open("feeds.json", encoding="utf-8") as f:
        feeds = [
            feed for feed in json.load(f)
            if feed.get("enabled") and feed.get("url")
        ]

    log.info("Total enabled news feeds: %s", len(feeds))

    if not feeds:
        log.warning("No enabled news feeds found.")

    sent = 0

    for feed in feeds:

        if sent >= MAX_POSTS:
            break

        source = feed.get("name", "Unknown Source")

        try:

            parsed = feedparser.parse(feed["url"])

            log.info(
                "Checking feed: %s | Entries: %s",
                source,
                len(parsed.entries)
            )

            if parsed.bozo:
                log.warning(
                    "RSS parsing warning for %s: %s",
                    source,
                    parsed.bozo_exception
                )

            # Process latest available entries
            for entry in reversed(parsed.entries[:30]):

                if sent >= MAX_POSTS:
                    break

                title = clean(entry.get("title", ""), 220)

                link = (entry.get("link") or "").strip()

                if not title:
                    continue

                if not link.startswith(("http://", "https://")):
                    continue

                # Duplicate detection
                key = hashlib.sha256(
                    link.split("?")[0].encode()
                ).hexdigest()

                exists = conn.execute(
                    "SELECT 1 FROM seen WHERE item_key=?",
                    (key,)
                ).fetchone()

                if exists:
                    continue

                # Check news publication date
                published = (
                    entry.get("published_parsed")
                    or entry.get("updated_parsed")
                )

                if published:

                    published_date = datetime(
                        *published[:6],
                        tzinfo=timezone.utc
                    )

                    cutoff = (
                        datetime.now(timezone.utc)
                        - timedelta(hours=24)
                    )

                    if published_date < cutoff:

                        conn.execute(
                            "INSERT OR IGNORE INTO seen VALUES (?,?)",
                            (
                                key,
                                datetime.now(timezone.utc).isoformat()
                            )
                        )

                        conn.commit()
                        continue

                # Extract news description
                excerpt = clean(
                    entry.get("summary", "")
                    or entry.get("description", ""),
                    900
                )

                # Generate short description
                body = summary(
                    title,
                    excerpt,
                    source
                )

                # FINAL GROWTHVISTA FORMAT

                msg = (
                    f"<b>{html.escape(title)}</b>\n\n"

                    f"{html.escape(body)}\n\n"

                    f"🔗 <a href=\"{html.escape(link, quote=True)}\">Read Full News</a>\n"

                    f"Source: {html.escape(source)}\n\n"

                    f"<b>GrowthVista | Transforming Research to Wealth</b>\n"

                    f"<i>For information only. Not investment advice.</i>"
                )

                try:

                    # Publish to Telegram
                    send(msg)

                    # Save only successfully published news
                    conn.execute(
                        "INSERT OR IGNORE INTO seen VALUES (?,?)",
                        (
                            key,
                            datetime.now(timezone.utc).isoformat()
                        )
                    )

                    conn.commit()

                    sent += 1

                    log.info(
                        "Successfully posted: %s | Source: %s",
                        title,
                        source
                    )

                    time.sleep(1)

                except Exception:
                    log.exception(
                        "Telegram publishing failed: %s",
                        title
                    )

        except Exception:
            log.exception(
                "News feed failed: %s",
                source
            )

    conn.close()

    log.info(
        "Finished. Total posts sent: %s",
        sent
    )


# ---------------- START BOT ----------------

if __name__ == "__main__":
    main()
