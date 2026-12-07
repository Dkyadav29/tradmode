"""Deep learning for trading (Jansen ch. 17–21) as small, dependency-free reference networks.

Each network is written with explicit forward and backward passes and trained with Adam. They are deliberately
small (tens of hidden units, hundreds of parameters) because they run in pure Python; they reproduce the book's
architectures at the scale a stock's daily history supports, and every study reports them against the base rate.

* `MLP`: feed-forward network for regression or binary classification (ch. 17) with early stopping.
* `CNN1D`: one convolutional layer with ReLU and max-pooling over a window of feature rows, then a dense head
  (ch. 18, time-series CNN).
* `LSTM`: single-layer LSTM over a sequence window with a linear/sigmoid head and truncated BPTT (ch. 19).
* `Autoencoder`: MLP encoder/decoder; `ConditionalAutoencoder`: the Gu-Kelly-Xiu asset-pricing model of ch. 20 —
  factor loadings are a function of characteristics (beta network), factors are linear in portfolio returns.
* `GAN`: a minimal generator / discriminator pair that learns to produce return windows (ch. 21), evaluated by
  comparing moments and autocorrelation of real and synthetic windows.
"""

from __future__ import annotations

import math
import random

from . import linalg as LA


# --------------------------------------------------------------------------- helpers
def _init(rows: int, cols: int, rng: random.Random, scale: float | None = None) -> list[list[float]]:
    s = scale or math.sqrt(2.0 / (rows + cols))
    return [[rng.gauss(0, s) for _ in range(cols)] for _ in range(rows)]


class Adam:
    def __init__(self, shapes: list[tuple[int, int]], lr: float = 1e-3, b1: float = 0.9, b2: float = 0.999, eps: float = 1e-8):
        self.lr, self.b1, self.b2, self.eps = lr, b1, b2, eps
        self.m = [[[0.0] * c for _ in range(r)] for r, c in shapes]
        self.v = [[[0.0] * c for _ in range(r)] for r, c in shapes]
        self.t = 0

    def step(self, params: list[list[list[float]]], grads: list[list[list[float]]]):
        self.t += 1
        b1t = 1 - self.b1 ** self.t
        b2t = 1 - self.b2 ** self.t
        for P, G, Mm, Vv in zip(params, grads, self.m, self.v):
            for i in range(len(P)):
                Pi, Gi, Mi, Vi = P[i], G[i], Mm[i], Vv[i]
                for j in range(len(Pi)):
                    g = Gi[j]
                    Mi[j] = self.b1 * Mi[j] + (1 - self.b1) * g
                    Vi[j] = self.b2 * Vi[j] + (1 - self.b2) * g * g
                    Pi[j] -= self.lr * (Mi[j] / b1t) / (math.sqrt(Vi[j] / b2t) + self.eps)


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def _relu(z: float) -> float:
    return z if z > 0 else 0.0


def _bce(p: float, y: float) -> float:
    return -(y * math.log(max(p, 1e-12)) + (1 - y) * math.log(max(1 - p, 1e-12)))


