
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

    log.info("Total enabled feeds: %s", len(feeds))

    # Collect news separately from every source
    source_queues = []

    for feed in feeds:

        source = feed.get("name", "Unknown Source")
        news_items = []

        try:

            parsed = feedparser.parse(feed["url"])

            log.info(
                "SOURCE CHECK: %s | Entries: %s",
                source,
                len(parsed.entries)
            )

            if parsed.bozo:
                log.warning(
                    "RSS warning for %s: %s",
                    source,
                    parsed.bozo_exception
                )

            for entry in parsed.entries[:50]:

                title = clean(entry.get("title", ""), 220)
                link = (entry.get("link") or "").strip()

                if not title or not link.startswith(("http://", "https://")):
                    continue

                key = hashlib.sha256(
                    link.split("?")[0].encode()
                ).hexdigest()

                if conn.execute(
                    "SELECT 1 FROM seen WHERE item_key=?",
                    (key,)
                ).fetchone():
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
                        continue

                news_items.append({
                    "title": title,
                    "link": link,
                    "excerpt": clean(
                        entry.get("summary", "")
                        or entry.get("description", ""),
                        900
                    ),
                    "key": key,
                    "source": source,
                    "category": feed.get("category", "FINANCIAL NEWS")
                })

            conn.commit()

            log.info(
                "READY: %s | Fresh news: %s",
                source,
                len(news_items)
            )

            if news_items:
                source_queues.append(news_items)

        except Exception:
            log.exception("Feed failed: %s", source)

    # Round-robin publishing: one news per source per round
    sent = 0
    round_number = 0

    while sent < MAX_POSTS and source_queues:

        next_round = []

        for queue in source_queues:

            if sent >= MAX_POSTS:
                break

            if not queue:
                continue

            item = queue.pop(0)

            try:

                body = summary(
                    item["title"],
                    item["excerpt"],
                    item["source"]
                )

                msg = (
                    f"<b>{html.escape(item['title'])}</b>\n\n"
                    f"{html.escape(body)}\n\n"
                    f"🔗 <a href=\"{html.escape(item['link'], quote=True)}\">Read Full News</a>\n"
                    f"Source: {html.escape(item['source'])}\n\n"
                    f"<b>GrowthVista | Transforming Research to Wealth</b>\n"
                    f"<i>For information only. Not investment advice.</i>"
                )

                send(msg)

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
                    "POSTED: %s | SOURCE: %s",
                    item["title"],
                    item["source"]
                )

                time.sleep(1)

            except Exception:
                log.exception(
                    "Publishing failed: %s",
                    item["title"]
                )

            if queue:
                next_round.append(queue)

        source_queues = next_round
        round_number += 1

    conn.close()

    log.info(
        "FINISHED | Total posts: %s | Rounds: %s",
        sent,
        round_number
    )


if __name__ == "__main__":
    main()
