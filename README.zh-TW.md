# taiwan-stock-flow

[English](README.md) | **繁體中文**

[![CI](https://github.com/ohpargsohp/taiwan-stock-flow/actions/workflows/ci.yml/badge.svg)](https://github.com/ohpargsohp/taiwan-stock-flow/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)

台股籌碼週期追蹤工具。每日自動從官方公開來源（TWSE、TAIFEX、TDCC、MOPS、FRED）抓取大盤與觀察名單個股的三大法人、融資融券、借券賣出、期貨未平倉、千張大戶、價量與財報，累積進 SQLite，並產出 **Excel 報表** 與附完整資料品質標記的 **AI 判讀用 JSON**。

> 內部設計原理、官方 API 怪癖與新增資料源教學請見 [ARCHITECTURE.md](ARCHITECTURE.md)。

## 系統架構

```mermaid
flowchart LR
    subgraph Sources["官方公開資料源"]
        TWSE["TWSE & OpenAPI<br/>法人 · 資券 · 借券 · 價量 · 財報"]
        TAIFEX["TAIFEX<br/>三大法人期貨未平倉 (T+1)"]
        TDCC["TDCC<br/>集保千張大戶 (週更)"]
        MOPS["MOPS · FRED · NCDR<br/>法說會 · VIX · 颱風假"]
    end

    subgraph Core["擷取與儲存層"]
        HTTP["core/http.py & parsers.py<br/>重試退避 · TLS · 表頭對應"]
        PROV["providers/ (15 支外掛)<br/>自動掃描 · 斷點補抓"]
        DB[("SQLite<br/>data/chip.db")]
    end

    subgraph Engine["分析與品質防護"]
        CAL["core/calendar.py<br/>TWSE 休市日 + 臺北市颱風假"]
        ANA["core/analysis.py<br/>連續訊號 · PE 河流 · 止跌閘門"]
    end

    subgraph Outputs["報表輸出"]
        XLSX["Excel 報表<br/>(逐日表預設近 90 日)"]
        JSON["AI 判讀用 JSON<br/>(verified / stale / unavailable)"]
        MAIL["Gmail 寄送<br/>(選用)"]
    end

    Sources --> HTTP --> PROV --> DB
    DB --> ANA --> JSON
    CAL --> PROV
    CAL --> JSON
    DB --> XLSX
    XLSX --> MAIL
    JSON --> MAIL
```

## 核心特色

- **AI 判讀防呆優先**：寧缺勿濫、絕不用 `0` 補缺值；`data_quality` 明確區分 `verified`、`stale`（依交易日曆計算落後天數）、`unavailable` 與 `inconsistent`。每日來源落後超過 5 個交易日直接轉 `null` 並移入 `unavailable`。
- **內建籌碼與估值訊號**：自營商自行買賣連買賣超、營收 YoY 連增減、千張大戶連增減（歷史不足 6 期回傳 `null` 防誤判）、自建 PE 百分位河流圖（附財報換血月份）、單季損益反推與止跌閘門。
- **高容錯與冪等**：SQLite upsert 可安心重複執行；共用 HTTP 自動重試退避；單一資料源失敗不中斷全流程；21:00 後才公布的資券／借券支援 10～60 交易日自動補抓。
- **極簡零肥大依賴**：僅 6 個輕量套件、無須付費行情源、`providers/` 外掛自動發現。

## 快速開始

需求：**Python 3.10 以上**。

```bash
git clone https://github.com/ohpargsohp/taiwan-stock-flow.git
cd taiwan-stock-flow

python -m venv venv
venv\Scripts\activate          # Windows
# source venv/bin/activate     # macOS / Linux

pip install -r requirements.txt
```

1. **建立觀察名單（必要，不進版控）**：
   ```bash
   copy watchlist.example.py watchlist.py   # Windows
   # cp watchlist.example.py watchlist.py   # macOS / Linux
   ```
   編輯 `watchlist.py` 填入 `{股票代號: 名稱}`（目前支援上市一般業個股；ETF 會自動略過營收、財報與法說會）。

2. **設定寄信與 VIX（選用，不進版控）**：
   複製 `.env.example` 成 `.env`，填入 Gmail 應用程式密碼（`SENDER_EMAIL`、`SENDER_APP_PASSWORD`、`EMAIL_TO`）與免費 [FRED API Key](https://fredaccount.stlouisfed.org/apikeys)（`FRED_API_KEY`）；未設定會自動略過。

3. **執行**：
   ```bash
   python main.py            # 抓今天(台灣時間 UTC+8)
   python main.py 20260713   # 抓指定日期(YYYYMMDD)
   ```

## 雙排程機制（Draft → Final）

因資券／借券約 21:00 後公布，期貨未平倉與 VIX 屬 T+1 公布，建議搭配「晚間草稿 + 次日早盤定稿」雙排程：

```mermaid
sequenceDiagram
    participant Cron as 系統排程 (台灣時間)
    participant App as main.py / run_morning.py
    participant API as 官方資料源
    participant Out as JSON 與 Excel

    Cron->>App: 20:00 晚間執行 (main.py)
    App->>API: 抓取當日大盤、三大法人、價量與本益比
    API-->>App: 資券/借券與 T+1 來源尚未公布
    App->>Out: 輸出 revision="draft"(落後項記入 data_quality.stale)

    Cron->>App: 次日 08:30 早盤定稿 (scripts/run_morning.py)
    App->>App: 依交易日曆自動反推 previous_trading_day()
    App->>API: 自動補抓資券/借券 + 抓齊 T+1 期貨未平倉與 VIX
    App->>Out: 覆寫同日報告為 revision="final" 並寄信
```

| 系統 | 晚間排程（`20:00`，`draft`） | 早盤定稿（`08:30`，`final`） |
| --- | --- | --- |
| **Windows** | `schtasks /create /tn "StockChipTracker" /tr "C:\path\run_daily.bat" /sc daily /st 20:00` | `schtasks /create /tn "StockChipTrackerMorning" /tr "C:\path\run_morning.bat" /sc daily /st 08:30` |
| **macOS / Linux** | `0 20 * * 1-5 cd /path && venv/bin/python main.py` | `30 8 * * 1-5 cd /path && venv/bin/python scripts/run_morning.py` |

> Windows 首次排程前請先手動跑一次 `python main.py`，讓系統建立 `data\` 資料夾供 `.bat` 寫入 log。

## 一次性歷史回補

| 腳本 | 用途 | 範例 |
| --- | --- | --- |
| `scripts/backfill_pe_history.py` | 回補歷史每日 PE（支援斷點續跑、自動跳過休市與已存在日期） | `python scripts/backfill_pe_history.py --years 3` |
| `scripts/backfill_revenue_history.py` | 從 MOPS 回補歷史月營收，建立 YoY 連續期數樣本 | `python scripts/backfill_revenue_history.py --start 202401` |
| `scripts/backfill_volume_core.py` | 重算媒體口徑成交量（僅從 v1.1.0 以前升級需要） | `python scripts/backfill_volume_core.py` |

## 資料來源與輸出

| 類別 | 內容 | 來源 |
| --- | --- | --- |
| 大盤逐日 | 加權指數、TWSE 總額／媒體口徑成交量、三大法人、全市場資券 | TWSE |
| 個股逐日 | 三大法人、融資融券、借券賣出、開高低收量價、本益比／淨值比 | TWSE |
| 期貨與總經 | 三大法人期貨未平倉（T+1）、CBOE VIX（T+1） | TAIFEX / FRED |
| 基本面與事件 | 月營收、損益表、資產負債表、集保千張大戶（週更）、法說會日期 | TWSE OpenAPI / TDCC / MOPS |
| 交易日曆 | 年度休市公告 + 臺北市天然災害停班公告 | TWSE / NCDR |

所有輸出皆位於 `data/`（不進版控）：`chip.db`、`chip_report_YYYYMMDD.xlsx`（逐日表預設最近 90 個交易日）、`weekly_scan_YYYYMMDD.json` 與自動輪替的 `app.log`。

## 設定、擴充與測試

- **設定**（`config.py`）：`DB_PATH`、`EXCEL_PATH`、`JSON_PATH`、`LOG_PATH`、`SLEEP_SEC`、`EXCEL_RECENT_DAYS`（設為 `None` 則匯出全部歷史）。
- **新增資料源**：在 `providers/` 新增繼承 `DataProvider` 的類別（定義 `name`、`pk`、`schema`、`fetch(date_str)`），程式啟動會自動載入建表。
- **執行測試**：
  ```bash
  pip install -r requirements-dev.txt
  pytest -v
  ```

## 免責聲明與授權

本專案僅供資訊整理與研究使用，不構成投資建議，與 TWSE、TAIFEX、TDCC、MOPS、FRED 無隸屬或背書關係。

程式碼以 [MIT License](LICENSE) 釋出；市場資料權利歸屬各官方來源單位。
