"""Read the latest Bernd scan. Run only its PNG renderer, never its scanner or sender."""
import base64
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path('/home/ubuntu/azalyst-bernd')
DASHBOARD = ROOT / 'funding-swing-20261216'
RESULTS = DASHBOARD / 'scan_results_funding_swing.json'
_charts = {}


def matching_setup(scan, ticker, scanned):
    when = datetime.fromisoformat(scan['scan_time'].replace('Z', '+00:00'))
    if when.tzinfo is None or not 0 <= (scanned - when).total_seconds() <= 6 * 3600:
        return None
    for signal in scan.get('signals', []):
        if signal.get('symbol') != ticker:
            continue
        frame = signal.get('ltf') or '1d'
        candles = scan.get('ohlcv_cache', {}).get(ticker, {}).get(frame, [])
        if not candles:
            continue
        # The reference chart has no account sizes, balance or personal risk allocation.
        fields = ('symbol', 'ltf', 'htf', 'direction', 'entry_type', 'order_type', 'pending_order',
                  'entry_price', 'stop_price', 'targets', 'zone', 'current_price', 'qualifier_scores',
                  'bias_consensus', 'signal_time', 'trade_context', 'income_strategy', 'composite')
        return dict(signal={k: signal[k] for k in fields if k in signal},
                    candles={ticker: {frame: candles[-100:]}}, asof=scan['scan_time'])
    return None


def render_scan():
    scan = json.loads(RESULTS.read_bytes())
    now = datetime.now(timezone.utc)
    setups = {}
    for signal in scan.get('signals', []):
        ticker = signal['symbol']
        setup = matching_setup(scan, ticker, now)
        if setup:
            setups[ticker] = setup
    if not setups:
        return {}
    result = subprocess.run([str(ROOT / 'venv/bin/python'), str(Path(__file__).resolve())],
                            cwd=DASHBOARD, input=json.dumps(setups).encode(), capture_output=True,
                            check=True, timeout=120)
    stamp = datetime.fromisoformat(scan['scan_time']).astimezone(timezone.utc)
    return {ticker: dict(png=png, ticker=ticker, time=stamp.timestamp(),
                         direction=setups[ticker]['signal'].get('direction'),
                         zone=setups[ticker]['signal'].get('zone'),
                         asof=stamp.strftime('%d %b %H:%M UTC'))
            for ticker, png in json.loads(result.stdout).items()}


async def refresh_charts():
    """One read-only render per changed snapshot, outside the delivery lock."""
    global _charts
    previous = None
    while True:
        try:
            current = RESULTS.stat().st_mtime_ns if RESULTS.is_file() else None
            if current != previous:
                _charts = await asyncio.to_thread(render_scan) if current else {}
                previous = current
                print(f'[CHART] Prepared {len(_charts)} Bernd chart(s)')
        except Exception as exc:
            print(f'[CHART] Bernd unavailable ({type(exc).__name__})')
        await asyncio.sleep(60)


def chart_for(ticker, scanned):
    chart = _charts.get(ticker)
    if chart and 0 <= scanned.timestamp() - chart['time'] <= 6 * 3600:
        return chart


if __name__ == '__main__':
    sys.path.insert(0, str(DASHBOARD))
    import draw_chart
    charts = {}
    for ticker, data in json.load(sys.stdin).items():
        output = draw_chart.generate_chart(data['signal'], data['candles'], asof=data['asof'])
        if output:
            image = Path(output)
            try:
                charts[ticker] = base64.b64encode(image.read_bytes()).decode('ascii')
            finally:
                image.unlink(missing_ok=True)
    json.dump(charts, sys.stdout)
