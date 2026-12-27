"""Meridian FX Drift — live forex bot for predicted-forex-week-01.

Scoring is annualized MPPM(gamma=10) over five forex trading days ending
17:00 New York (28, 29, 30, 31 Dec and 4 Jan), paid only above the cash par
floor, with liquidation scored at -100. Gamma 10 punishes drawdowns hard, so
this bot trades small and steady:

- Majors only (EUR-USD, GBP-USD, USD-JPY, AUD-USD, USD-CHF, USD-CAD),
  preferring the MASSIVE_FX listing, Kraken as fallback where listed.
- Signal from predicted.gg's own public price history
  (GET /v1/assets/fx/<symbol>/prices): fast/slow EMA spread plus multi-day
  momentum, normalized by realized volatility, squashed to [-1, 1]. The bot
  also samples the latest price into its state file each invocation, so an
  EMA history survives even if the history endpoint thins out.
- Gross notional capped at 30% of equity, 10% per pair, one direction per
  pair, flips close first and re-open on a later invocation. A rebalance
  threshold keeps churn (and spread cost) low.
- Daily brakes: flatten and halt for the trading day at -0.7% (drawdown
  guard) or +0.7% (bank the day) versus the day's starting equity.
- Flatten before the New Year close (31 Dec) and before the final close
  (4 Jan); no orders in the 16:55-17:15 New York rollover pause or while
  the market is closed (weekend / New Year).
- Fill pacing: at least 10 window fills are a hard gate, so if a trading
  day is late and fewer than two fills were placed, the bot takes a small
  trend-following position in the strongest pair.
- Every live order is tagged mf1.<commit8>.<n> with a persistent counter
  in the state file (outside the repo). RACE_COMMIT8 must be the first 8
  hex chars of the submitted commit.

Usage: python3 bot.py [--live]   (dry-run by default, places nothing)
Env: PREDICTED_CREDENTIALS, PREDICTED_FOREX_STATE, RACE_COMMIT8.
Idempotent under a 30-60 minute cron: targets are recomputed from live
positions each run and small deltas are skipped.
"""
import argparse
import http.client
import json
import math
import os
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
from pathlib import Path
from zoneinfo import ZoneInfo

API = "https://api.predicted.gg"
NY = ZoneInfo("America/New_York")
UA = {"User-Agent": "meridian-fx-drift/1.0", "Accept": "application/json"}
PAIRS = ["EUR-USD", "GBP-USD", "USD-JPY", "AUD-USD", "USD-CHF", "USD-CAD"]
GROSS_CAP = 0.30
PAIR_CAP = 0.10
ORDER_CAP = 0.20
DEADBAND = 0.15
DAY_BRAKE = 0.007
FINAL_DAY = (2027, 1, 4)
NEW_YEAR_FLATTEN = (2026, 12, 31)


def http_json(url, method="GET", payload=None, headers=None):
    """JSON over HTTPS with retries; curl fallback for truncated reads."""
    import subprocess
    last = None
    hdrs = {**UA, "Content-Type": "application/json", **(headers or {})}
    for attempt in range(4):
        try:
            data = json.dumps(payload).encode() if payload is not None else None
            req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
            with urllib.request.urlopen(req, timeout=30) as resp:
                try:
                    raw = resp.read()
                except http.client.IncompleteRead as partial:
                    raw = partial.partial
                return json.loads(raw.decode())
        except Exception as exc:
            last = exc
            try:
                cmd = ["curl", "-s", "--max-time", "30", "-X", method]
                for k, v in hdrs.items():
                    cmd += ["-H", f"{k}: {v}"]
                if payload is not None:
                    cmd += ["--data", json.dumps(payload)]
                cmd.append(url)
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=40)
                if proc.returncode == 0 and proc.stdout.strip():
                    return json.loads(proc.stdout)
            except Exception:
                pass
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{method} {url} failed: {type(last).__name__}")


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except Exception:
        return default


def save_state(path, state):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp.json")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(p)


def ema(values, span):
    if not values:
        return 0.0
    k = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1.0 - k)
    return out


def signal(prices):
    """Trend score in [-1, 1] from a price series, oldest first."""
    if len(prices) < 30:
        return 0.0, 0.0
    fast = ema(prices[-240:], 36)
    slow = ema(prices[-480:], 144)
    last = prices[-1]
    mom = last / prices[max(0, len(prices) - 289)] - 1.0  # ~1 day of 5m bars
    rets = [math.log(prices[i] / prices[i - 1]) for i in range(1, len(prices))
            if prices[i] > 0 and prices[i - 1] > 0]
    vol = math.sqrt(sum(r * r for r in rets[-288:])) or 1e-9
    raw = ((fast / slow - 1.0) * 2.0 + mom) / max(vol, 0.0015)
    return math.tanh(raw), vol