# --------------------------------------------------------------------------- MLP
class MLP:
    """Layers: [in, h1, ..., out]. Activations ReLU inside; output linear (reg) or sigmoid (clf)."""

    def __init__(self, layers: list[int], task: str = "reg", lr: float = 1e-3, epochs: int = 50, batch: int = 32, l2: float = 1e-4,
                 seed: int = 0, early_stopping: int = 5, validation_fraction: float = 0.2, dropout: float = 0.0):
        self.layers, self.task, self.lr, self.epochs, self.batch, self.l2, self.seed = layers, task, lr, epochs, batch, l2, seed
        self.early_stopping, self.validation_fraction, self.dropout = early_stopping, validation_fraction, dropout
        rng = random.Random(seed)
        self.rng = rng
        self.W = [_init(layers[i + 1], layers[i], rng) for i in range(len(layers) - 1)]
        self.b = [[0.0] * layers[i + 1] for i in range(len(layers) - 1)]
        self.history: dict = {"train": [], "valid": []}
        self.mu: list[float] = []
        self.sd: list[float] = []
        self.best_epoch = 0

    def _forward(self, x: list[float], train: bool = False) -> tuple[list[list[float]], list[list[float]]]:
        acts = [x]
        pre = []
        a = x
        L = len(self.W)
        for li, (W, b) in enumerate(zip(self.W, self.b)):
            z = [sum(p * q for p, q in zip(Wi, a)) + bi for Wi, bi in zip(W, b)]
            pre.append(z)
            if li < L - 1:
                a = [_relu(v) for v in z]
                if train and self.dropout > 0:
                    a = [v / (1 - self.dropout) if self.rng.random() > self.dropout else 0.0 for v in a]
            else:
                a = [_sigmoid(v) for v in z] if self.task == "clf" else z
            acts.append(a)
        return acts, pre

    def _backward(self, acts, pre, y: float, gW, gb):
        out = acts[-1][0]
        delta = [out - y]  # dL/dz for MSE (linear out) and BCE (sigmoid out) alike
        self._backprop(acts, pre, delta, gW, gb)

    def _backprop(self, acts, pre, delta, gW, gb):
        for li in range(len(self.W) - 1, -1, -1):
            a_prev = acts[li]
            W = self.W[li]
            for i, d in enumerate(delta):
                if d == 0.0:
                    continue
                gb[li][i] += d
                row = gW[li][i]
                for j, a in enumerate(a_prev):
                    row[j] += d * a
            if li > 0:
                z_prev = pre[li - 1]
                delta = [sum(W[i][j] * delta[i] for i in range(len(delta))) * (1.0 if z_prev[j] > 0 else 0.0) for j in range(len(z_prev))]
        return delta

    def input_gradient(self, acts, pre, delta) -> list[float]:
        """dL/dx for a given output delta (used by the GAN to push gradients into the generator)."""
        for li in range(len(self.W) - 1, -1, -1):
            W = self.W[li]
            if li > 0:
                z_prev = pre[li - 1]
                delta = [sum(W[i][j] * delta[i] for i in range(len(delta))) * (1.0 if z_prev[j] > 0 else 0.0) for j in range(len(z_prev))]
            else:
                delta = [sum(W[i][j] * delta[i] for i in range(len(delta))) for j in range(len(W[0]))]
        return delta

    def _zero_grads(self):
        return [[[0.0] * len(W[0]) for _ in W] for W in self.W], [[0.0] * len(b) for b in self.b]

    def _params(self):
        return self.W + [[b] for b in self.b]

    def _grads_for_step(self, gW, gb, m: int, l2: float = 0.0):
        return [[[g / m + l2 * w for g, w in zip(gr, wr)] for gr, wr in zip(G, W)] for G, W in zip(gW, self.W)] + [[[g / m for g in G]] for G in gb]

    def _optimizer(self):
        return Adam([(len(W), len(W[0])) for W in self.W] + [(1, len(b)) for b in self.b], self.lr)

    def fit(self, X: list[list[float]], y: list[float]) -> "MLP":
        Z, self.mu, self.sd = LA.zscore_rows(X)
        n = len(Z)
        cut = int(n * (1 - self.validation_fraction)) if self.early_stopping and n >= 40 else n
        train, valid = list(range(cut)), list(range(cut, n))
        opt = self._optimizer()
        best, bad, best_params = float("inf"), 0, None
        for ep in range(self.epochs):
            self.rng.shuffle(train)
            for s in range(0, len(train), self.batch):
                idx = train[s:s + self.batch]
                gW, gb = self._zero_grads()
                for i in idx:
                    acts, pre = self._forward(Z[i], train=True)
                    self._backward(acts, pre, y[i], gW, gb)
                opt.step(self._params(), self._grads_for_step(gW, gb, len(idx), self.l2))
            self.history["train"].append(self._loss(Z, y, train))
            if valid:
                vl = self._loss(Z, y, valid)
                self.history["valid"].append(vl)
                if vl < best - 1e-9:
                    best, bad, self.best_epoch = vl, 0, ep + 1
                    best_params = ([[r[:] for r in W] for W in self.W], [b[:] for b in self.b])
                else:
                    bad += 1
                    if bad >= self.early_stopping:
                        break
        if best_params:
            self.W, self.b = best_params
        return self

    def _loss(self, Z, y, idx) -> float:
        tot = 0.0
        for i in idx:
            p = self._forward(Z[i])[0][-1][0]
            tot += _bce(p, y[i]) if self.task == "clf" else (p - y[i]) ** 2
        return tot / max(1, len(idx))

    def predict(self, X: list[list[float]]) -> list[float]:
        return [self._forward([(v - m) / s for v, m, s in zip(x, self.mu, self.sd)])[0][-1][0] for x in X]

    predict_proba = predict

    def n_params(self) -> int:
        return sum(len(W) * len(W[0]) for W in self.W) + sum(len(b) for b in self.b)


