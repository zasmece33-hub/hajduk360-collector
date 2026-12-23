import argparse
import hashlib
import os
import re
import sqlite3
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus, urlparse

import feedparser
import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "hajduk_news.db")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; Hajduk360Aggregator/4.0)"
}

# Kraći, pouzdan Google News RSS upit za domaće vijesti
HR_RSS_QUERY = '"Hajduk" OR "Hajduk Split" OR "Poljud" when:2d'

# Blokirane domene za globalni GDELT radar (kladionice, tablice, mreže, video)
BLOCKED_DOMAINS = [
    "facebook.com",
    "instagram.com",
    "twitter.com",
    "x.com",
    "youtube.com",
    "youtu.be",
    "tiktok.com",
    "forebet.com",
    "sofascore.com",
    "flashscore.",
    "aiscore.com",
    "livescore.",
    "oddsportal.com",
    "bet365.",
    "whoscored.com",
    "soccerway.com",
    "besoccer.com",
    "footystats.org",
    "windrawwin.com",
]

# Strogi filter relevantnosti u naslovu (izbacuje nerelevantan šum)
TITLE_KEYWORDS = [
    "hajduk",
    "poljud",
    "torcid",
    "livaj",
    "gattuso",
    "rakiti",
    "krovinovi",
    "sigur",
    "puksta",
    "durdo",
]

# Uzorci tipičnih kladioničarskih tablica i nizova rezultata
TABLE_NOISE_PATTERNS = [
    r"\bpts,\s*j,\s*v,\s*n,\s*d\b",
    r"\b[mbgt]{4,}\b",
    r"pronostic[s]?,\s*statistiques",
    r"prediction[s]?\s+and\s+betting",
    r"live\s+score\s*&\s*lineups",
    r"h2h\s+stats",
]


def is_blocked_domain(domain_or_url: str) -> bool:
    s = (domain_or_url or "").lower()
    return any(b in s for b in BLOCKED_DOMAINS)


def is_table_noise(title: str) -> bool:
    t = title.lower()
    return any(re.search(pat, t) for pat in TABLE_NOISE_PATTERNS)


def is_relevant_title(title: str) -> bool:
    t = title.lower()
    return any(kw in t for kw in TITLE_KEYWORDS)


