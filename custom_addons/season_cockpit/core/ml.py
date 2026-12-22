"""Tiny machine-learning toolkit in pure Python (no numpy): ridge regression.

Features are standardised (mean 0, std 1) before fitting; the intercept is not
penalised. Solved with the normal equations (X'X + lambda I) w = X'y by
Gaussian elimination: fine for a few dozen features and a few thousand rows.
"""
import math


def _solve(a, b):
    """Solve a x = b (a: n x n list of lists) by Gaussian elimination with partial pivoting."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-12:
            raise ValueError("singular matrix")
        m[col], m[piv] = m[piv], m[col]
        p = m[col][col]
        for r in range(col + 1, n):
            f = m[r][col] / p
            if f:
                row_r, row_c = m[r], m[col]
                for c in range(col, n + 1):
                    row_r[c] -= f * row_c[c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        s = m[r][n] - sum(m[r][c] * x[c] for c in range(r + 1, n))
        x[r] = s / m[r][r]
    return x


class Ridge:
    """Linear regression with an L2 penalty. ``to_dict``/``from_dict`` store it as JSON."""

    def __init__(self, alpha=1.0):
        self.alpha = alpha
        self.means = self.stds = self.coef = None
        self.intercept = 0.0

    def fit(self, X, y):
        if not X:
            raise ValueError("no training rows")
        n, k = len(X), len(X[0])
        self.means = [sum(r[j] for r in X) / n for j in range(k)]
        self.stds = []
        for j in range(k):
            var = sum((r[j] - self.means[j]) ** 2 for r in X) / n
            self.stds.append(math.sqrt(var) if var > 1e-12 else 1.0)
        Z = [[(r[j] - self.means[j]) / self.stds[j] for j in range(k)] for r in X]
        ymean = sum(y) / n
        yc = [v - ymean for v in y]
        a = [[0.0] * k for _ in range(k)]
        b = [0.0] * k
        for row, t in zip(Z, yc):
            for i in range(k):
                zi = row[i]
                if zi:
                    b[i] += zi * t
                    ai = a[i]
                    for j in range(i, k):
                        ai[j] += zi * row[j]
        for i in range(k):
            for j in range(i):
                a[i][j] = a[j][i]
            a[i][i] += self.alpha
        self.coef = _solve(a, b)
        self.intercept = ymean
        return self

    def predict_one(self, x):
        return self.intercept + sum(c * (v - m) / s for c, v, m, s in zip(self.coef, x, self.means, self.stds))

    def predict(self, X):
        return [self.predict_one(x) for x in X]

    def to_dict(self):
        return {"alpha": self.alpha, "means": self.means, "stds": self.stds, "coef": self.coef,
                "intercept": self.intercept}

    @classmethod
    def from_dict(cls, d):
        r = cls(d["alpha"])
        r.means, r.stds, r.coef, r.intercept = d["means"], d["stds"], d["coef"], d["intercept"]
        return r


def mean(values):
    values = list(values)
    return sum(values) / len(values) if values else 0.0
