"""Public data normalization and hypothetical depth calculations. No order API."""
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP
import json
import re

D = Decimal
STEP = D('0.0001')
BOOK_MAX_AGE = 10


def decimal(value, low=0, high=1_000_000_000_000):
    try:
        x = D(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError('invalid_decimal') from None
    if not x.is_finite() or not D(str(low)) <= x <= D(str(high)):
        raise ValueError('decimal_out_of_range')
    return x


def epoch(value):
    if isinstance(value, bool):
        raise ValueError('invalid_epoch')
    n = int(value)
    if str(n) != str(value) or n % 300 or n < 1_700_000_000:
        raise ValueError('invalid_five_minute_epoch')
    return n


def discover(raw, start):
    """Pin time interval, outcome order and resolution reference, not just title."""
    start = epoch(start)
    m = raw['markets'][0]
    def timestamp(v):
        return datetime.fromisoformat(v.replace('Z', '+00:00')).timestamp()
    if timestamp(m['eventStartTime']) != start or timestamp(m['endDate']) != start+300:
        raise ValueError('market_time_mismatch')
    if json.loads(m['outcomes']) != ['Up', 'Down']:
        raise ValueError('unexpected_outcomes')
    tokens = json.loads(m['clobTokenIds'])
    rate = None
    if m.get('feesEnabled') is False:
        rate = '0'
    elif m.get('feeSchedule', {}).get('exponent') == 1:
        rate = str(decimal(m['feeSchedule']['rate'], 0, 1))
    if 'btc-usd-twap-60s' not in m.get('resolutionSource', ''):
        raise ValueError('unrecognized_resolution_source')
    return validate_market({'epoch': start, 'tokens': tokens, 'fee_rate': rate,
                            'min_size': str(m.get('orderMinSize', 5)),
                            'title': raw.get('title', ''), 'rules': m.get('description', ''),
                            'resolution_source': m['resolutionSource']})


def validate_market(m):
    start = epoch(m['epoch'])
    tokens = m['tokens']
    if len(tokens) != 2 or tokens[0] == tokens[1] or not all(re.fullmatch(r'[0-9]{1,80}', str(t)) for t in tokens):
        raise ValueError('invalid_tokens')
    if 'btc-usd-twap-60s' not in m.get('resolution_source', ''):
        raise ValueError('unrecognized_resolution_source')
    return {'epoch': start, 'slug': f'btc-updown-5m-{start}',
            'tokens': [str(t) for t in tokens], 'title': str(m.get('title', ''))[:300],
            'rules': str(m.get('rules', ''))[:10000],
            'resolution_source': str(m['resolution_source'])[:300],
            'fee_rate': None if m.get('fee_rate') is None else str(decimal(m['fee_rate'], 0, 1)),
            'min_size': str(decimal(m.get('min_size', '5'), 0, 100000))}


def normalize_book(book, token, observed_at):
    if str(book['asset_id']) != token:
        raise ValueError('wrong_book_token')
    ts = float(decimal(book['timestamp'], 1, 10_000_000_000_000)) / 1000
    if ts > observed_at+5:
        raise ValueError('future_book')
    result = {'asset_id': token, 'timestamp': str(book['timestamp']),
              'min_order_size': str(decimal(book.get('min_order_size', 5), 0, 100000)),
              'tick_size': str(decimal(book.get('tick_size', '.01'), 0, 1)),
              'hash': str(book.get('hash', ''))[:100]}
    for side in ('asks', 'bids'):
        if not isinstance(book[side], list) or len(book[side]) > 2000:
            raise ValueError('too_many_levels')
        levels = {}
        for level in book[side]:
            p = decimal(level['price'], 0, 1)
            q = decimal(level['size'])
            if not 0 < p < 1:
                raise ValueError('invalid_book_price')
            if p in levels:
                raise ValueError('duplicate_price_level')
            if q:
                levels[p] = q
        result[side] = [{'price': str(p), 'size': str(q)} for p, q in
                        sorted(levels.items(), reverse=side == 'bids')]
    if result['bids'] and result['asks'] and D(result['bids'][0]['price']) >= D(result['asks'][0]['price']):
        raise ValueError('crossed_book')
    return result


def capacity(book, budget, rate, max_slippage):
    """Fee-inclusive cash-equivalent estimate, constrained by observed ask depth.

    Shares rounded down to 4 decimals. This is not an order or a wallet balance.
    Fee asset/rounding and competing fills may differ at execution.
    """
    if rate is None:
        return None
    rate, left = D(rate), D(str(budget))
    cash = fees = total = D(0)
    asks = book['asks']
    cap = min(D('.999999'), D(asks[0]['price']) + D(str(max_slippage))) if asks else D(0)
    for level in asks:
        p, visible = D(level['price']), D(level['size'])
        if p > cap:
            break
        unit = p + rate*p*(1-p)
        q = min(visible, left/unit).quantize(STEP, rounding=ROUND_DOWN)
        if q <= 0:
            continue
        fee = (q*rate*p*(1-p)).quantize(D('.00001'), rounding=ROUND_HALF_UP)
        # A fee rounded upward can cross the budget at very low prices.
        if q*p+fee > left:
            reduce = ((q*p+fee-left)/p/STEP).to_integral_value(rounding='ROUND_CEILING')*STEP
            q = max(D(0), q-reduce)
            fee = (q*rate*p*(1-p)).quantize(D('.00001'), rounding=ROUND_HALF_UP)
        cost = q*p+fee
        if cost > left or q == 0:
            continue
        total += q
        fees += fee
        cash += cost
        left -= cost
    minimum = D(book['min_order_size'])
    return {'shares': float(total), 'cash': float(cash), 'fee': float(fees),
            'unspent': float(left), 'partial': left > D('.01'),
            'meets_minimum': total >= minimum and total > 0, 'price_limit': float(cap)}


def summarize(book, observed_at, budget, rate, band):
    age = observed_at-float(book['timestamp'])/1000
    fresh = -5 <= age <= BOOK_MAX_AGE
    asks, bids = book['asks'], book['bids']
    ask = D(asks[0]['price']) if asks else None
    bid = D(bids[0]['price']) if bids else None
    def depth(levels, top, is_ask):
        if top is None:
            return 0.0
        return float(sum((D(l['size']) for l in levels if
                          (D(l['price']) <= top+D(str(band)) if is_ask else D(l['price']) >= top-D(str(band)))), D(0)))
    return {'fresh': fresh, 'age_seconds': round(age, 3),
            'ask': float(ask) if fresh and ask is not None else None,
            'bid': float(bid) if fresh and bid is not None else None,
            'ask_top_shares': float(asks[0]['size']) if fresh and asks else (0 if fresh else None),
            'bid_top_shares': float(bids[0]['size']) if fresh and bids else (0 if fresh else None),
            'ask_band_shares': depth(asks, ask, True) if fresh else None,
            'bid_band_shares': depth(bids, bid, False) if fresh else None,
            'capacity': capacity(book, budget, rate, band) if fresh else None}
