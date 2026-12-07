import os, re, json, time, sqlite3, logging, hashlib, html
from datetime import datetime, timedelta, timezone
import feedparser, requests
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=os.getenv("LOG_LEVEL","INFO"), format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("growthvista-news")
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN","").strip()
CHANNEL = os.getenv("TELEGRAM_CHANNEL_ID","").strip()
OPENAI_KEY = os.getenv("OPENAI_API_KEY","").strip()
MODEL = os.getenv("OPENAI_MODEL","gpt-5.5")
DB = os.getenv("DB_PATH","news_seen.sqlite3")
MAX_POSTS = int(os.getenv("MAX_POSTS_PER_CYCLE","5"))
if not TOKEN or not CHANNEL:
    raise SystemExit("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHANNEL_ID")
session = requests.Session()
session.headers.update({"User-Agent":"GrowthVistaNewsBot/1.0"})

def clean(s, n=700):
    return re.sub(r"\\s+"," ",re.sub(r"<[^>]+>"," ",s or "")).strip()[:n]


def summary(title, excerpt, source):
    if not OPENAI_KEY:
        return clean(excerpt, 250) or "Read the original report for more details."

    try:
        from openai import OpenAI
        r = OpenAI(api_key=OPENAI_KEY).responses.create(
            model=MODEL,
            instructions="""
You are a professional financial news editor for GrowthVista.

Write ONLY a short, clear news description in simple professional English.

RULES:
- Maximum 2 short sentences.
- Maximum 35 words.
- Explain the main news clearly.
- Use simple language.
- Do not repeat the headline.
- No bullet points.
- No category headings.
- No emojis.
- No extra commentary.
- Do not invent facts or numbers.
- Return only the description.
""",
            input=f"Source: {source}\nHeadline: {title}\nNews: {excerpt}"
        )
        return clean(r.output_text, 350)

    except Exception:
        log.exception("AI summary failed")
        return clean(excerpt, 250) or "Read the original report for more details."


def send(text):
    r = session.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        json={"chat_id":CHANNEL,"text":text,"parse_mode":"HTML","disable_web_page_preview":False},timeout=25)
    r.raise_for_status()
    if not r.json().get("ok"): raise RuntimeError(r.json().get("description","Telegram API error"))

def main():
    conn=sqlite3.connect(DB)
    conn.execute("CREATE TABLE IF NOT EXISTS seen (item_key TEXT PRIMARY KEY, posted_at TEXT)")
    conn.commit()
    with open("feeds.json",encoding="utf-8") as f:
        feeds=[x for x in json.load(f) if x.get("enabled") and x.get("url")]
    sent=0
    for feed in feeds:
        if sent>=MAX_POSTS: break
        try:
            parsed=feedparser.parse(feed["url"])
            for e in reversed(parsed.entries[:30]):
                if sent>=MAX_POSTS: break
                title=clean(e.get("title",""),220); link=(e.get("link") or "").strip()
                if not title or not link.startswith(("http://","https://")): continue
                key=hashlib.sha256(link.split("?")[0].encode()).hexdigest()
                if conn.execute("SELECT 1 FROM seen WHERE item_key=?",(key,)).fetchone(): continue
                pub=e.get("published_parsed") or e.get("updated_parsed")
                if pub:
                    dt=datetime(*pub[:6],tzinfo=timezone.utc)
                    if dt < datetime.now(timezone.utc)-timedelta(hours=24):
                        conn.execute("INSERT OR IGNORE INTO seen VALUES (?,?)",(key,datetime.now(timezone.utc).isoformat())); conn.commit(); continue
                excerpt=clean(e.get("summary","") or e.get("description",""),900)
                body=summary(title,excerpt,feed["name"])
                
msg=(f"<b>{html.escape(title)}</b>\n\n"
     f"{html.escape(body)}\n\n"
     f"🔗 <a href=\"{html.escape(link,quote=True)}\">Read Full News</a>\n"
     f"Source: {html.escape(feed['name'])}\n\n"
     f"<b>GrowthVista | Transforming Research to Wealth</b>\n"
     f"<i>For information only. Not investment advice.</i>")

                try:
                    send(msg)
                    conn.execute("INSERT OR IGNORE INTO seen VALUES (?,?)",(key,datetime.now(timezone.utc).isoformat()))
                    conn.commit(); sent+=1; time.sleep(1)
                    log.info("Posted: %s",title)
                except Exception: log.exception("Telegram send failed")
        except Exception: log.exception("Feed failed: %s",feed.get("name"))
    conn.close()
    log.info("Finished. Posts sent: %s",sent)

if __name__=="__main__": main()
