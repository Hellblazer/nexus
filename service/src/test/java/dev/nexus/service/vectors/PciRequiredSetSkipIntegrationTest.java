// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import org.jooq.exception.DataAccessException;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.slf4j.LoggerFactory;

import java.sql.SQLException;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * A leaf whose count was cancelled is skipped, and a pass whose required set is empty says why: a skipped leaf is
 * {@code leaf_skipped}, not "no qualifying collection" (the leaf was not empty, it could not be counted), and
 * {@code pci_count_timeout} names the collection whose count was running. The cancellation is simulated at the count
 * (the reconciler's test seam) with the SQLSTATE a statement timeout carries, so it lands on a chosen collection.
 *
 * <p>Precedence: before gate 2 no leaf has an id half to require, so an empty set is expected whether or not a leaf
 * was skipped, and {@code gate2_not_held} wins over {@code leaf_skipped}. After gate 2 a skipped leaf may have owed a collection, so
 * {@code leaf_skipped} wins over {@code no_qualifying_collection} and over {@code no_leaf_processed}.
 */
@Tag("integration")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class PciRequiredSetSkipIntegrationTest extends PciIdIndexSupport {

    private ListAppender<ILoggingEvent> appender;

    @BeforeEach
    void capture() {
        appender = new ListAppender<>();
        appender.start();
        var logger = (ch.qos.logback.classic.Logger) LoggerFactory.getLogger(PciReconciler.class);
        logger.setLevel(Level.DEBUG);
        logger.addAppender(appender);
    }

    @AfterEach
    void release() {
        ((ch.qos.logback.classic.Logger) LoggerFactory.getLogger(PciReconciler.class)).detachAppender(appender);
    }

    private List<String> logs() {
        return appender.list.stream().map(ILoggingEvent::getFormattedMessage).toList();
    }

    private static DataAccessException canceled() {
        return new DataAccessException("canceling statement due to statement timeout", new SQLException("canceled", "57014"));
    }

    private String notPublished() {
        return logs().stream().filter(l -> l.contains("event=pci_required_set_not_published")).reduce((a, b) -> b).orElse("");
    }

    @Test
    void aCountTimeout_namesTheCollectionWhoseCountWasRunning() throws Exception {
        String tenant = newTenant("tonamed");
        long id = collection(tenant, name("slowone"), 300);
        PciReconciler r = reconciler(settings(16));
        r.countHookForTests = label -> {
            if (label.equals(name("slowone"))) {
                throw canceled();
            }
        };

        r.reconcileOnce();

        assertThat(logs()).anyMatch(l -> l.contains("event=pci_count_timeout") && l.contains("collection=" + name("slowone"))
            && l.contains("collection_id=" + id));
    }

    @Test
    void anEmptySet_afterGate2_withASkippedLeaf_saysLeafSkipped_andHowMany() throws Exception {
        String tenant = newTenant("toskip");
        collection(tenant, name("skipme"), 300);
        gate2 = true;
        PciReconciler r = reconciler(settings(16));
        r.countHookForTests = label -> {
            throw canceled();
        };

        r.reconcileOnce();

        assertThat(notPublished()).contains("reason=leaf_skipped").containsPattern("skipped_leaves=[1-9]");
    }

    @Test
    void anEmptySet_beforeGate2_withASkippedLeaf_stillSaysGate2NotHeld() throws Exception {
        String tenant = newTenant("toskipearly");
        collection(tenant, name("skipearly"), 300);
        gate2 = false;
        PciReconciler r = reconciler(settings(16));
        r.countHookForTests = label -> {
            throw canceled();
        };

        r.reconcileOnce();

        assertThat(notPublished()).as("an empty set is expected before gate 2, skip or not").contains("reason=gate2_not_held");
    }

    @Test
    void anEmptySet_withNothingSkipped_keepsItsReasons() throws Exception {
        String tenant = newTenant("tosmall");
        collection(tenant, name("small"), 10);
        gate2 = true;
        PciReconciler r = reconciler(settings(16));

        r.reconcileOnce();

        assertThat(notPublished()).contains("reason=no_qualifying_collection").doesNotContain("skipped_leaves=");
    }
}
