"""Decision trees, random forests and boosting (Jansen ch. 11 and 12) in pure Python.

The learners work on pre-binned features: every column is cut into at most `bins` quantile bins once per training
set, so a split search is a histogram pass over the rows of a node (sum and count per bin per feature) instead of a
sort. That is the "histogram-based" idea behind LightGBM that chapter 12 describes, and it is what makes these
models fast enough to fit on a stock's history in well under a second.

* `DecisionTree(task='reg'|'clf')`: CART with depth / leaf-size / impurity-decrease regularisation and
  impurity-based feature importances; `rules()` prints the learnt rules (the chapter's tree inspection).
* `RandomForest`: bagged trees with per-split feature subsampling, out-of-bag score and importances.
* `AdaBoost`: SAMME-style boosting of decision stumps for classification.
* `GradientBoosting`: stage-wise trees on the gradient of squared loss (regression) or log loss (classification)
  with learning rate, row subsampling (stochastic GB), column subsampling and early stopping on a validation share.
* `permutation_importance`, `partial_dependence`: the interpretation tools of chapter 12 (SHAP is replaced by
  permutation importance, which needs no library).
"""

from __future__ import annotations

import math
import random

from . import linalg as LA


# --------------------------------------------------------------------------- binning
class Binner:
    def __init__(self, X: list[list[float]], bins: int = 32):
        self.k = len(X[0]) if X else 0
        self.bins = bins
        self.edges: list[list[float]] = []
        n = len(X)
        for j in range(self.k):
            col = sorted(r[j] for r in X)
            cuts = []
            for b in range(1, bins):
                v = col[min(n - 1, int(n * b / bins))]
                if not cuts or v > cuts[-1]:
                    cuts.append(v)
            self.edges.append(cuts)

    def transform(self, X: list[list[float]]) -> list[list[int]]:
        """Column-major bin ids (one list per feature)."""
        from bisect import bisect_right

        return [[bisect_right(self.edges[j], r[j]) for r in X] for j in range(self.k)]

    def transform_row(self, x: list[float]) -> list[int]:
        from bisect import bisect_right

        return [bisect_right(self.edges[j], x[j]) for j in range(self.k)]

    def threshold(self, j: int, bin_id: int) -> float | None:
        """Right edge of bin_id (values ≤ threshold go left)."""
        e = self.edges[j]
        return e[bin_id] if 0 <= bin_id < len(e) else None


# --------------------------------------------------------------------------- tree
class _Node:
    __slots__ = ("feature", "bin", "threshold", "left", "right", "value", "n", "impurity")

    def __init__(self):
        self.feature = self.bin = self.threshold = self.left = self.right = None
        self.value = 0.0
        self.n = 0
        self.impurity = 0.0


