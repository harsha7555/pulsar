"""Bot 2: ChainBot — Selects CoinDCX CE/PE strike, expiry, Greeks, and OI summary."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from ..clock import IST, now_ist

STRIKE_STEPS = {
    "BTC": 500.0,
    "ETH": 50.0,
    "SOL": 2.0,
}


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def black_scholes_price(
    spot: float,
    strike: float,
    t_years: float,
    iv: float,
    option_type: str,
    r: float = 0.0,
) -> float:
    if t_years <= 1e-6:
        if option_type == "CE":
            return max(0.01, spot - strike)
        return max(0.01, strike - spot)
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r + 0.5 * iv * iv) * t_years) / (iv * sqrt_t)
    d2 = d1 - iv * sqrt_t
    if option_type == "CE":
        val = spot * _norm_cdf(d1) - strike * math.exp(-r * t_years) * _norm_cdf(d2)
    else:
        val = strike * math.exp(-r * t_years) * _norm_cdf(-d2) - spot * _norm_cdf(-d1)
    return max(0.01, val)


def compute_greeks(
    spot: float,
    strike: float,
    t_years: float,
    iv: float,
    option_type: str,
    r: float = 0.0,
) -> dict[str, float]:
    opt = option_type.upper()
    if spot <= 0 or strike <= 0 or iv <= 0 or t_years <= 1e-6:
        delta = 1.0 if opt == "CE" else -1.0
        return {"delta": delta, "gamma": 0.0, "theta_day": 0.0, "vega": 0.0}
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r + 0.5 * iv * iv) * t_years) / (iv * sqrt_t)
    d2 = d1 - iv * sqrt_t
    pdf = _norm_pdf(d1)
    gamma = pdf / (spot * iv * sqrt_t)
    vega = spot * pdf * sqrt_t / 100.0
    if opt == "CE":
        delta = _norm_cdf(d1)
        theta_yr = -(spot * pdf * iv) / (2.0 * sqrt_t)
    else:
        delta = _norm_cdf(d1) - 1.0
        theta_yr = -(spot * pdf * iv) / (2.0 * sqrt_t)
    return {
        "delta": round(delta, 4),
        "gamma": round(gamma, 6),
        "theta_day": round(theta_yr / 365.0, 4),
        "vega": round(vega, 4),
    }


def summarize_oi_chart(chain_rows: list[dict[str, Any]], spot_usd: float) -> dict[str, Any]:
    call_oi = 0.0
    put_oi = 0.0
    call_wall = None
    put_wall = None
    max_call_oi = -1.0
    max_put_oi = -1.0

    for row in chain_rows or []:
        side = str(row.get("side") or row.get("option_type") or "").upper()
        oi = float(row.get("oi") or 0.0)
        strike = float(row.get("strike") or 0.0)
        if side == "CE":
            call_oi += oi
            if oi > max_call_oi and strike > 0:
                max_call_oi = oi
                call_wall = strike
        elif side == "PE":
            put_oi += oi
            if oi > max_put_oi and strike > 0:
                max_put_oi = oi
                put_wall = strike

    pcr = round(put_oi / call_oi, 3) if call_oi > 0 else None
    regime = "balanced"
    if pcr is not None:
        if pcr >= 1.2:
            regime = "put_heavy_support"
        elif pcr <= 0.7:
            regime = "call_heavy_resistance"
    return {
        "spot_usd": spot_usd,
        "call_oi": call_oi,
        "put_oi": put_oi,
        "pcr": pcr,
        "call_wall_strike": call_wall,
        "put_wall_strike": put_wall,
        "oi_regime": regime,
    }


@dataclass(frozen=True)
class OptionContract:
    """Concrete CoinDCX Options contract specification."""

    coin: str
    option_type: str
    strike: float
    expiry_ist: datetime
    expiry_tag: str
    contract_symbol: str
    iv: float
    premium_usd: float
    premium_inr: float
    bid_usd: float = 0.0
    ask_usd: float = 0.0
    mark_usd: float = 0.0
    lot_size: float = 1.0
    quote_currency: str = "USD"
    spread_pct: float = 0.0
    delta: float = 0.0
    gamma: float = 0.0
    theta_day: float = 0.0
    vega: float = 0.0
    spot_beta_ratio: float = 0.0


class ChainBot:
    """Maps directional CE/PE intent into a CoinDCX Options strike, Greeks, and quote bounds."""

    def __init__(self, strike_mode: str = "ATM") -> None:
        mode = strike_mode if isinstance(strike_mode, str) else str(getattr(strike_mode, "strike_mode", "ATM") or "ATM")
        self.strike_mode = mode.upper() if mode.upper() in ("ATM", "OTM1") else "ATM"

    def next_expiry_ist(self, ref: datetime | None = None) -> datetime:
        now = (ref or now_ist()).astimezone(IST)
        exp = now.replace(hour=17, minute=30, second=0, microsecond=0)
        if now >= exp:
            exp += timedelta(days=1)
        return exp

    def select_contract(
        self,
        coin: str,
        option_type: str,
        spot_usd: float,
        atr_pct: float,
        usd_inr_rate: float,
        ref: datetime | None = None,
        live_bid_usd: float | None = None,
        live_ask_usd: float | None = None,
        live_mark_usd: float | None = None,
        lot_size: float = 1.0,
    ) -> OptionContract:
        c = coin.upper()
        opt = option_type.upper()
        step = STRIKE_STEPS.get(c, 50.0)

        atm = round(spot_usd / step) * step
        if self.strike_mode == "OTM1":
            strike = atm + step if opt == "CE" else max(step, atm - step)
        else:
            strike = atm

        expiry_dt = self.next_expiry_ist(ref)
        expiry_tag = expiry_dt.strftime("%d%b%y").upper()
        symbol = f"{c}-{expiry_tag}-{int(strike) if strike >= 10 else strike}-{opt}"

        iv = min(1.40, max(0.40, (atr_pct / 100.0) * math.sqrt(96.0 * 365.0)))
        model_prem_usd = self.reprice_usd(spot_usd, strike, expiry_dt, iv, opt, ref)
        mark_usd = float(live_mark_usd) if (live_mark_usd and live_mark_usd > 0) else model_prem_usd
        prem_usd = mark_usd
        prem_inr = prem_usd * usd_inr_rate

        now = (ref or now_ist()).astimezone(IST)
        t_years = max(60.0, (expiry_dt - now).total_seconds()) / (365.0 * 24.0 * 3600.0)
        greeks = compute_greeks(spot_usd, strike, t_years, iv, opt)

        bid_usd = float(live_bid_usd) if live_bid_usd and live_bid_usd > 0 else round(prem_usd * 0.99, 2)
        ask_usd = float(live_ask_usd) if live_ask_usd and live_ask_usd > 0 else round(prem_usd * 1.01, 2)
        mid = (bid_usd + ask_usd) / 2.0 if (bid_usd + ask_usd) > 0 else prem_usd
        spread_pct = round(max(0.0, (ask_usd - bid_usd) / mid * 100.0), 2) if mid > 0 else 0.0
        beta_ratio = round(abs(greeks["delta"]) * (spot_usd / max(prem_usd, 0.01)), 3)

        return OptionContract(
            coin=c,
            option_type=opt,
            strike=strike,
            expiry_ist=expiry_dt,
            expiry_tag=expiry_tag,
            contract_symbol=symbol,
            iv=round(iv, 4),
            premium_usd=round(prem_usd, 2),
            premium_inr=round(prem_inr, 2),
            bid_usd=bid_usd,
            ask_usd=ask_usd,
            mark_usd=round(mark_usd, 2),
            lot_size=float(lot_size or 1.0),
            quote_currency="USD",
            spread_pct=spread_pct,
            delta=greeks["delta"],
            gamma=greeks["gamma"],
            theta_day=greeks["theta_day"],
            vega=greeks["vega"],
            spot_beta_ratio=beta_ratio,
        )

    def reprice_usd(
        self,
        spot_usd: float,
        strike: float,
        expiry_dt: datetime,
        iv: float,
        option_type: str,
        ref: datetime | None = None,
    ) -> float:
        now = (ref or now_ist()).astimezone(IST)
        secs = max(60.0, (expiry_dt - now).total_seconds())
        t_years = secs / (365.0 * 24.0 * 3600.0)
        return black_scholes_price(spot_usd, strike, t_years, iv, option_type)
