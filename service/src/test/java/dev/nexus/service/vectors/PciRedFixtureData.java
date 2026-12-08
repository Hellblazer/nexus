// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.ArrayList;
import java.util.List;
import java.util.Random;

/**
 * nexus-enew7 step 2: seeded synthetic vectors for a recall fixture whose real queries sit off the documents' manifold, the
 * shape the production canary saw on {@code code__1-87} (documents queried by their own vectors read 0.996 recall at ef 600;
 * the canary's ring of real query vectors read 0.97).
 *
 * <p>The documents lie near a {@code SUBSPACE}-dimensional subspace of the {@code dim}-dimensional space: a unit vector
 * drawn around one of {@code CLUSTERS} centres inside that subspace, plus a little ambient noise. A document-vector query
 * is a document. An off-manifold query keeps a small share of its energy in the subspace and the rest orthogonal to it, so
 * every document is far from it and the distances to the nearest hundreds are nearly equal: the case where a greedy graph
 * walk ranks worst. Everything is a function of the seed and the sizes, so a run is repeatable.
 */
final class PciRedFixtureData {

    static final int SUBSPACE = 24;
    static final int CLUSTERS = 30;

    private final int dim;
    private final double[][] basis;      // SUBSPACE orthonormal rows of length dim
    private final double[][] centres;    // CLUSTERS points in subspace coordinates

    PciRedFixtureData(int dim, long seed) {
        this.dim = dim;
        Random r = new Random(seed);
        this.basis = orthonormal(r, SUBSPACE, dim);
        this.centres = new double[CLUSTERS][SUBSPACE];
        for (double[] c : centres) {
            for (int i = 0; i < SUBSPACE; i++) {
                c[i] = r.nextGaussian();
            }
        }
    }

    /** {@code n} document vectors from {@code seed}: on the manifold, a little ambient noise ({@code ambient} of the energy). */
    List<float[]> documents(int n, long seed, double spread, double ambient) {
        Random r = new Random(seed);
        List<float[]> out = new ArrayList<>(n);
        for (int i = 0; i < n; i++) {
            double[] c = centres[r.nextInt(CLUSTERS)];
            double[] v = new double[dim];
            for (int s = 0; s < SUBSPACE; s++) {
                double coeff = c[s] + spread * r.nextGaussian();
                for (int d = 0; d < dim; d++) {
                    v[d] += coeff * basis[s][d];
                }
            }
            normalize(v);
            for (int d = 0; d < dim; d++) {
                v[d] += ambient * r.nextGaussian() / Math.sqrt(dim);
            }
            out.add(toUnitFloats(v));
        }
        return out;
    }

    /**
     * {@code n} query vectors off the manifold: {@code onShare} of the squared norm along a document-like direction inside the
     * subspace, the rest in a random direction orthogonal to it.
     */
    List<float[]> offManifoldQueries(int n, long seed, double onShare) {
        Random r = new Random(seed);
        List<float[]> out = new ArrayList<>(n);
        for (int i = 0; i < n; i++) {
            double[] inSub = new double[dim];
            double[] c = centres[r.nextInt(CLUSTERS)];
            for (int s = 0; s < SUBSPACE; s++) {
                double coeff = c[s] + 0.6 * r.nextGaussian();
                for (int d = 0; d < dim; d++) {
                    inSub[d] += coeff * basis[s][d];
                }
            }
            normalize(inSub);
            double[] orth = new double[dim];
            for (int d = 0; d < dim; d++) {
                orth[d] = r.nextGaussian();
            }
            for (double[] b : basis) {
                double dot = 0;
                for (int d = 0; d < dim; d++) {
                    dot += orth[d] * b[d];
                }
                for (int d = 0; d < dim; d++) {
                    orth[d] -= dot * b[d];
                }
            }
            normalize(orth);
            double a = Math.sqrt(onShare);
            double b = Math.sqrt(1 - onShare);
            double[] v = new double[dim];
            for (int d = 0; d < dim; d++) {
                v[d] = a * inSub[d] + b * orth[d];
            }
            out.add(toUnitFloats(v));
        }
        return out;
    }

    private static double[][] orthonormal(Random r, int rows, int dim) {
        double[][] m = new double[rows][dim];
        for (int i = 0; i < rows; i++) {
            for (int d = 0; d < dim; d++) {
                m[i][d] = r.nextGaussian();
            }
            for (int j = 0; j < i; j++) {
                double dot = 0;
                for (int d = 0; d < dim; d++) {
                    dot += m[i][d] * m[j][d];
                }
                for (int d = 0; d < dim; d++) {
                    m[i][d] -= dot * m[j][d];
                }
            }
            normalize(m[i]);
        }
        return m;
    }

    private static void normalize(double[] v) {
        double n = 0;
        for (double x : v) {
            n += x * x;
        }
        n = Math.sqrt(n);
        for (int i = 0; i < v.length; i++) {
            v[i] /= n;
        }
    }

    private static float[] toUnitFloats(double[] v) {
        double[] u = v.clone();
        normalize(u);
        float[] f = new float[u.length];
        for (int i = 0; i < u.length; i++) {
            f[i] = (float) u[i];
        }
        return f;
    }
}
