// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.Container.ExecResult;
import org.testcontainers.containers.PostgreSQLContainer;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.List;
import java.util.regex.Pattern;
import java.util.stream.Stream;

/**
 * nexus-xynce: every test Postgres container keeps its data directory on a size-capped
 * tmpfs, runs under a memory limit just above that cap, and turns off the durability
 * settings a throwaway cluster does not need. Before this, PGDATA lived in Docker's
 * overlay on chas's NVMe and the engine suites wrote about 50 MB/s to it (measured
 * 2026-10-19). The containers run under the Docker daemon, outside every lab-run
 * grant, so the memory limit is what bounds them; the pool reserves cap times the
 * most containers a run holds.
 *
 * <p>Two halves: a source scan that keeps {@link PgContainerHelper#newContainer} the
 * only place a Postgres container is built, and a live container that proves the
 * settings took effect.
 */
class PgContainerTmpfsGateTest {

    private static final Path PKG = Path.of("src", "test", "java", "dev", "nexus", "service");

    /** The test factory: builds the FailFast container and hands it to the recipe. It names no image and sets no flag itself. */
    private static final Path FACTORY = PKG.resolve("PgContainerHelper.java");

    /**
     * nexus-llba1: the one recipe both the factory and the codegen runner build their container from. The only file that
     * names a Postgres image or a server flag, and the only one besides the factory that may construct a container.
     */
    private static final Path RECIPE = Path.of("src", "build", "java", "dev", "nexus", "build", "PgContainerRecipe.java");

    /**
     * The subclasses that may exist. SharedDatabaseHandle never starts a container of its own; PgServerLogTest's
     * StubContainer extends FailFastPostgreSQLContainer to script an exec and is never started (nexus-t4y7b).
     * Any other file subclassing a container, FailFast included, is an offender.
     */
    private static final List<Path> SUBCLASSES = List.of(
        PKG.resolve("FailFastPostgreSQLContainer.java"), PKG.resolve("SharedDatabaseHandle.java"),
        PKG.resolve("PgServerLogTest.java"));

    /**
     * nexus-llba1 review: the recipe is public and on the test classpath; calling it directly gives a container without
     * the DDL counter's flags and wait, the FailFast wait or the server-log wiring. Only the factory may.
     */
    private static final Pattern RECIPE_CALL = Pattern.compile("\\bPgContainerRecipe\\s*\\.\\s*(newContainer|configure)\\b");

    /** Ways to get a Postgres container without the factory. */
    private static final List<Pattern> BYPASSES = List.of(
        // new PostgreSQLContainer<>(...), qualified or not, and any subclass named *PostgreSQLContainer
        Pattern.compile("new\\s+([\\w.]+\\.)?\\w*PostgreSQLContainer\\b"),
        Pattern.compile("PostgreSQLContainer\\s*::\\s*new"),
        // a GenericContainer or ImageFromDockerfile on a Postgres image, or a jdbc:tc: URL
        Pattern.compile("\"(pgvector/pgvector[^\"]*|postgres:(?!//)[^\"]+)\""),
        Pattern.compile("jdbc:tc:"),
        RECIPE_CALL);

    // \w* so a subclass of FailFastPostgreSQLContainer (the factory's own type) is caught as well.
    private static final Pattern SUBCLASSING = Pattern.compile(
        "extends\\s+([\\w.]+\\.)?\\w*PostgreSQLContainer\\b");

    /**
     * String literals, line comments and block comments in one pass, so a {@code "/*"}
     * inside a string is not read as a comment start. {@link #stripComments} keeps the
     * strings and drops the comments, so prose that names a pattern does not trip the scan.
     */
    private static final Pattern COMMENTS = Pattern.compile(
        // Unrolled string branch: one recursion per escape, not per character (the per-character form
        // overflows the stack on a long literal; DbStartClassificationGateTest, Service CI 39328496341).
        "\"[^\"\\\\]*+(?:\\\\.[^\"\\\\]*+)*+\"|'(?:\\\\.|[^'\\\\])'|//[^\\n]*|/\\*.*?\\*/", Pattern.DOTALL);

