import logging
import sqlite3
import threading
from datetime import datetime


class SQLiteLogHandler(logging.Handler):
    """Logging handler that appends records to a 'logs' table in a SQLite database."""

    def __init__(self, db_path: str):
        super().__init__()
        self.db_path = db_path
        self._lock = threading.Lock()
        conn = sqlite3.connect(db_path)
        conn.execute("""CREATE TABLE IF NOT EXISTS logs (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT    NOT NULL,
            level     TEXT    NOT NULL,
            message   TEXT    NOT NULL
        )""")
        conn.commit()
        conn.close()

    def emit(self, record: logging.LogRecord) -> None:
        with self._lock:
            try:
                conn = sqlite3.connect(self.db_path, timeout=5)
                conn.execute(
                    "INSERT INTO logs (timestamp, level, message) VALUES (?, ?, ?)",
                    (
                        datetime.fromtimestamp(record.created).strftime("%Y-%m-%d %H:%M:%S"),
                        record.levelname,
                        self.format(record),
                    ),
                )
                conn.commit()
                conn.close()
            except Exception:
                self.handleError(record)
