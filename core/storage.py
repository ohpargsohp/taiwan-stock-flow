import sqlite3
from pathlib import Path


class Storage:
    def __init__(self, db_path):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db_path)

    def ensure_table(self, p):
        cols = ", ".join(f"{k} {v}" for k, v in p.schema.items())
        pk = ", ".join(p.pk)
        info = self.conn.execute(f"PRAGMA table_info({p.name})").fetchall()
        existing_cols = [r[1] for r in info]
        existing_pk = [
            r[1] for r in sorted((r for r in info if r[5] > 0), key=lambda r: r[5])
        ]

        needs_migration = bool(existing_cols) and (
            set(p.schema.keys()) != set(existing_cols) or existing_pk != list(p.pk)
        )
        if needs_migration:
            # provider 的欄位(新增/刪除)或主鍵改了,既有表結構跟不上——
            # 用「建暫存新表 -> 搬舊資料 -> 刪舊表 -> 換名」在交易內原子升級,
            # 中途失敗時回滾,不會毀損原表或殘留 *_old。
            shared = [k for k in p.schema if k in existing_cols]
            tmp = f"{p.name}__migrating"
            try:
                self.conn.execute(f"DROP TABLE IF EXISTS {tmp}")
                self.conn.execute(
                    f"CREATE TABLE {tmp} ({cols}, PRIMARY KEY ({pk}))"
                )
                if shared:
                    shared_sql = ",".join(shared)
                    self.conn.execute(
                        f"INSERT INTO {tmp} ({shared_sql}) "
                        f"SELECT {shared_sql} FROM {p.name}"
                    )
                self.conn.execute(f"DROP TABLE {p.name}")
                self.conn.execute(f"ALTER TABLE {tmp} RENAME TO {p.name}")
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                self.conn.execute(f"DROP TABLE IF EXISTS {tmp}")
                self.conn.commit()
                raise
            return

        self.conn.execute(
            f"CREATE TABLE IF NOT EXISTS {p.name} ({cols}, PRIMARY KEY ({pk}))"
        )
        self.conn.commit()

    def upsert(self, p, rows):
        if not rows:
            return
        keys = list(p.schema.keys())
        ph = ",".join("?" * len(keys))
        non_pk = [k for k in keys if k not in p.pk]
        pk = ",".join(p.pk)
        if non_pk:
            updates = ",".join(f"{k}=excluded.{k}" for k in non_pk)
            sql = (
                f"INSERT INTO {p.name} ({','.join(keys)}) VALUES ({ph}) "
                f"ON CONFLICT({pk}) DO UPDATE SET {updates}"
            )
        else:
            sql = f"INSERT OR IGNORE INTO {p.name} ({','.join(keys)}) VALUES ({ph})"
        self.conn.executemany(sql, [[r.get(k) for k in keys] for r in rows])
        self.conn.commit()

    def close(self):
        self.conn.close()
