# SPDX-License-Identifier: AGPL-3.0-or-later
"""Facts keyed by (path, blob). Base snapshot = oldest replayed commit; each later commit is expressed ONLY as an overlay
(path->blob overrides + deletions) on it. Oracle: a from-scratch batch resolve of that commit."""
import sys,re,time,random,collections,psycopg
S,D=sys.argv[1:]; src=open(S+'/replay.py').read().split('rows=[]')[0]; sys.argv=['x',S,'105']; exec(src)
c=psycopg.connect(f'host={D} port=54399 user=postgres dbname=postgres',autocommit=True); x=c.cursor()
base=tree(cs[-1][1]); trees=[tree(h) for h,_ in cs]
x.execute('''drop schema if exists o cascade; create schema o; set search_path=o;
create table blob(id int primary key,path text,sha text); create table snap(path text primary key,id int);
create table sym(b int,mod text,q text); create table imp(b int,mod text,alias text,src text,name text);
create table base(b int,mod text,q text,bm text,bq text); create table ref(b int,inq text,tm text,tq text,line int)''')
ids={k:i for i,k in enumerate(cache)}
def cp(t,rows):
    with x.copy(f'copy {t} from stdin') as w:
        for r in rows: w.write_row(r)
cp('blob',[(i,*k) for k,i in ids.items()]); cp('snap',[(p,ids[(p,h)]) for p,h in base.items()])
cp('sym',[(ids[k],v['mod'],s[0]) for k,v in cache.items() for s in v['syms']])
cp('imp',[(ids[k],v['mod'],*s) for k,v in cache.items() for s in v['imps']])
cp('base',[(ids[k],v['mod'],*s) for k,v in cache.items() for s in v['bases']])
cp('ref',[(ids[k],r[0],r[2],r[3],r[5]) for k,v in cache.items() for r in v['refs'] if r[2]])
x.execute('create index on sym(mod,q);create index on imp(src,name);create index on base(bm,bq);create index on ref(tm,tq);analyze')
Q='''with recursive vis as materialized (select id from snap where not path=any(%(gone)s) union all select unnest(%(add)s::int[])),
k(m,q,d) as (select %(m)s::text,%(q)s::text,0 union select n.m,n.q,k.d+1 from k, lateral (
   select i.mod m,i.alias||substr(k.q,length(split_part(k.q,'.',1))+1) q from imp i where i.src=k.m and i.name=split_part(k.q,'.',1) and i.b in(select id from vis)
   union all select regexp_replace(k.m,'\\.[^.]+$',''),regexp_replace(k.m,'^.*\\.','')||'.'||k.q where k.m like '%%.%%'
   union all select b.mod,b.q||'.'||regexp_replace(k.q,'^.*\\.','') from base b where k.q like '%%.%%' and b.bm=k.m and b.bq=regexp_replace(k.q,'\\.[^.]+$','') and b.b in(select id from vis)
     and not exists(select 1 from sym s where s.mod=b.mod and s.q=b.q||'.'||regexp_replace(k.q,'^.*\\.','') and s.b in(select id from vis))) n where k.d<5)
select distinct b.path,r.inq,r.line from k join ref r on r.tm=k.m and r.tq=k.q join blob b on b.id=r.b where r.b in(select id from vis)'''
random.seed(5); ok=miss=extra=n=0; ms=[]; ov=[]; bad=[]
for ci in random.sample(range(len(cs)),20):
    T=trees[ci]; gone=[p for p in base if base[p]!=T.get(p)]; add=[ids[(p,h)] for p,h in T.items() if base.get(p)!=h]; ov.append(len(add))
    ex,_,_=resolve(T); truth=collections.defaultdict(set)
    for p,h in T.items():
        for r,t in zip(cache[(p,h)]['refs'],ex[p]):
            if t: truth[t].add((p,r[0],r[5]))
    chg={p for p,h in T.items() if base.get(p)!=h}
    hot=[t for t,v in truth.items() if any(a[0] in chg for a in v)]
    for t in random.sample(sorted(hot),min(25,len(hot)))+random.sample(sorted(truth),25):
        a=time.perf_counter(); x.execute(Q,dict(gone=gone,add=add,m=t[0],q=t[1])); g_=set(x.fetchall()); ms.append(1e3*(time.perf_counter()-a)); n+=1
        ok+=len(g_&truth[t]); miss+=len(truth[t]-g_); extra+=len(g_-truth[t])
        if truth[t]^g_: bad.append((t,list(truth[t]^g_)[:2]))
ms.sort(); x.execute('select (select count(*) from snap),(select count(*) from blob)')
print('snapshot files, stored file versions',x.fetchone(),'| overlay files min/max',min(ov),max(ov))
print(f'{n} queries over 20 commits: edges match {ok} missing {miss} extra {extra}; ms p50 {ms[n//2]:.1f} p95 {ms[int(.95*n)]:.1f}'); print(bad[:5])
