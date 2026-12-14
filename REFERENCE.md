# holder_pump_alert — reverse-engineered clone

An independent reimplementation of the Telegram channel **t.me/holder_pump_alert**,
recovered from its public output. If the original author switches it off, yours keeps running.

```
🚀 Pump - IOST/USDT [Binance]
💰 Price: 0.000983 ➜ 0.001045 (+6.3%)
📊 Volume: 153108790 (+61 %)
Volume increased by 57717713 ⬆
Time: 3:35:33 AM 🕒

🔗 Pair on Binance.

$IOST #IOST
```

Everything below was **measured, not guessed**. See [`SPEC.md`](SPEC.md) for the full
evidence table (sample sizes and agreement percentages for every claim).

---

## 1. What the algorithm actually is

One HTTP request per symbol, once every ~74 seconds:

```
GET https://data-api.binance.vision/api/v3/klines?symbol={BASE}USDT&interval=15m&limit=2
    -> [ previousClosedCandle, currentRunningCandle ]

p0      = current.open            # open of the 15m candle that is still running
p1      = current.close           # == last traded price
pct     = (p1 - p0) / p0 * 100    # operator order matters, see below
vol     = current.volume          # BASE volume so far in the running candle
prevVol = previous.volume         # BASE volume of the last COMPLETED 15m candle
delta   = vol - prevVol
volPct  = delta / prevVol * 100   # JS: Infinity when prevVol == 0

FIRE IF   pct >= 6.0
  AND NOT already fired for (symbol, current.openTime)     # once per 15m candle
  AND NOT fired for this symbol within the last 3600 s     # 1 hour cooldown
```

That is the entire thing. Volume never gates anything — it is decoration.

### How each parameter was pinned down

