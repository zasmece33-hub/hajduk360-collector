"""Hajduk360 RSS/Atom collector. No sources are enabled by default.
Use only sources for which article metadata republication is permitted.
Do not point this program at Google News RSS for public archiving.
"""
import argparse
import calendar
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import html
import json
from pathlib import Path
import re
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from ingester import ingest, DEFAULT_DB

CONFIG = Path(__file__).resolve().parent / 'feed_sources.json'
MAX_BYTES=2_000_000
MAX_ITEMS_PER_FEED=250

def flatten_html(text):
    """Remove embedded markup; store a brief plain-text excerpt, not an article body."""
    if not text:return ''
    text=re.sub(r'(?is)<(script|style)\b[^>]*>.*?</\1>', ' ', text)
    text=re.sub(r'<[^>]+>', ' ', text)
    return html.unescape(re.sub(r'\s+', ' ', text)).strip()[:280]

def local_name(tag):return tag.rsplit('}',1)[-1]

def children_named(element,name):return [c for c in element if local_name(c.tag)==name]

def child_text(element,*names):
    for name in names:
        for child in children_named(element,name):
            text=''.join(child.itertext()).strip()
            if text:return text
    return ''

def published_iso(raw):
    if not raw:return None
    try:
        val=parsedate_to_datetime(raw)
    except (ValueError,TypeError,IndexError):
        try:val=datetime.fromisoformat(raw.replace('Z','+00:00'))
        except ValueError:return None
    if val.tzinfo is None:val=val.replace(tzinfo=timezone.utc)
    return val.isoformat()

def parse_feed(xml_data,source):
    root=ET.fromstring(xml_data)
    tag=local_name(root.tag).lower()
    if tag=='rss':
        ch=children_named(root,'channel')
        if not ch:raise ValueError('RSS bez channel elementa')
        items=children_named(ch[0],'item')
    elif tag=='feed':items=children_named(root,'entry')
    else:raise ValueError('Nepodržani XML format (RSS/Atom)')
    result=[]
    for item in items[:MAX_ITEMS_PER_FEED]:
        title=flatten_html(child_text(item,'title'))
        if tag=='feed':
            links=children_named(item,'link')
            link=next((x.attrib.get('href','') for x in links if x.attrib.get('rel','alternate')=='alternate'), '')
            if not link:link=next((x.attrib.get('href','') for x in links if not x.attrib.get('rel') or x.attrib.get('rel')=='alternate'),'')
        else:link=child_text(item,'link')
        description=flatten_html(child_text(item,'description','summary'))
        date=published_iso(child_text(item,'pubDate','published','updated'))
        # Only source-provided readable metadata, not full article bodies.
        result.append({'title':title,'url':link,'source':source['name'],
                       'country':source.get('country','Nepoznato'),
                       'language':source.get('language',''),
                       'category':source.get('category',''),
                       'summary':description,'published_at':date,
                       'context_confirmed':source.get('all_items_about_hajduk') is True})
    return result

def read_feed(url):
    # Restrict this connector to HTTPS URLs from reviewed source config.
    from urllib.parse import urlsplit
    parsed=urlsplit(url)
    if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('Izvor mora imati valjani HTTPS URL')
    rq=urllib.request.Request(url,headers={'User-Agent':'Hajduk360PersonalNewsMonitor/0.3 (RSS reader; contact site owner)', 'Accept':'application/rss+xml,application/atom+xml,application/xml,text/xml'})
    with urllib.request.urlopen(rq,timeout=18) as response:
        data=response.read(MAX_BYTES+1)
    if len(data)>MAX_BYTES:raise ValueError('RSS veći od dopuštenih 2 MB')
    return data

def collect(config_path=CONFIG, db_path=DEFAULT_DB, dry_run=False, offline_file=None):
    cfg=json.loads(Path(config_path).read_text(encoding='utf-8'))
    if not isinstance(cfg.get('sources'),list):raise ValueError('Postavke moraju imati polje sources (lista)')
    enabled=[s for s in cfg['sources'] if s.get('enabled') is True]
    if not enabled:return {'sources_ok':0,'sources_failed':0,'ukupno':0,'novo':0,'duplikati':0,'odbijeno':0,'info':'Nema omogućenih izvora. Provjeri licencu pa omogući.'}
    total={'sources_ok':0,'sources_failed':0,'ukupno':0,'novo':0,'duplikati':0,'odbijeno':0}
    for source in enabled:
        name=source.get('name') or 'Nepoznato'
        if source.get('permission_confirmed') is not True:
            print(f'PRESKOČENO {name}: nije potvrđeno dopuštenje za prikaz metapodataka.')
            total['sources_failed']+=1
            continue
        try:
            xml=Path(offline_file).read_bytes() if offline_file else read_feed(source['url'])
            articles=parse_feed(xml, source)
            stats=ingest(articles, db_path, dry_run=dry_run)
            total['sources_ok']+=1
            for key in ('ukupno','novo','duplikati','odbijeno'):total[key]+=stats[key]
            print(f'IZVOR {name}: '+', '.join(f'{k}={stats[k]}' for k in ('ukupno','novo','duplikati','odbijeno')))
        except (OSError,KeyError,ValueError,ET.ParseError,urllib.error.URLError) as e:
            print(f'GREŠKA {name}: {e}')
            total['sources_failed']+=1
    return total

def main():
    p=argparse.ArgumentParser(description='Hajduk 360, RSS/Atom collector ovlaštenih izvora')
    p.add_argument('--config',default=str(CONFIG))
    p.add_argument('--db',default=str(DEFAULT_DB))
    p.add_argument('--dry-run',action='store_true')
    p.add_argument('--offline-file',help='Lokalni RSS/XML za offline test (bez poziva mreže)')
    a=p.parse_args()
    try:r=collect(a.config,a.db,a.dry_run,a.offline_file)
    except (ValueError,OSError,json.JSONDecodeError) as e:p.exit(1,'GREŠKA: '+str(e)+'\n')
    print(json.dumps(r,ensure_ascii=False,indent=2))
    if r['sources_failed']:raise SystemExit(1)

if __name__=='__main__':main()
