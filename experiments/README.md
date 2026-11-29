# 三種密封拍賣的配對實驗

這組程式比較同一競投者在第一價格、第二價格和全支付拍賣中的出價、得標率及效用。可在本機產生新的模擬資料，也可從自己保存的拍賣匯出檔或模型決策紀錄重新分析。

## 程式策略與配對方法

每個情境有三位風險中立的競投者，各自獨立抽取 1 至 1,500 credits 的整數私人估值。底價為 0，每人的預算均為 1,500 credits。程式按照 seed 抽樣，逐個情境輪換同價優先次序。同一情境的估值與優先次序在各組相同。

主實驗只更換 Aster 的策略。Birch 和 Cedar 均按估值的 80% 向下取整出價。第四個策略組讓三位競投者都使用均衡基準，可用來比較不同機制的賣方收入。

| 策略 | 第一價格 | 第二價格 | 全支付 |
| --- | --- | --- | --- |
| Fixed 80% | ⌊0.8v⌋ | ⌊0.8v⌋ | ⌊0.8v⌋ |
| 均衡基準 | ⌊2v/3⌋ | v | ⌊2v³/(3H²)⌋ |
| 最佳回應 | 最大化 (v − b) × P(得標) | 如實出價 v | 最大化 v × P(得標) − b |

`v` 是自己的估值，`H` 是公開的估值上限，`b` 是候選出價。均衡公式假設連續均勻私人估值。最佳回應按實驗的整數估值分布和同價順序計算得標機率，並把棄標列為效用 0 的選項。[Stanford 拍賣講義](https://theory.stanford.edu/~tim/f16/l/l14.pdf) [MIT 拍賣講義](https://ocw.mit.edu/courses/14-271-industrial-organization-i-fall-2022/mit14_271_f22_lec22slides.pdf)

## 離線執行程式策略實驗

先在專案根目錄以 `uv sync --frozen` 安裝依賴。以下範例使用記憶體 SQLite 和模擬器的 Receiver。第一行需要全新的輸出目錄。改變 `--seed` 可抽取另一組估值，`--samples` 至少須為 2。

```sh
uv run --offline python -m experiments.sealed_bid output/sealed-demo --samples 6 --seed 42
uv run --offline python -m experiments.sealed_bid output/sealed-demo --analyze-only
uv run --offline python -m experiments.sealed_bid_effects output/sealed-demo
```

- `scenarios.csv` 保存 seed、估值與同價順序。`exports.zip` 內每場有一份原始匯出 JSON。
- `summary.csv` 彙整 Aster 的得標率、平均效用及賣方平均收入。每組平均值包含落敗與棄標。個別策略的效用差以同一情境的 Fixed 80% 為基準。
- `sealed_bid_effects` 按出價和同價順序獨立重算付款、得標者和效用。`outcomes.csv` 保存逐場紀錄，`paired_effects.csv` 彙整相對 Fixed 80% 的配對差與近似 95% 信賴區間（平均差 ± 1.96 × 配對差的標準誤）。三人都使用均衡策略時，這項差值包含對手改變策略的影響。

## 模型先導實驗

先導實驗以相同的估值、對手和同價規則配對 Fixed 80%、Python 最佳回應及模型三個策略。模型只收到該輪自己的觀察與策略說明。先導實驗執行器使用 POSIX 檔案鎖，可在 macOS、Linux 或 WSL 使用。

```sh
uv run --offline python -m experiments.deepseek_pilot --dry-run --output output/pilot-demo --seed 42
uv run --offline python -m experiments.deepseek_pilot --fixture --output output/pilot-fixture --seed 42
```

`--dry-run` 會結算兩組程式策略並準備模型的提示詞。`--fixture` 在獨立目錄用本機測試動作驗證結算流程。兩者均可離線執行。需要收集模型決策時，以 `--live` 明確指定供應商的 HTTPS origin、模型及存放憑證的環境變數，可用 `--limit` 限制每次執行的新增請求數。執行 `python -m experiments.deepseek_pilot --help` 可查看選項。恢復批次時指定原目錄，程式會沿用紀錄中的 seed。

若已有自己的 `rows.jsonl`，將下列路徑換成該檔案所在的目錄即可離線分析，無需 API 金鑰。

```sh
uv run --offline python -m experiments.deepseek_pilot_summary output/pilot-demo
uv run --offline python -m experiments.pilot_regret output/pilot-demo
```

`summary.json` 按機制及策略彙整三組均已結算、且模型正常完成回覆的配對。`sample_trace.json` 保存一個配對案例，若無配對則取一個已發出請求的案例，如無請求則為 `null`。`expected_regret.json` 在兩名對手的所有可能估值下，計算所選動作相對最佳回應少取得的期望效用。輸出包含來源紀錄的 SHA-256。離線測試動作不計入模型結果。

如需用自己的有效模型配對繪製平均效用圖，另需 Matplotlib。以下指令會在環境中加入繪圖依賴並將 PNG 寫到紀錄所在目錄。已快取繪圖依賴時可加上 `--offline`。

```sh
uv run --with matplotlib python -m experiments.deepseek_pilot_figure output/pilot-demo
```
