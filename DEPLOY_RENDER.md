# MotoSafe 部署指南（Render，整站一個容器）

後端 FastAPI 會同時提供 `/api/*` 與根路徑的地圖前端，所以**只需部署這一個服務**。
採用專案現成的 `Dockerfile`，和本機 `uvicorn` 跑的結果一致。

---

## 步驟 1：推上 GitHub（需要你的 GitHub 帳號）

專案已經 `git init` 並完成第一次 commit（分支 `main`）。到 github.com 建立一個**空**的 repo
（例如命名 `motosafe`，不要勾選 Add README），然後在 `backend` 資料夾執行：

```powershell
git remote add origin https://github.com/<你的帳號>/motosafe.git
git push -u origin main
```

> 9.6MB 的預測 CSV 會一起上傳，GitHub 單檔上限 100MB，沒問題。

---

## 步驟 2：在 Render 建立服務（需要你的 Render 帳號）

到 https://render.com 註冊（可用 GitHub 帳號登入），然後二選一：

**方式 A — Blueprint（最省事，讀 render.yaml）**
1. Dashboard → **New +** → **Blueprint**
2. 連結剛才的 GitHub repo → Render 自動讀 `render.yaml` → **Apply**

**方式 B — 手動 Web Service**
1. **New +** → **Web Service** → 連結 repo
2. Language/Runtime 選 **Docker**（Render 會自動偵測 Dockerfile）
3. Region 選 **Singapore**、Instance Type 選 **Free**
4. Health Check Path 填 `/health` → **Create Web Service**

建置約 3–5 分鐘（安裝 pandas/sklearn）。完成後會得到網址，例如
`https://motosafe.onrender.com`。

---

## 部署後驗證

```powershell
curl https://<你的服務>.onrender.com/health
curl https://<你的服務>.onrender.com/api/meta
```

瀏覽器打開根網址即可看到地圖平台。

---

## 重要注意事項

- **免費方案會休眠**：閒置 15 分鐘後休眠，下次造訪冷啟約 30–50 秒。
  **發表會前先打開網址暖機**（或當天升級付費方案避免休眠）。
- **目前走免金鑰 fallback**：
  - 地址定位 → Nominatim（中文門牌精度較差，之後填 `GOOGLE_MAPS_API_KEY` 改善）
  - 天氣 → 晴天 fallback（之後填 `CWA_API_KEY`）
  - 說明 → 規則式（之後填 `GEMINI_API_KEY`）
- **之後要加金鑰**：Render 後台 → 服務 → **Environment** → 新增變數 → 自動重新部署。
  金鑰只存在 Render 伺服器端，不會進前端，也不要寫進 repo。
- **更新網站**：改完 code 後 `git push`，Render 會自動重新部署（`autoDeploy: true`）。
