# Exploratory analysis from 2026-11-14 roasts. Run from repo root with python3 (needs numpy).
import json,wave,numpy as np
r=48000
def load(p):
    d=open(p,'rb').read()[44:]; return np.frombuffer(d[:len(d)//2*2],dtype='<i2').astype(np.float64)
def save(p,y):
    with wave.open(p,'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(r); w.writeframes(y.astype('<i2').tobytes())
def boost(y):
    y=y-y.mean()
    g=0.3*32767/np.percentile(np.abs(y),99.9)          # loud but leave room for pops
    y=y*g
    return np.tanh(y/32767)*32767*0.98, 20*np.log10(g)  # soft-limit instead of clipping
for name,label in [('20261114-223900','colombian'),('20261114-230417','espresso')]:
    j=json.load(open(f'roasts/{name}.json')); off=j['audio']['offset_s']; x=load(j['audio']['file'])
    ev={}
    for e in j['events']: ev.setdefault(e['kind'],e['t'])
    a,b=ev['FCs']-20,ev['FCs']+70
    seg=x[int((a-off)*r):int((b-off)*r)]
    y,g=boost(seg); save(f'audio/clips/{label}-fc.wav',y)
    X=np.fft.rfft(seg); f=np.fft.rfftfreq(len(seg),1/r); X[f<1500]=0; h=np.fft.irfft(X,len(seg))
    y2,g2=boost(h); save(f'audio/clips/{label}-fc-filtered.wav',y2)
    print(f"{label}: clip starts 20 s before your FC mark (charge+{a-ev['CHARGE']:.0f}s), 90 s long; boost {g:.0f} dB / filtered {g2:.0f} dB")
