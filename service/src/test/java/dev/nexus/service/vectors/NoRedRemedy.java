// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import org.junit.jupiter.api.extension.AfterEachCallback;
import org.junit.jupiter.api.extension.BeforeEachCallback;
import org.junit.jupiter.api.extension.ExtendWith;
import org.junit.jupiter.api.extension.ExtensionContext;

import java.lang.annotation.ElementType;
import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;
import java.lang.annotation.Target;

/**
 * nexus-enew7: a test class that pins the unremedied path (an index that stays red after its REINDEX is held as
 * {@code red_unfixed} and left alone) says so with this one annotation. The shipped default is
 * {@link PciRedRemedyPolicy.Remedy#REBUILD}, which would rebuild instead and count that rebuild as a REINDEX; the remedy has its
 * own tests ({@code PciRedRemedyIntegrationTest}, {@code PciRedRemedyTest}). The pin is set before each test, ahead of the class's
 * own {@code @BeforeEach}, and reset after it.
 */
@Retention(RetentionPolicy.RUNTIME)
@Target(ElementType.TYPE)
@ExtendWith(NoRedRemedy.Pin.class)
@interface NoRedRemedy {

    final class Pin implements BeforeEachCallback, AfterEachCallback {
        @Override
        public void beforeEach(ExtensionContext context) {
            PciRedRemedyPolicy.overrideForTests(PciRedRemedyPolicy.Choice.of(PciRedRemedyPolicy.Remedy.NONE));
        }

        @Override
        public void afterEach(ExtensionContext context) {
            PciRedRemedyPolicy.resetForTests();
        }
    }
}
