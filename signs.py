"""道路安全提醒：標誌、紅綠燈、國道里程與休息站 → v1/signs.bin

python3 signs.py prepare 下載資料夾        政府資料整理成 signs/*.tsv（高公局標誌、里程、交流道、服務區、動物）
python3 signs.py lights roads.bin…           signs/poles_*.tsv.gz（政府公布的號誌桿或號誌路口座標）對到路網的路口，存成 signs/lights_*.tsv；道路圖資換新後重做
python3 signs.py build [spots.tsv.gz turns.tsv.gz roads.bin…]  加上 roads 分支的開放街圖點，產生 v1/signs.bin 並更新 addons.json

signs.bin 是 gzip 的 TSV：
S 編號 緯 經 方向 路線 模式 說明   標誌；方向空白為不分方向；路線只有國道才填，* 表示座標就是路網上的一點；模式 c 只有汽車、m 只有機車
T 緯 經                          紅綠燈，路網上的一點，座標乘 100000
K 路線 里程 緯 經                國道每 500 公尺一點
X 路線 里程 名稱                 交流道
R 路線 里程 方向 名稱 緯 經 小型車位 充電車位 哺集乳室 櫃位      服務區；方向 + 為往里程增加的方向、- 為減少、* 為兩向都能進
編號照「道路交通標誌標線號誌設置規則」：w 警告、r 遵行、p 禁止、l 限制、g 指示、a 輔助
"""
import collections, csv, gzip, hashlib, io, json, math, pathlib, re, sys, time

HERE = pathlib.Path(__file__).parent; V = HERE / 'v1'; OUT = HERE / 'signs'
DOWN = {'南下': 1, '東行': 1, '北上': -1, '西行': -1}
KINDS = {'警': 'w', '遵': 'r', '禁': 'p', '限': 'l', '指': 'g', '輔': 'a'}


def read(path):
    raw = pathlib.Path(path).read_bytes()
    for code in ('utf-8-sig', 'cp950'):
        try: return list(csv.reader(io.StringIO(raw.decode(code))))
        except UnicodeDecodeError: pass
    return list(csv.reader(io.StringIO(raw.decode('cp950', 'replace'))))


def meters(a, b, c, d):
    k = math.cos(math.radians(a)); return math.hypot((c - a) * 111320, (d - b) * 111320 * k)


def azimuth(a, b, c, d): return round(math.degrees(math.atan2((d - b) * math.cos(math.radians(a)), c - a))) % 360


def write(name, rows):
    OUT.mkdir(exist_ok=True); (OUT / name).write_text(''.join('\t'.join(map(str, r)) + '\n' for r in rows)); print(name, len(rows))


def load(name): return [l.split('\t') for l in (OUT / name).read_text().splitlines()]


def road(name): return name.replace('國道1號高架路段', '國道1號高架').replace('國道3甲', '國道3甲號').strip()


