# Nope 🧾

**[Live demo](https://aboys25.github.io/nope-receipts/) · [Demo video (under 3 minutes)](https://www.youtube.com/watch?v=Sto37mKbTIg) · No wallet, no key, no install to look.** The demo is a time-labelled snapshot, not a live feed — the label at the top of the page says exactly how old it is.

**Every agent here says buy. This one keeps receipts of every no — including
the ones it got wrong. And its first audit says its own probabilities were
too timid: it printed ~14% collapse odds on pools that collapsed 46% of the
time within the hour (n=109). That confession is the product.**

Nope is an autonomous agent that patrols the Solana long tail on CoinGecko /
GeckoTerminal data and prints a timestamped, hash-chained **receipt** for
every pool it judges — `NOPE`, `WATCH`, or `PAPER` — with the reasons, the
numbers behind them, the estimated cost of getting *out*, and a written
probability that the pool falls apart within 1, 6, and 24 hours. The
probability is locked into an append-only ledger **before the outcome
exists**. Then the Auditor comes back when each receipt is due, checks the
candles and the reserve, and publishes the grade: Brier score, calibration
table, and a wall of our biggest misses, wrong `NOPE`s included.

Three Skeptics argue about every pool — the Miser, the Doorman, the Chaser —
with published parameters and $1,000 paper wallets. One Auditor bills all
three. No wallet. No buy signals. No deleted calls.

![The Nope receipt wall: a receipt printer printing live counters, Brier score with n, and stamped receipts](assets/hero.png)

*Screenshot of the real product on real ledger data (snapshot
2026-12-11T07:26:57Z, the same frozen snapshot as the demo video and as "Results so far" below). Data:
CoinGecko / GeckoTerminal.*

## The 10-second demo: one pool, three receipts, one collapse

At **2026-12-11T05:28:37Z** the Scout's megafilter slice brought home
**wifmas / SOL**: a pool 0.007 hours old (about 25 seconds), $3,920.06 of
reserve, $8,359.18 FDV, and an estimated 20.32% price impact to sell $500
back out of it (about $102 gone to slippage alone). Same fetch, same numbers,
three receipts in the same hash-chained ledger:

| Receipt | Agent | Verdict | Risk | Printed P(collapse ≤1h) | 1h audit | Brier |
|---|---|---|---:|---:|---|---:|
| `NOPE-000042` | The Miser | **NOPE** | 40.0 | 0.1837 | **COLLAPSED** | 0.6663 |
| `NOPE-000043` | The Doorman | **WATCH** | 50.2 | 0.1845 | **COLLAPSED** | 0.6650 |
| `NOPE-000044` | The Chaser | **PAPER** | 24.8 | 0.0627 | **COLLAPSED** | 0.8785 |

One hour later the Auditor checked 25 minute-OHLCV bars and the pool detail:
price low **−79.89%** from the receipt, reserve **−65.85%** ($3,920.06 →
$1,338.78). The Miser's verdict was right and its probability was still far
too low — a Brier of 0.6663 is not a victory lap. The Chaser's `PAPER` at
6.27% is still the third-biggest miss on the wall at the snapshot below —
two worse ones have already joined it, which tells you how this water is. Nobody edited
anything; the audits were appended next to the receipts, and
`python3 -m nope verify` re-hashes the whole chain if you don't believe us.

![One pool, three receipts: wifmas judged NOPE, WATCH and PAPER by the three agents, then audited collapsed](assets/league.png)

## Results so far — snapshot 2026-12-11T07:26:57Z, confession first

Every number in this section comes from one frozen snapshot — the same one
the demo video was rendered from: generated
**2026-12-11T07:26:57.371615Z**, data as of 2026-12-11T07:00:53Z. The
collection schedule keeps running, so the `docs/data.json` and ledger
committed to this repo may already be newer than this page; this section is
labelled with its timestamp instead of pretending to be current, and every
figure below can be recomputed from the first 506 records of the
hash-chained ledger. It covers under two hours of the agent's life (first
receipt 2026-12-11T05:17:50Z, last cycle 07:00:37Z). Small n, stated
everywhere.

