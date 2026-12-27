# SPDX-License-Identifier: AGPL-3.0-or-later
import sys,subprocess,time,random,json,statistics as st,psycopg,collections
S,D=sys.argv[1:]; sys.path.insert(0,S); from facts import facts
c=psycopg.connect(f'host={D} port=54399 user=postgres dbname=postgres',autocommit=True); x=c.cursor()
x.execute('''drop schema if exists g cascade; create schema g; set search_path=g;
create table sym(file text,mod text,q text,name text,kind text,l1 int,l2 int);
create table imp(file text,mod text,alias text,src text,name text);
create table base(file text,mod text,q text,bm text,bq text);
create table ref(file text,mod text,inq text,name text,tm text,tq text,how text,line int)''')
fs=[f for f in subprocess.check_output(['git','ls-files','src'],text=True).split() if f.endswith('.py')]
F={f:facts(f,open(f).read()) for f in fs}
def put(f):
    d=F[f];m=d['mod']
    for t,rows in(('sym',[(f,m,*s) for s in d['syms']]),('imp',[(f,m,*s) for s in d['imps']]),('base',[(f,m,*s) for s in d['bases']]),('ref',[(f,m,r[0],r[1],r[2],r[3],r[4],r[5]) for r in d['refs']])):
        with x.copy(f'copy {t} from stdin') as cp:
            for r in rows: cp.write_row(r)
t=time.time()
with c.transaction():
    for f in fs: put(f)
x.execute('''create index on sym(mod,q);create index on sym(name);create index on imp(src,name);create index on base(bm,bq);create index on ref(tm,tq);create index on ref(name) where tm is null;
create index on sym(file);create index on imp(file);create index on base(file);create index on ref(file);analyze''')
print('load+index %.1fs'%(time.time()-t)); x.execute("select pg_size_pretty(sum(pg_total_relation_size(c.oid))) from pg_class c join pg_namespace n on n.oid=relnamespace where nspname='g' and relkind='r'"); print('size',x.fetchone()[0])
for tb in('sym','imp','base','ref'): x.execute(f'select count(*) from {tb}'); print(tb,x.fetchone()[0],end=' ')
print()
Q='''with recursive k(rm,rq,m,q,d) as (
 select m,q,m,q,0 from unnest(%s::text[],%s::text[]) t(m,q)
 union select k.rm,k.rq,n.m,n.q,k.d+1 from k, lateral (
   select i.mod m,i.alias||substr(k.q,length(split_part(k.q,'.',1))+1) q from imp i where i.src=k.m and i.name=split_part(k.q,'.',1)
   union all select regexp_replace(k.m,'\\.[^.]+$',''),regexp_replace(k.m,'^.*\\.','')||'.'||k.q where k.m like '%%.%%' and k.d=0
   union all select b.mod,b.q||'.'||regexp_replace(k.q,'^.*\\.','') from base b where k.q like '%%.%%' and b.bm=k.m and b.bq=regexp_replace(k.q,'\\.[^.]+$','')
     and not exists(select 1 from sym s where s.mod=b.mod and s.q=b.q||'.'||regexp_replace(k.q,'^.*\\.',''))
 ) n where k.d<4)
select distinct r.mod,r.inq,r.file,r.line from k join ref r on r.tm=k.m and r.tq=k.q'''
refs=json.load(open(S+'/refs.json')); truth=collections.defaultdict(set)
for f,l,cc,n,k,how,t in refs:
    if k=='exact': truth[tuple(t)].add((f,l))
random.seed(3); T=random.sample(sorted(truth),300); ms=[];ok=miss=extra=0
for m,q in T:
    t=time.perf_counter(); x.execute(Q,([m],[q])); got={(r[2],r[3]) for r in x.fetchall()}; ms.append(1e3*(time.perf_counter()-t))
    tr=truth[(m,q)]; miss+=len(tr-got); extra+=len(got-tr); ok+=len(tr&got)
ms.sort(); print('direct callers, 300 symbols: ms p50 %.1f p95 %.1f max %.1f'%(ms[150],ms[285],ms[-1]),'parity with batch resolver: match',ok,'missing',miss,'extra',extra)
ms=[];sz=[]
for m,q in T[:150]:
    t=time.perf_counter(); seen={(m,q)};fr=[(m,q)]
    for _ in range(3):
        if not fr: break
        x.execute(Q,([a for a,_ in fr],[b for _,b in fr])); fr=[p for p in {(r[0],r[1]) for r in x.fetchall()} if p not in seen and p[1]]; seen|=set(fr)
    ms.append(1e3*(time.perf_counter()-t)); sz.append(len(seen)-1)
ms.sort();sz.sort(); print('3-hop impact: ms p50 %.1f p95 %.1f max %.1f; reached p50 %d max %d'%(ms[75],ms[142],ms[-1],sz[75],sz[-1]))
ms=[]
for f in random.sample(fs,60)+sorted(fs,key=lambda f:-len(F[f]['refs']))[:1]:
    t=time.perf_counter(); F[f]=facts(f,open(f).read())
    with c.transaction():
        for tb in('sym','imp','base','ref'): x.execute(f'delete from {tb} where file=%s',(f,))
        put(f)
    ms.append(1e3*(time.perf_counter()-t))
print('re-extract+replace one file: ms p50 %.1f largest file %.1f'%(st.median(ms[:-1]),ms[-1]))
