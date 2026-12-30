# What would the profile advisor have said? Runs every saved roast against every target.
# Run from repo root: .venv/bin/python tools/replay_advisor.py [-v]
import sys; from pathlib import Path
sys.path.insert(0,'.')
from roaster.profile import load,Advisor
P=[p for p in (load(Path('roasts'),f.stem) for f in sorted(Path('roasts').glob('*.json'))) if p]
for tg in P:
    for lv in P:
        a=Advisor(tg); last=None; log=[]; errs=[]
        for t in range(lv.length+1):
            s=a.update(t,lv.bt[t])
            if not s or s.get('over'): break
            if not s['settling']: errs.append(s['err'])
            if (s['p'],s['f'])!=last: last=(s['p'],s['f']); log.append(f"{t}s P{s['p']} F{s['f']} ({s['err']:+.0f})")
        print(f"target {tg.name} live {lv.name}: {len(log)} suggestions, error {min(errs):+.0f}..{max(errs):+.0f}")
        if '-v' in sys.argv or tg is lv: print('    ',' | '.join(log))
