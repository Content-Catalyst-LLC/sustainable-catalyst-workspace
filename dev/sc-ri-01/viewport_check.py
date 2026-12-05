"""SC-RI-01 automated viewport check: drives headless Chrome over the DevTools protocol (no extra browser framework).

    python dev/sc-ri-01/viewport_check.py <project page URL> <output dir>

For desktop, tablet and two phone widths it runs the analysis, opens every Research intelligence view, a source
record and a focused network, and records: horizontal page overflow, elements wider than the viewport, controls
without an accessible name, form fields without a label, tab semantics and dialog fit. Screenshots and the JSON
report go to <output dir> (keep them local when the page shows corpus-derived data).
"""
from __future__ import annotations

import asyncio
import base64
import json
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import websockets

URL, OUT = sys.argv[1], Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)
VIEWPORTS = [('desktop', 1366, 900, False), ('tablet', 820, 1180, True), ('mobile', 390, 844, True), ('narrow', 320, 640, True)]
VIEWS = ['literature', 'influence', 'relations', 'fields', 'network', 'methods', 'export']
CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'

PROBE = r"""(() => {
  const vw = document.documentElement.clientWidth, panel = document.getElementById('intelligence');
  const wide = [...panel.querySelectorAll('*')].filter(e => { const r = e.getBoundingClientRect();
    return r.width > 0 && r.right > vw + 1 && !e.closest('.ri-scroll') && !e.closest('.ri-graph'); })
    .slice(0, 5).map(e => e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + '.' + String(e.className).split(' ')[0]);
  const visible = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const named = e => (e.getAttribute('aria-label') || e.textContent || e.title || '').trim().length > 0;
  const unnamed = [...panel.querySelectorAll('button,a,[role=tab]')].filter(e => visible(e) && !e.closest('.ri-graph') && !named(e)).length;
  const unlabeled = [...panel.querySelectorAll('input,select,textarea')].filter(e => visible(e) && !e.closest('.ri-graph') &&
    !(e.id && document.querySelector('label[for="' + e.id + '"]')) && !e.closest('label') && !e.getAttribute('aria-label')).length;
  const tabs = [...panel.querySelectorAll('[role=tab]')];
  const tabsOk = tabs.length === 7 && tabs.filter(t => t.getAttribute('aria-selected') === 'true').length === 1 &&
    tabs.every(t => document.getElementById(t.getAttribute('aria-controls')));
  const tabsOff = tabs.filter(t => { const r = t.getBoundingClientRect(); return r.right > vw + 1 || r.left < -1; }).length;
  const d = document.getElementById('ri-source'), dr = d.open ? d.getBoundingClientRect() : null;
  return JSON.stringify({vw, pageOverflow: document.documentElement.scrollWidth > vw, wideElements: wide,
    unnamedControls: unnamed, unlabeledFields: unlabeled, tabsOk, tabsOffscreen: tabsOff,
    dialogFits: dr ? dr.left >= 0 && dr.right <= vw + 1 : null});
})()"""


async def run(ws_url: str) -> dict:
    report = {}
    async with websockets.connect(ws_url, max_size=80_000_000) as ws:
        n = 0

        async def call(method, **params):
            nonlocal n
            n += 1
            my = n
            await ws.send(json.dumps({'id': my, 'method': method, 'params': params}))
            while True:
                m = json.loads(await ws.recv())
                if m.get('id') == my:
                    return m.get('result', {})

        async def js(expr):
            r = await call('Runtime.evaluate', expression=expr, returnByValue=True, awaitPromise=True)
            return (r.get('result') or {}).get('value')

        async def shot(name):
            data = (await call('Page.captureScreenshot', format='png'))['data']
            (OUT / f'{name}.png').write_bytes(base64.b64decode(data))

        await call('Page.enable')
        for name, w, h, mobile in VIEWPORTS:
            await call('Emulation.setDeviceMetricsOverride', width=w, height=h, deviceScaleFactor=1, mobile=mobile)
            await call('Page.navigate', url=URL)
            await asyncio.sleep(2.5)
            await js("document.getElementById('ri-run').click()")
            for _ in range(60):
                await asyncio.sleep(0.5)
                if await js("!document.getElementById('ri-body').hidden"):
                    break
            rows = {}
            for v in VIEWS:
                await js(f"document.getElementById('ri-t-{v}').click();document.getElementById('ri-t-{v}').scrollIntoView({{block:'start'}})")
                await asyncio.sleep(1.2 if v == 'network' else 0.3)
                rows[v] = json.loads(await js(PROBE))
                await shot(f'{name}-{v}')
            # A source record, then its neighbourhood in the network
            await js("document.getElementById('ri-t-literature').click();document.querySelector('#ri-sources .ri-link').click()")
            await asyncio.sleep(0.4)
            rows['source-dialog'] = json.loads(await js(PROBE))
            await shot(f'{name}-source-dialog')
            await js("[...document.querySelectorAll('#ri-source button')].find(b=>b.textContent==='Show in network').click()")
            await asyncio.sleep(1.2)
            rows['focused-network'] = json.loads(await js(PROBE))
            rows['focused-network']['focusShown'] = await js("!document.getElementById('ri-focus').hidden")
            await shot(f'{name}-focused-network')
            report[name] = rows
    return report


def main() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        p = subprocess.Popen([CHROME, '--headless=new', '--disable-gpu', f'--user-data-dir={profile}',
                              '--remote-debugging-port=9334', '--hide-scrollbars', 'about:blank'],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(50):
                try:
                    tabs = json.load(urllib.request.urlopen('http://127.0.0.1:9334/json'))
                    break
                except OSError:
                    time.sleep(0.2)
            ws_url = next(t['webSocketDebuggerUrl'] for t in tabs if t['type'] == 'page')
            report = asyncio.run(run(ws_url))
        finally:
            p.terminate()
            p.wait(timeout=10)
    problems = [(vp, view, k) for vp, rows in report.items() for view, r in rows.items() for k, bad in (
        ('pageOverflow', r['pageOverflow']), ('wideElements', bool(r['wideElements'])),
        ('unnamedControls', r['unnamedControls'] > 0), ('unlabeledFields', r['unlabeledFields'] > 0),
        ('tabs', not r['tabsOk'] or r['tabsOffscreen'] > 0), ('dialog', r['dialogFits'] is False)) if bad]
    (OUT / 'viewport-report.json').write_text(json.dumps({'url_kind': 'local prototype', 'report': report,
                                                          'problems': problems}, indent=1))
    print(json.dumps({'problems': problems}, indent=1))


main()
