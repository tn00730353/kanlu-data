#!/usr/bin/env python3
"""推算路段速限，產生 v1/limits.bin。資料每年更新一次即可。

python3 limits.py roads.bin 111.zip 112.zip 113.zip 114.zip

roads.bin：roads 分支的道路圖資（© OpenStreetMap 貢獻者，ODbL）
zip：內政部警政署「傷亡道路交通事故資料」各年度檔（政府資料開放授權條款第 1 版），只用速限、地點、車道、標線欄位

每列：S 路名 緯度 經度 汽車速限 慢車道速限（0 為不知道）；V 為圖資與警方紀錄一致的「雙向各一車道」。
只是參考值：同一條路 400 公尺內登記的速限大致一致才寫，互相矛盾的留 0。App 以公告與圖資寫明的為優先。
"""
import collections as C, csv, gzip, io, math, pickle, re, sys, time, zipfile
from multiprocessing import Pool
from pathlib import Path
import roads

V = Path(__file__).parent / 'v1'
DIGITS = '零一二三四五六七八九'
RANGE = 400
SLOW = '慢車道'
# 臺北市市區道路速限表（data.gov.tw 121671）只列出不是 50 的路
TAIPEI = {**{f'仰德大道{x}段': 40 for x in '一二三四'}, **{n: 40 for n in '仰德大道 格致路 陽明路一段 湖山路一段 竹子湖路 行義路 泉源路 新民路 稻香路 公館路 指南路二段 萬壽路 萬美街一段 萬美街二段 萬美街 萬樂街 萬寧街 萬利街 臥龍街 和平東路四段 碧山路 舊莊街二段'.split()},
          **{f'承德路{x}段': 60 for x in '五六七'}, **{f'市民大道{x}段': 40 for x in '一二三四五六'}, '市民大道七段': 50, '市民大道八段': 50}
# 表上只列出其中一部分的路，不套用
TAIPEI_PART = ('大業路', '大度路', '堤頂大道', '水源', '環河', '環東大道', '新生高架', '洲美', '信義快速', '基隆路', '建國高架', '南深路')


def norm(s):
    s = s.replace('臺', '台').translate(str.maketrans('０１２３４５６７８９', '0123456789')).replace(' ', '')
    return re.sub(r'(\d+)(?=段)', lambda m: DIGITS[int(m[1])] if int(m[1]) < 10 else m[1], s)


def refs(ref):
    return [f'台{r}線' if re.fullmatch(r'\d+[甲乙丙丁]?', r) and len(re.sub(r'\D', '', r)) <= 2 else r + '線' if re.fullmatch(r'\d{3}[甲乙丙丁]?', r) else r
            for r in norm(ref).replace('台', '').replace('線', '').split(';') if r]


def points(text):
    n, x, y, out = list(map(int, text.split(' '))), 0, 0, []
    for i in range(0, len(n), 2):
        y += n[i]; x += n[i + 1]; out.append((y / 1e5, x / 1e5))
    return out


def meters(a, o, x, y): return math.hypot((a - x) * 111320, (o - y) * 111320 * math.cos(math.radians(a)))


def accidents(job):
    path, name = job
    r = csv.reader(io.TextIOWrapper(zipfile.ZipFile(path).open(name), 'utf-8-sig')); next(r); out = []
    for f in r:
        if len(f) < 51 or f[33].strip() != '1': continue
        try: limit, lon, lat = int(float(f[10])), float(f[49]), float(f[50])
        except ValueError: continue
        # 座標、速限、地點、是否路段中、位置、快慢分隔、車種、年、分向、車道線
        out.append((lat, lon, limit, f[6], f[11] == '單路部分', f[14], f[26] != '未繪設快慢車道分隔線', f[34], int(f[0]), f[23], f[25]))
    return out


