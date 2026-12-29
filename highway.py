#!/usr/bin/env python3
"""把公路局「省道速限圖資」（data.gov.tw 105021，速限標誌牌面）對到道路圖資，產生 highway_limits.tsv，再由 limits.py 併入 limits.bin。

python3 highway.py roads.bin 省道速限圖資.csv expressway.csv

expressway.csv：公路局「快速公路速限」各路段速限表。roads.bin 旁邊要有 App 內建的 cameras.bin（警政署測速點），用來比對。

牌面的速限從牌子開始，到同方向下一面為止；「順向」是里程增加的方向。以下情形一律不寫：
兩個方向的牌子不一致、與圖資標示不一致、附近警局公告的測速點寫別的速限、牌子是 2018 年以前調查的、離牌子超過 3 公里、
只給特定車種或匝道、側車道、慢車道、工區的牌子，以及它們附近 1.5 公里內數字相同的牌子（備註可能漏寫）。快速公路的 80 可能只給大貨車，必須與快速公路速限表一致才寫。
"""
import bisect, collections as C, csv, io, math, re, sys
from pathlib import Path
import roads
from limits import meters, norm, points, refs

HERE = Path(__file__).parent
SKIP = re.compile(r'側車道|匝道|環道|迴轉|RAMP|大貨車|聯結車|其他車種|公車|慢車道|機車道|機慢車|工區|施工|臨時|地磅|叉路|岔路|分支|支線|平面|平交道|可變|市府設置|未使用|無設施|營區|醫院|休閒|學區|往台一|外環|\d:00')
FINE = re.compile(r'快慢車?(?:車道)?分隔島(?:、雙.*)?$|自行車')
SPECIAL = re.compile(r'大貨車|聯結車|其他車種|公車|慢車道|機車道|機慢車')
OLDEST, REACH, BACK, POLICE = 2018, 3, 1.5, 1


def km(s):
    a, b = s.split('K+'); return int(a) + int(b) / 1000


def heading(a, b): return math.degrees(math.atan2((b[1] - a[1]) * math.cos(math.radians(a[0])), b[0] - a[0])) % 360
def apart(a, b): return abs((a - b + 180) % 360 - 180)


def to_line(la, lo, a, b):
    """@return 到線段的距離（公尺）與垂足比例"""
    k = 111320 * math.cos(math.radians(la)); ax, ay, bx, by = (a[1] - lo) * k, (a[0] - la) * 111320, (b[1] - lo) * k, (b[0] - la) * 111320
    dx, dy = bx - ax, by - ay; q = dx * dx + dy * dy; u = max(0, min(1, -(ax * dx + ay * dy) / q)) if q else 0
    return math.hypot(ax + u * dx, ay + u * dy), u


def around(grid, name, la, lo):
    for i in (-1, 0, 1):
        for j in (-1, 0, 1): yield from grid.get((name, int(la * 200) + i, int(lo * 200) + j), ())


class Signs:
    def __init__(self, path):
        groups, posts, special = C.defaultdict(lambda: C.defaultdict(set)), C.defaultdict(set), C.defaultdict(list)
        table = list(csv.reader(io.StringIO(open(path, 'rb').read().decode('cp950'))))
        for r in table:
            if r[18].isdigit() and SPECIAL.search(r[21]) and not FINE.search(r[21]): special[r[0], int(r[18])].append(km(r[10]))
        for r in table:
            try: k, la, lo, v = km(r[10]), float(r[9]), float(r[8]), int(r[18])
            except ValueError: continue
            if not (21.8 < la < 25.4 and 120 < lo < 122.1): continue
            posts[r[0]].add((k, la, lo))
            if v not in (20, 25, 30, 40, 50, 60, 70, 80, 90, 100) or SKIP.search(r[21]) and not FINE.search(r[21]): continue
            # 公車、大貨車、慢車道的牌子有時漏了備註：附近有同數字的這類牌子就不採用
            if any(abs(k - x) < BACK for x in special[r[0], v]): continue
            for d in ('順向', '逆向') if r[22] == '雙向' else (r[22],): groups[r[0], d][round(k / .03)].add((v, int(r[5][:4]) if r[5][:4].isdigit() else 0))
        # 同一處寫著不同數字，當作不知道
        self.at = {k: sorted((n * .03, next(iter(s))[0] if len({v for v, _ in s}) == 1 else 0, max(y for _, y in s)) for n, s in g.items()) for k, g in groups.items()}
        self.posts, self.grid = posts, C.defaultdict(list)
        for ref, p in posts.items():
            p = sorted(p)
            for a, b in zip(p, p[1:]):
                m = meters(*a[1:], *b[1:])
                if not .02 < b[0] - a[0] < 3 or m > (b[0] - a[0]) * 1250 + 60: continue
                n = int(m / 300) + 1
                for i in range(n + 1): self.grid[ref, int((a[1] + (b[1] - a[1]) * i / n) * 200), int((a[2] + (b[2] - a[2]) * i / n) * 200)].append((a, b, m))

    def locate(self, ref, la, lo):
        """@return 偏離公尺、里程、里程增加的方位角"""
        best = None
        for a, b, m in around(self.grid, ref, la, lo):
            d, u = to_line(la, lo, a[1:], b[1:])
            if m > 40 and d < 30 + m * .15 and (best is None or d < best[0]): best = d, a[0] + u * (b[0] - a[0]), heading(a[1:], b[1:])
        return best

    def near(self, ref, way, k):
        """@return 這個方向經過的上一面與下一面：速限、距離（公里）、調查年"""
        t = self.at.get((ref, way), []); i = bisect.bisect_right([x[0] for x in t], k); i = (i - 1, i) if way == '順向' else (i, i - 1)
        return [(t[j][1], abs(t[j][0] - k), t[j][2]) if 0 <= j < len(t) else (0, 99, 0) for j in i]


