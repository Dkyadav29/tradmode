"""Unsupervised learning for risk factors and allocation (Jansen ch. 13).

* `pca`: principal components of a return (or feature) matrix via the Jacobi eigen-solver; `eigenportfolios` turn
  the leading components of the asset covariance into normalised portfolio weights (the chapter's data-driven
  risk factors).
* `kmeans` (k-means++ init, inertia, silhouette), `hierarchical` (single / complete / average / Ward linkage with
  the dendrogram leaf order used for quasi-diagonalisation), `dbscan`, `gmm` (EM with diagonal covariances).
* `hrp`: hierarchical risk parity — tree clustering on the correlation distance, quasi-diagonalise, then recursive
  bisection with inverse-variance allocation (López de Prado 2016; chapter 13 "Hierarchical clustering for optimal
  portfolios").
"""

from __future__ import annotations

import math
import random

from . import linalg as LA


# --------------------------------------------------------------------------- PCA
def pca(X: list[list[float]], n_components: int | None = None, standardize: bool = True) -> dict:
    """Rows are observations, columns variables. Returns components (rows), explained variance ratios and scores."""
    n, k = len(X), len(X[0])
    if standardize:
        Z, mu, sd = LA.zscore_rows(X)
    else:
        mu = [sum(r[j] for r in X) / n for j in range(k)]
        sd = [1.0] * k
        Z = [[r[j] - mu[j] for j in range(k)] for r in X]
    C = [[sum(Z[i][a] * Z[i][b] for i in range(n)) / (n - 1) for b in range(k)] for a in range(k)]
    vals, V = LA.sym_eigen(C)
    tot = sum(max(v, 0.0) for v in vals) or 1.0
    m = n_components or k
    comps = [[V[i][j] for i in range(k)] for j in range(m)]
    scores = [[sum(Z[i][a] * comps[j][a] for a in range(k)) for j in range(m)] for i in range(n)]
    ratios = [max(v, 0.0) / tot for v in vals[:m]]
    cum = []
    acc = 0.0
    for r in ratios:
        acc += r
        cum.append(acc)
    return {"components": comps, "explainedVariance": vals[:m], "explainedVarianceRatio": ratios, "cumulative": cum, "scores": scores, "mean": mu, "sd": sd}


def eigenportfolios(R: list[list[float]], n_portfolios: int = 4) -> dict:
    """R: one return list per asset. Eigenvectors of the covariance, normalised to sum to one (long-short where the
    signs differ), as in the chapter's eigenportfolio section. Also the share of variance each one explains."""
    C = LA.covariance_matrix(R)
    vals, V = LA.sym_eigen(C)
    k = len(R)
    tot = sum(max(v, 0.0) for v in vals) or 1.0
    ports = []
    for j in range(min(n_portfolios, k)):
        w = [V[i][j] for i in range(k)]
        s = sum(w)
        if abs(s) > 1e-9:
            w = [x / s for x in w]
        ports.append({"weights": w, "explained": max(vals[j], 0.0) / tot, "eigenvalue": vals[j]})
    return {"portfolios": ports, "eigenvalues": vals, "explainedVarianceRatio": [max(v, 0.0) / tot for v in vals]}


def ica(X: list[list[float]], n_components: int, iters: int = 200, seed: int = 0) -> dict:
    """FastICA (symmetric, tanh non-linearity) on PCA-whitened data; returns the unmixing rows and sources."""
    n, k = len(X), len(X[0])
    p = pca(X, n_components, standardize=False)
    comps = p["components"]
    whiten = [[comps[j][a] / math.sqrt(max(p["explainedVariance"][j], 1e-12)) for a in range(k)] for j in range(n_components)]
    Z = [[sum(whiten[j][a] * (X[i][a] - p["mean"][a]) for a in range(k)) for j in range(n_components)] for i in range(n)]
    rng = random.Random(seed)
    W = [[rng.gauss(0, 1) for _ in range(n_components)] for _ in range(n_components)]
    W = _orthogonalize(W)
    for _ in range(iters):
        newW = []
        for w in W:
            wx = [sum(a * b for a, b in zip(w, z)) for z in Z]
            g = [math.tanh(v) for v in wx]
            gp = [1 - t * t for t in g]
            w1 = [sum(g[i] * Z[i][j] for i in range(n)) / n - sum(gp) / n * w[j] for j in range(n_components)]
            newW.append(w1)
        W2 = _orthogonalize(newW)
        if max(abs(abs(sum(a * b for a, b in zip(W2[i], W[i]))) - 1) for i in range(n_components)) < 1e-6:
            W = W2
            break
        W = W2
    S = [[sum(a * b for a, b in zip(w, z)) for w in W] for z in Z]
    return {"unmixing": W, "sources": S, "whitening": whiten}


def _orthogonalize(W):
    # symmetric decorrelation via eigen of W Wᵀ
    k = len(W)
    WWt = [[sum(W[i][a] * W[j][a] for a in range(len(W[0]))) for j in range(k)] for i in range(k)]
    vals, V = LA.sym_eigen(WWt)
    inv_sqrt = [[sum(V[i][m] * V[j][m] / math.sqrt(max(vals[m], 1e-12)) for m in range(k)) for j in range(k)] for i in range(k)]
    return LA.matmul(inv_sqrt, W)


