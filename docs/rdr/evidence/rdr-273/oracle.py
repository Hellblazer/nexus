# SPDX-License-Identifier: AGPL-3.0-or-later
import json,random,sys,time,collections,jedi
from concurrent.futures import ProcessPoolExecutor
S=sys.argv[1]; refs=json.load(open(S+'/refs.json')); random.seed(7)
proj=jedi.Project('.',added_sys_path=['src'],smart_sys_path=False)
def one(r):
    f,l,c,n,k,how,t=r
    try:
        d=jedi.Script(path=f,project=proj).goto(l,c-1,follow_imports=True)
        return r,[((x.full_name or '').replace('__main__',f[4:-3].replace('/','.').removesuffix('.__init__'),1) if (x.full_name or '').startswith('__main__') else x.full_name,x.type) for x in d]
    except Exception as e: return r,None
if __name__=='__main__':
    t0=time.time(); ex=[r for r in refs if r[4]=='exact']; un=[r for r in refs if r[4] in('unknown:many-defs','unknown:one-def')]
    A=random.sample(ex,150);B=random.sample(un,100)
    with ProcessPoolExecutor(3) as p: R=list(p.map(one,A+B,chunksize=10))
    c=collections.Counter();bad=[]
    for r,d in R[:150]:
        full='.'.join(r[6])
        if not d: c['oracle silent']+=1
        elif any(x==full or (x and x.split('.')[-1]==r[3] and x.split('.')[-2:]==full.split('.')[-2:]) for x,_ in d): c['agree']+=1
        else: c['disagree']+=1; bad.append((r[0],r[1],r[5],full,d[:2]))
    print('exact:',dict(c)); [print('  ',b) for b in bad[:8]]
    c=collections.Counter()
    for r,d in R[150:]:
        full=d and d[0][0]
        c[r[4]+(' -> silent' if not full else ' -> in repo' if full.startswith('nexus') else ' -> external')]+=1
    print(dict(c),'%.0fs'%(time.time()-t0))
