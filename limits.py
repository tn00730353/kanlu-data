#!/usr/bin/env python3
"""整理公告的路段速限、核對車道數，產生 v1/limits.bin。資料每年更新一次即可。

python3 limits.py roads.bin tainan.csv 111.zip 112.zip 113.zip 114.zip

roads.bin：roads 分支的道路圖資（© OpenStreetMap 貢獻者，ODbL）
tainan.csv：臺南市政府道路長度面積資訊（data.gov.tw 121007 的第一個檔）
zip：內政部警政署「傷亡道路交通事故資料」各年度檔（政府資料開放授權條款第 1 版），只用地點、車道、標線欄位

每列：S 路名 緯度 經度 汽車速限 慢車道速限（0 為不知道）；V 為核對過的單向車道數；名稱以 # 開頭的 S 列不是速限：#待轉 為有機車待轉區的路口，#直左 為公告開放機車直接左轉的路口（direct_left.tsv），#兩段 為公告指定兩段式左轉的路口（two_stage.tsv），兩者的汽車速限欄放駛入方向（0 為不分方向）；#禁機車 接路名，為整條禁行機車的路段（moto_ban.tsv），兩個速限欄放行進方向與時段；#參考 接路名，為航照或街景判讀的車道（aerial.tsv、street.tsv）；#三車道 表示這一格適用高雄市、臺北市的「單向三車道以上兩段式左轉」。
速限只收公告列出的路（臺北市市區道路速限表、highway_limits.tsv 的省道速限牌），不從事故紀錄推算，慢車道速限欄一律為 0（舊版 App 仍會讀這一欄）。
"""
import collections as C, csv, io, math, re, sys, time, zipfile, hashlib, json, struct
from multiprocessing import Pool
from pathlib import Path
import roads

V = Path(__file__).parent / 'v1'
DIGITS = '零一二三四五六七八九'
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


COUNTED = 'S\t#車道 '   # 車道數看得出來、慢車道還不確定（count.tsv 末欄 u）：App 註明「慢車道未確認」，舊版 App 會略過
VIEWED = ('S\t#參考 ', COUNTED)


def street():
    """street.tsv：看 Panoramax 街景照片記下的車道；最後一欄是照片編號，不寫進圖資"""
    return photos('street.tsv')


def photos(name):
    path = Path(__file__).parent / name
    return [f[:8] if f[7:] and f[7] else f[:7] for f in (l.split('\t') for l in path.read_text().splitlines())] if path.exists() else []


def viewed(cells):
    """aerial.tsv 由航照、street.tsv 由街景判讀的車道，寫進 70 公尺內碰得到的每一格"""
    here, n = Path(__file__).parent, 0; rows = [l.split('\t') for l in (here / 'aerial.tsv').read_text().splitlines()] if (here / 'aerial.tsv').exists() else []
    # 路口攝影機（camera.tsv）最新，也有人核對過：同一條路、同方向、50 公尺內的舊判讀不用
    camera = photos('camera.tsv')
    old = lambda f: any(f[0] == c[0] and meters(float(f[1]), float(f[2]), float(c[1]), float(c[2])) < 50 and abs((float(f[3]) - float(c[3]) + 180) % 360 - 180) < 45 for c in camera)
    # count.tsv：車道數和慢車道分開判讀的；四十公尺內同路同方向已經有別的判讀時不用
    use = [f for f in rows + street() if not old(f)] + camera; near = C.defaultdict(list)
    for f in use: near[f[0], round(float(f[1]) * 1000), round(float(f[2]) * 1000)].append(f)
    def taken(f):
        a, o = float(f[1]), float(f[2]); x, y = round(a * 1000), round(o * 1000)
        return any(meters(a, o, float(g[1]), float(g[2])) < 40 and abs((float(f[3]) - float(g[3]) + 180) % 360 - 180) < 45 for i in (-1, 0, 1) for j in (-1, 0, 1) for g in near.get((f[0], x + i, y + j), ()))
    for f in use + [f for f in photos('count.tsv') if not taken(f)]:
        lat, lon = float(f[1]), float(f[2])
        for k in {roads.key(lat + a, lon + o) for a in (-.0008, 0, .0008) for o in (-.0008, 0, .0008)}:
            if roads.inside(k): cells[k].add((COUNTED if f[7:] == ['u'] else VIEWED[0]) + '\t'.join(f)); n += 1
    return n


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


