// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.

import dev.nexus.build.PgContainerRecipe;
import liquibase.Contexts;
import liquibase.Liquibase;
import liquibase.Scope;
import liquibase.database.Database;
import liquibase.database.DatabaseFactory;
import liquibase.database.jvm.JdbcConnection;
import liquibase.resource.CompositeResourceAccessor;
import liquibase.resource.DirectoryResourceAccessor;
import liquibase.resource.ResourceAccessor;
import liquibase.ui.LoggerUIService;
import org.jooq.codegen.GenerationTool;
import org.jooq.meta.jaxb.Configuration;
import org.jooq.meta.jaxb.Jdbc;
import org.slf4j.LoggerFactory;
import org.testcontainers.containers.PostgreSQLContainer;

import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.DriverManager;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.logging.Level;

/**
 * The jOOQ code generator of service/pom.xml (nexus-aca0q.3), run as a Java source-file program by
 * exec-maven-plugin in the generate-sources and generate-test-sources phases:
 *
 * <pre>
 *   java -classpath &lt;test classpath&gt; JooqCodegen.java &lt;generator.xml&gt; &lt;target dir&gt; &lt;master changelog&gt; &lt;changelog root&gt;[,&lt;root&gt;...]
 * </pre>
 *
 * <p>For a qualification run use "-" instead of a target directory and append the pair (e.g. 1.0.0-pg19).
 * The output goes into a fresh temporary directory, never Maven's stamped source tree.
 *
 * <p>It starts a throwaway digest-pinned pgvector container, applies the master changelog (resolved against the
 * changelog roots, in order, like the testcontainers-jooq-codegen-maven-plugin 0.0.4 it replaces), and runs jOOQ's
 * GenerationTool with the generator section of {@code generator.xml} against it, writing into the target
 * directory. Any failure prints its cause and exits non-zero, so Maven fails the build.
 *
 * <p>Why not the plugin: it keeps PGDATA on the image's anonymous docker volume (about 52 MB written to the
 * host disk on every codegen cache miss) and has no setting for tmpfs, memory or server flags. The container
 * comes from {@link PgContainerRecipe} (src/build/java/dev/nexus/build/PgContainerRecipe.java), the same class
 * {@code PgContainerHelper} in the test tree configures its containers with: tmpfs PGDATA, memory limit, server
 * flags, sslmode=disable, three start attempts (nexus-llba1). The JDK source launcher (JEP 458, multi-file mode,
 * JDK 22 and later) compiles the recipe with this file by finding it under this file's directory by package, so
 * it must stay at dev/nexus/build/ beside this file, and this file must be launched by its path, as the pom does.
 * The recipe is a class and not a copy because this runs before the test classes compile and cannot call the
 * helper. Left out on purpose: the DDL counter's logging collector and event trigger (a codegen run is not a
 * counted suite), and FailFastPostgreSQLContainer (a foreign server squatting the published port; it only
 * shortens a failing start).
 *
 * <p>Container cleanup: try-with-resources stops the container on every exit path this process controls, and a
 * shutdown hook stops it on SIGINT or SIGTERM (a Maven build cancelled), as a backstop for a build that runs with
 * Ryuk off: some hosts' ~/.testcontainers.properties set testcontainers.ryuk.disabled=true, so a bare Maven run on
 * such a host runs with Ryuk off, as does any build a caller starts with TESTCONTAINERS_RYUK_DISABLED=true. This repo's own builds (scripts/mvnw-leased.sh,
 * scripts/build-gate-jar.sh, the local-service gate's jar rebuild) turn Ryuk on (nexus-qrldo, nexus-hht72), which
 * reaps the container even after a SIGKILL.
 */
public final class JooqCodegen {

    /** Held so the JUL logger (weakly referenced by the LogManager) keeps the level set on it. */
    private static final java.util.logging.Logger LIQUIBASE_LOG = java.util.logging.Logger.getLogger("liquibase");

    private JooqCodegen() {}

    public static void main(String[] args) {
        int rc;
        try {
            rc = run(args);
        } catch (Throwable t) {
            System.err.println("JooqCodegen: FAILED: " + t);
            t.printStackTrace();
            rc = 1;
        }
        // Explicit exit: a leftover non-daemon thread (docker-java, a pool) must not keep a failed or finished build waiting.
        System.exit(rc);
    }

