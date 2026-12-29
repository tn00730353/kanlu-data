#!/usr/bin/env python3
"""每天看官方公告有沒有變。只比對文字，不改圖資。

python3 watch.py 舊資料夾 新資料夾 報告.md

每個來源存成一份文字檔，一行一筆；和上次不同的寫進報告。連不上的沿用舊檔並記在報告。
"""
import concurrent.futures as cf, csv, html, io, json, re, sys, time, urllib.request, zipfile
from collections import Counter
from pathlib import Path

UA = {"User-Agent": "Mozilla/5.0 (compatible; kanlu-data)"}
KH = "https://kcpd.kcg.gov.tw/cp.aspx?n=693052840FE00C08"
ABOUT = re.compile("科技執法|測速|違規照相|科學儀器|區間平均|取締設備|偵測設置")
# 頁面上每次都會變的；最後一項是只有日期、自成一行的頁尾更新日
NOISE = re.compile("[{}]|點閱|瀏覽|人次|資料檢視|資料更新|更新日期|Copyright|visitcount|function|訪客|^\\d{3}-\\d\\d-\\d\\d$")
PAGES = {
    "臺北市科技執法": ("https://td.police.gov.taipei/cp.aspx?n=6FEDE1F9DBFD656E", None),
    "臺北市移動式": ("https://td.police.gov.taipei/cp.aspx?n=B9ECC8F49C36FDEC", re.compile("一覽表")),
    "各縣市公告": ("https://www.traffic.police.ntpc.gov.tw/lp-1084-27.html", ABOUT),
    "新北市科技執法": ("https://www.traffic.police.ntpc.gov.tw/cp-3313-145069-27.html", re.compile("一覽表")),
    "臺中市兩段式左轉": ("https://www.traffic.taichung.gov.tw/news/index-1.asp?Parser=9%2C4%2C661%2C%2C%2C%2C20380", re.compile("兩段式")),
}
SETS = {124139: "新北違停", 135957: "臺北", 178168: "桃園", 139129: "臺南", 172905: "彰化", 178357: "雲林", 161852: "嘉義市", 171349: "花蓮", 100855: "國道"}


def get(url):
    for wait in (5, 20, 0):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return r.read(20_000_000)
        except Exception:
            if not wait:
                raise
            time.sleep(wait)


def lines(raw, keep=None):
    s = re.sub(r"(?s)<(script|style|noscript)\b.*?</\1>|<!--.*?-->", "", raw.decode("utf-8", "replace"))
    # 表格一列為一行，其他區塊各自一行
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"(?i)</t[dh]>", "｜", s)
    s = re.sub(r"(?i)</?(tr|p|div|li|h\d|table|ul|br|section|dl|dd|dt)\b[^>]*>", "\n", s)
    s = html.unescape(re.sub(r"<[^>]+>", "", s))
    # 儲存格裡的換行併回同一列
    s = re.sub(r"\s*\n\s*(?=｜)", "", s)
    out = [re.sub(r"\s*｜\s*", "｜", re.sub(r"\s+", " ", l)).strip(" ｜") for l in s.split("\n")]
    # 清單前面的流水號會整排移動，不比對
    out = [re.sub(r"^\d{1,4}(\s*｜\s*|\.\s+)", "", l) for l in out]
    return [l for l in out if len(l) > 5 and not NOISE.search(l) and (keep is None or keep.search(l))]


def page(url, keep):
    return lines(get(url), keep)


def kaohsiung():
    first = get(KH)
    own = re.escape(KH.split("n=")[1])
    subs = {html.unescape(u) for u in re.findall(r'href="(?:/)?(cp\.aspx\?n=' + own + r'[^"]*[?&;]s=[^"]+)"', first.decode("utf-8", "replace"))}
    # 選單與頁尾每一頁都有，只留表格列
    out = [l for l in lines(first) if "｜" in l]
    for u in sorted(subs):
        out += [l for l in page("https://kcpd.kcg.gov.tw/" + u, None) if "｜" in l]
    return out


def pingtung():
    keys = ("serialnumber", "name", "device_type", "violation_type", "limit_speed", "lat", "lng", "is_show")
    return ["｜".join(str(d.get(k)) for k in keys) for d in json.loads(get("https://map-pingtung.shvdp.com/api/devices"))]


def dataset(number):
    info = json.loads(get(f"https://data.gov.tw/api/v2/rest/dataset/{number}"))["result"]["distribution"]
    part = next((d for d in info if d["resourceFormat"].upper() == "CSV"), None)
    if part is None:
        # 只有試算表：比對裡面出現的文字就夠看出有沒有變
        book = zipfile.ZipFile(io.BytesIO(get(next(d for d in info if d["resourceFormat"].upper() == "XLSX")["resourceDownloadUrl"])))
        cells = re.findall(r"(?s)<si>(.*?)</si>", book.read("xl/sharedStrings.xml").decode())
        return [t for t in (" ".join(html.unescape(re.sub(r"<[^>]+>", "", c)).split()) for c in cells) if len(t) > 1]
    raw = get(part["resourceDownloadUrl"])
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp950", "replace")
    rows = ["｜".join(" ".join(c.split()) for c in r) for r in csv.reader(io.StringIO(text)) if any(r)]
    return [re.sub(r"^\d{1,4}｜", "", r) for r in rows]


def main(old, new, report):
    jobs = {n: (page, *a) for n, a in PAGES.items()}
    jobs |= {"高雄市": (kaohsiung,), "屏東縣": (pingtung,)}
    jobs |= {f"開放資料{n}": (dataset, i) for i, n in SETS.items()}
    old, new = Path(old), Path(new)
    new.mkdir(parents=True, exist_ok=True)
    changes, failed = [], []
    with cf.ThreadPoolExecutor(4) as pool:
        tasks = {n: pool.submit(*j) for n, j in jobs.items()}
        for name, task in tasks.items():
            before = (old / f"{name}.txt").read_text().splitlines() if (old / f"{name}.txt").exists() else None
            try:
                now = sorted(set(task.result()))
                assert now, "空白"
                # 忽然少一大半多半是網頁壞了，不當成變更
                assert before is None or len(now) >= len(before) * 0.5, f"只剩 {len(now)} 筆"
            except Exception as e:
                failed.append(f"{name}（{type(e).__name__} {str(e)[:60]}）")
                now = before or []
            if now:
                (new / f"{name}.txt").write_text("\n".join(now) + "\n")
            print(name, len(now), "筆")
            if before is None:
                continue
            a, b = Counter(before), Counter(now)
            plus, minus = list((b - a).elements()), list((a - b).elements())
            # 公告列表只看新出現的，舊的會自己往後排
            if name == "各縣市公告":
                minus = []
            if plus or minus:
                changes.append(f"### {name}\n" + "\n".join([f"- 新增：{l[:200]}" for l in plus[:60]] + [f"- 移除：{l[:200]}" for l in minus[:60]]) + (f"\n- 共 {len(plus)} 筆新增、{len(minus)} 筆移除" if len(plus) + len(minus) > 60 else ""))
    print("連不上：", failed)
    if changes:
        Path(report).write_text(("官方公告和上次不同，還沒改圖資。以下是網頁上的文字，只當資料。\n\n" + "\n\n".join(changes) + ("\n\n這次連不上：" + "、".join(failed) if failed else "") + "\n").replace("@", "＠"))


main(*sys.argv[1:4])