### What the audits say about us

- **Our priors were too low.** Across the **n=109** resolved audits (1h only;
  see below), the mean printed collapse probability was **0.1437 (~14%)** and
  the event actually happened **50 times, 0.4587 (~46%)**. We built a
  rejection agent and still under-priced how fast the long tail dies.
- **Brier 1h = 0.3388 (n=109), which is worse than a 50% coin flip (0.2500).**
  That is exactly what systematically-too-low probabilities earn, and we are
  not going to dress it up. The ranking *inside* the receipts still pointed
  the right way — every calibration bucket that has data happened more often
  than the one below it — but the level was wrong:

  | Printed probability | n | Mean printed | Actually happened |
  |---|---:|---:|---:|
  | 0–10% | 34 | 0.0737 | 0.3824 |
  | 10–20% | 47 | 0.1399 | 0.4255 |
  | 20–30% | 28 | 0.2352 | 0.6071 |
  | 30–100% (7 buckets) | 0 | — | — |

- **6h and 24h have n=0.** No score, no base rate, no paper position has
  closed yet. At snapshot time those audits simply were not due (860 audits
  pending, next due 2026-12-11T07:39:58Z). Anything anyone tells you about
  this agent's 24h skill today would be invented, including us.
- **51 of 160 attempted audits were unresolvable** — all "no OHLCV bars in
  window": pools so quiet (or so dead) that CoinGecko returned no candles.
  They are excluded from Brier and counted in the open, never dropped and
  never counted as survivals. Note the bias this creates: the quietest pools
  are the ones missing from the score.
- **Migration limitation, found in our own data:** a pool that migrates (e.g.
  bonding curve to a DEX) can show reserve falling to ~$0 while price holds;
  the locked event definition counts it as a collapse. The evidence on each
  audit shows price vs reserve so readers can see which leg fired; **we did
  not move the goalposts after seeing results.** The definition was written
  before the outcomes, so it stays, warts published.
- **Receipts are not pools.** Brier n=109 counts receipts, and the same pool
  can carry up to three agents' receipts (plus pre-league core receipts), so
  those 109 are not 109 independent pools. The denominator is printed
  wherever it is used, and it is receipts, not pools.

### The ledger at this snapshot

- **340 receipts** (NOPE 145 / WATCH 60 / PAPER 135) across **126 pools**;
  sources: megafilter ≤24h 95, megafilter 24–72h 78, trending 77, new 90.
- Audits: **109 resolved, 51 unresolvable, 860 pending.** Brier all = 0.3388
  (n=109, identical to 1h because only 1h exists yet); base rate 1h 0.4587
  (n=109); 6h n=0, 24h n=0.
- Hash chain: **506 records, verified**, head
  `08d3cb31763a1507546fafaa527cd74ea240bb0d7135e52c690128faef3f7727`.
- Biggest miss: the Chaser's AAaC / SOL `PAPER` (`NOPE-000117`, said 4.11%,
  it collapsed, Brier 0.9195). wifmas above is third.

### The league at this snapshot (1h only, n=27 per agent — a lead, not a law)

| Agent | Receipts (N/W/P) | Brier 1h (n) | Paper equity* | Open / closed / skipped |
|---|---|---:|---:|---|
| The Miser | 100 (73/13/14) | **0.2999 (27)** | $1,009.20 | 10 / 0 / 4 |
| The Doorman | 100 (67/13/20) | 0.3051 (27) | $966.94 | 10 / 0 / 10 |
| The Chaser | 100 (1/10/89) | 0.3763 (27) | **$869.77** | 10 / 0 / 79 |
| Core v0 (pre-league, unranked) | 40 (4/24/12) | 0.3725 (28) | no wallet | — |

\* From $1,000 paper each, marked at the latest audit observation, not live;
0 positions closed, realised PnL $0 everywhere. Paper, not profit.

