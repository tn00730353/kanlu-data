"""把 OpenStreetMap 台灣檔整理成看路使用的道路圖資（每週由 .github/workflows/roads.yml 執行）。

python3 roads.py taiwan-latest.osm.pbf 輸出資料夾 [上一份 roads.json]
資料 © OpenStreetMap 貢獻者，ODbL。
"""
import gzip, hashlib, json, math, os, re, struct, sys, zlib

MAGIC, VERSION, MARGIN = 0x4B4C5244, 4, 0.0004
CLASSES = {'motorway': 'M', 'trunk': 'T', 'primary': 'P', 'secondary': 'S', 'tertiary': 'R', 'unclassified': 'L', 'residential': 'L', 'living_street': 'L'}
# 南、北、西、東：本島、澎湖、金門、馬祖、東引
AREAS = [(2185, 2535, 119.9, 122.1), (2310, 2385, 119.25, 119.8), (2436, 2454, 118.205, 118.5), (2594, 2627, 119.88, 120.08), (2634, 2640, 120.45, 120.55)]
INT = re.compile(r'[+-]?\d+\Z')
up = lambda v: math.floor(v + .5)


def lane_rules(moto, moped, bus, closed):
    def merge(side):
        split = lambda p: p[side].split('|') if p[side] else []
        m, s, b, c = split(moto), split(moped), [split(x) for x in bus], [split(x) for x in closed]
        sizes = {len(x) for x in [m, s] + b + c if x}
        if not sizes: return ''
        if len(sizes) > 1: return '?'
        at = lambda x, i: x[i] if i < len(x) else None
        out = []
        for i in range(sizes.pop()):
            if any(at(x, i) == 'designated' for x in b): out.append('bus')
            elif at(s, i) == 'designated' or at(m, i) == 'designated': out.append('designated')
            elif any(at(x, i) == 'no' for x in c): out.append('?')
            else: out.append(at(m, i) or '')
        return '|'.join(out) if any(out) else ''
    return merge(0), merge(1)


def moto_rule(kind, tags):
    plain = tags.get('motorcycle', '')
    if re.search(r'2[45]\d', tags.get('motorcycle:conditional', '')): return 's'
    if plain == 'no': return 'x'
    if plain in ('yes', 'designated', 'permissive'): return 'y'
    if kind == 'M': return 'x'
    return 's' if tags.get('motorroad') == 'yes' else ''


def curb(tags, side):
    values = [tags.get(k) for k in (f'parking:{side}:restriction', 'parking:both:restriction', f'parking:lane:{side}', 'parking:lane:both')]
    return 1 if 'no_stopping' in values else 2 if 'no_parking' in values else 0


def encode(tags, pts):
    """一條路一列；不需要的道路回傳 None。欄位順序要和 App 的 RoadPack.decode 一致。"""
    highway = tags.get('highway')
    if not highway: return None
    kind = CLASSES.get(highway.removesuffix('_link')) or ('L' if highway == 'service' and tags.get('name', '').strip() else None)
    if not kind or len(pts) < 2 or tags.get('area') == 'yes': return None
    tag = lambda k: tags.get(k, '').replace('\t', ' ').strip()
    name, ref = tag('name:zh') or tag('name'), tag('ref:zh') or tag('ref')
    backwards = tag('oneway') == '-1'
    oneway = backwards or tag('oneway') in ('yes', 'true', '1') or (kind == 'M' and tag('oneway') != 'no') or tag('junction') == 'roundabout'
    bridge = tag('bridge') not in ('', 'no')
    t = kind + ('k' if highway.endswith('_link') else '')
    if tag('tunnel') not in ('', 'no'): t += 't'
    elif bridge and (tag('bridge') == 'viaduct' or '高架' in name + tag('alt_name') + tag('bridge:name') + tag('bridge:name:zh')): t += 'v'
    elif bridge: t += 'b'
    elif '高架' in name: t += 'v'
    t += ('o' if oneway else '') + ('n' if tag('lane_markings') == 'no' else '') + moto_rule(kind, tags)
    if tag('bicycle') == 'no' or kind == 'M' or tag('motorroad') == 'yes': t += 'c'
    number = lambda k: int(tag(k)) if INT.match(tag(k)) else None
    count = lambda k: number(k) if number(k) in range(1, 13) else 0
    pair = lambda k: (tag(k + ':lanes') or tag(k + ':lanes:forward'), '') if oneway else (tag(k + ':lanes:forward'), tag(k + ':lanes:backward'))
    turns = pair('turn')
    moto = lane_rules(pair('motorcycle'), pair('moped'), [pair('bus'), pair('psv')], [pair('motor_vehicle'), pair('vehicle')])
    fixed = 'no' if tag('change') == 'no' else ''
    change = [v or fixed for v in pair('change')]
    if oneway: center = 'UNKNOWN'
    elif tag('divider') in ('double_solid_yellow', 'double_solid_line', 'solid_line') or tag('overtaking') == 'no': center = 'SOLID'
    elif tag('divider') == 'dashed_line' or tag('overtaking') in ('yes', 'both'): center = 'DASHED'
    else: center = 'UNKNOWN'
    curbs = [curb(tags, 'right'), curb(tags, 'left')]
    if backwards: curbs.reverse(); pts = pts[::-1]
    line, x, y = [], 0, 0
    for lat, lon in pts:
        la, lo = up(lat * 1e5), up(lon * 1e5)
        line += [str(la - y), str(lo - x)]
        y, x = la, lo
    # 速限只收單純的數字（公里/小時）；兩個方向不同時寫「前進/後退」。放在最後一欄，沒有時不寫
    speed = [int(v) if INT.match(v) and 10 <= int(v) <= 110 else 0 for v in (tag('maxspeed:' + d) or tag('maxspeed') for d in ('forward', 'backward'))]
    if backwards: speed.reverse()
    limit = [f'{speed[0]}/{speed[1]}' if speed[0] != speed[1] else speed[0]] if any(speed) else []
    if limit: LIMITED[0] += 1
    # 再後面一欄：有人行道的一側，r 右 l 左 b 兩側，以線的方向為準；前一欄沒有速限時補 0
    both = tag('sidewalk') in ('both', 'yes') or tag('sidewalk:both') in ('yes', 'separate')
    walk = [both or tag('sidewalk') == side or tag('sidewalk:' + side) in ('yes', 'separate') for side in ('right', 'left')]
    if backwards: walk.reverse()
    if any(walk) and kind != 'M': limit = (limit or [0]) + ['b' if all(walk) else 'r' if walk[0] else 'l']; WALKS[0] += 1
    return '\t'.join(map(str, [name, ref, t, number('layer') or 0, count('lanes'), count('lanes:forward'), count('lanes:backward'), *turns, *moto,
                               LINES.index(center), *change, *curbs, ' '.join(line), *limit]))