def posts(rows):
    """里程牌 → 每條國道各里程的位置。兩個方向的牌子取平均，跳動的去掉"""
    at = collections.defaultdict(list)
    for r in rows:
        m = re.match(r'^(\d+)[Kk]\+(\d{3})$', r[8].strip())
        if r[7] == '指45' and m and any(d in r[9] for d in DOWN): at[road(r[0]), int(m[1]) * 1000 + int(m[2])].append((float(r[5]), float(r[4])))
    line = collections.defaultdict(list)
    for (name, m), pts in sorted(at.items()):
        lat, lon = sorted(p[0] for p in pts)[len(pts) // 2], sorted(p[1] for p in pts)[len(pts) // 2]
        near = [p for p in pts if meters(lat, lon, *p) < 120]
        if near: line[name].append((m, sum(p[0] for p in near) / len(near), sum(p[1] for p in near) / len(near)))
    clean = {}
    for name, pts in line.items():
        keep = []
        for i, p in enumerate(pts):
            # 和前後幾塊牌子的距離都不可能超過里程差
            side = [q for q in pts[max(0, i - 4):i + 5] if q is not p]
            if side and sum(meters(p[1], p[2], q[1], q[2]) <= abs(p[0] - q[0]) * 1.15 + 120 for q in side) >= len(side) * .6: keep.append(p)
        clean[name] = keep
    return clean


class Line:
    def __init__(self, pts): self.pts = pts
    def locate(self, lat, lon):
        """最近的里程（公尺）、離多遠、往里程增加方向的方位角"""
        best = (1e9, 0, 0)
        for (m1, a1, o1), (m2, a2, o2) in zip(self.pts, self.pts[1:]):
            if m2 - m1 > 3000: continue
            k = math.cos(math.radians(a1)); x, y = (o2 - o1) * k, a2 - a1; n = x * x + y * y
            t = max(0, min(1, (((lon - o1) * k) * x + (lat - a1) * y) / n)) if n else 0
            d = meters(lat, lon, a1 + y * t, o1 + (o2 - o1) * t)
            if d < best[0]: best = (d, m1 + (m2 - m1) * t, azimuth(a1, o1, a2, o2))
        return best
    def heading(self, m):
        """前後各 150 公尺的走向，不受單塊牌子誤差影響"""
        a = [p for p in self.pts if m - 400 <= p[0] <= m]; b = [p for p in self.pts if m <= p[0] <= m + 400]
        return azimuth(*a[0][1:], *b[-1][1:]) if a and b and a[0] is not b[-1] else None


# 只收開小客車、騎機車用得到、而且牌子本身就是提醒的
FREEWAY = {'警1', '警2', '警3', '警4', '警5', '警6', '警8', '警9', '警20', '警21', '警22', '警23', '警30', '警31', '警32', '警33', '警37', '警41', '警46', '警47', '警48', '警49', '警50', '遵30-1'}


def freeway(rows, lines):
    out = []
    for r in rows:
        way = next((v for d, v in DOWN.items() if d in r[9]), 0); name = road(r[0])
        if not way or name not in lines or r[7] not in FREEWAY | {'輔2'}: continue
        lat, lon = float(r[5]), float(r[4]); d, m, _ = lines[name].locate(lat, lon); head = lines[name].heading(m)
        if d > 60 or head is None: continue
        out.append([name, way, r[7], m, lat, lon, head if way > 0 else (head + 180) % 360])
    # 左右兩側各立一塊、連續好幾塊的，留沿行車方向最先看到的那一塊
    out.sort(key=lambda s: (s[0], s[1], s[2], s[3] * s[1])); keep, last = [], None
    for s in out:
        if last and s[:3] == last[:3] and abs(s[3] - last[3]) < (600 if s[2] == '輔2' else 350): last = s; continue
        keep.append(s); last = s
    return [[KINDS[c[0]] + c[1:].split('-')[0], f'{a:.5f}', f'{o:.5f}', h, n, ''] for n, _, c, _, a, o, h in keep]


ANIMALS = re.compile('狗|犬|貓|獼猴|猴|山羌|山豬|野豬|石虎|白鼻心|鼬獾|食蟹獴|穿山甲|水鹿|羊|牛')


def animals(rows, lines, months=36):
    """高公局道路致死紀錄：近三年同一公里、同方向撿到較多哺乳動物的路段"""
    day = lambda t: (lambda p: p[0] * 12 + p[1])([int(x) for x in t.split('/')[:2]])
    rows = [r for r in rows[1:] if len(r) > 6 and re.match(r'^\d{4}/\d', r[4]) and re.match(r'^[\d.]+$', r[3])]
    new = max(day(r[4]) for r in rows); n = collections.Counter()
    for r in rows:
        name = f'國道{r[1].strip()}號'
        if name in lines and r[2].strip() in 'NSEW' and ANIMALS.search(r[6]) and new - day(r[4]) < months: n[name, 1 if r[2].strip() in 'SE' else -1, int(float(r[3]))] += 1
    full = sorted(n.values()); cut = max(10, full[int(len(full) * .95)]); print('動物：', len(full), '個公里段，門檻', cut, '件')
    out = []
    for (name, way, km), c in sorted(n.items()):
        # 連續幾公里只提醒一次：前一公里也達標的不另外放
        if c < cut or n[name, way, km - way] >= cut: continue
        m = km * 1000 if way > 0 else km * 1000 + 999; line = lines[name]; p = min(line.pts, key=lambda p: abs(p[0] - m)); head = line.heading(p[0])
        if abs(p[0] - m) < 500 and head is not None: out.append(['w37', f'{p[1]:.5f}', f'{p[2]:.5f}', head if way > 0 else (head + 180) % 360, name, '常有動物闖入'])
    return out


SHOPS = [('7-ELEVEN', '統一超商|7-?ELEVEN|7-11'), ('全家', '全家'), ('萊爾富', '萊爾富'), ('新東陽', '新東陽超'), ('星巴克', '星巴克'), ('麥當勞', '麥當勞'), ('肯德基', '肯德基'), ('漢堡王', '漢堡王'), ('摩斯', '摩斯漢堡|^摩斯$'), ('三商巧福', '三商巧福'), ('路易莎', '路易[莎沙]')]


def rests(folder, lines):
    key = lambda t: re.sub(r'服務區|休息站|[()（）\s]', '', t.replace('南站', '南下').replace('北站', '北上'))
    cars, ev, baby, shop = {}, collections.Counter(), {}, collections.defaultdict(list)
    for r in read(folder / 's46801_0.dat')[1:]: cars.setdefault(key(r[0]), []).append(int(re.sub(r'\D', '', r[1]) or 0))
    for r in read(folder / 's151729_0.dat')[1:]: ev[key(r[1])] += int(r[3])
    for r in read(folder / 's88631_0.dat')[1:]:
        if r[0]: baby[key(r[0])] = int(r[1] or 0)
    for r in read(folder / 's88638_0.dat')[1:]:
        for s in re.split('[、，]', ''.join(r[2:])): shop[key(r[0])].append(s.strip())
    out = []
    for r in read(folder / 's8161_0.dat')[1:]:
        name = f'國道{r[0][-1]}號'; k = r[1] + (r[3] if r[3] in ('北上', '南下') else ''); lat, lon = float(r[5]), float(r[6])
        text = r[2].replace('ｋ', 'k').lower(); m = re.search(r'(\d+)k(?:\+(\d+))?', text); at = int(m[1]) * 1000 + int(m[2] or 0)
        d, seen, _ = lines[name].locate(lat, lon)
        if abs(seen - at) > 1500: print('里程對不上', k, at, round(seen), round(d))
        has = [label for label, pat in SHOPS if any(re.search(pat, s, re.I) for s in shop[k])]
        # 同一服務區兩個停車區寫成兩列的，數字不同時取大的，不相加
        out.append([name, f'{at / 1000:g}', {'南下': '+', '北上': '-'}.get(r[3], '*'), r[1] + '服務區', lat, lon, max(cars.get(k, [0])), ev[k], baby.get(k, 0), '、'.join(has)])
    return out


def prepare(folder):
    folder = pathlib.Path(folder); rows = read(folder / 'freeway.csv')[1:]; lines = {n: Line(p) for n, p in posts(rows).items()}
    for n, l in lines.items(): print(' ', n, len(l.pts), '塊里程牌', l.pts[0][0] / 1000, '～', l.pts[-1][0] / 1000, '最大空隙', max(b[0] - a[0] for a, b in zip(l.pts, l.pts[1:])))
    keep = []
    for n, l in sorted(lines.items()):
        last = None
        for i, p in enumerate(l.pts):
            if last is None or p[0] - last >= 490 or i == len(l.pts) - 1: keep.append([n, f'{p[0] / 1000:g}', f'{p[1]:.5f}', f'{p[2]:.5f}']); last = p[0]
    write('km.tsv', keep)
    cross = []
    for i, n in ((0, '國道8號'), (1, '國道1號'), (2, '國道2號'), (3, '國道3號'), (4, '國道3甲號'), (5, '國道4號'), (6, '國道6號'), (7, '國道5號'), (8, '國道10號'), (10, '國道1號高架')):
        for r in read(folder / f's166496_{i}.dat')[1:]:
            if len(r) > 1 and '交流道' in r[0] + '交流道' and not r[0].endswith('端'): cross.append([n, re.sub(r'\D', '', r[1]), r[0] if '道' in r[0] else r[0] + '交流道'])
    write('interchange.tsv', cross)
    write('freeway.tsv', freeway(rows, lines)); write('animals.tsv', animals(read(folder / 's31291_0.dat'), lines)); write('rest.tsv', rests(folder, lines))


def network(path, box):
    """路網上的點 → 經過的路（路名、類型、哪一條線、點有沒有前後）"""
    import roads
    s, w, n, e = box; at = collections.defaultdict(list); seen = set()
    for k, rows in roads.read(pathlib.Path(path).read_bytes()):
        la, lo = k // 100000 / 100, k % 100000 / 100
        if not (s - .01 <= la <= n and w - .01 <= lo <= e): continue
        for r in rows:
            if r.startswith('Z\t') or r in seen: continue
            seen.add(r); p = r.split('\t'); nums = list(map(int, next(x for x in reversed(p) if ' ' in x and re.fullmatch(r'-?\d+( -?\d+)+', x)).split()))
            a = o = 0; points = []
            for i in range(0, len(nums), 2): a += nums[i]; o += nums[i + 1]; points.append((a, o))
            for i, q in enumerate(points): at[q].append((p[0] or p[1], p[2], len(seen), (i > 0) + (i + 1 < len(points))))
    return at


def grid(points, size=50):
    g = collections.defaultdict(list)
    for p in points: g[p[0] // size, p[1] // size].append(p)
    return lambda a, o: (q for u in (-1, 0, 1) for v in (-1, 0, 1) for q in g.get((a // size + u, o // size + v), ()))


def apart(p, q): return meters(p[0] / 1e5, p[1] / 1e5, q[0] / 1e5, q[1] / 1e5)


def lights(*roadsbin):
    for f in sorted(OUT.glob('poles_*.tsv.gz')):
        rows = [l.split('\t') for l in gzip.decompress(f.read_bytes()).decode().splitlines()]
        points = [(round(float(r[0]) * 1e5), round(float(r[1]) * 1e5), *r[2:]) for r in rows]; lat = [p[0] / 1e5 for p in points]; lon = [p[1] / 1e5 for p in points]
        found = set()
        # App 內建的與線上的道路圖資可能差一版，兩份的點都放
        for path in roadsbin:
            at = network(path, (min(lat), min(lon), max(lat), max(lon)))
            # 兩條以上的路相接、不在國道上的點
            join = {q: r for q, r in at.items() if len({x[2] for x in r}) > 1 and sum(x[3] for x in r) >= 3 and not all(x[1][0] == 'M' or 't' in x[1] for x in r)}
            big = {q: len({x[0] for x in r if x[0] and not re.search('[巷弄]$', x[0])}) for q, r in join.items()}
            found |= named(points, join, big, at) if len(points[0]) > 2 else poles(points, join, big)
        (OUT / f.name.replace('poles_', 'lights_').removesuffix('.gz')).write_text(''.join(f'{a}\t{o}\n' for a, o in sorted(found)))
        print(f.name, len(points), '→', len(found))


def poles(points, join, big):
    """附近有兩支以上號誌桿的路口；大路交會的點旁邊，接巷弄的點不另外算"""
    near = grid(points); hit = [q for q in join if sum(apart(q, p) <= 28 for p in near(*q)) >= 2]
    main = grid([q for q in hit if big[q] >= 2])
    return {q for q in hit if big[q] >= 2 or big[q] and not any(apart(q, p) < 50 for p in main(*q))}


def plain(t): return re.sub(r'大道|路|[(（].*?[)）]|\s', '', t.replace('臺', '台'))


def named(points, join, big, at):
    """有寫路口名稱的：名稱裡的兩條路都要對得上；對不上的（學校門口、巷口的行人號誌等）放在第一條路上最近的一點，再不行只用緊鄰的大路口"""
    near, every = grid(join), grid(at); found = set()
    for p in points:
        around = [q for q in near(p[0], p[1]) if apart(p, q) <= 35]; parts = [plain(t) for t in p[2].split()]
        def on(q, t): return any(r[0] and (plain(r[0]) in t or t in plain(r[0])) for r in at[q])
        fit = {q for q in around if sum(on(q, t) or t[-1:] in '巷弄' for t in parts) >= min(2, len(parts))}
        if not fit and parts and len(parts[0]) > 1:
            own = [(apart(p, q) + (0 if q in join else 12), q) for q in every(p[0], p[1]) if any(r[0] and parts[0].startswith(plain(r[0])) for r in at[q])]
            if own and min(own)[0] <= 40: fit = {min(own)[1]}
        found |= fit or {q for q in around if apart(p, q) <= 25 and big[q] >= 2}
    return found

def lines(path):
    """道路圖資的每一條線：座標（乘 100000）與類型，跨格重複的只算一次"""
    import roads
    seen = set()
    for _, rows in roads.read(pathlib.Path(path).read_bytes()):
        for r in rows:
            if r in seen or r.startswith('Z\t'): continue
            seen.add(r); p = r.split('\t'); nums = list(map(int, next(x for x in reversed(p) if ' ' in x and re.fullmatch(r'-?\d+( -?\d+)+', x)).split()))
            a = o = 0; points = []
            for i in range(0, len(nums), 2): a += nums[i]; o += nums[i + 1]; points.append((a, o))
            yield points, p[2]


def tags(text): return dict(x.split('=', 1) for x in text.split(';') if '=' in x)


def whole(t):
    """鐵路平交道；輕軌與已停駛的不算"""
    return t.get('railway') == 'level_crossing' and t.get('rail') in ('rail', 'narrow_gauge', 'preserved')


HAZARD = {'falling_rocks': 'w46', 'rock_slide': 'w46', 'landslide': 'w46', 'animal_crossing': 'w37', 'wild_animals': 'w37', 'slippery': 'w33', 'side_winds': 'w48', 'pedestrians': 'w34', 'children': 'w35', 'school_zone': 'w35', 'cyclists': 'w39', 'cliff': 'w50'}
BANS = {'no_left_turn': 'p18', 'no_right_turn': 'p17', 'no_u_turn': 'p22', 'no_entry': 'p1'}
NAMES = {'p18': '禁止左轉', 'p17': '禁止右轉', 'p22': '禁止迴車', 'p1': '禁止進入'}


def hours(text):
    """07:00 到 09:00、17:00 到 19:00 → 7–9、17–19 時"""
    t = tags(text); raw = t.get('restriction:conditional', '') or '-'.join(t[k] for k in ('hour_on', 'hour_off') if k in t)
    spans = [f'{int(a)}–{int(b)}' for a, am, b, bm in re.findall(r'(\d{1,2})(:\d\d)?\s*-\s*(\d{1,2})(:\d\d)?', raw)]
    return '、'.join(spans) + ' 時' if spans else ''


def street(spotfile, turnfile, roadsbin):
    """開放街圖的點 → 紅綠燈（路網上的點）與標誌。位置要和道路圖資的點完全相同，App 才對得到"""
    point = lambda t: tuple(round(float(x) * 1e5) for x in t)
    rows = [l.split('\t') for l in gzip.decompress(pathlib.Path(spotfile).read_bytes()).decode().splitlines()]
    want = collections.defaultdict(list); long = []
    for text, ref, name, at in rows:
        xy = at.split(); t = tags(text); (want[point(xy)] if len(xy) == 2 else long).append(t if len(xy) == 2 else (t, [point(xy[i:i + 2]) for i in range(0, len(xy), 2)]))
    lights, signs, stops = set(), set(), {}
    for path in roadsbin:
        on = set()
        for pts, kind in lines(path):
            for i, q in enumerate(pts):
                if q not in want: continue
                on.add(q)
                # 停讓標誌只管開往路口的那一邊；沒寫方向時，路口是離得近的那一端
                for t in want[q]:
                    if t.get('highway') not in ('stop', 'give_way') or len(pts) < 2: continue
                    ahead, behind = (sum(apart(a, b) for a, b in zip(p, p[1:])) for p in (pts[i:], pts[:i + 1]))
                    way = {'forward': 1, 'backward': -1}.get(t.get('direction', ''), 1 if 'o' in kind or ahead <= behind else -1)
                    if (ahead if way > 0 else behind) > 60: continue
                    a, b = (pts[i], pts[i + 1]) if i + 1 < len(pts) else (pts[i - 1], pts[i]); head = azimuth(*a, *b) if a != b else 0
                    stops[q, t['highway']] = head if way > 0 else (head + 180) % 360
        for q in on:
            for t in want[q]:
                if t.get('highway') == 'traffic_signals' or t.get('crossing') == 'traffic_signals': lights.add(q)
                if whole(t): signs.add(('w25', *q, '', '', ''))
                if t.get('traffic_calming') in ('bump', 'hump', 'table', 'cushion', 'yes'): signs.add(('w31', *q, '', '', ''))
                if t.get('hazard') in HAZARD: signs.add((HAZARD[t['hazard']], *q, '', '', ''))
    signs |= {('r1' if k == 'stop' else 'r2', *q, h, '', '') for (q, k), h in stops.items()}
    # 有長度的路段：兩端各放一面，只給正要進去的方向看
    for t, pts in long:
        height = re.fullmatch(r'(\d(?:\.\d+)?)\s*m?', t.get('maxheight', '')); marks = []
        if height and 1.5 <= float(height[1]) <= 3.5: marks.append(('l3', 'c', f'{float(height[1]):g} 公尺'))
        if t.get('hazard') in HAZARD: marks.append((HAZARD[t['hazard']], '', ''))
        for code, mode, text in marks:
            for p in (pts, pts[::-1]): signs.add((code, *p[0], azimuth(*p[0], *p[1]), mode, text))
    for l in gzip.decompress(pathlib.Path(turnfile).read_bytes()).decode().splitlines():
        text, a, o, head, _ = l.split('\t'); t = tags(text); code = BANS.get(t.get('restriction') or t.get('restriction:motorcycle'))
        if not code: continue
        # 標籤值裡本身有分號（except=bus;moped），整段一起看
        free = set(re.split('[;=]', text.partition('except=')[2])); bikes = free & {'motorcycle', 'moped', 'mofa'}; cars = 'motorcar' in free
        if bikes and cars: continue
        when = hours(text); mode = 'm' if cars or 'restriction' not in t else 'c' if bikes else ''
        signs.add((code, *point((a, o)), int(head), mode, f'{NAMES[code]} {when}' if when else ''))
    return lights, signs


def build(spots=None, turns=None, *roadsbin):
    rows = [['S', c, a, o, h, n, '', t] for name in ('freeway.tsv', 'animals.tsv') for c, a, o, h, n, t in load(name)]
    if spots:
        found, signs = street(spots, turns, roadsbin)
        write('lights_osm.tsv', sorted(found)); write('signs_osm.tsv', sorted(signs, key=str))
    rows += [['S', c, f'{int(a) / 1e5:.5f}', f'{int(o) / 1e5:.5f}', h, '*', m, t] for c, a, o, h, m, t in load('signs_osm.tsv')]
    lights = {tuple(r) for f in sorted(OUT.glob('lights_*.tsv')) for r in load(f.name)}
    rows += [['T', a, o] for a, o in sorted(lights, key=lambda p: (int(p[0]), int(p[1])))]
    rows += [['K', *r] for r in load('km.tsv')] + [['X', *r] for r in load('interchange.tsv')] + [['R', *r] for r in load('rest.tsv')]
    raw = io.BytesIO()
    with gzip.GzipFile('', 'wb', 9, raw, mtime=0) as g: g.write('\n'.join('\t'.join(map(str, r)) for r in rows).encode())
    (V / 'signs.bin').write_bytes(raw.getvalue()); print(collections.Counter(r[0] for r in rows), len(raw.getvalue()), 'bytes')
    import tools; tools.manifest()


if __name__ == '__main__': {'prepare': prepare, 'lights': lights, 'build': build}[sys.argv[1]](*sys.argv[2:])