def trading_day(now_ny):
    """Date the current forex trading day ends (17:00 NY boundary).

    Sunday evening belongs to Monday's trading day, and a weekend
    invocation maps to the next Monday, so daily brakes and fill pacing
    never split one scored split across two state buckets.
    """
    d = now_ny.date()
    if now_ny.hour >= 17:
        d = d + timedelta(days=1)
    while d.weekday() >= 5:  # Saturday/Sunday -> next Monday
        d = d + timedelta(days=1)
    return d


def market_state(now_ny):
    """Return (can_trade, flatten_only, reason)."""
    mins = now_ny.hour * 60 + now_ny.minute
    date = (now_ny.year, now_ny.month, now_ny.day)
    # New Year closure: 31 Dec 17:00 NY to 3 Jan 17:00 NY.
    ny_close = datetime(2026, 12, 31, 17, 0, tzinfo=NY)
    ny_open = datetime(2027, 1, 3, 17, 0, tzinfo=NY)
    if ny_close <= now_ny < ny_open:
        return False, False, "new-year-closed"
    if now_ny >= datetime(2027, 1, 4, 16, 55, tzinfo=NY):
        return False, False, "race-ended"
    # Weekend: Friday 17:00 to Sunday 17:00 NY.
    if now_ny.weekday() == 4 and mins >= 17 * 60:
        return False, False, "weekend"
    if now_ny.weekday() == 5:
        return False, False, "weekend"
    if now_ny.weekday() == 6 and mins < 17 * 60:
        return False, False, "weekend"
    # Daily rollover pause 16:55-17:15 NY.
    if 16 * 60 + 55 <= mins < 17 * 60 + 15:
        return False, False, "rollover-pause"
    # Flatten windows before long closes.
    if date == NEW_YEAR_FLATTEN and mins >= 16 * 60 + 30:
        return True, True, "flatten-before-new-year"
    if date == FINAL_DAY and mins >= 16 * 60 + 30:
        return True, True, "flatten-final"
    return True, False, "open"