# --------------------------------------------------------------------------- 1-D CNN
class CNN1D:
    """Input: a window of `steps` rows × `features`. Conv (filters × kernel × features) + ReLU, max-pool over time,
    dense head. Trained by Adam on MSE / BCE with hand-written gradients."""

    def __init__(self, steps: int, features: int, filters: int = 8, kernel: int = 3, task: str = "clf", lr: float = 2e-3, epochs: int = 30,
                 batch: int = 32, seed: int = 0, early_stopping: int = 4, validation_fraction: float = 0.2):
        self.steps, self.features, self.filters, self.kernel, self.task = steps, features, filters, kernel, task
        self.lr, self.epochs, self.batch, self.early_stopping, self.validation_fraction = lr, epochs, batch, early_stopping, validation_fraction
        rng = random.Random(seed)
        self.rng = rng
        self.K = [[[rng.gauss(0, math.sqrt(2.0 / (kernel * features))) for _ in range(features)] for _ in range(kernel)] for _ in range(filters)]
        self.kb = [0.0] * filters
        self.Wd = [[rng.gauss(0, math.sqrt(1.0 / filters)) for _ in range(filters)]]
        self.bd = [0.0]
        self.mu: list[float] = []
        self.sd: list[float] = []
        self.history: dict = {"train": [], "valid": []}

    def _forward(self, win: list[list[float]]):
        T, k = self.steps, self.kernel
        conv = []
        for f in range(self.filters):
            Kf = self.K[f]
            row = []
            for t in range(T - k + 1):
                z = self.kb[f]
                for u in range(k):
                    z += sum(a * b for a, b in zip(Kf[u], win[t + u]))
                row.append(z)
            conv.append(row)
        act = [[_relu(v) for v in row] for row in conv]
        pooled = [max(row) for row in act]
        argmax = [max(range(len(row)), key=lambda t, row=row: row[t]) for row in act]
        z = sum(w * p for w, p in zip(self.Wd[0], pooled)) + self.bd[0]
        out = _sigmoid(z) if self.task == "clf" else z
        return out, conv, pooled, argmax

    def _scale(self, w):
        return [[(v - m) / s for v, m, s in zip(r, self.mu, self.sd)] for r in w]

    def fit(self, Xw: list[list[list[float]]], y: list[float]) -> "CNN1D":
        flat = [r for w in Xw for r in w]
        _, self.mu, self.sd = LA.zscore_rows(flat)
        Zw = [self._scale(w) for w in Xw]
        n = len(Zw)
        cut = int(n * (1 - self.validation_fraction)) if n >= 40 else n
        train, valid = list(range(cut)), list(range(cut, n))
        shapes = [(self.kernel, self.features)] * self.filters + [(1, self.filters), (1, self.filters), (1, 1)]
        opt = Adam(shapes, self.lr)
        best, bad, best_params = float("inf"), 0, None
        for ep in range(self.epochs):
            self.rng.shuffle(train)
            for s in range(0, len(train), self.batch):
                idx = train[s:s + self.batch]
                gK = [[[0.0] * self.features for _ in range(self.kernel)] for _ in range(self.filters)]
                gkb = [0.0] * self.filters
                gWd = [0.0] * self.filters
                gbd = 0.0
                for i in idx:
                    out, conv, pooled, argmax = self._forward(Zw[i])
                    d = out - y[i]
                    gbd += d
                    for f in range(self.filters):
                        gWd[f] += d * pooled[f]
                        dz = d * self.Wd[0][f]
                        t = argmax[f]
                        if conv[f][t] > 0:
                            gkb[f] += dz
                            for u in range(self.kernel):
                                row = gK[f][u]
                                src = Zw[i][t + u]
                                for j in range(self.features):
                                    row[j] += dz * src[j]
                m = len(idx)
                params = self.K + [[self.kb], self.Wd, [self.bd]]
                grads = [[[v / m for v in row] for row in g] for g in gK] + [[[v / m for v in gkb]], [[v / m for v in gWd]], [[gbd / m]]]
                opt.step(params, grads)
            self.history["train"].append(self._loss(Zw, y, train))
            if valid:
                vl = self._loss(Zw, y, valid)
                self.history["valid"].append(vl)
                if vl < best - 1e-9:
                    best, bad = vl, 0
                    best_params = ([[r[:] for r in f] for f in self.K], self.kb[:], [self.Wd[0][:]], self.bd[:])
                else:
                    bad += 1
                    if bad >= self.early_stopping:
                        break
        if best_params:
            self.K, self.kb, self.Wd, self.bd = best_params
        return self

    def _loss(self, Zw, y, idx) -> float:
        tot = 0.0
        for i in idx:
            p = self._forward(Zw[i])[0]
            tot += _bce(p, y[i]) if self.task == "clf" else (p - y[i]) ** 2
        return tot / max(1, len(idx))

    def predict(self, Xw: list[list[list[float]]]) -> list[float]:
        return [self._forward(self._scale(w))[0] for w in Xw]

    predict_proba = predict


