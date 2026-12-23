# 台股選股小幫手

以 GitHub Pages 發布的台股公開資料整理網站。首頁顯示加權指數與自選股收盤價、漲跌幅、本益比、殖利率、當年與前一年現金配息、季線狀態及近五個交易日外資買賣超；另有獨立的全市場選股篩選區，提供基本面／籌碼法與 20／60 日均線黃金交叉法，涵蓋上市與上櫃普通股，ETF 可選擇納入。個股分析提供日 K 線、20／60 日均線、三大法人近五日資料與近四季 EPS。

> 本站僅整理公開資料，不提供投資或買賣建議，不會下單，也不連結券商帳戶。公開資料可能延遲、變更或暫時無法使用。

## 自選股

預設清單為 `2330`、`2317`、`2454`、`0050`、`0056`，設定在 [`data/watchlist.json`](data/watchlist.json)。網站上的新增與移除只會儲存在目前瀏覽器，不會修改 GitHub 上的預設清單。新增其他代號時，頁面會直接讀取 FinMind 公開 API；其資料日期與來源會顯示在頁面。

## 資料來源與更新

- **每日價格與指數：** 證交所公開資料（`STOCK_DAY`、`MI_INDEX`）。
- **本益比與殖利率：** 證交所公開資料（`BWIBBU_ALL`）。
- **法人買賣超：** 證交所公開資料（`T86`），單位為股；網站以張顯示。
- **季度 EPS：** FinMind 公開資料（`TaiwanStockFinancialStatements`）。
- **年度配息：** FinMind 公開資料（`TaiwanStockDividendResult`），只加總現金配息，按除息日年份顯示當年與前一年金額。
- **全市場選股篩選：** TWSE `MI_INDEX`、`BWIBBU_ALL`、`T86`；TPEx OpenAPI 行情／本益比與殖利率資料，以及上櫃三大法人資料。ETF 殖利率使用 TWSE `ETF/etfDiv` 與 TPEx ETF 除息資料的近 12 個月收益分配金額除以收盤價計算。
- **均線黃金交叉篩選：** 以 TWSE／TPEx 每日收盤價計算 MA20、MA60；條件為兩線均較前一交易日上升、MA20 當日由不高於 MA60 轉為高於 MA60，且收盤價高於兩線。使用未還原除權息的價格；全市場歷史由排程逐日累積，需 61 個交易日暖機。
- **ETF 殖利率：** 0050、0056 等 ETF 以近 12 個月現金配息合計除以最新收盤價計算，並標示為計算值；ETF 本益比標示為不適用。
- **其他新增自選股：** 頁面透過 FinMind 公開 API 載入，不需要 API Token。

[`scripts/update_market.py`](scripts/update_market.py) 會更新自選股快照 [`data/market.json`](data/market.json)、全市場篩選快照 [`data/screener.json`](data/screener.json)，並將均線計算所需的逐日收盤歷史保存在 [`data/screener_history.json`](data/screener_history.json)。GitHub Actions 工作流程位於 [`.github/workflows/publish-market.yml`](.github/workflows/publish-market.yml)，預定週一至週五台灣時間 17:00 初次更新、18:00 再執行一次；若第一次因資料來源暫時無法取得而未完成全市場篩選，第二次會重新抓取。GitHub 排程可能延遲，休市日保留上一個交易日資料。18:00 的重試和手動更新會檢查篩選資料日期；若全市場資料仍未更新，Actions 會明確標示失敗，不會把舊快照當成成功。推送程式或頁面修改時只會部署網站，不會額外抓取資料。

第一次設定 GitHub Pages 時，請在專案 **Settings → Pages** 將發布來源設為 **GitHub Actions**。詳細步驟見 [`DEPLOY.md`](DEPLOY.md)。

## 本機預覽、更新與測試

需安裝 Python。在專案根目錄執行：

```powershell
py -m pip install -r requirements.txt
py -m http.server 8000
```

使用瀏覽器開啟 <http://localhost:8000/>。請用 HTTP 網址預覽，不要直接以 `file://` 開啟。

更新本機資料：

```powershell
py scripts/update_market.py
```

執行測試：

```powershell
py -m unittest discover -s tests -v
```

## 專案檔案

- [`index.html`](index.html)：網站介面、篩選、排序與個股分析。
- [`data/watchlist.json`](data/watchlist.json)：預設自選清單。
- [`data/market.json`](data/market.json)：最近一次更新的市場資料。
- [`data/screener.json`](data/screener.json)：上市、上櫃股票與 ETF 的選股篩選資料。
- [`data/screener_history.json`](data/screener_history.json)：排程累積的全市場日收盤歷史，用於計算均線訊號。
- [`scripts/update_market.py`](scripts/update_market.py)：抓取、解析及儲存公開資料。
- [`.github/workflows/publish-market.yml`](.github/workflows/publish-market.yml)：排程更新與 GitHub Pages 部署。
- [`DEPLOY.md`](DEPLOY.md)：GitHub Pages 初始設定說明。
