// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.sql.SQLTransientConnectionException;

/**
 * An interactive caller waited its whole timeout at {@link LocalOnnxAdmission} and got no permit
 * (GH #1716). Retryable, like a database pool timeout: the cause is a
 * {@link SQLTransientConnectionException}, so {@code HttpUtil.isPoolExhausted} still maps it to a 503
 * at every handler. It has its own type so the log event and the 503 body can name ONNX admission
 * instead of sending the reader to the database pool, which was not the problem.
 */
public final class OnnxAdmissionTimeoutException extends RuntimeException {

    private static final long serialVersionUID = 1L;

    public OnnxAdmissionTimeoutException(String what, long timeoutMs) {
        super("local ONNX admission queue full for " + what + " after " + timeoutMs + "ms",
                new SQLTransientConnectionException(
                        "admission queue full after " + timeoutMs + "ms (retryable)"));
    }

    /** True when {@code t} or a cause (to 32 deep) is an {@link OnnxAdmissionTimeoutException}. */
    public static boolean isCausedBy(Throwable t) {
        Throwable c = t;
        for (int depth = 0; c != null && depth < 32; depth++, c = c.getCause()) {
            if (c instanceof OnnxAdmissionTimeoutException) {
                return true;
            }
        }
        return false;
    }
}