class DecisionTree:
    def __init__(self, max_depth: int = 3, min_leaf: int = 20, task: str = "reg", max_features: int | None = None,
                 min_gain: float = 0.0, bins: int = 32, seed: int = 0):
        self.max_depth, self.min_leaf, self.task, self.max_features, self.min_gain, self.bins = max_depth, min_leaf, task, max_features, min_gain, bins
        self.rng = random.Random(seed)
        self.root: _Node | None = None
        self.binner: Binner | None = None
        self.importances: list[float] = []
        self.n_features = 0
        self.leaves = 0

    # ---- fitting
    def fit(self, X: list[list[float]], y: list[float], sample_weight: list[float] | None = None, binned: list[list[int]] | None = None,
            binner: Binner | None = None, rows: list[int] | None = None) -> "DecisionTree":
        self.n_features = len(X[0])
        self.binner = binner or Binner(X, self.bins)
        cols = binned if binned is not None else self.binner.transform(X)
        rows = rows if rows is not None else list(range(len(y)))
        w = sample_weight or [1.0] * len(y)
        self.importances = [0.0] * self.n_features
        self.leaves = 0
        self.root = self._grow(cols, y, w, rows, 0)
        tot = sum(self.importances)
        if tot > 0:
            self.importances = [v / tot for v in self.importances]
        return self

    def _leaf_value(self, y, w, rows) -> float:
        sw = sum(w[i] for i in rows)
        return sum(w[i] * y[i] for i in rows) / sw if sw > 0 else 0.0

    def _impurity(self, s: float, s2: float, c: float) -> float:
        """Weighted SSE for regression; for classification y ∈ {0,1} the same formula is the Gini-like variance."""
        return s2 - s * s / c if c > 0 else 0.0

    def _grow(self, cols, y, w, rows, depth) -> _Node:
        node = _Node()
        node.n = len(rows)
        node.value = self._leaf_value(y, w, rows)
        s = sum(w[i] * y[i] for i in rows)
        s2 = sum(w[i] * y[i] * y[i] for i in rows)
        c = sum(w[i] for i in rows)
        node.impurity = self._impurity(s, s2, c)
        if depth >= self.max_depth or len(rows) < 2 * self.min_leaf or node.impurity <= 1e-12:
            self.leaves += 1
            return node
        feats = list(range(self.n_features))
        if self.max_features and self.max_features < self.n_features:
            feats = self.rng.sample(feats, self.max_features)
        best = None
        nb = self.bins
        for j in feats:
            col = cols[j]
            hs = [0.0] * nb
            hs2 = [0.0] * nb
            hc = [0.0] * nb
            hn = [0] * nb
            for i in rows:
                b = col[i]
                wi = w[i]
                yi = y[i]
                hs[b] += wi * yi
                hs2[b] += wi * yi * yi
                hc[b] += wi
                hn[b] += 1
            ls = ls2 = lc = 0.0
            ln = 0
            for b in range(nb - 1):
                ls += hs[b]
                ls2 += hs2[b]
                lc += hc[b]
                ln += hn[b]
                rn = node.n - ln
                if ln < self.min_leaf or rn < self.min_leaf or hn[b] == 0:
                    continue
                rs, rs2, rc = s - ls, s2 - ls2, c - lc
                gain = node.impurity - self._impurity(ls, ls2, lc) - self._impurity(rs, rs2, rc)
                if gain > self.min_gain and (best is None or gain > best[0]):
                    best = (gain, j, b)
        if best is None:
            self.leaves += 1
            return node
        gain, j, b = best
        node.feature, node.bin = j, b
        node.threshold = self.binner.threshold(j, b)
        self.importances[j] += gain
        col = cols[j]
        left = [i for i in rows if col[i] <= b]
        right = [i for i in rows if col[i] > b]
        node.left = self._grow(cols, y, w, left, depth + 1)
        node.right = self._grow(cols, y, w, right, depth + 1)
        return node

    # ---- prediction
    def _predict_bins(self, xb: list[int]) -> float:
        node = self.root
        while node.feature is not None:
            node = node.left if xb[node.feature] <= node.bin else node.right
        return node.value

    def predict_one(self, x: list[float]) -> float:
        return self._predict_bins(self.binner.transform_row(x))

    def predict(self, X: list[list[float]]) -> list[float]:
        return [self.predict_one(x) for x in X]

    def predict_proba(self, X: list[list[float]]) -> list[float]:
        return [min(1.0, max(0.0, v)) for v in self.predict(X)]

    def rules(self, names: list[str] | None = None, node: _Node | None = None, depth: int = 0) -> list[str]:
        node = node or self.root
        if node is None:
            return []
        pad = "  " * depth
        if node.feature is None:
            return [f"{pad}→ {node.value:+.4f} (n={node.n})"]
        nm = names[node.feature] if names else f"x{node.feature}"
        th = f"{node.threshold:.4g}" if node.threshold is not None else "?"
        return [f"{pad}if {nm} <= {th}:"] + self.rules(names, node.left, depth + 1) + [f"{pad}else:"] + self.rules(names, node.right, depth + 1)


