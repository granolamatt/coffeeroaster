# Exploratory analysis from 2026-11-14 roasts. Run from repo root with python3 (needs numpy).
import json,glob,numpy as np
r=48000
def load(path):
    d=open(path,'rb').read()[44:]; d=d[:len(d)//2*2]
    return np.frombuffer(d,dtype='<i2').astype(np.float32)
for f in sorted(glob.glob('roasts/*.json')):
    j=json.load(open(f)); off=j['audio']['offset_s']; x=load(j['audio']['file'])
    print('==',j['name'],'len',round(len(x)/r),'s')
    # band energy ratio at 2388Hz in 0.25 s windows
    win=r//4; nwin=len(x)//win
    seg=x[:nwin*win].reshape(nwin,win)*np.hanning(win)
    sp=np.abs(np.fft.rfft(seg,axis=1)); fr=np.fft.rfftfreq(win,1/r)
    tone=sp[:,(fr>2370)&(fr<2410)].max(1); ref=np.median(sp[:,(fr>1500)&(fr<3500)],axis=1)
    ratio=tone/ref
    hot=np.where(ratio>15)[0]
    # group into bursts
    bursts=[];
    for h in hot:
        t=h*0.25+off
        if bursts and t-bursts[-1][1]<=1.0: bursts[-1][1]=t
        else: bursts.append([t,t])
    print(' 2388Hz bursts (log t start-end):',[(round(a),round(b-a+0.25,1)) for a,b in bursts][:40])
    print(' notes:',[round(e['t']) for e in j['events'] if e['kind']=='NOTE'])
    # pop-like transients: 10ms peak vs local 1s median
    blk=r//100; nb=len(x)//blk
    pk=np.abs(x[:nb*blk].reshape(nb,blk)).max(1)
    med=np.array([np.median(pk[max(0,i-50):i+50]) for i in range(0,nb,10)]).repeat(10)[:nb]
    pops=np.where(pk>6*med+50)[0]*0.01+off
    def cnt(a,b): return int(((pops>=a)&(pops<b)).sum())
    ev={e['kind']:e['t'] for e in j['events']}
    ch=ev['CHARGE']; fc=ev['FCs']; dr=[e['t'] for e in j['events'] if e['kind']=='DROP'][0]
    print(' transients per 30s from charge:',[(round(t-ch),cnt(t,t+30)) for t in np.arange(ch,dr+60,30)])
    print(' FCs', round(fc-ch),'FCe',round(ev['FCe']-ch), 'SCs', round(ev['SCs']-ch) if 'SCs' in ev else None,'DROP',round(dr-ch))
