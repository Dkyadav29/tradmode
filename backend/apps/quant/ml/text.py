"""Text data for trading (Jansen ch. 14–16) on the stored news headlines, without spaCy / gensim.

* Tokenising, n-grams, bag-of-words and TF-IDF document-term matrices (sparse dicts), cosine similarity.
* `MultinomialNB`: the naive Bayes classifier of chapter 14 for headline sentiment and for next-session direction.
* `lsi`: latent semantic indexing by truncated SVD (subspace iteration on the term-term Gram matrix).
* `lda`: latent Dirichlet allocation by collapsed Gibbs sampling with perplexity and UMass coherence (chapter 15).
* `word2vec`: a small skip-gram model with negative sampling trained by SGD (chapter 16); `most_similar` and
  averaged document vectors for a downstream classifier.
* `lexicon_sentiment`: a compact finance lexicon (Loughran-McDonald style) as the rules baseline.
"""

from __future__ import annotations

import math
import random
import re
from collections import Counter

STOPWORDS = set("""a an the and or of to in on for with at by from as is are was were be been being this that these those it its
into over under after before about against between during without within up down out off than then there here where when
while who whom whose which what why how all any both each few more most other some such no nor not only own same so too very
can will just should now has have had having do does did doing i me my we our you your he him his she her they them their
s t ltd inc co plc nse bse rs crore cr lakh pct per vs via amid says said say""".split())
TOKEN_RE = re.compile(r"[a-z][a-z'\-]+|\d+(?:\.\d+)?%?")

POSITIVE = set("""gain gains gained rally rallies surge surges jump jumps soar soars record high higher strong stronger upgrade upgraded
beat beats outperform outperforms profit profits growth grow grows expand expands expansion boost boosts bullish buy buyback
dividend positive improve improved improves recovery recover rebound rebounds win wins award awarded order orders contract
approval approved launch launches milestone robust healthy momentum optimistic upside raise raises raised hike hikes""".split())
NEGATIVE = set("""loss losses lose loses fall falls fell drop drops plunge plunges slump slumps crash crashes decline declines declined
weak weaker downgrade downgraded miss misses underperform cut cuts fraud probe investigation penalty fine fined default
bankrupt bankruptcy debt downturn recession bearish sell selloff sell-off negative risk risks concern concerns warning warns
delay delays delayed halt halts suspended suspension lawsuit litigation resign resigns resignation layoff layoffs slowdown
dip dips low lower lowest volatile volatility pressure pressures""".split())


# --------------------------------------------------------------------------- tokens
def tokenize(text: str, stop: set | None = STOPWORDS, min_len: int = 2) -> list[str]:
    toks = TOKEN_RE.findall(text.lower())
    return [t for t in toks if len(t) >= min_len and (stop is None or t not in stop)]


def ngrams(tokens: list[str], n: int = 2) -> list[str]:
    return ["_".join(tokens[i:i + n]) for i in range(len(tokens) - n + 1)]


def stem(token: str) -> str:
    """A light suffix stripper (the chapter uses TextBlob's stemmer); enough to merge inflections."""
    for suf in ("ings", "ing", "edly", "ed", "es", "s", "ly"):
        if token.endswith(suf) and len(token) - len(suf) >= 3:
            return token[: -len(suf)]
    return token


class Vocabulary:
    def __init__(self, docs: list[list[str]], min_df: int = 2, max_df_share: float = 0.5, max_terms: int = 5000):
        n = len(docs)
        df = Counter(t for d in docs for t in set(d))
        terms = [t for t, c in df.items() if c >= min_df and c / max(1, n) <= max_df_share]
        terms.sort(key=lambda t: (-df[t], t))
        self.terms = terms[:max_terms]
        self.index = {t: i for i, t in enumerate(self.terms)}
        self.df = {t: df[t] for t in self.terms}
        self.n_docs = n

    def __len__(self):
        return len(self.terms)


def bag_of_words(docs: list[list[str]], vocab: Vocabulary) -> list[dict[int, float]]:
    out = []
    for d in docs:
        c: dict[int, float] = {}
        for t in d:
            j = vocab.index.get(t)
            if j is not None:
                c[j] = c.get(j, 0.0) + 1.0
        out.append(c)
    return out


