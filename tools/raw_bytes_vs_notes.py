# Exploratory analysis from 2026-11-14 roasts. Run from repo root with python3 (needs numpy).
import json,glob,collections
notes=[]
for f in sorted(glob.glob('roasts/*.json')):
    j=json.load(open(f))
    notes+=[j['started']+e['t'] for e in j['events'] if e['kind']=='NOTE']
t0=min(notes)-900
frames=[]
for line in open('logs/raw-20261114.log'):
    p=line.split()
    if len(p)!=3 or len(p[1])!=128 or len(p[2])!=128: continue
    t=float(p[0])
    if t<t0: continue
    frames.append((t,bytes.fromhex(p[1])+bytes.fromhex(p[2])))
print('frames',len(frames),'notes',[round(n-notes[0]) for n in notes])
# For each byte, list change times (value transitions), skip bytes that change very often
for i in range(128):
    ch=[];prev=None
    for t,b in frames:
        v=b[i]
        if prev is not None and v!=prev: ch.append((t,prev,v))
        prev=v
    if 0<len(ch)<=60:
        near=[c for c in ch if any(-60<n-c[0]<10 for n in notes)]
        print(f"byte {'s1' if i<64 else 's2'}[{i%64}] changes={len(ch)} near_notes={len(near)}",
              [(round(c[0]-notes[0]),hex(c[1]),hex(c[2])) for c in ch][:24])
