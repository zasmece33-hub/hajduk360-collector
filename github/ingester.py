"""Hajduk 360: import locally supplied, permission-cleared news metadata to SQLite.
No website is contacted and no copyrighted article bodies are downloaded.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

DEFAULT_DB = Path(__file__).resolve().parent / 'hajduk360.sqlite3'
DROP_PARAMS = {'fbclid','gclid','dclid','mc_cid','mc_eid','igshid','ref_src'}
CATEGORIES = [
    ('Transferi', ('transfer', 'mercato', 'signing', 'potpis', 'pojačanj', 'odlaz', 'dolaz', 'posudb', 'prijelaz', 'prijelazn', 'rumour', 'rumor')),
    ('Utakmice', ('utakmic', 'match', 'fixture', 'result', 'rezultat', 'golov', 'pobjed', 'poraz', 'remij', 'highlights', 'lig', 'derby', 'derbi')),
    ('Igrači', ('igrač', 'player', 'injury', 'ozljed', 'intervju', 'interview', 'napadač', 'vratar')),
    ('Navijači', ('torcida', 'navijač', 'fans', 'supporter', 'ultras', 'tifosi')),
    ('Klub', ('poljud', 'stadion', 'stadium', 'uprava', 'president', 'predsjednik', 'financij', 'academy', 'akademij')),
]
VALID_CATEGORIES = {x[0] for x in CATEGORIES} | {'Svijet', 'Ostalo'}

SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 title TEXT NOT NULL,
 url TEXT NOT NULL UNIQUE,
 source TEXT NOT NULL,
 country TEXT NOT NULL DEFAULT 'Nepoznato',
 language TEXT NOT NULL DEFAULT '',
 category TEXT NOT NULL DEFAULT 'Ostalo',
 summary TEXT NOT NULL DEFAULT '',
 published_at TEXT,
 collected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_articles_collected_at ON articles(collected_at DESC);
CREATE INDEX IF NOT EXISTS idx_articles_country ON articles(country);
CREATE INDEX IF NOT EXISTS idx_articles_category ON articles(category);
CREATE TABLE IF NOT EXISTS ingestion_fingerprints (
 fingerprint TEXT PRIMARY KEY,
 article_id INTEGER NOT NULL REFERENCES articles(id)
);
"""

def trim(value, length=1200):
    return ' '.join(str(value or '').split())[:length]

def normalize_url(value):
    url=trim(value, 2500)
    try:
        u=urlsplit(url)
        if u.scheme.lower() not in ('http','https') or not u.hostname or u.username or u.password:
            return None
        hostname=u.hostname.lower().rstrip('.')
        if hostname in ('localhost',) or hostname.endswith(('.local','.internal')):
            return None
        # Do not rewrite the path so publishers' case-sensitive links remain intact.
        netloc=hostname + ((':'+str(u.port)) if u.port and u.port not in (80,443) else '')
        query=urlencode([(k,v) for k,v in parse_qsl(u.query,keep_blank_values=True)
                         if not k.lower().startswith('utm_') and k.lower() not in DROP_PARAMS])
        return urlunsplit((u.scheme.lower(),netloc,u.path or '/',query,''))
    except ValueError:
        return None

def is_about_hajduk(text):
    text=trim(text, 5000).casefold()
    if any(token in text for token in ('hajduk split','hnk hajduk','hajduk spalato')):
        return True
    # Generic "Hajduk" alone also refers to unrelated clubs, history and films.
    return ('hajduk' in text and any(anchor in text for anchor in
            ('poljud','torcida','split','splita','splitski','bili','livaja','hajdukov')))

def classify(text, proposed=''):
    proposed=trim(proposed, 40)
    if proposed in VALID_CATEGORIES:
        return proposed
    t=text.casefold()
    for category, terms in CATEGORIES:
        if any(term in t for term in terms): return category
    return 'Ostalo'

