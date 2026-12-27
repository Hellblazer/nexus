# SPDX-License-Identifier: AGPL-3.0-or-later
import subprocess,sys,time,collections,random,json
sys.path.insert(0,sys.argv[1]); from facts import facts
fs=[f for f in subprocess.check_output(['git','ls-files','src'],text=True).split() if f.endswith('.py')]
t=time.time(); F={}
for f in fs: F[f]=facts(f,open(f).read())
print('files',len(fs),'extract %.1fs'%(time.time()-t))
S={};names=collections.Counter();I={};BS=collections.defaultdict(list)
for f,x in F.items():
    for q,n,*_ in x['syms']: S[(x['mod'],q)]=f; names[n]+=1
    for a,m,n in x['imps']: I[(x['mod'],a)]=(m,n)
    for q,m,n in x['bases']: BS[(x['mod'],q)].append((m,n))
mods={x['mod'] for x in F.values()}
def res(m,q,d=0):
    if d>6 or q is None: return None
    if (m,q) in S: return (m,q)
    if not q: return None
    h,_,r=q.partition('.')
    if m+'.'+h in mods and r: 
        z=res(m+'.'+h,r,d+1)
        if z: return z
    if (m,h) in I:
        mm,nn=I[(m,h)]; z=res(mm,'.'.join(p for p in(nn,r) if p),d+1)
        if z: return z
    c,_,meth=q.rpartition('.')
    if c:
        cc=res(m,c,d+1)
        if cc:
            for b in BS.get(cc,()):
                z=res(b[0],b[1]+'.'+meth,d+1)
                if z: return z
    return None
C=collections.Counter(); out=[]
for f,x in F.items():
    for (q,n,m,tq,how,l,c) in x['refs']:
        if m is None: k='unknown:no-def-with-name' if names[n]==0 else 'unknown:one-def' if names[n]==1 else 'unknown:many-defs'; r=None
        else:
            r=res(m,tq); k='exact' if r else ('external' if m.split('.')[0]!='nexus' else 'in-repo-missed')
        C[k]+=1; out.append((f,l,c,n,k,how,r))
T=sum(C.values())
for k,v in C.most_common(): print(f'{k:28}{v:7}{100*v/T:6.1f}%')
print(collections.Counter(h for *_,k,h,r in out if k=='exact'))
json.dump(dict(S=[(m,q,f) for (m,q),f in S.items()]),open(sys.argv[1]+'/syms.json','w'))
json.dump(out,open(sys.argv[1]+'/refs.json','w'))
