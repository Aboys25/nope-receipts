#!/usr/bin/env python3
"""Build scenes.json for the Nope demo from a FROZEN snapshot.

Every number in the narration is read from <snapshot>/docs/data.json -- nothing is retyped.  Re-running on 14 Dec with a fresh
frozen snapshot updates the script, including the direction of the
calibration confession and who leads / trails the league.

Usage: python3 make_scenes.py --snapshot frozen-2026-12-11 --out scenes.json
The wifmas opening pool is pinned by receipt id (NOPE-000042/43/44): it is a
real, already-audited story in the ledger and does not change when new
cycles land.  If those receipts are ever missing, this script fails loudly
instead of inventing an opener.
"""
import argparse, json, sys
from pathlib import Path

ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()

def words(n):
    n = int(round(n))
    if n < 20: return ONES[n]
    if n < 100:
        t, r = divmod(n, 10)
        return TENS[t - 2] + (("-" + ONES[r]) if r else "")
    if n < 1000:
        h, r = divmod(n, 100)
        return ONES[h] + " hundred" + ((" " + words(r)) if r else "")
    if n < 1_000_000:
        t, r = divmod(n, 1000)
        return words(t) + " thousand" + ((" " + words(r)) if r else "")
    raise ValueError(n)

def dec(x, places=4):
    """0.3091 -> 'zero point three zero nine one' (Piper has no number TN)."""
    s = f"{x:.{places}f}"
    a, b = s.split(".")
    return words(int(a)) + " point " + " ".join(ONES[int(c)] for c in b)

def money_spoken(x):
    cents = int(round((x - int(x)) * 100))
    s = words(int(x)) + " dollars"
    if cents: s += f" and {words(cents)} cents"
    return s

