"""整段路的判讀模型：看一段拉直的路面照片，讀出本向有幾條車道、有沒有慢車道、車道之間是虛線還是實線。

用在 aerial.py 量不出來的地方（彎路、線被車或樹影擋住一部分）。模型有兩個答案：整張看的車道數，和逐格畫出的路面與標線；
兩個答案相同、把握夠高才算讀到。權重在 lanes_read.onnx；需要 numpy、onnxruntime。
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


class Reader:
    def __init__(self, path=HERE / 'lanes_read.onnx', batch=32, threads=0):
        import onnxruntime as o
        s = o.SessionOptions(); s.intra_op_num_threads = threads; self.run = o.InferenceSession(str(path), s, providers=['CPUExecutionProvider']); self.batch = batch

    def raw(self, x, geo):
        for i in range(0, len(x), self.batch):
            a, b, z = self.run.run(None, {'x': ready(x[i:i + self.batch], geo[i:i + self.batch])}); yield from zip(soft(a, 1), soft(b, 1), soft(z[:, :3], 1), soft(z[:, 3:], 1))

    def __call__(self, x, geo):
        """每張 → (車道字串, 分隔線, 把握) 或 None"""
        return [settle(*r, g) for r, g in zip(self.raw(x, geo), geo)]


def settle(count, slow, road, line, geo):
    n = int(count.argmax()) + 1; l = bool(slow[1] > .5); seen = draw(np.moveaxis(road, 0, 2), np.moveaxis(line, 0, 2), geo[0], geo[1] > .5)
    if n > 4 or len(seen) < 6: return None
    same = [s for s in seen if s[0] == n]; part = len(same) / len(seen); wide = np.median([s[3] for s in same]) * .2 / n if same else 0
    if part < .5 or not 2.3 < wide < 5 or np.mean([s[1] == l for s in seen]) < .6: return None
    div = ''.join('d' if np.sum([s[2][i][0] for s in same]) >= np.sum([s[2][i][1] for s in same]) else 's' for i in range(n - 1)) + ('s' if l else '')
    return '.' * n + 'l' * l, div, float(min(count.max(), max(slow)) * min(1, part + .2)), part, len(seen)
