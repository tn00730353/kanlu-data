"""標線模型：看一段拉直的路面照片，判斷每 20 公分是不是標線、哪一種。只用來核對 aerial.py 量到的標線，兩邊相同才採用。

輸入 [張, 120, 160, 3]：沿路每 0.5 公尺、橫向每 0.2 公尺；輸出 [張, 160, 4] 的機率：沒有、虛線、實線、黃線。
權重在 lanes_net.npz，由 train() 產生；需要 numpy、jax（訓練另需 optax）。
"""
import sys
from pathlib import Path
import numpy as np

HERE = Path(__file__).parent
KINDS = '-dsy'
SIZE = 120, 160


def layers():
    """名稱: (核大小, 進, 出, 步幅, 間隔)"""
    down = [('a', 5, 9, 24, 2), ('b', 3, 24, 32, 2), ('c', 3, 32, 48, 2), ('d', 3, 48, 64, 2)]
    side = [(f's{i}', 5, 128 if i == 0 else 64, 64, w) for i, w in enumerate((1, 2, 4, 8, 1))]
    return down, side


def shape(x):
    """亮度與顏色以整張的中間值為準；附上比左右兩旁亮多少"""
    import jax.numpy as j
    x = x.astype(j.float32); x = (x - j.median(x, axis=(1, 2), keepdims=True)) / 40; g = x.mean(3, keepdims=True); y = x[..., :1] / 2 + x[..., 1:2] / 2 - x[..., 2:]
    side = lambda a, n: a - j.maximum(j.roll(a, n, 2), j.roll(a, -n, 2))
    return j.clip(j.concatenate([x, g, y, side(g, 2), side(g, 3), side(y, 2), j.abs(g - j.roll(g, 1, 1))], 3), -4, 4)


def forward(p, x):
    import jax, jax.numpy as j
    x = shape(x); down, side = layers()
    norm = lambda n, x: (x - x.mean(-1, keepdims=True)) / (x.std(-1, keepdims=True) + 1e-3) * p[n + 'g'] + p[n + 'o']
    for n, _, _, _, step in down: x = jax.nn.gelu(norm(n, jax.lax.conv_general_dilated(x, p[n + 'w'], (step, 1), 'SAME', dimension_numbers=('NHWC', 'HWIO', 'NHWC'))))
    x = j.concatenate([x.mean(1), x.max(1)], -1)
    for i, (n, _, _, _, wide) in enumerate(side):
        y = jax.nn.gelu(norm(n, jax.lax.conv_general_dilated(x, p[n + 'w'], (1,), 'SAME', rhs_dilation=(wide,), dimension_numbers=('NWC', 'WIO', 'NWC')))); x = y if i == 0 else x + y
    return x @ p['zw'] + p['zo']


class Net:
    """分批執行，不足一批補零，避免重新編譯"""
    def __init__(self, path=HERE / 'lanes_net.npz', batch=32):
        import jax
        self.p = {k: v.astype(np.float32) for k, v in np.load(path).items()}; self.batch = batch; self.run = jax.jit(lambda p, x: jax.nn.softmax(forward(p, x)))

    def __call__(self, x):
        out = []
        for i in range(0, len(x), self.batch):
            q = x[i:i + self.batch]; pad = np.zeros((self.batch, *SIZE, 3), np.uint8); pad[:len(q)] = q; out.append(np.asarray(self.run(self.p, pad))[:len(q)])
        return np.concatenate(out) if out else np.zeros((0, SIZE[1], 4), np.float32)


def small(f):
    """aerial.Road.f（沿路 0.5 公尺、橫向 0.1 公尺）→ 模型輸入；不足 60 公尺的往返補滿"""
    f = f[:, :SIZE[1] * 2]; f = (f[:, 0::2] + f[:, 1::2]) / 2; f = np.clip(f, 0, 255).astype(np.uint8)
    return np.concatenate([f, f[::-1], f])[:SIZE[0]] if len(f) < SIZE[0] else f[:SIZE[0]]


def begin(rng):
    p = {}
    for n, k, a, b, _ in layers()[0]: p[n + 'w'] = rng.normal(0, (2 / (k * k * a)) ** .5, (k, k, a, b))
    for n, k, a, b, _ in layers()[1]: p[n + 'w'] = rng.normal(0, (2 / (k * a)) ** .5, (k, a, b))
    for n, _, _, b, _ in sum(layers(), []): p[n + 'g'] = np.ones(b); p[n + 'o'] = np.zeros(b)
    p['zw'] = rng.normal(0, .02, (64, 4)); p['zo'] = np.zeros(4); return {k: v.astype(np.float32) for k, v in p.items()}


