// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import dev.nexus.service.db.TokenStore;
import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;

/** The route-admission table of {@link IdentityHandler#admit}: which credential scope may call which route. */
class IdentityHandlerAdmitTest {

    @Test
    void renameIsTheTenantCredentialsAndTheDataCredentialsForItsOwnSeat() {
        // RDR-253 amendment (Sam 2026-12-21): the data credential reaches rename; the seat it may rename is fenced by
        // IdentityHandler.selfService once the name is resolved, not here.
        assertThat(IdentityHandler.admit(IdentityHandler.Route.RENAME, TokenStore.SCOPE_TENANT)).isTrue();
        assertThat(IdentityHandler.admit(IdentityHandler.Route.RENAME, TokenStore.SCOPE_ROOT)).isTrue();
        assertThat(IdentityHandler.admit(IdentityHandler.Route.RENAME, TokenStore.SCOPE_DATA)).isTrue();
        assertThat(IdentityHandler.admit(IdentityHandler.Route.RENAME, "other")).isFalse();
    }

    @Test
    void purgeStaysTenantOnly() {
        assertThat(IdentityHandler.admit(IdentityHandler.Route.PURGE, TokenStore.SCOPE_TENANT)).isTrue();
        assertThat(IdentityHandler.admit(IdentityHandler.Route.PURGE, TokenStore.SCOPE_ROOT)).isTrue();
        assertThat(IdentityHandler.admit(IdentityHandler.Route.PURGE, TokenStore.SCOPE_DATA)).isFalse();
    }
}
