"""SQLite storage for invoices, seen payments, events and webhook deliveries."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS invoices (
    id TEXT PRIMARY KEY,
    diversifier_index INTEGER NOT NULL UNIQUE,
    address TEXT NOT NULL UNIQUE,
    amount_zat INTEGER NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    metadata TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    created_height INTEGER NOT NULL,
    status TEXT NOT NULL,
    seen_zat INTEGER NOT NULL DEFAULT 0,
    confirmed_zat INTEGER NOT NULL DEFAULT 0,
    paid_at REAL
);
CREATE TABLE IF NOT EXISTS payments (
    txid TEXT NOT NULL,
    outindex INTEGER NOT NULL,
    invoice_id TEXT NOT NULL REFERENCES invoices(id),
    amount_zat INTEGER NOT NULL,
    memo TEXT,
    height INTEGER,
    confirmations INTEGER NOT NULL,
    first_seen_at REAL NOT NULL,
    late INTEGER NOT NULL DEFAULT 0,
    gone INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (txid, outindex)
);
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    seq INTEGER NOT NULL UNIQUE,
    type TEXT NOT NULL,
    invoice_id TEXT,
    created_at REAL NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS endpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS deliveries (
    event_id TEXT NOT NULL REFERENCES events(id),
    endpoint_id INTEGER NOT NULL REFERENCES endpoints(id),
    status TEXT NOT NULL,           -- pending | delivered | failed
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL,
    last_error TEXT,
    delivered_at REAL,
    PRIMARY KEY (event_id, endpoint_id)
);
"""

OPEN_STATUSES = ("open", "partially_paid", "confirming")


@dataclass
class Invoice:
    id: str
    diversifier_index: int
    address: str
    amount_zat: int
    description: str
    metadata: dict
    created_at: float
    expires_at: float
    created_height: int
    status: str
    seen_zat: int
    confirmed_zat: int
    paid_at: float | None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Invoice":
        d = dict(row)
        d["metadata"] = json.loads(d["metadata"])
        return cls(**d)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