class Line:
    """One narration, two renderings: digits for subtitles, words for TTS."""
    def __init__(self): self.d, self.t = [], []
    def __call__(self, text, spoken=None):
        self.d.append(text); self.t.append(spoken if spoken is not None else text); return self
    def num(self, display, spoken): return self(display, spoken)
    @property
    def display(self): return "".join(self.d)
    @property
    def tts(self): return "".join(self.t)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", required=True, help="dir containing docs/data.json")
    ap.add_argument("--out", default="scenes.json")
    ap.add_argument("--captures", default="captures", help="capture dir, relative to video/")
    a = ap.parse_args()
    snap = Path(a.snapshot)
    d = json.loads((snap / "docs/data.json").read_text())
    s = d["summary"]; by_id = {r["receipt_id"]: r for r in d["receipts"]}
    agents = {x["agent_id"]: x for x in d["agents"]}

    trio = [by_id.get(i) for i in ("NOPE-000042", "NOPE-000043", "NOPE-000044")]
    if not all(trio): sys.exit("FATAL: pinned wifmas receipts missing from snapshot; pick a new real opener by hand")
    miser_r, doorman_r, chaser_r = trio
    audit1 = miser_r["audits"]["1"]
    if not audit1 or audit1.get("status") != "resolved": sys.exit("FATAL: wifmas 1h audit not resolved")
    pool = miser_r["pool"]["name"].split(" / ")[0]
    reserve = miser_r["market"]["reserve_usd"]
    drop = audit1["evidence"]["price_drop_pct"]
    exit500 = miser_r["derived"]["exit_cost"]["500"]["impact_pct"]

    league = [agents[k] for k in ("miser", "doorman", "chaser") if agents[k]["brier"]["all"]["score"] is not None]
    league.sort(key=lambda x: x["brier"]["all"]["score"])
    lead, last = league[0], league[-1]
    ns = {x["brier"]["all"]["n"] for x in league}
    n_phrase_d = f"n={league[0]['brier']['all']['n']} each" if len(ns) == 1 else \
        ", ".join(f"{x['name']} n={x['brier']['all']['n']}" for x in league)
    n_phrase_t = f"n equals {words(league[0]['brier']['all']['n'])} each" if len(ns) == 1 else \
        ", ".join(f"{x['name']} n equals {words(x['brier']['all']['n'])}" for x in league)
    paper = last["paper"]["equity_usd"]

    # Confession, computed exactly like the UI: weighted over calibration buckets
    buckets = [b for b in s["calibration"] if b["n"]]
    n_all = sum(b["n"] for b in buckets)
    printed = sum(b["n"] * b["mean_probability"] for b in buckets) / n_all
    observed = sum(b["n"] * b["observed_rate"] for b in buckets) / n_all
    brier = s["brier"]["all"]["score"]; brier_n = s["brier"]["all"]["n"]
    if n_all != brier_n: sys.exit(f"FATAL: calibration n {n_all} != brier n {brier_n}")
    if observed - printed > 0.03: verdict = "Our priors were too low."
    elif printed - observed > 0.03: verdict = "Our priors were too high."
    else: verdict = "Close, this time — and the Auditor will keep checking."
    coin = "worse than a coin flip" if brier > 0.25 else \
           "better than a coin flip, and still nothing to brag about" if brier < 0.25 else \
           "exactly a coin flip"

    L = Line
    scenes = []
    def add(sid, line, image, zoom=(1.0, 1.06), focus=(0.5, 0.42), hold=0.25):
        scenes.append({"id": sid, "narration": line.display, "narration_tts": line.tts,
                       "image": f"{a.captures}/{image}", "zoom": list(zoom),
                       "focus": list(focus), "hold_after_s": hold})

    add("01-hook", L()("One pool. Three receipts. One hour. ")(f"{pool}: ")
        .num(f"${reserve:,.0f}", money_spoken(round(reserve)))(" of reserve. Miser: NOPE. "
        "Doorman: WATCH. Chaser: bought it, on paper. Within an hour, price fell about ")
        .num(f"{drop:.0f}%", f"{words(drop)} percent")(". None can edit the receipt."),
        "01-hook.png", (1.0, 1.08), (0.5, 0.40), 0.45)

    add("02-problem", L()("Every agent here says buy. Nope says don't. Pools arrive faster than "
        "anyone can vet them. About to enter one? How thin is it, is the "
        "volume real, can I get out?"),
        "02-hero.png", (1.06, 1.0), (0.5, 0.35))

    add("03-scout", L()("The Scout slices young Solana pools with CoinGecko's megafilter — no "
        "quality filter, so the base rate stays honest. ")
        .num(f"{s['receipts']:,}", words(s["receipts"]))(" receipts, ")
        .num(f"{s['pools_seen']:,}", words(s["pools_seen"]))(" pools."),
        "03-scout.png", (1.0, 1.06), (0.5, 0.40))

    add("04-receipt", L()("Each receipt prints its reasons: eight checks, "
        "ending at the door test. Selling ").num("$500", "five hundred dollars")
        (f" of {pool} would have moved price about ")
        .num(f"{exit500:.0f}%", f"{words(exit500)} percent")
        (". A gain means nothing if your exit is the crash. Not ML: a prior, "
         "calibrated in public."),
        "04-receipt.png", (1.0, 1.07), (0.5, 0.42))

    add("05-chain", L()("It locks a probability: price or reserve down at least ")
        .num("50%", "fifty percent")(" within ").num("1, 6, and 24", "one, six, and twenty-four")
        (" hours. Hash-chained — ").num(f"{s['chain']['records']:,}", words(s["chain"]["records"]))
        (" records, verified. Edit an old call, the chain breaks."),
        "05-chain.png", (1.0, 1.07), (0.5, 0.55))

    add("06-league", L()("Three Skeptics, published parameters, ")
        .num("$1,000", "a thousand dollars")(" paper each, fees deducted. The Miser "
        "refuses, the Doorman checks the door, the Chaser chases. At ")
        .num(n_phrase_d, n_phrase_t)(f", {lead['name']} leads, Brier ")
        .num(f"{lead['brier']['all']['score']:.4f}", dec(lead["brier"]["all"]["score"]))
        (f". {last['name']}: ")
        .num(f"{last['brier']['all']['score']:.4f}", dec(last["brier"]["all"]["score"]))
        (", ").num(f"${paper:,.2f}", money_spoken(paper))(" left. The loser stays on the board."),
        "06-league.png", (1.0, 1.06), (0.5, 0.40))

    add("07-auditor", L()("Then the Auditor returns with candles, and "
        "collects: ").num(f"{s['audits_resolved']:,}", words(s["audits_resolved"]))(" resolved, ")
        .num(f"{s['audits_unresolvable']:,}", words(s["audits_unresolvable"]))
        (" unresolvable, counted in the open. Biggest misses worst first — "
         "wrong nopes included."),
        "07-auditor.png", (1.0, 1.06), (0.5, 0.38))

    add("08-confession", L()("What the audits say about us: across ")
        .num(f"n={brier_n}", f"n equals {words(brier_n)}")(", we printed ")
        .num(f"{printed*100:.0f}%", f"{words(printed*100)} percent")(" collapse probability. It happened ")
        .num(f"{observed*100:.0f}%", f"{words(observed*100)} percent")
        (f" of the time. {verdict} Brier ").num(f"{brier:.4f}", dec(brier))
        (f": {coin}. We won't soften that. "
         "That number is the product working."),
        "08-confession.png", (1.02, 1.10), (0.5, 0.42), 0.5)

    add("09-receipts", L()("And all of it stays searchable: by pool, verdict, Skeptic, "
        "audited or not. Open any receipt for the full itemised bill — every check, the "
        "hash, the audit stamps. Wrong ones included."),
        "09-receipts.png", (1.0, 1.06), (0.5, 0.40))

    add("10-run", L()("Clone it: three commands, no key, no dependencies, no wallet. Your CoinGecko "
        "key unlocks the megafilter. Paper means paper."),
        "10-run.png", (1.0, 1.06), (0.5, 0.40))

    add("11-close", L()("The rejections were the valuable part. Nobody was scoring them. "
        "Now something is. Every agent says buy. This one keeps "
        "the receipts."),
        "11-close.png", (1.0, 1.09), (0.5, 0.40), 0.9)

    meta = {"snapshot_generated_at_utc": d["generated_at_utc"], "data_as_of_utc": d["data_as_of_utc"],
            "chain_head": s["chain"]["head_hash"], "brier_all": s["brier"]["all"],
            "printed_mean": round(printed, 4), "observed": round(observed, 4),
            "horizons_n": {k: s["brier"][k]["n"] for k in ("1", "6", "24")},
            "note": "All narration numbers read from this snapshot by make_scenes.py. Horizons with n=0 are never claimed."}
    Path(a.out).write_text(json.dumps({"_meta": meta, "scenes": scenes}, indent=2) + "\n")
    total = sum(len(x["narration"].split()) for x in scenes)
    total_tts = sum(len(x["narration_tts"].split()) for x in scenes)
    print(f"snapshot {d['generated_at_utc']}  scenes={len(scenes)} display_words={total} tts_words={total_tts} "
          f"est_voice_min@155wpm={total_tts/155:.2f}")
    for x in scenes: print(f"  {x['id']:16s} {len(x['narration_tts'].split()):3d} tts words  {x['narration']}")

if __name__ == "__main__":
    main()