def assign(job):
    """以地址的路名和 40 公尺內的同名道路配對"""
    lines, acc = job; near = []; out = []
    for l in lines:
        if l[:2] == 'Z\t': continue
        f = l.split('\t'); name, ref = norm(f[0]), refs(f[1])
        if (name or ref) and f[2][0] != 'M' and 'k' not in f[2]: near.append((name, ref, f[2], points(f[16])))
    for t in acc:
        lat, lon = t[:2]; k = 111320 * math.cos(math.radians(lat)); first = norm(t[3].split(' / ')[0]); best = None
        for name, ref, kind, p in near:
            hit = 0
            if name and name in first:
                if re.match(r'\d+巷|[一二三四五六七八九十]段|[東西南北]路|高架', first[first.index(name) + len(name):]): continue
                hit = len(name)
            elif any(r in first for r in ref): hit = 2
            if not hit or ('v' in kind) != ('高架' in first) or 't' in kind and '隧道' not in first: continue
            d = 99
            for (a1, o1), (a2, o2) in zip(p, p[1:]):
                ax, ay, bx, by = (o1 - lon) * k, (a1 - lat) * 111320, (o2 - lon) * k, (a2 - lat) * 111320
                if min(ax, bx) > 40 or max(ax, bx) < -40 or min(ay, by) > 40 or max(ay, by) < -40: continue
                dx, dy = bx - ax, by - ay; q = dx * dx + dy * dy; u = 0 if q == 0 else max(0, min(1, -(ax * dx + ay * dy) / q))
                d = min(d, math.hypot(ax + u * dx, ay + u * dy))
            if d <= 40 and (best is None or (-hit, d) < best[0]): best = ((-hit, d), name or ref[0])
        if best: out.append((best[1], *t))
    return out


def around(grid, name, lat, lon, reach):
    n = int(reach / 500) + 1
    for i in range(int(lat * 200) - n, int(lat * 200) + n + 1):
        for j in range(int(lon * 200) - n, int(lon * 200) + n + 1):
            for r in grid.get((name, i, j), ()):
                d = meters(lat, lon, r[1], r[2])
                if d <= reach: yield d, r


def decide(name, lat, lon, kind):
    """@return 汽車速限、慢車道速限、慢車道分隔"""
    rows = list(around(G, name, lat, lon, RANGE)); mid = [r for _, r in rows if r[5]]
    split = sum(r[7] for r in mid) / len(mid) if len(mid) >= 4 else None
    car, moto, slow = C.Counter(), C.Counter(), C.Counter()
    for d, r in rows:
        w = (1 if r[5] else .35) * max(.3, 1 - .2 * (NEWEST - r[9])) * (1 - .5 * d / RANGE)
        if r[6] == SLOW: slow[r[3]] += w
        elif r[6] in ('機車優先道', '機車專用道', '路肩、路緣', '人行道', '自行車專用道'): continue
        elif r[6] == '快車道': car[r[3]] += w * 1.5
        elif r[8] not in ('機車', '慢車', '人', '行人', ''): car[r[3]] += w
        else: moto[r[3]] += w
    # 有慢車道的路，機車與 40 多半是慢車道的登記，不拿來算快車道
    lanes = split is not None and split >= .4 or slow[40] >= 1.5 and slow[40] >= .5 * sum(slow.values())
    fast = car if lanes else car + moto
    total = sum(fast.values()); top = share = up = down = 0
    if total:
        top, w = fast.most_common(1)[0]
        up = sum(x for k, x in fast.items() if k > top) / total
        down = sum(x for k, x in fast.items() if (40 if lanes else 30) <= k < top and not (lanes and k == 40)) / total
        share = w / (total - (fast[40] if lanes and top > 40 else 0))
    signed = {r[3] for _, r in around(T, name, lat, lon, RANGE)}
    limit = 0
    if (int(lat * 200), int(lon * 200)) in TP and not name.startswith(TAIPEI_PART) and (name in TAIPEI or kind[0] in 'TPSR' and '巷' not in name and not signed):
        limit = TAIPEI.get(name, 50)
    elif len(signed) == 1:
        s = next(iter(signed))
        if total < 1.5 or top == s and share >= .55: limit = s
    elif not signed and total >= 1.5:
        # 警方常照填 50，所以 50 要附近幾乎沒有別的數字才算
        if top == 50: limit = 50 if up <= .06 and down <= .15 else 0
        elif share >= .7: limit = top
    t = sum(slow.values()); own = 0
    if split is not None and (split >= .5 and t >= 1 or split >= .2 and t >= 2):
        v, w = slow.most_common(1)[0]
        if w / t >= .65 and (v == 40 or 40 < v < limit): own = v
    return limit, 0 if own == limit else own


