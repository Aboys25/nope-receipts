"""League + paper wallet + transport-command tests (offline)."""
import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from nope.agents import AGENT_BY_ID, agent_components, agent_probabilities, agent_verdict, paper_wallet
from nope.config import Config
from nope.adapter import Adapter, RateLimited

def core(points=5):
    from nope.heuristic import COMPONENT_SPEC
    return {c["id"]: {"id":c["id"],"label":c["label"],"points":min(points,c["max_points"]),
            "max_points":c["max_points"],"evidence":"e","fired":False} for c in COMPONENT_SPEC}

class TestAgents(unittest.TestCase):
    def test_weights_sum_100_and_differ(self):
        for a in AGENT_BY_ID.values(): self.assertEqual(sum(a["weights"].values()),100)
        m=agent_components(AGENT_BY_ID["miser"],core()); c=agent_components(AGENT_BY_ID["chaser"],core())
        self.assertNotEqual(m["momentum_exhaustion"]["max_points"],c["momentum_exhaustion"]["max_points"])
        self.assertEqual(m["churn"]["evidence"],c["churn"]["evidence"])
    def test_doorman_hard_rules(self):
        d=AGENT_BY_ID["doorman"]
        v,h=agent_verdict(d,10,{"exit_cost":{"500":{"impact_pct":30}}}); self.assertEqual(v,"NOPE"); self.assertTrue(h)
        v,h=agent_verdict(d,10,{"exit_cost":{"500":{"impact_pct":15}}}); self.assertEqual(v,"WATCH"); self.assertTrue(h)
        v,h=agent_verdict(d,10,{"exit_cost":{"500":{"impact_pct":2}}}); self.assertEqual((v,h),("PAPER",None))
    def test_probability_shifts_and_monotone(self):
        m=agent_probabilities(AGENT_BY_ID["miser"],50); c=agent_probabilities(AGENT_BY_ID["chaser"],50)
        self.assertGreater(m["24"],c["24"])
        for p in (m,c): self.assertLessEqual(p["1"],p["6"]); self.assertLessEqual(p["6"],p["24"])

def verdict(rid,when,price=1.0,reserve=100000,agent="chaser"):
    return {"receipt_id":rid,"agent_id":agent,"verdict":"PAPER","fetched_at_utc":when,
            "pool":{"name":"X / SOL","address":rid},"market":{"price_usd":price,"reserve_usd":reserve}}
def audit(h,outcome,when,price,reserve=100000):
    return {"horizon_hours":h,"outcome":outcome,"status":"resolved" if outcome is not None else "unresolvable",
            "audited_at_utc":when,"evidence":{"price_at_audit":price,"price_at_check":price,"reserve_at_audit":reserve}}

class TestPaper(unittest.TestCase):
    def test_replay_exact_and_reproducible(self):
        v=[verdict("NOPE-1","2026-12-11T00:00:00Z")]
        am={"NOPE-1":{"24":audit(24,False,"2026-12-12T00:00:00Z",2.0)}}
        w1=paper_wallet(AGENT_BY_ID["chaser"],v,am); w2=paper_wallet(AGENT_BY_ID["chaser"],v,am)
        self.assertEqual(w1,w2)  # rebuild from same ledger, to the cent
        slip=50/(50000+50); units=50*(1-slip)*0.99; gross=units*2; so=gross/(50000+gross)
        self.assertEqual(w1["positions"][0]["pnl_usd"],round(gross*(1-so)*0.99-50,2))
        self.assertEqual(w1["closed_positions"],1)
    def test_6h_collapse_exit_and_stuck_and_cap(self):
        v=[verdict("A","2026-12-11T00:00:00Z"),verdict("B","2026-12-11T01:00:00Z")]
        am={"A":{"6":audit(6,True,"2026-12-11T06:00:00Z",0.4),"24":audit(24,True,"2026-12-12T00:00:00Z",0.1)},
            "B":{"24":audit(24,None,"2026-12-12T01:00:00Z",None)}}
        w=paper_wallet(AGENT_BY_ID["chaser"],v,am)
        self.assertEqual(w["positions"][0]["close_horizon_hours"],6)
        self.assertEqual(w["positions"][1]["status"],"stuck_unresolvable")
        many=[verdict(f"P{i}",f"2026-12-11T{i:02d}:00:00Z") for i in range(12)]
        w=paper_wallet(AGENT_BY_ID["chaser"],many,{})
        self.assertEqual((w["open_positions"],w["skipped_positions"]),(10,2))
        self.assertEqual(w["positions"][0]["mark_source"],"cost_no_audit_yet")

    def test_drained_pool_proceeds_never_negative(self):
        # Regression, 11 Dec 2026: additive (1 - fee - slip) paid out a
        # negative amount when the audit reserve was nearly zero (four
        # real positions, e.g. -$0.37 on a $25 position). Fee and
        # slippage compound; a drained pool pays roughly zero.
        v=[verdict("D","2026-12-11T00:00:00Z",price=1.0,reserve=2000,agent="miser")]
        am={"D":{"6":audit(6,True,"2026-12-11T06:00:00Z",0.9,reserve=0.01)}}
        w=paper_wallet(AGENT_BY_ID["miser"],v,am); p=w["positions"][0]
        self.assertEqual(p["status"],"closed")
        self.assertGreaterEqual(p["proceeds_usd"],0.0)
        self.assertGreaterEqual(p["pnl_usd"],-25.0)  # cannot lose more than the position
        self.assertGreaterEqual(w["cash_usd"],0.0)

class TestTransportCmd(unittest.TestCase):
    def test_envelope_and_429_and_budget(self):
        tmp=tempfile.mkdtemp(); script=os.path.join(tmp,"t.py")
        open(script,"w").write(
          "import json,sys\n"
          "p=sys.argv[1]\n"
          "print(json.dumps({'status':429 if 'boom' in p else 200,'body':{'data':[],'path':p}}))\n")
        cfg=Config(root=tmp,transport_cmd=f"{sys.executable} {script}")
        self.assertEqual(cfg.mode,"pro"); self.assertEqual(cfg.get_max_calls_per_minute(),60)
        a=Adapter(cfg,sleeper=lambda s:None)
        payload,_,_=a.fetch_trending_pools("pro","solana")
        self.assertTrue(payload["path"].startswith("/api/v3/onchain/networks/solana/trending_pools?"))
        with self.assertRaises(RateLimited): a.fetch("pro","/boom")
if __name__=="__main__": unittest.main()
