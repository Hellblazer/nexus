// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Stream;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, P41-R), item 2: <b>report mode</b> (RDR-258 rule (h)). An object built through a convenience constructor that
 * passes {@code Gate3.never()} reads collection NAMES for ever, and after step 2 of the drop that read fails 42703. The convenience constructors
 * are for tests; production builds each of these classes with the real gate ({@code Main} builds one {@code Gate3}, {@code NexusService} hands it to every
 * repository).
 *
 * <p>This is a source scan, the pattern of {@code RawSqlGateTest}: it finds, in {@code service/src/main/java}, every constructor whose body passes
 * {@code Gate3.never()} (the convenience constructors), and every {@code new <Class>(...)} in main of one of those classes, and reports a call whose argument
 * count is one of the convenience arities of its class and not one of its other constructors' (the call can only be the convenience constructor). A call whose
 * arity both kinds share is listed as ambiguous (types decide it, which a text scan cannot); it is printed, not failed.
 *
 * <ul>
 *   <li>Owner: tamsin (nexus-p2m1x.35). Incident: pyrrho's P4.1 recompile finding and the drop arming review, 2026-12-06: five repositories and the
 *       service carry a {@code Gate3.never()} convenience constructor and nothing said no production path uses one.</li>
 *   <li>Report mode (RDR-258 rule (h)): a violation is printed ({@code GATE3-NEVER-CTOR-VIOLATION}), not failed. Alarm line 41 (the recompile
 *       report's line); this scan's measured value is 0. The test fails only on non-vacuity (it found the constructors and the call sites) and
 *       on its falsifier. Enforcing at the P4.1 arming / hold-lift commit: 0 violations then fails the test.</li>
 *   <li>The correctness property (the five classes, as production builds them, read by id once gate 3 holds) is a behaviour property, not a
 *       text one: see {@code Rdr229P40StageBReadGateIntegrationTest} and {@code Rdr229P41AspectQueueDrainEngineWiringIntegrationTest}; the source pins are
 *       {@code ProductionGate3WiringTest} and {@code MainGate3WiringTest}.</li>
 *   <li>Not covered: a static factory or a static query-builder overload that defaults the gate ({@code PciReconciler.create}'s shorter forms,
 *       {@code PgVectorRepository.getWhereCondition(ch, where)}, {@code QuarantineOrigin}, {@code LegacyChunkSurvey}, and others): no constructor, no object holds the
 *       name path past the call, and each one's callers were read by hand for this bead (hand-back).</li>
 * </ul>
 */
class Gate3NeverConstructorsNotBuiltByMainTest {

    private static final Path MAIN = Path.of("src/main/java");
    private static final int MIN_CONVENIENCE_CONSTRUCTORS = 20;
    private static final int MIN_CALL_SITES = 25;

    /** {@code direct}: the body names {@code Gate3.never()}; {@code delegates}: the argument counts of the {@code this(...)} calls in the body. */
    record Ctor(String cls, int arity, boolean direct, List<Integer> delegates, String where) { }

    @Test
    void noMainSourceBuildsAnObjectThroughAGate3NeverConvenienceConstructor() throws IOException {

        Map<Path, String> sources = new LinkedHashMap<>();
        try (Stream<Path> walk = Files.walk(MAIN)) {
            for (Path p : walk.filter(x -> x.toString().endsWith(".java")).sorted().toList()) {
                sources.put(p, blank(Files.readString(p)));
            }
        }
        Scan r = scan(sources);
        Map<String, TreeSet<Integer>> convenience = r.convenience();
        Map<String, TreeSet<Integer>> others = r.others();
        long convenienceConstructors = r.convenienceConstructors();
        int callSites = r.callSites();
        List<String> violations = new ArrayList<>(r.violations());
        List<String> ambiguous = r.ambiguous();
        // the one exempt site: PciReconciler's shorter static create(...) overloads are a test seam; production calls the nine-argument one (the gated form)
        List<String> exempt = violations.stream().filter(v -> v.contains("vectors/PciReconciler.java:") && v.endsWith(" new PciReconciler/10")).toList();
        violations.removeAll(exempt);
        List<Integer> createArities = new ArrayList<>();
        for (String text : sources.values()) {
            Matcher cm = Pattern.compile("\\bPciReconciler\\.create\\s*\\(").matcher(text);
            while (cm.find()) {
                createArities.add(args(text, cm.end() - 1).size());
            }
        }

        System.err.printf("GATE3-NEVER-CTOR-REPORT owner=tamsin alarm_line=41 measured=%d main_files=%d convenience_constructors=%d classes=%d call_sites_examined=%d violations=%d ambiguous=%d%n",
            violations.size(), sources.size(), convenienceConstructors, convenience.size(), callSites, violations.size(), ambiguous.size());
        convenience.forEach((c, arities) -> System.err.println("GATE3-NEVER-CTOR-CLASS " + c + " convenience arities " + arities + " other arities " + others.getOrDefault(c, new TreeSet<>())));
        ambiguous.forEach(a -> System.err.println("GATE3-NEVER-CTOR-AMBIGUOUS " + a));
        exempt.forEach(x -> System.err.println("GATE3-NEVER-CTOR-EXEMPT " + x + " (PciReconciler.create's short overloads; main calls create with " + createArities + " arguments)"));
        violations.forEach(v -> System.err.println("GATE3-NEVER-CTOR-VIOLATION " + v));

        assertThat(convenienceConstructors).as("non-vacuity: the scan found the Gate3.never() convenience constructors").isGreaterThanOrEqualTo(MIN_CONVENIENCE_CONSTRUCTORS);
        assertThat(convenience.keySet()).as("the five classes of the bead are among them").contains("AspectRepository", "CatalogRepository", "ChashRepository", "AspectQueueDrain", "NexusService");
        assertThat(callSites).as("non-vacuity: the scan found main's constructions of those classes").isGreaterThanOrEqualTo(MIN_CALL_SITES);
        assertThat(createArities).as("main calls PciReconciler.create at least once (non-vacuity of the exemption)")
            .isNotEmpty();
        createArities.stream().filter(n -> n != 9).forEach(n -> System.err.println("GATE3-NEVER-CTOR-VIOLATION PciReconciler.create called with " + n
            + " arguments: the short overloads build with Gate3.never() (the production form takes 9)"));
        // violations are printed above (report mode, rule (h)); the assertion that main has none returns at the P4.1 arming commit
    }

    /** What a scan of {@code sources} found. */
    record Scan(long convenienceConstructors, Map<String, TreeSet<Integer>> convenience, Map<String, TreeSet<Integer>> others, int callSites,
                List<String> violations, List<String> ambiguous) { }

    static Scan scan(Map<Path, String> sources) {
        List<Ctor> ctors = new ArrayList<>();
        sources.forEach((p, text) -> declaredConstructors(p, text, ctors));
        // a constructor is a convenience one when its body names Gate3.never(), or delegates (this(...)) to the arity of a convenience constructor of its class
        // that no other constructor of the class shares: a chain of shorter forms ends in the same never()
        java.util.Set<Ctor> conv = new java.util.LinkedHashSet<>();
        ctors.stream().filter(Ctor::direct).forEach(conv::add);
        for (boolean grew = true; grew; ) {
            grew = false;
            for (Ctor c : ctors) {
                if (conv.contains(c)) {
                    continue;
                }
                for (int d : c.delegates()) {
                    boolean targetConvenience = conv.stream().anyMatch(x -> x.cls().equals(c.cls()) && x.arity() == d);
                    boolean targetOther = ctors.stream().anyMatch(x -> x.cls().equals(c.cls()) && x.arity() == d && !conv.contains(x));
                    if (targetConvenience && !targetOther) {
                        grew |= conv.add(c);
                        break;
                    }
                }
            }
        }
        Map<String, TreeSet<Integer>> convenience = new TreeMap<>();
        Map<String, TreeSet<Integer>> others = new TreeMap<>();
        for (Ctor c : ctors) {
            (conv.contains(c) ? convenience : others).computeIfAbsent(c.cls(), k -> new TreeSet<>()).add(c.arity());
        }
        long convenienceConstructors = conv.size();

        List<String> violations = new ArrayList<>();
        List<String> ambiguous = new ArrayList<>();
        int callSites = 0;
        for (var e : sources.entrySet()) {
            for (String cls : convenience.keySet()) {
                Matcher m = Pattern.compile("\\bnew\\s+(?:[\\w]+\\.)*" + cls + "\\s*(?:<[^>()]*>)?\\s*\\(").matcher(e.getValue());
                while (m.find()) {
                    List<String> given = args(e.getValue(), m.end() - 1);
                    int arity = given.size();
                    callSites++;
                    if (given.stream().anyMatch(a -> a.toLowerCase(java.util.Locale.ROOT).contains("gate3"))) {
                        continue;   // a call that hands a gate on is the gated constructor, whatever its arity shares
                    }
                    String where = e.getKey() + ":" + line(e.getValue(), m.start()) + " new " + cls + "/" + arity;
                    boolean isConvenience = convenience.get(cls).contains(arity);
                    boolean isOther = others.getOrDefault(cls, new TreeSet<>()).contains(arity);
                    if (isConvenience && !isOther) {
                        violations.add(where);
                    } else if (isConvenience) {
                        ambiguous.add(where);
                    }
                }
            }
        }

        return new Scan(convenienceConstructors, convenience, others, callSites, violations, ambiguous);
    }

    /** The falsifier: the scan flags a call of a convenience constructor and passes a call of the gated one. */
    @Test
    void theScanFlagsAConvenienceCallAndPassesAGatedOne() {
        String cls = "class Repo {\n  Repo(Scope s) {\n    this(s, Gate3.never());\n  }\n  Repo(Scope s, Gate3 g) {\n    this.g = g;\n  }\n  Repo(Scope s, Gate3 g, Guard r) {\n    this(s, g);\n  }\n}\n";
        String chained = "class Svc {\n  Svc(int a) {\n    this(a, null);\n  }\n  Svc(int a, Object b) {\n    this(a, b, Gate3.never());\n  }\n  Svc(int a, Object b, Gate3 g) {\n  }\n}\n";
        String bad = "class Use {\n  void f() {\n    new Repo(scope);\n    new Svc(1);\n    new Svc(1, null);\n  }\n}\n";
        String good = "class Use2 {\n  void f() {\n    new Repo(scope, gate, new java.util.HashMap<String, Long>());\n    new Repo(scope, gate);\n    new Svc(1, null, g);\n  }\n}\n";
        Scan r = scan(Map.of(Path.of("Repo.java"), blank(cls), Path.of("Svc.java"), blank(chained), Path.of("Use.java"), blank(bad), Path.of("Use2.java"), blank(good)));
        assertThat(r.convenience().keySet()).containsExactly("Repo", "Svc");
        assertThat(r.convenience().get("Repo")).containsExactly(1);
        assertThat(r.convenience().get("Svc")).containsExactly(1, 2);
        assertThat(r.violations()).as("new Repo(scope), new Svc(1), new Svc(1, null)").hasSize(3);
        assertThat(r.callSites()).isEqualTo(3 + 3);
    }

    /** Appends every constructor of the file's own class: its arity and whether its body passes {@code Gate3.never()}. */
    private static void declaredConstructors(Path file, String text, List<Ctor> out) {
        String cls = file.getFileName().toString().replace(".java", "");
        Matcher m = Pattern.compile("(?m)^[ \\t]*(?:public\\s+|protected\\s+|private\\s+)?" + cls + "\\s*\\(").matcher(text);
        while (m.find()) {
            int open = m.end() - 1;
            int close = matching(text, open, '(', ')');
            int brace = text.indexOf('{', close);
            if (close < 0 || brace < 0 || !text.substring(close + 1, brace).replaceAll("throws\\s+[\\w.,\\s]+", "").isBlank()) {
                continue;   // a call or a method with the class's name, not a declaration
            }
            int end = matching(text, brace, '{', '}');
            String body = text.substring(brace, end + 1);
            List<Integer> delegates = new ArrayList<>();
            Matcher t = Pattern.compile("\\bthis\\s*\\(").matcher(body);
            while (t.find()) {
                delegates.add(args(body, t.end() - 1).size());
            }
            out.add(new Ctor(cls, args(text, open).size(), body.contains("Gate3.never()"), delegates, file + ":" + line(text, m.start())));
        }
    }

    /** The top-level arguments of the call or declaration whose '(' is at {@code open}. */
    private static List<String> args(String text, int open) {
        int close = matching(text, open, '(', ')');
        String inside = text.substring(open + 1, close).strip();
        List<String> out = new ArrayList<>();
        if (inside.isEmpty()) {
            return out;
        }
        int depth = 0;
        int start = 0;
        for (int i = 0; i < inside.length(); i++) {
            char c = inside.charAt(i);
            if (c == '(' || c == '[' || c == '{') {
                depth++;
            } else if (c == ')' || c == ']' || c == '}') {
                depth--;
            } else if (c == '<' && i > 0 && (Character.isJavaIdentifierPart(inside.charAt(i - 1)) || inside.charAt(i - 1) == '.')) {
                int gt = genericEnd(inside, i);
                if (gt > 0) {
                    i = gt;
                }
            } else if (c == ',' && depth == 0) {
                out.add(inside.substring(start, i).strip());
                start = i + 1;
            }
        }
        out.add(inside.substring(start).strip());
        return out;
    }

    /** The index of the '>' closing a generic argument list that opens at {@code lt}, or -1 when it is a comparison. */
    private static int genericEnd(String s, int lt) {
        int depth = 0;
        for (int i = lt; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '<') {
                depth++;
            } else if (c == '>') {
                if (--depth == 0) {
                    return i;
                }
            } else if (!(Character.isJavaIdentifierPart(c) || c == ',' || c == ' ' || c == '.' || c == '?' || c == '[' || c == ']' || c == '&')) {
                return -1;
            }
        }
        return -1;
    }

    private static int matching(String s, int open, char o, char c) {
        int depth = 0;
        for (int i = open; i < s.length(); i++) {
            if (s.charAt(i) == o) {
                depth++;
            } else if (s.charAt(i) == c && --depth == 0) {
                return i;
            }
        }
        return -1;
    }

    private static int line(String text, int index) {
        int n = 1;
        for (int i = 0; i < index; i++) {
            if (text.charAt(i) == '\n') {
                n++;
            }
        }
        return n;
    }

    /** The source with comments, string literals and char literals blanked (length and line breaks kept), so a bracket or a name inside one is not read. */
    static String blank(String src) {
        StringBuilder out = new StringBuilder(src.length());
        int i = 0;
        while (i < src.length()) {
            char c = src.charAt(i);
            if (src.startsWith("//", i)) {
                while (i < src.length() && src.charAt(i) != '\n') {
                    out.append(' ');
                    i++;
                }
            } else if (src.startsWith("/*", i)) {
                int end = src.indexOf("*/", i + 2);
                end = end < 0 ? src.length() : end + 2;
                for (; i < end; i++) {
                    out.append(src.charAt(i) == '\n' ? '\n' : ' ');
                }
            } else if (src.startsWith("\"\"\"", i)) {
                int end = src.indexOf("\"\"\"", i + 3);
                end = end < 0 ? src.length() : end + 3;
                for (; i < end; i++) {
                    out.append(src.charAt(i) == '\n' ? '\n' : ' ');
                }
            } else if (c == '"' || c == '\'') {
                out.append(c);
                i++;
                while (i < src.length() && src.charAt(i) != c) {
                    if (src.charAt(i) == '\\') {
                        out.append(' ');
                        i++;
                    }
                    out.append(i < src.length() && src.charAt(i) == '\n' ? '\n' : ' ');
                    i++;
                }
                if (i < src.length()) {
                    out.append(c);
                    i++;
                }
            } else {
                out.append(c);
                i++;
            }
        }
        return out.toString();
    }
}