def decide(ahead, back, tag, table):
    v, d, year = ahead[0]
    if table is not None: v = table if table and table in (v, back[0][0]) else 0   # 快速公路
    other = {x[0] for x in back if x[1] <= BACK}
    if not v or d > REACH or year < OLDEST or v not in other: return 0
    if tag.isdigit() and int(tag) != v: return 0
    return 0 if v <= 40 and any(x[0] >= 50 and x[1] < 1 for x in ahead + back) else v


def expressways(path):
    out = C.defaultdict(list)
    for r in csv.DictReader(open(path, encoding='utf-8-sig')):
        m = re.findall(r'(\d+)k\+(\d+)', r['路段']); out[re.match(r'台\d+甲?', r['公路名稱'])[0]].append((int(m[0][0]) + int(m[0][1]) / 1000, int(m[1][0]) + int(m[1][1]) / 1000, int(r['速限']) if r['速限'].isdigit() and '不屬' not in r['備註'] else 0))
    return out


def main(source, signs, table):
    signs, fast = Signs(signs), expressways(table); ways = {}
    for _, lines in roads.read(open(source, 'rb').read()):
        for l in lines:
            if l[:2] == 'Z\t' or l in ways: continue
            f = l.split('\t'); ways[l] = f
    kinds = C.defaultdict(list); samples = []
    for f in ways.values():
        label = f[0] or f[1]
        if f[2][0] == 'M' or 'k' in f[2] or not label: continue
        p = points(f[16])
        if f[0] or f[2][0] in 'PT':
            for q in p[::3] + p[-1:]: kinds[label, int(q[0] * 200), int(q[1] * 200)].append((f[2][0] == 'T', q))
        own = [r[:-1] for r in refs(f[1]) if r[:-1] in signs.posts]
        # 快速公路的牌子只給快速公路主線，不給旁邊同編號的側車道
        own = [r for r in own if (r in fast) == (f[2][0] == 'T')]
        if f[2][0] not in 'PT' or 'v' in f[2] or 't' in f[2] or not own: continue
        run = todo = 0
        for a, b in zip(p, p[1:]):
            m = meters(*a, *b)
            while m and todo <= run + m:
                u = (todo - run) / m; la, lo = a[0] + u * (b[0] - a[0]), a[1] + u * (b[1] - a[1]); todo += 100
                at = min(((*x, r) for r in own if (x := signs.locate(r, la, lo))), default=None)
                if not at: continue
                off, k, up, ref = at; turn = apart(heading(a, b), up)
                if 60 < turn < 120: continue
                way = ('順向', '逆向') if turn < 90 else ('逆向', '順向'); one = signs.near(ref, way[0], k); two = signs.near(ref, way[1], k)
                limit = next((v for x, y, v in fast[ref] if x <= k < y), 0) if ref in fast else None
                samples.append((label, la, lo, ref, k, decide(one, two, f[17] if len(f) > 17 else '', limit), f[2][0], heading(a, b)))
            run += m
    # 警局公告的測速點寫的速限不同，前後 1 公里不寫
    grid = C.defaultdict(list); wrong = C.defaultdict(list); score = C.Counter()
    for s in samples: grid['', int(s[1] * 200), int(s[2] * 200)].append(s)
    for part in (HERE / 'v1/extra.bin', Path(source).with_name('cameras.bin')):
        for c in cameras(part):
            near = [(meters(c[0], c[1], s[1], s[2]), s) for s in around(grid, '', c[0], c[1]) if norm(s[0]) in c[3] or re.search(s[3] + r'(?!\d|[甲乙丙])', c[3])]
            near = min((x for x in near if x[0] < 90 and x[1][5]), default=None)
            if not near or near[1][6] == 'T': continue
            score[part.name, near[1][5] == c[2]] += 1
            if near[1][5] != c[2]: wrong[near[1][3]].append(near[1][4])
    print('與公告測速點比對', dict(score))
    out, seen = [], C.defaultdict(list)
    for label, la, lo, ref, k, v, kind, _ in sorted(samples):
        if not v or any(abs(k - x) < POLICE for x in wrong[ref]): continue
        if any(t != (kind == 'T') and meters(la, lo, *q) < 250 for t, q in around(kinds, label, la, lo)): continue
        cell = (label, v), int(la * 200), int(lo * 200)
        if any(meters(la, lo, *q) < 150 for i in (-1, 0, 1) for j in (-1, 0, 1) for q in seen[cell[0], cell[1] + i, cell[2] + j]): continue
        seen[cell].append((la, lo)); out.append(f'{label}\t{la:.5f}\t{lo:.5f}\t{v}\n')
    (HERE / 'highway_limits.tsv').write_text(''.join(out))
    print(len(samples), '點，寫出', len(out), C.Counter(l.split('\t')[3].strip() for l in out).most_common(), '有速限的比例', round(sum(s[5] > 0 for s in samples) / len(samples), 2))


def cameras(part):
    import gzip
    for l in gzip.decompress(part.read_bytes()).decode().split('\n'):
        f = l.split('\t')
        if len(f) > 4 and f[2].isdigit() and f[2] != '0' and not re.search('慢車道|機車道', f[3]):
            try: yield float(f[0]), float(f[1]), int(f[2]), norm(f[3])
            except ValueError: pass


if __name__ == '__main__': main(*sys.argv[1:])
