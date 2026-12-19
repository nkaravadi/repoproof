"""The task-specific script that ran the three Django examples in this
folder. It sends the included package to SubQ Savant under your key and
checks every returned quote against the real line. The product paths in
repoproof.py are the supported ones.
"""
import json, os, sys, time
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from repoproof import repo_files, build_corpus
from subq_client import savant_chat
name=sys.argv[1]; task=Path(sys.argv[2]).read_text()
repo=ROOT/"work/django-pristine"
files=repo_files(repo,["*.py"])
corpus=build_corpus(repo,files)
prompt=f"""You are RepoProof's whole-repo analysis engine. Below is the ENTIRE django/ package of Django 5.1.4 ({len(files)} Python files, line-numbered) in ONE request. Do not assume retrieval; use the whole corpus.

TASK:
{task}

OUTPUT: ONLY a JSON object, no markdown fences:
{{"sites":[{{"file":"relative/path.py","line":123,"quote":"exact substring of that line","kind":"...","verdict":"...","action":"..."}}],"excluded":[{{"file":"...","line":1,"quote":"exact substring","reason":"why this grep hit must NOT change / is safe"}}],"summary":"2-3 sentences"}}
Rules: every site/excluded quote MUST be an exact substring of the cited line in the corpus. Be exhaustive within the task scope: definitions, calls, string references, settings, imports, indirect uses. Compact JSON, short action strings. If a category has zero sites, say so in summary, do not invent.

CORPUS:
{corpus}
"""
print(f"{name}: {len(files)} files, prompt chars {len(prompt)}",flush=True)
t=time.time()
content,usage=savant_chat(prompt,timeout=1800,max_tokens=32000)
out=Path(__file__).parent/name; out.mkdir(exist_ok=True)
(out/"savant-raw.txt").write_text(content)
# parse json (strip fences)
txt=content.strip()
if txt.startswith("```"): txt=txt.split("\n",1)[1].rsplit("```",1)[0]
try: data=json.loads(txt)
except Exception as e:
    data={"parse_error":str(e),"sites":[],"excluded":[]}
# verify citations
def verify(items):
    ok=[];bad=[]
    for s in items:
        p=repo/s.get("file","")
        try: lines=p.read_text(errors="replace").splitlines(); line=lines[s["line"]-1]
        except Exception: bad.append(s); continue
        (ok if s.get("quote","") in line and s.get("quote") else bad).append(s)
    return ok,bad
sites_ok,sites_bad=verify(data.get("sites",[]))
ex_ok,ex_bad=verify(data.get("excluded",[]))
result={"example":name,"files":len(files),"usage":usage,
 "sites_enumerated":len(data.get("sites",[])),"sites_verified":len(sites_ok),"sites_rejected":sites_bad,
 "excluded_enumerated":len(data.get("excluded",[])),"excluded_verified":len(ex_ok),"excluded_rejected":ex_bad,
 "summary":data.get("summary",""),"sites":sites_ok,"excluded":ex_ok}
(out/"savant-sites.json").write_text(json.dumps(result,indent=1))
print(json.dumps({k:result[k] for k in ("example","usage","sites_enumerated","sites_verified","excluded_enumerated","excluded_verified")},indent=1))
print("rejected sites:",sites_bad[:5]); print("summary:",result["summary"])