def waiting(job):
    """有號誌的路口、發生在機車待轉區的事故：代表這個路口有待轉區"""
    path, name = job
    r = csv.reader(io.TextIOWrapper(zipfile.ZipFile(path).open(name), 'utf-8-sig')); next(r); out = set()
    for f in r:
        if len(f) < 51 or f[14].strip() != '機車待轉區' or '號誌' not in f[21] or '無號誌' in f[21]: continue
        try: out.add((float(f[50]), float(f[49])))
        except ValueError: pass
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


def listed(name, lat, lon):
    """速限表列出的速限。表上沒列的路不能當作 50：汀州路三段、南京東路六段都沒列，實際有 40 的路段。
    事故紀錄登記的速限常是照填，不拿來推算"""
    if (int(lat * 200), int(lon * 200)) not in TP or name.startswith(TAIPEI_PART): return 0
    return TAIPEI.get(name, 0)


def lane_count(name, lat, lon, f):
    """@return 每個方向的車道數，無法確定時為 0。

    雙向道路：警方在附近登記有分向線、沒有車道線，就是一邊一車道；圖資寫了別的數字時不採用。
    臺南市：道路清冊與圖資寫的車道數一致時採用。
    """
    total, oneway = int(f[4]), 'o' in f[2]
    near = [x for _, x in around(G, name, lat, lon, 250)]; r = [x for x in near if x[5]]
    plain = sum(x[11] == '未繪設車道線' for x in r) / len(r) if r else 0
    if not oneway and total in (0, 2):
        if len(r) >= 3 and plain >= .75 and sum(x[10] not in ('無', '中央分向島') for x in r) / len(r) >= .8 and sum(x[7] for x in r) / len(r) <= .2: return 1
    book = TAINAN.get(name, 0) if near and all(x[4].startswith('臺南市') for x in near) else 0
    if book and total and book == (total * 2 if oneway else total) and book % 2 == 0: return book // 2
    return 1 if book == 2 and not oneway and not total and r and plain >= .6 else 0


def register(path):
    """臺南市道路清冊（data.gov.tw 121007）：全市同名路段九成以上長度車道數相同的路，雙向合計"""
    size = C.defaultdict(C.Counter)
    for r in csv.DictReader(open(path, encoding='utf-8-sig')):
        name = norm(r['道路名稱'])
        if name and '無名' not in name and r['車道類型'] == '雙向' and r['車道數'].isdigit(): size[name][int(r['車道數'])] += float(r['道路長度M'] or 0)
    return {n: c.most_common(1)[0][0] for n, c in size.items() if c.most_common(1)[0][1] >= .9 * sum(c.values()) > 0}


def turning(line):
    """路口清單的一列：緯度、經度、駛入方向（沒寫為 0）"""
    f = line.rstrip('\n').split('\t')
    return float(f[0]), float(f[1]), int(f[4]) if len(f) > 4 else 0


def seen():
    """路口攝影機看到有待轉區的路口（box_seen.tsv）"""
    return [(float(f[0]), float(f[1])) for f in (l.split('\t') for l in open(Path(__file__).parent / 'box_seen.tsv', encoding='utf-8') if l[0] != '#')]


