"""Checks a hand-written intent test set before it is committed: counts per
capability, argument keys, apps against the test config, and no line that
already appears (case, spacing and end punctuation ignored) in any other file
of intent/data (*.jsonl test/dev sets, *.tsv training data).
Usage: python3 -I tools/check_intent_test_set.py <test set> <intent/data dir>"""
import json,sys,collections,pathlib,re
p,d=pathlib.Path(sys.argv[1]),pathlib.Path(sys.argv[2])
rows=[json.loads(l) for l in open(p) if l.strip()]
apps=set(json.load(open(d/"test2-config.json"))["apps"])
keys={"apps.open":{"app"},"files.open":{"query"},"files.find":{"query"},"music.play":{"query"},"media.control":{"action"},"volume.control":{"action"},"system.lock":set(),"time.now":set(),"timer.set":{"minutes","label"},"memory.save":{"text"},"docs.create":{"title","format","text"}}
c=collections.Counter(r.get("capability","chat") for r in rows)
print("rows",len(rows),"actions",sum(r["route"]=="action" for r in rows),"chat",c["chat"]); print(sorted(c.items()))
bad=[r["text"] for r in rows if r["route"]=="action" and set(r["args"])!=keys[r["capability"]]]
badapp=[r["args"].get("app") for r in rows if r.get("capability")=="apps.open" and r["args"].get("app") not in apps]
n=lambda t:re.sub(r"\s+"," ",t.lower().strip(" .,!?"))
mine=collections.Counter(n(r["text"]) for r in rows); dup=[t for t,k in mine.items() if k>1]
seen={}
for f in sorted(d.iterdir()):
  if f.resolve()==p.resolve(): continue
  if f.suffix==".jsonl":
    for l in open(f,encoding="utf-8"):
      if l.strip(): seen.setdefault(n(json.loads(l)["text"]),f.name)
  elif f.suffix==".tsv":
    for l in open(f,encoding="utf-8"): parts=l.split("\t"); seen.setdefault(n(parts[1] if len(parts)>1 else parts[0]),f.name)
ov={t:seen[t] for t in mine if t in seen}
print("lines compared against:",len(seen)); print("bad arg keys:",bad); print("apps not in config:",badapp); print("duplicates inside:",dup); print("overlap with existing data:",ov)
sys.exit(1 if (bad or badapp or dup or ov) else 0)