# --------------------------------------------------------------------------- random forest
class RandomForest:
    def __init__(self, n_trees: int = 50, max_depth: int = 4, min_leaf: int = 10, task: str = "reg", max_features: int | str | None = "sqrt",
                 bins: int = 32, seed: int = 0, bootstrap: bool = True):
        self.n_trees, self.max_depth, self.min_leaf, self.task, self.max_features, self.bins, self.seed, self.bootstrap = n_trees, max_depth, min_leaf, task, max_features, bins, seed, bootstrap
        self.trees: list[DecisionTree] = []
        self.importances: list[float] = []
        self.oob_score: float | None = None
        self.oob_predictions: list[float | None] = []

    def fit(self, X: list[list[float]], y: list[float]) -> "RandomForest":
        n, k = len(y), len(X[0])
        mf = int(math.sqrt(k)) if self.max_features == "sqrt" else (k // 3 if self.max_features == "third" else (self.max_features or k))
        mf = max(1, min(k, mf))
        binner = Binner(X, self.bins)
        cols = binner.transform(X)
        rng = random.Random(self.seed)
        oob_sum = [0.0] * n
        oob_cnt = [0] * n
        self.trees = []
        imp = [0.0] * k
        for t in range(self.n_trees):
            rows = [rng.randrange(n) for _ in range(n)] if self.bootstrap else list(range(n))
            tree = DecisionTree(self.max_depth, self.min_leaf, self.task, mf, 0.0, self.bins, seed=rng.randrange(1 << 30))
            tree.fit(X, y, binned=cols, binner=binner, rows=rows)
            self.trees.append(tree)
            imp = [a + b for a, b in zip(imp, tree.importances)]
            if self.bootstrap:
                inb = set(rows)
                for i in range(n):
                    if i not in inb:
                        xb = [cols[j][i] for j in range(k)]
                        oob_sum[i] += tree._predict_bins(xb)
                        oob_cnt[i] += 1
        tot = sum(imp)
        self.importances = [v / tot for v in imp] if tot > 0 else imp
        if self.bootstrap:
            self.oob_predictions = [oob_sum[i] / oob_cnt[i] if oob_cnt[i] else None for i in range(n)]
            pairs = [(p, y[i]) for i, p in enumerate(self.oob_predictions) if p is not None]
            if pairs:
                if self.task == "clf":
                    self.oob_score = sum(1 for p, yy in pairs if (p >= 0.5) == (yy >= 0.5)) / len(pairs)
                else:
                    ybar = sum(yy for _, yy in pairs) / len(pairs)
                    tot_ss = sum((yy - ybar) ** 2 for _, yy in pairs)
                    self.oob_score = 1 - sum((p - yy) ** 2 for p, yy in pairs) / tot_ss if tot_ss > 0 else None
        return self

    def predict_one(self, x: list[float]) -> float:
        xb = self.trees[0].binner.transform_row(x)
        return sum(t._predict_bins(xb) for t in self.trees) / len(self.trees)

    def predict(self, X: list[list[float]]) -> list[float]:
        return [self.predict_one(x) for x in X]

    def predict_proba(self, X: list[list[float]]) -> list[float]:
        return [min(1.0, max(0.0, v)) for v in self.predict(X)]


# --------------------------------------------------------------------------- AdaBoost (SAMME, stumps)
class AdaBoost:
    def __init__(self, n_estimators: int = 50, max_depth: int = 1, learning_rate: float = 1.0, bins: int = 32, seed: int = 0):
        self.n_estimators, self.max_depth, self.lr, self.bins, self.seed = n_estimators, max_depth, learning_rate, bins, seed
        self.stumps: list[tuple[DecisionTree, float]] = []
        self.train_error: list[float] = []

    def fit(self, X: list[list[float]], y: list[int]) -> "AdaBoost":
        n = len(y)
        yy = [1.0 if v else -1.0 for v in y]
        w = [1.0 / n] * n
        binner = Binner(X, self.bins)
        cols = binner.transform(X)
        self.stumps = []
        F = [0.0] * n
        for m in range(self.n_estimators):
            tree = DecisionTree(self.max_depth, max(5, n // 50), "clf", None, 0.0, self.bins, seed=self.seed + m)
            tree.fit(X, [1.0 if v > 0 else 0.0 for v in yy], sample_weight=w, binned=cols, binner=binner)
            pred = [1.0 if tree._predict_bins([cols[j][i] for j in range(len(cols))]) >= 0.5 else -1.0 for i in range(n)]
            err = sum(wi for wi, p, t in zip(w, pred, yy) if p != t) / sum(w)
            err = min(max(err, 1e-9), 1 - 1e-9)
            alpha = self.lr * 0.5 * math.log((1 - err) / err)
            if alpha <= 0:
                break
            self.stumps.append((tree, alpha))
            w = [wi * math.exp(-alpha * p * t) for wi, p, t in zip(w, pred, yy)]
            z = sum(w)
            w = [wi / z for wi in w]
            F = [f + alpha * p for f, p in zip(F, pred)]
            self.train_error.append(sum(1 for f, t in zip(F, yy) if (f >= 0) != (t > 0)) / n)
        return self

    def decision(self, x: list[float]) -> float:
        return sum(a * (1.0 if t.predict_one(x) >= 0.5 else -1.0) for t, a in self.stumps)

    def predict_proba(self, X: list[list[float]]) -> list[float]:
        tot = sum(a for _, a in self.stumps) or 1.0
        return [1.0 / (1.0 + math.exp(-2 * self.decision(x) / tot * 3)) for x in X]

    def predict(self, X: list[list[float]]) -> list[int]:
        return [1 if self.decision(x) >= 0 else 0 for x in X]


# --------------------------------------------------------------------------- gradient boosting
class GradientBoosting:
    def __init__(self, n_estimators: int = 100, learning_rate: float = 0.1, max_depth: int = 3, min_leaf: int = 20, subsample: float = 1.0,
                 colsample: float = 1.0, task: str = "reg", bins: int = 32, seed: int = 0, early_stopping: int = 0, validation_fraction: float = 0.2):
        self.n_estimators, self.lr, self.max_depth, self.min_leaf, self.subsample, self.colsample = n_estimators, learning_rate, max_depth, min_leaf, subsample, colsample
        self.task, self.bins, self.seed, self.early_stopping, self.validation_fraction = task, bins, seed, early_stopping, validation_fraction
        self.trees: list[DecisionTree] = []
        self.init = 0.0
        self.importances: list[float] = []
        self.train_loss: list[float] = []
        self.valid_loss: list[float] = []
        self.best_iteration: int | None = None

    def _loss(self, F: list[float], y: list[float], rows) -> float:
        if self.task == "clf":
            tot = 0.0
            for i in rows:
                p = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, F[i]))))
                tot += -(y[i] * math.log(max(p, 1e-12)) + (1 - y[i]) * math.log(max(1 - p, 1e-12)))
            return tot / len(rows)
        return sum((F[i] - y[i]) ** 2 for i in rows) / len(rows)

    def fit(self, X: list[list[float]], y: list[float]) -> "GradientBoosting":
        n, k = len(y), len(X[0])
        rng = random.Random(self.seed)
        binner = Binner(X, self.bins)
        cols = binner.transform(X)
        idx = list(range(n))
        valid: list[int] = []
        train = idx
        if self.early_stopping and n >= 50:
            cut = int(n * (1 - self.validation_fraction))
            train, valid = idx[:cut], idx[cut:]  # time-ordered rows: the last share validates
        if self.task == "clf":
            p = min(1 - 1e-6, max(1e-6, sum(y[i] for i in train) / len(train)))
            self.init = math.log(p / (1 - p))
        else:
            self.init = sum(y[i] for i in train) / len(train)
        F = [self.init] * n
        self.trees = []
        imp = [0.0] * k
        best, best_iter, bad = float("inf"), 0, 0
        mf = max(1, int(k * self.colsample)) if self.colsample < 1 else None
        for m in range(self.n_estimators):
            if self.task == "clf":
                grad = [y[i] - 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, F[i])))) for i in range(n)]
            else:
                grad = [y[i] - F[i] for i in range(n)]
            rows = train if self.subsample >= 1 else rng.sample(train, max(2 * self.min_leaf, int(len(train) * self.subsample)))
            tree = DecisionTree(self.max_depth, self.min_leaf, "reg", mf, 0.0, self.bins, seed=rng.randrange(1 << 30))
            tree.fit(X, grad, binned=cols, binner=binner, rows=rows)
            if self.task == "clf":
                # Newton step per leaf: Σ residual / Σ p(1−p)
                self._newton_leaves(tree.root, cols, rows, grad, F, y)
            self.trees.append(tree)
            imp = [a + b for a, b in zip(imp, tree.importances)]
            for i in range(n):
                F[i] += self.lr * tree._predict_bins([cols[j][i] for j in range(k)])
            self.train_loss.append(self._loss(F, y, train))
            if valid:
                vl = self._loss(F, y, valid)
                self.valid_loss.append(vl)
                if vl < best - 1e-12:
                    best, best_iter, bad = vl, m + 1, 0
                else:
                    bad += 1
                    if bad >= self.early_stopping:
                        break
        if valid:
            self.best_iteration = best_iter
            self.trees = self.trees[:best_iter]
        tot = sum(imp)
        self.importances = [v / tot for v in imp] if tot > 0 else imp
        return self

    def _newton_leaves(self, node: _Node, cols, rows, grad, F, y):
        """Replace each leaf's mean gradient with the Newton update for log loss (Friedman's binomial deviance)."""
        leaves: dict[int, list[int]] = {}
        k = len(cols)
        for i in rows:
            n_ = node
            while n_.feature is not None:
                n_ = n_.left if cols[n_.feature][i] <= n_.bin else n_.right
            leaves.setdefault(id(n_), []).append(i)
        refs: dict[int, _Node] = {}

        def collect(n_):
            if n_.feature is None:
                refs[id(n_)] = n_
            else:
                collect(n_.left)
                collect(n_.right)

        collect(node)
        for lid, rws in leaves.items():
            num = sum(grad[i] for i in rws)
            den = 0.0
            for i in rws:
                p = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, F[i]))))
                den += p * (1 - p)
            refs[lid].value = num / den if den > 1e-12 else 0.0

    def raw(self, x: list[float]) -> float:
        if not self.trees:
            return self.init
        xb = self.trees[0].binner.transform_row(x)
        return self.init + self.lr * sum(t._predict_bins(xb) for t in self.trees)

    def predict(self, X: list[list[float]]) -> list[float]:
        if self.task == "clf":
            return self.predict_proba(X)
        return [self.raw(x) for x in X]

    def predict_proba(self, X: list[list[float]]) -> list[float]:
        return [1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, self.raw(x))))) for x in X]

    def staged_losses(self) -> dict:
        return {"train": self.train_loss, "valid": self.valid_loss, "bestIteration": self.best_iteration}


