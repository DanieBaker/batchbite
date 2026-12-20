"""SQLite storage."""
import sqlite3
import threading

SCHEMA = """
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS foods (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    brand         TEXT,
    barcode       TEXT,
    barcode_norm  TEXT,
    serving_size  REAL,            -- amount of one serving, in serving_unit
    serving_unit  TEXT,            -- usually g or ml
    serving_desc  TEXT,            -- household text, e.g. "2/3 cup"
    calories      REAL NOT NULL,   -- all nutrients are PER SERVING
    protein       REAL NOT NULL,
    carbs         REAL NOT NULL,
    fat           REAL NOT NULL,
    fiber         REAL,
    sugar         REAL,
    sat_fat       REAL,
    sodium        REAL,            -- mg
    source        TEXT NOT NULL DEFAULT 'user',  -- user | ocr | fdc_branded | fdc_sr_legacy | fdc_foundation
    fdc_id        INTEGER,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS foods_barcode ON foods(barcode_norm);
CREATE UNIQUE INDEX IF NOT EXISTS foods_fdc ON foods(fdc_id) WHERE fdc_id IS NOT NULL;

CREATE VIRTUAL TABLE IF NOT EXISTS foods_fts USING fts5(
    name, brand, content='foods', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS foods_ai AFTER INSERT ON foods BEGIN
    INSERT INTO foods_fts(rowid, name, brand) VALUES (new.id, new.name, coalesce(new.brand, ''));
END;
CREATE TRIGGER IF NOT EXISTS foods_ad AFTER DELETE ON foods BEGIN
    INSERT INTO foods_fts(foods_fts, rowid, name, brand) VALUES ('delete', old.id, old.name, coalesce(old.brand, ''));
END;
CREATE TRIGGER IF NOT EXISTS foods_au AFTER UPDATE OF name, brand ON foods BEGIN
    INSERT INTO foods_fts(foods_fts, rowid, name, brand) VALUES ('delete', old.id, old.name, coalesce(old.brand, ''));
    INSERT INTO foods_fts(rowid, name, brand) VALUES (new.id, new.name, coalesce(new.brand, ''));
END;

CREATE TABLE IF NOT EXISTS recipes (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'cooking',   -- cooking | done
    meals        INTEGER,
    notes        TEXT,
    based_on     INTEGER REFERENCES recipes(id) ON DELETE SET NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at  TEXT
);

CREATE TABLE IF NOT EXISTS recipe_items (
    id          INTEGER PRIMARY KEY,
    recipe_id   INTEGER NOT NULL REFERENCES recipes(id) ON DELETE CASCADE,
    food_id     INTEGER REFERENCES foods(id) ON DELETE RESTRICT,
    ocr_job_id  INTEGER REFERENCES ocr_jobs(id) ON DELETE SET NULL,  -- set while waiting on a label
    servings    REAL NOT NULL,
    added_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS recipe_items_recipe ON recipe_items(recipe_id);

CREATE TABLE IF NOT EXISTS ocr_jobs (
    id          INTEGER PRIMARY KEY,
    status      TEXT NOT NULL DEFAULT 'queued',   -- queued | running | done | failed | saved | dismissed
    image_path  TEXT NOT NULL,
    barcode     TEXT,
    recipe_id   INTEGER REFERENCES recipes(id) ON DELETE SET NULL,
    raw_text    TEXT,
    result_json TEXT,
    error       TEXT,
    food_id     INTEGER REFERENCES foods(id) ON DELETE SET NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT
);
"""


class Database:
    """Thin wrapper giving each thread its own connection."""

    def __init__(self, path):
        self.path = str(path)
        self._local = threading.local()
        with self.connect() as conn:
            conn.executescript(SCHEMA)

    def connect(self):
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @property
    def conn(self):
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self.connect()
            self._local.conn = conn
        return conn

    def query(self, sql, params=()):
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def one(self, sql, params=()):
        row = self.conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    def execute(self, sql, params=()):
        cur = self.conn.execute(sql, params)
        self.conn.commit()
        return cur
