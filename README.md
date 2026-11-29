# HAN2601 Auction Simulator

Experiment Lab 用於比較程式化與 LLM 出價策略。實驗者設定估值、機制和策略，由程式主持拍賣，各 bidder 透過同一個 receiver 送出行動。平台支援三種密封投標、英式、荷蘭式、日式及 XOR 組合拍賣。

## 可以做甚麼

- 設定拍賣機制、物品、底價、估值、預算和每位 bidder 的策略。
- 逐步執行或自動播放，查看密封投標、公開加價、價格時鐘或組合分配。
- 由 receiver 檢查訊息來源、session、round、次序及合法性。
- 計算得標者、付款、賣方收入和 bidder surplus。
- 上傳 Python 策略或 Agent Markdown，以自己的 OpenAI key 執行 LLM bidder，並匯出策略比較結果。
- 用 SQLite 或 PostgreSQL 保留帳戶、session 和 event log；重新啟動後可以繼續。
- 透過 WebSocket 更新事件、逐事件重播，並匯出已完成實驗的 JSON。

預設啟動及 Docker port 都綁定 `127.0.0.1`。一般部署透過 CLI 建立管理員。開發容器另提供本機測試帳號，見下文。

## 帳戶與權限

首頁 `/` 是 Experiment Lab，原有的 `/admin` 書籤亦可使用。以 CLI 建立的實驗室管理員帳戶登入後，可查閱內建策略實驗，以及自己上傳的策略和使用這些策略的實驗。升級後，已建立的程式策略實驗可繼續執行，歷史真人場次保留在資料庫。

Username 為 3–32 個英文字母、數字、`_` 或 `-`，儲存時轉成小寫。新設密碼為 5–20 字元。密碼使用 Argon2id 雜湊，登入使用有效期 12 小時的 HttpOnly、SameSite=Strict cookie。登出會撤銷 session。

## 拍賣規則與策略

**拍賣機制**決定合法動作、分配與付款。**出價策略**只利用該 bidder 的 observation 選擇下一個動作。

| 項目 | 規則 |
| --- | --- |
| 拍賣機制 | 單件物品、單輪 sealed-bid；建立實驗時以 `mechanism` 選擇付款規則，預設 `first_price_sealed_bid` |
| 密封投標預設策略 | `fixed_80` 按估值的 80% 向下取整。建立時可為每位 bidder 選擇策略 |
| 預算不足 | 若完整的固定出價超過預算，該 bidder 放棄投標 |
| 得標者 | 達到底價的有效出價中，最高出價者 |
| 同價 | 按建立 session 時的 bidder 次序決定 |
| 效用 | `utility = valuation × 是否得標 - payment`；all-pay 的落敗者效用可為負數 |
| 單位 | 整數模擬 credits，不涉及真實金錢 |

| 付款規則 | 得標者付款 | 其他人付款 | 沒有合資格出價 |
| --- | --- | --- | --- |
| `first_price_sealed_bid` | 自己的出價 | 0 | 不成交，所有人付 0 |
| `second_price_sealed_bid` | 底價與其他最高出價中較高者（同價時即該同價金額） | 0 | 不成交，所有人付 0 |
| `all_pay_sealed_bid` | 自己的出價 | 已提交的出價，包括低於底價的出價；放棄投標者付 0 | 不成交，但已提交的出價仍須支付 |

賣方收入一律等於所有付款之和。

估值為 1 時，取整後出價為 0；若底價也是 0，該出價仍有效。

例如估值為 100、預算為 100，固定出價為 80；如果得標，效用為 `100 - 80 = 20`，即估值的 20%。這不是對所有拍賣機制或所有策略的獲利保證。策略只能取得自己席位的私人資料和機制公開的資訊，實驗者則可檢查整場出價。

| 新機制 | 分配與付款 |
| --- | --- |
| 英式 `english_auction` | Bidder 公開加價，其他人都略過後由最高出價者付款。新出價會重新開放回應。 |
| 荷蘭式 `dutch_auction` | 時鐘由起始價降至底價。每個價位收齊回應後，同價接受者按 bidder 次序決定，得標者付該價。 |
| 日式 `japanese_auction` | 時鐘升價，退出不可撤回。剩一人時成交。同一步全退則按上一價位和 bidder 次序判定，首步全退則流標。在最高價仍有多人留下時按 bidder 次序判定。 |
| 組合 `xor_combinatorial` | 2–8 件物品。每位 bidder 最多有 16 個候選組合，最多贏一組。引擎精確最大化互不重疊的得標出價總和，每人付自己的得標組合出價。正價且達到每組底價的出價可分配。 |

