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
    max_spread_pct: float = 3.5
    min_oi_contracts: float = 0.0
    enable_greeks_on_candidate: bool = True
    max_spot_beta_exposure_pct: float = 150.0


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
    dynamic_allocation_enabled: bool = True
    min_allocation_pct_per_trade: float = 10.0
    max_allocation_pct_per_trade: float = 50.0
    strike_mode: str = "ATM"
    sl_pct: float = 20.0
    tp_pct: float = 30.0
    fee_pct: float = 0.10
    gst_on_fee_pct: float = 18.0
    post_sl_cooldown_sec: float = 900.0
    max_hold_sec: float = 5400.0
    trail_start_pct: float = 18.0
    trail_lock_pct: float = 5.0

    def compute_trade_allocation(
        self,
        available_capital_inr: float,
        confidence: float,
        consensus_votes: int = 1,
    ) -> float:
        if available_capital_inr <= 0:
            return 0.0
        hard_cap = available_capital_inr * (self.max_allocation_pct_per_trade / 100.0)
        if not self.dynamic_allocation_enabled:
            return round(min(self.allocation_per_trade_inr, hard_cap), 2)

        floor_conf = float(self.min_confidence)
        ceil_conf = float(max(self.single_bot_override_confidence, self.min_confidence + 1))
        ratio = max(0.0, min(1.0, (confidence - floor_conf) / (ceil_conf - floor_conf)))
        if consensus_votes > self.min_consensus_votes:
            ratio = min(1.0, ratio + 0.15)

        alloc_pct = self.min_allocation_pct_per_trade + ratio * (
            self.max_allocation_pct_per_trade - self.min_allocation_pct_per_trade
        )
        return round(min(available_capital_inr * (alloc_pct / 100.0), hard_cap), 2)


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
    chat_id: str = ""
    group_id: str = ""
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
        if not (0 < self.pulsar.min_allocation_pct_per_trade <= self.pulsar.max_allocation_pct_per_trade <= 50.0):
            raise ValueError("allocation percentages must satisfy 0 < min <= max <= 50.0")
        if not self.universe.coins:
            raise ValueError("universe.coins cannot be empty")

    @classmethod
    def load(cls, config_path: str | Path | None = None) -> "PulsarConfig":
        cfg = cls()
        if config_path and Path(config_path).exists():
            raw = json.loads(Path(config_path).read_text(encoding="utf-8"))
            cfg = cls.from_dict(raw)

        cfg.telegram.bot_token = os.getenv("TELEGRAM_BOT_TOKEN", cfg.telegram.bot_token).strip()
        cfg.telegram.chat_id = os.getenv("TELEGRAM_CHAT_ID", cfg.telegram.chat_id).strip()
        cfg.telegram.group_id = os.getenv("TELEGRAM_GROUP_ID", cfg.telegram.group_id).strip()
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