class Store:
    def __init__(self, path: str):
        self.path = path
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # ------------------------------------------------------------ meta / keys

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))

    def initialize(self) -> tuple[str, str]:
        """Create a fresh API key and webhook signing secret. Returns them once."""
        if self.get_meta("api_key_hash"):
            raise RuntimeError("this database is already initialized")
        api_key = "zk_" + secrets.token_urlsafe(24)
        webhook_secret = "whsec_" + secrets.token_urlsafe(32)
        self.set_meta("api_key_hash", hash_key(api_key))
        self.set_meta("webhook_secret", webhook_secret)
        # Diversifier index 0 is the account's default address; invoices start after it.
        self.set_meta("next_diversifier_index", "1000")
        return api_key, webhook_secret

    def check_api_key(self, key: str) -> bool:
        expected = self.get_meta("api_key_hash")
        return bool(expected) and secrets.compare_digest(expected, hash_key(key))

    def webhook_secret(self) -> str:
        secret = self.get_meta("webhook_secret")
        if not secret:
            raise RuntimeError("database not initialized: run `zechook init`")
        return secret

    def take_diversifier_index(self) -> int:
        with self.lock:
            idx = int(self.get_meta("next_diversifier_index", "1000"))
            self.set_meta("next_diversifier_index", str(idx + 1))
            return idx

    # ------------------------------------------------------------ invoices

    def add_invoice(self, inv: Invoice) -> None:
        with self.lock:
            self.db.execute(
                "INSERT INTO invoices VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    inv.id, inv.diversifier_index, inv.address, inv.amount_zat, inv.description,
                    json.dumps(inv.metadata), inv.created_at, inv.expires_at, inv.created_height,
                    inv.status, inv.seen_zat, inv.confirmed_zat, inv.paid_at,
                ),
            )

    def get_invoice(self, invoice_id: str) -> Invoice | None:
        row = self.db.execute("SELECT * FROM invoices WHERE id=?", (invoice_id,)).fetchone()
        return Invoice.from_row(row) if row else None

    def invoices(self, limit: int = 100) -> list[Invoice]:
        rows = self.db.execute("SELECT * FROM invoices ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [Invoice.from_row(r) for r in rows]

    def invoice_by_address(self) -> dict[str, Invoice]:
        rows = self.db.execute("SELECT * FROM invoices").fetchall()
        return {r["address"]: Invoice.from_row(r) for r in rows}

    def update_invoice(self, invoice_id: str, **fields) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.lock:
            self.db.execute(f"UPDATE invoices SET {cols} WHERE id=?", (*fields.values(), invoice_id))

    # ------------------------------------------------------------ payments

    def payments_for(self, invoice_id: str, include_gone: bool = False) -> list[sqlite3.Row]:
        q = "SELECT * FROM payments WHERE invoice_id=?" + ("" if include_gone else " AND gone=0")
        return self.db.execute(q + " ORDER BY first_seen_at", (invoice_id,)).fetchall()

    def upsert_payment(self, **p) -> bool:
        """Insert a newly seen output or refresh its confirmations. Returns True if new."""
        with self.lock:
            row = self.db.execute(
                "SELECT gone FROM payments WHERE txid=? AND outindex=?", (p["txid"], p["outindex"])
            ).fetchone()
            if row is None:
                self.db.execute(
                    "INSERT INTO payments(txid,outindex,invoice_id,amount_zat,memo,height,confirmations,"
                    "first_seen_at,late) VALUES (?,?,?,?,?,?,?,?,?)",
                    (p["txid"], p["outindex"], p["invoice_id"], p["amount_zat"], p["memo"], p["height"],
                     p["confirmations"], p["first_seen_at"], int(p.get("late", False))),
                )
                return True
            self.db.execute(
                "UPDATE payments SET confirmations=?, height=?, gone=0 WHERE txid=? AND outindex=?",
                (p["confirmations"], p["height"], p["txid"], p["outindex"]),
            )
            return bool(row["gone"])  # a payment that came back after a reorg counts as new

    def mark_payment_gone(self, txid: str, outindex: int) -> None:
        with self.lock:
            self.db.execute("UPDATE payments SET gone=1 WHERE txid=? AND outindex=?", (txid, outindex))

    # ------------------------------------------------------------ events

    def add_event(self, type_: str, invoice_id: str | None, data: dict, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        with self.lock:
            seq = (self.db.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM events").fetchone()[0])
            event = {
                "id": "evt_" + secrets.token_hex(12),
                "type": type_,
                "created": round(now, 3),
                "data": data,
            }
            self.db.execute(
                "INSERT INTO events VALUES (?,?,?,?,?,?)",
                (event["id"], seq, type_, invoice_id, event["created"], json.dumps(data)),
            )
            for ep in self.db.execute("SELECT id FROM endpoints").fetchall():
                self.db.execute(
                    "INSERT INTO deliveries(event_id, endpoint_id, status, next_attempt_at) VALUES (?,?,?,?)",
                    (event["id"], ep["id"], "pending", now),
                )
            return event

    def events(self, invoice_id: str | None = None, limit: int = 200) -> list[dict]:
        q = "SELECT * FROM events" + (" WHERE invoice_id=?" if invoice_id else "") + " ORDER BY seq LIMIT ?"
        args = (invoice_id, limit) if invoice_id else (limit,)
        return [
            {"id": r["id"], "type": r["type"], "created": r["created_at"], "data": json.loads(r["data"])}
            for r in self.db.execute(q, args).fetchall()
        ]

    def event(self, event_id: str) -> dict | None:
        r = self.db.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if not r:
            return None
        return {"id": r["id"], "type": r["type"], "created": r["created_at"], "data": json.loads(r["data"])}

    # ------------------------------------------------------------ endpoints / deliveries

    def add_endpoint(self, url: str) -> int:
        with self.lock:
            cur = self.db.execute("INSERT OR IGNORE INTO endpoints(url, created_at) VALUES (?, ?)", (url, time.time()))
            return cur.lastrowid

    def endpoints(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM endpoints ORDER BY id").fetchall()

    def due_deliveries(self, now: float) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT d.*, e.url FROM deliveries d JOIN endpoints e ON e.id = d.endpoint_id "
            "JOIN events ev ON ev.id = d.event_id "
            "WHERE d.status='pending' AND d.next_attempt_at <= ? ORDER BY ev.seq",
            (now,),
        ).fetchall()

    def update_delivery(self, event_id: str, endpoint_id: int, **fields) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.lock:
            self.db.execute(
                f"UPDATE deliveries SET {cols} WHERE event_id=? AND endpoint_id=?",
                (*fields.values(), event_id, endpoint_id),
            )

    def deliveries(self) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT d.*, e.url, ev.type FROM deliveries d JOIN endpoints e ON e.id=d.endpoint_id "
            "JOIN events ev ON ev.id=d.event_id ORDER BY ev.seq"
        ).fetchall()
