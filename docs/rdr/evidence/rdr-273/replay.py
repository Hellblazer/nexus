# SPDX-License-Identifier: AGPL-3.0-or-later
import subprocess,sys,time,collections,json,statistics as st
sys.path.insert(0,sys.argv[1]); from facts import facts
g=lambda *a:subprocess.check_output(['git',*a],text=True)
N=int(sys.argv[2]); cs=[l.split() for l in g('log','--no-merges',f'-{N}','--format=%H %P','--','src/**/*.py').splitlines()]; cs=[(c[0],c[1]) for c in cs if len(c)>1]
cache={}; tx=0
p=subprocess.Popen(['git','cat-file','--batch'],stdin=-1,stdout=-1)
def blob(h):
    p.stdin.write((h+'\n').encode());p.stdin.flush(); n=int(p.stdout.readline().split()[2]); d=p.stdout.read(n);p.stdout.read(1); return d.decode()
def tree(c):
    out={}
    for l in g('ls-tree','-r',c,'src').splitlines():
        m,f=l.split('\t'); h=m.split()[2]
        if f.endswith('.py'):
            out[f]=h
            if (f,h) not in cache: cache[(f,h)]=facts(f,blob(h))
    return out
def resolve(T):
    S=set();I={};BS=collections.defaultdict(list);names=collections.Counter()
    X={f:cache[(f,h)] for f,h in T.items()}
    for x in X.values():
        for q,n,*_ in x['syms']: S.add((x['mod'],q)); names[n]+=1
        for a,m,n in x['imps']: I[(x['mod'],a)]=(m,n)
        for q,m,n in x['bases']: BS[(x['mod'],q)].append((m,n))
    mods={x['mod'] for x in X.values()}; memo={}
    def res(m,q,d=0):
        if d>6 or not q: return None
        k=(m,q)
        if k in S: return k
        if d==0 and k in memo: return memo[k]
        r0=None; h,_,r=q.partition('.')
        if m+'.'+h in mods and r: r0=res(m+'.'+h,r,d+1)
        if not r0 and (m,h) in I:
            mm,nn=I[(m,h)]; r0=res(mm,'.'.join(p for p in(nn,r) if p),d+1)
        if not r0:
            c,_,me=q.rpartition('.')
            cc=c and res(m,c,d+1)
            if cc:
                for b in BS.get(cc,()):
                    r0=res(b[0],b[1]+'.'+me,d+1)
                    if r0: break
        if d==0: memo[k]=r0
        return r0
    ex={};nm={}
    for f,x in X.items():
        ex[f]=[res(m,q) if m and m.startswith('nexus') else None for (_,_,m,q,*_) in x['refs']]
        nm[f]={n for (_,n,m,*_) in x['refs'] if m is None}
    return ex,nm,names
rows=[];t0=time.time()
for c,par in cs:
    if time.time()-t0>75: break
    a,b=tree(par),tree(c)
    ch={f for f in a.keys()|b.keys() if a.get(f)!=b.get(f)}
    ea,na,ca=resolve(a);eb,nb,cb=resolve(b)
    same=[f for f in b if f not in ch]
    aff=[f for f in same if ea[f]!=eb[f]]; edges=sum(x!=y for f in aff for x,y in zip(ea[f],eb[f]))
    dn={n for n in ca.keys()|cb.keys() if ca[n]!=cb[n]}
    amb=[f for f in same if nb[f]&dn]
    rows.append((len(ch),len(aff),edges,len(dn),len(amb)))
print('commits replayed',len(rows),'of',len(cs),'%.0fs'%(time.time()-t0))
for i,l in enumerate(['files changed (py, src)','UNCHANGED files whose exact edges change','  such edges','names whose def-count changed','UNCHANGED files whose name-only candidates change']):
    v=sorted(r[i] for r in rows); print(f'{l:52} median {st.median(v)} p90 {v[int(.9*len(v))]} max {v[-1]} nonzero {sum(x>0 for x in v)}')