def parse_pub_ts(pub_str: str) -> int:
    if not pub_str:
        return 0
    s = pub_str.strip()
    if len(s) == 16 and s[8] == "T" and s.endswith("Z"):
        try:
            dt = datetime.strptime(s, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except Exception:
            pass
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except Exception:
        return 0


def clean_title(title: str, source: str) -> str:
    t = title.strip()
    if source and t.endswith(f" - {source}"):
        t = t[: -len(f" - {source}")].strip()
    else:
        t = re.sub(r"\s+-\s+[^-]{2,40}$", "", t).strip()
    return t or title.strip()


def normalize_title(title: str) -> str:
    t = title.lower().strip()
    t = re.sub(r"\s+-\s+[^-]+$", "", t)
    t = re.sub(r"[^\w\s]", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def make_hash(title: str, link: str = "") -> str:
    norm = normalize_title(title)
    if len(norm) < 12 and link:
        norm = link.lower().strip()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]


def fetch_hr_rss() -> list:
    items = []
    q = quote_plus(HR_RSS_QUERY)
    url = f"https://news.google.com/rss/search?q={q}&hl=hr&gl=HR&ceid=HR:hr"
    print(f"Dohvaćam [Domaći HR RSS]: {url}")

    try:
        parsed = feedparser.parse(url)
        for entry in parsed.entries:
            raw_title = (entry.get("title") or "").strip()
            link = (entry.get("link") or "").strip()
            if not raw_title or not link:
                continue
            if not is_relevant_title(raw_title) or is_table_noise(raw_title):
                continue

            source = ""
            if hasattr(entry, "source") and entry.source:
                source = entry.source.get("title", "").strip()

            if is_blocked_domain(source) or is_blocked_domain(link):
                continue

            title = clean_title(raw_title, source)
            published = (entry.get("published") or "").strip()
            published_ts = parse_pub_ts(published)

            items.append(
                {
                    "title": title,
                    "link": link,
                    "source": source or "HR portal",
                    "country": "Croatia",
                    "published": published,
                    "published_ts": published_ts,
                    "category": "domaci",
                    "lang": "hr",
                    "origin": "rss",
                    "dedup_hash": make_hash(raw_title, link),
                }
            )
        print(f"  -> HR RSS pronašao relevantnih članaka: {len(items)}")
    except Exception as e:
        print(f"  -> Greška na HR RSS: {e}")

    return items


def fetch_gdelt_global() -> list:
    items = []
    url = (
        "https://api.gdeltproject.org/api/v2/doc/doc"
        "?query=%22Hajduk%20Split%22"
        "&mode=artlist"
        "&format=json"
        "&maxrecords=75"
        "&timespan=3d"
        "&sort=datedesc"
    )
    print(f"Dohvaćam [GDELT Global - cijeli svijet]: {url}")

    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        data = resp.json()
        articles = data.get("articles", []) or []

        skipped = 0
        for art in articles:
            raw_title = (art.get("title") or "").strip()
            link = (art.get("url") or "").strip()
            domain = (art.get("domain") or "").strip()
            if not domain and link:
                domain = urlparse(link).netloc.replace("www.", "")

            if not raw_title or not link:
                continue

            if is_blocked_domain(domain) or is_blocked_domain(link):
                skipped += 1
                continue

            if is_table_noise(raw_title) or not is_relevant_title(raw_title):
                skipped += 1
                continue

            country = (art.get("sourcecountry") or "Nepoznato").strip()
            lang_raw = (art.get("language") or "").strip().lower()
            lang = lang_raw[:2] if lang_raw else "en"
            seendate = (art.get("seendate") or "").strip()
            published_ts = parse_pub_ts(seendate)

            is_domestic = country.lower() == "croatia" or domain.endswith(".hr")
            category = "domaci" if is_domestic else "inozemni"
            if is_domestic:
                country = "Croatia"

            items.append(
                {
                    "title": raw_title,
                    "link": link,
                    "source": domain,
                    "country": country,
                    "published": seendate,
                    "published_ts": published_ts,
                    "category": category,
                    "lang": lang,
                    "origin": "gdelt",
                    "dedup_hash": make_hash(raw_title, link),
                }
            )
        print(f"  -> GDELT pronašao: {len(items)} (filtrirano šuma: {skipped})")
    except Exception as e:
        print(f"  -> Greška na GDELT API: {e}")

    return items


def fetch_all_articles() -> list:
    all_raw = []
    all_raw.extend(fetch_hr_rss())
    all_raw.extend(fetch_gdelt_global())

    seen = set()
    unique_articles = []
    for item in all_raw:
        h = item["dedup_hash"]
        if h in seen:
            continue
        seen.add(h)
        unique_articles.append(item)

    unique_articles.sort(key=lambda x: x["published_ts"], reverse=True)
    print(f"Ukupno unikatnih relevantnih članaka: {len(unique_articles)}")
    return unique_articles


def save_to_local_db(articles: list) -> int:
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS articles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            link TEXT NOT NULL,
            source TEXT DEFAULT '',
            country TEXT DEFAULT '',
            published TEXT DEFAULT '',
            published_ts INTEGER DEFAULT 0,
            category TEXT NOT NULL DEFAULT 'domaci',
            lang TEXT DEFAULT 'hr',
            origin TEXT DEFAULT 'rss',
            dedup_hash TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL
        )
        """
    )
    cols = [row[1] for row in conn.execute("PRAGMA table_info(articles)").fetchall()]
    if "published_ts" not in cols:
        conn.execute("ALTER TABLE articles ADD COLUMN published_ts INTEGER DEFAULT 0")
    if "country" not in cols:
        conn.execute("ALTER TABLE articles ADD COLUMN country TEXT DEFAULT ''")
    if "origin" not in cols:
        conn.execute("ALTER TABLE articles ADD COLUMN origin TEXT DEFAULT 'rss'")

    inserted = 0
    now = datetime.now(timezone.utc).isoformat()

    for item in articles:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO articles
            (title, link, source, country, published, published_ts, category, lang, origin, dedup_hash, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item["title"],
                item["link"],
                item["source"],
                item.get("country", ""),
                item["published"],
                int(item.get("published_ts", 0)),
                item["category"],
                item["lang"],
                item.get("origin", "rss"),
                item["dedup_hash"],
                now,
            ),
        )
        inserted += cur.rowcount

    conn.commit()
    conn.close()
    return inserted


def run_scraper_local() -> int:
    articles = fetch_all_articles()
    inserted = save_to_local_db(articles)
    print(f"Spremljeno novih članaka u lokalnu bazu: {inserted}")
    return inserted


def run_scraper_api(api_url: str, api_token: str) -> None:
    articles = fetch_all_articles()
    if not articles:
        print("Nema članaka za slanje.")
        return

    resp = requests.post(
        api_url,
        json={"articles": articles},
        headers={"X-API-Token": api_token},
        timeout=30,
    )
    print(f"API odgovor ({resp.status_code}): {resp.text}")
    resp.raise_for_status()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Hajduk360 Global News Scraper")
    parser.add_argument("--mode", choices=["local", "api"], default="local")
    parser.add_argument("--api-url", default=os.environ.get("API_URL", ""))
    parser.add_argument("--api-token", default=os.environ.get("API_TOKEN", ""))
    args = parser.parse_args()

    if args.mode == "api":
        if not args.api_url or not args.api_token:
            raise SystemExit("Za --mode api moraš zadati --api-url i --api-token.")
        run_scraper_api(args.api_url, args.api_token)
    else:
        run_scraper_local()
