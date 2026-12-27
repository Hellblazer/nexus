# SPDX-License-Identifier: AGPL-3.0-or-later
import json,sys,os,re,collections
T,OUT=sys.argv[1:3]; Q=json.load(open(T+'/questions.json')); rows=[]
leaf=lambda s:re.sub(r'\(.*','',s).strip().rstrip('>').lstrip('<').replace('$','.').split('.')[-1]
for q in Q:
    truth={(a if isinstance(a,str) else (a[0],leaf(a[-1]))) for a in q['answer']}
    for arm in('grep','serena','graph'):
        o=f'{T}/{OUT}/{arm}.{q["id"]}.jsonl'
        if not os.path.exists(o): continue
        ev=[json.loads(l) for l in open(o) if l.startswith('{')]; r=[e for e in ev if e.get('type')=='result']
        if not r: rows.append((q,arm,None)); continue
        r=r[-1]; txt=r.get('result') or ''; m=re.findall(r'\[[^\[\]]*\]',txt,re.S); got=set()
        for c in reversed(m):
            try: x=json.loads(c); assert all(isinstance(y,str) for y in x)
            except Exception: continue
            got={y if q['kind']=='impact' else (y.partition('::')[0],leaf(y.partition('::')[2])) for y in x}; break
        tools=collections.Counter(b['name'] for e in ev if e.get('type')=='assistant' for b in e['message']['content'] if b['type']=='tool_use')
        u=r['usage']; tok=u['input_tokens']+u['cache_read_input_tokens']+u['cache_creation_input_tokens']+u['output_tokens']
        tp=len(got&truth); rows.append((q,arm,dict(p=tp/len(got) if got else 0,r=tp/len(truth),exact=got==truth,miss=sorted(truth-got),extra=sorted(got-truth),cost=r['total_cost_usd'],tok=tok,calls=sum(tools.values()),tools=dict(tools),turns=r['num_turns'],sec=r['duration_ms']/1e3,peek=any(w in open(o).read() for w in('questions.json','graph.pickle')),sub=r['subtype'])))
json.dump([(q['id'],a,x) for q,a,x in rows],open(f'{T}/{OUT}.json','w'),indent=1)
for q in Q:
    print(f"{q['id']:14} n={len(q['answer']):2}",*[f"| {a}: "+(f"{'EXACT' if x['exact'] else 'P%.2f R%.2f'%(x['p'],x['r'])} ${x['cost']:.2f} {x['calls']}c {x['tok']//1000}k{' PEEK' if x['peek'] else ''}{'' if x['sub']=='success' else x['sub']}" if x else a+' none') for qq,a,x in rows if qq is q])
for g in(None,'single','multi','impact'):
    for a in('grep','serena','graph'):
        z=[x for q,b,x in rows if b==a and x and (g is None or q['kind']==g)]
        if z: n=len(z); print(f"{g or 'ALL':7}{a:7} n={n:2} exact {sum(x['exact'] for x in z):2}  recall {sum(x['r'] for x in z)/n:.3f} precision {sum(x['p'] for x in z)/n:.3f}  cost ${sum(x['cost'] for x in z)/n:.3f}  tokens {sum(x['tok'] for x in z)/n/1000:.0f}k  calls {sum(x['calls'] for x in z)/n:.1f}  sec {sum(x['sec'] for x in z)/n:.0f}  total ${sum(x['cost'] for x in z):.2f}")
