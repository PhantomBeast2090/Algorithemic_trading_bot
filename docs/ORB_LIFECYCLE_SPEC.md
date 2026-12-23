# Opening Range Breakout (ORB) Lifecycle Specification

**Module:** `strategies/opening_range_breakout.py` (`OpeningRangeBreakoutStrategy`, `OrbState`)  
**Default Window:** First `3` five-minute candles of the NSE session (`09:15–09:30 IST`)

---

## 1. Explicit Lifecycle States (`OrbState`)

| State | Meaning | Permitted Entry Signal? |
|---|---|---|
| `INITIALISING` | Strategy freshly constructed/reset prior to seeing any candle for the current session | No |
| `OPENING_RANGE_BUILDING` | Collecting candles `1 .. opening_candles` to establish `or_high` / `or_low` | No (`OPENING_RANGE_NOT_READY`) |
| `READY` | Opening range complete; waiting for a valid live breakout above `breakout_level` | Yes, unless `historical_breakout_seen=True` |
| `BREAKOUT_DETECTED` | Transient state entered when a live close breaches `breakout_level` cleanly | Transitions immediately to `ENTRY_PENDING` |
| `ENTRY_PENDING` | `ENTER_LONG` emitted; awaiting engine risk validation + broker fill confirmation | No (`ENTRY_PENDING`) |
| `IN_POSITION` | Confirmed via `on_entry_confirmed()` (or `sync_position_state`); monitoring OR low protective exit | No (`IN_POSITION_HOLDING`) |
| `TRADED_TODAY` | Position closed after actual entry (or synced as traded today); one-trade-per-day cap enforced | No (`DAILY_TRADE_LIMIT_REACHED`) |
| `SESSION_CLOSED` | EOD square-off window reached (`on_session_closed()`); blocks further entries until next IST date | No (`SESSION_CLOSED`) |

---

## 2. State Transitions

1. **New IST Session Date (`candle_date != _session`):** Any state resets cleanly to `OPENING_RANGE_BUILDING` with `_in_position=False`, `_traded_today=False`, and `_historical_breakout_seen=False`.
2. **Historical Warmup (`on_historical_candle` / `prepare_history`):**
   - Candles `1 .. opening_candles` build `or_high` and `or_low`, transitioning `OPENING_RANGE_BUILDING -> READY`.
   - Subsequent historical candles check whether `candle.close > breakout_level`. If so, `historical_breakout_seen` becomes `True`, **while state remains `READY`**, `_in_position` stays `False`, and `_traded_today` stays `False`.
   - Historical warmup **never** transitions to `BREAKOUT_DETECTED`, `ENTRY_PENDING`, `IN_POSITION`, or `TRADED_TODAY`.
3. **Live Breakout & Order Settlement (`LIVE` mode):**
   - `READY` + no `historical_breakout_seen` + `close > breakout_level` → `BREAKOUT_DETECTED -> ENTRY_PENDING` (`ENTER_LONG`).
   - Fill confirmed (`on_entry_confirmed`) → `IN_POSITION` (`_in_position=True`, `_traded_today=True`).
   - Risk/cash/broker rejection (`on_position_closed(was_rejected=True)`) → `ENTRY_PENDING -> READY` (`_in_position=False`, `_traded_today=False`) so a valid rejected signal does not burn the day's trade allowance.
   - Protective exit (`close < or_low`) or engine stop/EOD (`on_position_closed(was_rejected=False)`) → `TRADED_TODAY` (`_in_position=False`, `_traded_today=True`).
4. **Mid-Session Startup Late-Entry Rule:**
   - If the engine starts mid-session and `prepare_history()` establishes that a breakout already occurred during morning warmup (`historical_breakout_seen=True`) while `Portfolio` has zero open positions, live candles emit `HOLD` with `reason="BREAKOUT_ALREADY_OCCURRED_BEFORE_STARTUP"`.
   - This distinguishes a **missed pre-startup market move** from an **executed trade** (`_traded_today` stays `False`), preventing stale mid-day chases several hours after the morning breakout without fabricating a new entry rule.
   - Conversely, symbols whose opening range has *not* yet broken prior to startup remain cleanly in `READY` (`historical_breakout_seen=False`) and can legitimately fire `ENTER_LONG` when they break out live.

---

## 3. Observability Reason Codes
- `OPENING_RANGE_NOT_READY`
- `OPENING_RANGE_READY`
- `PRICE_BELOW_BREAKOUT_LEVEL`
- `BREAKOUT_ALREADY_OCCURRED_BEFORE_STARTUP`
- `ENTRY_PENDING`
- `IN_POSITION_HOLDING`
- `DAILY_TRADE_LIMIT_REACHED`
- `SESSION_CLOSED`
- `VALID_ENTRY_SIGNAL`
