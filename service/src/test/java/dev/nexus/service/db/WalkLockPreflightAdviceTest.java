// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-6np86 follow-up: where {@link WalkLockPreflight}'s refusal tells the operator to raise
 * {@code max_locks_per_transaction}. The code can tell one thing apart: whether the cluster's own
 * {@code postgresql.conf} is a readable file under {@code NX_PG_DATA_DIR}. The bundled local cluster's data directory is
 * the engine user's own, so the file is there; in the cloud the variable names a bind mount of a directory the engine
 * cannot read (mode 0700, another uid), and the server is configured some other way.
 */
class WalkLockPreflightAdviceTest {

    @Test
    void aReadablePostgresqlConfUnderTheDataDirIsNamedAsTheFileToEdit(@TempDir Path dir) throws IOException {
        Files.writeString(dir.resolve("postgresql.conf"), "# bundled\n");
        String how = WalkLockPreflight.raiseAdvice(dir.toString());
        assertThat(how).contains("in " + dir + "/postgresql.conf").contains("nx daemon service stop --with-pg")
            .contains("nx daemon service start");
    }

    @Test
    void aDataDirWithNoReadablePostgresqlConfDoesNotSendTheOperatorToEditIt(@TempDir Path dir) {
        String how = WalkLockPreflight.raiseAdvice(dir.toString());
        assertThat(how).doesNotContain("in " + dir + "/postgresql.conf").doesNotContain("nx daemon service")
            .contains("in the server's own configuration").contains("restart")
            .as("says why it is not pointing at a file").contains(dir.toString()).contains("cannot read");
    }

    @Test
    void anUnsetOrBlankDataDirKeepsTheGenericAdvice() {
        for (String v : new String[] {null, "", "   "}) {
            String how = WalkLockPreflight.raiseAdvice(v);
            assertThat(how).contains("in the server's configuration").contains("managed database's parameters")
                .doesNotContain("nx daemon service");
        }
    }
}
