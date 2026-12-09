
import os
import re
import json
import time
import sqlite3
import logging
import hashlib
import html
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
import feedparser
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

RSS_TIMEOUT = (5, 10)
AI_TIMEOUT = 12
TELEGRAM_TIMEOUT = 15
MAX_WORKERS = 9

if not TOKEN or not CHANNEL:
    raise SystemExit("Missing Telegram bot credentials")

# ---------------- TEXT HELPERS ----------------

def clean(value, limit=700):
    value = re.sub(r"<[^>]+>", " ", value or "")
    value = html.unescape(value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()[:limit]


def normalize(value):
    return re.sub(r"[^a-z0-9]+", "", (value or "").lower())


def make_key(link):
    return hashlib.sha256(
        link.split("?")[0].encode()
    ).hexdigest()


# ---------------- PUBLISHER GROUPING ----------------

def publisher_key(url):
    host = (urlparse(url).hostname or "").lower()
    host = host.removeprefix("www.")

    # Treat subdomains as the same publisher
    for domain in (
        "rbi.org.in",
        "sebi.gov.in",
        "nseindia.com",
        "bseindia.com",
        "pib.gov.in"
    ):
        if host == domain or host.endswith("." + domain):
            return domain

    return host


# ---------------- RSS FETCHING ----------------

def fetch_feed(feed):

    source = feed.get("name", "Unknown Source")
    url = feed["url"]

    try:
        log.info("FETCHING: %s", source)

        response = requests.get(
            url,
            headers={
                "User-Agent": "GrowthVistaNewsBot/2.0",
                "Accept": "application/rss+xml, application/xml, text/xml, */*"
            },
            timeout=RSS_TIMEOUT
        )

        response.raise_for_status()

        parsed = feedparser.parse(response.content)

        if parsed.bozo:
            log.warning(
                "RSS warning | %s | %s",
                source,
                parsed.bozo_exception
            )

        log.info(
            "FETCHED: %s | Entries: %s",
            source,
            len(parsed.entries)
        )

        items = []

        for entry in parsed.entries[:50]:

            title = clean(entry.get("title", ""), 220)
            link = (entry.get("link") or "").strip()

            if not title or not link.startswith(("http://", "https://")):
                continue

            published = (
                entry.get("published_parsed")
                or entry.get("updated_parsed")
            )

            published_date = None

            if published:
                published_date = datetime(
                    *published[:6],
                    tzinfo=timezone.utc
                )

            items.append({
                "title": title,
                "link": link,
                "key": make_key(link),
                "excerpt": clean(
                    entry.get("summary", "")
                    or entry.get("description", ""),
                    900
                ),
                "published": published_date,
                "source": source,
                "category": feed.get(
                    "category",
                    "FINANCIAL NEWS"
                )
            })

        return feed, items

    except Exception as error:
        log.error(
            "FEED FAILED: %s | %s",
            source,
            str(error)
        )
        return feed, []


# ---------------- AI NEWS SUMMARY ----------------

def summary(title, excerpt, source):

    fallback = clean(excerpt, 300)

    if not OPENAI_KEY:
        if fallback and normalize(fallback) != normalize(title):
            return fallback

        return "Read the original report for further details."

    try:
        from openai import OpenAI

        client = OpenAI(
            api_key=OPENAI_KEY,
            timeout=AI_TIMEOUT,
            max_retries=0
        )

        response = client.responses.create(
            model=MODEL,

            instructions="""
You are GrowthVista's financial news editor.

Write a clear and simple description for this news.

RULES:
- Maximum 2 short sentences.
- Maximum 35 words.
- Never repeat the headline.
- Explain the actual development.
- Use only supplied facts.
- If the excerpt repeats the headline,
  paraphrase the information without inventing details.
- No bullet points.
- No headings.
- No emojis.
- No investment advice.
- Return only the description.
""",

            input=(
                f"Source: {source}\n"
                f"Headline: {title}\n"
                f"News details: {excerpt}"
            )
        )

        result = clean(response.output_text, 350)

        if not result or normalize(result) == normalize(title):
            if fallback and normalize(fallback) != normalize(title):
                return fallback

            return "Read the original report for further details."

        return result

    except Exception as error:
        log.error("AI SUMMARY FAILED: %s", str(error))

        if fallback and normalize(fallback) != normalize(title):
            return fallback

        return "Read the original report for further details."


# ---------------- TELEGRAM SENDER ----------------

def send_message(message):

    response = requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",

        json={
            "chat_id": CHANNEL,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": False
        },

        timeout=TELEGRAM_TIMEOUT
    )

    response.raise_for_status()

    data = response.json()

    if not data.get("ok"):
        raise RuntimeError(
            data.get("description", "Telegram API error")
        )


