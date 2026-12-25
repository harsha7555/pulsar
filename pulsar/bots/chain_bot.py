"""Bot 2: ChainBot — Selects CoinDCX CE/PE strike, expiry, and models live option premium."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..clock import IST, now_ist

STRIKE_STEPS = {
    "BTC": 500.0,
    "ETH": 50.0,
    "SOL": 2.0,
}


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def black_scholes_price(
    spot: float,
    strike: float,
    t_years: float,
    iv: float,
    option_type: str,
    r: float = 0.0,
) -> float:
    """Black-Scholes option fair premium in quote currency (USD)."""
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


@dataclass(frozen=True)
class OptionContract:
    """Concrete CoinDCX Options contract specification."""

    coin: str
    option_type: str      # "CE" or "PE"
    strike: float
    expiry_ist: datetime
    expiry_tag: str       # e.g. 25DEC26
    contract_symbol: str  # e.g. BTC-25DEC26-90000-CE
    iv: float
    premium_usd: float
    premium_inr: float


class ChainBot:
    """Maps directional CE/PE intent into a CoinDCX Options strike and live premium estimate."""

    def __init__(self, strike_mode: str = "ATM") -> None:
        self.strike_mode = strike_mode

    def next_expiry_ist(self, ref: datetime | None = None) -> datetime:
        """CoinDCX daily crypto options roll over at 17:30 IST (12:00 UTC)."""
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

        # Estimate annualized IV from recent ATR % (bounded sensibly 40% - 140%)
        iv = min(1.40, max(0.40, (atr_pct / 100.0) * math.sqrt(96.0 * 365.0)))
        prem_usd = self.reprice_usd(spot_usd, strike, expiry_dt, iv, opt, ref)
        prem_inr = prem_usd * usd_inr_rate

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
