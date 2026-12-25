"""Configuration models and JSON/.env loader for Pulsar Bot."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

VALID_MODES = ("manual_confirm", "auto", "manual_only")
VALID_END_ACTIONS = ("hold", "square_off")
VALID_STRIKE_MODES = ("ATM", "OTM1")


@dataclass
class UniverseConfig:
    coins: list[str] = field(default_factory=lambda: ["BTC", "ETH", "SOL"])
    quote: str = "USDT"
    timeframe: str = "15m"
    poll_interval_sec: int = 5
    candle_lookback: int = 160
    usd_inr_rate: float = 85.5


@dataclass
class SessionConfig:
    timezone: str = "Asia/Kolkata"
    start_time_ist: str = "09:00"
    end_time_ist: str = "23:30"
    end_action: str = "hold"
    status_interval_min: int = 60


@dataclass
class DecisionConfig:
    mode: str = "manual_confirm"
    confirm_timeout_sec: int = 180
    min_consensus_votes: int = 2
    min_confidence: int = 65
    single_bot_override_confidence: int = 88
    max_trades_per_session: int = 10
    max_open_positions: int = 3
    initial_capital_inr: float = 100_000.0
    allocation_per_trade_inr: float = 10_000.0
    strike_mode: str = "ATM"
    sl_pct: float = 25.0
    tp_pct: float = 50.0
    fee_pct: float = 0.10
    gst_on_fee_pct: float = 18.0


@dataclass
class AlphaConfig:
    enabled: list[str] = field(
        default_factory=lambda: [
            "momentum_ema_supertrend_vwap",
            "us_overlap_breakout",
            "liquidity_sweep_rsi",
            "oi_wall_breakout",
        ]
    )
    us_box_start_ist: str = "14:00"
    us_box_end_ist: str = "18:00"
    us_trade_end_ist: str = "23:30"


@dataclass
class TelegramConfig:
    enabled: bool = True
    bot_token: str = ""
    channel_id: str = ""
    admin_user_id: str = ""


@dataclass
class StorageConfig:
    db_path: str = "data/pulsar.db"
    png_dir: str = "data/cards"


@dataclass
class PulsarConfig:
    universe: UniverseConfig = field(default_factory=UniverseConfig)
    session: SessionConfig = field(default_factory=SessionConfig)
    pulsar: DecisionConfig = field(default_factory=DecisionConfig)
    alphas: AlphaConfig = field(default_factory=AlphaConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)

    def validate(self) -> None:
        if self.pulsar.mode not in VALID_MODES:
            raise ValueError(f"pulsar.mode must be one of {VALID_MODES}")
        if self.session.end_action not in VALID_END_ACTIONS:
            raise ValueError(f"session.end_action must be one of {VALID_END_ACTIONS}")
        if self.pulsar.strike_mode not in VALID_STRIKE_MODES:
            raise ValueError(f"pulsar.strike_mode must be one of {VALID_STRIKE_MODES}")
        if self.pulsar.max_trades_per_session < 1:
            raise ValueError("pulsar.max_trades_per_session must be >= 1")
        if self.pulsar.initial_capital_inr <= 0 or self.pulsar.allocation_per_trade_inr <= 0:
            raise ValueError("initial_capital_inr and allocation_per_trade_inr must be > 0")
        if not self.universe.coins:
            raise ValueError("universe.coins cannot be empty")

    @classmethod
    def load(cls, config_path: str | Path | None = None) -> "PulsarConfig":
        """Load defaults, overlay JSON config if present, then optional OS env overrides."""
        cfg = cls()
        if config_path and Path(config_path).exists():
            raw = json.loads(Path(config_path).read_text(encoding="utf-8"))
            cfg = cls.from_dict(raw)

        cfg.telegram.bot_token = os.getenv("TELEGRAM_BOT_TOKEN", cfg.telegram.bot_token).strip()
        cfg.telegram.channel_id = os.getenv("TELEGRAM_CHANNEL_ID", cfg.telegram.channel_id).strip()
        cfg.telegram.admin_user_id = os.getenv("TELEGRAM_ADMIN_USER_ID", cfg.telegram.admin_user_id).strip()
        cfg.validate()
        return cfg

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "PulsarConfig":
        return cls(
            universe=UniverseConfig(**raw.get("universe", {})),
            session=SessionConfig(**raw.get("session", {})),
            pulsar=DecisionConfig(**raw.get("pulsar", {})),
            alphas=AlphaConfig(**raw.get("alphas", {})),
            telegram=TelegramConfig(**raw.get("telegram", {})),
            storage=StorageConfig(**raw.get("storage", {})),
        )
