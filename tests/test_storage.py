import pytest

from core.storage import Storage


class DummyProvider:
    def __init__(self, name, schema, pk):
        self.name = name
        self.schema = schema
        self.pk = pk


def test_upsert_idempotency(tmp_path):
    store = Storage(tmp_path / "test.db")
    p = DummyProvider("sample", {"trade_date": "TEXT", "val": "REAL"}, ["trade_date"])
    store.ensure_table(p)

    store.upsert(p, [{"trade_date": "20260710", "val": 10.0}])
    store.upsert(p, [{"trade_date": "20260710", "val": 12.5}])

    rows = store.conn.execute("SELECT trade_date, val FROM sample").fetchall()
    assert rows == [("20260710", 12.5)]
    store.close()


def test_migration_add_drop_column_and_pk_change(tmp_path):
    store = Storage(tmp_path / "test.db")
    p_v1 = DummyProvider(
        "items",
        {"trade_date": "TEXT", "stock_id": "TEXT", "old_col": "REAL"},
        ["trade_date"],
    )
    store.ensure_table(p_v1)
    store.upsert(p_v1, [{"trade_date": "20260710", "stock_id": "2330", "old_col": 1.0}])

    # 同時刪除 old_col、新增 new_col、變更主鍵為複合鍵
    p_v2 = DummyProvider(
        "items",
        {"trade_date": "TEXT", "stock_id": "TEXT", "new_col": "REAL"},
        ["trade_date", "stock_id"],
    )
    store.ensure_table(p_v2)

    info = store.conn.execute("PRAGMA table_info(items)").fetchall()
    assert [r[1] for r in info] == ["trade_date", "stock_id", "new_col"]
    pk_cols = [r[1] for r in sorted((r for r in info if r[5] > 0), key=lambda r: r[5])]
    assert pk_cols == ["trade_date", "stock_id"]

    rows = store.conn.execute("SELECT trade_date, stock_id, new_col FROM items").fetchall()
    assert rows == [("20260710", "2330", None)]
    store.close()


def test_migration_pk_conflict_preserves_original_table(tmp_path):
    store = Storage(tmp_path / "test.db")
    p_v1 = DummyProvider(
        "dup_test",
        {"trade_date": "TEXT", "stock_id": "TEXT", "val": "REAL"},
        ["trade_date", "stock_id"],
    )
    store.ensure_table(p_v1)
    store.upsert(
        p_v1,
        [
            {"trade_date": "20260710", "stock_id": "2330", "val": 1.0},
            {"trade_date": "20260710", "stock_id": "2317", "val": 2.0},
        ],
    )

    # 縮減 PK 成單欄 trade_date 會觸發 UNIQUE constraint error,應完整保留原表資料
    p_bad = DummyProvider(
        "dup_test",
        {"trade_date": "TEXT", "stock_id": "TEXT", "val": "REAL"},
        ["trade_date"],
    )
    with pytest.raises(Exception):
        store.ensure_table(p_bad)

    rows = store.conn.execute("SELECT stock_id FROM dup_test ORDER BY stock_id").fetchall()
    assert rows == [("2317",), ("2330",)]
    tables = [r[0] for r in store.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    assert "dup_test__migrating" not in tables
    store.close()
