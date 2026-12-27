# SPDX-License-Identifier: AGPL-3.0-or-later
import subprocess,time,collections
from tree_sitter_language_pack import get_parser
def run(lang,ext,pre,defs,call):
    p=get_parser(lang); fs=[f for f in subprocess.check_output(['git','ls-files',pre],text=True).split() if f.endswith(ext)]
    t=time.time();D=collections.Counter();C=[];ov=0;err=0
    for f in fs:
        r=p.parse(open(f,'rb').read()).root_node; err+=r.has_error; st=[(r,())]
        per=collections.Counter()
        while st:
            n,q=st.pop()
            if n.type in defs:
                nm=n.child_by_field_name('name'); nm=nm.text.decode() if nm else '?'; D[nm]+=1; q=q+(nm,); per[q]+=1
            elif n.type==call:
                nm=n.child_by_field_name('name'); o=n.child_by_field_name('object')
                C.append((nm.text.decode() if nm else None,o.type if o else 'none'))
            st.extend((c,q) for c in n.children)
        ov+=sum(v for v in per.values() if v>1)
    print(lang,'files',len(fs),'with parse errors',err,'%.1fs'%(time.time()-t),'defs',sum(D.values()),'overloaded',ov,'calls',len(C))
    if lang=='java':
        print(' receiver kinds',collections.Counter(o for _,o in C).most_common(6)); z=[D[n] for n,_ in C]
        print(' calls: no in-repo def',sum(x==0 for x in z),'one',sum(x==1 for x in z),'many',sum(x>1 for x in z))
run('java','.java','service/src/main',{'method_declaration','class_declaration','interface_declaration','enum_declaration','record_declaration','constructor_declaration'},'method_invocation')
run('python','.py','src',{'function_definition','class_definition'},'call')