    private static int run(String[] args) throws Exception {
        if (args.length != 4 && args.length != 5) {
            System.err.println("usage: JooqCodegen.java <generator.xml> <target dir> <master changelog> <changelog root>[,<root>...] [qualification-pair]");
            return 2;
        }
        Path generator = Path.of(args[0]).toAbsolutePath();
        boolean qualification = args.length == 5;
        if (qualification && !args[1].equals("-")) {
            throw new IllegalArgumentException("Qualification requires '-' for output");
        }
        String master = args[2];
        List<Path> roots = new ArrayList<>();
        for (String r : args[3].split(",")) {
            if (!r.isBlank()) {
                roots.add(Path.of(r.strip()).toAbsolutePath());
            }
        }
        if (!Files.isRegularFile(generator)) {
            throw new IllegalArgumentException("generator configuration not found: " + generator);
        }
        if (roots.isEmpty()) {
            throw new IllegalArgumentException("no changelog root given: " + args[3]);
        }
        for (Path root : roots) {
            if (!Files.isDirectory(root)) {
                throw new IllegalArgumentException("changelog root is not a directory: " + root);
            }
        }
        if (roots.stream().noneMatch(root -> Files.isRegularFile(root.resolve(master)))) {
            throw new IllegalArgumentException("master changelog " + master + " is under none of " + roots);
        }

        quietLogging();
        long start = System.nanoTime();
        try (PostgreSQLContainer<?> pg = !qualification ? newContainer()
                : PgContainerRecipe.newContainer("JooqCodegen", args[4])) {
            Thread stopOnSignal = new Thread(pg::stop, "jooq-codegen-container-stop");
            Runtime.getRuntime().addShutdownHook(stopOnSignal);
            pg.start();
            long started = System.nanoTime();
            migrate(pg, master, roots);
            long migrated = System.nanoTime();
            if (qualification) {
                verifyPair(pg, args[4]);
            }
            Path target = qualification ? Files.createTempDirectory("jooq-" + args[4] + "-")
                : Path.of(args[1]).toAbsolutePath();
            generate(pg, generator, target);
            long done = System.nanoTime();
            System.out.printf("JooqCodegen: %s -> %s (container %d ms, changelog %d ms, jOOQ %d ms)%n",
                generator.getFileName(), target, (started - start) / 1_000_000, (migrated - started) / 1_000_000,
                (done - migrated) / 1_000_000);
        }
        return 0;
    }

    /** The recipe's container, without the DDL counter. PgContainerTmpfsGateTest compiles this and holds the result to the test factory's. */
    static PostgreSQLContainer<?> newContainer() {
        return PgContainerRecipe.newContainer("JooqCodegen");
    }

    private static void verifyPair(PostgreSQLContainer<?> pg, String expected) throws Exception {
        // The test-only changelog need not install vector. Check the default available to it in that case.
        try (var connection = DriverManager.getConnection(pg.getJdbcUrl(), pg.getUsername(), pg.getPassword());
             var sql = connection.createStatement();
             var rows = sql.executeQuery("""
                 SELECT coalesce(installed_version, default_version) || '-pg' ||
                        (current_setting('server_version_num')::int / 10000), current_setting('data_directory')
                 FROM pg_available_extensions WHERE name = 'vector'
                 """)) {
            if (!rows.next() || !expected.equals(rows.getString(1))
                    || !PgContainerRecipe.PGDATA.equals(rows.getString(2))) {
                throw new IllegalStateException("Wrong database pair or data directory for " + expected);
            }
        }
        var mount = pg.execInContainer("stat", "-f", "-c", "%T", PgContainerRecipe.PGDATA);
        if (mount.getExitCode() != 0 || !"tmpfs".equals(mount.getStdout().strip())) {
            throw new IllegalStateException("Expected tmpfs for " + expected);
        }
    }

    private static void migrate(PostgreSQLContainer<?> pg, String master, List<Path> roots) throws Exception {
        List<ResourceAccessor> accessors = new ArrayList<>();
        for (Path root : roots) {
            accessors.add(new DirectoryResourceAccessor(root));
        }
        try (Connection connection = DriverManager.getConnection(pg.getJdbcUrl(), pg.getUsername(), pg.getPassword());
             CompositeResourceAccessor resources = new CompositeResourceAccessor(accessors)) {
            Database database = DatabaseFactory.getInstance().findCorrectDatabaseImplementation(new JdbcConnection(connection));
            // The default UI prints a "Running Changeset" line per changeset to stdout (about 500 lines); the logger UI
            // sends them to JUL, where quietLogging() has set WARNING.
            Scope.child(Map.of(Scope.Attr.ui.name(), new LoggerUIService()), () -> {
                try (Liquibase liquibase = new Liquibase(master, resources, database)) {
                    liquibase.update(new Contexts());
                }
            });
        }
    }

    private static void generate(PostgreSQLContainer<?> pg, Path generator, Path target) throws Exception {
        Configuration configuration;
        try (InputStream in = Files.newInputStream(generator)) {
            configuration = GenerationTool.load(in);
        }
        if (configuration.getGenerator() == null || configuration.getGenerator().getTarget() == null) {
            throw new IllegalArgumentException(generator + " has no generator/target section");
        }
        configuration.setJdbc(new Jdbc()
            .withDriver("org.postgresql.Driver")
            .withUrl(pg.getJdbcUrl())
            .withUser(pg.getUsername())
            .withPassword(pg.getPassword()));
        configuration.getGenerator().getTarget().setDirectory(target.toString());
        GenerationTool.generate(configuration);
    }

    /** Liquibase logs one INFO line per step of a walk through JUL; logback with no logback.xml on the classpath logs DEBUG. */
    private static void quietLogging() {
        System.setProperty("liquibase.command.showSummary", "OFF");
        LIQUIBASE_LOG.setLevel(Level.WARNING);
        if (LoggerFactory.getILoggerFactory() instanceof ch.qos.logback.classic.LoggerContext context) {
            context.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME).setLevel(ch.qos.logback.classic.Level.WARN);
        }
    }
}