# --------------------------------------------------------------------------- k-means
def kmeans(X: list[list[float]], k: int, iters: int = 100, seed: int = 0, n_init: int = 3) -> dict:
    n, d = len(X), len(X[0])
    best = None
    for init in range(n_init):
        rng = random.Random(seed + init)
        centers = [list(X[rng.randrange(n)])]
        while len(centers) < k:
            dists = [min(_sq(x, c) for c in centers) for x in X]
            tot = sum(dists)
            r = rng.random() * tot
            acc = 0.0
            for i, dd in enumerate(dists):
                acc += dd
                if acc >= r:
                    centers.append(list(X[i]))
                    break
            else:
                centers.append(list(X[-1]))
        labels = [0] * n
        for _ in range(iters):
            new_labels = [min(range(k), key=lambda j: _sq(x, centers[j])) for x in X]
            if new_labels == labels and _ > 0:
                break
            labels = new_labels
            for j in range(k):
                members = [X[i] for i in range(n) if labels[i] == j]
                if members:
                    centers[j] = [sum(m[a] for m in members) / len(members) for a in range(d)]
        inertia = sum(_sq(X[i], centers[labels[i]]) for i in range(n))
        if best is None or inertia < best["inertia"]:
            best = {"labels": labels, "centers": centers, "inertia": inertia}
    best["silhouette"] = silhouette(X, best["labels"]) if n <= 400 else None
    best["sizes"] = [best["labels"].count(j) for j in range(k)]
    return best


def _sq(a, b) -> float:
    return sum((x - y) ** 2 for x, y in zip(a, b))


def silhouette(X: list[list[float]], labels: list[int]) -> float | None:
    n = len(X)
    ks = sorted(set(labels))
    if len(ks) < 2:
        return None
    D = [[math.sqrt(_sq(X[i], X[j])) for j in range(n)] for i in range(n)]
    s = []
    for i in range(n):
        own = [D[i][j] for j in range(n) if labels[j] == labels[i] and j != i]
        if not own:
            s.append(0.0)
            continue
        a = sum(own) / len(own)
        b = min(sum(D[i][j] for j in range(n) if labels[j] == kk) / labels.count(kk) for kk in ks if kk != labels[i])
        s.append((b - a) / max(a, b) if max(a, b) > 0 else 0.0)
    return sum(s) / n


def elbow(X: list[list[float]], ks=(2, 3, 4, 5, 6, 8), seed: int = 0) -> list[dict]:
    return [{"k": k, **{kk: v for kk, v in kmeans(X, k, seed=seed).items() if kk in ("inertia", "silhouette")}} for k in ks if k < len(X)]


# --------------------------------------------------------------------------- hierarchical clustering
def hierarchical(D: list[list[float]], method: str = "single") -> dict:
    """Agglomerative clustering on a distance matrix. Returns the linkage steps [(a, b, distance, size)] with
    cluster ids numbered like scipy (new clusters get ids n, n+1, …) and the dendrogram leaf order."""
    n = len(D)
    clusters: dict[int, list[int]] = {i: [i] for i in range(n)}
    dist: dict[tuple[int, int], float] = {(i, j): D[i][j] for i in range(n) for j in range(i + 1, n)}
    steps = []
    next_id = n
    while len(clusters) > 1:
        (a, b), dmin = min(dist.items(), key=lambda kv: kv[1])
        members = clusters[a] + clusters[b]
        steps.append((a, b, dmin, len(members)))
        del clusters[a], clusters[b]
        for key in [k for k in dist if a in k or b in k]:
            del dist[key]
        for c, mem in clusters.items():
            if method == "single":
                d = min(D[i][j] for i in members for j in mem)
            elif method == "complete":
                d = max(D[i][j] for i in members for j in mem)
            elif method == "ward":
                # Lance-Williams with squared distances approximated by centroid update on the distance matrix
                d = math.sqrt(sum(D[i][j] ** 2 for i in members for j in mem) / (len(members) * len(mem)))
            else:
                d = sum(D[i][j] for i in members for j in mem) / (len(members) * len(mem))
            dist[(min(c, next_id), max(c, next_id))] = d
        clusters[next_id] = members
        next_id += 1
    order = _leaf_order(steps, n)
    return {"linkage": steps, "order": order, "method": method}


def _leaf_order(steps, n) -> list[int]:
    children: dict[int, tuple[int, int]] = {n + i: (a, b) for i, (a, b, _, _) in enumerate(steps)}

    def walk(c):
        if c < n:
            return [c]
        a, b = children[c]
        return walk(a) + walk(b)

    return walk(n + len(steps) - 1) if steps else list(range(n))


