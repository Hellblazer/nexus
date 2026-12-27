# SPDX-License-Identifier: AGPL-3.0-or-later
"""Java per-file facts with tree-sitter, and a batch resolver. A call's target is a root type plus a member chain, as written in
the file; stepping through a return type or a field type of another file is left to the resolver."""
import sys,time,collections
from tree_sitter_language_pack import get_parser
P=get_parser('java')
TY={'class_declaration','interface_declaration','enum_declaration','record_declaration','annotation_type_declaration'}
def tx(n): return n.text.decode()
def f(n,k): return n.child_by_field_name(k)
def tname(n):
    """Type as written, generics and arrays dropped."""
    if n is None: return None
    if n.type=='generic_type': return tname(n.children[0])
    if n.type=='array_type': return '[]'
    if n.type=='annotated_type': return tname(n.children[-1])
    if n.type in('type_identifier','scoped_type_identifier','identifier','scoped_identifier','field_access'): return tx(n)
    return '#'+tx(n)
def facts(path):
    r=P.parse(open(path,'rb').read()).root_node; pk='';imps={};wild=[];simp={};swild=[]; types={};refs=[]
    for c in r.children:
        if c.type=='package_declaration': pk=tx(c.children[-2])
        elif c.type=='import_declaration':
            nm=next(tx(x) for x in c.children if x.type in('scoped_identifier','identifier')); st=any(x.type=='static' for x in c.children); w=any(x.type=='asterisk' for x in c.children)
            if st and w: swild.append(nm)
            elif st: a,_,b=nm.rpartition('.'); simp[b]=a
            elif w: wild.append(nm)
            else: imps[nm.rpartition('.')[2]]=nm
    def cls(n,outer,name=None):
        nm=(outer+'$' if outer else (pk+'.' if pk else ''))+(name or tx(f(n,'name')))
        t=types[nm]=dict(sup=[],fields={},meth=collections.defaultdict(list),outer=outer,kind=n.type,l=n.start_point[0]+1)
        s=f(n,'superclass'); 
        if s: t['sup'].append(tname(s.children[-1]))
        for c in n.children:
            if c.type in('super_interfaces','extends_interfaces'):
                for l in c.children:
                    if l.type=='type_list': t['sup']+= [tname(x) for x in l.children if x.is_named]
        if n.type=='record_declaration':
            for p in f(n,'parameters').children:
                if p.type=='formal_parameter': t['fields'][tx(f(p,'name'))]=tname(f(p,'type')); t['meth'][tx(f(p,'name'))].append((0,0,tname(f(p,'type'))))
        b=f(n,'body')
        if b: body(b,nm,t)
        return nm
    anon=[0]; M=['']
    def body(b,nm,t):
        mem=[]
        for c in b.children: mem+= c.children if c.type=='enum_body_declarations' else [c]
        for c in mem:
            if c.type in('field_declaration','constant_declaration'):
                for d in c.children_by_field_name('declarator'): t['fields'][tx(f(d,'name'))]=tname(f(c,'type'))
            elif c.type=='enum_constant': t['fields'][tx(f(c,'name'))]='$self'
            elif c.type=='method_declaration':
                ps=[p for p in f(c,'parameters').children if p.type in('formal_parameter','spread_parameter')]
                t['meth'][tx(f(c,'name'))].append((len(ps),any(p.type=='spread_parameter' for p in ps),tname(f(c,'type'))))
        for c in mem:
            if c.type in TY: cls(c,nm)
            else: walk(c,nm,{},tx(f(c,'name')) if c.type=='method_declaration' else '')
    def expr(n,cur,env):
        """-> chain: (root, steps). root ('T',typename)|('this',cls)|('V',name)|None"""
        k=n.type
        if k=='this': return (('this',cur),())
        if k=='super': return (('super',cur),())
        if k=='parenthesized_expression': return expr(n.children[1],cur,env)
        if k=='identifier':
            v=tx(n)
            for e in env:
                if v in e: return e[v]
            return (('N',v,cur),())
        if k=='field_access':
            o=expr(f(n,'object'),cur,env); return o and (o[0],o[1]+(('f',tx(f(n,'field'))),))
        if k=='object_creation_expression': return (('T',tname(f(n,'type')),cur),())
        if k=='cast_expression': return (('T',tname(f(n,'type')),cur),())
        if k=='string_literal': return (('X',),())
        if k=='class_literal': return (('X',),())
        if k=='method_invocation':
            a=sum(x.is_named and 'comment' not in x.type for x in f(n,'arguments').children); m=tx(f(n,'name')); o=f(n,'object')
            if o is None: return (('this',cur),(('u',m,a),))
            e=expr(o,cur,env); return e and (e[0],e[1]+(('m',m,a),))
        return None
    def walk(n,cur,env0,meth):
        env=[{}]+([env0] if isinstance(env0,dict) else env0)
        def rec(n,cur,env):
            k=n.type
            if k in TY:
                nm=cls(n,cur); return
            if k=='object_creation_expression':
                for c in n.children:
                    if c.type=='class_body':
                        anon[0]+=1; nm=cur+f'${anon[0]}'; t=types[nm]=dict(sup=[tname(f(n,'type'))],fields={},meth=collections.defaultdict(list),outer=cur,kind='anon',l=0)
                        for m in c.children:
                            if m.type=='method_declaration':
                                ps=[p for p in f(m,'parameters').children if p.type in('formal_parameter','spread_parameter')]; t['meth'][tx(f(m,'name'))].append((len(ps),False,tname(f(m,'type'))))
                            elif m.type=='field_declaration':
                                for d in m.children_by_field_name('declarator'): t['fields'][tx(f(d,'name'))]=tname(f(m,'type'))
                        for m in c.children: rec(m,nm,[{}]+env)
                    else: rec(c,cur,env)
                return
            if k in('block','method_declaration','constructor_declaration','for_statement','enhanced_for_statement','lambda_expression','catch_clause','try_with_resources_statement','switch_block_statement_group','switch_rule','compact_constructor_declaration'): env=[{}]+env
            if k in('formal_parameter','spread_parameter','resource','catch_formal_parameter','enhanced_for_statement'):
                nm=f(n,'name'); ty=f(n,'type')
                if nm is None and k=='spread_parameter': nm=next((f(c,'name') for c in n.children if c.type=='variable_declarator'),None); ty=None
                if nm is not None:
                    if ty is not None and tx(ty)=='var': v=expr(f(n,'value'),cur,env) if k=='resource' and f(n,'value') else None
                    else: v=(('T',tname(ty),cur),()) if ty is not None else None
                    env[0][tx(nm)]=v
            if k=='lambda_expression':
                p=f(n,'parameters')
                for x in ([p] if p.type=='identifier' else [y for y in p.children if y.type=='identifier']): env[0][tx(x)]=None
            if k in('type_pattern','record_pattern_component') or (k=='instanceof_expression' and f(n,'name')):
                ids=[c for c in n.children if c.type=='identifier']; ty=f(n,'right') if k=='instanceof_expression' else n.children[0]
                nm=f(n,'name') if k=='instanceof_expression' else (ids[-1] if ids else None)
                if nm is not None: env[min(1,len(env)-1)][tx(nm)]=(('T',tname(ty),cur),())
            old=M[0]
            if k in('method_declaration','constructor_declaration','compact_constructor_declaration'): M[0]=tx(f(n,'name')) if k=='method_declaration' else '<init>'
            for c in n.children: rec(c,cur,env)
            M[0]=old
            if k=='local_variable_declaration':
                ty=f(n,'type')
                for d in n.children_by_field_name('declarator'):
                    v=f(d,'value'); env[0][tx(f(d,'name'))]=(expr(v,cur,env) if v is not None else None) if tx(ty)=='var' else (('T',tname(ty),cur),())
            if k=='method_invocation':
                nmn=f(n,'name'); o=f(n,'object'); dot=next((c for c in n.children if c.type=='.' and c.end_byte<=nmn.start_byte),None) if o is not None else None
                refs.append((path,(dot or nmn).start_point[0]+1,(dot or nmn).start_point[1]+1,tx(nmn),cur,expr(n,cur,env),M[0]))
            if k=='method_reference' and n.children[-1].type=='identifier':
                e=expr(n.children[0],cur,env); refs.append((path,n.start_point[0]+1,-1,tx(n.children[-1]),cur,e and (e[0],e[1]+(('r',tx(n.children[-1]),0),)),M[0]))
        rec(n,cur,env)
    for c in r.children:
        if c.type in TY: cls(c,None)
    return dict(pk=pk,imps=imps,wild=wild,simp=simp,swild=swild,types=types,refs=refs)