    static String stripComments(String src) {
        return COMMENTS.matcher(src).replaceAll(
            m -> m.group().startsWith("\"") || m.group().startsWith("'")
                ? java.util.regex.Matcher.quoteReplacement(m.group()) : "");
    }

    /**
     * Files that may call {@code .getLogs()}: the factory (the counter-off branch of {@code serverLog}, where
     * Docker's log IS the server log) and the test that asserts Docker's log stays empty of statements.
     */
    private static final List<Path> GET_LOGS_ALLOWED = List.of(
        FACTORY, PKG.resolve("PgServerLogTest.java"));

    // A call, or a method reference (`c::getLogs`, `PostgreSQLContainer::getLogs`) that a stream or a retry hands on (nexus-ccg9y).
    private static final Pattern GET_LOGS = Pattern.compile("\\.\\s*getLogs\\s*\\(|::\\s*getLogs\\b");

    /**
     * nexus-t4y7b: with the DDL counter on, Docker's log of a test Postgres container holds only the
     * postmaster's first lines (the server log is a file in the container), so a NEGATIVE assertion on
     * {@code getLogs()} (no deadlock, no ERROR) passes vacuously and a positive one times out. Readers call
     * {@link PgContainerHelper#serverLog}. Non-vacuity: both allowed files really contain a call, so a scan
     * that read nothing, or a pattern that stopped matching, fails here and not silently.
     */
    @Test
    void nothing_but_the_factory_and_its_pin_reads_a_containers_docker_log() throws IOException {
        Path root = Path.of("src", "test", "java");
        List<Path> files;
        try (Stream<Path> s = Files.walk(root)) {
            files = s.filter(p -> p.toString().endsWith(".java")).toList();
        }
        assertThat(files.size()).isGreaterThan(300);
        for (Path allowed : GET_LOGS_ALLOWED) {
            assertThat(files).as("the scan reaches %s", allowed).contains(allowed);
            assertThat(GET_LOGS.matcher(stripComments(Files.readString(allowed))).find())
                .as("%s calls getLogs(), so the pattern and the scan are alive", allowed).isTrue();
        }
        List<String> offenders = new ArrayList<>();
        for (Path p : files) {
            if (GET_LOGS_ALLOWED.contains(p) || p.getFileName().toString().equals("PgContainerTmpfsGateTest.java")) {
                continue;
            }
            if (GET_LOGS.matcher(stripComments(Files.readString(p))).find()) {
                offenders.add(p.toString());
            }
        }
        assertThat(offenders)
            .as("read a Postgres container's server log with PgContainerHelper.serverLog(container); "
                + "getLogs() is Docker's log, empty of statements with the counter on (nexus-sz651, nexus-t4y7b)")
            .isEmpty();
        // The pattern sees the spellings it exists for and not prose.
        for (String hit : List.of("c.getLogs()", "pg.getLogs ( )", "container\n    .getLogs()",
                "containers.stream().map(PostgreSQLContainer::getLogs)", "retry(c::getLogs)", "Supplier<String> s = c :: getLogs;",
                "map(FailFastPostgreSQLContainer::getLogs)")) {
            assertThat(GET_LOGS.matcher(stripComments(hit)).find()).as(hit).isTrue();
        }
        assertThat(GET_LOGS.matcher(stripComments("// pg.getLogs() in a comment\nvar x = serverLog(c);")).find()).isFalse();
        assertThat(GET_LOGS.matcher(stripComments("// map(Container::getLogs) in a comment\nvar x = serverLog(c);")).find()).isFalse();
        // Near misses are not reads of the Docker log.
        for (String miss : List.of("c.getLogsDir()", "x::getLogsDir", "serverLog(c)", "String getLogs = \"a\";")) {
            assertThat(GET_LOGS.matcher(stripComments(miss)).find()).as(miss).isFalse();
        }
    }

