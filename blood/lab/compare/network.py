"""Repeats `lab.train.main`'s run in numpy from the files it left, and compares them step by step.

uv run --frozen --with numpy python blood/lab/compare/network.py OUT_DIR [tanh]
"""

import sys
import time
from pathlib import Path

import numpy as np

WIDTH, HIDDEN, BATCH, EPOCHS, RATE = 8, 32, 256, 3, 0.001
SHAPES = [(WIDTH, HIDDEN), (1, HIDDEN), (HIDDEN, HIDDEN), (1, HIDDEN), (HIDDEN, 1), (1, 1)]


def views(flat: np.ndarray) -> list[np.ndarray]:
    """Each layer's weights and bias, as views into one flat array."""
    out, at = [], 0
    for rows, cols in SHAPES:
        out.append(flat[at : at + rows * cols].reshape(rows, cols))
        at += rows * cols
    return out


def loss_and_gradient(
    parameters: list[np.ndarray], gradient: list[np.ndarray], x: np.ndarray, y: np.ndarray, tanh: bool
) -> float:
    w1, b1, w2, b2, w3, b3 = parameters
    g = gradient

    def bend(a: np.ndarray) -> np.ndarray:
        return np.tanh(a) if tanh else np.maximum(a, 0.0)

    def slope(h: np.ndarray) -> np.ndarray:
        return 1.0 - h * h if tanh else (h > 0).astype(h.dtype)

    h1 = bend(x @ w1 + b1)
    h2 = bend(h1 @ w2 + b2)
    gap = h2 @ w3 + b3 - y
    d3 = gap * (2.0 / len(x))
    d2 = (d3 @ w3.T) * slope(h2)
    d1 = (d2 @ w2.T) * slope(h1)
    for (weights, bias), (inputs, d) in zip(((0, 1), (2, 3), (4, 5)), ((x, d1), (h1, d2), (h2, d3)), strict=True):
        np.matmul(inputs.T, d, out=g[weights])
        np.sum(d, axis=0, keepdims=True, out=g[bias])
    return float(np.mean(gap * gap))


def main() -> None:
    out, tanh = Path(sys.argv[1]), sys.argv[2:] == ["tanh"]
    x = np.fromfile(out / "x.f64").reshape(-1, WIDTH)
    y = np.fromfile(out / "y.f64").reshape(-1, 1)
    order = np.fromfile(out / "order.f64").astype(np.int64).reshape(EPOCHS, -1)
    parameters = np.fromfile(out / "initial.f64")
    gradient, first, second = (np.zeros_like(parameters) for _ in range(3))
    losses = []
    start = time.perf_counter()
    for picks in order:
        for b in range(len(x) // BATCH):
            at = picks[b * BATCH : (b + 1) * BATCH]
            losses.append(loss_and_gradient(views(parameters), views(gradient), x[at], y[at], tanh))
            step = len(losses)
            first = 0.9 * first + (1 - 0.9) * gradient
            second = 0.999 * second + (1 - 0.999) * gradient * gradient
            parameters -= RATE * (first / (1 - 0.9**step)) / (np.sqrt(second / (1 - 0.999**step)) + 1e-8)
    took = time.perf_counter() - start
    blood = np.fromfile(out / "losses.f64")
    gap = np.abs(np.array(losses) - blood) / blood
    print(f"numpy: {len(losses)} steps in {took * 1000:.0f} ms")
    for n in (1, 10, 100, 1000, len(losses)):
        print(f"largest relative difference in loss over the first {n} steps: {gap[:n].max():.1e}")
    print(f"largest difference in a final parameter: {np.abs(parameters - np.fromfile(out / 'final.f64')).max():.1e}")

    gram = x.T @ x + np.eye(WIDTH)
    ridge = np.linalg.solve(gram, x.T @ y)[:, 0]
    print(f"largest difference in a ridge weight: {np.abs(ridge - np.fromfile(out / 'ridge.f64')).max():.1e}")


if __name__ == "__main__":
    main()
