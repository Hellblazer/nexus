# SPDX-License-Identifier: AGPL-3.0-or-later
"""Draw questions at random (seed 273) and compute answers from javac (Java) and jedi (Python). Neither the graph nor Serena is used."""
import ast,collections,json,os,random,re,subprocess,sys
from concurrent.futures import ProcessPoolExecutor
import jedi
S,REPO,OUT=sys.argv[1:]; sys.path.insert(0,S); os.chdir(REPO); rnd=random.Random(273)
fs=[f for f in subprocess.check_output(['git','ls-files','src'],text=True).split() if f.endswith('.py')]
mod=lambda p:p[4:-3].replace('/','.').removesuffix('.__init__')
occ=collections.defaultdict(list); defs=collections.defaultdict(list)
for p in fs:
    t=ast.parse(open(p).read())
    def v(n,q,infn):
        for c in ast.iter_child_nodes(n):
            if isinstance(c,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)):
                qq=(q+'.' if q else '')+c.name; isf=not isinstance(c,ast.ClassDef)
                if isf: defs[c.name].append((p,qq,infn,c.lineno))
                for d in c.decorator_list: v2(d,q)
                v(c,qq,infn or isf); continue
            v2(c,q,False); v(c,q,infn)
    def v2(c,q,deep=True):
        for x in (ast.walk(c) if deep else [c]):
            if isinstance(x,ast.Name) and isinstance(x.ctx,ast.Load): occ[x.id].append((p,x.lineno,x.col_offset,q or '<module>'))
            elif isinstance(x,ast.Attribute) and isinstance(x.ctx,ast.Load): occ[x.attr].append((p,x.end_lineno,x.end_col_offset-len(x.attr),q or '<module>'))
    v(t,'',False)
proj=jedi.Project('.',added_sys_path=['src'],smart_sys_path=False)
def goto(o):
    p,l,c,q=o
    try:
        line=open(p).read().split('\n')[l-1]; c=len(line.encode()[:c].decode())
        return o,[(x.full_name or '').replace('__main__',mod(p),1) for x in jedi.Script(path=p,project=proj).goto(l,c,follow_imports=True)]
    except Exception as e: return o,[]
def users(pool,target):
    p,q=target; full=mod(p)+'.'+q; hit=set(); silent=[]
    for o,d in pool.map(goto,occ[q.split('.')[-1]],chunksize=4):
        if full in d: hit.add((o[0],o[3]))
        elif not d: silent.append(o)
    return hit,silent
def closure(pool,t,depth):
    seen={};fr=[t];sil=[]
    for h in range(1,depth+1):
        nx=[]
        for x in fr:
            if '<module>' in x[1]: continue
            u,s=users(pool,x); sil+=s
            for y in u:
                if y not in seen and y!=t: seen[y]=h; nx.append(y)
        fr=nx
        if len(seen)>40: return seen,sil
    return seen,sil
if __name__=='__main__':
    Q=[]
    with ProcessPoolExecutor(4) as pool:
        cand=[(p,q) for n,ds in sorted(defs.items()) for p,q,inf,_ in ds if not inf and not n.startswith('__') and 4<=len(occ[n])<=40]
        rnd.shuffle(cand); need=dict(single=3,impact=2,multi=3); tried=collections.Counter()
        for t in cand:
            if not any(need.values()): break
            n=t[1].split('.')[-1]; decoys=len({p for p,*_ in defs[n]}); tried['py']+=1
            if need['impact'] and decoys>=3:
                u,s=users(pool,t)
                if 3<=len({p for p,_ in u})<=12: Q.append(dict(kind='impact',lang='py',target=t,answer=sorted({p for p,_ in u}),silent=s)); need['impact']-=1
            elif need['single'] and decoys<3:
                u,s=users(pool,t)
                if 4<=len(u)<=15: Q.append(dict(kind='single',lang='py',target=t,answer=sorted(u),silent=s)); need['single']-=1
            elif need['multi'] and len(occ[n])<=12:
                c,s=closure(pool,t,3)
                if 8<=len(c)<=25 and max(c.values())==3: Q.append(dict(kind='multi',lang='py',target=t,answer=sorted(c),hops=sorted(collections.Counter(c.values()).items()),silent=s)); need['multi']-=1
    R=[l.rstrip('\n').split('\t') for l in open(S+'/jm.tsv')]
    unatt=collections.Counter()
    for r in R:
        if r[3]=='?':
            m=re.match(r'\.?\s*(?:new\s+)?(\w+)',open(r[0]).read().split('\n')[int(r[1])-1].expandtabs(8)[int(r[2])-1:]); unatt[m and m[1]]+=1
    norm=lambda c:re.sub(r'\$\d+.*','',c)
    call=collections.defaultdict(set); own=collections.defaultdict(set); fil={}
    for r in R:
        if r[6]=='1' and r[4]!='<init>': call[(norm(r[3]),r[4])].add((norm(r[7]),r[8] or '<init>',r[0])); own[r[4]].add(norm(r[3]))
        fil[norm(r[7])]=r[0]
    cand=[k for k in sorted(call) if unatt[k[1]]==0 and k[0] in fil]; rnd.shuffle(cand); need=dict(single=2,impact=3,multi=2)
    for k in cand:
        tried['java']+=1; u=call[k]; m=[(f,c,e) for c,e,f in u if (c,e)!=k]
        if need['impact'] and len(own[k[1]])>=3 and 3<=len({f for f,*_ in m})<=12: Q.append(dict(kind='impact',lang='java',target=k,file=fil[k[0]],answer=sorted({f for f,*_ in m}),silent=[])); need['impact']-=1; continue
        if need['single'] and len(own[k[1]])<3 and 4<=len(m)<=15: Q.append(dict(kind='single',lang='java',target=k,file=fil[k[0]],answer=sorted(m),silent=[])); need['single']-=1; continue
        if need['multi']:
            seen={};fr=[k]
            for h in(1,2,3):
                nx=[]
                for x in fr:
                    for c,e,f in call.get(x,()):
                        if (c,e) not in seen and (c,e)!=k: seen[(c,e)]=(h,f); nx.append((c,e))
                fr=nx
            if 8<=len(seen)<=25 and max(h for h,_ in seen.values())==3: Q.append(dict(kind='multi',lang='java',target=k,file=fil[k[0]],answer=sorted((f,*c) for c,(h,f) in seen.items()),silent=[])); need['multi']-=1
        if not any(need.values()): break
    json.dump(Q,open(OUT,'w'),indent=1)
    for q in Q: print(q['kind'],q['lang'],q['target'],len(q['answer']),'silent',len(q['silent']),q['silent'][:12])
    print(dict(tried))
