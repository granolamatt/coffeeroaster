# Run from repo root: .venv-ml/bin/python tools/fc_model_test.py <roast-name> [...]
# Scores 10 s windows with syamaner/coffee-first-crack-detection (ONNX int8 in models/).
import json,sys,wave,numpy as np,onnxruntime as ort
from scipy.signal import resample_poly
from transformers import ASTFeatureExtractor
M='models/coffee-first-crack'
fe=ASTFeatureExtractor.from_pretrained(M)
sess=ort.InferenceSession(f'{M}/onnx/int8/model_quantized.onnx',providers=['CPUExecutionProvider'])
inp=sess.get_inputs()[0]; print('onnx input',inp.name,inp.shape,'labels',json.load(open(f'{M}/config.json'))['id2label'])
def prob(a16):
    f=fe(a16,sampling_rate=16000,return_tensors='np')['input_values'].astype(np.float32)
    lg=sess.run(None,{inp.name:f})[0][0]; e=np.exp(lg-lg.max()); return float((e/e.sum())[1])
def wav(p):
    w=wave.open(p); r=w.getframerate(); d=w.readframes(w.getnframes())
    return np.frombuffer(d,dtype='<i2').astype(np.float32)/32768, r
for s in ['first_crack_sample','no_first_crack_sample']:
    a,r=wav(f'{M}/audio_examples/{s}.wav'); print(f'sample {s}: sr={r} len={len(a)/r:.1f}s rms={np.sqrt((a**2).mean()):.4f} P(first_crack)={prob(a):.3f}')
if len(sys.argv)<2: sys.exit()
for name in sys.argv[1:]:
    j=json.load(open(f'roasts/{name}.json')); off=j['audio']['offset_s']
    raw=open(j['audio']['file'],'rb').read()[44:]
    x=np.frombuffer(raw[:len(raw)//2*2],dtype='<i2').astype(np.float32)/32768
    ev={}
    for e in j['events']: ev.setdefault(e['kind'],e['t'])
    ch=ev['CHARGE']; drop=ev['DROP']
    a=x[int((ch-off)*48000):int((drop+60-off)*48000)]
    a16=resample_poly(a,1,3).astype(np.float32)
    target=0.01
    g=target/np.sqrt((a16**2).mean())
    print(f'\n== {name} {j["meta"].get("bean")}  rms={np.sqrt((a16**2).mean()):.5f} gain-match x{g:.0f}')
    marks={k:round(v-ch) for k,v in ev.items() if k in('FCs','FCe','SCs','DROP')}
    print('   marks from charge:',marks)
    print('   t(s)  P_raw  P_gain')
    for t in range(0,int(len(a16)/16000)-10,5):
        w=a16[t*16000:(t+10)*16000]
        pr,pg=prob(w),prob(np.clip(w*g,-1,1))
        tag=' '.join(k for k,v in marks.items() if t<=v<t+10)
        if t>=marks['FCs']-180 or max(pr,pg)>0.5:
            print(f'   {t:4d}  {pr:.2f}   {pg:.2f} {"#"*int(pg*20):20} {tag}')