LIMITED, WALKS = [0], [0]
LINES = ['UNKNOWN', 'DASHED', 'SOLID', 'SOLID_LEFT', 'SOLID_RIGHT']


def is_zebra(tags):
    if tags.get('highway') != 'crossing': return False
    m = tags.get('crossing:markings', '')
    if m == 'no' or tags.get('crossing') in ('unmarked', 'no'): return False
    return 'zebra' in m or 'ladder' in m or tags.get('crossing') == 'zebra' or tags.get('crossing_ref') == 'zebra'


def tiles(pts):
    f = lambda v: math.floor(v * 100)
    return {a * 100000 + o for (a1, o1), (a2, o2) in zip(pts, pts[1:])
            for a in range(f(min(a1, a2) - MARGIN), f(max(a1, a2) + MARGIN) + 1) for o in range(f(min(o1, o2) - MARGIN), f(max(o1, o2) + MARGIN) + 1)}


def inside(key):
    row, lon = key // 100000, key % 100000 / 100
    return any(s <= row < n and w - .01 <= lon <= e for s, n, w, e in AREAS)


def key(lat, lon): return math.floor(lat * 100) * 100000 + math.floor(lon * 100)


class Pack:
    def __init__(self): self.cells, self.roads = {}, 0

    def way(self, tags, pts):
        line = encode(tags, pts)
        keys = [k for k in tiles(pts) if inside(k)] if line else []
        for k in keys: self.cells.setdefault(k, []).append(line)
        self.roads += bool(keys)

    def node(self, tags, lat, lon):
        if is_zebra(tags) and inside(key(lat, lon)): self.cells.setdefault(key(lat, lon), []).append(f'Z\t{lat!r}\t{lon!r}')

    def data(self, date):
        body, index, at = [], [], 32
        for k in sorted(self.cells):
            lines = [l for l in self.cells[k] if l]  # App 讀不了空行，空的格也不寫
            if not lines: continue
            z = zlib.compress('\n'.join(lines).encode(), 9)
            index.append(struct.pack('>iii', k, at, len(z))); body.append(z); at += len(z)
        return struct.pack('>iiqiiq', MAGIC, VERSION, date, self.roads, len(index), at) + b''.join(body) + b''.join(index)


def read(data):
    """格子編號 → 各列，供比對"""
    magic, version, _, _, n, at = struct.unpack_from('>iiqiiq', data)
    assert (magic, version) == (MAGIC, VERSION)
    for i in range(n):
        k, o, size = struct.unpack_from('>iii', data, at + i * 12)
        yield k, zlib.decompress(data[o:o + size]).decode().split('\n')


