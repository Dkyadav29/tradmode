"""Deep reinforcement learning — building a trading agent (Jansen ch. 22), at the scale pure Python allows.

* `TradingEnv`: one stock's daily bars; the agent is flat or long one unit, pays a cost per switch, observes a
  small state (recent returns, position, volatility bucket) and receives the position's net return as reward.
* `QLearningAgent`: tabular Q-learning on a discretised state (the chapter starts with Q-learning before DDQN).
* `DQNAgent`: double DQN with experience replay and a target network, with the `MLP` of `deep.py` as the Q network.
* `train_and_test`: fit on the first part of the history, run greedily on the held-out part and compare with
  buy-and-hold; everything is reported net of costs.
"""

from __future__ import annotations

import math
import random

from . import linalg as LA
from .deep import MLP

ACTIONS = ["flat", "long"]


class TradingEnv:
    def __init__(self, returns: list[float], features: list[list[float]], cost: float = 0.001):
        self.r, self.X, self.cost = returns, features, cost
        self.t = 0
        self.pos = 0

    def reset(self, start: int = 0) -> list[float]:
        self.t, self.pos = start, 0
        return self.state()

    def state(self) -> list[float]:
        return self.X[self.t] + [float(self.pos)]

    def step(self, action: int) -> tuple[list[float], float, bool]:
        """Act at the close of t, earn the next session's return on the position held."""
        switch = abs(action - self.pos)
        self.pos = action
        reward = self.pos * self.r[self.t + 1] - self.cost * switch
        self.t += 1
        done = self.t >= len(self.r) - 1
        return self.state(), reward, done


def make_features(c: list[float], lookbacks=(1, 5, 21)) -> tuple[list[float], list[list[float]], int]:
    """Returns (daily returns, feature rows aligned with returns index, first usable index)."""
    n = len(c)
    r = [0.0] + [c[i] / c[i - 1] - 1 for i in range(1, n)]
    vol = [0.0] * n
    for i in range(20, n):
        w = r[i - 19:i + 1]
        vol[i] = LA.std(w, 0)
    X = []
    first = max(lookbacks) + 20
    for i in range(n):
        if i < first:
            X.append([0.0] * (len(lookbacks) + 1))
            continue
        X.append([c[i] / c[i - lb] - 1 for lb in lookbacks] + [vol[i] * math.sqrt(252)])
    return r, X, first


def discretise(state: list[float], bins: int = 3) -> tuple:
    """Each feature (except the position) into {−1, 0, +1} by thresholds at ±0.5 std-equivalents."""
    out = []
    for v in state[:-1]:
        out.append(-1 if v < -0.01 else 1 if v > 0.01 else 0)
    out.append(int(state[-1]))
    return tuple(out)


class QLearningAgent:
    def __init__(self, alpha: float = 0.1, gamma: float = 0.95, epsilon: float = 0.1, seed: int = 0):
        self.alpha, self.gamma, self.epsilon = alpha, gamma, epsilon
        self.Q: dict[tuple, list[float]] = {}
        self.rng = random.Random(seed)

    def q(self, s: tuple) -> list[float]:
        return self.Q.setdefault(s, [0.0, 0.0])

    def act(self, s: tuple, greedy: bool = False) -> int:
        if not greedy and self.rng.random() < self.epsilon:
            return self.rng.randrange(2)
        q = self.q(s)
        return 1 if q[1] > q[0] else 0

    def learn(self, s, a, r, s2, done):
        q = self.q(s)
        target = r if done else r + self.gamma * max(self.q(s2))
        q[a] += self.alpha * (target - q[a])


