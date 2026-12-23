"""Run on GitHub Actions only. Collect permitted RSS metadata and POST to Flask.
No sources are enabled until rights and access have been reviewed.
"""
import json
import os
import sys
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from collector import parse_feed, read_feed
from ingester import prepare
from pathlib import Path

CONFIG = Path(__file__).with_name('feed_sources.json')
MAX_SOURCE_ENTRIES = 250

def gather():
    cfg=json.loads(CONFIG.read_text(encoding='utf-8'))
    if not isinstance(cfg.get('sources'),list):
        raise ValueError('Bad feed config')
    items=[]
    for source in cfg['sources']:
        if source.get('enabled') is not True:continue
        name=source.get('name','unnamed')
        if source.get('permission_confirmed') is not True:
            print('Skipped source without documented permission:',name)
            continue
        try:
            rows=parse_feed(read_feed(source['url']), source)
        except Exception as error:
            print('Source failed:',name,type(error).__name__,str(error)[:150])
            continue
        accepted=0
        for raw in rows:
            # No context bypass: same relevance requirements as the server.
            raw.pop('context_confirmed',None)
            item,reason=prepare(raw)
            if item:
                items.append(item)
                accepted+=1
        print('Source:',name,'accepted:',accepted)
    # byte + count bounds enforced here and again at server.
    return items

def send(items):
    token=os.environ.get('HAJDUK360_INGEST_TOKEN','')
    url=os.environ.get('HAJDUK360_INGEST_URL','')
    if not token or not url.startswith('https://'):
        raise ValueError('Missing HAJDUK360_INGEST_TOKEN or HTTPS HAJDUK360_INGEST_URL')
    new=0
    for start in range(0,len(items),25):
        chunk=items[start:start+25]
        payload=json.dumps({'articles':chunk},ensure_ascii=False).encode('utf-8')
        if len(payload)>170000:
            raise ValueError('Batch too big; reduce excerpts')
        req=Request(url,data=payload,headers={'Content-Type':'application/json',
                                               'Authorization':'Bearer '+token},method='POST')
        with urlopen(req,timeout=25) as r:
            reply=json.loads(r.read(10000).decode('utf-8'))
            if not reply.get('ok'):raise ValueError('Unexpected response')
            new+=reply.get('result',{}).get('novo',0)
    print('Uploaded metadata:',len(items),'new:',new)

def main():
    articles=gather()
    if not articles:
        print('No permitted new data to publish. No POST sent.')
        return
    send(articles[:250])
if __name__=='__main__':main()