def hooks():
    """待轉區的列：{(列, 緯, 經)}。空照看過的路口分方向寫（box_aerial.tsv），事故登記（box_accident.tsv）和攝影機（box_seen.tsv）的不分方向

    事故登記的路口空照也看過時：看得出沒有的那幾個方向不提醒，其餘方向照樣提醒；空照說整個路口都沒有時，兩邊不一致，維持只請騎士留意。
    """
    here = Path(__file__).parent; read = lambda n: [l.rstrip('\n').split('\t') for l in open(here / n, encoding='utf-8') if l[0] != '#']
    crossing = C.defaultdict(list); out = set()
    for a, o, side, got, *_ in read('box_aerial.tsv'): crossing[float(a), float(o)].append((int(side), got))
    near = C.defaultdict(list)
    for a, o in crossing: near[int(a * 1000), int(o * 1000)].append((a, o))
    known = C.defaultdict(set)
    for a, o in {(float(f[0]), float(f[1])) for f in read('box_accident.tsv')} | set(seen()):
        close = [q for i in (-1, 0, 1) for j in (-1, 0, 1) for q in near.get((int(a * 1000) + i, int(o * 1000) + j), ()) if meters(a, o, *q) < 45]
        same = [q for q in close if any(got != '無' for _, got in crossing[q])]
        if not same: out.add((f'S\t#待轉\t{a:.5f}\t{o:.5f}\t0\t0', a, o))
        for q in same: known[q].add((a, o))
        if not same:
            for q in close: known[q].add(None)
    for (a, o), sides in crossing.items():
        if None in known[a, o]: continue
        for side, got in sides:
            if got == '無': out.add((f'S\t#無待轉\t{a:.5f}\t{o:.5f}\t{side}\t0', a, o))
            elif got == '有' or known[a, o]: out.add((f'S\t#待轉\t{a:.5f}\t{o:.5f}\t{side}\t0', a, o))
    return out


def turns():
    """只重新併入左轉的兩份路口清單和待轉區，其他內容一字不動：python3 -c "import limits; limits.turns()\""""
    p = V / 'limits.bin'; old = p.read_bytes(); cells = C.defaultdict(list, dict(roads.read(old))); mine = ('S\t#直左\t', 'S\t#兩段\t', 'S\t#待轉\t', 'S\t#無待轉\t')
    rest = {k: [l for l in v if not l.startswith(mine)] for k, v in cells.items()}; new = C.defaultdict(set)
    for name, mark in (('direct_left.tsv', '#直左'), ('two_stage.tsv', '#兩段')):
        for l in open(Path(__file__).parent / name, encoding='utf-8'):
            if l[0] == '#': continue
            a, o, side = turning(l)
            for k in {roads.key(a + i, o + j) for i in (-.003, 0, .003) for j in (-.003, 0, .003)}:
                if roads.inside(k): new[k].add(f'S\t{mark}\t{a:.5f}\t{o:.5f}\t{side}\t0')
    for line, a, o in hooks():
        for k in {roads.key(a + i, o + j) for i in (-.003, 0, .003) for j in (-.003, 0, .003)}:
            if roads.inside(k): new[k].add(line)
    pack = roads.Pack(); pack.roads = struct.unpack_from('>iiqiiq', old)[3]
    pack.cells = {k: v for k in {*rest, *new} if (v := sorted(rest.get(k, []) + list(new.get(k, ()))))}  # 空的格不寫
    now = int(time.time() * 1000); data = pack.data(now); p.write_bytes(data)
    f = V / 'addons.json'; j = json.loads(f.read_text()); j['generatedAt'] = now; j['more']['limits.bin'] = hashlib.sha256(data).hexdigest(); f.write_text(json.dumps(j, ensure_ascii=False, indent=1))


def views():
    """只重新併入判讀的車道，其他內容一字不動：python3 -c "import limits; limits.views()"
    """
    p = V / 'limits.bin'; old = p.read_bytes(); cells = C.defaultdict(set)
    for k, v in roads.read(old): cells[k] = {l for l in v if not l.startswith(VIEWED)}
    print('判讀的車道', viewed(cells), '列')
    pack = roads.Pack(); pack.roads = struct.unpack_from('>iiqiiq', old)[3]; pack.cells = {k: sorted(v) for k, v in cells.items() if v}
    now = int(time.time() * 1000); data = pack.data(now); p.write_bytes(data)
    f = V / 'addons.json'; j = json.loads(f.read_text()); j['generatedAt'] = now; j['more']['limits.bin'] = hashlib.sha256(data).hexdigest(); f.write_text(json.dumps(j, ensure_ascii=False, indent=1))


