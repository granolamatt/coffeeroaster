# Exploratory analysis from 2026-11-14 roasts. Run from repo root with python3 (needs numpy).
import json,numpy as np
r=48000
def load(p):
    d=open(p,'rb').read()[44:]; return np.frombuffer(d[:len(d)//2*2],dtype='<i2').astype(np.float32)
def hp_env(x,fc=1500,chunk=r*60):
    # high-pass in chunks, 1 ms peak envelope
    out=[]
    for i in range(0,len(x),chunk):
        y=x[i:i+chunk]; X=np.fft.rfft(y); f=np.fft.rfftfreq(len(y),1/r); X[f<fc]=0
        y=np.fft.irfft(X,len(y)); b=r//1000; n=len(y)//b
        out.append(np.abs(y[:n*b]).reshape(n,b).max(1))
    return np.concatenate(out)
for name in ['20261114-223900','20261114-230417']:
    j=json.load(open(f'roasts/{name}.json')); off=j['audio']['offset_s']; x=load(j['audio']['file'])
    ev={}
    for e in j['events']: ev.setdefault(e['kind'],e['t'])
    ch,fc,dr=ev['CHARGE'],ev['FCs'],ev['DROP']
    env=hp_env(x)                      # index = ms since audio start
    tms=lambda t:int((t-off)*1000)
    base=np.median(env[tms(ch+60):tms(dr)])
    hit=env>8*base
    # bursts: merge hits within 40 ms
    idx=np.where(hit)[0]; bursts=[]
    for i in idx:
        if bursts and i-bursts[-1][1]<=40: bursts[-1][1]=i; bursts[-1][2]=max(bursts[-1][2],env[i])
        else: bursts.append([i,i,env[i]])
    bt=np.array([b[0] for b in bursts])/1000+off; bd=np.array([b[1]-b[0]+1 for b in bursts]); bs=np.array([b[2] for b in bursts])/base
    # drum period from autocorr of burst train during pre-FC roasting
    m=(bt>ch+60)&(bt<fc-20)
    train=np.zeros(int((fc-20-(ch+60))*100)+1)
    train[((bt[m]-(ch+60))*100).astype(int)]=1
    ac=np.correlate(train,train,'full')[len(train)-1:]
    lag=np.arange(len(ac))/100
    sel=(lag>0.4)&(lag<2.0)
    T=lag[sel][np.argmax(ac[sel])] if m.sum()>5 else None
    print(f'== {name}  baseline={base:.1f}  bursts={len(bt)}  pre-FC drum period≈{T}s (pre-FC bursts {m.sum()})')
    if T:
        # periodic = another burst at ±T (±60ms) or ±2T
        def per(t):
            return any(np.any(np.abs(bt-(t+k*T))<0.06) for k in (-2,-1,1,2))
        isper=np.array([per(t) for t in bt])
    else: isper=np.zeros(len(bt),bool)
    marks={e['kind']:e['t'] for e in j['events'] if e['kind'] in ('FCs','FCe','SCs','DROP')}
    print('   marks (from charge):',{k:round(v-ch) for k,v in marks.items()})
    print('   per 20s from charge:  total / periodic(squeak) / APERIODIC(pop?)  [median dur ms of aperiodic]')
    for t in np.arange(ch+ (fc-ch-200), dr+60, 20):
        w=(bt>=t)&(bt<t+20)
        a=w&~isper
        tag=' '.join(k for k,v in marks.items() if t<=v<t+20)
        print(f'   {round(t-ch):5d}s  {w.sum():4d} {int((w&isper).sum()):4d} {int(a.sum()):4d}  [{int(np.median(bd[a])) if a.any() else "-"}] {tag}')
