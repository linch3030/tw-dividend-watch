# GitHub Pages 設定

1. 將此專案推送至 `linch3030/tw-dividend-watch` 的 `main` 分支。
2. 在 GitHub 專案開啟 **Settings → Pages**，將發布來源設為 **GitHub Actions**。
3. 若 GitHub 提示，請到 **Actions** 啟用工作流程。
4. 前往 **Actions → Update Taiwan market data and publish site → Run workflow**，執行第一次抓取與發布。
5. 回到 **Settings → Pages** 查看網站網址。

工作流程預定於週一至週五台灣時間 17:00 初次更新、18:00 再執行一次，以便第一次遇到資料來源逾時時重試全市場資料。18:00 的重試與手動更新會驗證篩選快照日期；若仍未更新，Actions 會標示失敗。GitHub 排程可能延遲，休市日則保留最近一個交易日資料。網站頁面上的新增／移除自選股只保存在使用者目前的瀏覽器；預設清單由 [`data/watchlist.json`](data/watchlist.json) 管理。

此網站只整理公開資料，不提供投資或買賣建議。
