import copy
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from collector import Collector, public_get, twap_observation
from market import capacity, discover, normalize_book, summarize
from server import Server, export_csv
from storage import Conflict, RecordingComplete, StorageFull, Store

START=1788732600
META={'epoch':START,'tokens':['111','222'],'fee_rate':'.07','min_size':'5','title':'fixture',
      'resolution_source':'https://data.chain.link/streams/btc-usd-twap-60s-streams'}


def book(token='111',ts=START+10):
    return {'asset_id':token,'timestamp':str(ts*1000),'min_order_size':'5',
            'asks':[{'price':'.6','size':'100'},{'price':'.5','size':'20'}],
            'bids':[{'price':'.48','size':'10'},{'price':'.49','size':'15'}]}


def event(kind,data,at=START+10,id=None):
    return {'version':1,'kind':kind,'event_id':id or kind+str(at),'source':'polymarket_public',
            'observed_at':at,'data':data}


class DepthTests(unittest.TestCase):
    def test_connection_snapshot_does_not_break_live_stream(self):
        self.assertIsNone(twap_observation({'topic':'crypto_prices_twap_sixty','payload':{
            'symbol':'btc/usd','data':[{'timestamp':START*1000,'value':70000}]}}))
        result=twap_observation({'topic':'crypto_prices_twap_sixty','payload':{
            'symbol':'btc/usd','timestamp':START*1000,'full_accuracy_value':'70000123456789012345678'}})
        self.assertEqual(result,(float(START),'70000.123456789012345678'))

    def test_sorted_depth_and_fee_budget(self):
        b=normalize_book(book(),'111',START+10)
        c=capacity(b,'20','.07','.03')
        self.assertEqual(c['shares'],20)
        self.assertAlmostEqual(c['cash'],10.35)
        self.assertTrue(c['partial'])
        self.assertAlmostEqual(c['fee'],.35)
        self.assertEqual(summarize(b,START+10,20,'.07','.03')['bid_band_shares'],25)

    def test_walk_multiple_levels_no_invented_depth(self):
        b=normalize_book(book(),'111',START+10)
        c=capacity(b,1000,'.07','.2')
        self.assertEqual(c['shares'],120)
        self.assertLess(c['cash'],1000)
        self.assertAlmostEqual(c['fee'],2.03)

    def test_small_budget_fee_rounding_never_exceeds_budget(self):
        for price in ['.001','.01','.15','.5','.99']:
            for budget in ['.01','.13','1','12.000001']:
                b=normalize_book({'asset_id':'111','timestamp':str((START+10)*1000),
                   'asks':[{'price':price,'size':'100000'}],'bids':[]},'111',START+10)
                c=capacity(b,budget,'.07','.03')
                self.assertLessEqual(c['cash'],float(budget))
                self.assertGreaterEqual(c['unspent'],0)

    def test_empty_unknown_and_minimum_are_explicit(self):
        b=normalize_book({'asset_id':'111','timestamp':str((START+10)*1000),'asks':[],'bids':[]},'111',START+10)
        c=capacity(b,1000,'.07','.03')
        self.assertEqual(c['shares'],0)
        self.assertFalse(c['meets_minimum'])
        self.assertIsNone(capacity(b,1000,None,'.03'))

    def test_stale_book_is_a_gap(self):
        b=normalize_book(book(),'111',START+30)
        s=summarize(b,START+30,1000,'.07','.03')
        self.assertFalse(s['fresh']);self.assertIsNone(s['ask']);self.assertIsNone(s['capacity'])

    def test_wrong_token_crossed_and_duplicate_rejected(self):
        with self.assertRaises(ValueError): normalize_book(book(),'222',START+10)
        b=book();b['bids'][0]['price']='.7'
        with self.assertRaises(ValueError):normalize_book(b,'111',START+10)
        b=book();b['asks'].append(b['asks'][0])
        with self.assertRaises(ValueError):normalize_book(b,'111',START+10)

    def test_only_unauthenticated_public_routes(self):
        for url in ['https://clob.polymarket.com/order','https://clob.polymarket.com/book?token_id=1&other=2',
                    'http://127.0.0.1/internal','https://clob.polymarket.com'+'@other.invalid/book?token_id=1']:
            with self.assertRaises(ValueError):public_get(url)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.store=Store(self.tmp.name,min_free=0)
        self.store.ingest(event('market',META),now=START+10)

    def tearDown(self):
        self.store.close();self.tmp.cleanup()

    def add_book(self,at=START+10):
        return self.store.ingest(event('book',{'epoch':START,'books':[book('111',at),book('222',at)]},at),now=START+50)

    def test_retries_idempotent_and_conflicts_rejected(self):
        self.add_book();self.assertTrue(self.add_book()['duplicate'])
        e=event('book',{'epoch':START,'books':[book('111'),book('222')]})
        e['data']['books'][0]['asks'][0]['size']='999'
        with self.assertRaises(Conflict):self.store.ingest(e,now=START+50)
        self.assertEqual(len(self.store.series(START)['points']),1)

    def test_out_of_order_preserved_sorted_not_overwritten(self):
        self.add_book(START+30);self.add_book(START+10)
        s=self.store.series(START,1000,'.03',raw=True)
        self.assertEqual([p['at'] for p in s['points']],[START+10,START+30])
        self.assertEqual(s['gaps'],1)
        self.assertEqual(len(s['points'][0]['books'][0]['asks']),2)
        self.assertIsNone(s['opening_reference'])
        self.assertIn(b'estimated_shares',export_csv(s))

    def test_restart_retains_history(self):
        self.add_book();self.store.close();self.store=Store(self.tmp.name,min_free=0)
        self.assertEqual(self.store.markets()[0]['samples'],1)

    def test_market_and_future_boundaries_rejected(self):
        for at in [START-1,START+300]:
            e=event('book',{'epoch':START,'books':[book('111',at),book('222',at)]},at)
            with self.assertRaises(ValueError):self.store.ingest(e,now=START+300)
        with self.assertRaises(ValueError):self.store.ingest(event('market',META,START+1000),now=START+10)

    def test_metadata_change_rejected(self):
        m=copy.deepcopy(META);m['tokens']=['333','444']
        with self.assertRaises(Conflict):self.store.ingest(event('market',m,id='other'),now=START+10)

    def test_capacity_limit_pauses_without_deleting(self):
        self.add_book();self.store.max_bytes=1
        with self.assertRaises(StorageFull):self.add_book(START+20)
        self.assertTrue(self.store.status()['storage_paused'])
        self.assertEqual(len(self.store.series(START)['points']),1)

    def test_opening_reference_requires_exact_boundary(self):
        e=event('reference',{'symbol':'btc/usd','price':'70000'},START+1)
        e['source']='chainlink_twap_60s';self.store.ingest(e,now=START+10)
        self.assertIsNone(self.store.series(START)['opening_reference'])
        e['observed_at']=START;e['event_id']='exact';self.store.ingest(e,now=START+10)
        self.assertEqual(self.store.series(START)['opening_reference']['price'],'70000')


class WebhookTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=Store(self.tmp.name,min_free=0)
        self.server=Server(0,self.store,'test-'+('x'*40));self.port=self.server.server_address[1]
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join();self.store.close();self.tmp.cleanup()

    def request(self,path,body=None,headers=None):
        req=urllib.request.Request(f'http://127.0.0.1:{self.port}'+path,data=None if body is None else json.dumps(body).encode(),headers=headers or {})
        try:
            with urllib.request.urlopen(req) as r:return r.status,r.read()
        except urllib.error.HTTPError as e:
            with e:return e.code,e.read()

    def test_authenticated_ingestion_and_public_read(self):
        e=event('reference',{'symbol':'btc/usd','price':'70000'},time.time())
        self.assertEqual(self.request('/api/webhook',e)[0],401)
        headers={'Authorization':'Bearer '+self.server.token,'Content-Type':'application/json'}
        self.assertEqual(self.request('/api/webhook',e,headers)[0],202)
        self.assertEqual(self.request('/api/webhook',e,headers)[0],200)
        self.assertEqual(self.request('/api/status')[0],200)
        self.assertNotIn(self.server.token.encode(),self.request('/api/status')[1])

    def test_reject_dns_rebinding_non_json_and_order_route(self):
        self.assertEqual(self.request('/api/status',headers={'Host':'other.invalid'})[0],403)
        self.assertEqual(self.request('/api/webhook',{}, {'Authorization':'Bearer '+self.server.token})[0],415)
        self.assertEqual(self.request('/order',{})[0],404)
        self.assertEqual(self.request('/webhook.token')[0],404)

    def test_complete_recording_keeps_read_endpoints_available(self):
        self.store.market_limit=1
        self.store.ingest(event('market',META),now=START+10)
        headers={'Authorization':'Bearer '+self.server.token,'Content-Type':'application/json'}
        e=event('reference',{'symbol':'btc/usd','price':'70000'},time.time())
        self.assertEqual(self.request('/api/webhook',e,headers)[0],409)
        code,body=self.request('/api/status')
        self.assertEqual(code,200)
        self.assertTrue(json.loads(body)['recording']['complete'])
        self.assertEqual(self.request('/api/series?epoch='+str(START))[0],200)
        stop=threading.Event()
        collector=Collector(self.store,self.port,self.server.token,stop)
        self.assertFalse(collector.active())
        self.assertTrue(stop.is_set())


class RecordingLimitTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=Store(self.tmp.name,min_free=0)
        for i in range(72):
            m=copy.deepcopy(META);m['epoch']=START+i*300
            self.store.ingest(event('market',m,at=m['epoch']+1,id='market-'+str(i)),now=m['epoch']+1)
        self.end=START+72*300

    def tearDown(self):
        self.store.close();self.tmp.cleanup()

    def test_seventy_second_market_runs_to_end_and_third_is_rejected(self):
        state=self.store.recording_state(self.end-1)
        self.assertEqual(state['admitted_markets'],72)
        self.assertEqual(state['finished_markets'],71)
        self.assertEqual(state['target_end_at'],self.end)
        self.assertFalse(state['complete'])
        last=self.end-300
        e=event('book',{'epoch':last,'books':[book('111',self.end-1),book('222',self.end-1)]},at=self.end-1)
        self.assertTrue(self.store.ingest(e,now=self.end-1)['accepted'])
        m=copy.deepcopy(META);m['epoch']=self.end
        with self.assertRaises(RecordingComplete):
            self.store.ingest(event('market',m,at=self.end,id='73rd'),now=self.end)
        self.assertEqual(self.store.recording_state(self.end)['admitted_markets'],72)

    def test_grace_accepts_boundary_reference_but_no_next_period(self):
        e=event('reference',{'symbol':'btc/usd','price':'70000'},at=self.end)
        self.assertTrue(self.store.ingest(e,now=self.end+2)['accepted'])
        with self.assertRaises(RecordingComplete):
            self.store.ingest(event('reference',e['data'],at=self.end+1),now=self.end+2)
        with self.assertRaises(RecordingComplete):
            self.store.ingest(event('reference',e['data'],at=self.end,id='too-late'),now=self.end+10)

    def test_restart_uses_existing_count_and_does_not_reopen_capture(self):
        self.store.close();self.store=Store(self.tmp.name,min_free=0)
        state=self.store.recording_state(self.end+100)
        self.assertTrue(state['complete']);self.assertEqual(state['admitted_markets'],72)
        self.assertEqual(len(self.store.markets()),72)
        e=event('reference',{'symbol':'btc/usd','price':'70000'},at=self.end+100)
        with self.assertRaises(RecordingComplete):self.store.ingest(e,now=self.end+100)


if __name__=='__main__':unittest.main()