class R:
    def __init__(s,F): s.T={};s.F={};
    def load(s,F):
        for p,x in F.items():
            for t,d in x['types'].items(): s.T[t]=d; s.F[t]=x
        return s
    def ty(s,n,cur):
        """Type name as written in class cur -> known type key, or None when outside the repository."""
        if not n or n[0] in'#[': return None
        if n=='$self': return cur
        x=s.F[cur]; h,*rest=n.split('.'); base=None; c=cur; seen=0
        while c:
            for q in s.supers(c):
                if q+'$'+h in s.T: base=q+'$'+h; break
            if base or c.rpartition('$')[2]==h or c==((x['pk']+'.' if x['pk'] else '')+h): base=base or c; break
            c=s.T[c]['outer']
        if not base:
            if h in x['imps']: base=s.fq(x['imps'][h])
            else:
                for p in [x['pk']]+x['wild']:
                    k=(p+'.' if p else '')+h
                    if k in s.T: base=k; break
                    if s.fq(k): base=s.fq(k); break
                if not base: return s.fq(n)
        for r in rest:
            if base is None: return None
            base=next((q+'$'+r for q in s.supers(base) if q+'$'+r in s.T),None)
        return base
    def fq(s,n):
        if n in s.T: return n
        a,_,b=n.rpartition('.')
        if not a: return None
        z=s.fq(a); return z+'$'+b if z and z+'$'+b in s.T else None
    def supers(s,t,d=0):
        yield t
        if d<8:
            for u in s.T[t]['sup']:
                if u is None: continue
                o=s.T[t]['outer']; k=s.ty(u,o) if o else s.top(u,t)
                if k and k!=t: yield from s.supers(k,d+1)
    def top(s,n,t):
        x=s.F[t]; h=n.split('.')[0]
        b=s.fq(x['imps'][h]) if h in x['imps'] else next((s.fq((p+'.' if p else '')+h) for p in [x['pk']]+x['wild'] if s.fq((p+'.' if p else '')+h)),None) or s.fq(n)
        for r in n.split('.')[1:]:
            b=b and (b+'$'+r if b+'$'+r in s.T else (b if s.fq(n)==b else None))
        return b
    def meth(s,t,m,a):
        for q in s.supers(t):
            c=[z for z in s.T[q]['meth'].get(m,()) if z[0]==a or (z[1] and a>=z[0]-1)]
            if c: return q,m,c
        return None
    def field(s,t,n):
        for q in s.supers(t):
            if n in s.T[q]['fields']: return q,s.T[q]['fields'][n]
    def go(s,ch):
        k,z=s.go0(ch)
        # A call on a library type is external; anything called on what a library METHOD returned (Optional.get()) is unknown.
        if k=='external' and ch and sum(q[0]!='f' for q in ch[1])>1 and z!='last': return 'unknown',None
        return k,(None if k=='external' else z)
    def go0(s,ch):
        """-> (kind, target). kind: ok / external / unknown"""
        if ch is None: return 'unknown',None
        root,steps=ch
        if root[0]=='X': return 'external',None
        if root[0]=='V': return 'unknown',None
        if root[0]=='T':
            t=s.ty(root[1],root[2])
            if root[1] is None: return 'unknown',None
            if t is None: return 'external',None
        elif root[0]=='this': t=root[1]
        elif root[0]=='super':
            g=s.supers(root[1]); next(g); t=next(g,None)
            if t is None: return 'external',None
        else:
            v,cur=root[1],root[2]; c=cur;t=None
            while c:
                z=s.field(c,v)
                if z: 
                    t=s.ty(z[1],z[0]); 
                    if t is None: return 'external',None
                    break
                c=s.T[c]['outer']
            if t is None:
                t=s.ty(v,cur)
                if t is None:
                    if v[:1].isupper(): 
                        return 'external',None
                    o=s.F[cur]['simp'].get(v)
                    if o and s.fq(o): z=s.field(s.fq(o),v); t=z and s.ty(z[1],z[0])
                    if not t: return 'unknown',None
        last=None
        for i,st in enumerate(steps):
            if st[0]=='f':
                z=s.field(t,st[1]); k=z and s.ty(z[1],z[0])
                if not z: k=t+'$'+st[1] if t+'$'+st[1] in s.T else None
                if not k: return ('external',None)
                t=k; continue
            r=None
            if st[0]=='u':
                c=t
                while c and not r:
                    if any(st[1] in s.T[q]['meth'] for q in s.supers(c)): r=s.meth(c,st[1],st[2]); break
                    c=s.T[c]['outer']
                if not r:
                    x=s.F[t]; o=x['simp'].get(st[1])
                    for w in ([o] if o else x['swild']):
                        k=s.fq(w); r=r or (k and s.meth(k,st[1],st[2]))
            elif st[0]=='r': r=next(((q,st[1],s.T[q]['meth'][st[1]]) for q in s.supers(t) if st[1] in s.T[q]['meth']),None)
            else: r=s.meth(t,st[1],st[2])
            if not r: return 'external',('last' if i==len(steps)-1 else None)
            last=r
            if i<len(steps)-1:
                rt={s.ty(z[2],r[0]) for z in r[2]}
                if len(rt)!=1: return 'unknown',None
                t=rt.pop()
                if t is None: return 'external',('last' if i==len(steps)-2 else None)
        return 'ok',last
