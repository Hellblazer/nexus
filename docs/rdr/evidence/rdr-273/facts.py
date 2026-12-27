# SPDX-License-Identifier: AGPL-3.0-or-later
"""Per-file facts: a pure function of (path, text). No other file is consulted."""
import ast,builtins
B=set(dir(builtins))
def modname(p):
    p=p[4:] if p.startswith('src/') else p
    p=p[:-3].split('/')
    if p[-1]=='__init__': p=p[:-1]
    return '.'.join(p)
def dotted(n):
    out=[]
    while isinstance(n,ast.Attribute): out.append(n.attr); n=n.value
    if isinstance(n,ast.Name): return [n.id]+out[::-1]
def ann(n):
    if isinstance(n,ast.Constant) and isinstance(n.value,str):
        try: n=ast.parse(n.value,mode='eval').body
        except SyntaxError: return None
    if isinstance(n,ast.BinOp):
        l,r=n.left,n.right
        if isinstance(r,ast.Constant) and r.value is None: return ann(l)
        return None
    return dotted(n)
def facts(path,text):
    t=ast.parse(text); mod=modname(path); pkg=mod if path.endswith('__init__.py') else mod.rpartition('.')[0]
    syms=[];imps={};refs=[];bases=[];vals=[];called=set()
    for n in ast.walk(t):
        if isinstance(n,ast.Import):
            for a in n.names: imps[a.asname or a.name.split('.')[0]]=(a.name if a.asname else a.name.split('.')[0],None)
        elif isinstance(n,ast.ImportFrom):
            m=n.module or ''
            if n.level:
                b=pkg.split('.'); b=b[:len(b)-(n.level-1)]; m='.'.join(b+([m] if m else []))
            for a in n.names: imps[a.asname or a.name]=(m,a.name)
    top={n.name for n in t.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef))}
    def key(parts,local=()):
        h=parts[0]
        if h in local: return None
        if h in imps:
            m,nm=imps[h]; return (m,'.'.join(([nm] if nm else [])+parts[1:]))
        if h in top: return (mod,'.'.join(parts))
        if h in B: return ('builtins','.'.join(parts))
        return None
    def visit(n,qual,cls,types,nested):
        for c in ast.iter_child_nodes(n):
            if isinstance(c,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)):
                q=(qual+'.' if qual else '')+c.name
                isc=isinstance(c,ast.ClassDef)
                syms.append((q,c.name,'class' if isc else 'function',c.lineno,c.end_lineno))
                if isc:
                    ats={}
                    for b in c.bases:
                        d=dotted(b); k=d and key(d)
                        if k: bases.append((q,)+k)
                    for s in ast.walk(c):   # self.x = Cls(...) / self.x: Cls / self.x = annotated param
                        if isinstance(s,(ast.FunctionDef,ast.AsyncFunctionDef)):
                            ps={a.arg:key(ann(a.annotation)) for a in s.args.args+s.args.kwonlyargs if a.annotation is not None and ann(a.annotation)}
                            for z in ast.walk(s):
                                if isinstance(z,ast.Assign) and len(z.targets)==1:
                                    tt=dotted(z.targets[0]) if isinstance(z.targets[0],ast.Attribute) else None
                                    if tt and len(tt)==2 and tt[0]=='self':
                                        v=z.value; k=None
                                        if isinstance(v,ast.Call): d=dotted(v.func); k=d and key(d)
                                        elif isinstance(v,ast.Name): k=ps.get(v.id)
                                        if k and k[1].split('.')[-1][:1].lstrip('_').isupper(): ats[tt[1]]=k
                                elif isinstance(z,ast.AnnAssign) and isinstance(z.target,ast.Attribute):
                                    tt=dotted(z.target); d=ann(z.annotation)
                                    if tt and len(tt)==2 and tt[0]=='self' and d and key(d): ats[tt[1]]=key(d)
                    visit(c,q,(q,ats),{},set())
                else:
                    ty=dict(types)
                    for a in c.args.args+c.args.kwonlyargs:
                        ty.pop(a.arg,None)
                        if a.annotation is not None:
                            d=ann(a.annotation); k=d and key(d)
                            if k: ty[a.arg]=k
                    inner={s.name:q+'.'+s.name for s in c.body if isinstance(s,(ast.FunctionDef,ast.AsyncFunctionDef))}
                    params={a.arg for a in c.args.args+c.args.kwonlyargs+c.args.posonlyargs}
                    for s in ast.walk(c):
                        if isinstance(s,ast.Assign) and len(s.targets)==1 and isinstance(s.targets[0],ast.Name) and isinstance(s.value,ast.Call):
                            d=dotted(s.value.func); k=d and key(d)
                            if k and k[1].split('.')[-1][:1].isupper(): ty[s.targets[0].id]=k
                    visit(c,q,cls,ty,dict(nested,**inner) if isinstance(nested,dict) else inner)
                    ps=params
                continue
            if isinstance(c,(ast.Name,ast.Attribute)) and isinstance(c.ctx,ast.Load) and id(c) not in called:
                d=dotted(c); k=None
                if d and len(d)==1 and isinstance(nested,dict) and d[0] in nested: k=(mod,nested[d[0]])
                elif d and d[0] in('self','cls') and cls and len(d)==2: k=(mod,cls[0]+'.'+d[1])
                elif d and d[0] not in types: k=key(d)
                if k: vals.append((qual,d[-1],k[0],k[1],'value',c.end_lineno,c.end_col_offset))
            if isinstance(c,ast.Call):
                called.add(id(c.func))
                d=dotted(c.func); k=None; how='unknown'
                nm=c.func.attr if isinstance(c.func,ast.Attribute) else (d[0] if d else None)
                if d:
                    ns=nested if isinstance(nested,dict) else {}
                    if len(d)==1 and d[0] in ns: k=(mod,ns[d[0]]); how='local'
                    elif d[0] in('self','cls') and cls and len(d)==2: k=(mod,cls[0]+'.'+d[1]); how='self'
                    elif d[0]=='self' and cls and len(d)==3 and d[1] in cls[1]: a=cls[1][d[1]]; k=(a[0],a[1]+'.'+d[2]); how='typed'
                    elif d[0] in types and len(d)==2: a=types[d[0]]; k=(a[0],a[1]+'.'+d[1]); how='typed'
                    elif d[0] not in types: k=key(d); how='import' if d[0] in imps else 'scope'
                if nm: refs.append((qual,nm,k[0] if k else None,k[1] if k else None,how if k else 'unknown',c.func.end_lineno,c.func.end_col_offset))
            visit(c,qual,cls,types,nested)
    visit(t,'',None,{},{})
    return dict(mod=mod,syms=syms,imps=[(a,)+b for a,b in imps.items()],refs=refs,bases=bases,vals=vals)