    @Test
    void only_the_factory_constructs_a_postgres_container() throws IOException {
        Path root = Path.of("src", "test", "java");
        List<Path> files;
        try (Stream<Path> s = Files.walk(root)) {
            files = s.filter(p -> p.toString().endsWith(".java")).toList();
        }
        // Non-vacuity: the scan sees the test tree, and the factory trips its own patterns.
        assertThat(files.size()).isGreaterThan(300);
        assertThat(files).contains(FACTORY);
        assertThat(RECIPE).as("the recipe, relative to service/").isRegularFile();
        String factory = stripComments(Files.readString(FACTORY));
        assertThat(BYPASSES.stream().filter(b -> b.matcher(factory).find()).count())
            .as("the factory's own construction (its image literal moved to the recipe)").isGreaterThanOrEqualTo(1);
        assertThat(RECIPE_CALL.matcher(factory).find())
            .as("the factory calls the recipe, so the recipe-call pattern is alive").isTrue();
        String recipe = stripComments(Files.readString(RECIPE));
        assertThat(BYPASSES.stream().filter(b -> b.matcher(recipe).find()).count())
            .as("the recipe's own construction and image literal").isGreaterThanOrEqualTo(2);
        // The factory hands everything about the boot to the recipe: it spells none of the recipe's flags or settings.
        for (String owned : List.of("fsync=off", "withTmpFs", "withMemory", "withStartupAttempts", "withUrlParam", "withCommand")) {
            assertThat(factory).as("the factory must not spell '%s': that is the recipe's (nexus-llba1)", owned).doesNotContain(owned);
            assertThat(recipe).as("the recipe holds '%s'", owned).contains(owned);
        }
        List<String> offenders = new ArrayList<>();
        for (Path p : files) {
            if (p.equals(FACTORY) || p.getFileName().toString().equals("PgContainerTmpfsGateTest.java")) {
                continue;
            }
            String src = stripComments(Files.readString(p));
            for (Pattern b : BYPASSES) {
                if (b.matcher(src).find()) {
                    offenders.add(p + ": " + b.pattern());
                }
            }
            if (SUBCLASSING.matcher(src).find() && !SUBCLASSES.contains(p)) {
                offenders.add(p + ": extends PostgreSQLContainer");
            }
        }
        assertThat(offenders)
            .as("build test Postgres containers through PgContainerHelper.newContainer(), "
                + "which puts PGDATA on tmpfs under a memory limit (nexus-xynce)")
            .isEmpty();
    }

    /** Positive control: every bypass spelling the scan exists for is caught, and nothing near it is. */
    @Test
    void the_scan_patterns_catch_every_bypass_spelling() {
        List<String> dodges = List.of(
            "var c = new PostgreSQLContainer<>(img);",
            "c = new org.testcontainers.containers.PostgreSQLContainer<>(img);",
            "c = new\n    PostgreSQLContainer(img);",
            "c = new MyPostgreSQLContainer(img);",
            "Function<DockerImageName, ?> f = PostgreSQLContainer :: new;",
            "new GenericContainer<>(\"pgvector/pgvector:pg17\")",
            "new GenericContainer<>(\"postgres:17\")",
            "String url = \"jdbc:tc:postgresql:17:///db\";",
            "var c = PgContainerRecipe.newContainer(\"x\");",
            "dev.nexus.build.PgContainerRecipe.newContainer(\"x\");",
            "PgContainerRecipe\n    .configure(c, \"2g\", 1L, List.of(), \"x\");",
            "PgContainerRecipe . configure(c, s, m, a, n);");
        for (String d : dodges) {
            assertThat(BYPASSES.stream().anyMatch(b -> b.matcher(stripComments(d)).find()))
                .as("caught: %s", d).isTrue();
        }
        assertThat(SUBCLASSING.matcher("class X extends org.testcontainers.containers.PostgreSQLContainer<X> {").find())
            .isTrue();
        assertThat(SUBCLASSING.matcher("private static final class S extends FailFastPostgreSQLContainer {").find())
            .as("a subclass of the factory's own container type").isTrue();
        assertThat(SUBCLASSING.matcher("class S extends dev.nexus.service.FailFastPostgreSQLContainer {").find())
            .as("the same, qualified").isTrue();
        List<String> clean = List.of(
            "String url = \"jdbc:postgresql://localhost:5432/postgres\";",
            "String u = \"postgres://u@h/db\";",
            ".withDatabaseName(\"postgres\")",
            "// new PostgreSQLContainer<>(img) in a comment",
            "/* \"pgvector/pgvector:pg17\" in a block comment */",
            "// PgContainerRecipe.newContainer(\"x\") in a comment",
            "String i = PgContainerRecipe.IMAGE;",
            "long m = PgContainerRecipe.gibibytes(\"2g\");");
        for (String c : clean) {
            assertThat(BYPASSES.stream().noneMatch(b -> b.matcher(stripComments(c)).find()))
                .as("not a bypass: %s", c).isTrue();
        }
        // A quote in a char literal must not open a fake string.
        assertThat(stripComments("char q = '\"'; var c = new PostgreSQLContainer<>(i); char r = '\"';"))
            .contains("new PostgreSQLContainer");
        // A "/*" inside a string must not swallow the code after it.
        assertThat(stripComments("String g = \"**/*.java\"; var c = new PostgreSQLContainer<>(i); // */"))
            .contains("new PostgreSQLContainer");
    }

