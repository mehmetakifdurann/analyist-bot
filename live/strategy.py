"""Plugins return a paper order proposal after a closed candle."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal as D
from typing import Protocol, Sequence

from spot_data import Candle
from paxg_edge_v2 import View, resample, swing_view
from paxg_research import Bar
from .stream import Book


@dataclass(frozen=True)
class Intent:
    limit: D
    stop: D
    target: D | None
    ttl_seconds: int = 3600


class Strategy(Protocol):
    def on_close(self, candles: Sequence[Candle], book: Book) -> Intent | None: ...


class Observe:
    def on_close(self, candles: Sequence[Candle], book: Book) -> None:
        return None


class DemoPullback:
    """Opt-in example to exercise the paper executor."""
    def on_close(self, candles: Sequence[Candle], book: Book) -> Intent | None:
        if len(candles) < 50:
            return None
        short = sum(c.close for c in candles[-20:])/20
        long = sum(c.close for c in candles[-50:])/50
        last = candles[-1]
        if short > long and last.low <= short < last.close:
            limit = min(short, book.bid)
            return Intent(limit, limit*D(".99"), limit*D("1.02"))
        return None


class DailySwing:
    """Paper strategy using completed 1D or 4H swing indicators."""
    warmup_hours = 56 * 24

    def __init__(self, kind: str, *, ttl_seconds: int | None = None):
        self.kind = kind
        self.period = 4 if kind == "ema-4h" else 24
        self.uses_ema = kind in ("ema-1d", "ema-4h")
        self.ttl_seconds = ttl_seconds if ttl_seconds is not None else (14400 if self.uses_ema else 3600)
        self._view_cache: dict[int, tuple[datetime, View]] = {}
        self.flag = {"donchian-1d": 0, "keltner-1d": 1, "ema-1d": 2, "ema-4h": 2}[kind]

    def view(self, candles: Sequence[Candle], period: int | None = None) -> View | None:
        period = self.period if period is None else period
        if len(candles) < 51*period:
            return None
        t = candles[-1].time
        closed_hours = (t.hour + 1) // period * period
        key = t.replace(hour=0) + timedelta(hours=closed_hours - period)
        cached = self._view_cache.get(period)
        if cached and cached[0] == key:
            return cached[1]
        hourly = [Bar(c.time, *(float(v) for v in (c.open,c.high,c.low,c.close,c.volume)))
                  for c in candles[-(52*period-1):]]
        bars = resample(hourly,period)[-51:]
        result = (swing_view(bars) if len(bars) == 51 and
                  bars[-1].time == key and
                  (bars[-1].time-bars[0].time).total_seconds() == 50*period*3600 else None)
        # Missing history can be retried after a backfill at the same boundary.
        if result is not None:
            self._view_cache[period] = key, result
        return result

    def on_close(self, candles: Sequence[Candle], book: Book) -> Intent | None:
        if (candles[-1].time.hour + 1) % self.period:
            return None
        v = self.view(candles)
        if v is None or not v.flags[self.flag] or v.atr <= 0:
            return None
        if self.period == 4 and self.view(candles, 24) is None:
            return None
        limit = book.bid
        return Intent(limit, limit-3*D(str(v.atr)), None, self.ttl_seconds)