def vary(rng, x, y):
    """訓練時的變化：前後左右翻面、橫移、前後位移、明暗與色偏、雜訊、遮住幾塊（車、樹影）"""
    x = x.astype(np.float32); y = y.copy(); n = len(x)
    for i in range(n):
        if rng.random() < .5: x[i] = x[i, ::-1]
        if rng.random() < .5: x[i] = x[i, :, ::-1]; y[i] = y[i, ::-1]
        s = int(rng.integers(-12, 13)); x[i] = np.roll(x[i], s, 1); y[i] = np.roll(y[i], s)
        if s: (y[i, :s] if s > 0 else y[i, s:])[...] = -1
        x[i] = np.roll(x[i], int(rng.integers(0, SIZE[0])), 0)
        x[i] = (x[i] - x[i].mean()) * rng.uniform(.6, 1.35) + x[i].mean() * rng.uniform(.6, 1.3) + rng.normal(0, 5, 3)
        if rng.random() < .3: x[i, :, :int(rng.integers(20, 140))] *= rng.uniform(.5, .8)
        for _ in range(int(rng.integers(0, 6))):
            a, b, h, w = int(rng.integers(0, 112)), int(rng.integers(0, 150)), int(rng.integers(5, 24)), int(rng.integers(5, 13)); x[i, a:a + h, b:b + w] = rng.uniform(20, 230, 3) if rng.random() < .6 else x[i, a:a + h, b:b + w] * .5
        x[i] += rng.normal(0, rng.uniform(0, 7), x[i].shape)
    return np.clip(x, 0, 255).astype(np.uint8), y


def train(target, seconds, *files):
    """files：npz，x 影像、y 每 20 公分的標線種類（-1 不計）、m 每張的 [緯度, 經度, …]。每五格 0.02 度留一格不訓練，用來驗證"""
    import time, jax, jax.numpy as j, optax
    d = [np.load(f) for f in files]; x, y, m = (np.concatenate([q[k] for q in d]) for k in 'xym'); held = (np.floor(m[:, 0] * 50) * 7 + np.floor(m[:, 1] * 50) * 3) % 5 == 0; a, b = np.where(~held)[0], np.where(held)[0]
    rng = np.random.default_rng(3); p = begin(rng); size = 24; print('訓練', len(a), '驗證', len(b), '參數', sum(v.size for v in p.values()), flush=True); weigh = j.array([1, 3., 3., 3.])
    limit = float(seconds); rate = [1.]; opt = optax.chain(optax.clip_by_global_norm(1.), optax.adamw(2e-3, weight_decay=.02)); s = opt.init(p)

    def loss(p, x, y):
        z = optax.softmax_cross_entropy_with_integer_labels(forward(p, x), j.maximum(y, 0)); w = (y >= 0) * weigh[j.maximum(y, 0)]; return (z * w).sum() / w.sum()

    @jax.jit
    def step(p, s, e, x, y, r):
        l, g = jax.value_and_grad(loss)(p, x, y); u, s = opt.update(g, s, p); p = jax.tree.map(lambda a, b: a + r * b, p, u); return p, s, jax.tree.map(lambda a, b: a * .998 + b * .002, e, p), l
    e = p; t0 = time.time(); k = 0; seen = []; told = 0
    while (t := (time.time() - t0) / limit) < 1:
        q = rng.choice(a, size); u, v = vary(rng, x[q], y[q]); p, s, e, l = step(p, s, e, u, v, float(min(1, k / 200) * (np.cos(np.pi * t) + 1) / 2)); k += 1; seen.append(float(l))
        if t > told: told += .05; print(k, round(float(np.mean(seen[-100:])), 4), flush=True)
    np.savez_compressed(target, **{n: np.asarray(v, np.float16) for n, v in e.items()}); z = Net(target)(x[b]).argmax(2); good = y[b] >= 0
    print('驗證 每格相同', round(float((z == y[b])[good].mean()), 4)); [print(KINDS[c], '找到', round(float((z[y[b] == c] == c).mean()), 3), '說是時正確', round(float((y[b][(z == c) & good] == c).mean()), 3)) for c in range(4)]


if __name__ == '__main__': train(*sys.argv[1:])