    @Test
    void sizes_are_whole_gibibytes_only() {
        assertThat(PgContainerHelper.gibibytes("2g")).isEqualTo(2L * 1024 * 1024 * 1024);
        for (String bad : List.of("512m", "0g", "1G", "g", "1.5g")) {
            org.assertj.core.api.Assertions.assertThatThrownBy(() -> PgContainerHelper.gibibytes(bad))
                .as(bad).isInstanceOf(IllegalArgumentException.class);
        }
    }

    @Test
    void a_sized_container_must_leave_room_above_its_tmpfs() {
        org.assertj.core.api.Assertions.assertThatThrownBy(() -> PgContainerHelper.newContainer(
                org.testcontainers.utility.DockerImageName.parse(PgContainerHelper.IMAGE), "2g", 2L * 1024 * 1024 * 1024))
            .isInstanceOf(IllegalArgumentException.class);
        PostgreSQLContainer<?> big = PgContainerHelper.newContainer(
            org.testcontainers.utility.DockerImageName.parse(PgContainerHelper.IMAGE), "4g", 6L * 1024 * 1024 * 1024);
        assertThat(big.getTmpFsMapping()).containsEntry(PgContainerHelper.PGDATA, "rw,size=4g");
    }

    @Test
    void the_factory_puts_pgdata_on_a_capped_tmpfs_and_relaxes_durability() {
        PostgreSQLContainer<?> c = PgContainerHelper.newContainer();
        assertThat(c.getTmpFsMapping())
            .containsEntry(PgContainerHelper.PGDATA, "rw,size=" + PgContainerHelper.TMPFS_SIZE);
        assertThat(String.join(" ", c.getCommandParts()))
            .contains("fsync=off", "synchronous_commit=off", "full_page_writes=off",
                "max_wal_size=64MB", "min_wal_size=32MB", "wal_keep_size=0",
                "log_checkpoints=off", "checkpoint_warning=0");
        assertThat(PgContainerHelper.MEMORY_LIMIT_BYTES)
            .as("memory limit sits above the tmpfs cap, since tmpfs pages are charged to the container")
            .isGreaterThan(PgContainerHelper.tmpfsSizeBytes());
    }