def fcluster(linkage: list, n: int, k: int) -> list[int]:
    """Cut the dendrogram into k clusters."""
    parent = {}
    for i, (a, b, _, _) in enumerate(linkage[: max(0, n - k)]):
        parent[a] = parent[b] = n + i
    labels = {}
    nxt = 0
    out = [0] * n
    for i in range(n):
        r = i
        while r in parent:
            r = parent[r]
        if r not in labels:
            labels[r] = nxt
            nxt += 1
        out[i] = labels[r]
    return out


def correlation_distance(corr: list[list[float]]) -> list[list[float]]:
    """d = √(½(1 − ρ)), the metric HRP uses."""
    return [[math.sqrt(max(0.0, 0.5 * (1 - c))) for c in row] for row in corr]


# --------------------------------------------------------------------------- DBSCAN
def dbscan(X: list[list[float]], eps: float, min_samples: int = 5) -> dict:
    n = len(X)
    labels = [-1] * n
    visited = [False] * n
    cid = 0
    neigh = [[j for j in range(n) if math.sqrt(_sq(X[i], X[j])) <= eps] for i in range(n)]
    for i in range(n):
        if visited[i]:
            continue
        visited[i] = True
        if len(neigh[i]) < min_samples:
            continue
        labels[i] = cid
        queue = list(neigh[i])
        while queue:
            j = queue.pop()
            if not visited[j]:
                visited[j] = True
                if len(neigh[j]) >= min_samples:
                    queue.extend(neigh[j])
            if labels[j] == -1:
                labels[j] = cid
        cid += 1
    return {"labels": labels, "clusters": cid, "noise": labels.count(-1)}


# --------------------------------------------------------------------------- Gaussian mixture
def gmm(X: list[list[float]], k: int, iters: int = 100, seed: int = 0) -> dict:
    n, d = len(X), len(X[0])
    km = kmeans(X, k, seed=seed)
    mu = km["centers"]
    var = [[max(1e-6, LA.variance([X[i][a] for i in range(n) if km["labels"][i] == j], 0)) if km["sizes"][j] > 1 else 1.0 for a in range(d)] for j in range(k)]
    pi = [max(1, s) / n for s in km["sizes"]]
    ll_hist = []
    resp = [[0.0] * k for _ in range(n)]
    for _ in range(iters):
        ll = 0.0
        for i in range(n):
            logs = []
            for j in range(k):
                lp = math.log(pi[j]) - 0.5 * sum(math.log(2 * math.pi * var[j][a]) + (X[i][a] - mu[j][a]) ** 2 / var[j][a] for a in range(d))
                logs.append(lp)
            m = max(logs)
            tot = sum(math.exp(l - m) for l in logs)
            ll += m + math.log(tot)
            for j in range(k):
                resp[i][j] = math.exp(logs[j] - m) / tot
        ll_hist.append(ll)
        for j in range(k):
            nk = sum(resp[i][j] for i in range(n))
            if nk < 1e-9:
                continue
            pi[j] = nk / n
            mu[j] = [sum(resp[i][j] * X[i][a] for i in range(n)) / nk for a in range(d)]
            var[j] = [max(1e-6, sum(resp[i][j] * (X[i][a] - mu[j][a]) ** 2 for i in range(n)) / nk) for a in range(d)]
        if len(ll_hist) > 2 and abs(ll_hist[-1] - ll_hist[-2]) < 1e-6:
            break
    labels = [max(range(k), key=lambda j: resp[i][j]) for i in range(n)]
    p = k * (2 * d + 1) - 1
    return {"labels": labels, "weights": pi, "means": mu, "variances": var, "logLik": ll_hist[-1], "bic": -2 * ll_hist[-1] + p * math.log(n), "iterations": len(ll_hist)}


# --------------------------------------------------------------------------- HRP
def hrp(cov: list[list[float]], corr: list[list[float]] | None = None, method: str = "single") -> dict:
    """Hierarchical risk parity weights (long-only, sum to one)."""
    k = len(cov)
    corr = corr or LA.correlation_matrix(cov)
    D = correlation_distance(corr)
    # López de Prado clusters on the Euclidean distance between the columns of D
    DD = [[math.sqrt(sum((D[a][i] - D[b][i]) ** 2 for i in range(k))) for b in range(k)] for a in range(k)]
    link = hierarchical(DD, method)
    order = link["order"]
    w = [1.0] * k

    def cluster_var(items):
        sub = [[cov[i][j] for j in items] for i in items]
        ivp = [1.0 / sub[i][i] if sub[i][i] > 0 else 0.0 for i in range(len(items))]
        s = sum(ivp) or 1.0
        ivp = [v / s for v in ivp]
        return LA.quad_form(ivp, sub)

    groups = [order]
    while groups:
        nxt = []
        for g in groups:
            if len(g) < 2:
                continue
            h = len(g) // 2
            a, b = g[:h], g[h:]
            va, vb = cluster_var(a), cluster_var(b)
            alpha = 1 - va / (va + vb) if (va + vb) > 0 else 0.5
            for i in a:
                w[i] *= alpha
            for i in b:
                w[i] *= 1 - alpha
            nxt += [a, b]
        groups = nxt
    s = sum(w)
    return {"weights": [x / s for x in w], "order": order, "linkage": link["linkage"], "method": method}
