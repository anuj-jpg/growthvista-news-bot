import os, re, json, time, sqlite3, logging, hashlib, html
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import feedparser
import requests
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s | %(levelname)s | %(message)s"
)
log = logging.getLogger("growthvista-news")

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("TELEGRAM_CHANNEL_ID", "").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-5.5")
POLL_SECONDS = int(os.getenv("POLL_SECONDS", "300"))
MAX_POSTS_PER_CYCLE = int(os.getenv("MAX_POSTS_PER_CYCLE", "5"))
DB_PATH = os.getenv("DB_PATH", "news_seen.sqlite3")
FEEDS_FILE = os.getenv("FEEDS_FILE", "feeds.json")

if not BOT_TOKEN or not CHANNEL_ID:
    raise SystemExit("Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHANNEL_ID in .env")

session = requests.Session()
session.headers.update({"User-Agent": "GrowthVistaNewsBot/1.0 (+contact: admin@growthvista.in)"})

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS seen (
            item_key TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            source TEXT NOT NULL,
            link TEXT,
            published TEXT,
            posted_at TEXT NOT NULL
        )
    """)
    conn.commit()
    return conn

def item_key(entry):
    link = (entry.get("link") or "").strip()
    if link:
        return hashlib.sha256(link.split("?")[0].encode()).hexdigest()
    raw = (entry.get("title", "") + "|" + entry.get("published", "")).lower()
    return hashlib.sha256(raw.encode()).hexdigest()

def parse_date(entry):
    value = entry.get("published_parsed") or entry.get("updated_parsed")
    if value:
        return datetime(*value[:6], tzinfo=timezone.utc)
    for field in ("published", "updated"):
        raw = entry.get(field)
        if raw:
            try:
                dt = parsedate_to_datetime(raw)
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except Exception:
                pass
    return datetime.now(timezone.utc)

def clean_text(value, limit=700):
    value = re.sub(r"<[^>]+>", " ", value or "")
    value = re.sub(r"\s+", " ", value).strip()
    return value[:limit]

def load_feeds():
    with open(FEEDS_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    return [x for x in data if x.get("enabled") and x.get("url")]

def ai_summary(title, snippet, source):
    if not OPENAI_API_KEY:
        return clean_text(snippet, 350) or "Read the original report for full details."
    try:
        from openai import OpenAI
        client = OpenAI(api_key=OPENAI_API_KEY)
        response = client.responses.create(
            model=OPENAI_MODEL,
            instructions=(
                "You are GrowthVista's financial news desk. Write a factual, neutral "
                "summary in 2 short bullets (maximum 45 words total). Use only the "
                "headline and supplied snippet. Never invent numbers, quotes, causes, "
                "market impact or recommendations. If details are insufficient, say "
                "what is confirmed and direct readers to the source. No investment advice."
            ),
            input=f"Source: {source}\nHeadline: {title}\nSnippet: {snippet}"
        )
        return clean_text(response.output_text, 500)
    except Exception as exc:
        log.warning("AI summary failed; using feed excerpt: %s", exc)
        return clean_text(snippet, 350) or "Read the original report for full details."

def telegram_send(text):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    r = session.post(url, json={
        "chat_id": CHANNEL_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False
    }, timeout=25)
    r.raise_for_status()
    payload = r.json()
    if not payload.get("ok"):
        raise RuntimeError(payload.get("description", "Telegram API error"))

def format_post(source, title, summary, link, category):
    safe_title = html.escape(clean_text(title, 220))
    safe_summary = html.escape(summary)
    safe_source = html.escape(source)
    safe_category = html.escape(category or "FINANCIAL NEWS")
    safe_link = html.escape(link, quote=True)
    return (
        f"📰 <b>{safe_category}</b>\n\n"
        f"<b>{safe_title}</b>\n\n"
        f"{safe_summary}\n\n"
        f"🔗 <a href=\"{safe_link}\">Read original report</a>\n"
        f"🗞 Source: {safe_source}\n\n"
        f"<b>GrowthVista | Transforming Research to Wealth</b>\n"
        f"<i>For information only. Not investment advice.</i>"
    )

def fetch_feed(feed):
    parsed = feedparser.parse(feed["url"])
    if parsed.bozo and not parsed.entries:
        raise RuntimeError(str(parsed.bozo_exception))
    return parsed.entries[:30]

def run_cycle(conn):
    posted = 0
    for feed in load_feeds():
        if posted >= MAX_POSTS_PER_CYCLE:
            break
        source = feed["name"]
        try:
            entries = fetch_feed(feed)
            # Process oldest-first so a feed's recent items are posted in order.
            for entry in reversed(entries):
                if posted >= MAX_POSTS_PER_CYCLE:
                    break
                title = clean_text(entry.get("title", ""), 220)
                link = (entry.get("link") or "").strip()
                if not title or not link or not link.startswith(("http://", "https://")):
                    continue
                key = item_key(entry)
                exists = conn.execute("SELECT 1 FROM seen WHERE item_key=?", (key,)).fetchone()
                if exists:
                    continue
                published = parse_date(entry)
                # Avoid flooding the channel with old items on first launch.
                if published < datetime.now(timezone.utc) - timedelta(hours=24):
                    conn.execute(
                        "INSERT OR IGNORE INTO seen VALUES (?, ?, ?, ?, ?, ?)",
                        (key, title, source, link, published.isoformat(), datetime.now(timezone.utc).isoformat())
                    )
                    conn.commit()
                    continue
                snippet = clean_text(entry.get("summary", "") or entry.get("description", ""), 900)
                summary = ai_summary(title, snippet, source)
                message = format_post(source, title, summary, link, feed.get("category", "FINANCIAL NEWS"))
                try:
                    telegram_send(message)
                    conn.execute(
                        "INSERT OR IGNORE INTO seen VALUES (?, ?, ?, ?, ?, ?)",
                        (key, title, source, link, published.isoformat(), datetime.now(timezone.utc).isoformat())
                    )
                    conn.commit()
                    posted += 1
                    log.info("Posted: %s | %s", source, title)
                    time.sleep(1.2)
                except Exception:
                    log.exception("Telegram post failed for: %s", title)
                    # Do not mark it seen; next cycle will retry.
        except Exception:
            log.exception("Feed failed: %s", source)
    log.info("Cycle complete. Posts sent: %s", posted)

def main():
    conn = db()
    log.info("GrowthVista news bot running; polling every %s seconds", POLL_SECONDS)
    while True:
        started = time.time()
        try:
            run_cycle(conn)
        except Exception:
            log.exception("Cycle error")
        elapsed = time.time() - started
        time.sleep(max(5, POLL_SECONDS - elapsed))

if __name__ == "__main__":
    main()