    @Test
    void a_started_container_runs_on_tmpfs_with_the_settings_and_the_limit() throws Exception {
        try (PostgreSQLContainer<?> c = PgContainerHelper.newContainer()) {
            c.start();
            assertRunsOnTmpfsWithTheSettingsAndTheLimit(c, PgContainerHelper.MEMORY_LIMIT_BYTES);
            // Row 24: a parallel HNSW build takes one shared area of maintenance_work_mem in /dev/shm. At 256 MB it fails on Docker's
            // 64 MB default ("could not resize shared memory segment ... No space left on device", measured on chas 2026-11-24) and
            // builds here, with its workers. The statements are in the test resource pg-shm-parallel-hnsw.sql, run by psql in the container.
            c.copyFileToContainer(org.testcontainers.utility.MountableFile.forClasspathResource("pg-shm-parallel-hnsw.sql"), "/tmp/pg-shm-parallel-hnsw.sql");
            ExecResult build = c.execInContainer("psql", "-U", PgContainerHelper.USERNAME, "-d", PgContainerHelper.DATABASE,
                "-v", "ON_ERROR_STOP=1", "-f", "/tmp/pg-shm-parallel-hnsw.sql");
            assertThat(build.getExitCode()).as("a parallel HNSW build at maintenance_work_mem 256MB: %s", build.getStderr()).isZero();
            assertThat(build.getStderr()).as("non-vacuity: the build ran parallel").contains("using 2 parallel workers");
        }
    }

    /** The jOOQ code generator's source program (nexus-aca0q.3), compiled by the next test; it cannot be called at build time of the tests. */
    private static final Path RUNNER = Path.of("src", "build", "java", "JooqCodegen.java");

    /** The directory the JDK source launcher resolves the runner's sibling classes from: the runner's own. */
    private static final Path RUNNER_SOURCE_ROOT = RUNNER.getParent();

    /**
     * nexus-lywcf, nexus-llba1: the codegen runner builds its container from {@link dev.nexus.build.PgContainerRecipe},
     * the recipe the factory uses, and the runner is a separate program that runs before the test classes compile. This
     * compiles the runner's source with the JDK compiler on the test classpath, its source path the runner's directory
     * (as the source launcher resolves a sibling, JEP 458), loads it, takes the container from its own
     * {@code newContainer()}, and holds that container to the factory's: same image, tmpfs mapping and server command,
     * and the same live assertions once started. If either side stops going through the recipe (an override, a flag
     * added in one place) the equality fails here. A JRE-only JVM (no compiler) or a missing source file fails; it
     * does not skip.
     *
     * <p>Launcher resolution: the test classpath already holds the compiled recipe (src/build/java is a test source
     * root), so a plain {@code -sourcepath} would compile with or without the sibling lookup. {@code -Xprefer:source}
     * makes javac take the source over the class it finds on the classpath, and the test asserts that the recipe
     * class was produced into the output directory, i.e. compiled from {@code RUNNER_SOURCE_ROOT/dev/nexus/build/}.
     * Drop the sourcepath, move the recipe out of the runner's directory or change its package, and it fails.
     */
    @Test
    void the_codegen_runners_started_container_runs_on_tmpfs_with_the_settings_and_the_limit() throws Exception {
        assertThat(RUNNER).as("the codegen runner source, relative to service/").isRegularFile();
        javax.tools.JavaCompiler compiler = javax.tools.ToolProvider.getSystemJavaCompiler();
        assertThat(compiler)
            .as("the test JVM must be a JDK: a JRE-only JVM has no compiler, and this gate does not skip")
            .isNotNull();
        String classpath = System.getProperty("java.class.path");
        String surefire = System.getProperty("surefire.test.class.path");
        if (surefire != null && !surefire.isBlank()) {
            classpath = classpath + java.io.File.pathSeparator + surefire;
        }
        Path out = Files.createTempDirectory("jooq-codegen-runner-gate");
        try {
            java.io.StringWriter diagnostics = new java.io.StringWriter();
            Boolean compiled = compiler.getTask(diagnostics, null, null,
                List.of("-proc:none", "-nowarn", "-d", out.toString(), "-classpath", classpath,
                    "-sourcepath", RUNNER_SOURCE_ROOT.toString(), "-Xprefer:source"),
                null, List.of(new SourceFile(RUNNER))).call();
            assertThat(compiled).as("the runner compiles on the test classpath: %s", diagnostics).isTrue();
            assertThat(out.resolve("dev/nexus/build/PgContainerRecipe.class"))
                .as("the runner's sibling recipe was compiled from source, found by package under the runner's directory"
                    + " (the way the source launcher finds it), not taken from the test classpath")
                .isRegularFile();
            try (java.net.URLClassLoader loader = new java.net.URLClassLoader(
                    new java.net.URL[] {out.toUri().toURL()}, PgContainerTmpfsGateTest.class.getClassLoader())) {
                Class<?> runner = loader.loadClass("JooqCodegen");
                assertThat(runner.getClassLoader()).as("the runner class is the freshly compiled one").isSameAs(loader);
                // Qualification must never write to the caller's stamped Maven output.
                var run = runner.getDeclaredMethod("run", String[].class);
                run.setAccessible(true);
                String[] args = {"src/build/jooq/jooq-main.xml", out.toString(),
                    "db/changelog/db.changelog-master.xml", "src/main/resources", "1.0.0-pg19"};
                org.assertj.core.api.Assertions.assertThatThrownBy(() -> run.invoke(null, (Object) args))
                    .hasRootCauseMessage("Qualification requires '-' for output");
                java.lang.reflect.Method factory = runner.getDeclaredMethod("newContainer");
                factory.setAccessible(true);
                try (PostgreSQLContainer<?> c = (PostgreSQLContainer<?>) factory.invoke(null)) {
                    // Configured state, before any container starts: the same tmpfs mapping and server flags as the factory's.
                    PostgreSQLContainer<?> reference = PgContainerHelper.newContainer();
                    assertThat(c.getDockerImageName()).isEqualTo(reference.getDockerImageName());
                    assertThat(c.getTmpFsMapping()).isEqualTo(reference.getTmpFsMapping());
                    assertThat(c.getLabels()).containsEntry("dev.nexus.test.caller", "JooqCodegen");
                    // Equality, not containment (nexus-lywcf review): the runner's command must be exactly the factory's
                    // base command, the part before the DDL counter's extras (present only when DdlCounts is on), so a
                    // flag dropped or added on either side fails here, not only the ones the live SHOW checks read.
                    List<String> factoryParts = List.of(reference.getCommandParts());
                    int counterStart = factoryParts.indexOf("log_statement=ddl");
                    List<String> factoryBase = counterStart < 0 ? factoryParts : factoryParts.subList(0, counterStart - 1);
                    assertThat(List.of(c.getCommandParts())).as("the runner's server command equals the factory's base command")
                        .isEqualTo(factoryBase);
                    c.start();
                    assertRunsOnTmpfsWithTheSettingsAndTheLimit(c, PgContainerHelper.MEMORY_LIMIT_BYTES);
                }
            }
        } finally {
            try (Stream<Path> s = Files.walk(out)) {
                s.sorted(java.util.Comparator.reverseOrder()).forEach(p -> p.toFile().delete());
            }
        }
    }

