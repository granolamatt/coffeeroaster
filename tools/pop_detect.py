# Find crack pops: sharp clicks well above the running tumble level, in 3-6 kHz AND 6-10 kHz at once.
# Run from repo root: .venv-ml/bin/python tools/pop_detect.py <roast-name> [ratio]
import sys,json,csv,numpy as np
from scipy.signal import butter,sosfilt,find_peaks
name=sys.argv[1]; K=float(sys.argv[2]) if len(sys.argv)>2 else 4.0; r=48000
j=json.load(open(f'roasts/{name}.json')); off=j['audio']['offset_s']
x=np.fromfile(j['audio']['file'],'<i2',offset=44).astype(np.float32)/32768
R=list(csv.DictReader(open(f'roasts/{name}.csv'))); T=np.array([float(q['t']) for q in R]); BT=np.array([float(q['bt'] or 'nan') for q in R])
E=[(e['t'],e['kind']) for e in j['events']]
ch=[t for t,k in E if k=='CHARGE'][0]; drop=[t for t,k in E if k=='DROP'][-1]
t0=ch+30; x=x[int((t0-off)*r):int((drop-off)*r)]
def ratio(lo,hi):
    g=sosfilt(butter(4,(lo,hi),'band',fs=r,output='sos'),x); n=len(g)//48
    e=np.abs(g[:n*48]).reshape(-1,48).max(1); out=np.empty(n)
    for i in range(0,n,1000):              # level = median of the previous 10 s only (works live)
        out[i:i+1000]=e[i:i+1000]/np.median(e[max(0,i-10000):max(i,1000)])
    return out
a,b=ratio(3000,6000),ratio(6000,10000)
b3=np.maximum.reduce([np.roll(b,-1),b,np.roll(b,1)]); s=np.minimum(a,b3)
pk,_=find_peaks(s,height=K,distance=50); tp=t0+pk/1000
if __name__=='__main__':
    print(name,f'ratio>{K}: {len(pk)} pops, charge+30s to drop ({(drop-t0)/60:.1f} min)')
    for t in np.arange(t0,drop,30):
        m=(tp>=t)&(tp<t+30); mk=' '.join(k for tt,k in E if t<=tt<t+30)
        print(f'{t:6.0f} BT {np.interp(t,T,BT):5.1f} {m.sum():3d} {"#"*min(m.sum(),60)} {mk}')
    print('first 25 pops (t, BT, x level):',[(round(float(t),1),round(float(np.interp(t,T,BT)),1),round(float(s[k]))) for t,k in list(zip(tp,pk))[:25]])
