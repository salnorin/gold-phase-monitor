# core/max_wait.py
"""
انقضای انتظار (تصمیم کاربر، فقط کاغذی).
هر دور ضبط‌کننده (۱ دقیقه) که بازار باز، پوزیشنی باز نیست و تصمیم نهایی WAIT است، شمارنده +۱.
بعد از max_wait دور (GOLD_MAX_WAIT / --max-wait، پیش‌فرض 23): آستانه‌ی احتمال از exec_prob (۵۵٪) هر دور اضافه step (۱٪)
پایین می‌آید تا floor (GOLD_WAIT_FLOOR / --wait-floor، پیش‌فرض ۵۰٪). اگر احتمال صعود/نزول ≥ آستانه‌ی پایین‌آمده → اجرا؛
در کف، طرفی که احتمالش بیشتر است گرفته می‌شود. چنین معامله‌ای «forced» علامت می‌خورد.
بعد از هر سیگنال/معامله شمارنده صفر می‌شود. وتوهای سخت همیشه: بازار بسته/خواب/کهنه، توقف خودکار، استراحت اجباری،
حداکثر یک پوزیشن باز (forced هرگز پوزیشن را برنمی‌گرداند)، لیکوئیدیشن و SL/TP مبتنی بر ATR در core.paper.
"""
import os
from dataclasses import dataclass

from core.exec_prob import is_risk_veto


@dataclass
class WaitParams:
    max_wait: int = 23
    step: float = 0.01
    floor: float = 0.50
    start: float = 0.55

    @classmethod
    def from_env(cls, max_wait=None, floor=None, start=None, step=None):
        return cls(max_wait=int(max_wait if max_wait is not None else os.getenv("GOLD_MAX_WAIT", 23)),
                   floor=float(floor if floor is not None else os.getenv("GOLD_WAIT_FLOOR", 0.50)),
                   start=float(start if start is not None else os.getenv("GOLD_EXEC_PROB", 0.55)),
                   step=float(step if step is not None else os.getenv("GOLD_WAIT_STEP", 0.01)))


def threshold(count, wp):
    extra = count - wp.max_wait
    if extra <= 0:
        return None
    return max(wp.floor, wp.start - wp.step * extra)


def step_wait(state, action, P_bull, P_bear, market_open, flat, reason, wp, cycles=1, killed=False):
    """state: dict با کلید wait_count (درجا به‌روز). برمی‌گرداند (action, tag) — tag='forced' اگر انقضا عمل کرد."""
    if wp.max_wait <= 0:
        return action, None
    if action in ("LONG", "SHORT"):
        state["wait_count"] = 0
        return action, None
    if not market_open or is_risk_veto(reason) or killed:
        return action, None                       # شمارنده فقط در بازار باز جلو می‌رود
    if not flat:
        state["wait_count"] = 0                   # پوزیشن باز = معامله؛ شمارش از نو
        return action, None
    state["wait_count"] = int(state.get("wait_count", 0)) + int(cycles)
    thr = threshold(state["wait_count"], wp)
    if thr is None:
        return action, None
    side = "LONG" if P_bull >= P_bear else "SHORT"
    p = max(P_bull, P_bear)
    if p >= thr or thr <= wp.floor:
        state["wait_count"] = 0
        return side, "forced"
    return action, None


def apply_max_wait(acc, dec, cfg, action, exec_by, wp, now=None):
    """گام انقضای انتظار روی حساب زنده — مشترک بین core.recorder و Streamlit.
    now=None: هر فراخوانی = ۱ دور (ضبط‌کننده‌ی ۶۰ ثانیه‌ای). now داده شود: دورها از ساعت دیواری (دقیقه‌های گذشته
    از آخرین شمارش) — برای Streamlit که هر ۱۵ ثانیه اجرا می‌شود. برمی‌گرداند (action, exec_by, forced)."""
    import pandas as pd
    c = dec.confirmed or dec
    cycles = 1
    if now is not None:
        now = pd.Timestamp(now)
        last = acc.state.get("wait_ts")
        if last is None:
            acc.state["wait_ts"] = str(now); cycles = 0
        else:
            cycles = int((now - pd.Timestamp(last)).total_seconds() // 60)
            if cycles >= 1:
                acc.state["wait_ts"] = str(pd.Timestamp(last) + pd.Timedelta(minutes=cycles))
    flat = acc.state["position"] is None and not acc.state.get("pending")
    if cycles == 0 and action == "WAIT":
        return action, exec_by, None
    action, forced = step_wait(acc.state, action, c.P_bull, c.P_bear, not dec.asleep, flat, c.reason, wp,
                               cycles=max(1, cycles), killed=acc.equity <= cfg.kill_equity)
    return action, (forced or exec_by), forced


def queue_forced(acc, cfg, dec, action):
    """ورود اجباری وقتی کندل جدیدی نیامده: در Open کندل بعد (SL/TP بر اساس ATR در همان لحظه)."""
    c = dec.confirmed or dec
    if acc.state["position"] is None and not acc.state.get("pending"):
        pre = acc.state.get("nmda_pre") or {}
        acc.state["pending"] = [1 if action == "LONG" else -1, float(min(cfg.max_risk, cfg.base_risk)),
                                float(max(c.P_bull, c.P_bear)), "forced", pre.get("votes"), pre.get("strategy")]