    /** A source file on disk as a compilation unit. */
    private static final class SourceFile extends javax.tools.SimpleJavaFileObject {
        private final Path path;

        SourceFile(Path path) {
            super(path.toAbsolutePath().toUri(), Kind.SOURCE);
            this.path = path;
        }

        @Override
        public CharSequence getCharContent(boolean ignoreEncodingErrors) throws IOException {
            return Files.readString(path);
        }
    }

    /**
     * The live properties every test Postgres container must have, for the helper's container and the codegen
     * runner's alike: PGDATA a tmpfs mount, the relaxed server settings in force, and the Docker memory and swap
     * limits both equal to {@code expectedMemory}.
     */
    private static void assertRunsOnTmpfsWithTheSettingsAndTheLimit(PostgreSQLContainer<?> c, long expectedMemory)
            throws Exception {
        ExecResult mounts = c.execInContainer("cat", "/proc/mounts");
        assertThat(mounts.getStdout().lines()
            .filter(l -> l.split(" ").length > 2 && l.split(" ")[1].equals(PgContainerHelper.PGDATA))
            .map(l -> l.split(" ")[2]))
            .as("PGDATA mount type")
            .containsExactly("tmpfs");
        ExecResult pgdata = c.execInContainer("sh", "-c", "echo $PGDATA");
        assertThat(pgdata.getStdout().strip()).isEqualTo(PgContainerHelper.PGDATA);
        try (Connection conn = c.createConnection("")) {
            assertThat(show(conn, "fsync")).isEqualTo("off");
            assertThat(show(conn, "synchronous_commit")).isEqualTo("off");
            assertThat(show(conn, "full_page_writes")).isEqualTo("off");
            assertThat(show(conn, "max_wal_size")).isEqualTo("64MB");
            assertThat(show(conn, "min_wal_size")).isEqualTo("32MB");
            assertThat(show(conn, "wal_keep_size")).isEqualTo("0");
            // Row 24: a parallel CREATE INDEX puts its shared area in /dev/shm, sized from maintenance_work_mem; Docker's 64 MB default
            // failed it under load ("could not resize shared memory segment"). The bound is every participant's share, with margin.
            long maintenance = DSL.using(conn, SQLDialect.POSTGRES).select(DSL.function("pg_size_bytes", Long.class,
                DSL.function("current_setting", String.class, DSL.val("maintenance_work_mem")))).fetchOne(0, Long.class);
            long participants = Long.parseLong(show(conn, "max_parallel_maintenance_workers")) + 1;
            assertThat(dev.nexus.build.PgContainerRecipe.SHM_SIZE_BYTES).as("/dev/shm covers maintenance_work_mem times every participant")
                .isGreaterThanOrEqualTo(2 * maintenance * participants);
        }
        ExecResult shm = c.execInContainer("sh", "-c", "df -k /dev/shm | tail -1 | awk '{print $2}'");
        assertThat(Long.parseLong(shm.getStdout().strip()) * 1024).as("the /dev/shm the server sees")
            .isEqualTo(dev.nexus.build.PgContainerRecipe.SHM_SIZE_BYTES);
        var inspect = c.getDockerClient().inspectContainerCmd(c.getContainerId()).exec();
        assertThat(inspect.getHostConfig().getShmSize()).as("the container's ShmSize").isEqualTo(dev.nexus.build.PgContainerRecipe.SHM_SIZE_BYTES);
        assertThat(inspect.getHostConfig().getMemory()).isEqualTo(expectedMemory);
        assertThat(inspect.getHostConfig().getMemorySwap())
            .as("swap capped too, so the limit is not doubled by swap")
            .isEqualTo(expectedMemory);
        assertThat(inspect.getConfig().getLabels())
            .containsEntry("dev.nexus.test.run", System.getenv().getOrDefault("NX_TEST_RUN_ID", ""));
    }

