# SPDX-License-Identifier: AGPL-3.0-or-later
import json,os,subprocess,sys,time,random
from concurrent.futures import ThreadPoolExecutor
T,OUT=sys.argv[1:3]; Q=json.load(open(T+'/questions.json')); os.makedirs(T+'/'+OUT,exist_ok=True)
G={'grep':'','serena':'The Serena MCP tools (find_symbol, find_referencing_symbols, get_symbols_overview and others) resolve symbols with a language server. Prefer them for questions about symbols and references; use text search when they fall short.',
 'graph':'The code_graph MCP tool returns callers or callees from a prebuilt symbol graph, several steps in one call. Prefer it for questions about symbols and references; use text search when it falls short, for example for calls it reports as unresolved.'}
def one(a):
    arm,q=a; o=f'{T}/{OUT}/{arm}.{q["id"]}.jsonl'
    if os.path.exists(o) and '"type":"result"' in open(o).read(): return
    cmd=['claude','-p','--model',os.environ['BENCH_MODEL'],'--setting-sources','','--strict-mcp-config','--no-session-persistence','--tools','Bash,Read,Grep,Glob','--max-budget-usd','1.5','--output-format','stream-json','--verbose','--permission-mode','dontAsk','--allowedTools','Bash,Read,Grep,Glob'+('' if arm=='grep' else ',mcp__'+arm)]
    if arm!='grep': cmd+=['--mcp-config',f'{T}/{arm}.json','--append-system-prompt',G[arm]]
    t=time.time()
    with open(o,'w') as f:
        try: rc=subprocess.run(cmd,input=q['prompt'],text=True,cwd=T+'/repo',stdout=f,stderr=subprocess.STDOUT,timeout=600,env=dict(os.environ,MCP_TIMEOUT='120000',MCP_TOOL_TIMEOUT='180000')).returncode
        except subprocess.TimeoutExpired: rc='timeout'
    print(arm,q['id'],rc,'%.0fs'%(time.time()-t),flush=True)
only=sys.argv[3:]
light=[(a,q) for q in Q for a in('grep','graph') if not only or q['id'] in only]; heavy=[('serena',q) for q in Q if not only or q['id'] in only]
random.Random(1).shuffle(light)
with ThreadPoolExecutor(3) as A, ThreadPoolExecutor(2) as B: list(A.map(one,light)) if 0 else [f.result() for f in [A.submit(one,x) for x in light]+[B.submit(one,x) for x in heavy]]
