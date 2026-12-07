"""Small dense linear algebra on plain Python lists (no numpy).

Everything here is sized for the Quant Lab's problems: a few dozen features, a few hundred assets. Matrices are
lists of row lists. Symmetric eigen-decomposition uses cyclic Jacobi rotations, which is exact enough for
covariance matrices up to a few hundred assets and has no external dependency.
"""

from __future__ import annotations

import math
from operator import mul

from ..stats import solve  # Gaussian elimination with partial pivoting


def dot(a: list[float], b: list[float]) -> float:
    return sum(map(mul, a, b))


def transpose(A: list[list[float]]) -> list[list[float]]:
    return [list(col) for col in zip(*A)] if A else []


def matvec(A: list[list[float]], x: list[float]) -> list[float]:
    return [dot(row, x) for row in A]


def matmul(A: list[list[float]], B: list[list[float]]) -> list[list[float]]:
    Bt = transpose(B)
    return [[dot(row, col) for col in Bt] for row in A]


def identity(n: int) -> list[list[float]]:
    return [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]


def scale(A: list[list[float]], s: float) -> list[list[float]]:
    return [[v * s for v in row] for row in A]


def add(A: list[list[float]], B: list[list[float]]) -> list[list[float]]:
    return [[a + b for a, b in zip(ra, rb)] for ra, rb in zip(A, B)]


def inverse(A: list[list[float]]) -> list[list[float]]:
    n = len(A)
    cols = [solve(A, [1.0 if i == j else 0.0 for i in range(n)]) for j in range(n)]
    return transpose(cols)


def quad_form(w: list[float], C: list[list[float]]) -> float:
    """wᵀ C w."""
    return dot(w, matvec(C, w))


