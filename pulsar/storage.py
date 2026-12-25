"""SQLite persistence for Pulsar Bot sessions, CE/PE positions, closed trades, and equity."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any


class PulsarStorage:
    """Thread-safe SQLite store for Pulsar multi-bot state."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                started_ist TEXT NOT NULL,
                planned_end_ist TEXT NOT NULL,
                ended_ist TEXT,
                mode TEXT NOT NULL,
                initial_capital_inr REAL NOT NULL,
                cash_inr REAL NOT NULL,
                trades_taken INTEGER NOT NULL DEFAULT 0,
                max_trades INTEGER NOT NULL DEFAULT 10,
                total_fees_inr REAL NOT NULL DEFAULT 0.0,
                status TEXT NOT NULL DEFAULT 'ACTIVE'
            );

            CREATE TABLE IF NOT EXISTS option_positions (
                coin TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                contract_symbol TEXT NOT NULL,
                option_type TEXT NOT NULL,
                strike REAL NOT NULL,
                qty REAL NOT NULL,
                entry_premium_inr REAL NOT NULL,
                sl_premium_inr REAL NOT NULL,
                tp_premium_inr REAL NOT NULL,
                opened_ist TEXT NOT NULL,
                reason TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS option_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                coin TEXT NOT NULL,
                contract_symbol TEXT NOT NULL,
                option_type TEXT NOT NULL,
                qty REAL NOT NULL,
                entry_premium_inr REAL NOT NULL,
                exit_premium_inr REAL NOT NULL,
                fees_inr REAL NOT NULL,
                net_pnl_inr REAL NOT NULL,
                opened_ist TEXT NOT NULL,
                closed_ist TEXT NOT NULL,
                duration_str TEXT NOT NULL,
                exit_reason TEXT NOT NULL
            );
            """
        )
        self.conn.commit()

    def upsert_session(self, data: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO sessions (
                session_id, started_ist, planned_end_ist, ended_ist, mode,
                initial_capital_inr, cash_inr, trades_taken, max_trades, total_fees_inr, status
            ) VALUES (
                :session_id, :started_ist, :planned_end_ist, :ended_ist, :mode,
                :initial_capital_inr, :cash_inr, :trades_taken, :max_trades, :total_fees_inr, :status
            )
            ON CONFLICT(session_id) DO UPDATE SET
                ended_ist=excluded.ended_ist,
                cash_inr=excluded.cash_inr,
                trades_taken=excluded.trades_taken,
                total_fees_inr=excluded.total_fees_inr,
                status=excluded.status
            """,
            data,
        )
        self.conn.commit()

    def upsert_position(self, data: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO option_positions (
                coin, session_id, contract_symbol, option_type, strike, qty,
                entry_premium_inr, sl_premium_inr, tp_premium_inr, opened_ist, reason
            ) VALUES (
                :coin, :session_id, :contract_symbol, :option_type, :strike, :qty,
                :entry_premium_inr, :sl_premium_inr, :tp_premium_inr, :opened_ist, :reason
            )
            ON CONFLICT(coin) DO UPDATE SET
                qty=excluded.qty,
                entry_premium_inr=excluded.entry_premium_inr,
                sl_premium_inr=excluded.sl_premium_inr,
                tp_premium_inr=excluded.tp_premium_inr
            """,
            data,
        )
        self.conn.commit()

    def delete_position(self, coin: str) -> None:
        self.conn.execute("DELETE FROM option_positions WHERE coin = ?", (coin,))
        self.conn.commit()

    def insert_trade(self, data: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO option_trades (
                session_id, coin, contract_symbol, option_type, qty,
                entry_premium_inr, exit_premium_inr, fees_inr, net_pnl_inr,
                opened_ist, closed_ist, duration_str, exit_reason
            ) VALUES (
                :session_id, :coin, :contract_symbol, :option_type, :qty,
                :entry_premium_inr, :exit_premium_inr, :fees_inr, :net_pnl_inr,
                :opened_ist, :closed_ist, :duration_str, :exit_reason
            )
            """,
            data,
        )
        self.conn.commit()

    def get_latest_session(self) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM sessions ORDER BY started_ist DESC LIMIT 1").fetchone()
        return dict(row) if row else None

    def get_open_positions(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM option_positions").fetchall()]

    def get_session_trades(self, session_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM option_trades WHERE session_id = ? ORDER BY id ASC", (session_id,)).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        self.conn.close()