def tfidf(docs: list[list[str]], vocab: Vocabulary, sublinear: bool = True, norm: bool = True) -> list[dict[int, float]]:
    n = vocab.n_docs
    idf = [math.log((1 + n) / (1 + vocab.df[t])) + 1.0 for t in vocab.terms]
    out = []
    for bow in bag_of_words(docs, vocab):
        v = {j: ((1 + math.log(c)) if sublinear else c) * idf[j] for j, c in bow.items()}
        if norm:
            s = math.sqrt(sum(x * x for x in v.values())) or 1.0
            v = {j: x / s for j, x in v.items()}
        out.append(v)
    return out


def cosine(a: dict[int, float], b: dict[int, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    num = sum(v * b.get(j, 0.0) for j, v in a.items())
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return num / (na * nb) if na > 0 and nb > 0 else 0.0


# --------------------------------------------------------------------------- naive Bayes
class MultinomialNB:
    def __init__(self, alpha: float = 1.0):
        self.alpha = alpha
        self.classes: list = []
        self.log_prior: dict = {}
        self.log_lik: dict = {}
        self.n_terms = 0

    def fit(self, X: list[dict[int, float]], y: list, n_terms: int) -> "MultinomialNB":
        self.n_terms = n_terms
        self.classes = sorted(set(y))
        counts = {c: [0.0] * n_terms for c in self.classes}
        n_c = Counter(y)
        for x, c in zip(X, y):
            row = counts[c]
            for j, v in x.items():
                row[j] += v
        total = len(y)
        for c in self.classes:
            self.log_prior[c] = math.log(n_c[c] / total)
            tot = sum(counts[c]) + self.alpha * n_terms
            self.log_lik[c] = [math.log((v + self.alpha) / tot) for v in counts[c]]
        return self

    def log_proba(self, x: dict[int, float]) -> dict:
        scores = {c: self.log_prior[c] + sum(v * self.log_lik[c][j] for j, v in x.items()) for c in self.classes}
        m = max(scores.values())
        z = sum(math.exp(s - m) for s in scores.values())
        return {c: s - m - math.log(z) for c, s in scores.items()}

    def predict_proba(self, X: list[dict[int, float]]) -> list[dict]:
        return [{c: math.exp(v) for c, v in self.log_proba(x).items()} for x in X]

    def predict(self, X: list[dict[int, float]]) -> list:
        return [max(self.log_proba(x).items(), key=lambda kv: kv[1])[0] for x in X]

    def top_terms(self, vocab: Vocabulary, c, n: int = 15, against=None) -> list[str]:
        """Most indicative terms for class c (log-likelihood ratio against the other class or the average)."""
        others = [k for k in self.classes if k != c] if against is None else [against]
        if not others:
            return []
        scores = [(self.log_lik[c][j] - sum(self.log_lik[o][j] for o in others) / len(others), j) for j in range(self.n_terms)]
        scores.sort(reverse=True)
        return [vocab.terms[j] for _, j in scores[:n]]


def lexicon_sentiment(text: str) -> dict:
    toks = tokenize(text, stop=None)
    pos = sum(1 for t in toks if t in POSITIVE or stem(t) in POSITIVE)
    neg = sum(1 for t in toks if t in NEGATIVE or stem(t) in NEGATIVE)
    score = (pos - neg) / (pos + neg) if pos + neg else 0.0
    return {"positive": pos, "negative": neg, "score": score, "label": "positive" if score > 0 else "negative" if score < 0 else "neutral"}


# --------------------------------------------------------------------------- LSI
def lsi(X: list[dict[int, float]], n_terms: int, k: int = 10, iters: int = 30, seed: int = 0) -> dict:
    """Truncated SVD of the document-term matrix by subspace iteration on XᵀX (terms × terms, applied implicitly).
    Returns the topic-term loadings and document coordinates."""
    rng = random.Random(seed)
    k = min(k, n_terms, len(X))
    V = [[rng.gauss(0, 1) for _ in range(n_terms)] for _ in range(k)]
    V = _gram_schmidt(V)

    def apply_XtX(v):
        # X v then Xᵀ (X v)
        xv = [sum(val * v[j] for j, val in x.items()) for x in X]
        out = [0.0] * n_terms
        for x, s in zip(X, xv):
            if s:
                for j, val in x.items():
                    out[j] += val * s
        return out

    for _ in range(iters):
        V = _gram_schmidt([apply_XtX(v) for v in V])
    sv = []
    for v in V:
        xv = [sum(val * v[j] for j, val in x.items()) for x in X]
        sv.append(math.sqrt(sum(s * s for s in xv)))
    k = len(V)  # Gram-Schmidt drops directions of a rank-deficient matrix, so fewer than k components may survive
    order = sorted(range(k), key=lambda i: -sv[i])
    V = [V[i] for i in order]
    sv = [sv[i] for i in order]
    docs = [[sum(val * v[j] for j, val in x.items()) for v in V] for x in X]
    return {"components": V, "singularValues": sv, "docs": docs}


def _gram_schmidt(V):
    out = []
    for v in V:
        w = list(v)
        for u in out:
            p = sum(a * b for a, b in zip(w, u))
            w = [a - p * b for a, b in zip(w, u)]
        nrm = math.sqrt(sum(a * a for a in w))
        if nrm > 1e-12:
            out.append([a / nrm for a in w])
    return out


def topic_terms(components: list[list[float]], vocab: Vocabulary, n: int = 10) -> list[list[str]]:
    return [[vocab.terms[j] for j in sorted(range(len(c)), key=lambda j: -abs(c[j]))[:n]] for c in components]


# --------------------------------------------------------------------------- LDA
def lda(docs: list[list[int]], n_terms: int, k: int = 8, iters: int = 150, alpha: float | None = None, beta: float = 0.01, seed: int = 0) -> dict:
    """Collapsed Gibbs sampling. `docs` are lists of term indices (repeats allowed)."""
    rng = random.Random(seed)
    alpha = alpha if alpha is not None else 50.0 / k
    D = len(docs)
    ndk = [[0] * k for _ in range(D)]
    nkw = [[0] * n_terms for _ in range(k)]
    nk = [0] * k
    z = []
    for d, doc in enumerate(docs):
        zd = []
        for w in doc:
            t = rng.randrange(k)
            zd.append(t)
            ndk[d][t] += 1
            nkw[t][w] += 1
            nk[t] += 1
        z.append(zd)
    Vb = n_terms * beta
    for _ in range(iters):
        for d, doc in enumerate(docs):
            zd = z[d]
            nd = ndk[d]
            for i, w in enumerate(doc):
                t = zd[i]
                nd[t] -= 1
                nkw[t][w] -= 1
                nk[t] -= 1
                probs = [(nd[j] + alpha) * (nkw[j][w] + beta) / (nk[j] + Vb) for j in range(k)]
                r = rng.random() * sum(probs)
                acc = 0.0
                for j, p in enumerate(probs):
                    acc += p
                    if acc >= r:
                        t = j
                        break
                zd[i] = t
                nd[t] += 1
                nkw[t][w] += 1
                nk[t] += 1
    phi = [[(nkw[j][w] + beta) / (nk[j] + Vb) for w in range(n_terms)] for j in range(k)]
    theta = [[(ndk[d][j] + alpha) / (len(docs[d]) + k * alpha) for j in range(k)] for d in range(D)]
    # perplexity
    ll = 0.0
    N = 0
    for d, doc in enumerate(docs):
        for w in doc:
            ll += math.log(sum(theta[d][j] * phi[j][w] for j in range(k)))
            N += 1
    return {"phi": phi, "theta": theta, "perplexity": math.exp(-ll / N) if N else None, "k": k, "alpha": alpha, "beta": beta}


def lda_coherence(phi: list[list[float]], docs: list[list[int]], top_n: int = 10) -> list[float]:
    """UMass coherence per topic: Σ log((D(wi, wj) + 1) / D(wj)) over the top-n term pairs."""
    doc_sets = [set(d) for d in docs]
    out = []
    for row in phi:
        top = sorted(range(len(row)), key=lambda w: -row[w])[:top_n]
        score = 0.0
        for i in range(1, len(top)):
            for j in range(i):
                dj = sum(1 for s in doc_sets if top[j] in s)
                dij = sum(1 for s in doc_sets if top[i] in s and top[j] in s)
                score += math.log((dij + 1) / max(dj, 1))
        out.append(score)
    return out


# --------------------------------------------------------------------------- word2vec (skip-gram, negative sampling)
class Word2Vec:
    def __init__(self, dim: int = 32, window: int = 3, negatives: int = 5, lr: float = 0.025, epochs: int = 3, min_count: int = 3, seed: int = 0):
        self.dim, self.window, self.negatives, self.lr, self.epochs, self.min_count, self.seed = dim, window, negatives, lr, epochs, min_count, seed
        self.vocab: list[str] = []
        self.index: dict[str, int] = {}
        self.W: list[list[float]] = []
        self.C: list[list[float]] = []

    def fit(self, sentences: list[list[str]]) -> "Word2Vec":
        rng = random.Random(self.seed)
        cnt = Counter(t for s in sentences for t in s)
        self.vocab = [t for t, c in cnt.items() if c >= self.min_count]
        self.index = {t: i for i, t in enumerate(self.vocab)}
        V = len(self.vocab)
        if V == 0:
            return self
        d = self.dim
        self.W = [[(rng.random() - 0.5) / d for _ in range(d)] for _ in range(V)]
        self.C = [[0.0] * d for _ in range(V)]
        # unigram^0.75 table for negatives
        weights = [cnt[t] ** 0.75 for t in self.vocab]
        tot = sum(weights)
        table = []
        acc = 0.0
        for i, w in enumerate(weights):
            acc += w / tot
            table.append(acc)
        from bisect import bisect_left

        def sample_neg():
            return bisect_left(table, rng.random())

        enc = [[self.index[t] for t in s if t in self.index] for s in sentences]
        lr = self.lr
        for ep in range(self.epochs):
            rng.shuffle(enc)
            for s in enc:
                for i, w in enumerate(s):
                    win = rng.randint(1, self.window)
                    for j in range(max(0, i - win), min(len(s), i + win + 1)):
                        if j == i:
                            continue
                        c = s[j]
                        self._update(w, c, 1.0, lr)
                        for _ in range(self.negatives):
                            n = sample_neg()
                            if n != c:
                                self._update(w, n, 0.0, lr)
            lr = self.lr * (1 - (ep + 1) / self.epochs) + 1e-4
        return self

    def _update(self, w: int, c: int, label: float, lr: float):
        vw, vc = self.W[w], self.C[c]
        z = sum(a * b for a, b in zip(vw, vc))
        p = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))
        g = (p - label) * lr
        for k in range(self.dim):
            gw = g * vc[k]
            vc[k] -= g * vw[k]
            vw[k] -= gw

    def vector(self, word: str) -> list[float] | None:
        i = self.index.get(word)
        return self.W[i] if i is not None else None

    def most_similar(self, word: str, n: int = 8) -> list[tuple[str, float]]:
        v = self.vector(word)
        if v is None:
            return []
        nv = math.sqrt(sum(a * a for a in v)) or 1.0
        sims = []
        for t, i in self.index.items():
            if t == word:
                continue
            u = self.W[i]
            nu = math.sqrt(sum(a * a for a in u)) or 1.0
            sims.append((t, sum(a * b for a, b in zip(v, u)) / (nv * nu)))
        sims.sort(key=lambda x: -x[1])
        return sims[:n]

    def analogy(self, a: str, b: str, c: str, n: int = 5) -> list[tuple[str, float]]:
        """a is to b as c is to ? (b − a + c)."""
        va, vb, vc = self.vector(a), self.vector(b), self.vector(c)
        if va is None or vb is None or vc is None:
            return []
        q = [y - x + z for x, y, z in zip(va, vb, vc)]
        nq = math.sqrt(sum(x * x for x in q)) or 1.0
        sims = []
        for t, i in self.index.items():
            if t in (a, b, c):
                continue
            u = self.W[i]
            nu = math.sqrt(sum(x * x for x in u)) or 1.0
            sims.append((t, sum(x * y for x, y in zip(q, u)) / (nq * nu)))
        sims.sort(key=lambda x: -x[1])
        return sims[:n]

    def doc_vector(self, tokens: list[str]) -> list[float]:
        vs = [self.W[self.index[t]] for t in tokens if t in self.index]
        if not vs:
            return [0.0] * self.dim
        return [sum(v[k] for v in vs) / len(vs) for k in range(self.dim)]
