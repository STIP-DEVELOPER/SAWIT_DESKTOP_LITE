"""
MySQL service untuk menyimpan log deteksi object yang dikirim ke serial.
Menyimpan: confidence score, posisi (LEFT/RIGHT), timestamp.
"""

import sys
from datetime import datetime
from typing import Optional

# Tambah ROOT ke path agar import config_manager works
if __name__ != "__main__":
    from configs.config_manager import ConfigManager
else:
    import os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from configs.config_manager import ConfigManager

try:
    import pymysql
    PYMYSQL_AVAILABLE = True
except ImportError:
    PYMYSQL_AVAILABLE = False
    pymysql = None


# Nama tabel
TABLE_NAME = "detection_logs"

# SQL buat tabel jika belum ada
CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS detection_logs (
    id INT AUTO_INCREMENT PRIMARY KEY,
    confidence DECIMAL(5,4) NOT NULL,
    position VARCHAR(10) NOT NULL,
    created_at DATETIME(6) NOT NULL,
    INDEX idx_created_at (created_at),
    INDEX idx_position (position)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

INSERT_SQL = """
INSERT INTO detection_logs (confidence, position, created_at)
VALUES (%s, %s, %s);
"""


def _get_config():
    cm = ConfigManager()
    config = cm.get_all()
    return {
        "host": config.get("MYSQL_HOST", "localhost"),
        "port": int(config.get("MYSQL_PORT", 3306)),
        "user": config.get("MYSQL_USER", ""),
        "password": config.get("MYSQL_PASSWORD", ""),
        "database": config.get("MYSQL_DATABASE", "sawit_detections"),
    }


def _is_mysql_configured(config: dict) -> bool:
    """Cek apakah MySQL dikonfigurasi (minimal host dan user)."""
    return bool(config.get("host") and config.get("user") and config.get("database"))


def ensure_table(conn) -> None:
    """Buat tabel detection_logs jika belum ada."""
    with conn.cursor() as cur:
        cur.execute(CREATE_TABLE_SQL)
    conn.commit()


def insert_detection(
    confidence: float,
    position: str,
    timestamp: Optional[datetime] = None,
    config: Optional[dict] = None,
) -> bool:
    """
    Simpan satu record deteksi ke MySQL.

    Args:
        confidence: Nilai confidence (0–1).
        position: "LEFT" atau "RIGHT".
        timestamp: Waktu deteksi; jika None pakai now().
        config: Override config koneksi; jika None diambil dari ConfigManager.

    Returns:
        True jika berhasil disimpan, False jika skip/error (tanpa raise).
    """
    if not PYMYSQL_AVAILABLE:
        print("[Database] PyMySQL tidak terpasang — skip simpan ke MySQL")
        return False

    cfg = config or _get_config()
    if not _is_mysql_configured(cfg):
        return False

    ts = timestamp or datetime.utcnow()
    position = str(position).upper().strip()
    if position not in ("LEFT", "RIGHT"):
        print(f"[Database] Posisi tidak valid: {position}")
        return False

    try:
        conn = pymysql.connect(
            host=cfg["host"],
            port=cfg["port"],
            user=cfg["user"],
            password=cfg["password"],
            database=cfg["database"],
            charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor,
        )
        ensure_table(conn)
        with conn.cursor() as cur:
            cur.execute(INSERT_SQL, (round(confidence, 4), position, ts))
        conn.commit()
        conn.close()
        print(f"[Database] Tersimpan: confidence={confidence:.4f}, position={position}, at={ts}")
        return True
    except Exception as e:
        print(f"[Database] Gagal simpan deteksi: {e}")
        return False


def insert_detection_batch(
    records: list[tuple[float, str]],
    timestamp: Optional[datetime] = None,
) -> int:
    """
    Simpan beberapa record sekaligus. Setiap item: (confidence, position).

    Returns:
        Jumlah record yang berhasil disimpan.
    """
    if not PYMYSQL_AVAILABLE or not records:
        return 0

    cfg = _get_config()
    if not _is_mysql_configured(cfg):
        return 0

    ts = timestamp or datetime.utcnow()
    values = []
    for conf, pos in records:
        pos = str(pos).upper().strip()
        if pos in ("LEFT", "RIGHT"):
            values.append((round(conf, 4), pos, ts))

    if not values:
        return 0

    try:
        conn = pymysql.connect(
            host=cfg["host"],
            port=cfg["port"],
            user=cfg["user"],
            password=cfg["password"],
            database=cfg["database"],
            charset="utf8mb4",
        )
        ensure_table(conn)
        with conn.cursor() as cur:
            cur.executemany(INSERT_SQL, values)
        conn.commit()
        conn.close()
        print(f"[Database] Tersimpan {len(values)} log deteksi")
        return len(values)
    except Exception as e:
        print(f"[Database] Gagal batch insert: {e}")
        return 0


if __name__ == "__main__":
    # Test koneksi dan insert
    ok = insert_detection(0.85, "LEFT")
    print("Insert test:", "OK" if ok else "Skip/Fail")