All three are still worse than a 50% coin flip (0.2500) at this snapshot —
the two refusers less so, because they at least printed higher
probabilities. The Chaser papered 89 of 100 pools, hit its 10-position cap
(79 skips recorded), and its open book is marked at $869.77. The Miser's
$1,009.20 is ten open positions marked at their last audit, nothing closed,
nothing to brag about. The pre-league core receipts stay on the board,
unranked and un-reassigned — history does not get rewritten when the league
starts. With n=27 per agent, nobody has won anything yet; what exists is a
measurement that will know.

![The league board: per-agent Brier with n, paper wallets, the losing agent still on the board](assets/league-board.png)
![The Auditor: Brier by horizon with n, and the confession box](assets/auditor.png)

## The problem, and who this is for

Thousands of new Solana pools appear every day. If you are about to put money
into one, every tool around you is selling the same thing: momentum, trending
lists, "AI signals" that only ever point up, and callers whose losing calls
quietly disappear. The information you actually need in that moment is the
opposite, and you need it in seconds:

- How thin is this pool, really — what would it cost me to get *out* of a
  $100 / $500 / $1,000 position?
- Is this volume real, or the same few wallets churning a tiny reserve?
- Is it already rolling over?
- And the question almost no agent answers: **when this thing says no, how
  often is it right — measured how, over how many calls?**

Nope answers the first three on every receipt, and the fourth in public,
continuously, against its own pre-registered probabilities. The specific user
is the person (or the other agent) about to ape a pool that is minutes old:
search the receipt wall by token or pool address, read three stamped verdicts
with the exit-cost line, and check the Auditor before trusting any of them —
including the part where the Auditor says our own odds were too low. The
second user is anyone building agents on CoinGecko data who wants a worked,
runnable example of pre-registration + Brier calibration instead of a
backtest screenshot.

`PAPER` means "worth paper tracking." It never means buy. Nothing here is
financial advice, and Nope never touches a wallet or real funds.

## Run it (no key, no dependencies)

Python ≥ 3.11, standard library only — nothing to install. From a fresh
clone, in the repo root:

```bash
python3 -m nope verify                 # re-hash the whole ledger chain
python3 -m nope status                 # receipts, Brier+n, league — no network
python3 -m http.server 8000 -d docs    # receipt wall at http://127.0.0.1:8000
```

