"""اعلان محلی معاملات کاغذی — بدون توکن، بدون کلید.

رویدادها در events.jsonl نوشته می‌شوند تا OpenClaw (یا هوک محلی)
آن‌ها را به تلگرامِ جفت‌شده برساند. هیچ رازی اینجا ذخیره نمی‌شود.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

REASON_FA = {
    "prob": "احتمالی",
    "forced": "اجباری (انتظار زیاد)",
    "daily": "اجباری روزانه (۱۶:۰۰)",
    "organism": "ارگانیسم",
}

DIR_FA = {1: "خرید", -1: "فروش", "LONG": "خرید", "SHORT": "فروش", "long": "خرید", "short": "فروش"}


def data_dir() -> Path:
    env = os.getenv("GPM_DATA_DIR")
    if env:
        return Path(env)
    return Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "gold-phase-monitor"


def events_path() -> Path:
    return data_dir() / "events.jsonl"


def _dir_fa(d) -> str:
    return DIR_FA.get(d, str(d) if d is not None else "—")


def _reason_fa(tag) -> str:
    if not tag:
        return ""
    return REASON_FA.get(str(tag), str(tag))


def _num(v, nd=2):
    if v is None or v == "":
        return "—"
    try:
        return f"{float(v):.{nd}f}"
    except (TypeError, ValueError):
        return str(v)


def format_fa(rec: dict) -> str:
    kind = rec.get("kind")
    if kind == "test":
        return rec.get("text") or "🧪 تست اعلان ارگانیسم طلا"
    side = _dir_fa(rec.get("direction"))
    reason = _reason_fa(rec.get("exec_by") or rec.get("reason_tag"))
    quota = rec.get("quota") or ""
    used = rec.get("used_text") or ""
    lines = ["📄 معامله کاغذی — بدون پول واقعی"]
    if kind == "opened":
        lines[0] = "📄 معامله کاغذی باز شد — بدون پول واقعی"
        lines += [f"سمت: {side}", f"ورود: {_num(rec.get('entry'))}",
                  f"حد ضرر: {_num(rec.get('stop'))}", f"حد سود: {_num(rec.get('target'))}"]
        if reason:
            lines.append(f"دلیل: {reason}")
    elif kind in ("queued_daily", "queued"):
        title = "⏰ معاملهٔ اجباری روزانه (۱۶:۰۰)" if kind == "queued_daily" or rec.get("exec_by") == "daily" else "📄 ارگانیسم می‌خواهد معامله باز کند"
        lines = [title, "می‌خواهد یک معاملهٔ کاغذی باز کند — بدون پول واقعی", f"سمت: {side}"]
        if reason:
            lines.append(f"دلیل: {reason}")
    elif kind == "closed":
        pnl = rec.get("pnl")
        try:
            pnl_f = float(pnl)
            pnl_s = f"{pnl_f:+.2f}"
            result = "برد" if pnl_f > 0 else ("باخت" if pnl_f < 0 else "سر‌به‌سر")
        except (TypeError, ValueError):
            pnl_s, result = "—", "—"
        lines[0] = "📄 معامله کاغذی بسته شد — بدون پول واقعی"
        lines += [f"سمت: {side}", f"خروج: {_num(rec.get('exit'))}", f"سود/زیان: {pnl_s} دلار",
                  f"R: {_num(rec.get('R'))}", f"نتیجه: {result}",
                  f"سرمایه: {_num(rec.get('equity'))} دلار"]
        if rec.get("reason"):
            lines.append(f"علت بستن: {rec.get('reason')}")
    else:
        lines.append(str(kind))
    if quota:
        lines.append(quota)
    if used:
        lines.append(used)
    return "\n".join(lines)


def _quota_bits(acc) -> dict:
    try:
        from core.daily_force import quota
        q = quota(acc)
        return {"quota": q.get("text") or "", "used_text": q.get("used_text") or ""}
    except Exception:
        return {}


def emit(kind: str, **payload) -> dict:
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "kind": kind, "paper": True}
    rec.update({k: v for k, v in payload.items() if v is not None})
    rec["text"] = format_fa(rec)
    path = events_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    _spawn_hook(path)
    return rec


def emit_from_account(acc) -> dict | None:
    ev = (acc.state or {}).get("last_event") or {}
    if not ev:
        return None
    kind = ev.get("kind")
    payload = dict(ev)
    payload.update(_quota_bits(acc))
    if kind == "closed" and acc.state.get("equity") is not None:
        payload.setdefault("equity", round(float(acc.state["equity"]), 2))
        trades = acc.state.get("trades") or []
        if trades:
            last = trades[-1]
            for k in ("direction", "entry", "exit", "stop", "target", "R", "exec_by", "reason", "pnl"):
                payload.setdefault(k, last.get(k))
    if kind == "opened":
        d = payload.get("direction")
        if d in (1, -1):
            payload["direction"] = "LONG" if d == 1 else "SHORT"
    return emit(kind, **{k: v for k, v in payload.items() if k != "kind"})


def emit_queued_daily(acc, action) -> dict:
    payload = {"direction": action, "exec_by": "daily"}
    payload.update(_quota_bits(acc))
    return emit("queued_daily", **payload)


def emit_test(text: str = "🧪 تست اعلان ارگانیسم طلا") -> dict:
    return emit("test", text=text)


def _spawn_hook(events: Path) -> None:
    hook = os.getenv("GOLD_NOTIFY_HOOK")
    if not hook:
        cand = data_dir() / "notify-hook.sh"
        hook = str(cand) if cand.is_file() else ""
    if not hook or not os.path.isfile(hook) or not os.access(hook, os.X_OK):
        return
    try:
        subprocess.Popen(
            [hook, str(events)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception:
        pass
