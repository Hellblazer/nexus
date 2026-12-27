// SPDX-License-Identifier: AGPL-3.0-or-later
// Every method call and constructor call javac can attribute: file, line, column, owner class, name, parameter count, in-repo flag.
import com.sun.source.tree.*; import com.sun.source.util.*; import com.sun.tools.javac.tree.*; import com.sun.tools.javac.code.*;
import javax.tools.*; import java.nio.file.*; import java.util.*; import java.io.*;
public class JavacOracle { public static void main(String[] a) throws Exception {
  var c=ToolProvider.getSystemJavaCompiler(); var fm=c.getStandardFileManager(null,null,null);
  var files=Files.readAllLines(Path.of(a[0])); var out=new PrintWriter(new BufferedWriter(new FileWriter(a[2])));
  var opts=List.of("-proc:none","-XDshould-stop.ifError=FLOW","-Xmaxerrs","1","-nowarn","-cp",Files.readString(Path.of(a[1])).trim());
  int[] errs={0}; var t=(JavacTask)c.getTask(new PrintWriter(Writer.nullWriter()),fm,d->{if(d.getKind()==Diagnostic.Kind.ERROR)errs[0]++;},opts,null,fm.getJavaFileObjectsFromStrings(files));
  var units=new ArrayList<CompilationUnitTree>(); for(var u:t.parse()) units.add(u); try{t.analyze();}catch(Throwable x){Throwable y=x;while(y.getCause()!=null)y=y.getCause();System.out.println("analyze stopped: "+y);}
  var own=new HashSet<String>(); for(var u:units) new com.sun.source.util.TreeScanner<Void,Void>(){public Void visitClass(ClassTree n,Void v){var s=((JCTree.JCClassDecl)n).sym; if(s!=null)own.add(s.flatName().toString()); return super.visitClass(n,v);}}.scan(u,null);
  int[] n={0,0,0};
  for(var u:units){ var lm=u.getLineMap(); var f=u.getSourceFile().getName();
    new com.sun.source.util.TreeScanner<Void,Void>(){
      Deque<String> enc=new ArrayDeque<>(List.of("")); Deque<String> cl=new ArrayDeque<>(List.of("?"));
      public Void visitClass(ClassTree k,Void v){var s=((JCTree.JCClassDecl)k).sym; cl.push(s==null?"?":s.flatName().toString()); enc.push(""); super.visitClass(k,v); enc.pop(); cl.pop(); return null;}
      public Void visitMethod(MethodTree k,Void v){enc.push(k.getName().toString()); super.visitMethod(k,v); enc.pop(); return null;}
      public Void visitNewClass(NewClassTree k,Void v){var j=(JCTree.JCNewClass)k; emit(j,j.pos,j.constructor); return super.visitNewClass(k,v);}
      public Void visitMemberReference(MemberReferenceTree k,Void v){var j=(JCTree.JCMemberReference)k; emit(j,j.pos,j.sym); return super.visitMemberReference(k,v);}
      void emit(JCTree at,int pos,Symbol s){ n[0]++; String o="?",nm="?"; int p=-1; boolean in=false;
        if(s!=null&&s.kind==Kinds.Kind.MTH&&s.owner instanceof Symbol.ClassSymbol cs){o=cs.flatName().toString();nm=s.name.toString();p=((Symbol.MethodSymbol)s).type.getParameterTypes().size();in=own.contains(o);n[in?1:2]++;}
        out.println(f+"\t"+lm.getLineNumber(pos)+"\t"+lm.getColumnNumber(pos)+"\t"+o+"\t"+nm+"\t"+p+"\t"+(in?1:0)+"\t"+cl.peek()+"\t"+enc.peek()+"\t"+at.getClass().getSimpleName()); }
      public Void visitMethodInvocation(MethodInvocationTree m,Void v){ var j=(JCTree)m.getMethodSelect();
        if(j instanceof JCTree.JCFieldAccess fa) emit(fa,TreeInfo.endPos(fa.selected)>0?fa.pos:fa.pos,fa.sym); else if(j instanceof JCTree.JCIdent id) emit(id,id.pos,id.sym);
        return super.visitMethodInvocation(m,v);}
    }.scan(u,null);}
  out.close(); System.out.println("files "+files.size()+" errors "+errs[0]+" calls "+n[0]+" in-repo "+n[1]+" external "+n[2]+" unattributed "+(n[0]-n[1]-n[2])); } }