class DQNAgent:
    def __init__(self, n_state: int, hidden: int = 16, gamma: float = 0.95, epsilon: float = 0.2, epsilon_min: float = 0.02, decay: float = 0.995,
                 lr: float = 1e-3, batch: int = 32, replay: int = 2000, target_sync: int = 100, seed: int = 0):
        self.gamma, self.epsilon, self.epsilon_min, self.decay, self.batch, self.target_sync = gamma, epsilon, epsilon_min, decay, batch, target_sync
        self.rng = random.Random(seed)
        self.q = MLP([n_state, hidden, 2], task="reg", lr=lr, seed=seed)
        self.q.mu, self.q.sd = [0.0] * n_state, [1.0] * n_state
        self.target = MLP([n_state, hidden, 2], task="reg", lr=lr, seed=seed)
        self.target.mu, self.target.sd = self.q.mu, self.q.sd
        self._sync()
        self.memory: list[tuple] = []
        self.replay = replay
        self.steps = 0
        self.opt = None

    def _sync(self):
        self.target.W = [[r[:] for r in W] for W in self.q.W]
        self.target.b = [b[:] for b in self.q.b]

    def values(self, s: list[float], net=None) -> list[float]:
        net = net or self.q
        return net._forward(s)[0][-1]

    def act(self, s: list[float], greedy: bool = False) -> int:
        if not greedy and self.rng.random() < self.epsilon:
            return self.rng.randrange(2)
        v = self.values(s)
        return 1 if v[1] > v[0] else 0

    def remember(self, s, a, r, s2, done):
        self.memory.append((s, a, r, s2, done))
        if len(self.memory) > self.replay:
            self.memory.pop(0)

    def learn(self):
        if len(self.memory) < self.batch:
            return
        from .deep import Adam

        if self.opt is None:
            self.opt = Adam([(len(W), len(W[0])) for W in self.q.W] + [(1, len(b)) for b in self.q.b], self.q.lr)
        batch = self.rng.sample(self.memory, self.batch)
        gW = [[[0.0] * len(W[0]) for _ in W] for W in self.q.W]
        gb = [[0.0] * len(b) for b in self.q.b]
        for s, a, r, s2, done in batch:
            # double DQN: action from the online net, value from the target net
            if done:
                y = r
            else:
                a2 = 1 if self.values(s2)[1] > self.values(s2)[0] else 0
                y = r + self.gamma * self.values(s2, self.target)[a2]
            acts, pre = self.q._forward(s)
            out = acts[-1]
            delta = [out[a] - y if k == a else 0.0 for k in range(2)]
            # manual backward for 2 outputs
            for li in range(len(self.q.W) - 1, -1, -1):
                a_prev = acts[li]
                W = self.q.W[li]
                for i, d in enumerate(delta):
                    if d == 0.0:
                        continue
                    gb[li][i] += d
                    row = gW[li][i]
                    for j, av in enumerate(a_prev):
                        row[j] += d * av
                if li > 0:
                    z_prev = pre[li - 1]
                    delta = [sum(W[i][j] * delta[i] for i in range(len(delta))) * (1.0 if z_prev[j] > 0 else 0.0) for j in range(len(z_prev))]
        m = len(batch)
        self.opt.step(self.q.W + [[b] for b in self.q.b], [[[v / m for v in r] for r in g] for g in gW] + [[[v / m for v in g]] for g in gb])
        self.steps += 1
        if self.steps % self.target_sync == 0:
            self._sync()
        self.epsilon = max(self.epsilon_min, self.epsilon * self.decay)


def run_episode(env: TradingEnv, agent, start: int, end: int, learn: bool, tabular: bool) -> dict:
    s = env.reset(start)
    rewards, positions = [], []
    while env.t < end - 1:
        key = discretise(s) if tabular else s
        a = agent.act(key, greedy=not learn)
        s2, r, done = env.step(a)
        key2 = discretise(s2) if tabular else s2
        if learn:
            if tabular:
                agent.learn(key, a, r, key2, done or env.t >= end - 1)
            else:
                agent.remember(key, a, r, key2, done or env.t >= end - 1)
                agent.learn()
        rewards.append(r)
        positions.append(a)
        s = s2
        if done:
            break
    return {"rewards": rewards, "positions": positions}


def train_and_test(c: list[float], dates: list, cost: float = 0.001, episodes: int = 20, agent_kind: str = "q", seed: int = 0, train_fraction: float = 0.7) -> dict:
    r, X, first = make_features(c)
    n = len(c)
    cut = first + int((n - first) * train_fraction)
    env = TradingEnv(r, X, cost)
    tabular = agent_kind == "q"
    agent = QLearningAgent(seed=seed) if tabular else DQNAgent(len(X[0]) + 1, seed=seed)
    train_curve = []
    for ep in range(episodes):
        res = run_episode(env, agent, first, cut, learn=True, tabular=tabular)
        train_curve.append(sum(res["rewards"]))
        if tabular:
            agent.epsilon = max(0.02, agent.epsilon * 0.9)
    test = run_episode(env, agent, cut, n, learn=False, tabular=tabular)
    rew = test["rewards"]
    bh = r[cut + 1:cut + 1 + len(rew)]
    sd = LA.std(rew)
    sdb = LA.std(bh)
    eq, eqb, equity = 1.0, 1.0, []
    for i, (a, b) in enumerate(zip(rew, bh)):
        eq *= 1 + a
        eqb *= 1 + b
        if i % max(1, len(rew) // 150) == 0:
            equity.append([str(dates[cut + 1 + i]), round(eq, 5), round(eqb, 5)])
    switches = sum(1 for i in range(1, len(test["positions"])) if test["positions"][i] != test["positions"][i - 1])
    return {
        "agent": "Q-learning (tabular)" if tabular else "Double DQN (MLP Q-network, replay, target net)", "episodes": episodes, "trainCurve": train_curve,
        "trainFrom": str(dates[first]), "testFrom": str(dates[cut]), "testTo": str(dates[-1]), "testSessions": len(rew),
        "agentTotalReturn": eq - 1, "buyHoldTotalReturn": eqb - 1,
        "agentSharpe": (LA.mean(rew) / sd * math.sqrt(252)) if sd > 0 else None, "buyHoldSharpe": (LA.mean(bh) / sdb * math.sqrt(252)) if sdb > 0 else None,
        "timeInMarket": sum(test["positions"]) / len(test["positions"]) if test["positions"] else None, "switches": switches, "equity": equity,
        "qTableStates": len(agent.Q) if tabular else None, "note": "Out-of-sample run with a greedy policy after training on the earlier part; costs charged on every switch.",
    }