# --------------------------------------------------------------------------- interpretation
def permutation_importance(model, X: list[list[float]], y: list[float], score, repeats: int = 3, seed: int = 0) -> list[float]:
    """Drop in `score(pred, y)` when one feature is shuffled; averaged over repeats."""
    rng = random.Random(seed)
    base = score(model.predict(X), y)
    k = len(X[0])
    out = []
    for j in range(k):
        drops = []
        for _ in range(repeats):
            perm = [r[j] for r in X]
            rng.shuffle(perm)
            Xp = [r[:j] + [perm[i]] + r[j + 1:] for i, r in enumerate(X)]
            drops.append(base - score(model.predict(Xp), y))
        out.append(sum(drops) / repeats)
    return out


def partial_dependence(model, X: list[list[float]], feature: int, grid: list[float] | None = None, points: int = 10, sample: int = 300, seed: int = 0) -> list[dict]:
    rng = random.Random(seed)
    rows = X if len(X) <= sample else rng.sample(X, sample)
    vals = sorted(r[feature] for r in X)
    grid = grid or [LA.quantile(vals, q / (points - 1)) for q in range(points)]
    out = []
    for g in grid:
        Xg = [r[:feature] + [g] + r[feature + 1:] for r in rows]
        out.append({"value": g, "prediction": LA.mean(model.predict(Xg))})
    return out