# --------------------------------------------------------------------------- LSTM
class LSTM:
    """Single-layer LSTM (hidden size h) over a window of feature rows; the last hidden state feeds a linear head."""

    def __init__(self, features: int, hidden: int = 8, task: str = "clf", lr: float = 2e-3, epochs: int = 25, batch: int = 16, seed: int = 0,
                 early_stopping: int = 4, validation_fraction: float = 0.2, clip: float = 1.0):
        self.features, self.hidden, self.task, self.lr, self.epochs, self.batch, self.clip = features, hidden, task, lr, epochs, batch, clip
        self.early_stopping, self.validation_fraction = early_stopping, validation_fraction
        rng = random.Random(seed)
        self.rng = rng
        H, F = hidden, features
        s = math.sqrt(1.0 / (F + H))
        # gates i, f, o, g stacked: W[gate] is H × (F + H + 1 bias)
        self.W = [[[rng.gauss(0, s) for _ in range(F + H + 1)] for _ in range(H)] for _ in range(4)]
        for r in self.W[1]:
            r[-1] = 1.0  # forget-gate bias
        self.Wo = [[rng.gauss(0, math.sqrt(1.0 / H)) for _ in range(H + 1)]]
        self.mu: list[float] = []
        self.sd: list[float] = []
        self.history: dict = {"train": [], "valid": []}

    def _step(self, x, h, c):
        H = self.hidden
        inp = x + h + [1.0]
        gates = [[sum(a * b for a, b in zip(self.W[g][j], inp)) for j in range(H)] for g in range(4)]
        i = [_sigmoid(v) for v in gates[0]]
        f = [_sigmoid(v) for v in gates[1]]
        o = [_sigmoid(v) for v in gates[2]]
        g = [math.tanh(v) for v in gates[3]]
        c_new = [ff * cc + ii * gg for ff, cc, ii, gg in zip(f, c, i, g)]
        h_new = [oo * math.tanh(cn) for oo, cn in zip(o, c_new)]
        return h_new, c_new, (inp, i, f, o, g, c)

    def _forward(self, win):
        H = self.hidden
        h, c = [0.0] * H, [0.0] * H
        cache = []
        for x in win:
            h, c, cc = self._step(x, h, c)
            cache.append((cc, h, c))
        z = sum(w * v for w, v in zip(self.Wo[0][:-1], h)) + self.Wo[0][-1]
        out = _sigmoid(z) if self.task == "clf" else z
        return out, cache, h

    def _backward(self, win, cache, h_last, d_out, gW, gWo):
        H, F = self.hidden, self.features
        for j in range(H):
            gWo[0][j] += d_out * h_last[j]
        gWo[0][-1] += d_out
        dh = [d_out * self.Wo[0][j] for j in range(H)]
        dc = [0.0] * H
        for t in range(len(win) - 1, -1, -1):
            (inp, i, f, o, g, c_prev), h, c = cache[t]
            tanh_c = [math.tanh(v) for v in c]
            do = [dh[j] * tanh_c[j] * o[j] * (1 - o[j]) for j in range(H)]
            dc = [dc[j] + dh[j] * o[j] * (1 - tanh_c[j] ** 2) for j in range(H)]
            di = [dc[j] * g[j] * i[j] * (1 - i[j]) for j in range(H)]
            df = [dc[j] * c_prev[j] * f[j] * (1 - f[j]) for j in range(H)]
            dg = [dc[j] * i[j] * (1 - g[j] ** 2) for j in range(H)]
            dgates = [di, df, do, dg]
            dinp = [0.0] * (F + H + 1)
            for gi in range(4):
                Wg, gWg, dgt = self.W[gi], gW[gi], dgates[gi]
                for j in range(H):
                    d = dgt[j]
                    if d == 0.0:
                        continue
                    row = gWg[j]
                    Wrow = Wg[j]
                    for k in range(F + H + 1):
                        row[k] += d * inp[k]
                        dinp[k] += d * Wrow[k]
            dh = dinp[F:F + H]
            dc = [dc[j] * f[j] for j in range(H)]

    def _scale(self, w):
        return [[(v - m) / s for v, m, s in zip(r, self.mu, self.sd)] for r in w]

    def fit(self, Xw: list[list[list[float]]], y: list[float]) -> "LSTM":
        flat = [r for w in Xw for r in w]
        _, self.mu, self.sd = LA.zscore_rows(flat)
        Zw = [self._scale(w) for w in Xw]
        n = len(Zw)
        cut = int(n * (1 - self.validation_fraction)) if n >= 40 else n
        train, valid = list(range(cut)), list(range(cut, n))
        H, F = self.hidden, self.features
        opt = Adam([(H, F + H + 1)] * 4 + [(1, H + 1)], self.lr)
        best, bad, best_params = float("inf"), 0, None
        for ep in range(self.epochs):
            self.rng.shuffle(train)
            for s in range(0, len(train), self.batch):
                idx = train[s:s + self.batch]
                gW = [[[0.0] * (F + H + 1) for _ in range(H)] for _ in range(4)]
                gWo = [[0.0] * (H + 1)]
                for i in idx:
                    out, cache, h = self._forward(Zw[i])
                    self._backward(Zw[i], cache, h, out - y[i], gW, gWo)
                m = len(idx)
                grads = [[[_clip(v / m, self.clip) for v in row] for row in g] for g in gW] + [[[_clip(v / m, self.clip) for v in gWo[0]]]]
                opt.step(self.W + [self.Wo], grads)
            self.history["train"].append(self._loss(Zw, y, train))
            if valid:
                vl = self._loss(Zw, y, valid)
                self.history["valid"].append(vl)
                if vl < best - 1e-9:
                    best, bad = vl, 0
                    best_params = ([[r[:] for r in g] for g in self.W], [self.Wo[0][:]])
                else:
                    bad += 1
                    if bad >= self.early_stopping:
                        break
        if best_params:
            self.W, self.Wo = best_params
        return self

    def _loss(self, Zw, y, idx) -> float:
        tot = 0.0
        for i in idx:
            p = self._forward(Zw[i])[0]
            tot += _bce(p, y[i]) if self.task == "clf" else (p - y[i]) ** 2
        return tot / max(1, len(idx))

    def predict(self, Xw: list[list[list[float]]]) -> list[float]:
        return [self._forward(self._scale(w))[0] for w in Xw]

    predict_proba = predict


