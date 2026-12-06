"""Loopback recording dashboard + authenticated webhook. No trading routes."""
import argparse
import csv
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import secrets
import signal
import threading
from urllib.parse import parse_qs, urlsplit
from storage import Conflict, RecordingComplete, StorageFull, Store

STATIC = Path(__file__).parent/'static'


def export_csv(series):
    output = io.StringIO(newline='')
    w = csv.writer(output)
    w.writerow(['observed_unix_seconds','received_unix_seconds','source','outcome','fresh',
                'best_ask','best_bid','best_ask_shares','best_bid_shares','ask_band_shares','bid_band_shares',
                'virtual_budget_usd','band_cents','estimated_shares','estimated_cash_usd','estimated_fee_usd',
                'unspent_usd','meets_minimum','book_age_seconds'])
    for p in series['points']:
        for outcome in ('up','down'):
            v = p[outcome]; c = v['capacity'] or {}
            w.writerow([p['at'],p['received_at'],p['source'],outcome,v['fresh'],v['ask'],v['bid'],
                        v['ask_top_shares'],v['bid_top_shares'],v['ask_band_shares'],v['bid_band_shares'],
                        series['budget'],series['band']*100,c.get('shares'),c.get('cash'),c.get('fee'),
                        c.get('unspent'),c.get('meets_minimum'),v['age_seconds']])
    return ('\ufeff'+output.getvalue()).encode('utf-8')


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port, store, token):
        self.store, self.token = store, token
        self.slots = threading.BoundedSemaphore(16)
        super().__init__(('127.0.0.1',port),Handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            request.close()
            return
        super().process_request(request,client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request,client_address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = 'Observatory/1'
    sys_version = ''

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *_):
        pass  # Never log Authorization or request bodies.

    def reply(self, status, data, content_type='application/json; charset=utf-8', filename=None):
        if isinstance(data,(dict,list)):
            data = json.dumps(data,ensure_ascii=False,allow_nan=False).encode()
        self.send_response(status)
        self.send_header('Content-Type',content_type)
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        if filename:
            self.send_header('Content-Disposition',f'attachment; filename="{filename}"')
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError,ConnectionResetError):
            pass

    def valid_host(self):
        host = self.headers.get('Host','').split(':')[0]
        if host not in ('localhost','127.0.0.1'):
            self.reply(403,{'error':'loopback_host_required'})
            return False
        return True

    def do_GET(self):
        if not self.valid_host():
            return
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        try:
            if url.path == '/api/status':
                return self.reply(200,self.server.store.status())
            if url.path == '/api/markets':
                before = int(query['before'][0]) if 'before' in query else None
                return self.reply(200,{'markets':self.server.store.markets(before)})
            if url.path in ('/api/series','/api/export.csv','/api/export.json'):
                data = self.server.store.series(query['epoch'][0],query.get('budget',['1000'])[0],
                                               query.get('band',['.03'])[0], raw=url.path=='/api/export.json')
                if url.path == '/api/export.csv':
                    return self.reply(200,export_csv(data),'text/csv; charset=utf-8',f"btc-{data['market']['epoch']}.csv")
                if url.path == '/api/export.json':
                    return self.reply(200,data,filename=f"btc-{data['market']['epoch']}.json")
                return self.reply(200,data)
            names = {'/':('index.html','text/html'),'/app.js':('app.js','text/javascript'),
                     '/style.css':('style.css','text/css')}
            if url.path in names:
                name,mime=names[url.path]
                return self.reply(200,(STATIC/name).read_bytes(),mime+'; charset=utf-8')
            self.reply(404,{'error':'not_found'})
        except (ValueError,KeyError,TypeError):
            self.reply(400,{'error':'invalid_query_or_unknown_market'})

    def do_POST(self):
        if not self.valid_host():
            return
        if self.path != '/api/webhook':
            return self.reply(404,{'error':'not_found'})
        supplied = self.headers.get('Authorization','')
        if not hmac.compare_digest(supplied.encode(),('Bearer '+self.server.token).encode()):
            return self.reply(401,{'error':'unauthorized'})
        if self.headers.get('Content-Type','').split(';')[0] != 'application/json':
            return self.reply(415,{'error':'json_required'})
        if self.headers.get('Transfer-Encoding'):
            return self.reply(400,{'error':'content_length_required'})
        try:
            length = int(self.headers.get('Content-Length','0'))
            if not 0 < length <= 1_048_576:
                return self.reply(413,{'error':'payload_size_limit'})
            body = self.rfile.read(length)
            if len(body) != length:
                return self.reply(400,{'error':'incomplete_body'})
            result = self.server.store.ingest(json.loads(body))
            self.reply(202 if result['accepted'] else 200,result)
        except Conflict as exc:
            self.reply(409,{'error':str(exc)})
        except RecordingComplete as exc:
            self.reply(409,{'error':str(exc)})
        except StorageFull:
            self.reply(507,{'error':'storage_limit_recording_paused'})
        except (ValueError,KeyError,TypeError,OverflowError,UnicodeDecodeError):
            self.reply(400,{'error':'invalid_event'})


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--data',required=True)
    parser.add_argument('--port',type=int,default=8795)
    parser.add_argument('--no-collector',action='store_true')
    parser.add_argument('--market-limit',type=int,default=72)
    args=parser.parse_args()
    os.umask(0o077)
    store=Store(args.data,market_limit=args.market_limit)
    secret=store.root/'webhook.token'
    if not secret.exists():
        with secret.open('x') as f:
            f.write(secrets.token_urlsafe(48))
    if secret.is_symlink() or secret.stat().st_mode & 0o077:
        raise RuntimeError('insecure_token_file')
    token=secret.read_text().strip()
    if len(token)<32:
        raise RuntimeError('invalid_token')
    server=Server(args.port,store,token)
    stop=threading.Event()
    capture_stop=threading.Event()
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    if not args.no_collector:
        from collector import Collector
        collector=Collector(store,args.port,token,capture_stop)
        collector.start()
    def shutdown(*_):
        capture_stop.set()
        stop.set()
    signal.signal(signal.SIGTERM,shutdown)
    signal.signal(signal.SIGINT,shutdown)
    print('Recording-only observatory started; loopback interface.',flush=True)
    stop.wait()
    if not args.no_collector:
        for worker in collector.threads:
            worker.join(timeout=8)
    server.shutdown()
    server.server_close()
    store.close()


if __name__=='__main__':
    main()
