// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import com.sun.net.httpserver.HttpExchange;
import dev.nexus.service.vectors.OnnxAdmissionTimeoutException;

import java.io.IOException;

/**
 * GH #1716: the typed 503 for an interactive ONNX call that waited its whole admission timeout.
 * {@link HttpUtil#sendTypedDbError} calls it from its pool-exhaustion branch, because the timeout carries a
 * {@code SQLTransientConnectionException} cause (so every {@code isPoolExhausted} site still treats it as
 * retryable). The database pool was not the problem, so the event and the body name ONNX admission.
 */
final class OnnxAdmissionReply {

    static final String BODY = "{\"error\":\"local ONNX admission queue full, retry\"}";

    private OnnxAdmissionReply() {}

    /** Sends the 503 and logs {@code event=<event>_onnx_admission_timeout} when {@code e} is an admission timeout. */
    static boolean sendIfOnnxTimeout(HttpExchange exchange, Throwable e, org.slf4j.Logger log, String event,
                                     String context) throws IOException {
        if (!OnnxAdmissionTimeoutException.isCausedBy(e)) {
            return false;
        }
        log.warn("event={}_onnx_admission_timeout {} error={}", event, context, e.getMessage());
        HttpUtil.send(exchange, 503, BODY);
        return true;
    }
}
