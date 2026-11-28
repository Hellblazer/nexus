// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.util.List;

/**
 * Loads {@code src/test/resources/seed/nexus_seed.sql}, the head-schema seeding file for test substrates (nexus-clfse.2), into one
 * session. The file defines only {@code pg_temp.nx_seed_*} functions (SECURITY INVOKER), so they live as long as the connection and
 * nothing persists; a caller loads it once per connection and calls the functions through typed jOOQ
 * ({@code DSL.function(DSL.name("pg_temp", "nx_seed_collection"), ...)}). Test substrates only: the file is never loaded against
 * production. There is no SQL string in Java: the text is the resource, run by {@link PgContainerHelper}'s one sanctioned raw execute.
 */
public final class SeedFile {

    /** The classpath name of the file. */
    public static final String RESOURCE = "/seed/nexus_seed.sql";

    private SeedFile() {}

    /** The file's text. */
    public static String text() throws Exception {
        try (InputStream in = SeedFile.class.getResourceAsStream(RESOURCE)) {
            if (in == null) {
                throw new IllegalStateException("seed file not found on the test classpath: " + RESOURCE);
            }
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
    }

    /** Loads the file into {@code conn}'s session and returns the driver's {@code SQLWarning} messages. */
    public static List<String> load(Connection conn) throws Exception {
        return PgContainerHelper.runSqlText(conn, text());
    }
}
