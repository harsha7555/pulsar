# Pulsar Bot — CoinDCX Crypto Options (`CE` / `PE`) Multi-Bot System

Built in **Python 3.10+**, **Pulsar Bot** divides crypto options (`CE` / `PE`) decision-making across **5 specialized bots**, with **Pulsar Core** acting as the final decision-maker, scanning **BTC, ETH, and SOL** on CoinDCX, running in **Indian Standard Time (`Asia/Kolkata` / IST)** with a **strict 10-trade cap**, and sending **TradingView-style PNG notifications** to your Telegram **Group or Channel**.

![Pulsar Architecture Blueprint](docs/pulsar_architecture_blueprint.png)

---

## Multi-Bot Architecture

1. **`ScoutBot` (`pulsar/bots/scout_bot.py`)** — Scans `BTC`, `ETH`, `SOL` on CoinDCX; scores `ADX(14)`, `ATR%`, volume ratio, and live bid-ask spread; filters out choppy/illiquid coins.
2. **`AlphaBots` (`pulsar/bots/alpha_bots.py`)** — Four independent strategy bots vote `CE`, `PE`, or `WAIT` (`0–100%` confidence):
   - `MomentumAlpha`: EMA(9/21) + Supertrend(10,3) + IST-session VWAP
   - `USOverlapAlpha`: `14:00–18:00 IST` consolidation box + `18:00–23:30 IST` volume breakout
   - `LiquiditySweepAlpha`: Stop-hunt wick sweep + Bollinger Band + RSI reversal
   - `OIWallAlpha`: Key strike-wall resistance/support breakout with volume confirmation
3. **`ChainBot` (`pulsar/bots/chain_bot.py`)** — Picks the exact `CE` or `PE` strike (`ATM` or `OTM1`) and daily `17:30 IST` expiry (e.g., `BTC-25DEC26-49500-CE`) and tracks live premium repricing.
4. **`PulsarMasterBot` (`pulsar/bots/pulsar_core.py`)** — **Final Decision Maker**: requires AlphaBot consensus (`2+` bots agreeing, or `>= 88%` high-conviction override), prevents duplicate coin positions, and enforces **`max_trades_per_session = 10`**.
5. **`ExecReporterBot` (`pulsar/bots/exec_reporter_bot.py`)** — Tracks exact `HH:MM:SS IST` entry/exit timestamps, hold duration, SL/TP (`-25%` / `+50%`), and sends realistic PNG cards to your Telegram Group or Channel:
   - **Good Morning!** Session Start / Scheduled
   - **Pulsar CE/PE Signal Prompt** (with `Take` / `Skip` buttons)
   - **Trade Taken** (Coin, `CE`/`PE` Strike, Order Type, Price, `HH:MM:SS IST`, Candlestick Chart)
   - **Trade Closed** (Entry & Close `HH:MM:SS IST`, Hold Duration, Net PnL, Candlestick Chart)
   - **Max Allocation `10/10`** & **Session End Report**

---

## Project Files

```text
pulsar-bot/
├── .github/workflows/ci.yml              # GitHub Actions unittest workflow
├── .gitignore                            # Keeps config.local.json, DBs & runtime PNGs out of Git
├── config.example.json                   # Default universe, IST window, Pulsar rules, Telegram config
├── requirements.txt                      # Optional Pillow dependency for high-res PNG cards
├── docs/
│   └── pulsar_architecture_blueprint.png # Full system architecture diagram
├── pulsar/
│   ├── blueprint.py                      # Architecture diagram PNG generator
│   ├── clock.py                          # IST (UTC+05:30) window & exact duration helpers
│   ├── coindcx_feed.py                   # CoinDCX public REST client (no API key needed for scan)
│   ├── config.py                         # JSON config loader (no .env file required)
│   ├── indicators.py                     # EMA, ATR, ADX, RSI, Bollinger, Supertrend, VWAP
│   ├── png_card.py                       # TradingView-style 1200x820 PNG card renderer
│   ├── storage.py                        # SQLite persistence (sessions, positions, closed trades)
│   ├── telegram_notifier.py              # Telegram Group/Channel PNG uploader + command poller
│   ├── orchestrator.py                   # Wires all 5 bots on an IST schedule
│   ├── cli.py                            # CLI: live, scan, status, test-png
│   └── bots/
│       ├── scout_bot.py                  # Bot 1: Coin scanner & ranker
│       ├── chain_bot.py                  # Bot 2: CE/PE strike & expiry selector
│       ├── alpha_bots.py                 # Bot 3: 4 independent strategy voters
│       ├── pulsar_core.py                # Bot 4: Master decision-maker + 10-trade cap
│       └── exec_reporter_bot.py          # Bot 5: Execution tracker & PNG reporter
└── tests/
    ├── test_pulsar_core.py
    └── test_orchestrator_and_png.py
```

---

## Quick Setup (No `.env` Required)

```bash
pip install -r requirements.txt
cp config.example.json config.local.json
```

### Option A: Configure Telegram Group / Channel ID in `config.local.json`
1. Create a bot via `@BotFather` and copy your **Bot Token**.
2. Add the bot to your **Telegram Group** or **Telegram Channel** (as Admin with Post Messages permission).
3. Put your `bot_token` and `channel_id` (your Telegram Group ID or Channel ID, e.g. `-1001234567890`) into `config.local.json` (which is git-ignored so secrets never upload to GitHub).

### Option B: Pass Token & Group/Channel ID via CLI Flags
```bash
python3 -m pulsar.cli --bot-token "YOUR_TOKEN" --channel-id "-1001234567890" test-png --kind morning
```

---

## Running Pulsar Bot

```bash
# 1) Test PNG generation & Telegram delivery
python3 -m pulsar.cli test-png --kind buy

# 2) Run one live CoinDCX scan across BTC, ETH, SOL
python3 -m pulsar.cli scan

# 3) Start scheduled IST session (default 1 Lakh = 100000 INR capital, editable via --capital / --alloc)
python3 -m pulsar.cli live --start 12:50 --end 23:30 --capital 100000 --alloc 10000 --mode manual_confirm --max-trades 10

# 4) Or run interactive setup prompts (lets you edit IST start/end, capital, per-trade allocation, mode, max trades)
python3 -m pulsar.cli live --interactive
```

### Telegram Group / Channel Commands
- `/take <ID> [INR_PREMIUM]` / `/skip <ID>` — Confirm or skip a Pulsar signal (optional custom CoinDCX fill price)
- `/buy BTC CE [INR_PREMIUM]` / `/buy ETH PE` — Manually open a CE/PE trade (blocked after `10/10`)
- `/sell BTC [INR_PREMIUM]` — Manually exit open position
- `/status` — Send current equity & positions PNG
- `/close` — Square off open positions, send final PNG report, and stop
- `/stop` — Stop session cleanly

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
