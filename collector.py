"""Public GET and public price stream -> authenticated local webhook. No wallet client."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
import hashlib
import json
import re
import threading
import time
import urllib.request
from market import discover
from storage import RecordingComplete

PUBLIC_ROUTES = (
    r'https://gamma-api\.polymarket\.com/events/slug/btc-updown-5m-[0-9]+',
    r'https://clob\.polymarket\.com/book\?token_id=[0-9]+',
    r'https://api\.exchange\.coinbase\.com/products/BTC-USD/ticker',
)


def twap_observation(message):
    """Ignore connection snapshots; accept only individual live observations."""
    if not isinstance(message,dict) or message.get('topic')!='crypto_prices_twap_sixty':
        return None
    payload=message.get('payload',{})
    if not isinstance(payload,dict) or payload.get('symbol')!='btc/usd' or 'data' in payload:
        return None
    if 'timestamp' not in payload or not ('full_accuracy_value' in payload or 'value' in payload):
        return None
    price=str(Decimal(payload['full_accuracy_value'])/Decimal(10**18)) if 'full_accuracy_value' in payload else str(payload['value'])
    return float(payload['timestamp'])/1000,price


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('redirect_not_allowed')


def public_get(url):
    if not any(re.fullmatch(p, url) for p in PUBLIC_ROUTES):
        raise ValueError('route_not_allowed')
    req = urllib.request.Request(url, method='GET', headers={
        'User-Agent':'BTC-observatory/1.0', 'Accept':'application/json'})
    with urllib.request.build_opener(NoRedirect, urllib.request.ProxyHandler({})).open(req, timeout=5) as response:
        body = response.read(2_000_001)
    if len(body) > 2_000_000:
        raise ValueError('upstream_payload_too_large')
    return json.loads(body)


class Collector:
    def __init__(self, store, port, token, stop):
        self.store, self.port, self.token, self.stop = store, port, token, stop
        self.threads = []

    def emit(self, kind, source, observed, data, identity=None):
        if not self.active():
            raise RecordingComplete('recording_complete')
        end=self.store.recording_state()['target_end_at']
        if end is not None and (observed>end or (kind!='reference' and observed>=end)):
            return {'accepted':False,'outside_recording_window':True}
        event = {'version':1,'kind':kind,'source':source,'observed_at':observed,'data':data}
        event['event_id'] = identity or hashlib.sha256(json.dumps(event,sort_keys=True).encode()).hexdigest()
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}/api/webhook',
            data=json.dumps(event).encode(), method='POST',
            headers={'Content-Type':'application/json','Authorization':'Bearer '+self.token})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=5) as response:
            return json.load(response)

    def start(self):
        for method in (self.books, self.spot, self.twap):
            thread = threading.Thread(target=method, name=method.__name__, daemon=True)
            thread.start()
            self.threads.append(thread)

    def active(self):
        if self.stop.is_set():
            return False
        if self.store.recording_state()['complete']:
            self.stop.set()
            return False
        return True

    def books(self):
        cache = {}
        backoff = 2
        with ThreadPoolExecutor(max_workers=2) as pool:
            while self.active():
                began = time.monotonic()
                start = int(time.time())//300*300
                end=self.store.recording_state()['target_end_at']
                if end is not None and time.time()>=end:
                    return
                try:
                    if start not in cache:
                        meta = discover(public_get(f'https://gamma-api.polymarket.com/events/slug/btc-updown-5m-{start}'), start)
                        self.emit('market','polymarket_public',time.time(),meta)
                        cache = {start:meta}
                    meta = cache[start]
                    futures = [pool.submit(public_get,'https://clob.polymarket.com/book?token_id='+t) for t in meta['tokens']]
                    books = [f.result() for f in futures]
                    observed = time.time()
                    if int(observed)//300*300 == start:
                        self.emit('book','polymarket_public',observed,{'epoch':start,'books':books})
                    self.store.error('books')
                    backoff = 2
                except RecordingComplete:
                    return
                except Exception as exc:
                    self.store.error('books', type(exc).__name__)
                    backoff = min(backoff*1.6,30)
                self.stop.wait(max(.1,backoff-(time.monotonic()-began)))

    def spot(self):
        backoff = 2
        while self.active():
            began = time.monotonic()
            try:
                value = public_get('https://api.exchange.coinbase.com/products/BTC-USD/ticker')
                observed = datetime.fromisoformat(value['time'].replace('Z','+00:00')).timestamp()
                self.emit('reference','coinbase_spot',observed,{'symbol':'btc/usd','price':value['price']},
                          'coinbase-'+str(value['trade_id']))
                self.store.error('spot')
                backoff = 2
            except RecordingComplete:
                return
            except Exception as exc:
                self.store.error('spot',type(exc).__name__)
                backoff = min(backoff*1.6,30)
            self.stop.wait(max(.1,backoff-(time.monotonic()-began)))

    def twap(self):
        import websocket
        backoff = 2
        while self.active():
            ws = None
            try:
                ws = websocket.create_connection('wss://ws-live-data.polymarket.com',timeout=3,
                                                 http_proxy_host=None,enable_multithread=True)
                ws.send(json.dumps({'action':'subscribe','subscriptions':[
                    {'topic':'crypto_prices_twap_sixty','type':'update','filters':'{"symbol":"btc/usd"}'}]}))
                ping_at, data_at = 0, time.monotonic()
                while self.active():
                    if time.monotonic()-ping_at >= 5:
                        ws.send('PING'); ping_at=time.monotonic()
                    if time.monotonic()-data_at > 25:
                        raise TimeoutError('price_stream_gap')
                    try:
                        raw = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        continue
                    if not raw or raw in ('PING','PONG'):
                        continue
                    message = json.loads(raw)
                    observation=twap_observation(message)
                    if observation is None:
                        continue
                    observed,price=observation
                    self.emit('reference','chainlink_twap_60s',observed,{'symbol':'btc/usd','price':price},
                              'twap60-'+str(message['payload']['timestamp']))
                    data_at = time.monotonic()
                    self.store.error('twap')
                    backoff = 2
            except RecordingComplete:
                return
            except Exception as exc:
                self.store.error('twap',type(exc).__name__)
            finally:
                if ws:
                    ws.close()
            if self.stop.wait(backoff):
                return
            backoff = min(backoff*1.6,30)