def beside(roads, walks):
    """另外畫成一條線的人行道，找出它貼在哪條路的哪一側，補上 sidewalk:left、sidewalk:right 標籤。

    每 10 公尺取一點，只算給 14 公尺內最近、方向平行的那條路；蓋到這一側一半以上長度才算有。
    """
    grid = {}; K = 111320
    def steps(pts, size):
        for (a1, o1), (a2, o2) in zip(pts, pts[1:]):
            c = math.cos(math.radians(a1)); n, e = (a2 - a1) * K, (o2 - o1) * K * c; d = math.hypot(n, e)
            if d < .5: continue
            k = max(1, round(d / size))
            for i in range(k): yield a1 + (a2 - a1) * (i + .5) / k, o1 + (o2 - o1) * (i + .5) / k, n / d, e / d, d / k
    for i, (tags, pts) in enumerate(roads):
        if CLASSES.get(tags['highway']) in (None, 'M') or tags.get('tunnel', 'no') != 'no' or tags.get('bridge') == 'viaduct': continue
        for a, o, n, e, d in steps(pts, 20): grid.setdefault((int(a * 4000), int(o * 4000)), []).append((i, a, o, n, e, d / 2 + 3))
    cover = {}
    for pts in walks:
        for a, o, n, e, d in steps(pts, 10):
            c = math.cos(math.radians(a)); best = (14, None, 0); y, x = int(a * 4000), int(o * 4000)
            for u in (-1, 0, 1):
                for v in (-1, 0, 1):
                    for i, a2, o2, n2, e2, half in grid.get((y + u, x + v), ()):
                        north, east = (a - a2) * K, (o - o2) * K * c; along, side = north * n2 + east * e2, east * n2 - north * e2
                        if abs(along) <= half and abs(side) < best[0] and abs(n * n2 + e * e2) > .94: best = (abs(side), i, 0 if side > 0 else 1)
            if best[1] is not None and best[0] > 1.5: cover.setdefault(best[1], [0, 0])[best[2]] += d
    found = 0
    for i, sides in cover.items():
        tags, pts = roads[i]; size = sum(d for *_, d in steps(pts, 20))
        for k, name in enumerate(('right', 'left')):
            if sides[k] >= size / 2 and size >= 10:
                tags.setdefault('sidewalk:' + name, 'separate'); found += 1
    print('人行道線', len(walks), '條，貼著道路的一側', found)


SPOT = ('highway', 'crossing', 'railway', 'traffic_calming', 'hazard', 'traffic_sign', 'direction', 'traffic_signals:direction', 'traffic_sign:direction', 'animal', 'maxheight', 'maxweight', 'rail')


def spot(tags, pts):
    """紅綠燈、停車再開、讓路、平交道、減速丘、限高，以及標了危險或標誌內容的點和路段：一列一個，前面是種類"""
    if not pts: return []
    kind = tags.get('highway', '')
    if kind in ('traffic_signals', 'stop', 'give_way', 'services', 'rest_area') or tags.get('crossing') == 'traffic_signals' or 'hazard' in tags or 'traffic_sign' in tags or tags.get('railway') == 'level_crossing' or len(pts) == 1 and 'traffic_calming' in tags or len(pts) > 1 and 'maxheight' in tags and kind.removesuffix('_link') in CLASSES:
        text = ';'.join(f'{k}={tags[k]}' for k in SPOT if k in tags).replace('\t', ' ').replace('\n', ' ')
        return ['\t'.join([text, tags.get('ref', ''), tags.get('name', ''), ' '.join(f'{a:.5f} {o:.5f}' for a, o in pts)]).replace('\n', ' ')]
    return []


def banned(source):
    """禁止轉向的規定：哪條路（way）在哪個路口（node）不能往哪轉"""
    import osmium
    rules = {}
    for r in osmium.FileProcessor(source, osmium.osm.RELATION):
        tags = {t.k: t.v for t in r.tags}; kind = tags.get('restriction', '') or tags.get('restriction:motorcycle', '')
        if not tags.get('type', '').startswith('restriction') or not kind.startswith('no_'): continue
        part = {}
        for m in r.members: part.setdefault((m.role, m.type), []).append(m.ref)
        if len(part.get(('from', 'w'), ())) != 1 or len(part.get(('via', 'n'), ())) != 1: continue
        text = ';'.join(f'{k}={tags[k]}' for k in ('restriction', 'restriction:motorcycle', 'restriction:conditional', 'except', 'day_on', 'hour_on', 'hour_off') if k in tags).replace('\t', ' ').replace('\n', ' ')
        rules.setdefault(part['from', 'w'][0], []).append((part['via', 'n'][0], text))
    return rules


