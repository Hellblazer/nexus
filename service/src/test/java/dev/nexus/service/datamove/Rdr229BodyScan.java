// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import java.util.ArrayList;
import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.function.BiPredicate;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.1, Phase H (nexus-p2m1x.35): the body scan of the {@code pg_proc} check. It reads the source ({@code prosrc}) of one function and says which
 * dropped column it still names and which dropped function it still calls. No database and no jOOQ: the caller (the integration test of the post-step-5 store)
 * hands in what the store knows, so every shape of the scan runs as a plain unit test ({@link Rdr229BodyScanTest}, one hit and one clean twin per arm).
 *
 * <p>What a hit is. A statement of a body (comments removed, split at {@code ;}) names a column of the {@link Dropped} list when:
 * <ul>
 *   <li>{@code qualified}: {@code table.column} or {@code schema.table.column};</li>
 *   <li>{@code alias}: {@code alias.column}, the alias the statement gives the table ({@code from nexus.topics tp});</li>
 *   <li>{@code bare}: the column, unqualified, in a statement that names the table (SQL resolves it to a column of a table in that statement), unless
 *       {@code holder} (a table of the FROM, JOIN or USING of the scope that reads the column still has a column of that name, so the name resolves there; the scope is the
 *       innermost subquery around the name, cut at a UNION, INTERSECT or EXCEPT; an INSERT or UPDATE target and a table named only in another subquery are not holders), {@code assign} (it is the target of
 *       {@code :=}, a named argument {@code =>} or an output alias {@code as collection}: not a read of a table);</li>
 *   <li>{@code insert-list}, {@code update-set}: the column list of an INSERT, the left side of a SET, and an ON CONFLICT list belong to the table written, so
 *       they are a hit for the table on the list and not a read of any other table the statement names;</li>
 *   <li>{@code new-old}: {@code NEW.column} and {@code OLD.column}, against the tables the function's triggers fire on (the {@link Fn} the caller reads from
 *       {@code pg_trigger}); a function no trigger fires {@link Fn#UNATTACHED} answers for every table, with no exemption;</li>
 *   <li>{@code transition}: a transition table alias ({@code tgnewtable}, {@code tgoldtable}) is another name of the trigger's table;</li>
 *   <li>{@code rowtype}: {@code v nexus.topics%ROWTYPE} makes {@code v.column} a read of the table ({@code nexus.topics.collection%TYPE} is a {@code qualified} one);</li>
 *   <li>{@code composite}: a declaration {@code r nexus.topics;} makes {@code r.column} a read of the table;</li>
 *   <li>{@code select-star}: {@code SELECT * INTO r FROM t}, {@code FOR r IN SELECT * FROM t} and {@code RETURNING * INTO r} make {@code r.column} a read of t.</li>
 * </ul>
 * What is text and not code: {@code comments}, and {@code raise} (a RAISE message), and every literal that is not SQL ({@code literals}: a VALUES row or a JSON key is blanked; {@code dynamic}:
 * a literal that follows {@code execute}, sits in a {@code format(} call, starts with a SQL verb or is in an EXECUTE statement stays whole, since it runs).
 * {@code quoted}: {@code "collection"} is the column, {@code "Collection"} is another identifier (but usable as an alias), and an unquoted {@code Collection} folds to the column.
 * {@code function-call}: a call {@code name(} of a dropped function, word-bounded, so {@code name_by_id(} is not it.
 *
 * <p>The list is the caller's: {@link #droppedColumns} turns the {@code p31-checks.tsv} drop list into the map of table to dropped columns, counting a column only once the
 * store no longer has it ({@code absent-only}: {@code superseded_by} is on the list only after the registry changeset has run) and leaving the four history columns out by name
 * ({@code history}).
 *
 * <p>The limits, stated: a literal handed to a variable and executed elsewhere, outside {@code format(} and not starting with a SQL verb, is blanked; a statement is split at every
 * {@code ;}, so a table in one half of a dynamic text with a {@code ;} and its column in the other is not joined; a record variable is bound by its name for the whole body, so one
 * name reused for two tables is attributed to both; {@code SELECT *} carried through a CTE or a derived table and then read as {@code x.column} is not bound to the table; an
 * {@code ON CONFLICT ON CONSTRAINT} names a constraint and no column, so it is not read; a column read through a string key ({@code to_jsonb(NEW)->>'collection'}) is a literal, and
 * literals are not code; a bare name in a scope with no FROM of its own (a correlated subquery that reads the outer row) is attributed by the statement's tables, not the outer scope's.
 */
final class Rdr229BodyScan {

    /** The arms of the scan; {@link Rdr229BodyScanTest} holds a hit and a clean twin for each and proves that switching the arm off turns one of them red. */
    static final List<String> ARMS = List.of("bare", "qualified", "alias", "insert-list", "update-set", "new-old", "transition", "rowtype",
        "select-star", "composite", "scope-split", "quoted", "dynamic", "literals", "comments", "raise", "function-call", "absent-only", "history", "holder", "assign");

    /** The history name columns the design keeps: each records the label at the time of the event (RDR-229, the pg_proc test paragraph of P4.1). */
    static final Set<String> HISTORY_COLUMNS = Set.of("relevance_log.collection", "search_telemetry.collection", "hook_failures.collection", "gc_audit.collection");

    /**
     * What the store says is dropped: the columns by table; the functions by name, each with the argument counts of its dropped overloads (an empty set: no overload of the name
     * survives, so every call counts; a set: the name has a surviving overload, so only a call with one of those counts is a call of the dropped one); and for each column name the
     * tables that still carry a column of that name (a bare name in a statement that names one of them resolves there).
     */
    record Dropped(Map<String, Set<String>> columns, Map<String, Set<Integer>> functions, Map<String, Set<String>> holders) {
        static Dropped columnsOnly(Map<String, Set<String>> columns) {
            return new Dropped(columns, Map.of(), Map.of());
        }

        /** Every call of these names counts, whatever its argument count: the names no overload of which survives. */
        static Map<String, Set<Integer>> anyArity(Collection<String> names) {
            Map<String, Set<Integer>> out = new TreeMap<>();
            names.forEach(n -> out.put(n, Set.of()));
            return out;
        }
    }

    /** What one function's triggers say: the tables they fire on and the transition table aliases they bind to a table. */
    record Fn(Set<String> triggerTables, Map<String, String> transitionAliases) {
        /** A function no trigger fires: {@code NEW}/{@code OLD} naming a dropped column of any table is a hit. */
        static final Fn UNATTACHED = new Fn(Set.of(), Map.of());

        static Fn firedOn(String... tables) {
            return new Fn(Set.of(tables), Map.of());
        }

        static Fn withTransition(String table, String alias) {
            return new Fn(Set.of(table), Map.of(alias, table));
        }
    }

    /** One finding: {@code table.column} or {@code call:name}, the line of the body (1 based) and the statement around it. */
    record Hit(String what, int line, String snippet) { }

    /** The findings and the number of non-blank statements the scan read (the non-vacuity count of a body). */
    record Result(List<Hit> hits, int statements) { }

    static final Rdr229BodyScan STANDARD = new Rdr229BodyScan(Set.of());

    private final Set<String> off;

    private Rdr229BodyScan(Set<String> off) {
        this.off = off;
    }

    /** The scan with the named arms switched off: the unit test's proof that each arm carries a case, and nothing else uses it. */
    static Rdr229BodyScan without(String... arms) {
        for (String a : arms) {
            if (!ARMS.contains(a)) throw new IllegalArgumentException("no arm " + a);
        }
        return new Rdr229BodyScan(Set.of(arms));
    }

    private boolean on(String arm) {
        return !off.contains(arm);
    }

    // -- the list ---------------------------------------------------------------------------------------------------------------------

    /**
     * The map of table to dropped columns from table/column pairs ({@code p31-checks.tsv} rows of kind NAME_ID and SUPERSEDED): a pair counts only when {@code absent} says the
     * store no longer has the column ({@code absent-only}), and the four history columns are left out by name ({@code history}).
     */
    Map<String, Set<String>> droppedColumns(Collection<String[]> tableColumn, BiPredicate<String, String> absent) {
        Map<String, Set<String>> out = new TreeMap<>();
        for (String[] tc : tableColumn) {
            if (on("history") && HISTORY_COLUMNS.contains(tc[0] + "." + tc[1])) continue;
            if (on("absent-only") && !absent.test(tc[0], tc[1])) continue;
            out.computeIfAbsent(tc[0], k -> new TreeSet<>()).add(tc[1]);
        }
        return out;
    }

    // -- the scan ---------------------------------------------------------------------------------------------------------------------

    /** The legacy line form {@code table.column: snippet}, one per table and column, for a caller that reports lines (the step-4 reader pin). */
    List<String> readsOf(String body, Dropped dropped, Fn fn) {
        Map<String, String> out = new TreeMap<>();
        for (Hit h : scan(body, dropped, fn).hits()) {
            if (!h.what().startsWith("call:")) out.putIfAbsent(h.what(), h.snippet());
        }
        List<String> rows = new ArrayList<>();
        out.forEach((k, v) -> rows.add(k + ": " + v));
        return rows;
    }

    Result scan(String body, Dropped d, Fn fn) {
        String code = lexed(body);
        List<Stmt> stmts = statements(code);
        Map<String, Hit> hits = new LinkedHashMap<>();
        Map<String, Set<String>> bound = new TreeMap<>();
        for (Stmt s : stmts) {
            bind(s, d, bound);
        }
        Set<String> trigger = fn.triggerTables();
        for (Stmt s : stmts) {
            for (var e : d.columns().entrySet()) {
                String table = e.getKey();
                Set<String> names = namesOf(table, fn);
                boolean named = names.stream().anyMatch(n -> word(n).matcher(s.text).find());
                boolean newOld = on("new-old") && (trigger.isEmpty() || trigger.contains(table));
                Set<String> qualifiers = qualifiersOf(s.text, table, names, bound, newOld);
                List<Span> spans = targetSpans(s.text);
                for (String column : e.getValue()) {
                    Matcher m = word(column).matcher(s.text);
                    while (m.find()) {
                        String before = s.text.substring(0, m.start());
                        Span span = spanAt(spans, m.start());
                        boolean hit;
                        if (span != null) {
                            hit = span.target.equals(table);
                        } else if (before.endsWith(".")) {
                            Matcher q = QUALIFIER_BEFORE.matcher(before);
                            hit = q.find() && qualifiers.contains(q.group(1));
                        } else {
                            hit = on("bare") && named && !assigned(s.text, m, before) && !holderInScope(s.text, m.start(), d, column, table);
                        }
                        if (hit) {
                            add(hits, table + "." + column, code, s, m);
                        }
                    }
                }
            }
        }
        if (on("function-call")) {
            for (var f : d.functions().entrySet()) {
                Matcher m = Pattern.compile("(?<![a-z0-9_])" + Pattern.quote(f.getKey()) + "\\s*\\(").matcher(code);
                while (m.find()) {
                    if (!f.getValue().isEmpty() && !f.getValue().contains(argumentCount(code, m.end()))) continue;
                    hits.putIfAbsent("call:" + f.getKey() + "@" + lineOf(code, m.start()), new Hit("call:" + f.getKey(), lineOf(code, m.start()), snippet(code, m.start(), m.end())));
                }
            }
        }
        return new Result(List.copyOf(hits.values()), stmts.size());
    }

    /** The number of arguments of the call whose argument list opens just before {@code from}: top level commas plus one, 0 for an empty list; a comma inside ARRAY[...] or a subscript [...] is not a separator. */
    static int argumentCount(String code, int from) {
        int depth = 1;
        int commas = 0;
        boolean any = false;
        for (int i = from; i < code.length() && depth > 0; i++) {
            char c = code.charAt(i);
            if (c == '(' || c == '[') depth++;
            else if (c == ')' || c == ']') depth--;
            else if (c == ',' && depth == 1) commas++;
            if (depth > 0 && !Character.isWhitespace(c)) any = true;
        }
        return any ? commas + 1 : 0;
    }

    private static void add(Map<String, Hit> hits, String what, String code, Stmt s, Matcher m) {
        int at = s.offset + m.start();
        hits.putIfAbsent(what + "@" + lineOf(code, at), new Hit(what, lineOf(code, at), snippet(s.text, m.start(), m.end())));
    }

    private static int lineOf(String code, int offset) {
        int line = 1;
        for (int i = 0; i < offset && i < code.length(); i++) {
            if (code.charAt(i) == '\n') line++;
        }
        return line;
    }

    private static String snippet(String text, int start, int end) {
        return text.substring(Math.max(0, start - 40), Math.min(text.length(), end + 40)).replaceAll("\\s+", " ").trim();
    }

    // -- names, qualifiers, variables ---------------------------------------------------------------------------------------------------

    private static final Set<String> NOT_AN_ALIAS = Set.of("set", "where", "on", "using", "values", "select", "join", "left", "right", "inner", "outer", "cross", "full",
        "for", "group", "order", "limit", "returning", "as", "from", "into", "and", "or", "when", "then", "else", "end", "loop", "do", "union", "except", "intersect",
        "natural", "lateral", "tablesample", "with", "is", "in", "not", "the", "rows", "offset", "having", "window", "fetch", "like", "between");

    private static final Pattern QUALIFIER_BEFORE = Pattern.compile("([a-z_][a-z0-9_]*)\\.$");
    private static final Pattern ASSIGN_AFTER = Pattern.compile("\\s*(?::=|=>)");
    private static final Pattern AS_BEFORE = Pattern.compile("(?<![a-z0-9_])as\\s+$");

    private Set<String> namesOf(String table, Fn fn) {
        Set<String> names = new TreeSet<>(Set.of(table));
        if (on("transition")) {
            fn.transitionAliases().forEach((alias, t) -> {
                if (t.equals(table)) names.add(alias);
            });
        }
        return names;
    }

    private Set<String> qualifiersOf(String text, String table, Set<String> names, Map<String, Set<String>> bound, boolean newOld) {
        Set<String> q = new TreeSet<>();
        if (on("qualified")) q.addAll(names);
        if (on("alias")) {
            for (String n : names) {
                Matcher a = Pattern.compile("(?<![a-z0-9_])" + Pattern.quote(n) + "\\s+(?:as\\s+)?([a-z_][a-z0-9_]*)").matcher(text);
                while (a.find()) {
                    if (!NOT_AN_ALIAS.contains(a.group(1))) q.add(a.group(1));
                }
            }
        }
        bound.forEach((v, tables) -> {
            if (tables.contains(table)) q.add(v);
        });
        if (newOld) {
            q.add("new");
            q.add("old");
        }
        return q;
    }

    private boolean assigned(String text, Matcher m, String before) {
        if (!on("assign")) return false;
        return ASSIGN_AFTER.matcher(text.substring(m.end())).lookingAt() || AS_BEFORE.matcher(before).find();
    }

    /**
     * Whether the bare column at {@code at} resolves to a table that still has the column: a table of the FROM, JOIN or USING of the scope that reads it. The scope is the
     * innermost parenthesised subquery around {@code at} (the statement when there is none), cut at the UNION, INTERSECT or EXCEPT that bounds it, with its own nested
     * parentheses blanked. The target of an INSERT or UPDATE is not a table of any FROM, and a table named only in another subquery or branch is not in this scope.
     */
    private boolean holderInScope(String text, int at, Dropped d, String column, String table) {
        if (!on("holder")) return false;
        Set<String> holders = d.holders().getOrDefault(column, Set.of());
        if (holders.isEmpty()) return false;
        for (String t : fromTables(scopeAround(text, at))) {
            if (!t.equals(table) && holders.contains(t)) return true;
        }
        return false;
    }

    /** The text of the scope around {@code at}, same length as the statement text up to the cut: nested parentheses blank, bounded by the set operators. */
    private static String scopeAround(String text, int at) {
        int lo = 0;
        int hi = text.length();
        java.util.ArrayDeque<Integer> open = new java.util.ArrayDeque<>();
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (c == '(') {
                open.push(i);
            } else if (c == ')' && !open.isEmpty()) {
                int o = open.pop();
                if (o < at && i > at && isSubquery(text, o + 1)) {
                    lo = o + 1;
                    hi = i;
                    break;
                }
            }
        }
        StringBuilder b = new StringBuilder(text.substring(lo, hi));
        int depth = 0;
        for (int i = 0; i < b.length(); i++) {
            char c = b.charAt(i);
            if (c == '(') {
                depth++;
                b.setCharAt(i, ' ');
            } else if (c == ')') {
                depth--;
                b.setCharAt(i, ' ');
            } else if (depth > 0) {
                b.setCharAt(i, ' ');
            }
        }
        String scope = b.toString();
        int rel = at - lo;
        int from = 0;
        int to = scope.length();
        Matcher m = SET_OPERATOR.matcher(scope);
        while (m.find()) {
            if (m.end() <= rel) from = m.end();
            else if (m.start() >= rel) {
                to = m.start();
                break;
            }
        }
        return scope.substring(from, to);
    }

    private static boolean isSubquery(String text, int from) {
        int i = from;
        while (i < text.length() && Character.isWhitespace(text.charAt(i))) i++;
        return startsWithWord(text, i, "select") || startsWithWord(text, i, "with") || startsWithWord(text, i, "values")
            || startsWithWord(text, i, "insert") || startsWithWord(text, i, "update") || startsWithWord(text, i, "delete");
    }

    private static final Pattern SET_OPERATOR = Pattern.compile("(?<![a-z0-9_])(?:union|intersect|except)(?![a-z0-9_])(?:\\s+all(?![a-z0-9_]))?");
    private static final Pattern FROM_KEYWORD = Pattern.compile("(?<![a-z0-9_])(?:from|join|using)(?![a-z0-9_])\\s*");
    private static final Pattern TABLE_REF = Pattern.compile("(?:only\\s+)?(?:[a-z_][a-z0-9_]*\\.)?([a-z_][a-z0-9_]*)");
    private static final Pattern TABLE_ALIAS = Pattern.compile("\\s+(?:as\\s+)?([a-z_][a-z0-9_]*)");
    private static final Pattern COMMA = Pattern.compile("\\s*,\\s*");

    /** The tables a scope names after FROM, JOIN and USING, with their comma lists. */
    private static Set<String> fromTables(String scope) {
        Set<String> out = new TreeSet<>();
        Matcher k = FROM_KEYWORD.matcher(scope);
        while (k.find()) {
            int pos = k.end();
            while (true) {
                Matcher r = TABLE_REF.matcher(scope).region(pos, scope.length());
                if (!r.lookingAt()) break;
                out.add(r.group(1));
                pos = r.end();
                Matcher al = TABLE_ALIAS.matcher(scope).region(pos, scope.length());
                if (al.lookingAt() && !NOT_AN_ALIAS.contains(al.group(1))) pos = al.end();
                Matcher c = COMMA.matcher(scope).region(pos, scope.length());
                if (!c.lookingAt()) break;
                pos = c.end();
            }
        }
        return out;
    }

    private static final Pattern ROWTYPE = Pattern.compile("(?<![a-z0-9_.])([a-z_][a-z0-9_]*)\\s+(?:[a-z_][a-z0-9_]*\\.)?([a-z_][a-z0-9_]*)\\s*%\\s*rowtype");
    /** A declaration {@code r nexus.topics} (the statement is the name and the table, and nothing else): r is a row of the table. */
    private static final Pattern COMPOSITE = Pattern.compile("^\\s*(?:declare\\s+)?([a-z_][a-z0-9_]*)\\s+(?:[a-z_][a-z0-9_]*\\.)?([a-z_][a-z0-9_]*)\\s*$");
    private static final String STAR = "select\\s+(?:[a-z_][a-z0-9_]*\\.)?\\*";
    private static final Pattern FOR_STAR = Pattern.compile("(?<![a-z0-9_])for\\s+([a-z_][a-z0-9_]*)\\s+in\\s+(?:execute\\s+)?\\(?\\s*" + STAR);
    private static final Pattern INTO_STAR = Pattern.compile(STAR);
    private static final Pattern INTO_VAR = Pattern.compile("(?<![a-z0-9_])into\\s+(?:strict\\s+)?([a-z_][a-z0-9_]*)");
    private static final Pattern RETURNING_STAR = Pattern.compile("returning\\s+\\*\\s+into\\s+(?:strict\\s+)?([a-z_][a-z0-9_]*)");
    private static final Pattern INSERT_INTO = Pattern.compile("(?<![a-z0-9_])insert\\s+into\\s+(?:[a-z_][a-z0-9_]*\\.)?([a-z_][a-z0-9_]*)(?:\\s+as\\s+[a-z_][a-z0-9_]*)?\\s*\\(([^()]*)\\)");
    private static final Pattern SUBQUERY_LIST = Pattern.compile("\\s*(?:select|with|values)(?![a-z0-9_])");
    private static final Pattern INSERT_ANY = Pattern.compile("(?<![a-z0-9_])insert\\s+into\\s+(?:[a-z_][a-z0-9_]*\\.)?([a-z_][a-z0-9_]*)");
    private static final Pattern ON_CONFLICT = Pattern.compile("(?<![a-z0-9_])on\\s+conflict\\s*\\(([^()]*)\\)");
    private static final Pattern UPDATE_SET = Pattern.compile("(?<![a-z0-9_])update\\s+(?:only\\s+)?(?:[a-z_][a-z0-9_]*\\.)?([a-z_][a-z0-9_]*)(?:\\s+(?:as\\s+)?[a-z_][a-z0-9_]*)?\\s+set(?![a-z0-9_])");
    private static final Pattern DO_UPDATE_SET = Pattern.compile("(?<![a-z0-9_])do\\s+update\\s+set(?![a-z0-9_])");

    /** The record variables of a statement: a %ROWTYPE variable, and what SELECT * and RETURNING * hand to a record. */
    private void bind(Stmt s, Dropped d, Map<String, Set<String>> bound) {
        String t = s.text;
        if (on("rowtype")) {
            Matcher m = ROWTYPE.matcher(t);
            while (m.find()) {
                if (d.columns().containsKey(m.group(2))) bound.computeIfAbsent(m.group(1), k -> new TreeSet<>()).add(m.group(2));
            }
        }
        if (on("composite")) {
            Matcher m = COMPOSITE.matcher(t);
            if (m.find() && d.columns().containsKey(m.group(2))) bound.computeIfAbsent(m.group(1), k -> new TreeSet<>()).add(m.group(2));
        }
        if (on("select-star")) {
            int loop = indexOfWord(t, "loop");
            String head = loop < 0 ? t : t.substring(0, loop);
            Matcher f = FOR_STAR.matcher(head);
            if (f.find()) {
                bindTo(bound, f.group(1), tablesNamed(head, d));
            } else if (INTO_STAR.matcher(head).find() && !INSERT_ANY.matcher(head).find()) {
                Matcher into = INTO_VAR.matcher(head);
                if (into.find()) bindTo(bound, into.group(1), tablesNamed(head, d));
            }
            Matcher r = RETURNING_STAR.matcher(t);
            if (r.find()) bindTo(bound, r.group(1), tablesNamed(t, d));
        }
    }

    private static void bindTo(Map<String, Set<String>> bound, String variable, Set<String> tables) {
        if (!tables.isEmpty()) bound.computeIfAbsent(variable, k -> new TreeSet<>()).addAll(tables);
    }

    private Set<String> tablesNamed(String text, Dropped d) {
        Set<String> out = new TreeSet<>();
        for (String table : d.columns().keySet()) {
            if (word(table).matcher(text).find()) out.add(table);
        }
        return out;
    }

    private static int indexOfWord(String text, String w) {
        Matcher m = word(w).matcher(text);
        return m.find() ? m.start() : -1;
    }

    // -- the names a statement writes -----------------------------------------------------------------------------------------------------

    /** A stretch of a statement that is a column list of one table: an INSERT list, an ON CONFLICT list, the left side of a SET. */
    private record Span(int start, int end, String target) { }

    private static Span spanAt(List<Span> spans, int at) {
        for (Span s : spans) {
            if (at >= s.start && at < s.end) return s;
        }
        return null;
    }

    private List<Span> targetSpans(String t) {
        List<Span> out = new ArrayList<>();
        String insertTarget = null;
        if (on("insert-list")) {
            Matcher m = INSERT_INTO.matcher(t);
            while (m.find()) {
                if (SUBQUERY_LIST.matcher(m.group(2)).lookingAt()) continue;   // INSERT INTO t (select ...) is a subquery
                insertTarget = m.group(1);
                out.add(new Span(m.start(2), m.end(2), m.group(1)));
            }
            if (insertTarget != null) {
                Matcher c = ON_CONFLICT.matcher(t);
                while (c.find()) out.add(new Span(c.start(1), c.end(1), insertTarget));
            }
        }
        if (on("update-set")) {
            Matcher u = UPDATE_SET.matcher(t);
            while (u.find()) {
                setTargets(t, u.end(), u.group(1), out);
            }
            if (insertTarget != null) {
                Matcher u2 = DO_UPDATE_SET.matcher(t);
                while (u2.find()) setTargets(t, u2.end(), insertTarget, out);
            }
        }
        return out;
    }

    private static final Pattern SET_LEFT = Pattern.compile("^\\s*(?:[a-z_][a-z0-9_]*\\.)?([a-z_][a-z0-9_]*)\\s*=(?!=)");

    /** The left sides of the assignments of the SET clause that starts at {@code from}: up to a top level WHERE, FROM or RETURNING. */
    private static void setTargets(String t, int from, String target, List<Span> out) {
        int depth = 0;
        int piece = from;
        for (int i = from; i <= t.length(); i++) {
            boolean end = i == t.length();
            if (!end) {
                char c = t.charAt(i);
                if (c == '(') depth++;
                if (c == ')') depth--;
                if (depth == 0 && (startsWithWord(t, i, "where") || startsWithWord(t, i, "from") || startsWithWord(t, i, "returning"))) end = true;
                if (depth == 0 && c == ',' ) {
                    pieceTarget(t, piece, i, target, out);
                    piece = i + 1;
                    continue;
                }
            }
            if (end) {
                pieceTarget(t, piece, i, target, out);
                return;
            }
        }
    }

    private static void pieceTarget(String t, int from, int to, String target, List<Span> out) {
        Matcher m = SET_LEFT.matcher(t.substring(from, to));
        if (m.find()) out.add(new Span(from + m.start(1), from + m.end(1), target));
    }

    private static boolean startsWithWord(String t, int i, String w) {
        return t.startsWith(w, i) && (i == 0 || !isIdentChar(t.charAt(i - 1))) && (i + w.length() >= t.length() || !isIdentChar(t.charAt(i + w.length())));
    }

    // -- statements ----------------------------------------------------------------------------------------------------------------------

    private record Stmt(String text, int offset) { }

    /**
     * The statements of a body: the text between semicolons, and (arm {@code scope-split}) cut again after a {@code LOOP}, {@code THEN}, {@code ELSE}, {@code ELSIF} or
     * {@code BEGIN} at parenthesis depth 0 outside a CASE, since a FOR ... LOOP header, the condition of an IF and the statement that follows them have no semicolon between
     * them but are separate scopes: a table the header names is not a table of the first statement of the body.
     */
    private List<Stmt> statements(String code) {
        List<Stmt> out = new ArrayList<>();
        int start = 0;
        for (int i = 0; i <= code.length(); i++) {
            if (i == code.length() || code.charAt(i) == ';') {
                String text = code.substring(start, i);
                if (on("scope-split")) {
                    cutAtScopeWords(text, start, out);
                } else if (!text.isBlank()) {
                    out.add(new Stmt(text, start));
                }
                start = i + 1;
            }
        }
        return out;
    }

    private static void cutAtScopeWords(String text, int offset, List<Stmt> out) {
        int depth = 0;
        int caseDepth = 0;
        int from = 0;
        int n = text.length();
        int i = 0;
        while (i < n) {
            char c = text.charAt(i);
            if (c == '(') {
                depth++;
                i++;
            } else if (c == ')') {
                depth--;
                i++;
            } else if (isIdentChar(c) && (i == 0 || !isIdentChar(text.charAt(i - 1)))) {
                int end = i;
                while (end < n && isIdentChar(text.charAt(end))) end++;
                String word = text.substring(i, end);
                if (depth == 0) {
                    switch (word) {
                        case "case" -> caseDepth++;
                        case "end" -> {
                            if (caseDepth > 0) {
                                caseDepth--;
                                int next = end;
                                while (next < n && Character.isWhitespace(text.charAt(next))) next++;
                                if (startsWithWord(text, next, "case")) end = next + 4;   // END CASE of a CASE statement
                            }
                        }
                        case "loop", "then", "else", "elsif", "begin" -> {
                            if (caseDepth == 0) {
                                String piece = text.substring(from, end);
                                if (!piece.isBlank()) out.add(new Stmt(piece, offset + from));
                                from = end;
                            }
                        }
                        default -> { }
                    }
                }
                i = end;
            } else {
                i++;
            }
        }
        String rest = text.substring(from);
        if (!rest.isBlank()) out.add(new Stmt(rest, offset + from));
    }

    // -- the lexer -----------------------------------------------------------------------------------------------------------------------

    private static final Pattern SQL_TEXT = Pattern.compile("^\\s*(select|insert|update|delete|with|merge|create|alter|drop|truncate)\\b", Pattern.CASE_INSENSITIVE);
    private static final Pattern EXECUTES_OR_FORMATS = Pattern.compile("(?:execute\\s+(?:format\\s*\\(\\s*)?|format\\s*\\(\\s*)$");
    private static final Pattern EXECUTE_WORD = Pattern.compile("(?<![a-z0-9_])execute(?![a-z0-9_])");
    private static final Pattern RAISE_WORD = Pattern.compile("(?<![a-z0-9_])raise(?![a-z0-9_])");
    private static final Pattern FORMAT_OPEN = Pattern.compile("(?<![a-z0-9_])format\\s*\\($");
    private static final Pattern SIMPLE_IDENT = Pattern.compile("[a-z_][a-z0-9_]*");
    private static final Pattern MIXED_CASE_IDENT = Pattern.compile("[A-Za-z_][A-Za-z0-9_]*");

    /**
     * One lexical pass over a body, so that a comment marker inside a literal and a quote inside a comment cannot misread what follows. The result is lower case for everything
     * that is not a quoted identifier, keeps the line structure of the body (a removed stretch leaves its newlines), and has: line and block comments ({@code comments}) as a space;
     * a literal that is text ({@code '...'} with {@code ''} escapes, {@code E'...'} with backslash escapes, a {@code $tag$...$tag$} body) as {@code ' '}; a literal that runs
     * ({@code dynamic}) whole; a quoted identifier ({@code quoted}) as the bare name when it is a lower case identifier, as {@code _q_<lower case>} when it is a mixed case one and as {@code "~"} when it is another identifier.
     */
    String lexed(String code) {
        StringBuilder out = new StringBuilder(code.length());
        int n = code.length();
        int i = 0;
        int depth = 0;
        int formatDepth = -1;   // the paren depth of the format( call the lexer is inside, or -1
        while (i < n) {
            char c = code.charAt(i);
            if (c == '(' || c == ')') {
                if (c == '(') {
                    depth++;
                    out.append(c);
                    if (formatDepth < 0 && FORMAT_OPEN.matcher(out).find()) formatDepth = depth;
                } else {
                    if (depth == formatDepth) formatDepth = -1;
                    depth--;
                    out.append(c);
                }
                i++;
            } else if (on("comments") && c == '-' && i + 1 < n && code.charAt(i + 1) == '-') {
                while (i < n && code.charAt(i) != '\n') i++;
                out.append(' ');
            } else if (on("comments") && c == '/' && i + 1 < n && code.charAt(i + 1) == '*') {
                int end = code.indexOf("*/", i + 2);
                int stop = end < 0 ? n : end + 2;
                blank(out, code.substring(i, stop), false);
                i = stop;
            } else if (c == '\'') {
                char prev = i > 0 ? code.charAt(i - 1) : ' ';
                boolean escapes = (prev == 'e' || prev == 'E') && (i < 2 || !isIdentChar(code.charAt(i - 2)));
                int j = i + 1;
                while (j < n) {
                    char d = code.charAt(j);
                    if (escapes && d == '\\') { j += 2; continue; }
                    if (d == '\'') {
                        if (j + 1 < n && code.charAt(j + 1) == '\'') { j += 2; continue; }
                        break;
                    }
                    j++;
                }
                int end = Math.min(j + 1, n);
                literal(out, code.substring(i + 1, Math.min(j, n)), code.substring(i, end), formatDepth >= 0);
                i = end;
            } else if (c == '$' && dollarTagAt(code, i) != null) {
                String tag = dollarTagAt(code, i);
                int close = code.indexOf(tag, i + tag.length());
                int end = close < 0 ? n : close + tag.length();
                literal(out, code.substring(i + tag.length(), close < 0 ? n : close), code.substring(i, end), formatDepth >= 0);
                i = end;
            } else if (c == '"') {
                int j = i + 1;
                while (j < n) {
                    if (code.charAt(j) == '"') {
                        if (j + 1 < n && code.charAt(j + 1) == '"') { j += 2; continue; }
                        break;
                    }
                    j++;
                }
                int end = Math.min(j + 1, n);
                out.append(fold(code.substring(i, end)));
                i = end;
            } else {
                out.append(Character.toLowerCase(c));
                i++;
            }
        }
        return out.toString();
    }

    /** A removed stretch: its newlines stay (the line of a later hit is the body's line) and one space replaces the rest. */
    private static void blank(StringBuilder out, String removed, boolean quote) {
        out.append(quote ? " ' " : " ");
        for (int k = 0; k < removed.length(); k++) {
            if (removed.charAt(k) == '\n') out.append('\n');
        }
    }

    private void literal(StringBuilder out, String content, String whole, boolean inFormatCall) {
        // a literal inside a format( call is the format text or an argument of it (format('%I', 'collection') names the column an identifier slot receives): it stays
        int lastSemi = out.lastIndexOf(";");
        String statement = out.substring(lastSemi + 1);
        boolean raising = on("raise") && RAISE_WORD.matcher(statement).find();
        boolean sql = !on("literals") || on("dynamic") && !(raising && !inFormatCall)
            && (inFormatCall || EXECUTE_WORD.matcher(statement).find() || EXECUTES_OR_FORMATS.matcher(out).find() || SQL_TEXT.matcher(content).find());
        if (sql) {
            out.append(fold(whole));
        } else {
            blank(out, whole, true);
        }
    }

    /** Lower case outside quoted identifiers; a quoted identifier as {@link #quotedIdentifier}. */
    private String fold(String text) {
        StringBuilder b = new StringBuilder(text.length());
        int n = text.length();
        int i = 0;
        while (i < n) {
            char c = text.charAt(i);
            if (c == '"') {
                int j = i + 1;
                while (j < n) {
                    if (text.charAt(j) == '"') {
                        if (j + 1 < n && text.charAt(j + 1) == '"') { j += 2; continue; }
                        break;
                    }
                    j++;
                }
                int end = Math.min(j + 1, n);
                String content = text.substring(i + 1, Math.min(j, n));
                b.append(on("quoted") ? quotedIdentifier(content) : "\"" + content.toLowerCase(Locale.ROOT) + "\"");
                i = end;
            } else {
                b.append(Character.toLowerCase(c));
                i++;
            }
        }
        return b.toString();
    }

    /** {@code "collection"} is the column: the bare name; {@code "Collection"} is another identifier, which no list names, but one a statement can use as an alias ({@code _q_collection}); {@code "a b"} is {@code "~"}. */
    private static String quotedIdentifier(String content) {
        if (SIMPLE_IDENT.matcher(content).matches()) return content;
        return MIXED_CASE_IDENT.matcher(content).matches() ? "_q_" + content.toLowerCase(Locale.ROOT) : "\"~\"";
    }

    private static boolean isIdentChar(char c) {
        return Character.isLetterOrDigit(c) || c == '_';
    }

    /** The {@code $tag$} that opens at {@code i}, or null when the dollar is not the start of a dollar quote. */
    private static String dollarTagAt(String code, int i) {
        int j = i + 1;
        while (j < code.length() && isIdentChar(code.charAt(j))) j++;
        if (j < code.length() && code.charAt(j) == '$' && (i == 0 || !isIdentChar(code.charAt(i - 1)))
            && (j == i + 1 || !Character.isDigit(code.charAt(i + 1)))) {
            return code.substring(i, j + 1);
        }
        return null;
    }

    private static Pattern word(String w) {
        return Pattern.compile("(?<![a-z0-9_])" + Pattern.quote(w) + "(?![a-z0-9_])");
    }
}
