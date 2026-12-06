"""Append-only public observations. Bounded input, idempotency, no history deletion."""
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import threading
import time
import zlib
from market import decimal, epoch, normalize_book, summarize, validate_market


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()


class Conflict(ValueError):
    pass


class StorageFull(RuntimeError):
    pass


class RecordingComplete(RuntimeError):
    pass


class Store:
    def __init__(self, directory, max_bytes=2*1024**3, min_free=3*1024**3, market_limit=72):
        self.root = Path(directory)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root/'observations.sqlite3'
        self.max_bytes, self.min_free = max_bytes, min_free
        if not isinstance(market_limit,int) or not 1 <= market_limit <= 100000:
            raise ValueError('invalid_market_limit')
        self.market_limit = market_limit
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS markets(epoch INTEGER PRIMARY KEY, metadata TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS observations(
            id INTEGER PRIMARY KEY, event_id TEXT UNIQUE NOT NULL, digest TEXT NOT NULL,
            kind TEXT NOT NULL, epoch INTEGER, observed_at REAL NOT NULL,
            received_at REAL NOT NULL, source TEXT NOT NULL, payload BLOB NOT NULL);
          CREATE INDEX IF NOT EXISTS obs_market_time ON observations(epoch, kind, observed_at);
          CREATE INDEX IF NOT EXISTS obs_kind_time ON observations(kind, observed_at);
          CREATE INDEX IF NOT EXISTS obs_source_time ON observations(kind, source, observed_at);
        ''')
        self.db.commit()
        self.started_at = time.time()
        self.last_errors = {}
        self.storage_paused = False

    def close(self):
        with self.lock:
            self.db.close()

    def disk_bytes(self):
        return sum(p.stat().st_size for p in self.root.glob('observations.sqlite3*') if p.is_file())

    def error(self, component, code=None):
        with self.lock:
            if code:
                self.last_errors[component] = {'code': code, 'at': time.time()}
            else:
                self.last_errors.pop(component, None)

    def recording_state(self, now=None):
        now=time.time() if now is None else now
        with self.lock:
            rows=self.db.execute('SELECT epoch FROM markets ORDER BY epoch LIMIT ?', (self.market_limit,)).fetchall()
        count=len(rows)
        end=rows[-1]['epoch']+300 if count==self.market_limit else None
        # Allow 10 seconds for the final reference observation to arrive; no next-market data.
        complete=end is not None and now>=end+10
        return {'limit':self.market_limit,'admitted_markets':count,
                'finished_markets':sum(row['epoch']+300<=now for row in rows),
                'target_end_at':end,'capture_stops_at':end+10 if end is not None else None,
                'estimated_end_at':rows[-1]['epoch']+(self.market_limit-count+1)*300 if rows else None,
                'complete':complete}

    def ingest(self, event, now=None):
        now = time.time() if now is None else now
        if not isinstance(event, dict) or event.get('version') != 1:
            raise ValueError('invalid_event_version')
        event_id = event.get('event_id')
        if not isinstance(event_id, str) or not 1 <= len(event_id) <= 160:
            raise ValueError('invalid_event_id')
        kind = event.get('kind')
        observed = float(decimal(event['observed_at'], 1))
        if observed > now+5 or now-observed > 86400:
            raise ValueError('timestamp_out_of_window')
        source = event.get('source')
        if source not in ('polymarket_public', 'chainlink_twap_60s', 'coinbase_spot', 'external'):
            raise ValueError('invalid_source')
        digest = hashlib.sha256(encode(event)).hexdigest()
        market_epoch = None
        with self.lock:
            old = self.db.execute('SELECT digest FROM observations WHERE event_id=?', (event_id,)).fetchone()
            if old:
                if old['digest'] != digest:
                    raise Conflict('event_id_conflict')
                return {'accepted': False, 'duplicate': True}
            recording=self.recording_state(now)
            if recording['complete']:
                raise RecordingComplete('recording_complete')
            end=recording['target_end_at']
            if end is not None and (observed>end or (kind!='reference' and observed>=end)):
                raise RecordingComplete('outside_recording_window')
            payload = event['data']
            if kind == 'market':
                payload = validate_market(payload)
                market_epoch = payload['epoch']
                prior = self.db.execute('SELECT metadata FROM markets WHERE epoch=?', (market_epoch,)).fetchone()
                if prior and json.loads(prior['metadata']) != payload:
                    raise Conflict('market_metadata_conflict')
                if prior is None and recording['admitted_markets']>=self.market_limit:
                    raise RecordingComplete('market_limit_reached')
            elif kind == 'book':
                market_epoch = epoch(payload['epoch'])
                if not market_epoch <= observed < market_epoch+300:
                    raise ValueError('book_outside_market')
                row = self.db.execute('SELECT metadata FROM markets WHERE epoch=?', (market_epoch,)).fetchone()
                if row is None:
                    raise ValueError('unknown_market')
                meta = json.loads(row['metadata'])
                if len(payload['books']) != 2:
                    raise ValueError('two_outcomes_required')
                payload = {'epoch': market_epoch, 'books': [normalize_book(b, t, observed)
                           for b, t in zip(payload['books'], meta['tokens'])]}
            elif kind == 'reference':
                if payload.get('symbol') != 'btc/usd':
                    raise ValueError('invalid_symbol')
                payload = {'symbol': 'btc/usd', 'price': str(decimal(payload['price'], 1, 10_000_000))}
            else:
                raise ValueError('unsupported_event_kind')
            if self.disk_bytes() >= self.max_bytes or shutil.disk_usage(self.root).free < self.min_free:
                self.storage_paused = True
                raise StorageFull('storage_limit')
            self.storage_paused = False
            with self.db:
                if kind == 'market':
                    self.db.execute('INSERT OR IGNORE INTO markets VALUES(?,?)', (market_epoch, encode(payload).decode()))
                self.db.execute('INSERT INTO observations(event_id,digest,kind,epoch,observed_at,received_at,source,payload) VALUES(?,?,?,?,?,?,?,?)',
                                (event_id,digest,kind,market_epoch,observed,now,source,zlib.compress(encode(payload))))
        return {'accepted': True, 'duplicate': False}

    def markets(self, before=None, limit=100):
        with self.lock:
            rows = self.db.execute('''SELECT m.epoch,m.metadata,COUNT(o.id) AS samples,
                MIN(o.observed_at) AS first_at,MAX(o.observed_at) AS last_at
                FROM markets m LEFT JOIN observations o ON o.epoch=m.epoch AND o.kind='book'
                WHERE m.epoch<? GROUP BY m.epoch ORDER BY m.epoch DESC LIMIT ?''',
                (before or 9_999_999_999, limit)).fetchall()
        return [dict(json.loads(r['metadata']), samples=r['samples'], first_at=r['first_at'], last_at=r['last_at']) for r in rows]

    def series(self, start, budget=1000, band='.03', raw=False):
        start = epoch(start)
        budget = decimal(budget, '.01', 1_000_000)
        band = decimal(band, 0, '.99')
        with self.lock:
            row = self.db.execute('SELECT metadata FROM markets WHERE epoch=?', (start,)).fetchone()
            if not row:
                raise KeyError('market_not_found')
            meta = json.loads(row['metadata'])
            books = self.db.execute("SELECT * FROM observations WHERE epoch=? AND kind='book' ORDER BY observed_at,id", (start,)).fetchall()
            refs = self.db.execute("SELECT * FROM observations WHERE kind='reference' AND observed_at>=? AND observed_at<=? ORDER BY observed_at,id", (start-10,start+300)).fetchall()
        points = []
        for r in books:
            payload = json.loads(zlib.decompress(r['payload']))
            p = {'at': r['observed_at'], 'received_at': r['received_at'], 'source': r['source'],
                 'up': summarize(payload['books'][0], r['observed_at'], budget, meta['fee_rate'], band),
                 'down': summarize(payload['books'][1], r['observed_at'], budget, meta['fee_rate'], band)}
            if raw:
                p['books'] = payload['books']
            points.append(p)
        references = [{'at': r['observed_at'], 'received_at': r['received_at'], 'source': r['source'],
                       **json.loads(zlib.decompress(r['payload']))} for r in refs]
        # Only an observation exactly at the boundary qualifies as an observed opening reference.
        anchor = next((r for r in references if r['source']=='chainlink_twap_60s' and r['at']==start), None)
        return {'market':meta, 'budget':float(budget), 'band':float(band), 'points':points,
                'references':references, 'opening_reference':anchor, 'generated_at':time.time(),
                'quantity_semantics':'hypothetical_fee_inclusive_depth_estimate_not_holdings',
                'gaps':sum(b['at']-a['at'] > 7 for a,b in zip(points,points[1:]))}

    def status(self):
        with self.lock:
            # Indexed tail lookups avoid scanning days of ticks on every dashboard poll.
            latest = []
            for kind in ('market','book','reference'):
                for source in ('polymarket_public','chainlink_twap_60s','coinbase_spot','external'):
                    row = self.db.execute('SELECT kind,source,observed_at AS last_at FROM observations WHERE kind=? AND source=? ORDER BY observed_at DESC LIMIT 1', (kind,source)).fetchone()
                    if row:
                        latest.append(row)
            count = self.db.execute('SELECT count(*) FROM markets').fetchone()[0]
            errors = dict(self.last_errors)
        return {'recording_only':True, 'started_at':self.started_at, 'now':time.time(),
                'recording':self.recording_state(),
                'markets':count, 'latest':[dict(x) for x in latest], 'errors':errors,
                'storage_paused':self.storage_paused, 'storage_bytes':self.disk_bytes(),
                'storage_max_bytes':self.max_bytes, 'free_bytes':shutil.disk_usage(self.root).free,
                'book_interval_seconds':2, 'webhook_path':'/api/webhook'}