| Parameter | Value | Evidence |
|---|---|---|
| Candle interval | **15m** | `p0` == open of the running 15m candle in **249/250 (99.6 %)** sampled alerts. 5m: 17.6 %, 30m: 59.2 %, 1h: 35.2 % |
| Threshold | **≥ 6.0 %** | minimum exact pct across all 3,040 alerts = **6.0000**; **zero** alerts below 5.99 % |
| Volume basis | **base** volume | `prevVol` == previous completed candle's base volume within ±1 in **249/250**; quote volume matched **0/250** |
| Volume is informational | — | **483** alerts fired with a *negative* volume change; **3** fired with `prevVol == 0` (printing `+Infinity %`) |
| Scan cycle | **~74 s** | re-alert gaps: 73 s ×66, 74 s ×123, 75 s ×101; **zero** gaps between 78 s and 2460 s |
| Per-candle dedup | yes | 2,412 candles → 1 alert, 314 → 2, **never 3+**; and in 136 events the price was *provably* still ≥ +6 % at the next scan with no re-alert |
| Per-symbol cooldown | **3600 s** | **zero** inter-event gaps between 120 s and 2460 s, then a hard onset at 3600 s (28 gaps in 3600–3659 s) |
| Universe | all 487 TRADING `*/USDT` spot pairs, **no filter** | 38 of 40 never-alerted large caps simply had **zero** qualifying 15m candles in 4.5 months |
| Implementation language | **Node.js** | `(+Infinity %)` (JS `x/0`) and half-up rounding (`6.25 → "6.3"`, where Python's `round()` gives `6.2`) |

The exact float operator order was recovered by brute force over 3,040 messages:

| formula | exact matches |
|---|---|
| `(p1 - p0) / p0 * 100` | **3040 / 3040 = 100.00 %** |
| `(p1 - p0) * 100 / p0` | 3039 (99.97 %) |
| `p1 * 100 / p0 - 100` | 3036 (99.87 %) |
| `(p1 / p0 - 1) * 100` | 3027 (99.57 %) |

## 2. Measured fidelity

| Test | Result |
|---|---|
| **Message format**, byte-for-byte vs 3,040 real posts | **95.56 %** as measured; **100 %** of the gap is one field that cannot be reconstructed from history (see note) |
| Price line (`p0 ➜ p1 (+x.x%)`) | **3040 / 3040 = 100 %** |
| Layout, line breaks, blank lines, `$SYM #SYM` footer | **3040 / 3040 = 100 %** |
| Bold-entity set (🚀 pair 💰 📊 ⬆ 🕒 🔗 base — nothing else bold) | **3040 / 3040 = 100 %** |
| Bybit-link variant selection | **1059 / 1059** — code intact, **disabled by your choice** (`include_bybit_link: false`) |
| `Time:` field (`en-US` 12-hour, UTC) | **3040 / 3040 = 100 %** |
| `volPct` where `prevVol ≥ 100 000` | **2443 / 2443 = 100 %** |
| **Detection rule** — of the channel's alerts, how many my rule explains | **1102 / 1108 = 99.46 %** (the 6 residuals are candle-boundary races at HH:00:00 / HH:45:00) |
| **Reproduction of the channel's own alerts** (4.5-month replay, decidable cases) | **98.34 %** (771 / 784) |
| **Weighted overall score** (0.35 format + 0.20 rule + 0.45 event agreement) | **96.04 %** — see `SPEC.md` |

Reproduce the numbers yourself:

```bash
python -m tools.verify_format        # message format fidelity
python -m tools.backtest --symbols 150
python -m tools.score --symbols 120  # overall score + disagreement breakdown
```

### The clone catches pumps the original misses

In the 4.5-month replay the clone fires 1266 alerts against the channel's 871
for the same symbols. 121 of the extras are **proven** misses by the original:
the candle closed above +6 % and stayed there for 2-13 minutes (several scan
cycles), yet the channel posted nothing. Examples, verified against raw candles:

```
AIGENSYN 2026-05-14 17:00  closed +93 %, above +90 % for all 15 minutes
GENIUS   2026-05-22 12:00  closed +44 %, +36..+44 % every single minute
AEVO     2026-08-01 16:15  closed +15 %, above +7 % from minute 3 onward
EPIC     2026-08-09 19:00  closed +23 %, above +7 % for 13 minutes
```

Skips concentrate on recently listed pairs (ALLO 37 %, DEXE 28 %, ACE 28 %,
EDEN 21 %, BANK 16 %), which points at a stale symbol universe plus per-pass
request failures on the original's side. Roughly **27 genuine pumps per month**
are silently dropped there and caught here. The remaining ~367 extras are
sub-2-minute spikes whose outcome depends on the exact 74 s sampling instant —
unknowable from outside the author's server, which is what the live A/B test
below resolves.

> **Note on the 4.44 %.** The only line that ever differs is
> `📊 Volume: N (±X %)`. To recompute `X` offline you only have the *rounded*
> integers the channel printed, so `delta/prevVol` loses precision when `prevVol`
> is small — bucketed by `prevVol` the match rate is 100 % (≥1e5), 90.9 % (<1e5),
> 28.3 % (<1e3), 0 % (<10). The live bot uses the raw float volumes from the API,
> so this term is exact in production. It is a limitation of the *test*, not the code.

### Known quirks faithfully reproduced
* `Volume increased by -27114644 ⬆` — the ⬆ arrow is printed even for a decrease.
* `(-47 %)` — a *space* before `%` on the volume line, but **no** space on the price line `(+6.3%)`.
* `(+Infinity %)` — when the previous candle had zero volume (JS division by zero).
* `(-0 %)` — sign taken before rounding, so tiny negatives render as `-0`.
* Prices print with trailing zeros stripped off the API **string** (`0.00000700` → `0.000007`,
  `2065.00000000` → `2065`), which is why sub-micro prices never turn into `2.6e-7`.
* The Bybit URL carries the original author's affiliate tags — **you asked for this line
  to be dropped, and it is off by default** (`include_bybit_link: false`). Flip it to `true`
  to restore it, optionally with your own `bybit_affiliate_id` / `bybit_group_id`.

### One thing the clone deliberately does *not* copy
The original alerts **twice** for ~11.5 % of events (314 of 2,726), always ~74 s apart,
and only for recently-listed pairs (`BANK, HEMI, EDEN, ERA, MIRA, ZBT, 0G, FF, ALLO, 币安人生…`).
That is a bug: its symbol list is `exchangeInfo pairs + an appended "new listings" list`,
so new tokens get scanned twice per pass with separate de-dup state.
It is off by default here; set `"emulate_duplicate_listings": true` for byte-identical behaviour.

---

## 3. Setup (10 minutes)

### 3.1 Create the bot and the channel
1. Telegram → **@BotFather** → `/newbot` → copy the **bot token**.
2. Create your own channel (public or private) → *Channel settings → Administrators →
   Add admin* → add your bot → enable **Post messages**.
3. Get the chat id:
   * public channel → `https://api.telegram.org/bot<TOKEN>/getUpdates` won't show it;
     instead forward any channel post to **@userinfobot**, or
   * easiest: post something in the channel, then open
     `https://api.telegram.org/bot<TOKEN>/getChat?chat_id=@yourchannelname`
     → the `id` field (channels look like `-1001234567890`).

### 3.2 Configure
```bash
cp config.example.json config.json      # or: python -m src.main --init-config
```
```json
{
  "bot_token": "123456:ABC-DEF...",
  "chat_ids": ["-1001234567890"],
  "dry_run": false,
  "mode": "fast",
  "cycle_seconds": 20,
  "threshold_pct": 6.0,
  "cooldown_seconds": 3600
}
```
`dry_run: true` prints alerts to the console instead of sending — use it first.

### 3.3 Run
```bash
pip install -r requirements.txt
python -m src.main --config config.json --once --dry-run   # single pass, print only
python -m src.main --config config.json                    # run for real
```

### 3.4 Verify against the original before you trust it
```bash
python -m tools.live_compare --config config.json --report-every 300
```
This runs the clone in dry-run **and** watches the original channel, matching alerts on
(base asset, 15m candle). Leave it for a day or two and read `data/ab_report.json`:

```
matched=…  clone_only=…  channel_only=…
AGREEMENT (Jaccard)      : …%
RECALL of channel alerts : …%
```
`channel_only` is the number that matters — those are alerts the original sent and your
clone did not. `clone_only` will usually be *higher* than zero because your clone samples
every 20 s while the original samples every 74 s, so you catch spikes it misses.

## 4. `mode`: faithful vs fast

| | `faithful` | `fast` (default) |
|---|---|---|
| pass | sequential, paced to ~74 s | concurrent (`workers`, default 20) |
| full-universe scan | ~74 s | **~3 s** |
| detection latency | up to 74 s | up to `cycle_seconds` (20 s) |
| API weight / minute | ~400 | ~1,500 (limit is 6,000) |
| output | matches the original's timing almost exactly | same events, earlier, plus spikes the original misses |

Use `faithful` when you want to mirror the original as closely as possible; `fast` when you
want the alerts. Switching modes does not change the message content at all.

## 5. Run it on your own PC

**Windows** — double-click `start.bat`. It creates `config.json` on first run,
installs the dependencies, and starts the scanner.
**Linux / macOS** — `chmod +x start.sh && ./start.sh`

```bash
python -m src.main --test-telegram      # sends one real test message to your channel
python -m src.main --once --dry-run     # single scan pass, prints instead of posting
python -m src.main --selftest           # checks the number formatting against Node.js
python -m src.main                      # run for real, continuously
```

### Keep it running 24/7

**Windows — Task Scheduler** (starts at boot, restarts on crash):

1. Task Scheduler → *Create Task* (not "Basic Task").
2. General → tick **Run whether user is logged on or not**.
3. Triggers → New → **At startup**.
4. Actions → New → Program: `C:\path\to\pump-alert-clone\start.bat`,
   *Start in*: that same folder.
5. Settings → tick **If the task fails, restart every 1 minute** (repeat up to 999 times).
6. Power plan: let the screen turn off, but **never let the PC sleep**.

**Linux — systemd:**

```bash
sudo cp deploy/pump-alert.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now pump-alert
journalctl -u pump-alert -f
```

**Docker:**

```bash
docker build -t pump-alert .
docker run -d --restart unless-stopped -v $PWD/config.json:/app/config.json -v $PWD/data:/app/data pump-alert
```

The machine only needs outbound HTTPS (Binance + Telegram). No inbound ports.

### Credentials

Put the bot token and channel id in `config.json`, or in a `.env` file next to it
(copy `.env.example`) — `.env` is git-ignored, which is safer:

```
PUMP_BOT_TOKEN=123456789:AA...
PUMP_CHAT_IDS=-1001234567890
PUMP_DRY_RUN=false
```

Precedence: real environment variables → `.env` → `config.json`.

## 6. Configuration

| Key | Default | Notes |
|---|---|---|
| `mode` | `fast` | `fast` = 20 s cycle; `faithful` = 74 s cycle (exactly what the original uses) |
| `cycle_seconds` | `20` | overrides `mode` if you edit it directly |
| `threshold_pct` | `6.0` | the original is hard-set to 6; change only for testing |
| `cooldown_seconds` | `3600` | minimum gap between two alerts for the same pair |
| `dry_run` | `true` | set `false` once the test message arrives |
| `include_bybit_link` | `false` | **off, as you requested.** Set `true` to restore the original's `Pair on Bybit.` line |
| `emulate_duplicate_listings` | `false` | reproduces the original's double-posting bug for newly listed pairs |
| `workers` / `timeout_seconds` / `retries` | `20 / 6 / 2` | network tuning |
| `state_file` / `log_file` | `data/state.json` / `logs/bot.log` | dedup memory + rotating log |

### Layout

```
start.bat / start.sh        launchers for your PC
config.example.json         template config
.env.example                template credentials
SPEC.md                     full reverse-engineering report with evidence
requirements.txt
src/
  config.py     config.json + env + .env
  jsnum.py      JS toFixed / Math.round / x÷0 emulation   <-- the fidelity core
  exchange.py   Binance REST with 6-host failover + rate limiting
  detector.py   the 15m/6% rule, per-candle dedup, 1h cooldown
  formatter.py  exact message layout (plain text + Telegram HTML)
  notifier.py   Telegram Bot API posting, dry-run mode
  main.py       scan loop + CLI
tools/
  verify_format.py  replays all 3040 archived messages through the formatter
  backtest.py       replays the trigger rule against archived candles
  simulate.py       simulates scan passes to measure precision/recall
  live_compare.py   runs beside the real channel and scores agreement
data/
  channel_history.jsonl  3040 archived messages (Apr-Sep 2026)
  bybit_seed.json        146 bases that existed on Bybit at archive time
scrape/scraper.py        harvester for t.me/s/<channel>
deploy/pump-alert.service  systemd unit
Dockerfile
```

## 7. Re-harvesting the channel

The channel is public, so no Telegram account or `api_id` is needed:

```bash
python scrape/scraper.py 3000 data/channel_history.jsonl     # ~35 s for 3,000 messages
python -m tools.verify_format
```

## 8. Tuning

| you want | change |
|---|---|
| more alerts | `threshold_pct` 6.0 → 4.0 |
| fewer repeats | raise `cooldown_seconds` |
| faster reaction | `mode: fast`, lower `cycle_seconds` |
| other quote | `quote_asset` (the original is hard-wired to USDT) |
| your own affiliate links | `bybit_affiliate_id`, `bybit_group_id` |
| no Bybit line at all | `include_bybit_link: false` |

## 9. Honest caveats

* This is a **notification** tool, not a trading signal. A "+6 % in the current 15m candle"
  alert fires *after* the move has already happened; by the time you read it, the candle may
  be closing. The harvested data shows the median alert sits at 66 % of the way through its
  candle, and 20 % of alerts have a **negative** volume change — i.e. the pump was already
  fading. Pump alerts on low-liquidity pairs are also trivially manufactured by a single
  large order, which makes them a favoured tool for exit liquidity. Size accordingly.
* The 99.46 % / 100 % figures measure **agreement with the original bot's output**, which is
  what you asked for. They are not a measure of whether acting on the alerts is profitable.
* Binance can change `klines` semantics or the mirror's availability at any time; the host
  fallback list is the mitigation.
* Scraping `t.me/s/…` is fine for a public channel at this volume (one request per 20
  messages), but be polite — the harvester is rate-limited and paginates.