if __name__=='__main__':
    S,scope=sys.argv[1:3]; fs=open(f'{S}/{scope}.txt').read().split(); t0=time.time(); F={p:facts(p) for p in fs}; t1=time.time(); r=R(F).load(F)
    O={}
    for l in open(f'{S}/{scope}.tsv'):
        a=l.rstrip('\n').split('\t'); O[(a[0],int(a[1]),int(a[2]))]=(a[3],a[4],int(a[5]),a[6]=='1')
    C=collections.Counter(); ex=collections.defaultdict(list); step=collections.Counter()
    for p,x in F.items():
        for (_,l,c,nm,cur,ch,_m) in x['refs']:
            if c<0: continue
            k,z=r.go(ch); o=O.get((p,l,c))
            if o is None: C['no oracle row']+=1; ex['norow'].append((p,l,c,nm)); continue
            if o[0]=='?': C[f'{k} | javac could not attribute']+=1; continue
            if k=='ok':
                ow=z[0]; same=o[1]==nm and (o[0]==ow or (o[0].rpartition('$')[2][:1].isdigit() and ow.rpartition('$')[2][:1].isdigit()))
                key='ok | '+('RIGHT' if same else 'in-repo but different' if o[3] else 'WRONG: javac says external')+(' (overload set)' if same and len(z[2])>1 else '')
                if same: step['chain' if ch and sum(q[0]!='f' for q in ch[1])>1 else 'direct']+=1
            else: key=f'{k} | '+('MISSED: javac says in-repo' if o[3] else 'external, right')
            C[key]+=1
            if 'RIGHT' not in key and 'right' not in key and len(ex[key])<4000: ex[key].append((p.rpartition('/')[2],l,nm,o[0].rpartition('.')[2],z and z[0].rpartition('.')[2]))
    print(scope,'files',len(fs),'extract %.1fs resolve %.1fs'%(t1-t0,time.time()-t1)); [print(f'{v:8} {k}') for k,v in C.most_common()]; print(dict(step))
    ok=sum(v for k,v in C.items() if 'RIGHT' in k); bad=sum(v for k,v in C.items() if k.startswith('ok') and 'RIGHT' not in k and 'attribute' not in k); mi=sum(v for k,v in C.items() if 'MISSED' in k)
    print('precision %.2f%%  recall of in-repo calls %.1f%%'%(100*ok/(ok+bad),100*ok/(ok+mi+C['ok | in-repo but different'])))
    import random; random.seed(1); [print(k,random.sample(v,min(6,len(v)))) for k,v in ex.items()]