def rails(source):
    """鐵路線上的點 → 哪一種鐵路（rail 臺鐵、tram 與 light_rail 輕軌…），平交道要分得出來"""
    import osmium
    kinds = {}
    for o in osmium.FileProcessor(source, osmium.osm.WAY).with_filter(osmium.filter.KeyFilter('railway')):
        kind = o.tags['railway']
        for n in o.nodes:
            if kinds.get(n.ref) != 'rail': kinds[n.ref] = kind
    return kinds


def approach(nodes, via):
    """沿這條路開到路口時的方向；路口在路的中間時分不出從哪邊來，回傳 None"""
    ids = [n[0] for n in nodes]
    if len(ids) < 2 or via not in (ids[0], ids[-1]): return None
    a, b = (nodes[1], nodes[0]) if via == ids[0] else (nodes[-2], nodes[-1])
    return b[1], b[2], round(math.degrees(math.atan2((b[2] - a[2]) * math.cos(math.radians(a[1])), b[1] - a[1]))) % 360


def main(source, out, last=None):
    import osmium
    rules = banned(source); tracks = rails(source); turns = []
    base = osmium.io.Reader(source).header().get('osmosis_replication_timestamp')
    import datetime
    # 有的下載站沒寫資料時間，用檔案裡最後一次修改的時間
    date = int((datetime.datetime.fromisoformat(base.replace('Z', '+00:00')) if base else max(o.timestamp for o in osmium.FileProcessor(source, osmium.osm.WAY))).timestamp() * 1000)
    pack, ways, walks, spots = Pack(), [], [], []
    # 只有道路與行人穿越道需要標籤；線形的節點由 with_locations 補上座標
    for o in osmium.FileProcessor(source).with_locations().with_filter(osmium.filter.KeyFilter('highway', 'hazard', 'traffic_sign', 'railway', 'traffic_calming')):
        tags = {t.k: t.v for t in o.tags}
        if o.is_node():
            pack.node(tags, o.location.lat, o.location.lon)
            if tags.get('railway') == 'level_crossing' and o.id in tracks: tags['rail'] = tracks[o.id]
            spots += spot(tags, [(o.location.lat, o.location.lon)])
        elif o.is_way():
            for via, text in rules.get(o.id, ()):
                at = approach([(n.ref, n.lat, n.lon) for n in o.nodes if n.location.valid()], via)
                if at: turns.append(f"{text}\t{at[0]:.5f}\t{at[1]:.5f}\t{at[2]}\t{tags.get('name', '')}")
            if 'hazard' in tags or 'traffic_sign' in tags or 'maxheight' in tags: spots += spot(tags, [(n.lat, n.lon) for n in o.nodes if n.location.valid()])
            if 'highway' not in tags: continue
            pts = [(n.lat, n.lon) for n in o.nodes if n.location.valid()]
            if tags['highway'] == 'footway' and tags.get('footway') == 'sidewalk': walks.append(pts)
            elif tags['highway'].removesuffix('_link') in CLASSES or tags['highway'] == 'service': ways.append((tags, pts))
    beside(ways, walks)
    for tags, pts in ways: pack.way(tags, pts)
    data = pack.data(date)
    sha = hashlib.sha256(data).hexdigest()
    for s, n, w, e in AREAS:
        assert any(s <= k // 100000 < n and w <= k % 100000 / 100 <= e for k in pack.cells), f'{s} 沒有資料'
    old = json.load(open(last)) if last and os.path.exists(last) else None
    # 數量異常減少時不發布，沿用上一份
    assert pack.roads > 250_000 and len(data) > 15_000_000, f'太少：{pack.roads} 條 {len(data)} bytes'
    if old: assert len(data) > old['size'] * .9 and date >= old['date'], '比上一份少或舊'
    name = f'roads-{sha[:12]}.bin'
    os.makedirs(out, exist_ok=True)
    open(f'{out}/{name}', 'wb').write(data)
    # 號誌與標誌點，給 signs.py 用；App 不直接讀
    with open(f'{out}/spots.tsv.gz', 'wb') as raw, gzip.GzipFile('', 'wb', 9, raw, mtime=0) as g: g.write('\n'.join(sorted(spots)).encode())
    with open(f'{out}/turns.tsv.gz', 'wb') as raw, gzip.GzipFile('', 'wb', 9, raw, mtime=0) as g: g.write('\n'.join(sorted(turns)).encode())
    print('號誌、標誌點', len(spots), '禁止轉向', len(turns))
    json.dump({'version': VERSION, 'date': date, 'file': name, 'sha256': sha, 'size': len(data), 'roads': pack.roads}, open(f'{out}/roads.json', 'w'), indent=1)
    print(pack.roads, '條', LIMITED[0], '條有速限', WALKS[0], '條有人行道', len(pack.cells), '格', len(data), 'bytes', base)


if __name__ == '__main__': main(*sys.argv[1:])
