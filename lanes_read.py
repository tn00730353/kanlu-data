"""整段路的判讀模型：看一段拉直的路面照片，讀出本向有幾條車道、有沒有慢車道、車道之間是虛線還是實線。

用在 aerial.py 量不出來的地方（彎路、線被車或樹影擋住一部分）。模型有兩個答案：整張看的車道數，和逐格畫出的路面與標線；
兩個答案相同、把握夠高，而且照片上量得到那些線才算讀到。權重在 lanes_read.onnx；需要 numpy、onnxruntime。
"""
from pathlib import Path
import numpy as np

HERE = Path(__file__).parent
H, W = 120, 160  # 沿路每 0.5 公尺、橫向每 0.2 公尺
NONE = 99.


def ready(x, geo):
    """x [張, 120, 160, 3]；geo [張, 6]：圖資上這條路的橫向位置（公尺）、是否單行、旁邊四條路的位置（沒有為 99）"""
    x = np.moveaxis(x.astype(np.float32), 3, 1); mid = lambda a: np.sort(a.reshape(*a.shape[:2], -1), 2)[..., (H * W - 1) // 2]
    x = (x - mid(x).mean(1)[:, None, None, None]) / 40; g = x.mean(1, keepdims=True); y = (x[:, :1] + x[:, 1:2]) / 2 - x[:, 2:]; y = y - mid(y)[:, :, None, None]
    side = lambda a, n: a - np.maximum(np.roll(a, n, 3), np.roll(a, -n, 3)); geo = np.asarray(geo, np.float32)
    at = (np.arange(W, dtype=np.float32) + .5) * .2 - 16; bump = lambda c: np.exp(-((at[None] - c[:, None]) / 1.5) ** 2); wide = lambda a: np.broadcast_to(a[:, None, None], (len(x), 1, H, W))
    more = [bump(geo[:, 0]), np.max([bump(geo[:, 2 + i]) for i in range(4)], 0), np.broadcast_to(geo[:, 1:2], (len(x), W)), np.broadcast_to(at / 16, (len(x), W))]
    return np.clip(np.concatenate([x, g, y, side(g, 2), side(g, 3), side(y, 2), *map(wide, more)], 1), -4, 4).astype(np.float32)


def soft(a, axis): a = np.exp(a - a.max(axis, keepdims=True)); return a / a.sum(axis, keepdims=True)


def draw(road, line, ref, one):
    """逐格的結果 → 每段（沿路 4 公尺）的車道數、慢車道與分隔線種類；[15, 160, 3]、[15, 160, 4]"""
    out = []
    for r, l in zip(road, line):
        k = r.argmax(1); on = k > 0; edge = np.flatnonzero(np.diff(np.r_[0, on.astype(int), 0])); runs = [(a, b) for a, b in zip(edge[::2], edge[1::2]) if b - a >= 11]
        if not runs: continue
        c = (ref + 16) / .2; far = lambda q: abs((q[0] + q[1]) / 2 - c) if one else abs(q[0] - c)
        a, b = min(runs, key=far)
        if far((a, b)) > 40: continue
        slow = int((k[a:b] == 2).sum()) >= 6; end = a + int(np.flatnonzero(k[a:b] == 2)[0]) if slow else b
        if end - a < 11: continue
        some = 1 - l[:, 0]; cut = []; i = a + 8
        while i < end - 7:
            if some[i] > .45 and some[i] == some[max(a, i - 6):i + 7].max(): cut.append(i); i += 8
            else: i += 1
        out.append((len(cut) + 1, slow, [l[i, 1:3].copy() for i in cut], end - a))
    return out


def proof(x, road, line, geo, lanes, div):
    """模型的答案再用照片量一次：中線和每條分隔線都要真的有亮起來，虛線約四成、實線幾乎整段；量不到就不算"""
    n = lanes.count('.'); one = geo[1] > .5; g = np.asarray(x, np.float32); m = g.mean(2); k = road.argmax(0); some = 1 - line[0]; c = (geo[0] + 16) / .2; out = []
    for s in range(15):
        edge = np.flatnonzero(np.diff(np.r_[0, (k[s] > 0).astype(int), 0])); runs = [(a, b) for a, b in zip(edge[::2], edge[1::2]) if b - a >= 11]
        if not runs: continue
        a, b = min(runs, key=lambda q: abs((q[0] + q[1]) / 2 - c) if one else abs(q[0] - c)); slow = k[s, a:b] == 2
        end = a + int(np.flatnonzero(slow)[0]) if slow.sum() >= 6 else b; cut = []; i = a + 8
        while i < end - 7:
            if some[s, i] > .45 and some[s, i] == some[s, max(a, i - 6):i + 7].max(): cut.append(i); i += 8
            else: i += 1
        if len(cut) + 1 != n: continue
        p = np.median(m[s * 8:s * 8 + 8], 0); up = p - np.maximum(np.roll(p, 3), np.roll(p, -3)); tone = np.median(g[s * 8:s * 8 + 8], 0)
        peak = lambda i, w: up[max(0, i - w):i + w + 1].max(initial=-9)
        mean = lambda u, v: np.median(tone[max(0, u):v], 0) if v > 2 and u < 158 and v > max(0, u) else np.zeros(3, np.float32)
        left = np.abs(mean(a - 14, a - 4) - mean(a + 4, min(end, a + 15))).max(); own = mean(b - 10, b - 3)
        out.append((peak(a, 4), [peak(i, 3) for i in cut], left, max(np.abs(mean(b + 3, b + 9) - own).max(), np.abs(mean(b + 9, b + 17) - own).max())))
    if len(out) < 6: return False
    best = lambda v, i: float(np.sort(v)[::-1][i]); inner = np.array([q[1] for q in out], np.float32).reshape(len(out), n - 1)
    if not (one and n > 1) and best([q[0] for q in out], 4) < 9: return False
    # 雙向單線：中線另一邊也要是路面，不然那條線只是路邊線
    if n == 1 and not one and np.median([q[2] for q in out]) > 30: return False
    # 右邊還有一整條一樣的路面卻沒說是什麼
    if n > 1 and 'l' not in lanes and np.median([q[3] for q in out]) < 10: return False
    for i in range(n - 1):
        v = inner[:, i]; part = float((v > max(6, .4 * best(v, 2))).mean())
        if best(v, 3) < 6 or (part > .72 if div[i] == 'd' else part < .7): return False
    return True


class Reader:
    def __init__(self, path=HERE / 'lanes_read.onnx', batch=32, threads=0):
        import onnxruntime as o
        s = o.SessionOptions(); s.intra_op_num_threads = threads; self.run = o.InferenceSession(str(path), s, providers=['CPUExecutionProvider']); self.batch = batch

    def raw(self, x, geo):
        for i in range(0, len(x), self.batch):
            a, b, z = self.run.run(None, {'x': ready(x[i:i + self.batch], geo[i:i + self.batch])}); yield from zip(soft(a, 1), soft(b, 1), soft(z[:, :3], 1), soft(z[:, 3:], 1))

    def __call__(self, x, geo):
        """每張 → (車道字串, 分隔線, 把握) 或 None"""
        out = []
        for p, r, g in zip(x, self.raw(x, geo), geo):
            t = settle(*r, g); out.append(t if t and proof(p, r[2], r[3], g, t[0], t[1]) else None)
        return out


def settle(count, slow, road, line, geo):
    n = int(count.argmax()) + 1; l = bool(slow[1] > .5); seen = draw(np.moveaxis(road, 0, 2), np.moveaxis(line, 0, 2), geo[0], geo[1] > .5)
    if n > 4 or len(seen) < 6: return None
    same = [s for s in seen if s[0] == n]; part = len(same) / len(seen); wide = np.median([s[3] for s in same]) * .2 / n if same else 0
    if part < .5 or not 2.3 < wide < 5 or np.mean([s[1] == l for s in seen]) < .6: return None
    div = ''.join('d' if np.sum([s[2][i][0] for s in same]) >= np.sum([s[2][i][1] for s in same]) else 's' for i in range(n - 1)) + ('s' if l else '')
    return '.' * n + 'l' * l, div, float(min(count.max(), max(slow)) * min(1, part + .2)), part, len(seen)