def work(jobs): return [(label, a, o, *decide(name, a, o, kind)) for label, name, kind, a, o in jobs]


def single_lane(name, lat, lon):
    r = [x for _, x in around(G, name, lat, lon, 250) if x[5]]
    return len(r) >= 4 and sum(x[11] == '未繪設車道線' for x in r) / len(r) >= .75 and sum(x[10] not in ('無', '中央分向島') for x in r) / len(r) >= .6


def main(source, *archives):
    global G, T, TP, NEWEST
    cells = dict(roads.read(open(source, 'rb').read()))
    with Pool() as p: acc = [t for part in p.imap_unordered(accidents, [(a, n) for a in archives for n in zipfile.ZipFile(a).namelist() if '交通事故資料' in n]) for t in part]
    NEWEST = max(t[8] for t in acc); by = C.defaultdict(list); tp = C.defaultdict(lambda: [0, 0])
    for t in acc:
        if t[2] in (20, 25, 30, 40, 50, 60, 70, 80, 90): by[roads.key(t[0], t[1])].append(t)
        if 24.9 < t[0] < 25.25 and 121.4 < t[1] < 121.7: tp[int(t[0] * 200), int(t[1] * 200)][t[3].startswith('臺北市')] += 1
    TP = {k for k, (a, b) in tp.items() if b > 3 * a and b >= 2}
    with Pool() as p: rows = [t for part in p.imap_unordered(assign, sorted(((cells[k], v) for k, v in by.items() if k in cells), key=lambda j: -len(j[1])), 4) for t in part]
    G, T = C.defaultdict(list), C.defaultdict(list)
    for r in rows: G[r[0], int(r[1] * 200), int(r[2] * 200)].append(r)
    print(len(acc), '筆，對上', len(rows))
    ways, posted = {}, []
    for lines in cells.values():
        for l in lines:
            f = l.split('\t')
            if f[0] == 'Z' or f[2][0] == 'M' or any(c in f[2] for c in 'kvt') or l in ways: continue
            name = norm(f[0]) or (refs(f[1]) or [''])[0]
            if name: ways[l] = (name, f, points(f[16]))
    for name, f, p in ways.values():
        if len(f) > 17 and '/' not in f[17]: posted.append((name, *p[len(p) // 2], int(f[17])))
    # 測速點公告的速限；地址要以路名開頭
    names = C.defaultdict(set)
    for r in rows: names[int(r[1] * 100), int(r[2] * 100)].add(r[0])
    for f in (gzip.decompress((V / 'extra.bin').read_bytes()).decode()).split('\n'):
        x = f.split('\t')
        if len(x) < 8 or x[2] == '0' or x[6] not in ('1', '7') or SLOW in x[3].split('(')[-1] and '速限' not in x[3]: continue
        lat, lon = float(x[0]), float(x[1]); at = re.sub(r'^..[縣市](.{1,3}?[區鄉鎮市])?', '', norm(x[3]))
        hit = [n for i in (-1, 0, 1) for j in (-1, 0, 1) for n in names[int(lat * 100) + i, int(lon * 100) + j] if at.startswith(n) and not re.match('[一二三四五六七八九十]段', at[len(n):])]
        if hit: posted.append((max(hit, key=len), lat, lon, int(x[2])))
    for r in posted: T[r[0], int(r[1] * 200), int(r[2] * 200)].append(r)
    jobs = []
    for name, f, p in ways.values():
        run = [0]
        for (a1, o1), (a2, o2) in zip(p, p[1:]): run.append(run[-1] + meters(a1, o1, a2, o2))
        n = max(1, round(run[-1] / 250))
        for i in range(n):
            d = (i + .5) * run[-1] / n; j = next((x for x in range(1, len(run)) if run[x] >= d), len(run) - 1); u = (d - run[j - 1]) / max(.01, run[j] - run[j - 1])
            jobs.append((f[0] or f[1], name, f[2], p[j - 1][0] + u * (p[j][0] - p[j - 1][0]), p[j - 1][1] + u * (p[j][1] - p[j - 1][1])))
    with Pool() as p: found = [x for part in p.imap(work, [jobs[i:i + 400] for i in range(0, len(jobs), 400)]) for x in part]
    same = C.defaultdict(list)
    for r in found: same[r[0]].append(r)

    def fill(r):
        """慢車道速限在同一條路上斷斷續續時補齊：500 公尺內六成以上是 40 就算 40"""
        if r[4] or r[3] == 40 or not any(x[4] == 40 for x in same[r[0]]): return r[4]
        g = [x[4] for x in same[r[0]] if meters(r[1], r[2], x[1], x[2]) < 500]
        return 40 if g.count(40) >= max(2, .6 * len(g)) else 0

    pack, seen, count = roads.Pack(), C.defaultdict(list), 0; tiles = C.defaultdict(set)

    def put(line, lat, lon, margin):
        for a in (-margin, 0, margin):
            for o in (-margin, 0, margin):
                k = roads.key(lat + a, lon + o)
                if roads.inside(k): tiles[k].add(line)
    for r in sorted(found):
        label, lat, lon, limit, slow = *r[:4], fill(r)
        if limit % 10 or limit == 20: limit = 0
        if slow % 10: slow = 0
        if not limit and not slow: continue
        k = (label, limit, slow), int(lat * 500), int(lon * 500)
        if any(meters(lat, lon, *q) < 80 for q in seen[k]): continue
        seen[k].append((lat, lon)); count += 1
        put(f'S\t{label}\t{lat:.5f}\t{lon:.5f}\t{limit}\t{slow}', lat, lon, .002)
    checked = C.defaultdict(list)
    for _, lines in roads.read((V / 'marks.bin').read_bytes()):
        for f in (l.split('\t') for l in lines if l[:2] == 'V\t'): checked[f[5]].append((float(f[1]), float(f[2])))
    single = 0
    for name, f, p in ways.values():
        if 'o' in f[2] or f[4] != '2' or f[2][0] in 'MT' or int(f[5]) + int(f[6]) or any(f[7:11]) or f[12] or f[13] or not single_lane(name, *p[len(p) // 2]): continue
        label = f[0] or f[1]
        if any(meters(a, o, *q) < 200 for a, o in p for q in checked.get(label, ())): continue
        single += 1; at = run = 0
        for (a1, o1), (a2, o2) in zip(p, p[1:]):
            size = meters(a1, o1, a2, o2); h = math.degrees(math.atan2((o2 - o1) * math.cos(math.radians(a1)), a2 - a1)) % 360
            while size > 0 and at <= run + size:
                u = (at - run) / size; a, o = a1 + u * (a2 - a1), o1 + u * (o2 - o1); at += 90
                for g in (h, (h + 180) % 360): put(f'V\t{a:.5f}\t{o:.5f}\t{g:.0f}\t1\t{label}', a, o, .0006)
            run += size
    assert count > 50_000, count
    pack.cells, pack.roads = {k: sorted(v) for k, v in tiles.items()}, count
    data = pack.data(int(time.time() * 1000)); (V / 'limits.bin').write_bytes(data)
    print('速限', count, '單向一車道', single, len(data), 'bytes')


if __name__ == '__main__': main(*sys.argv[1:])