def _clip(v: float, c: float) -> float:
    return max(-c, min(c, v))


# --------------------------------------------------------------------------- autoencoders
class Autoencoder:
    """Symmetric MLP autoencoder x → code (linear) → x̂. Trained on MSE; `encode` gives the nonlinear factors."""

    def __init__(self, n_in: int, code: int = 3, hidden: int = 16, lr: float = 2e-3, epochs: int = 60, batch: int = 32, seed: int = 0):
        self.n_in, self.code, self.hidden = n_in, code, hidden
        self.net = MLP([n_in, hidden, code, hidden, n_in], task="reg", lr=lr, epochs=epochs, batch=batch, seed=seed, early_stopping=6)
        self.mu: list[float] = []
        self.sd: list[float] = []
        self.history: dict = {}

    def fit(self, X: list[list[float]]) -> "Autoencoder":
        Z, self.mu, self.sd = LA.zscore_rows(X)
        net = self.net
        net.mu, net.sd = [0.0] * self.n_in, [1.0] * self.n_in
        n = len(Z)
        cut = int(n * 0.8) if n >= 40 else n
        train, valid = list(range(cut)), list(range(cut, n))
        opt = net._optimizer()
        best, bad, best_params = float("inf"), 0, None
        for ep in range(net.epochs):
            net.rng.shuffle(train)
            for s in range(0, len(train), net.batch):
                idx = train[s:s + net.batch]
                gW, gb = net._zero_grads()
                for i in idx:
                    acts, pre = self._fwd(Z[i])
                    self._bwd(acts, pre, Z[i], gW, gb)
                opt.step(net._params(), net._grads_for_step(gW, gb, len(idx), net.l2))
            self.history.setdefault("train", []).append(self._mse(Z, train))
            if valid:
                vl = self._mse(Z, valid)
                self.history.setdefault("valid", []).append(vl)
                if vl < best - 1e-9:
                    best, bad = vl, 0
                    best_params = ([[r[:] for r in W] for W in net.W], [b[:] for b in net.b])
                else:
                    bad += 1
                    if bad >= net.early_stopping:
                        break
        if best_params:
            net.W, net.b = best_params
        return self

    def _fwd(self, x):
        net = self.net
        acts, pre, a = [x], [], x
        L = len(net.W)
        for li, (W, b) in enumerate(zip(net.W, net.b)):
            z = [sum(p * q for p, q in zip(Wi, a)) + bi for Wi, bi in zip(W, b)]
            pre.append(z)
            a = z if li in (1, L - 1) else [_relu(v) for v in z]  # code layer and output are linear
            acts.append(a)
        return acts, pre

    def _bwd(self, acts, pre, target, gW, gb):
        net = self.net
        delta = [a - t for a, t in zip(acts[-1], target)]
        L = len(net.W)
        for li in range(L - 1, -1, -1):
            a_prev = acts[li]
            W = net.W[li]
            for i, d in enumerate(delta):
                gb[li][i] += d
                row = gW[li][i]
                for j, a in enumerate(a_prev):
                    row[j] += d * a
            if li > 0:
                z_prev = pre[li - 1]
                lin = (li - 1) == 1
                delta = [sum(W[i][j] * delta[i] for i in range(len(delta))) * (1.0 if lin or z_prev[j] > 0 else 0.0) for j in range(len(z_prev))]

    def _mse(self, Z, idx) -> float:
        return sum(sum((a - t) ** 2 for a, t in zip(self._fwd(Z[i])[0][-1], Z[i])) / self.n_in for i in idx) / max(1, len(idx))

    def _z(self, x):
        return [(v - m) / s for v, m, s in zip(x, self.mu, self.sd)]

    def encode(self, X: list[list[float]]) -> list[list[float]]:
        return [self._fwd(self._z(x))[0][2] for x in X]

    def reconstruct(self, X: list[list[float]]) -> list[list[float]]:
        return [[a * s + m for a, m, s in zip(self._fwd(self._z(x))[0][-1], self.mu, self.sd)] for x in X]


