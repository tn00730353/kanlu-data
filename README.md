# kanlu-data

看路 App 的公告圖資。App 每 12 小時查看 `v1/addons.json`，`generatedAt` 較新時下載雜湊值不同的檔案。

- `extra.bin`：各警察局公告的測速照相與科技執法，含啟用日；屏東縣另核對縣警局「測速照相及科技執法地圖」；部分地點參考「即時路況影像」網站（cctvs.doitwell.tw）；尾端以「=」開頭的列是位置更正（`moved.tsv`）
- `mobile.bin`：移動式測速路段（道路線形 © OpenStreetMap 貢獻者，ODbL）
- `marks.bin`：臺北市行穿線與禁停線、全台車道核對結果（交通部 TDX、臺北市車輛偵測器、© OpenStreetMap 貢獻者）
- `limits.bin`：市府速限表列出的路段速限（臺北市市區道路速限表，表上沒列的路不寫），以及公路局「省道速限圖資」的速限牌（`highway_limits.tsv`，由 `highway.py` 對到道路上，兩個方向一致、與圖資和警局公告沒有出入才寫），由 `limits.py` 產生；不從事故紀錄推算速限，也不推算慢車道速限。另有單向車道數（依事故資料的分向與車道線登記，臺南市另以「臺南市政府道路長度面積資訊」核對）與登記過機車待轉區的路口。高雄市、臺北市、臺中市、新北市（部分）機車可直接左轉與指定兩段式左轉的路口（`direct_left.tsv`、`two_stage.tsv`）、臺北市禁行機車的平面道路（`moto_ban.tsv`）整理自交通局公告、臺北市資料大平臺與新聞報導。沒有公布車道數的路，另由內政部國土測繪中心正射影像判讀（`aerial.tsv`，附拍攝年）；航照看不清楚的地方，看台灣開放街景 Panoramax 的照片記下車道（`street.tsv`，附拍攝年與照片編號），App 註明「參考級別車道級」。只是參考值，以現場標誌標線為準
- `signs.bin`：道路安全提醒用的標誌、紅綠燈位置、國道里程與服務區，由 `signs.py` 產生。國道標誌、里程、交流道、服務區與動物道路致死紀錄整理自交通部高速公路局開放資料；紅綠燈位置整理自臺南市公共管線圖資（號誌）與臺北市號誌位置，對到道路圖資的路口，其他縣市以及平交道、禁止轉向、減速丘、限高、停讓標誌取自 © OpenStreetMap 貢獻者（ODbL）。只表示那裡有號誌，不是燈號；可能有漏，以現場標誌為準

政府資料依政府資料開放授權條款第 1 版使用。`box_seen.tsv` 的待轉區位置與 `camera.tsv` 的車道由交通部運輸資料流通服務平臺（TDX）提供的路口攝影機判讀，不含影像。`street.tsv` 記錄自 [Panoramax](https://panoramax.osm.tw/) 貢獻者的街景照片（CC BY-SA 4.0），該檔同樣以 CC BY-SA 4.0 提供；不含照片，照片可用編號在 Panoramax 查到。

道路圖資在 `roads` 分支：每週一由 GitHub Actions 執行 `roads.py`，把 Geofabrik 的台灣檔整理成一個約 21 MB 的檔案（© OpenStreetMap 貢獻者，ODbL）。有人行道的路側一併記錄。App 先看 `roads.json`，日期較新才下載。

更新方式見 `MAINTENANCE.md`。
