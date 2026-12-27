# SPDX-License-Identifier: AGPL-3.0-or-later
"""Python recall against jedi: 1,500 random calls from refs.json, whatever the graph resolved them to."""
import json,random,sys,collections,jedi
from concurrent.futures import ProcessPoolExecutor
S=sys.argv[1]; refs=json.load(open(S+'/refs.json')); random.seed(11); proj=jedi.Project('.',added_sys_path=['src'],smart_sys_path=False)
def one(r):
    f,l,c,*_=r
    try:
        d=jedi.Script(path=f,project=proj).goto(l,c-1,follow_imports=True); own=f[4:-3].replace('/','.').removesuffix('.__init__')
        return r,[(x.full_name or '').replace('__main__',own,1) for x in d if x.type in('function','class')],bool(d)
    except Exception: return r,None,False
if __name__=='__main__':
    R=random.sample(refs,1500); c=collections.Counter(); inrepo=got=wrong=0; m=collections.Counter()
    with ProcessPoolExecutor(3) as p:
        for r,d,any_ in p.map(one,R,chunksize=25):
            e=r[4]=='exact'; full='.'.join(r[6]) if e else None
            tr=[x for x in (d or []) if x.startswith('nexus.')]
            if tr:
                inrepo+=1
                if e and any(x.split('.')[-2:]==full.split('.')[-2:] for x in tr): got+=1
                elif e: wrong+=1
                else: m[r[4]]+=1
            elif e: c['resolved, oracle: '+('external' if any_ else 'silent')]+=1
            elif not any_: c['unresolved, oracle silent']+=1
    print('sample 1500; oracle in-repo',inrepo,'ours right',got,'ours different',wrong,'missed',dict(m),dict(c))