密封策略包括按估值出價、均勻分布下的理論基準和第一價格的穩健出價。理論基準向下取整，第一價格、荷蘭式與全支付需設定公開估值上限、零底價及充足預算。穩健出價使用固定種子的合成樣本，比較面對均衡、平方出價和 80% 出價三種假設對手時的最大效用差。模擬器保留實際對手的估值與出價私密。

在日式拍賣可選擇三人共同價值實驗。管理員輸入各自的私人訊號（0–100），並讓三人全部採用固定門檻或根據公開退出價更新門檻的策略。用訊號 15、75、80 試跑，整數價格下兩種策略的成交價分別為 63 和 55，真實價值向下取整為 56。

## 本機啟動

需要 Python 3.11 或以上、[uv](https://docs.astral.sh/uv/getting-started/installation/)，以及 Node.js 22（22.12 或以上）和 npm。請在 repository 根目錄執行。

先安裝依賴並建立實驗室管理員。CLI 會提示輸入和確認密碼：

```bash
uv sync --frozen
uv run python -m backend.auction_sim.admin create admin
```

然後啟動 backend：

```bash
uv run uvicorn backend.auction_sim.main:app --host 127.0.0.1 --port 8000 --reload
```

再開另一個 terminal 啟動 frontend：

```bash
cd frontend
npm ci
npm run dev -- --host 127.0.0.1
```

開啟 [Experiment Lab](http://127.0.0.1:5173/) 登入。Vite 會將 `/api` 和 WebSocket 請求轉到 port 8000。[API 文件](http://127.0.0.1:8000/docs)列出可以呼叫的實驗操作。

亦可先 build frontend，再由 FastAPI 同時提供 API 和網頁：

```bash
npm --prefix frontend ci
npm --prefix frontend run build
uv run uvicorn backend.auction_sim.main:app --host 127.0.0.1 --port 8000
```

這時直接開啟 [http://127.0.0.1:8000](http://127.0.0.1:8000)。

## 一個有登入狀態的 API 實驗

先執行 `uv run python` 開啟 Python shell，再貼入以下程式。密碼由 `getpass` 輸入，不會寫進範例或 command history。`httpx.Client` 保留登入 cookie，所有登入後的寫入操作都需要 `X-CSRF-Token`。

```python
import getpass
import httpx

client = httpx.Client(base_url="http://127.0.0.1:8000")
login = client.post("/api/auth/login", json={
    "username": "admin", "password": getpass.getpass("Admin password: ")
})
login.raise_for_status()
client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
created = client.post("/api/runs", json={
    "item_name": "Demo lot", "reserve_price": 50,
    "bidders": [
        {"id": "alice", "name": "Alice", "valuation": 100, "budget": 100},
        {"id": "bob", "name": "Bob", "valuation": 90, "budget": 100}
    ]
})
created.raise_for_status()
result = client.post(f"/api/runs/{created.json()['id']}/execute")
result.raise_for_status()
print(result.json()["results"])
client.post("/api/auth/logout").raise_for_status()
client.close()
```

這個例子由 Alice 以 80 credits 得標，效用為 20；Bob 支付 0。若想逐步執行，使用 `/advance` 代替 `/execute`。

## 測試

```bash
uv run pytest
npm --prefix frontend test
npm --prefix frontend run build
```

測試涵蓋結算、底價、同價、預算、訊息驗證、重播、持久化、登入／登出、CSRF 及資料存取隔離。GitHub Actions 設定了 SQLite tests、PostgreSQL integration tests、frontend tests 和 frontend production build。PostgreSQL 測試需要 `AUCTION_TEST_DATABASE_URL`；未設定時會跳過，見 [資料庫說明](docs/database.md)。

## Render 雲端部署

Repository 已包含 `render.yaml`，可從 Render 的 **New → Blueprint** 選擇 `auction-simulator-v0` branch，一次建立前後端 Docker service 和 PostgreSQL。此配置為付費入門方案，約 US$13/月起；建立前請確認 Render 顯示的費用。完整步驟及雲端 admin 建立方法見 [Render 部署說明](docs/render.md)。

## Docker

### 本機開發：容器化 PostgreSQL 與測試帳號

`compose.dev.yaml` 用容器啟動 PostgreSQL 18 和應用程式，不需要 `.env`，並在啟動時建立一個帳號和密碼都是 `admin` 的管理員，方便測試：

```bash
docker compose -f compose.dev.yaml up --build
```

首次用全新資料卷啟動後，開啟 [http://127.0.0.1:8000/admin](http://127.0.0.1:8000/admin)，以 `admin` / `admin` 登入。若本機 8000 port 被佔用（部分 Windows 電腦會保留 7989–8088），在指令前設定 `AUCTION_PORT=8400`，改開 [http://127.0.0.1:8400/admin](http://127.0.0.1:8400/admin)。

若在本機用 `uvicorn --reload` 開發，先啟動資料庫。第二個指令透過同一個開發網絡建立測試帳戶：

```bash
docker compose -f compose.dev.yaml up --wait postgres
docker compose -f compose.dev.yaml run --rm --build --no-deps simulator python -m backend.auction_sim.dev_seed
```

PowerShell：

```powershell
$env:AUCTION_DATABASE_URL = "postgresql+psycopg://auction:auction-dev@127.0.0.1:5433/auction"
uv run uvicorn backend.auction_sim.main:app --host 127.0.0.1 --port 8000 --reload
```

資料庫只綁定 `127.0.0.1:5433`（可用 `POSTGRES_PORT` 更改），資料保存在 named volume `auction-dev_postgres-dev-data`，`docker compose -f compose.dev.yaml down` 會保留資料，加 `-v` 才會清除。第一次建立 volume 時亦會建立 `auction_test` 資料庫供 PostgreSQL 整合測試使用。

開發容器在啟動 Web 之前執行 `backend.auction_sim.dev_seed`，它只連線到開發網絡的 `auction-dev-postgres:5432/auction`，並在用戶名已存在時略過建立。一般 Web 啟動不會建立測試帳戶。開發資料卷會保留該測試帳戶，請將此卷專供本機測試。正式部署請使用 `compose.postgres.yaml` 或 `render.yaml`，並以 CLI 建立自己的管理員密碼。

### SQLite 與正式 PostgreSQL 設定

需要啟動 Docker Desktop 或 Docker Engine：

```bash
docker compose up --build
```

開另一個 terminal，在同一個 container 資料庫建立管理員：

```bash
docker compose exec simulator python -m backend.auction_sim.admin create admin
```

然後開啟 [http://127.0.0.1:8000](http://127.0.0.1:8000) 登入。SQLite 保存在 named volume `auction-data`，重建 container 不會清除帳戶或實驗。`docker compose down` 會停止服務並保留 volume。

多人使用建議選擇 PostgreSQL。專案提供獨立的 `compose.postgres.yaml`：

```bash
# 先在未納入 Git 的 .env 設定 POSTGRES_PASSWORD，使用自行產生的 URL-safe 密碼。
docker compose -f compose.postgres.yaml up --build
docker compose -f compose.postgres.yaml exec simulator python -m backend.auction_sim.admin create admin
```

這份設定要求你提供資料庫密碼，沒有內建預設密碼。PostgreSQL 18 的資料 volume 掛在 `/var/lib/postgresql`，且沒有對外發布 database port。兩種 Compose 設定使用不同資料庫；切換設定不會自動搬移 SQLite 資料。

## 設定與目錄

| 環境變數 | 預設／用途 |
| --- | --- |
| `AUCTION_DATABASE_URL` | 可選，例如 `postgresql+psycopg://USER:PASSWORD@HOST/DB`；設定後優先於 SQLite 路徑 |
| `AUCTION_DB_PATH` | `data/auction.sqlite3`，沒有 database URL 時使用 |
| `AUCTION_FRONTEND_DIR` | `frontend/dist`，已 build 的 frontend 位置 |
| `AUCTION_COOKIE_SECURE` | 本機 HTTP 預設 `false`；HTTPS 部署設為 `true` |
| `AUCTION_ALLOWED_ORIGINS` | 逗號分隔的完整 origin；本機預設允許 `localhost`／`127.0.0.1` 的 8000、5173 ports。Render 部署會自動加入 `RENDER_EXTERNAL_URL`，自訂域名在此另外設定 |
| `POSTGRES_PASSWORD` | `compose.postgres.yaml` 必填；`compose.dev.yaml` 預設 `auction-dev`；本機直接啟動 backend 不使用此變數 |
| `AUCTION_PORT` | Compose 對外的本機 port，預設 `8000` |

`.env.example` 提供參考值。Docker Compose 會讀 `.env` 進行設定替換；直接啟動的 backend 只讀取 process environment，不會自行載入 `.env`。前後端採同一 origin／Vite proxy，不需要開放 CORS。若透過 HTTPS host 部署，需將該完整 origin 加入允許清單並啟用 Secure cookie。

```text
backend/auction_sim/   # API、auth、receiver、rules、agents、SQL storage
backend/tests/         # Backend tests
frontend/              # React + TypeScript 介面
docs/                  # 架構和訊息協定
deliverables/          # 已有 planning report，保留作項目參考
data/                  # 本機資料庫；不加入 Git
```

技術棧：Python、FastAPI、Pydantic、SQLAlchemy、SQLite／PostgreSQL、Argon2id、WebSockets、React、TypeScript、Vite、pytest、Vitest、Docker。詳細設計見 [architecture](docs/architecture.md)、[message protocol](docs/protocol.md) 和 [database](docs/database.md)。

## 上傳 GitHub

先在 GitHub 建立空 repository，然後把你的 repository URL 填入以下指令：

```bash
git status
git remote add origin https://github.com/YOUR_ACCOUNT/YOUR_REPOSITORY.git
git push -u origin HEAD
```

如果已設定 `origin`，先用 `git remote -v` 查看，不要重複新增。這份專案不包含 API keys、環境 secrets、`node_modules` 或本機實驗資料庫。

## 使用 Experiment Lab

1. 在 `/` 登入，開啟 **Strategy library**，上傳 UTF-8 的 Python 或 Markdown 檔案（上限 32 KiB）。同一帳戶以相同名稱和類型上傳修改版會建立新版本。已建立的拍賣綁定當時選定的版本。
2. 在 **New experiment** 為每個 bidder 選擇內建策略或上傳版本。Python 範本使用 `class Strategy` 與 `act(self, observation)`，傳回形如 `{"type":"bid","payload":{"amount":80}}` 的動作。每一回合以全新的 Monty 沙箱執行程式，提供該席位的私人資料和公開資訊。可用語法與函式庫請見 [Monty 支援範圍](https://pydantic.dev/docs/monty/limitations/)。
3. Markdown 席位以檔案內容作為出價指示。建立時選擇支援 Structured Outputs 的 OpenAI 模型並設定呼叫上限。執行時輸入自己的 API key；後端將該席位的觀察與指示送至 OpenAI。呼叫使用該 key 的配額。Key 只用於當次請求，伺服器儲存策略、模型、動作、耗時和供應方回報的 token 用量。重播只讀取事件。模型或執行失敗會顯示錯誤並保留該 bidder 的回合；已嘗試的 OpenAI 呼叫計入上限。
4. 開啟 **Compare strategies**，選擇密封拍賣機制、抽樣 seed、情境數及要比較的策略。每個情境固定其他兩位 bidder 的 80% 策略、估值和同價順序，只替換 Aster 的決策方式。可匯出逐場 CSV，並用 run ID 找回拍賣。比較平均值採用每組策略皆順利完成的情境，另列失敗次數。

在實驗中展開 **Agent activity** 可查看最近一次拒答或無效出價發生在哪個回合，並核對剩餘的 OpenAI 呼叫次數。

[Python 最佳回應範例](examples/sealed_strategy.py)與 [Agent Markdown 範例](examples/Agent.md)適用於配對的密封拍賣。含上傳策略的場次和執行紀錄只供該策略的擁有者查閱。

要在本機執行批次實驗、透過 DeepSeek API 測試 Markdown 策略，或從已儲存的結算紀錄重算效用與 regret，請參閱[實驗與分析說明](experiments/README.md)。本機輸出放在 `output/`，由 Git 和 Docker 排除。