def fingerprint(title, source):
    clean=lambda x: re.sub(r'\W+', ' ', x.casefold(), flags=re.UNICODE).strip()
    return hashlib.sha256((clean(title)+'|'+clean(source)).encode('utf-8')).hexdigest()

def prepare(row):
    if not isinstance(row,dict): return None,'neispravan zapis'
    title=trim(row.get('title'),300)
    url=normalize_url(row.get('url'))
    source=trim(row.get('source'),120)
    summary=trim(row.get('summary'),800)
    if not title or not url or not source: return None,'nedostaje naslov / URL / izvor'
    if not (row.get('context_confirmed') is True or is_about_hajduk(title+' '+summary)):
        return None,'nije potvrđena veza s Hajdukom Split'
    published=trim(row.get('published_at'),45)
    if published:
        try:
            # ISO 8601 only. Never make up publication dates.
            datetime.fromisoformat(published.replace('Z','+00:00'))
        except ValueError:
            published=None
    return dict(title=title,url=url,source=source,country=trim(row.get('country'),80) or 'Nepoznato',
                language=trim(row.get('language'),20), category=classify(title+' '+summary,row.get('category')),
                summary=summary,published_at=published),None

def load_json(path):
    with Path(path).open(encoding='utf-8-sig') as f: data=json.load(f)
    if isinstance(data,dict): data=data.get('articles')
    if not isinstance(data,list): raise ValueError('JSON treba biti lista ili objekt s poljem articles (lista).')
    if len(data)>10000: raise ValueError('Najviše 10000 zapisa po uvozu.')
    return data

def ingest(records,db_path=DEFAULT_DB,dry_run=False):
    stats={'ukupno':0,'novo':0,'duplikati':0,'odbijeno':0,'razlozi':{}}
    con=sqlite3.connect(db_path)
    try:
        con.execute('PRAGMA foreign_keys=ON')
        # sqlite3 executescript begins/commits internally; do it BEFORE importing data.
        con.executescript(SCHEMA)
        for row in records:
            stats['ukupno']+=1
            item,reason=prepare(row)
            if reason:
                stats['odbijeno']+=1
                stats['razlozi'][reason]=stats['razlozi'].get(reason,0)+1
                continue
            fp=fingerprint(item['title'],item['source'])
            existing=con.execute('SELECT id FROM articles WHERE url=?',(item['url'],)).fetchone()
            exists_title=con.execute('SELECT article_id FROM ingestion_fingerprints WHERE fingerprint=?',(fp,)).fetchone()
            if existing or exists_title:
                stats['duplikati']+=1
                continue
            if not dry_run:
                cursor=con.execute("""INSERT OR IGNORE INTO articles
                    (title,url,source,country,language,category,summary,published_at)
                    VALUES(:title,:url,:source,:country,:language,:category,:summary,:published_at)""",item)
                if cursor.rowcount:
                    con.execute('INSERT INTO ingestion_fingerprints(fingerprint,article_id) VALUES(?,?)',(fp,cursor.lastrowid))
                else:
                    stats['duplikati']+=1
                    continue
            stats['novo']+=1
        if dry_run: con.rollback()
        else: con.commit()
    finally:
        con.close()
    return stats

def main():
    p=argparse.ArgumentParser(description='Uvoz dopustenih metapodataka za Hajduk 360 (bez mrežnih zahtjeva)')
    p.add_argument('json_file',help='Lokalna JSON datoteka sa zapisima')
    p.add_argument('--db',default=str(DEFAULT_DB),help='Putanja do baze Hajduk 360')
    p.add_argument('--dry-run',action='store_true',help='Provjera bez spremanja članaka')
    args=p.parse_args()
    try:
        items=load_json(args.json_file)
        result=ingest(items,args.db,args.dry_run)
    except (ValueError,OSError,sqlite3.Error) as e:
        p.exit(1,'Greška: '+str(e)+'\n')
    print(('PROVJERA (bez spremanja)' if args.dry_run else 'UVOZ ZAVRŠEN')+'\n'+json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__': main()
