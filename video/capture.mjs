// Capture 16:9 UI stills from a FROZEN snapshot (never the live docs/).
// Usage: node capture.mjs <snapshot-docs-dir> <out-dir>
// Fails loudly on a missing selector, a 404/error receipt, or console errors,
// so a render can never silently film an error page (that happened once).
import http from 'node:http'; import fs from 'node:fs'; import path from 'node:path';
import { createRequire } from 'node:module';
const require = createRequire('/home/hatch/workspace/makefun/.tmp-hb-shots/package.json');
const { chromium } = require('playwright');
const ROOT = path.resolve(process.argv[2]), OUT = path.resolve(process.argv[3]);
if (!fs.existsSync(path.join(ROOT, 'data.json'))) { console.error('FATAL: no data.json in ' + ROOT); process.exit(1); }
const types = { '.html':'text/html','.js':'text/javascript','.css':'text/css','.json':'application/json','.svg':'image/svg+xml','.md':'text/markdown','.png':'image/png' };
const srv = http.createServer((q, r) => { let u = decodeURIComponent(q.url.split('?')[0]); if (u.endsWith('/')) u += 'index.html';
  const f = path.join(ROOT, u);
  if (!f.startsWith(ROOT) || !fs.existsSync(f) || fs.statSync(f).isDirectory()) { r.writeHead(404); return r.end('404'); }
  r.writeHead(200, { 'content-type': types[path.extname(f)] || 'text/plain' }); fs.createReadStream(f).pipe(r); });
await new Promise(r => srv.listen(0, '127.0.0.1', r));
const base = `http://127.0.0.1:${srv.address().port}/`;
const browser = await chromium.launch({ executablePath: '/home/hatch/.cache/ms-playwright/chromium_headless_shell-1255/chrome-headless-shell-linux64/chrome-headless-shell', args: ['--no-sandbox', '--no-proxy-server'] });
fs.mkdirSync(OUT, { recursive: true });
const errors = [];
const ctx = await browser.newContext({ viewport: { width: 1600, height: 900 }, deviceScaleFactor: 1.5, reducedMotion: 'reduce' });
const p = await ctx.newPage();
p.on('pageerror', e => errors.push('pageerror: ' + e.message));
p.on('console', m => { if (m.type() === 'error') errors.push('console: ' + m.text()); });
p.on('response', r => { if (r.status() >= 400) errors.push(`HTTP ${r.status()} ${r.url()}`); });

async function go(u, sel) {
  const resp = await p.goto(base + u, { waitUntil: 'networkidle' });
  if (!resp || resp.status() >= 400) throw new Error(`FATAL: ${u} -> ${resp && resp.status()}`);
  await p.waitForSelector(sel, { timeout: 15000 }); await p.waitForTimeout(400);
  const body = await p.evaluate(() => document.body.innerText.slice(0, 4000));
  if (/PAPER JAM|404|PIPELINE TEST|FIXTURE/i.test(body)) throw new Error('FATAL: error/fixture text on ' + u);
}
async function shot(file, sel, { offset = 24, topbar = false } = {}) {
  const ok = await p.evaluate(([sel, offset, topbar]) => {
    const t = document.querySelector('.topbar'); if (t) t.style.visibility = topbar ? '' : 'hidden';
    if (!sel) { window.scrollTo(0, 0); return true; }
    const e = document.querySelector(sel); if (!e) return false;
    window.scrollTo(0, e.getBoundingClientRect().top + scrollY - offset); return true;
  }, [sel, offset, topbar]);
  if (!ok) throw new Error(`FATAL: selector ${sel} not found for ${file}`);
  await p.waitForTimeout(250);
  await p.screenshot({ path: path.join(OUT, file) });
  console.log(file, sel || '(top)');
}

await go('index.html', '#receipt-grid .receipt-card');
await shot('02-hero.png', null, { topbar: true });
// The UI's own league-demo picker moves as data grows (it had already moved
// to a different pool by the clean draft), so the opener is captured through
// the real search instead: the pinned pool's address returns exactly its
// three receipts.  Asserted, so a mismatch can never ship silently.
{
  const data = JSON.parse(fs.readFileSync(path.join(ROOT, 'data.json'), 'utf8'));
  const pinned = data.receipts.find(r => r.receipt_id === 'NOPE-000042');
  if (!pinned) throw new Error('FATAL: NOPE-000042 not in snapshot receipts');
  await p.fill('#search', pinned.pool.address); await p.waitForTimeout(350);
  const cards = await p.evaluate(() => [...document.querySelectorAll('#receipt-grid .receipt-card')].map(e => e.innerText.slice(0, 40)));
  if (cards.length !== 3 || !['NOPE-000042','NOPE-000043','NOPE-000044'].every(id => cards.some(c => c.includes(id))))
    throw new Error('FATAL: opener search returned ' + JSON.stringify(cards));
  await shot('01-hook.png', '#receipt-grid', { offset: 150 });
  await p.fill('#search', ''); await p.waitForTimeout(350);
}
await shot('03-scout.png', '#how-title', { offset: 30 });
await shot('06-league.png', '#league-board', { offset: 30 });
await shot('07-auditor.png', '#auditor', { offset: 20 });
await shot('08-confession.png', '.confession', { offset: 160 });
await shot('11-close.png', '.miss', { offset: 260 });
await shot('09-receipts.png', '#receipts', { offset: 20 });
await shot('10-run.png', '#run', { offset: 20 });
// Receipt detail dialog, deep-linked to the pinned wifmas Miser receipt.
await go('index.html?detail=1#NOPE-000042', '#receipt-grid .receipt-card'); // query forces a real reload
await p.waitForTimeout(500);
if (!await p.evaluate(() => document.querySelector('#detail')?.open)) throw new Error('FATAL: detail dialog did not open');
await p.screenshot({ path: path.join(OUT, '04-receipt.png') }); console.log('04-receipt.png dialog top');
await p.evaluate(() => { const d = document.querySelector('#detail');
  const sc = [d, ...d.querySelectorAll('*')].find(e => e.scrollHeight > e.clientHeight + 40) || d;
  sc.scrollTop = sc.scrollHeight; });
await p.waitForTimeout(300);
await p.screenshot({ path: path.join(OUT, '05-chain.png') }); console.log('05-chain.png dialog bottom');

await browser.close(); srv.close();
const fatal = errors.filter(e => !/favicon/.test(e));
if (fatal.length) { console.error('FATAL capture errors:\n' + fatal.join('\n')); process.exit(1); }
console.log('captures OK, no console/page/HTTP errors');
