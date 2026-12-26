# Run the live listener (roaster/listen.py) over saved roasts, fed the way the server feeds it.
# Run from repo root: .venv/bin/python tools/replay_listener.py [roast-name ...]
import sys,json,csv,glob,time,numpy as np
sys.path.insert(0,'.')
from roaster.listen import Listener,RATE
names=sys.argv[1:] or [p[7:-5] for p in sorted(glob.glob('roasts/*.json'))]
for name in names:
    j=json.load(open(f'roasts/{name}.json')); a=j.get('audio')
    if not a or a.get('offset_s') is None: continue
    off=a['offset_s']; R=list(csv.DictReader(open(f'roasts/{name}.csv')))
    T=np.array([float(q['t']) for q in R]); at=lambda t:R[max(0,min(np.searchsorted(T,t,'right')-1,len(R)-1))]
    print(f'== {name} {j["meta"].get("bean")}  marks:',[(e['kind'],e['t'],e['bt']) for e in j['events'] if e['kind'] in('FCs','NOTE','DROP')])
    def alert(kind,info):
        t=info['audio_t']+off; print(f'   {kind:4s} t={t:7.1f}s BT {at(t)["bt"]} {info}')
    L=Listener(alert,threaded=False); x=np.memmap(a['file'],'<i2',mode='r',offset=44); t0=time.time(); step=1024; tick=-1
    for i in range(0,len(x),step):
        s=int((i/RATE+off))
        if s!=tick:                       # the server updates state about once a second
            tick=s; q=at(s); L.set_roast(q['state']=='roasting',float(q['bt']) if q['bt'] else None)
        L.process(x[i:i+step].tobytes())
    print(f'   {len(L.pops)} pops while armed; {len(x)/RATE:.0f} s of audio in {time.time()-t0:.0f} s')
