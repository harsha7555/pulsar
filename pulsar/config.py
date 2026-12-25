"""Configuration models and JSON/.env loader for Pulsar Bot v2.0 - Auto Trading with CoinDCX Integration."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

VALID_MODES = ("auto", "manual_confirm", "manual_only")
VALID_END_ACTIONS = ("hold", "square_off")
VALID_STRIKE_MODES = ("ATM", "OTM")


@dataclass
class UniverseConfig:
    """Universe of coins to trade."""
    coins: list[str] = field(default_factory=lambda: ["BTC", "ETH", "SOL"])
    quote: str = "USDT"
    timeframe: str = "15m"
    poll_interval_sec: int = 5
    candle_lookback: int = 160
    usd_inr_rate: float = 85.5


@dataclass
class SessionConfig:
    """Session timing and behavior."""
    timezone: str = "Asia/Kolkata"
    start_time_ist: str = "09:00"
    end_time_ist: str = "23:30"
    end_action: str = "square_off"  # Close positions at session end
    status_interval_min: int = 30


@dataclass
class DecisionConfig:
    """Trading decision parameters."""
    mode: str = "auto"  # "auto" | "manual_confirm" | "manual_only"
    confirm_timeout_sec: int = 300  # 5 min for any edge cases
    min_consensus_votes: int = 2
    min_confidence: int = 65
    single_bot_override_confidence: int = 88
    max_trades_per_session: int = 10
    max_open_positions: int = 3
    min_allocation_inr: int = 10_000
    max_allocation_inr: int = 40_000
    initial_capital_inr: float = 100_000.0
    allocation_per_trade_inr: float = 10_000.0
    strike_mode: str = "ATM"
    sl_pct: float = 25.0  # Stop-loss percentage
    tp_pct: float = 50.0  # Take-profit percentage
    fee_pct: float = 0.10  # Base fee percentage
    gst_on_fee_pct: float = 18.0  # GST on fees
    coindcx_api_key: str = ""  # NEW: CoinDCX API key
    coindcx_api_secret: str = ""  # NEW: CoinDCX API secret


@dataclass
class AlphaConfig:
    """Alpha bot configuration."""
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
    """Telegram notification configuration."""
    enabled: bool = True
    bot_token: str = ""
    channel_id: str = ""
    admin_user_id: str = ""


@dataclass
class NewsConfig:
    """News configuration."""
    sources: list[str] = field(default_factory=lambda: ["coindcx", "rss"])
    fetch_hours_ist: list[str] = field(default_factory=lambda: ["09:00-12:00", "14:00-18:00", "20:00-23:30"])
    neutral_means_no_trade: bool = True  # Neutral news = no trade changes
    positive_buy_ce: bool = True  # Positive news → buy CE options
    negative_square_off_25sl: bool = True  # Negative news → 25% stop-loss


@dataclass
class StorageConfig:
    """Storage configuration."""
    db_path: str = "data/pulsar_v2.db"
    png_dir: str = "data/cards_v2"


@dataclass
class PulsarConfig:
    """Main Pulsar configuration container."""
    universe: UniverseConfig = field(default_factory=UniverseConfig)
    session: SessionConfig = field(default_factory=SessionConfig)
    pulsar: DecisionConfig = field(default_factory=DecisionConfig)
    alphas: AlphaConfig = field(default_factory=AlphaConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    news: NewsConfig = field(default_factory=NewsConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)

    def validate(self) -> None:
        """Validate configuration parameters."""
        if self.pulsar.mode not in VALID_MODES:
            raise ValueError(f"pulsar.mode must be one of {VALID_MODES}")
        if self.session.end_action not in VALID_END_ACTIONS:
            raise ValueError(f"session.end_action must be one of {VALID_END_ACTIONS}")
        if self.pulsar.strike_mode not in ("ATM", "OTM"):
            raise ValueError("pulsar.strike_mode must be one of ATM, OTM")
        if self.pulsar.min_allocation_inr < 1000:
            raise ValueError("min_allocation_inr must be >= 1000")
        if self.pulsar.max_allocation_inr < self.pulsar.min_allocation_inr:
            raise ValueError("max_allocation_inr must be >= min_allocation_inr")
        if self.pulsar.max_trades_per_session < 1:
            raise ValueError("pulsar.max_trades_per_session must be >= 1")
        if self.pulsar.daily_loss_limit_pct <= 0 or self.pulsar.daily_loss_limit_pct > 100:
            raise ValueError("daily_loss_limit_pct must be between 0 and 100")
        if self.pulsar.target_profit_pct <= 0 or self.pulsar.target_profit_pct > 100:
            raise ValueError("target_profit_pct must be between 0 and 100")
        if not self.news.fetch_hours_ist:
            raise ValueError("news.fetch_hours_ist cannot be empty")

    @classmethod
    def load(cls, config_path: str | Path | None = None) -> "PulsarConfig":
        """Load defaults, overlay JSON config if present, then optional env overrides."""
        cfg = cls()
        if config_path and Path(config_path).exists():
            raw = json.loads(Path(config_path).read_text(encoding="utf-8"))
            cfg = cls.from_dict(raw)

        # Override with environment variables
        cfg.telegram.bot_token = os.getenv(
            "TELEGRAM_BOT_TOKEN", cfg.telegram.bot_token
        ).strip()
        cfg.telegram.channel_id = os.getenv(
            "TELEGRAM_CHANNEL_ID", cfg.telegram.channel_id
        ).strip()
        cfg.telegram.admin_user_id = os.getenv(
            "TELEGRAM_ADMIN_USER_ID", cfg.telegram.admin_user_id
        ).strip()
        # NEW: CoinDCX API credentials
        cfg.coindcx_api_key = os.getenv("COINDCX_API_KEY", "").strip()
        cfg.coindcx_api_secret = os.getenv("COINDCX_API_SECRET", "").strip()
        # For auto mode, confirm_timeout is just a safeguard
        cfg.telegram.enabled = os.getenv("TELEGRAM_ENABLED", "true").lower() != "false"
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
