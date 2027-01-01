# 觀察名單拆到 watchlist.py(個人清單,不進版控),複製 watchlist.example.py 建立
from watchlist import WATCHLIST

DB_PATH = "data/chip.db"
EXCEL_PATH = "data/chip_report.xlsx"
JSON_PATH = "data/weekly_scan.json"
LOG_PATH = "data/app.log"
SLEEP_SEC = 3           # API 呼叫間隔,禮貌性速率控制
EXCEL_RECENT_DAYS = 90  # 每日匯出 Excel 時,逐日表僅保留最近 N 個交易日(設為 None 則匯出全歷史)
