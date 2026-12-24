# kanlu-data

看路 App 的公告圖資。App 每 12 小時查看 `v1/addons.json`，`generatedAt` 較新時下載雜湊值不同的檔案。

- `extra.bin`：各警察局公告的測速照相與科技執法，含啟用日；部分地點參考「即時路況影像」網站（cctvs.doitwell.tw）
- `mobile.bin`：移動式測速路段（道路線形 © OpenStreetMap 貢獻者，ODbL）
- `marks.bin`：臺北市行穿線與禁停線、全台車道核對結果（交通部 TDX、臺北市車輛偵測器、© OpenStreetMap 貢獻者）

政府資料依政府資料開放授權條款第 1 版使用。

道路圖資在 `roads` 分支：每週一由 GitHub Actions 執行 `roads.py`，把 Geofabrik 的台灣檔整理成一個約 21 MB 的檔案（© OpenStreetMap 貢獻者，ODbL）。App 先看 `roads.json`，日期較新才下載。

更新方式見 `MAINTENANCE.md`。