# ---------------- DATABASE ----------------

def initialize_database():

    conn = sqlite3.connect(DB)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS seen (
            item_key TEXT PRIMARY KEY,
            posted_at TEXT
        )
    """)

    conn.commit()
    return conn


# ---------------- MAIN BOT ----------------

def main():

    started = time.time()

    log.info("GROWTHVISTA BOT STARTED")

    conn = initialize_database()

    try:

        with open("feeds.json", encoding="utf-8") as file:
            feeds = [
                feed for feed in json.load(file)
                if feed.get("enabled") and feed.get("url")
            ]

        log.info("ENABLED FEEDS: %s", len(feeds))

        if not feeds:
            log.warning("No enabled RSS feeds found.")
            return

        # Fetch all RSS feeds simultaneously
        results = []

        with ThreadPoolExecutor(
            max_workers=min(MAX_WORKERS, len(feeds))
        ) as executor:

            futures = [
                executor.submit(fetch_feed, feed)
                for feed in feeds
            ]

            for future in as_completed(futures):
                results.append(future.result())

        # Group feeds by publisher
        publisher_queues = {}

        cutoff = (
            datetime.now(timezone.utc)
            - timedelta(hours=24)
        )

        for feed, items in results:

            publisher = publisher_key(feed["url"])

            if publisher not in publisher_queues:
                publisher_queues[publisher] = []

            for item in items:

                if (
                    item["published"]
                    and item["published"] < cutoff
                ):
                    continue

                exists = conn.execute(
                    "SELECT 1 FROM seen WHERE item_key=?",
                    (item["key"],)
                ).fetchone()

                if exists:
                    continue

                publisher_queues[publisher].append(item)

        # Remove duplicates within current cycle
        for publisher, queue in publisher_queues.items():

            unique = []
            local_keys = set()

            for item in queue:

                if item["key"] in local_keys:
                    continue

                local_keys.add(item["key"])
                unique.append(item)

            publisher_queues[publisher] = unique

            log.info(
                "READY: %s | Fresh news: %s",
                publisher,
                len(unique)
            )

        # Remove empty publisher queues
        publisher_queues = {
            publisher: queue
            for publisher, queue in publisher_queues.items()
            if queue
        }

        if not publisher_queues:
            log.info("No fresh news available.")
            return

        # Round-robin: one item per publisher per round
        sent = 0
        round_number = 0

        while sent < MAX_POSTS and publisher_queues:

            round_number += 1

            log.info("STARTING ROUND: %s", round_number)

            next_queues = {}

            for publisher, queue in publisher_queues.items():

                if sent >= MAX_POSTS:
                    break

                if not queue:
                    continue

                item = queue.pop(0)

                log.info(
                    "PREPARING: %s | %s",
                    item["source"],
                    item["title"]
                )

                try:

                    body = summary(
                        item["title"],
                        item["excerpt"],
                        item["source"]
                    )

                    message = (
                        f"<b>{html.escape(item['title'])}</b>\n\n"
                        f"{html.escape(body)}\n\n"
                        f"🔗 <a href=\"{html.escape(item['link'], quote=True)}\">Read Full News</a>\n"
                        f"Source: {html.escape(item['source'])}\n\n"
                        f"<b>GrowthVista | Transforming Research to Wealth</b>\n"
                        f"<i>For information only. Not investment advice.</i>"
                    )

                    send_message(message)

                    conn.execute(
                        "INSERT OR IGNORE INTO seen VALUES (?,?)",
                        (
                            item["key"],
                            datetime.now(timezone.utc).isoformat()
                        )
                    )

                    conn.commit()

                    sent += 1

                    log.info(
                        "SUCCESS: %s | SOURCE: %s | POSTS: %s",
                        item["title"],
                        item["source"],
                        sent
                    )

                except Exception as error:

                    log.exception(
                        "PUBLISH FAILED: %s | %s",
                        item["source"],
                        str(error)
                    )

                if queue:
                    next_queues[publisher] = queue

            publisher_queues = next_queues

        log.info(
            "BOT FINISHED | POSTS: %s | TIME: %.2f seconds",
            sent,
            time.time() - started
        )

    finally:
        conn.close()


if __name__ == "__main__":
    main()
