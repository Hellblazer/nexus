# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-273 spike: the proposed code_graph tool over per-file facts, as a stdio MCP server."""
import collections,os,pickle,subprocess,sys
S,REPO=sys.argv[1:3]; sys.path.insert(0,S); os.chdir(REPO); C=os.path.join(os.path.dirname(REPO),'graph.pickle')
def build():
    import ast,facts as pf,javafacts as jf
    ls=lambda d,e:[f for f in subprocess.check_output(['git','ls-files',d],text=True).split() if f.endswith(e)]
    E=[];U=collections.defaultdict(list);D={}
    # Python: calls from facts.py plus functions used as values
    F={}
    for p in ls('src','.py'):
        x=F[p]=pf.facts(p,open(p).read())
        for s in x['syms']: D[(x['mod'],s[0])]=(p,s[3])
    names=collections.Counter(q.split('.')[-1] for _,q in D); I={};B=collections.defaultdict(list); mods={x['mod'] for x in F.values()}
    for x in F.values():
        for a,m,n in x['imps']: I[(x['mod'],a)]=(m,n)
        for q,m,n in x['bases']: B[(x['mod'],q)].append((m,n))
    def res(m,q,d=0):
        if d>6 or not q: return None
        if (m,q) in D: return m,q
        h,_,r=q.partition('.')
        if m+'.'+h in mods and r:
            z=res(m+'.'+h,r,d+1)
            if z: return z
        if (m,h) in I:
            a,b=I[(m,h)]; z=res(a,'.'.join(p for p in(b,r) if p),d+1)
            if z: return z
        c,_,me=q.rpartition('.'); cc=c and res(m,c,d+1)
        for b in (B.get(cc,()) if cc else ()):
            z=res(b[0],b[1]+'.'+me,d+1)
            if z: return z
    for p,x in F.items():
        for q,n,m,tq,how,l,c in x['refs']+x.get('vals',[]):
            t=m and res(m,tq); s='.'.join(y for y in(x['mod'],q or '<module>') if y)
            if t: E.append((s,'.'.join(t),p,l))
            elif m is None and names[n] and how=='unknown': U[n].append((s,p,l))
    out={'.'.join(k):v for k,v in D.items()}
    J={p:jf.facts(p) for p in ls('service/src/main/java','.java')}; r=jf.R(J).load(J); jn=collections.Counter()
    for p,x in J.items():
        for t,d in x['types'].items():
            out[t]=(p,d['l'])
            for m in d['meth']: out[t+'.'+m]=(p,d['l']); jn[m]+=1
    for p,x in J.items():
        for _,l,c,nm,cur,ch,me in x['refs']:
            k,z=r.go(ch); s=cur+'.'+(me or '<field>')
            if k=='ok': E.append((s,z[0]+'.'+z[1],p,l))
            elif k=='unknown' and jn[nm]: U[nm].append((s,p,l))
    return out,sorted(set(E)),dict(U)
if os.path.exists(C): D,E,U=pickle.load(open(C,'rb'))
else: D,E,U=build(); pickle.dump((D,E,U),open(C,'wb'))
if len(sys.argv)>3: print(len(D),len(E),sum(map(len,U.values()))); sys.exit()
IN=collections.defaultdict(list);OUT=collections.defaultdict(list)
for s,t,p,l in E: IN[t].append((s,p,l)); OUT[s].append((t,p,l))
norm=lambda s:s.replace('$','.')
from mcp.server.mcpserver import MCPServer
app=MCPServer('graph'); src={}
def line(p,l):
    if p not in src: src[p]=open(p).read().split('\n')
    return src[p][l-1].strip()[:110]
@app.tool()
def code_graph(symbol:str,direction:str='callers',depth:int=1,list_unresolved:bool=False)->str:
    """Callers or callees of a function, method or class, for this repository's Python and Java, from a prebuilt symbol graph.
    symbol: a name, best qualified ('Class.method', 'module.function'). direction: 'callers' or 'callees'. depth: 1 to 5 steps, all returned in one call.
    Listed edges are resolved to that exact definition. Calls on a receiver of unknown type are counted as unresolved, not listed as
    edges; set list_unresolved to see them. Calls made through getattr or a registry are not covered."""
    c=[k for k in D if norm(k)==norm(symbol) or norm(k).endswith('.'+norm(symbol))]
    if not c:
        n=symbol.split('.')[-1]; near=[k for k in D if k.endswith('.'+n)][:20]; return 'No such symbol. '+('Same name: '+', '.join(near) if near else '')
    if len(c)>1: return 'Ambiguous, pass one of:\n'+'\n'.join(f'{k}  ({D[k][0]}:{D[k][1]})' for k in c[:40])
    G=IN if direction=='callers' else OUT; seen={c[0]};fr=[c[0]];o=[f'{c[0]} defined at {D[c[0]][0]}:{D[c[0]][1]}'];n=0
    for h in range(1,min(max(depth,1),5)+1):
        nx=[]
        for t in fr:
            for s,p,l in G[t]:
                if n>=400: o.append('TRUNCATED at 400 edges'); return '\n'.join(o)
                n+=1; o.append(f'step {h} | {s} {"->" if direction=="callers" else "<-"} {t} | {p}:{l} | {line(p,l)}')
                if s not in seen: seen.add(s); nx.append(s)
        fr=nx
    nm=c[0].split('.')[-1]; u=U.get(nm,[]) if direction=='callers' else []
    o.append(f'{n} resolved edges, {len(seen)-1} distinct symbols. {len(u)} calls to some "{nm}" could not be resolved.')
    if list_unresolved: o+= [f'unresolved | in {s} | {p}:{l} | {line(p,l)}' for s,p,l in u[:100]]
    return '\n'.join(o)
if __name__=='__main__': app.run()