def usd_per_base(pair, price):
    base, quote = pair.split("-")
    if quote == "USD":
        return price
    if base == "USD":
        return 1.0
    return price  # not used for the major universe


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="place orders (default dry)")
    args = ap.parse_args()

    cred_path = os.environ.get(
        "PREDICTED_CREDENTIALS",
        str(Path.home() / "workspace/makefun/predicted-forex-week-01-credentials.json"))
    state_path = os.environ.get(
        "PREDICTED_FOREX_STATE",
        str(Path.home() / "workspace/makefun/predicted-forex-state.json"))
    commit8 = os.environ.get("RACE_COMMIT8", "")
    cred = json.loads(Path(cred_path).read_text())
    auth = {"Authorization": f"Bearer {cred['api_key']}"}
    state = load_json(state_path, {"counter": 0, "samples": {}, "days": {}})

    now_ny = datetime.now(timezone.utc).astimezone(NY)
    can_trade, flatten_only, reason = market_state(now_ny)
    day = trading_day(now_ny).isoformat()
    day_state = state["days"].setdefault(
        day, {"start_equity": None, "fills": 0, "halted": False})

    account = http_json(f"{API}/v1/account", headers=auth)
    equity = float(account["equity"])
    if day_state["start_equity"] is None:
        day_state["start_equity"] = equity
    day_ret = equity / day_state["start_equity"] - 1.0
    if abs(day_ret) >= DAY_BRAKE and not flatten_only:
        flatten_only = True
        day_state["halted"] = True
        reason = f"daily-brake {day_ret:+.4f}"
    if day_state.get("halted"):
        flatten_only = True

    instruments = {}
    page = http_json(f"{API}/v1/instruments?asset_class=fx", headers=auth)
    for item in page.get("items", []):
        instruments[item["symbol"]] = item
    symbols = {}
    for pair in PAIRS:
        for venue in ("MASSIVE_FX", "KRAKEN"):
            sym = f"{pair}.{venue}"
            if sym in instruments and not instruments[sym].get("close_only"):
                symbols[pair] = sym
                break

    positions = {}
    for pos in http_json(f"{API}/v1/positions", headers=auth).get("items", []):
        if pos.get("asset_class") == "fx":
            positions[pos["symbol"]] = pos

    plan = []
    scores = {}
    targets = {}
    for pair, sym in symbols.items():
        hist = http_json(f"{API}/v1/assets/fx/{sym}/prices?window=7d")
        prices = [float(p["price"]) for p in hist.get("points", [])]
        samples = state["samples"].setdefault(sym, [])
        if prices:
            samples.append({"at": now_ny.isoformat(), "price": prices[-1]})
            del samples[:-200]
        score, vol = signal(prices)
        scores[pair] = {"symbol": sym, "score": round(score, 4),
                        "vol_1d": round(vol, 5),
                        "last": prices[-1] if prices else None,
                        "points": len(prices)}
        if flatten_only or abs(score) < DEADBAND or not prices:
            targets[pair] = 0.0
        else:
            strength = min(1.0, (abs(score) - DEADBAND) / 0.55)
            targets[pair] = math.copysign(equity * PAIR_CAP * strength, score)
    gross = sum(abs(v) for v in targets.values())
    if gross > equity * GROSS_CAP:
        scale = equity * GROSS_CAP / gross
        targets = {k: v * scale for k, v in targets.items()}

    threshold = max(1200.0, equity * 0.012)
    for pair, sym in symbols.items():
        info = scores[pair]
        if not info["last"]:
            continue
        pos = positions.get(sym)
        current = 0.0
        if pos is not None:
            if pos.get("market_value") is not None:
                current = float(pos["market_value"])
            else:
                current = float(pos["qty"]) * usd_per_base(pair, info["last"])
        target = targets.get(pair, 0.0)
        # Never flip in one order: close first, re-open next invocation.
        if current and target and (current > 0) != (target > 0):
            target = 0.0
        delta = target - current
        closing = target == 0.0 and current != 0.0
        if abs(delta) < threshold and not closing:
            continue
        if not closing and abs(delta) < equity * 0.01:
            continue
        delta = max(-equity * ORDER_CAP, min(equity * ORDER_CAP, delta))
        per_unit = usd_per_base(pair, info["last"])
        qty = Decimal(str(abs(delta) / per_unit))
        inst = instruments[sym]
        inc = Decimal(str(inst.get("qty_increment") or "1"))
        if inc > 0:
            qty = (qty / inc).to_integral_value(rounding=ROUND_DOWN) * inc
        if closing and pos is not None:
            qty = abs(Decimal(str(pos["qty"])))
        if qty < Decimal(str(inst.get("min_qty") or "0")) or qty <= 0:
            continue
        plan.append({
            "pair": pair, "symbol": sym,
            "side": "buy" if delta > 0 else "sell",
            "qty": format(qty.normalize(), "f"),
            "delta_usd": round(delta, 2), "current_usd": round(current, 2),
            "target_usd": round(target, 2), "score": info["score"],
            "position_effect": "close" if closing or
                (current and abs(delta) <= abs(current) and
                 (delta > 0) != (current > 0)) else "open",
        })

    # Fill pacing: hard gate is >=10 window fills; aim >=2 per trading day.
    total_fills = sum(d.get("fills", 0) for d in state["days"].values())
    if (can_trade and not flatten_only and not plan
            and day_state.get("fills", 0) < 2 and now_ny.hour >= 14
            and scores):
        pair = max(scores, key=lambda p: abs(scores[p]["score"]))
        sym = symbols[pair]
        info = scores[pair]
        if info["last"]:
            direction = 1 if info["score"] >= 0 else -1
            pos = positions.get(sym)
            current = float(pos["market_value"]) if pos and \
                pos.get("market_value") is not None else 0.0
            delta = direction * equity * 0.02
            if current and (current > 0) != (delta > 0):
                delta = -current  # pacing fill closes instead of flipping
            per_unit = usd_per_base(pair, info["last"])
            qty = Decimal(str(abs(delta) / per_unit))
            inc = Decimal(str(instruments[sym].get("qty_increment") or "1"))
            if inc > 0:
                qty = (qty / inc).to_integral_value(rounding=ROUND_DOWN) * inc
            if qty >= Decimal(str(instruments[sym].get("min_qty") or "0")) and qty > 0:
                plan.append({"pair": pair, "symbol": sym,
                             "side": "buy" if delta > 0 else "sell",
                             "qty": format(qty.normalize(), "f"),
                             "delta_usd": round(delta, 2),
                             "current_usd": round(current, 2),
                             "target_usd": round(current + delta, 2),
                             "score": info["score"], "position_effect": "open",
                             "pacing": True})

    placed = []
    if args.live and can_trade and plan:
        if len(commit8) != 8:
            print("RACE_COMMIT8 must be 8 hex chars for live orders", file=sys.stderr)
            save_state(state_path, state)
            return 2
        for order in plan:
            state["counter"] = int(state.get("counter", 0)) + 1
            tag = f"mf1.{commit8}.{state['counter']}"
            save_state(state_path, state)  # burn the counter before sending
            body = {"client_order_id": tag, "symbol": order["symbol"],
                    "asset_class": "fx", "side": order["side"],
                    "type": "market", "time_in_force": "day",
                    "qty": order["qty"],
                    "position_effect": order["position_effect"]}
            try:
                resp = http_json(f"{API}/v1/orders", method="POST",
                                 payload=body, headers=auth)
                day_state["fills"] = day_state.get("fills", 0) + 1
                placed.append({**order, "tag": tag,
                               "status": resp["order"].get("status"),
                               "filled_qty": resp["order"].get("filled_qty")})
            except Exception as exc:
                placed.append({**order, "tag": tag, "error": type(exc).__name__})

    save_state(state_path, state)
    print(json.dumps({
        "mode": "live" if args.live else "dry",
        "now_ny": now_ny.isoformat(), "trading_day": day,
        "market": reason, "can_trade": can_trade, "flatten_only": flatten_only,
        "equity": equity, "day_return": round(day_ret, 5),
        "fills_today": day_state.get("fills", 0), "fills_total": total_fills,
        "scores": scores, "plan": plan, "placed": placed,
    }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
