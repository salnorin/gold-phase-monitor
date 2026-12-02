# core/daily_force.py
"""قوانین روزانهٔ معاملات کاغذی (اروپا/برلین):
- معامله بخشی از بقا است، ولی ایستادن هم یک موضع معتبر است.
- در هر روز بازار حداکثر یک معاملهٔ کاغذی جدید باز می‌شود.
- پوزیشن بازمانده از دیروز سهم دیروز است، نه سهم امروز؛ ولی تا بسته نشود پوزیشن دومی باز نمی‌شود.
- اگر تا GOLD_DAILY_BY (پیش‌فرض ۱۶:۰۰) هیچ معامله‌ای امروز باز نشده باشد، یک معاملهٔ اجباری روزانه
  در جهت قوی‌ترین تمایل باز می‌شود (بازار باید باز باشد). GOLD_DAILY_FORCE=0 خاموشش می‌کند.
فقط کاغذی؛ هیچ سفارش واقعی و هیچ کلیدی.
"""
from __future__ import annotations

import os
from datetime import datetime, time
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Europe/Berlin")
LABEL = "معاملهٔ اجباری روزانه"
TAG = "daily"
LIMIT = 1


def deadline_hm():
    raw = os.getenv("GOLD_DAILY_BY", "16:00")
    h, _, m = raw.partition(":")
    try:
        return int(h or 16), int(m or 0)
    except ValueError:
        return 16, 0


def _berlin(now=None):
    if now is None:
        return datetime.now(ZONE)
    if hasattr(now, "to_pydatetime"):
        now = now.to_pydatetime()
    if now.tzinfo is None:
        now = now.replace(tzinfo=ZoneInfo("UTC"))
    return now.astimezone(ZONE)


def _ts_day(ts):
    if not ts or str(ts) in ("None", "none", ""):
        return None
    raw = str(ts).strip()
    try:
        from pandas import Timestamp
        t = Timestamp(raw)
        if t.tzinfo is None:
            t = t.tz_localize("UTC")
        return t.tz_convert(ZONE).date()
    except Exception:
        try:
            t = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=ZoneInfo("UTC"))
            return t.astimezone(ZONE).date()
        except Exception:
            return None


def _fa_int(n):
    return str(int(n)).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def opens_on_day(acc, day, *, ignore_pending=False, position=None):
    """تعداد بازشدن‌های کاغذی در آن روز برلین. پوزیشن دیروز شمرده نمی‌شود."""
    if day is None:
        return 0
    n = 0
    st = acc.state or {}
    pos = st.get("position") if position is None else position
    if pos and _ts_day(pos.get("open_time")) == day:
        n += 1
    if not ignore_pending and st.get("pending"):
        n += 1
    for t in st.get("trades") or []:
        if _ts_day(t.get("entry_time") or t.get("open_time")) == day:
            n += 1
    return n


def opened_on(acc, day, *, ignore_pending=False, position=None):
    """آیا امروز (به وقت برلین) یک معاملهٔ کاغذی جدید باز شده؟ پوزیشن دیروز حساب نمی‌شود."""
    return opens_on_day(acc, day, ignore_pending=ignore_pending, position=position) >= LIMIT


def quota(acc, now=None):
    """متن سهم روزانه برای داشبورد و /api/plain."""
    now = _berlin(now)
    used = min(LIMIT, opens_on_day(acc, now.date()))
    leftover = bool((acc.state or {}).get("position")) and not opened_on(acc, now.date(), ignore_pending=True)
    text = f"امروز: {_fa_int(used)} از {_fa_int(LIMIT)} معامله"
    used_text = "سهم امروز استفاده شد" if used >= LIMIT else None
    return dict(used=used, limit=LIMIT, remaining=max(0, LIMIT - used),
                day=str(now.date()), text=text, used_text=used_text,
                leftover_yesterday=leftover,
                waiting_is_valid=True)


def apply_daily_cap(acc, action, exec_by, forced=None, daily=None, now=None):
    """سقف یک معاملهٔ جدید در روز — برای ورود عادی، prob، forced و daily."""
    if action not in ("LONG", "SHORT"):
        return action, exec_by, forced, daily
    if opened_on(acc, _berlin(now).date()):
        return "WAIT", "", None, None
    return action, exec_by, forced, daily


def apply_daily_force(acc, dec, cfg, action, exec_by, now=None):
    """اگر تا ساعت مقرر در روز بازار هیچ معاملهٔ کاغذی باز نشده باشد،
    در جهت قوی‌ترین تمایل فعلی (P_bull در برابر P_bear) یکی باز می‌شود."""
    if os.getenv("GOLD_DAILY_FORCE", "1").strip().lower() in ("0", "false", "off", "no"):
        return action, exec_by, None
    if action in ("LONG", "SHORT"):
        return action, exec_by, None
    now = _berlin(now)
    h, m = deadline_hm()
    if now.time() < time(h, m):
        return action, exec_by, None
    if getattr(dec, "asleep", False):
        return action, exec_by, None
    if acc.equity <= getattr(cfg, "kill_equity", 0):
        return action, exec_by, None
    day = now.date()
    if opened_on(acc, day):
        return action, exec_by, None
    flat = acc.state.get("position") is None and not acc.state.get("pending")
    if not flat:
        return action, exec_by, None
    c = dec.confirmed or dec
    pb = float(getattr(c, "P_bull", 0) or 0)
    ps = float(getattr(c, "P_bear", 0) or 0)
    side = "LONG" if pb >= ps else "SHORT"
    return side, TAG, TAG


def queue_daily(acc, cfg, dec, action):
    """ورود در Open کندل بعد، با همان SL/TP معمولی مبتنی بر ATR."""
    if opened_on(acc, _berlin().date()):
        return
    c = dec.confirmed or dec
    if acc.state.get("position") is None and not acc.state.get("pending"):
        pre = acc.state.get("nmda_pre") or {}
        acc.state["pending"] = [1 if action == "LONG" else -1,
                                float(min(cfg.max_risk, cfg.base_risk)),
                                float(max(getattr(c, "P_bull", 0) or 0, getattr(c, "P_bear", 0) or 0)),
                                TAG, pre.get("votes"), pre.get("strategy")]
        acc.state["pending_label"] = LABEL
        try:
            from core.notify import emit_queued_daily
            emit_queued_daily(acc, action)
        except Exception:
            pass
