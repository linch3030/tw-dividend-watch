# GitHub Pages 設定

1. 將此專案推送至 `linch3030/tw-dividend-watch` 的 `main` 分支。
2. 在 GitHub 專案開啟 **Settings → Pages**，將發布來源設為 **GitHub Actions**。
3. 若 GitHub 提示，請到 **Actions** 啟用工作流程。
4. 前往 **Actions → Update Taiwan market data and publish site → Run workflow**，執行第一次抓取與發布。
5. 回到 **Settings → Pages** 查看網站網址。

工作流程預定於週一至週五台灣時間 17:00 起每小時重試，直到當日 24:00（次日 00:00）。全市場資料成功更新後，後續排程會略過抓取與部署；若仍未完成，會繼續等下一個整點重試，最後一次排程會驗證快照並在失敗時標示錯誤。手動執行仍會照常更新與驗證。GitHub 排程可能延遲，休市日則保留最近一個交易日資料。網站頁面上的新增／移除自選股只保存在使用者目前的瀏覽器；預設清單由 [`data/watchlist.json`](data/watchlist.json) 管理。

此網站只整理公開資料，不提供投資或買賣建議。
