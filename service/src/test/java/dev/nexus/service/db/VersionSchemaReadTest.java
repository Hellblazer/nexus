// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.db.ScriptedConnections.Script;
import dev.nexus.service.db.ScriptedConnections.Scripted;
import dev.nexus.service.http.VersionHandler;
import org.junit.jupiter.api.Test;

import static dev.nexus.service.db.ScriptedConnections.sqlState;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-lyfv5: {@code /version}'s schema identity is kept for the life of the process once it has been read, and a
 * read that failed is not kept, so one dead connection at first contact does not blank it until the next restart.
 */
class VersionSchemaReadTest {

    @Test
    void aFailedReadIsNotKeptAndASuccessfulOneIs() {
        var script = new Script(n -> n == 0
            ? Scripted.failingFirstStatement(sqlState("57P01"))
            : Scripted.answering("7"));
        var handler = new VersionHandler(script.dataSource());

        assertThat(handler.schemaChangesetCount()).as("the read failed").isNull();
        assertThat(handler.schemaChangesetCount()).as("read again").isEqualTo(7L);
        assertThat(handler.schemaChangesetCount()).isEqualTo(7L);

        assertThat(script.borrowed).as("the success is kept").hasSize(2);
    }
}
