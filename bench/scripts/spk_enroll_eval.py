"""목소리 등록 효과: 화자마다 정답 20초를 등록했다고 치고, 나머지 말을 지금 방식(창 묶기)과 비교한다 (CAM++만, CPU, 약 2분).
"빠른" = 남은 말을 1~3초로 잘라 화자가 자주 바뀌게 섞은 것. 사용법: worker/.venv/bin/python bench/scripts/spk_enroll_eval.py"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import sys,json,time,numpy as np,soundfile as sf
sys.path.insert(0,'.')
from worker import diarize as dz
from scipy.optimize import linear_sum_assignment
dz.load_encoder('data/worker/models/ecapa'); rng=np.random.default_rng(0); SR=16000
def load(p):
    a,r=sf.read(p,dtype='float32'); assert r==SR; return a if a.ndim==1 else a.mean(1)
def wins(reg,tot,W,H):
    dz.WIN,dz.HOP=W,H; return dz._windows(reg,tot)
def lab(words,w,L):
    c=np.array([(s+e)/2 for s,e in w]); return np.array([L[np.argmin(np.abs(c-(x['start']+x['end'])/2))] for x in words])
def vit(S,w,pen):
    n,k=S.shape; D=S[0].copy(); B=np.zeros((n,k),int)
    for i in range(1,n):
        gap=w[i][0]-w[i-1][1]; p=pen if gap<0.3 else pen*.4
        T=D[None,:]-p*(1-np.eye(k)); B[i]=T.argmax(1); D=T.max(1)+S[i]
    o=[D.argmax()]
    for i in range(n-1,0,-1): o.append(B[i][o[-1]])
    return np.array(o[::-1])
def acc_h(h,t):
    H=np.unique(h);R=np.unique(t);m=np.array([[((h==a)&(t==b)).sum() for b in R] for a in H]);r,c=linear_sum_assignment(-m);return m[r,c].sum()/len(t)
tot={}
def add(k,n,**v):
    for a,b in v.items(): tot.setdefault(k,{}).setdefault(a,[]).append((b,n))
t0=time.time()
for name in ['conv','dev5','hold7','test6','lte6']:
    ref=json.load(open(f'bench/results/testset/{name}.json')); ref=ref if isinstance(ref,list) else ref.get('turns') or ref.get('lines')
    cw=[w for w in json.load(open(f'bench/results/diar/cache_campp/{name}.json'))['words']]
    clean=load(f'bench/results/testset/{name}.wav'); far=load(f'bench/results/diar/{name}_far.wav')
    spk=sorted({t['speaker'] for t in ref}); used={}
    for s in spk:
        g=0;used[s]=[]
        for t in ref:
            if t['speaker']==s and g<20: 
                e=min(t['end'],t['start']+20-g); used[s].append((t['start'],e)); g+=e-t['start']
    def enroll(a): 
        C=[]
        for s in spk:
            w=wins(used[s],len(a)/SR,2.0,1.0); C.append(dz._embed(a,w).mean(0))
        C=np.stack(C); return C/np.linalg.norm(C,axis=1,keepdims=True)
    inU=lambda m:any(a<=m<=b for u in used.values() for a,b in u)
    rest=[t for t in ref if not inU((t['start']+t['end'])/2) and not inU(t['start']+.1) and len(spk)>1]
    # 빠른 대화 흉내: 남은 말을 1~3초로 잘라 화자가 자주 바뀌게 섞는다
    pc=[]
    for t in rest:
        x=t['start']
        while x+1.0<=t['end']:
            d=min(rng.uniform(1,3),t['end']-x); pc.append((x,x+d,t['speaker'])); x+=d
    pc=[pc[i] for i in rng.permutation(len(pc))]
    for mode in ('보통','빠른'):
        if mode=='보통':
            ws=[(w,next((t['speaker'] for t in ref if t['start']<=(w['start']+w['end'])/2<=t['end']),None)) for w in cw]
            ws=[(w,s) for w,s in ws if s is not None]; A={'가까이':clean,'멀리':far}
            ev=np.array([not inU((w['start']+w['end'])/2) for w,_ in ws])
        else:
            ws=[];o=0;ix=[]
            for a,b,s in pc:
                for q in np.arange(0,b-a-.05,.4): ws.append(({'start':o+q,'end':min(o+q+.4,o+b-a),'word':'x','d':b-a},s))
                ix.append((int(float(a)*SR),int(float(b)*SR))); o+=float(b)-float(a)
            A={k:np.concatenate([v[i:j] for i,j in ix]) for k,v in (('가까이',clean),('멀리',far))}; ev=np.ones(len(ws),bool)
        if ev.sum()<20: continue
        W=[w for w,_ in ws]; T=np.array([spk.index(s) for _,s in ws]); n=int(ev.sum())
        for cond,a in A.items():
            k=(mode,cond); reg=dz._speech_regions(W)
            w2=wins(reg,len(a)/SR,2.0,1.0); E2=dz._embed(a,w2); v=dz._voices(E2,dz.THRESHOLD); h=lab(W,w2,v)
            g=dz.merge_voices(*dz._voice_stats(E2,v),len(spk))[v]
            add(k,n,지금_자동=acc_h(h[ev],T[ev]),지금_인원=acc_h(lab(W,w2,g)[ev],T[ev]),자동인원차=abs(len(set(v))-len(spk)))
            w1=wins(reg,len(a)/SR,1.5,.5); E1=dz._embed(a,w1)
            for en,ea in (('같은소리',a if mode=='보통' else (clean if cond=='가까이' else far)),('등록은가까이',clean)):
                if cond=='가까이' and en!='같은소리': continue
                C=enroll(ea); S2=E2@C.T; add(k,n,**{f'등록_{en}_단순':(lab(W,w2,S2.argmax(1))[ev]==T[ev]).mean()})
                S=E1@C.T
                for pen in (.2,.5): 
                    L=lab(W,w1,vit(S,w1,pen)); add(k,n,**{f'등록_{en}_앞뒤{pen}':(L[ev]==T[ev]).mean()})
                so=np.sort(S,1); mg=lab(W,w1,so[:,-1]-so[:,-2]); L=lab(W,w1,vit(S,w1,.2)); ok=(mg>=.08)&ev
                add(k,n,**{f'등록_{en}_확실비율':ok.sum()/n,f'등록_{en}_확실정확':(L[ok]==T[ok]).mean() if ok.any() else 0})
for k,v in tot.items():
    print(k); [print('   %-24s %.3f'%(a,sum(x*n for x,n in b)/sum(n for _,n in b))) for a,b in v.items()]
print('걸린 초',round(time.time()-t0,1))
