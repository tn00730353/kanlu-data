#!/usr/bin/env python3
"""檢視與更新 extra.bin。

python3 tools.py list [關鍵字]           列出公告（行號、內容）
python3 tools.py upcoming                 列出還沒啟用的
python3 tools.py apply changes.tsv        套用變更並更新 addons.json

changes.tsv 每列一筆，Tab 分隔：
  +  緯度 經度 速限(不明填0) 地址（取締項目） 方向(可空) 種類 來源 [啟用日 yyyy-MM-dd 或 ?]
  -  緯度 經度 地址        （三者都要與現有資料完全相同）
moved.tsv 是每日彙整裡位置標錯的點（地址、原緯度、原經度、正確緯度、正確經度），寫進 extra.bin 尾端，以「=」開頭；舊版 App 會略過。
種類：1 固定測速、2 闖紅燈、7 闖紅燈及測速、4 科技執法、8 區間測速、16 移動式測速常見地點
"""
import gzip, hashlib, json, math, re, sys, time
from pathlib import Path

V = Path(__file__).parent / "v1"
KINDS = ("1", "2", "4", "7", "8", "16")
FILES = ("extra.bin", "mobile.bin", "marks.bin")
# App 3.6.3 以前要求 files 剛好是上面三個，後來才加的另外放在 more
MORE = ("limits.bin",)
# 1.0.8 以後的版本才讀；舊版看到「files」「more」多出不認得的檔案會整份不更新，所以另外放
PLUS = ("signs.bin",)


def load():
    return [l.split("\t") for l in gzip.decompress((V / "extra.bin").read_bytes()).decode().split("\n") if l and l[0] != "="]


def moves():
    path = Path(__file__).parent / "moved.tsv"
    rows = [l.split("\t") for l in path.read_text().splitlines()] if path.exists() else []
    for r in rows:
        assert len(r) == 5 and all(21.8 <= float(a) <= 26.5 and 118.1 <= float(o) <= 122.2 for a, o in (r[1:3], r[3:5])), r
    return [["=", *r] for r in rows]


def save(rows):
    for r in rows:
        assert len(r) in (8, 9), r
    with open(V / "extra.bin", "wb") as raw, gzip.GzipFile("", "wb", 9, raw, mtime=0) as g:
        g.write("\n".join("\t".join(r) for r in rows + moves()).encode())
    manifest()


def meters(a, b):
    k = math.cos(math.radians(float(a[0])))
    return math.hypot((float(a[0]) - float(b[0])) * 111320, (float(a[1]) - float(b[1])) * 111320 * k)


def check(r):
    la, lo = float(r[0]), float(r[1])
    assert 21.8 <= la <= 26.5 and 118.1 <= lo <= 122.2, ("座標不在台灣", r)
    assert r[2].isdigit() and int(r[2]) <= 110, ("速限", r)
    assert r[3].strip() and r[6] in KINDS and r[7], ("欄位", r)
    assert len(r) == 8 or re.fullmatch(r"\?|20\d\d-\d\d-\d\d", r[8]), ("啟用日", r)


def apply(path):
    rows = load()
    before = len(rows)
    for line in Path(path).read_text().split("\n"):
        if not line.strip():
            continue
        f = line.split("\t")
        if f[0] == "-":
            hit = [r for r in rows if [r[0], r[1], r[3]] == f[1:4]]
            assert len(hit) == 1, ("找不到或不只一筆", line)
            rows.remove(hit[0])
        elif f[0] == "+":
            la, lo, limit, address, heading, kind, source = f[1:8]
            r = [la, lo, limit, address, heading, "0", kind, source] + [x for x in f[8:9] if x]
            check(r)
            for o in rows:
                if o[6] == kind and meters(o, r) < 60:
                    print("附近已有同類：", o[3], "←", address)
            rows.append(r)
        else:
            raise SystemExit("看不懂：" + line)
    assert len(rows) > before * 0.95, "一次刪太多，先人工確認"
    save(rows)
    print(before, "→", len(rows))


def manifest():
    old = json.loads((V / "addons.json").read_text())["generatedAt"]
    sums, more, plus = ({f: hashlib.sha256((V / f).read_bytes()).hexdigest() for f in names} for names in (FILES, MORE, PLUS))
    (V / "addons.json").write_text(json.dumps({"generatedAt": max(int(time.time() * 1000), old + 1), "files": sums, "more": more, "plus": plus}, indent=1))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "list":
        for i, r in enumerate(load()):
            if len(sys.argv) < 3 or sys.argv[2] in "\t".join(r):
                print(i, *r, sep="\t")
    elif cmd == "upcoming":
        for r in load():
            if len(r) > 8:
                print(r[8], r[3], r[0], r[1], sep="\t")
    elif cmd == "apply":
        apply(sys.argv[2])
    else:
        print(__doc__)