def mean(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def variance(xs: list[float], ddof: int = 1) -> float:
    n = len(xs)
    if n <= ddof:
        return 0.0
    m = mean(xs)
    return sum((x - m) ** 2 for x in xs) / (n - ddof)


def std(xs: list[float], ddof: int = 1) -> float:
    return math.sqrt(max(0.0, variance(xs, ddof)))


def covariance_matrix(R: list[list[float]], ddof: int = 1) -> list[list[float]]:
    """R: one list per asset (equal lengths). Returns the k×k sample covariance."""
    k = len(R)
    n = len(R[0]) if k else 0
    if n <= ddof:
        return [[0.0] * k for _ in range(k)]
    means = [mean(r) for r in R]
    D = [[x - m for x in r] for r, m in zip(R, means)]
    C = [[0.0] * k for _ in range(k)]
    for a in range(k):
        for b in range(a, k):
            v = dot(D[a], D[b]) / (n - ddof)
            C[a][b] = C[b][a] = v
    return C


def correlation_matrix(C: list[list[float]]) -> list[list[float]]:
    k = len(C)
    sd = [math.sqrt(C[i][i]) if C[i][i] > 0 else 0.0 for i in range(k)]
    out = [[0.0] * k for _ in range(k)]
    for i in range(k):
        for j in range(k):
            out[i][j] = C[i][j] / (sd[i] * sd[j]) if sd[i] > 0 and sd[j] > 0 else (1.0 if i == j else 0.0)
    return out


def cov_to_corr(C):  # alias used by portfolio code
    return correlation_matrix(C)


def sym_eigen(A: list[list[float]], max_sweeps: int = 60, tol: float = 1e-11) -> tuple[list[float], list[list[float]]]:
    """Eigenvalues and eigenvectors (columns of V, returned as V with V[i][j] = component i of vector j) of a
    symmetric matrix by cyclic Jacobi rotations. Sorted by eigenvalue, largest first."""
    n = len(A)
    M = [row[:] for row in A]
    V = identity(n)
    for _ in range(max_sweeps):
        off = sum(M[i][j] ** 2 for i in range(n) for j in range(i + 1, n))
        if off < tol:
            break
        for p in range(n - 1):
            for q in range(p + 1, n):
                apq = M[p][q]
                if abs(apq) < 1e-300:
                    continue
                app, aqq = M[p][p], M[q][q]
                theta = (aqq - app) / (2 * apq)
                t = (1.0 if theta >= 0 else -1.0) / (abs(theta) + math.sqrt(theta * theta + 1.0))
                c = 1.0 / math.sqrt(t * t + 1.0)
                s = t * c
                for k in range(n):
                    mkp, mkq = M[k][p], M[k][q]
                    M[k][p] = c * mkp - s * mkq
                    M[k][q] = s * mkp + c * mkq
                for k in range(n):
                    mpk, mqk = M[p][k], M[q][k]
                    M[p][k] = c * mpk - s * mqk
                    M[q][k] = s * mpk + c * mqk
                for k in range(n):
                    vkp, vkq = V[k][p], V[k][q]
                    V[k][p] = c * vkp - s * vkq
                    V[k][q] = s * vkp + c * vkq
    vals = [M[i][i] for i in range(n)]
    order = sorted(range(n), key=lambda i: -vals[i])
    return [vals[i] for i in order], [[V[k][i] for i in order] for k in range(n)]


def cholesky(A: list[list[float]]) -> list[list[float]] | None:
    """Lower-triangular L with L Lᵀ = A, or None when A is not positive definite."""
    n = len(A)
    L = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            s = A[i][j] - sum(L[i][k] * L[j][k] for k in range(j))
            if i == j:
                if s <= 0:
                    return None
                L[i][j] = math.sqrt(s)
            else:
                L[i][j] = s / L[j][j]
    return L


def nearest_psd(C: list[list[float]], eps: float = 1e-8) -> list[list[float]]:
    """Clip negative eigenvalues so an estimated covariance can be inverted / decomposed."""
    vals, V = sym_eigen(C)
    vals = [max(v, eps) for v in vals]
    n = len(C)
    return [[sum(V[i][k] * vals[k] * V[j][k] for k in range(n)) for j in range(n)] for i in range(n)]


def shrink_covariance(C: list[list[float]], delta: float) -> list[list[float]]:
    """Ledoit-Wolf style shrinkage toward the constant-correlation target with a given intensity delta ∈ [0, 1]."""
    k = len(C)
    if k < 2:
        return C
    sd = [math.sqrt(max(C[i][i], 0.0)) for i in range(k)]
    corr = correlation_matrix(C)
    rbar = sum(corr[i][j] for i in range(k) for j in range(k) if i != j) / (k * (k - 1))
    F = [[(C[i][i] if i == j else rbar * sd[i] * sd[j]) for j in range(k)] for i in range(k)]
    return [[delta * F[i][j] + (1 - delta) * C[i][j] for j in range(k)] for i in range(k)]


# --------------------------------------------------------------------------- ranks and correlations
def rank(xs: list[float]) -> list[float]:
    """Average ranks (1-based) with ties."""
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    out = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        r = (i + j) / 2 + 1
        for k in range(i, j + 1):
            out[order[k]] = r
        i = j + 1
    return out


def pearson(a: list[float], b: list[float]) -> float | None:
    n = len(a)
    if n < 3 or n != len(b):
        return None
    ma, mb = mean(a), mean(b)
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    return cov / math.sqrt(va * vb) if va > 0 and vb > 0 else None


def spearman(a: list[float], b: list[float]) -> float | None:
    if len(a) < 3 or len(a) != len(b):
        return None
    return pearson(rank(a), rank(b))


def zscore_rows(X: list[list[float]]) -> tuple[list[list[float]], list[float], list[float]]:
    """Column-standardise a row-major matrix; returns (Z, mu, sd)."""
    n, k = len(X), len(X[0]) if X else 0
    mu = [sum(r[j] for r in X) / n for j in range(k)]
    sd = [math.sqrt(sum((r[j] - mu[j]) ** 2 for r in X) / n) or 1.0 for j in range(k)]
    return [[(r[j] - mu[j]) / sd[j] for j in range(k)] for r in X], mu, sd


def quantile(sorted_xs: list[float], q: float) -> float | None:
    n = len(sorted_xs)
    if not n:
        return None
    pos = (n - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, n - 1)
    frac = pos - lo
    return sorted_xs[lo] * (1 - frac) + sorted_xs[hi] * frac


def normal_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def normal_ppf(p: float) -> float:
    from statistics import NormalDist

    return NormalDist().inv_cdf(min(1 - 1e-12, max(1e-12, p)))
