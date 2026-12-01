# GrowthVista Telegram Financial News Bot

A starter Python service that checks configured RSS feeds every 5 minutes, filters duplicate items with SQLite, optionally writes a short factual AI summary, and posts to a Telegram channel.

## Important publishing / licensing note

This project is a technical starter, not a licence to republish publisher content. Economic Times' published RSS terms restrict commercial use and redistribution without express consent. Mint's RSS terms state personal, non-commercial use only. Do not turn on those feeds for a GrowthVista commercial channel until you have written permission/licensing. For Reuters, Moneycontrol, Business Standard and CNBC-TV18, use an authorised feed/API and comply with their terms. The code posts a short summary plus a link; it does not fetch or repost full articles.

Official/verified starting feeds in `feeds.json`:
- RBI press releases RSS: https://rbi.org.in/pressreleases_rss.xml
- SEBI RSS: https://www.sebi.gov.in/sebirss.xml
- NSE official RSS directory: https://www.nseindia.com/static/rss-feed
- Economic Times RSS terms: https://economictimes.indiatimes.com/rss.cms
- Mint RSS directory and terms: https://www.livemint.com/rss

The RBI and SEBI feeds are enabled initially. Other publishers/exchanges are present as disabled configuration entries until you supply an authorised URL.

## 1. Create a Telegram bot

1. Open Telegram and message `@BotFather`.
2. Send `/newbot`, follow the prompts, and copy the bot token.
3. Add the bot to your GrowthVista Telegram channel as an administrator.
4. Give it permission to **Post Messages**.
5. If the channel has a public username, use `@YourChannelUsername` as `TELEGRAM_CHANNEL_ID`. For a private channel, use its numeric `-100...` chat ID.

Keep the token private. Anyone with it can control the bot. If it leaks, regenerate it with BotFather.

## 2. Configure the project

1. Install Python 3.10 or newer.
2. Unzip this folder on a server or computer that can stay online.
3. Copy `.env.example` to `.env`.
4. Fill in `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHANNEL_ID`.
5. Optionally add `OPENAI_API_KEY` for AI summaries. If blank, the bot uses the RSS excerpt without AI.
6. Review `feeds.json`. Only enable sources for which you have an authorised feed URL and reuse rights.

Example `.env`:
```env
TELEGRAM_BOT_TOKEN=123456:replace_me
TELEGRAM_CHANNEL_ID=@your_growthvista_channel
OPENAI_API_KEY=
OPENAI_MODEL=gpt-5.5
POLL_SECONDS=300
MAX_POSTS_PER_CYCLE=5
LOG_LEVEL=INFO
```

## 3. Install and run

### macOS / Linux
```bash
cd growthvista_telegram_news_bot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

### Windows PowerShell
```powershell
cd growthvista_telegram_news_bot
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python main.py
```

The first launch only posts feed items from the last 24 hours. Older entries are recorded as seen to avoid flooding the channel. New entries are checked every 300 seconds. The SQLite database `news_seen.sqlite3` stores processed IDs and prevents duplicates after restarts.

## 4. Keep it online 24/7

For production, deploy on a VPS (Ubuntu is a common choice). Keep `.env` private and run it as a systemd service or a Docker container with restart enabled. Do not rely on a laptop that sleeps or disconnects.

Example `growthvista-news.service` (edit paths and Linux username):
```ini
[Unit]
Description=GrowthVista Telegram News Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/opt/growthvista_telegram_news_bot
EnvironmentFile=/opt/growthvista_telegram_news_bot/.env
ExecStart=/opt/growthvista_telegram_news_bot/.venv/bin/python /opt/growthvista_telegram_news_bot/main.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

Then:
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now growthvista-news
sudo systemctl status growthvista-news
journalctl -u growthvista-news -f
```

## 5. Test before public launch

- Create a private test channel first.
- Add the bot as an administrator with Post Messages permission.
- Start with RBI and SEBI only.
- Confirm source attribution, original links, formatting and duplicate suppression.
- Add licensed publisher feeds one at a time.
- Check logs for HTTP errors, feed downtime and Telegram errors.

## Behaviour and safeguards

- Checks feeds every 5 minutes; this does not mean a post is sent every 5 minutes.
- Maximum 5 posts per polling cycle by default.
- Posts oldest-first within each feed.
- Skips items older than 24 hours on first discovery.
- Deduplicates by canonical article URL in SQLite.
- AI summary uses only the headline and RSS excerpt and is instructed not to invent details.
- If AI fails or is not configured, it falls back to the RSS excerpt.
- Never use the bot as an investment-advice or stock-tip engine. Review regulatory and publisher requirements before public commercial use.

## Troubleshooting

- `chat not found`: check channel username / numeric ID and that the bot is a channel admin.
- `not enough rights`: enable Post Messages permission.
- `401 Unauthorized`: regenerate/check the BotFather token.
- Feed returns no entries: check the feed URL and whether the publisher changed its RSS endpoint.
- AI summary fallback: check the API key, billing and model access.