class ConditionalAutoencoder:
    """Gu, Kelly & Xiu (2021) conditional autoencoder (book ch. 20). For each period t and asset i:
        r_it ≈ β(z_it)ᵀ f_t,  β = MLP(characteristics z),  f_t = Γ · x_t
    where x_t are the returns of characteristic-sorted portfolios. Trained jointly by Adam on MSE."""

    def __init__(self, n_chars: int, n_portfolios: int, factors: int = 3, hidden: int = 8, lr: float = 2e-3, epochs: int = 40, seed: int = 0):
        self.K, self.hidden, self.lr, self.epochs = factors, hidden, lr, epochs
        rng = random.Random(seed)
        self.rng = rng
        self.beta_net = MLP([n_chars, hidden, factors], task="reg", seed=seed)
        self.beta_net.mu, self.beta_net.sd = [0.0] * n_chars, [1.0] * n_chars
        self.G = _init(factors, n_portfolios, rng, math.sqrt(1.0 / n_portfolios))
        self.history: list[float] = []

    def _beta(self, z):
        acts, pre = self.beta_net._forward(z)
        return acts[-1], acts, pre

    def fit(self, periods: list[dict]) -> "ConditionalAutoencoder":
        """periods: [{"chars": [[z...] per asset], "rets": [r per asset], "ports": [x per portfolio]}]."""
        net = self.beta_net
        opt = Adam([(len(W), len(W[0])) for W in net.W] + [(1, len(b)) for b in net.b] + [(self.K, len(self.G[0]))], self.lr)
        n_obs = sum(len(p["rets"]) for p in periods) or 1
        for _ in range(self.epochs):
            gW, gb = net._zero_grads()
            gG = [[0.0] * len(self.G[0]) for _ in range(self.K)]
            loss = 0.0
            for p in periods:
                f = LA.matvec(self.G, p["ports"])
                for z, r in zip(p["chars"], p["rets"]):
                    beta, acts, pre = self._beta(z)
                    d = sum(b * ff for b, ff in zip(beta, f)) - r
                    loss += d * d
                    for kk in range(self.K):
                        gk = d * beta[kk]
                        row = gG[kk]
                        for j, x in enumerate(p["ports"]):
                            row[j] += gk * x
                    net._backprop(acts, pre, [d * ff for ff in f], gW, gb)
            grads = net._grads_for_step(gW, gb, n_obs) + [[[v / n_obs for v in row] for row in gG]]
            opt.step(net._params() + [self.G], grads)
            self.history.append(loss / n_obs)
        return self

    def predict(self, chars: list[list[float]], ports: list[float]) -> list[float]:
        f = LA.matvec(self.G, ports)
        return [sum(b * ff for b, ff in zip(self._beta(z)[0], f)) for z in chars]

    def factors(self, ports: list[float]) -> list[float]:
        return LA.matvec(self.G, ports)