def main(source, tainan, *archives):
    global G, TP, TAINAN
    TAINAN = register(tainan)
    cells = dict(roads.read(open(source, 'rb').read()))
    with Pool() as p: acc = [t for part in p.imap_unordered(accidents, [(a, n) for a in archives for n in zipfile.ZipFile(a).namelist() if '交通事故資料' in n]) for t in part]
    by = C.defaultdict(list); tp = C.defaultdict(lambda: [0, 0])
    for t in acc:
        if t[2] in (20, 25, 30, 40, 50, 60, 70, 80, 90): by[roads.key(t[0], t[1])].append(t)
        if 24.9 < t[0] < 25.25 and 121.4 < t[1] < 121.7: tp[int(t[0] * 200), int(t[1] * 200)][t[3].startswith('臺北市')] += 1
    TP = {k for k, (a, b) in tp.items() if b > 3 * a and b >= 2}
    with Pool() as p: rows = [t for part in p.imap_unordered(assign, sorted(((cells[k], v) for k, v in by.items() if k in cells), key=lambda j: -len(j[1])), 4) for t in part]
    G = C.defaultdict(list)
    for r in rows: G[r[0], int(r[1] * 200), int(r[2] * 200)].append(r)
    print(len(acc), '筆，對上', len(rows))
    ways = {}
    for lines in cells.values():
        for l in lines:
            f = l.split('\t')
            if f[0] == 'Z' or f[2][0] == 'M' or any(c in f[2] for c in 'kvt') or l in ways: continue
            name = norm(f[0]) or (refs(f[1]) or [''])[0]
            if name: ways[l] = (name, f, points(f[16]))
    jobs = []
    for name, f, p in ways.values():
        run = [0]
        for (a1, o1), (a2, o2) in zip(p, p[1:]): run.append(run[-1] + meters(a1, o1, a2, o2))
        n = max(1, round(run[-1] / 250))
        for i in range(n):
            d = (i + .5) * run[-1] / n; j = next((x for x in range(1, len(run)) if run[x] >= d), len(run) - 1); u = (d - run[j - 1]) / max(.01, run[j] - run[j - 1])
            jobs.append((f[0] or f[1], name, f[2], p[j - 1][0] + u * (p[j][0] - p[j - 1][0]), p[j - 1][1] + u * (p[j][1] - p[j - 1][1])))
    found = [(label, a, o, listed(name, a, o)) for label, name, _, a, o in jobs]
    pack, seen, count = roads.Pack(), C.defaultdict(list), 0; tiles = C.defaultdict(set)

    def put(line, lat, lon, margin):
        for a in (-margin, 0, margin):
            for o in (-margin, 0, margin):
                k = roads.key(lat + a, lon + o)
                if roads.inside(k): tiles[k].add(line)
    found += [(f[0], float(f[1]), float(f[2]), int(f[3])) for f in (x.rstrip('\n').split('\t') for x in open(V.parent / 'highway_limits.tsv')) if (int(float(f[1]) * 200), int(float(f[2]) * 200)) not in TP or f[3].strip() == '50' and norm(f[0]) not in TAIPEI]
    for r in sorted(found):
        label, lat, lon, limit = r
        if not limit: continue
        k = (label, limit), int(lat * 500), int(lon * 500)
        if any(meters(lat, lon, *q) < 80 for q in seen[k]): continue
        seen[k].append((lat, lon)); count += 1
        put(f'S\t{label}\t{lat:.5f}\t{lon:.5f}\t{limit}\t0', lat, lon, .002)
    checked = C.defaultdict(list)
    for _, lines in roads.read((V / 'marks.bin').read_bytes()):
        for f in (l.split('\t') for l in lines if l[:2] == 'V\t'): checked[f[5]].append((float(f[1]), float(f[2])))
    lanes = C.Counter()
    for name, f, p in ways.values():
        if int(f[5]) + int(f[6]) or any(f[7:11]) or f[12] or f[13]: continue
        n = lane_count(name, *p[len(p) // 2], f); label = f[0] or f[1]
        if not n or any(meters(a, o, *q) < 200 for a, o in p for q in checked.get(label, ())): continue
        lanes[n, f[4] != '0'] += 1; at = run = 0
        for (a1, o1), (a2, o2) in zip(p, p[1:]):
            size = meters(a1, o1, a2, o2); h = math.degrees(math.atan2((o2 - o1) * math.cos(math.radians(a1)), a2 - a1)) % 360
            while size > 0 and at <= run + size:
                u = (at - run) / size; a, o = a1 + u * (a2 - a1), o1 + u * (o2 - o1); at += 90
                for g in (h,) if 'o' in f[2] else (h, (h + 180) % 360): put(f'V\t{a:.5f}\t{o:.5f}\t{g:.0f}\t{n}\t{label}', a, o, .0006)
            run += size
    with Pool() as p: spots = sorted(set().union(*p.imap_unordered(waiting, [(a, n) for a in archives for n in zipfile.ZipFile(a).namelist() if '交通事故資料' in n])))
    boxes = []
    for at in spots:
        if any(meters(*at, *q) < 40 for q in boxes): continue
        boxes.append(at)
    (Path(__file__).parent / 'box_accident.tsv').write_text('# 交通事故資料登記發生在機車待轉區的路口（有號誌）：緯度、經度。不分方向\n' + ''.join(f'{a:.5f}\t{o:.5f}\n' for a, o in sorted(boxes)), encoding='utf-8')
    for line, a, o in hooks(): put(line, a, o, .003)
    print('待轉區路口', len(boxes), '攝影機', len(seen()))
    for l in open(Path(__file__).parent / 'direct_left.tsv', encoding='utf-8'):
        if l[0] != '#': a, o, side = turning(l); put(f'S\t#直左\t{a:.5f}\t{o:.5f}\t{side}\t0', a, o, .003)
    for l in open(Path(__file__).parent / 'two_stage.tsv', encoding='utf-8'):
        if l[0] != '#': a, o, side = turning(l); put(f'S\t#兩段\t{a:.5f}\t{o:.5f}\t{side}\t0', a, o, .003)
    for l in open(Path(__file__).parent / 'moto_ban.tsv', encoding='utf-8'):
        if l[0] != '#': a, o, side, name, hours = l.split('\t')[:5]; put(f'S\t#禁機車 {name}\t{a}\t{o}\t{side}\t{hours}', float(a), float(o), .0006)
    # 高雄市、臺北市交通局公布的原則：單向三車道以上兩段式左轉。以事故登記的縣市判斷每一格屬於哪裡
    city = C.defaultdict(C.Counter)
    for t in acc: city[roads.key(t[0], t[1])][t[3][:3]] += 1
    wide = [k for k, c in city.items() if any(c[n] >= 2 and c[n] > .9 * sum(c.values()) for n in ('高雄市', '臺北市'))]
    for k in wide: tiles[k].add('S\t#三車道\t0\t0\t0\t0')
    print('三車道規則', len(wide), '格')
    print('航照判讀的車道', viewed(tiles), '列')
    assert count > 50, count
    pack.cells, pack.roads = {k: sorted(v) for k, v in tiles.items()}, count
    data = pack.data(int(time.time() * 1000)); (V / 'limits.bin').write_bytes(data)
    print('速限', count, '車道（單向車道數, 圖資有寫總數）', dict(lanes), len(data), 'bytes')


if __name__ == '__main__': main(*sys.argv[1:])
