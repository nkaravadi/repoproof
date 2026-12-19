import hashlib, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import search_floor as sf, repoproof as rp

class ResumeAndStops(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.repo=Path(self.tmp.name)
        (self.repo/"a.py").write_text("def old_name():\n    return 1\n")
        (self.repo/"g.rst").write_text("In 2.6.3 and lower, old_name() was sync.\n")
        self.files=[self.repo/"a.py",self.repo/"g.rst"]
        self.ledger=sf.build_ledger(self.repo,self.files,{"old_name":"new_name"})
    def tearDown(self): self.tmp.cleanup()
    def test_uncertain_not_reasked(self):
        calls=[]
        cls={e["id"]:{"verdict":"uncertain","reason":"policy"} for e in self.ledger if e["kind"]=="exact"}
        r=sf.reconcile(self.ledger,[],[],cls,lambda m,n: calls.append(m) or {},max_rounds=2)
        self.assertEqual(calls,[]); self.assertTrue(r["refused"])
    def test_resume_zero_calls_and_changed_file_refused(self):
        ids={e["file"]:e["id"] for e in self.ledger if e["kind"]=="exact"}
        ev={"repo":str(self.repo),"request":{"repo":str(self.repo)},
          "sites":[{"file":"a.py","line":1,"kind":"definition","old_text":"def old_name","new_text":"def new_name","ledger_id":ids["a.py"],"id":"s0001"}],
          "excluded":[],"rejected":[],"failed":[{"type":"ledger_refused","reason":"x"}],
          "critique":{"verdict":"fail","rounds":[],"unresolved":[{"type":"uncertain","file":"g.rst","line":1,"ledger_id":ids["g.rst"]}]},
          "critique_requested_rounds":2,"preset_mode":"apply","test_cmd":None,
          "corpus":{"files":[{"path":f.name,"sha256":hashlib.sha256(f.read_bytes()).hexdigest()} for f in self.files]},
          "search_floor":{"ledger":self.ledger,"classifications":{ids["a.py"]:{"verdict":"in","reason":""}},"uncovered":[ids["g.rst"]]}}
        f={"unresolved":[{"ledger_id":ids["g.rst"],"where":"g.rst:1","detail":"old-version"}]}
        out,why=rp._resume_with_decisions(ev,f,{ids["g.rst"]:"keep"},"keep")
        self.assertIsNone(why); self.assertEqual(out["resume"]["model_calls"],0)
        self.assertEqual(out["critique"]["verdict"],"user_resolved")
        self.assertTrue(out["gates"]["can_apply"])
        (self.repo/"a.py").write_text("def old_name():\n    return 2\n")
        out,why=rp._resume_with_decisions(ev,f,{ids["g.rst"]:"keep"},"keep")
        self.assertIsNone(out); self.assertIn("changed",why)
    def test_default_caps(self):
        self.assertEqual(rp.DEFAULT_CRITIQUE_ROUNDS, 5)
if __name__=="__main__": unittest.main()
