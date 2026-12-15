// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.Field;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * nexus-zir6y: the {@code meta_delete_keys} field of {@code POST /v1/catalog/update} and {@code /update_many}.
 *
 * <p>A document's {@code meta} write is a MERGE ({@code current || incoming}) that never retracts a key, and a JSON null in the
 * incoming object stores a null under the key. {@code meta_delete_keys} is the one way to remove a key: an array of at most
 * {@value #CAP} non-blank strings, taken out of the stored value before the incoming keys are merged in (so a key named in both is
 * set). An engine without the field refuses it as a non-updatable column (400), which is the loud answer the client wants.
 */
final class CatalogMetaDeleteKeys {

    /** Most keys one update may name (the cap the chunk-metadata and manifest writes use). */
    static final int CAP = 64;

    private CatalogMetaDeleteKeys() {}

    /** The keys the update names, validated; empty when it names none. Anything but an array of non-blank strings is a caller error (400). */
    static List<String> of(Map<String, Object> fields) {
        Object raw = fields.get("meta_delete_keys");
        if (raw == null) return List.of();
        if (!(raw instanceof List<?> l)) {
            throw new IllegalArgumentException("updateDocument: 'meta_delete_keys' must be an array of strings");
        }
        if (l.size() > CAP) {
            throw new IllegalArgumentException("updateDocument: 'meta_delete_keys' has " + l.size()
                + " keys, more than the " + CAP + " allowed");
        }
        List<String> keys = new ArrayList<>(l.size());
        for (Object o : l) {
            if (!(o instanceof String k) || k.isBlank()) {
                throw new IllegalArgumentException("updateDocument: 'meta_delete_keys' must be an array of non-blank strings");
            }
            keys.add(k);
        }
        return keys;
    }

    /**
     * {@code base} with each of {@code keys} removed: the pg_catalog function behind the jsonb {@code -} operator, a typed call as the
     * chunk-metadata merge makes (no SQL template; RawSqlGateTest). The key is cast to text so the (jsonb, text) overload is chosen.
     */
    static Field<String> strip(Field<String> base, List<String> keys) {
        Field<String> out = base;
        for (String key : keys) {
            out = DSL.function("jsonb_delete", String.class, out, DSL.cast(DSL.val(key), SQLDataType.CLOB));
        }
        return out;
    }
}