    /** A server setting as SHOW renders it, read through typed jOOQ (RawSqlGateTest forbids raw SQL here). */
    private static String show(Connection conn, String setting) {
        return DSL.using(conn, SQLDialect.POSTGRES)
            .select(DSL.function("current_setting", String.class, DSL.val(setting)))
            .fetchOne(0, String.class);
    }

    /** A 200k-character string survives and a comment after it goes, without a StackOverflowError: the per-character (?:a|b)* form overflowed the stack on long input (Service CI 39328496341) */
    @Test
    void stripComments_handlesAHugeLiteralWithoutOverflowingTheStack() {
        String big = "x".repeat(200_000);
        assertThat(stripComments("String a = \"" + big + "\"; // gone")).isEqualTo("String a = \"" + big + "\"; ");
    }

    @Test
    void qualificationUsesDistinctPinnedIndexesAndRejectsUnknownPairs() {
        var images = new java.util.HashSet<String>();
        for (String pair : List.of("0.8.7-pg17", "1.0.0-pg17", "1.0.0-pg19")) {
            String image = dev.nexus.build.PgContainerRecipe.imageFor(pair);
            assertThat(image).matches(".+@sha256:[0-9a-f]{64}");
            assertThat(images.add(image)).isTrue();
            if (pair.equals("0.8.7-pg17")) {
                assertThat(image).isEqualTo(PgContainerHelper.IMAGE);
            }
        }
        org.assertj.core.api.Assertions.assertThatIllegalArgumentException().isThrownBy(
            () -> dev.nexus.build.PgContainerRecipe.imageFor("pg17"));
    }
}