# --------------------------------------------------------------------------- GAN
class GAN:
    """Minimal GAN for return windows: G: noise(d) → window(T); D: window(T) → P(real). Both are one-hidden-layer MLPs
    trained alternately with Adam on the non-saturating loss. Small by design (reference for ch. 21)."""

    def __init__(self, window: int = 20, noise: int = 8, hidden: int = 16, lr: float = 1e-3, epochs: int = 200, batch: int = 32, seed: int = 0):
        self.T, self.d, self.hidden, self.lr, self.epochs, self.batch = window, noise, hidden, lr, epochs, batch
        self.rng = random.Random(seed)
        self.G = MLP([noise, hidden, window], task="reg", seed=seed)
        self.D = MLP([window, hidden, 1], task="clf", seed=seed + 1)
        self.G.mu, self.G.sd = [0.0] * noise, [1.0] * noise
        self.D.mu, self.D.sd = [0.0] * window, [1.0] * window
        self.history: dict = {"d": [], "g": []}
        self.scale = 1.0

    def _noise(self):
        return [self.rng.gauss(0, 1) for _ in range(self.d)]

    def fit(self, windows: list[list[float]]) -> "GAN":
        self.scale = LA.std([v for w in windows for v in w]) or 1.0
        real = [[v / self.scale for v in w] for w in windows]
        G, D = self.G, self.D
        optD, optG = D._optimizer(), G._optimizer()
        for _ in range(self.epochs):
            batch = self.rng.sample(real, min(self.batch, len(real)))
            fake = [G._forward(self._noise())[0][-1] for _ in batch]
            # --- D step
            gW, gb = D._zero_grads()
            dl = 0.0
            for x in batch:
                acts, pre = D._forward(x)
                D._backward(acts, pre, 1.0, gW, gb)
                dl += _bce(acts[-1][0], 1.0)
            for x in fake:
                acts, pre = D._forward(x)
                D._backward(acts, pre, 0.0, gW, gb)
                dl += _bce(acts[-1][0], 0.0)
            optD.step(D._params(), D._grads_for_step(gW, gb, 2 * len(batch)))
            # --- G step: minimise −log D(G(z))
            gWg, gbg = G._zero_grads()
            gl = 0.0
            for _ in batch:
                actsG, preG = G._forward(self._noise())
                actsD, preD = D._forward(actsG[-1])
                p = actsD[-1][0]
                gl += _bce(p, 1.0)
                d_x = D.input_gradient(actsD, preD, [p - 1.0])  # dL/dx at the generator output
                G._backprop(actsG, preG, d_x, gWg, gbg)
            optG.step(G._params(), G._grads_for_step(gWg, gbg, len(batch)))
            self.history["d"].append(dl / (2 * len(batch)))
            self.history["g"].append(gl / len(batch))
        return self

    def sample(self, n: int) -> list[list[float]]:
        return [[v * self.scale for v in self.G._forward(self._noise())[0][-1]] for _ in range(n)]


