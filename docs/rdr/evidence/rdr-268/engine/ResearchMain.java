// SPDX-License-Identifier: AGPL-3.0-or-later
package dev.nexus.service;

import dev.nexus.service.db.ExecuteListenerSeam;
import org.jooq.ExecuteContext;
import org.jooq.ExecuteListener;

import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.concurrent.atomic.AtomicBoolean;

/** Launch the disposable engine with an opt-in, bounded post-fetch test barrier. */
public final class ResearchMain {
    private ResearchMain() {}

    public static void main(String[] args) throws Exception {
        Path barrier = Path.of(System.getenv("RDR268_BARRIER_DIR"));
        if (!Files.isDirectory(barrier)) {
            throw new IllegalArgumentException("expected a disposable barrier directory");
        }
        var entered = new AtomicBoolean();
        ExecuteListenerSeam.set(() -> new ExecuteListener() {
            @Override
            public void fetchEnd(ExecuteContext context) {
                if (context.result() == null
                        || context.result().field("body") == null || !Files.isRegularFile(barrier.resolve("armed"))) {
                    return;
                }
                try {
                    String marker = Files.readString(barrier.resolve("armed"));
                    boolean matches = context.result().stream().anyMatch(row -> marker.equals(row.get("body")));
                    if (!matches || !entered.compareAndSet(false, true)) {
                        return;
                    }
                    Files.writeString(barrier.resolve("fetched"), marker);
                    long deadline = System.nanoTime() + Duration.ofSeconds(15).toNanos();
                    while (!Files.exists(barrier.resolve("release"))) {
                        if (System.nanoTime() >= deadline) {
                            throw new IllegalStateException("research barrier exceeded 15 seconds");
                        }
                        Thread.sleep(Duration.ofMillis(5));
                    }
                } catch (IOException failure) {
                    throw new UncheckedIOException(failure);
                } catch (InterruptedException failure) {
                    Thread.currentThread().interrupt();
                    throw new IllegalStateException("research barrier interrupted", failure);
                } finally {
                    if (entered.get() && Files.exists(barrier.resolve("release"))) {
                        entered.set(false);
                    }
                }
            }
        });
        Main.main(args);
    }
}