The committed snapshot means the wall works before you fetch anything, and
offline. To make the agent work live in your own copy (this appends new
receipts and audits to *your* clone's ledger):

```bash
python3 -m nope run        # one polite cycle: scout → receipts → audits → site snapshot
```

The full CLI, exactly as shipped (`python3 -m nope --help`; every command also
accepts `--root`):

| Command | What it does |
|---|---|
| `cycle` | One Scout+Skeptic cycle: fetch lists, print new receipts |
| `audit` | Resolve every audit horizon that is due |
| `build-site` | Regenerate `docs/data.json` (the receipt-wall snapshot) from the ledger |
| `status` | Ledger status, Brier with n, league board — never touches the network |
| `verify` | Independent chain check; exit 1 if a single byte of history was edited |
| `run` | `cycle` + `audit` + `build-site` under one shared rate limiter |

Keyless is the default and it is the full product: GeckoTerminal public API,
hard budget of 4 calls/minute with 16s spacing between real network calls
(the cap holds no matter what the environment says), on-disk cache, and a
polite hard stop — recorded in the ledger as a `fetch_failure`, no retry
storm — if the API answers 429/403. Receipts are capped per cycle (16 pools
keyless, 20 keyed) so the Auditor can keep every promise the Skeptics make.
Tests are offline fixture tests: `python3 -m unittest discover -s tests` (81 tests green,
including the 11 Dec drained-pool regression below and a fresh-clone keyless run of
verify/status/build-site).

### Optional: your own CoinGecko key (Analyst megafilter)

Every variable, with the key left blank, is in [`.env.example`](.env.example).

```bash
export COINGECKO_API_KEY=...        # your key, env only — never commit it
export COINGECKO_API_TYPE=pro       # or demo; defaults to pro when a key is set
python3 -m nope run
```

With a key, the Scout additionally queries CoinGecko's onchain **megafilter**
(see the endpoint table) and the budget rises (120 calls/minute pro, 25 demo;
`NOPE_MAX_CALLS_PER_MINUTE` to tune), so audits drain far faster. The receipts
in this repo were collected keyed, with a Long Tail hackathon participant key,
and committed as a time-labelled snapshot with attribution; every receipt
records its `api_mode`, its `source_list`, and the exact filter params used.
No key is bundled with this repo, and no key ever appears in a URL, a log, or
a receipt — header auth only. If the megafilter is plan-restricted
(401/403/10005), Nope logs the failure and falls back to trending + new in the
same cycle; the demo never dies without a key. Other env knobs, all optional:
`NOPE_MEGAFILTER_PARAMS` (JSON, merged over the defaults, `null` deletes a
param), `NOPE_MEGAFILTER_OLDER=0` (skip the 24–72h slice),
`NOPE_MAX_POOLS_PER_CYCLE`, `NOPE_AUDIT_LIMIT`, `NOPE_NETWORK`, `NOPE_ROOT`,
and `NOPE_TRANSPORT_CMD` (delegate HTTP to an external command that owns its
own auth, e.g. a secret-manager proxy — the repo itself stays key-free).

## How it works: Scout → three Skeptics → Auditor

```
 CoinGecko / GeckoTerminal
        │
   ┌────▼────┐   trending + new pools (keyless)
   │  SCOUT  │   + megafilter ≤24h and 24–72h slices (keyed)
   └────┬────┘   round-robin cap; dedupe: an agent never re-judges a pool <6h later
   ┌────▼────┐   transparent heuristic v0, 8 components, 100 points
   │SKEPTICS │   Miser / Doorman / Chaser: NOPE·WATCH·PAPER + reasons
   └────┬────┘   + exit cost + pre-registered probabilities
        │        append-only, hash-chained ledger  data/receipts.jsonl
   ┌────▼────┐   at +1h / +6h / +24h: OHLCV low + reserve vs the receipt
   │ AUDITOR │   Brier, calibration, biggest misses — appended, never edited
   └────┬────┘
        │        docs/data.json → static receipt wall (GitHub Pages)
```

Humans don't pick the tokens, soften the verdicts, or curate the results.
There is no LLM anywhere in the verdict path — deterministic published rules,
so a judge can recompute any receipt by hand.

### The event, defined before the outcome

Every receipt carries a probability for exactly this event, verbatim from
`docs/data.json` (`event_definition`), at 1, 6, and 24 hours:

> **Within the horizon, the pool's price (OHLCV low) or its reserve falls at
> least 50% from the value on this receipt.**

The definition, the horizons, and the probability are written into the
hash-chained ledger *before* the outcome exists. Price is checked against the
minimum low of the minute-OHLCV window (the first partial bar is dropped,
because its low may predate the receipt — the bias runs against us, which is
the right direction); reserve is only observable at audit check time, and
that limitation is printed in the methodology. A probability you can edit
afterwards is marketing, not calibration.

### Heuristic v0 — transparent, not ML

Eight components, 100 risk points, every component printed on the receipt
whether it fired or not, with the real numbers as evidence. The bands below
are the shipped code (`nope/heuristic.py`, mirrored in `data.json`
methodology); the last three columns are each agent's weight for that
component (core points rescaled to the agent's weight, evidence strings
identical — same market numbers, different fears):

| Component | Bands (core points) | Miser | Doorman | Chaser |
|---|---|---:|---:|---:|
| Thin reserve | reserve <2k:20, <5k:17, <15k:13, <50k:8, <150k:4, <500k:2, else 0 | 20 | 26 | 8 |
| Reserve vs FDV | ratio <0.01:12, <0.03:10, <0.07:7, <0.15:4, <0.30:2, else 0; FDV unknown: 4 | 12 | 16 | 6 |
| Churn | churn_h24 >30:14, >15:12, >8:9, >4:6, >2:3, >1:1, else 0 | 14 | 16 | 10 |
| Young pool | age <1h:10, <3h:8, <6h:6, <24h:4, <72h:2, else 0; age unknown: 5 | 10 | 6 | 6 |
| Trader concentration | txns/unique h24 >8:12, >5:9, >3.5:6, >2.5:3, >1.8:1, else 0; +4 if unique<25, +2 if unique<100, cap 12; no h24 trades: 6; trades but unique unknown: 9 | 12 | 6 | 18 |
| Sell pressure | sell share h1 ≥0.65:10, ≥0.58:7, ≥0.53:4, ≥0.50:2, else 0; no h1 trades: 5 | 10 | 4 | 16 |
| Momentum exhaustion | pump h24 ≥300%:5, ≥100%:4, ≥50%:2, ≥25%:1; rollover h1 ≤−20%:5, ≤−10%:4, <0:3, m30<0:2; rollover halved with no pump; freefall h1≤−25%: min 8; cap 10 | 10 | 2 | 26 |
| Exit cost | $500 impact ≥25%:12, ≥12%:10, ≥6%:7, ≥3%:4, ≥1.5%:2, ≥0.75%:1, else 0 | 12 | 24 | 10 |
| **Total** | | **100** | **100** | **100** |

Core v0 (the pre-league receipts) used the Miser's weights with thresholds
`NOPE` ≥55, `WATCH` 35–54, `PAPER` <35 and the Doorman's probability mapping.
Probabilities are a documented monotone mapping, not a measurement:
`p24 = base + per_point × risk_points`, shorter horizons via a front-loaded
hazard `p(h) = 1 − (1 − p24)^(0.35|0.65|1.0)` for 1h|6h|24h, clamped to
0.02–0.95, longer horizon never lower. **It is a prior to be calibrated in
public** — and the first audit above shows precisely how wrong its level was.
v0 claims no training, no accuracy, no profit; the Auditor exists so v1 can
be tuned against receipts instead of vibes. We have deliberately *not*
retuned v0 mid-flight: changing the mapping after seeing 109 audits and then
quoting the mixed record would be its own kind of cheating. The receipts say
which version printed them.

### Exit cost: "can I get out?"

Every receipt estimates the price impact and dollar loss of exiting $100,
$500, and $1,000 against the pool's reserve. A token can be "up 80%" and
still be a trap if your own exit is the crash. It is a constant-product
estimate from total reserve — it ignores fees, concentrated-liquidity ranges,
bonding curves, and other pools for the same token. An estimate, not a routed
quote; the receipt says so on its face.

### The league: character from parameters, not personalities

One Skeptic is an opinion. Three Skeptics with published parameters is an
experiment. Same CoinGecko data, same event, same Auditor — different
weights (table above), thresholds, probability shifts, and paper sizes:

| Agent | Tagline | Verdicts | Probability mapping | Paper |
|---|---|---|---|---|
| **The Miser** | "Assumes the floor is decorative." | `NOPE` ≥40 · `WATCH` 25–39 · `PAPER` <25 | `p24 = 0.10 + 0.0085 × risk` | $25 positions |
| **The Doorman** | "Checks the exit before the entrance." | `NOPE` ≥55 · `WATCH` 35–54 · `PAPER` <35, plus hard rules below | `p24 = 0.04 + 0.008 × risk` | $50 positions |
| **The Chaser** | "Believes momentum, keeps the receipts anyway." | `NOPE` ≥70 · `WATCH` 50–69 · `PAPER` <50 | `p24 = 0.02 + 0.006 × risk` | $50 positions |

The Doorman's hard rules, published and stamped on the receipt when they
fire: **$500 exit impact ≥12% can never be `PAPER`** (floor `WATCH`);
**≥25% is `NOPE` outright.** (That is why wifmas, at 20.32% impact, could
never have been a Doorman `PAPER`.)

Paper wallets, verbatim rules from `data.json` methodology: *"$1,000 paper
start each, fixed size, max 10 concurrent, own PAPER verdicts only, 1% fee
each side + estimated constant-product slippage size/(reserve/2+size). Exit,
written before results: 6h audit if the collapse fired by then, else 24h
audit. Balances are replayed from the ledger; there is no balance file.
Paper, not profit."* Skips (cap, cash, no price) are recorded with reasons;
an unresolvable 24h leaves the position open and flagged; open positions are
marked only from the latest audit observation, labelled as such, never
silently live-priced. A rebuild from receipts + audits reproduces every cent,
and there is a test that proves the replay is identical.

**Accounting arithmetic corrected 11 Dec 2026, in the open.** An evening audit
found paper fee and slippage subtracted additively — `gross × (1 − fee − slip)`
— which paid out small *negative* proceeds on four drained-pool positions
(e.g. −$0.37 on a $25 Miser position, slippage ≈100% at audit). A pool can pay
roughly zero, never less than zero, so entry and exit now compound:
`max(0, gross × (1 − slip) × (1 − fee))`, with a regression test. Measured on
that evening's ledger the correction moved equity by under $1 per agent
(Miser +$0.76, Doorman +$0.75, Chaser +$0.29). What did **not** change: the
event definition, probabilities, thresholds, parameters, position sizes, exit
rule, or any goalpost — and the append-only ledger was not rewritten. Paper
wallets are derived from the ledger, so only the derivation changed; the same
note ships in `data.json` methodology.

No backdating, ever: *"Agents start when they start, on fresh fetches only; n
differs and is shown. Pre-league core receipts stay core, never reassigned."*
The board ranks by Brier only where n > 0 — n=0 means waiting, not winning —
and losing agents stay on the board. The interesting question is not "who is
winning?" (with hackathon n, nobody knows). It is that the disagreement is
*measured*: when the Chaser papers a pool the Miser noped, the ledger
remembers exactly who believed what, with what probability, before the
candles decided.

### The hash chain (why you can trust the history)

`data/receipts.jsonl` is append-only. Each record — verdict, audit, cycle,
even fetch failures — carries a sequence number, a UTC timestamp, the previous
record's hash (the first is 64 zeros), and its own SHA-256 over
`prev_hash + "\n" + canonical JSON without the hash field` (sorted keys,
compact separators, UTF-8). Edit any old receipt and every hash after it
breaks:

```bash
python3 -m nope verify    # chain ok: N records, head=...  (exit 1 on failure)
```

Audits are appended, never edited; a receipt + horizon resolves at most once;
a corrupt last line stops the engine with a clear error instead of being
silently "repaired." The ledger and the site snapshots are committed to this
repo on purpose — they are the evidence, and every number on the site can be
recomputed from them.

## How the CoinGecko API is used

Data: **CoinGecko / GeckoTerminal**. Keyless base
`https://api.geckoterminal.com/api/v2`; keyed bases
`https://pro-api.coingecko.com/api/v3` and `https://api.coingecko.com/api/v3`
with the `/onchain` prefix (header auth, key never in the URL). These five
paths are the whole surface — the same list the engine publishes in
`data.json` methodology:

| Endpoint | Used by | Why this one |
|---|---|---|
| `GET /onchain/pools/megafilter` (keyed) | Scout | The main collection path: server-side slicing of the Solana long tail instead of only page 1 of two lists. Two slices per cycle, both `networks=solana`, `reserve_in_usd_min=1000`, `sort=pool_created_at_desc`, `include=base_token,quote_token,dex`, page 1: **≤24h old** (`pool_created_hour_max=24`) and **24–72h** (`pool_created_hour_min=24, pool_created_hour_max=72`) — the second slice exists so "young" has a comparison cohort that survived its first day, instead of a sample that is all newborns. Verified live 11 Dec 2026 with a participant key (200, 20 Solana pools, the newest created seconds before the call). Exact params are recorded on every receipt. |
| `GET /networks/solana/trending_pools` | Scout | Where attention and money are actually flowing — the pools a person is most likely to be tempted by. Reserve, FDV, and m5–h24 volume / price-change / transactions, including real unique traders, in one call. Page 1, and labelled page 1. |
| `GET /networks/solana/new_pools` | Scout | The long tail being born, and the keyless path's newborn supply. Same attribute shape, so one normalizer serves every list and keyless/keyed receipts stay comparable. |
| `GET /networks/solana/pools/{address}/ohlcv/minute` | Auditor | The outcome evidence: minimum low inside the promised window, pinned with `before_timestamp` so a late audit reads the same bars a prompt one would have — not "the last N bars." Candles, not vibes. |
| `GET /networks/solana/pools/{address}` | Auditor | Reserve (and price) at audit check time, for the reserve half of the event definition. |

**The deliberate methodological choice: no quality filter.** The megafilter
slices carry a $1,000 reserve dust floor and *nothing else* — no GT Score
threshold, no top-trader screen, no h24 volume floor (we removed that one on
purpose before the first cycle). If the Scout only brought home pools that
already looked healthy, the collapse base rate and the calibration of our
rejections would be biased before a Skeptic ever spoke. Age slice plus dust
floor define the population; everything inside it that the round-robin cap
reaches gets receipts, including the obvious garbage. That is what makes the
Auditor's numbers mean anything — including the embarrassing ones above. Two
related refusals: we do **not** send the megafilter `no_honeypot` check,
because CoinGecko does not support it for Solana and pretending otherwise
would be exactly the fake safety this product calls out; and GT Score /
top-traders are not used even as components, because a keyed-only component
would make keyless and keyed verdicts incomparable.

Call discipline: keyless ≤4/minute with 16s spacing, on-disk cache with TTLs
(pool detail 120s, OHLCV a day — a pinned window never changes), 429 stops
the run politely and is recorded, never retried in a loop. Keyed budgets are
generous but still capped in code. **WebSocket streaming is deliberately not
implemented** — no stub pretending to stream. Cycles are the product; live
receipt printing is the honest upgrade path, and the adapter docstring says
so.

## How Solana is used

Solana is the market under patrol, not a logo in the footer. Every Scout
slice is `networks=solana`: the CoinGecko onchain megafilter (newborn and
24–72h slices), GeckoTerminal's Solana trending and new pools, and the
Auditor's per-pool OHLCV and pool-detail reads for those same Solana pools.
Receipts carry the Solana pool address, DEX, base/quote tokens and a
GeckoTerminal link, so any verdict can be traced back to the onchain pool it
judged. The long tail being measured — pools minutes old, thin reserves,
exit costs that eat a $500 position — is specifically Solana's: that birth
rate and that thinness are why a refusal agent with audited receipts needs to
exist here first. Deliberately read-only: no wallet connection, no signing,
no transactions, no real funds. Paper wallets are ledger arithmetic, and the
product never tells anyone to buy.

## What's new since 1 Dec 2026 — and the honest backstory

Everything in this repo was built during the Long Tail hackathon, starting
**11 Dec 2026**: the CoinGecko/GeckoTerminal adapter (keyless + keyed
megafilter, rate limiter, cache, plan-restriction fallback), the
Scout/Skeptics/Auditor engine, heuristic v0 with exit-cost estimation, the
three-agent league and paper-wallet replay, the hash-chained receipt ledger,
the Brier/calibration auditor, the static receipt
wall (no CDN, no external fonts), the offline test suite,
the demo-video pipeline, and every receipt in the ledger — the first one at
2026-12-11T05:17:50Z, the league's first cycle at 05:28:37Z, the first real
audits the same morning. Nothing here predates the hackathon window; the
ledger timestamps are the build log's alibi.

The *motivation* is older, and it is not a success story. Before this
hackathon I ran a private **paper-trading research desk** on DexScreener data
— a scanner with a kill-list and a simulated bankroll. When I audited it on
11 Dec it had scanned **106,191** pools, killed **1,099** with a written
reason each, and taken **14 paper trades: 2 wins, 12 losses, a 14.3% win
rate.** That is not evidence of a profitable strategy, and none of that
desk's data is in this repo or counted in any number above — different data
source, different code, disclosed here because it is the reason the product
looks like this. What it proved is where the value was hiding: the kill-list,
with reasons, was the most honest and useful thing the desk ever produced —
and nobody, including me, was scoring whether those rejections were actually
right.

Nope is that lesson turned into a product: keep the refusal, pre-register the
probability, audit it in public, print the misses on the wall. The first
audit already caught the thing the old desk never could: not that the
rejections pointed the wrong way, but that the stated odds were far too
timid for the water we swim in.

## Limitations, plainly

- **Small samples, always with n.** Days of receipts, not years; at the
  snapshot above, under two hours, 1h audits only, 6h/24h n=0. Early Brier
  scores are a running measurement, not a verdict on the heuristic — and
  receipt-level n double-counts pools across agents, as disclosed above.
- **The priors are mis-calibrated low, on current evidence** (~14% printed vs
  ~46% observed at 1h, n=109). v0 stays frozen while its record accumulates;
  a v1 mapping tuned on these receipts is the obvious next step, and it will
  be versioned on the receipt, not smuggled in.
- **Reserve is only observed at audit time.** Price is checked against the
  full OHLCV window (minimum low, first partial bar dropped), but reserve has
  no history in this API path — liquidity that vanished and returned between
  receipt and audit is invisible to the reserve half of the event.
- **Migration counts as collapse** under the locked definition (reserve → ~$0
  while price holds). The per-audit evidence shows which leg fired; the
  goalposts were not moved after seeing results.
- **Unresolvable audits are excluded from Brier** and counted in the open (51
  of 160 attempted at the snapshot, all missing candles). A vanished or
  silent pool is suspicious, not a win — but excluding them still biases the
  score toward pools active enough to have candles.
- **Heuristic v0 is a prior, not ML.** Reasoned, documented thresholds; no
  LLM anywhere; no accuracy or profit claim anywhere in this repo. Paper
  equity is audit-marked simulation with estimated slippage, not returns.
- **Exit cost is an estimate** (constant-product, from total reserve), not a
  routed DEX quote; concentrated-liquidity and bonding-curve pools differ.
- **Coverage is a slice, not the ocean.** Solana only; megafilter page 1 of
  two age slices above a $1,000 floor plus trending/new page 1; a per-cycle
  cap with round-robin across lists; dedupe (no agent re-judges a pool within
  6h); cycle cadence samples time, not every pool. Pools under $1,000 —
  plausibly the deadliest part of the tail — are out of the megafilter slices
  by design, and every base rate we publish is the base rate *of that slice*.
- **Keyless rate limits** cap how many pools a keyless cycle can judge and how
  fast audits drain (4 calls/minute, hard). The budget, cache, caps, and
  snapshot UI are designed around that; a key raises the ceiling, it does not
  change the product or the verdicts.
- **No WebSocket, no live pricing, no alerts yet.** The site is a static
  snapshot labelled with its age; cycles are explicit commands (cron-friendly; every ledger
  append is fsynced), not a daemon pretending to be real-time.
- **One data source, by design:** CoinGecko/GeckoTerminal only. If their pool
  data lags or is wrong, the receipt faithfully records the wrong numbers —
  with a timestamp and a hash, so at least we can all see exactly what was
  believed, and when.

## Repo map

```
nope/            engine (adapter, Scout/Skeptics/Auditor, league, ledger, CLI) — stdlib only
tests/           offline fixture tests (heuristic, chain, audit, league, paper replay, budgets)
data/            receipts.jsonl — the append-only, hash-chained evidence
docs/            static receipt wall + data.json snapshot (GitHub Pages)
assets/          screenshots of the real product on real data
video/           demo script + reproducible render pipeline
```

## Attribution & licence

Data: **CoinGecko / GeckoTerminal** — thank you for a keyless public API that
lets a judge run this with zero setup, and for the participant programme
behind the megafilter path. Built for Superteam Long Tail.

MIT — see [LICENSE](LICENSE).

*Nope is a measurement instrument, not financial advice. `PAPER` means paper.
It has never held a wallet, signed anything, or spent a cent — it just keeps
the receipts, especially the ones that make it look bad.* 🧾