def window_statistics(windows: list[list[float]]) -> dict:
    """Moments and lag-1 autocorrelation pooled over windows (how synthetic data is judged in ch. 21)."""
    flat = [v for w in windows for v in w]
    if not flat:
        return {"windows": 0}
    m = LA.mean(flat)
    sd = LA.std(flat)
    sk = sum(((v - m) / sd) ** 3 for v in flat) / len(flat) if sd > 0 else 0.0
    ku = sum(((v - m) / sd) ** 4 for v in flat) / len(flat) if sd > 0 else 3.0
    ac = [a for w in windows if len(w) > 2 for a in [LA.pearson(w[:-1], w[1:])] if a is not None]
    absac = [a for w in windows if len(w) > 2 for a in [LA.pearson([abs(v) for v in w[:-1]], [abs(v) for v in w[1:]])] if a is not None]
    return {"mean": m, "std": sd, "skew": sk, "kurtosis": ku, "autocorr1": LA.mean(ac) if ac else None, "absAutocorr1": LA.mean(absac) if absac else None, "windows": len(windows)}


def block_bootstrap(r: list[float], window: int, n: int, block: int = 10, seed: int = 0) -> list[list[float]]:
    """Synthetic windows by stationary block bootstrap: the classical, model-free alternative to the GAN."""
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        w: list[float] = []
        while len(w) < window:
            s = rng.randrange(0, max(1, len(r) - block))
            w.extend(r[s:s + block])
        out.append(w[:window])
    return out
