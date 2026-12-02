# core/live_learning.py
"""
یادگیری از معاملات کاغذی *زنده*ی بسته‌شده (فقط کاغذی، فقط نتایج گذشته).
وضعیت در data dir: learning_gold.json — بعد از ری‌استارت ادامه پیدا می‌کند.
  - boldness (جسارت): ضریب base_risk، در [0.5, 1.5]، هر معامله حداکثر ±step؛ ریسک نهایی همیشه ≤ ۱٪ (max_risk).
  - organ_mult: ضریب وزن اولیه‌ی هر ارگان در [0.7, 1.3]، هر معامله حداکثر ±step (اعتبار = R در جهت رأی ارگان).
  - strategy: EMA از R معاملات زنده‌ی هر استراتژی → امتیاز اولیه‌ی استخر استراتژی ذهن.
  - juice: آخرین سرمایه‌ی کاغذی زنده.
گیرندهٔ NMDA: رأی ارگان (پیش‌سیناپس) فقط وقتی معامله بسته شد (پس‌سیناپس) سیناپس را قوی یا ضعیف می‌کند.
رأی روی خود معامله ذخیره می‌شود؛ اگر نبود از note_signalِ قبل از ورود استفاده می‌شود.
مدل زبانی معامله: الفبا کلمه یا باز دی‌ان‌ای نیست. هر معاملهٔ بسته یک توکن عددی است
(جهت، علامت چهار ارگان، و توکن قبلی). دو سرِ لاجستیک آنلاین P(برد) و P(زندگی) را
در همان فضای برداری یاد می‌گیرند. مرگ نقطهٔ فضاست، نه خاطره.
انگیزه جدا از احتمال است: زندگی دلیل حرکت است و مرگ همان قدم را پس می‌زند.
جسارت، اهرم و حدهای سخت سرمایه از اینجا عوض نمی‌شوند.
GOLD_LEARN=0 → خاموش (ارگانیسم دقیقاً پیش‌فرض).
"""
import json
import os
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

BOLD_MIN, BOLD_MAX = 0.5, 1.5
MULT_MIN, MULT_MAX = 0.7, 1.3
STEP = 0.05          # سقف تغییر در هر معامله
MAX_SIGNALS = 300
MG_BLOCK = 1e-9      # زیر این، کانال NMDA بسته است و سیناپس عوض نمی‌شود
ORGANS = ("respiration", "optical", "motor", "cross")
LM_LR = 0.05
LM_W_MAX = 2.0
DEATH_R = -2.0
SPACE_MAX = 48
LM_DIM = 9           # بایاس، جهت، چهار ارگان، برد/زندگی/جهت توکن قبلی
DRIVE_STEP = 0.05    # انگیزه هم در هر معامله بیشتر از این جا‌به‌جا نمی‌شود
DRIVE_MIN_N = 8      # تا این تعداد، فقط ریاضی است و هنوز دلیلِ حرکت ندارد
DRIVE_MOVE = 0.25    # از اینجا به بعد زندگی می‌تواند موجود را راه بیندازد
LIFE_MOVE = 0.60     # این بردار به اندازهٔ کافی زندگی بوده که قدم بردارد
LIFE_AVOID = 0.35    # زیر این، قدم شبیه مرگ است و برداشته نمی‌شود


def nmda_step(vote, direction, r):
    """هم‌زمانی رأی و نتیجه. قدر مطلق رأی شدت کلسیم است. اهرم اینجا دخیل نیست."""
    v = float(vote)
    if abs(v) < MG_BLOCK:
        return 0.0
    credit = r if np.sign(v) == direction else -r
    return float(np.clip(0.02 * credit * abs(v), -STEP, STEP))


def _sigmoid(z):
    z = float(np.clip(z, -20, 20))
    return float(1.0 / (1.0 + np.exp(-z)))


def _organ_sign(votes, name):
    try:
        return float(np.sign(float((votes or {}).get(name) or 0.0)))
    except (TypeError, ValueError):
        return 0.0


def died(trade, r):
    """مرگ: لیکوئید، یا R در حد نابودی حاشیه. باخت معمولی هنوز زندگی است."""
    reason = str((trade or {}).get("reason") or "").lower()
    if "liquid" in reason:
        return True
    return float(r) <= DEATH_R


def trade_features(direction, votes, prev):
    """بردار یک توکن. کلمه نیست: جهت، علامت ارگان، و زمینهٔ توکن قبلی."""
    d = 1.0 if str(direction).upper() == "LONG" else -1.0
    prev = prev or {}
    return [1.0, d, *(_organ_sign(votes, name) for name in ORGANS),
            float(prev.get("win") or 0.0), float(prev.get("life") or 0.0), float(prev.get("dir") or 0.0)]


def trade_token(direction, votes, win, life):
    """الفبای فشرده، مثل باز ولی با تجربهٔ معامله: L/S، چهار علامت، W برد، X باخت زنده، D مرگ."""
    marks = "".join("+" if _organ_sign(votes, name) > 0 else "-" if _organ_sign(votes, name) < 0 else "0"
                    for name in ORGANS)
    end = "D" if not life else ("W" if win else "X")
    return ("L" if str(direction).upper() == "LONG" else "S") + marks + end


def _blank_lm():
    z = [0.0] * LM_DIM
    return dict(dim=LM_DIM, organs=list(ORGANS),
                win=dict(w=list(z), n=0, loss=0.0),
                life=dict(w=list(z), n=0, loss=0.0),
                prev=None, space=[])


def update_drive(drive, p_life, dead):
    """احتمال عدد است. انگیزه از زنده ماندن می‌آید و مرگ این مسیر را پس می‌زند."""
    drive = float(drive or 0.0)
    target = -1.0 if dead else (1.0 if float(p_life) >= 0.5 else 0.35)
    delta = float(np.clip(target - drive, -DRIVE_STEP, DRIVE_STEP))
    return round(float(np.clip(drive + delta, -1.0, 1.0)), 4)


def _organ_net(direction, votes):
    sign = 1.0 if str(direction).upper() == "LONG" else -1.0
    return float(sum(_organ_sign(votes, name) * sign for name in ORGANS))


def _head_step(head, x, y):
    """یک قدم لاجستیک. وزن همان فضای یادگیری است و جسارت را لمس نمی‌کند."""
    w = list(head.get("w") or [])
    if len(w) != len(x):
        w = [0.0] * len(x)
    p = _sigmoid(sum(wi * xi for wi, xi in zip(w, x)))
    y = 1.0 if y else 0.0
    err = p - y
    w = [float(np.clip(wi - LM_LR * err * xi, -LM_W_MAX, LM_W_MAX)) for wi, xi in zip(w, x)]
    head["w"] = [round(v, 6) for v in w]
    head["n"] = int(head.get("n") or 0) + 1
    loss = -(y * np.log(p + 1e-6) + (1.0 - y) * np.log(1.0 - p + 1e-6))
    head["loss"] = round(0.9 * float(head.get("loss") or 0.0) + 0.1 * float(loss), 6)
    return p


def enabled():
    return os.getenv("GOLD_LEARN", "1") != "0"


class LiveLearner:
    def __init__(self, path):
        self.path = Path(path)
        self.state = dict(boldness=1.0, organ_mult={}, strategy={}, seen=[], signals={}, history=[], juice=None)
        if self.path.exists():
            self.state.update(json.loads(self.path.read_text(encoding="utf-8")))

    @classmethod
    def for_account(cls, acc_path):
        return cls(Path(acc_path).with_name("learning_" + Path(acc_path).stem.replace("live_account_", "") + ".json"))

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        tmp.replace(self.path)

    # ---- ثبت رأی‌ها در لحظه‌ی سیگنال (کندل بسته‌ی آخر) ----
    def note_signal(self, bar_time, action, votes, strategy):
        if action not in ("LONG", "SHORT"):
            return
        sig = self.state["signals"]
        sig[str(pd.Timestamp(bar_time))] = dict(action=action, votes={k: float(v) for k, v in (votes or {}).items()},
                                                strategy=strategy)
        for k in sorted(sig)[:-MAX_SIGNALS]:
            del sig[k]

    def _signal_for(self, entry_time):
        """سیگنال کندل قبل از ورود (ورود در Open کندل بعد از سیگنال)."""
        et = pd.Timestamp(entry_time)
        best = None
        for k, v in self.state["signals"].items():
            t = pd.Timestamp(k)
            if t < et and (best is None or t > best[0]):
                best = (t, v)
        return best[1] if best and et - best[0] <= pd.Timedelta(hours=6) else None

    # ---- یادگیری فقط از معاملات بسته‌شده ----
    def learn(self, trades, equity=None):
        seen, changes = set(self.state["seen"]), []
        for t in trades:
            key = f"{t['entry_time']}|{t['direction']}"
            if key in seen or t.get("exit_time") in (None, "") or t.get("R") is None:
                continue
            seen.add(key)
            r = float(np.clip(float(t["R"]), -3, 3))
            d = 1 if t["direction"] == "LONG" else -1
            adj = dict(trade=key, R=round(r, 2))
            b0 = self.state["boldness"]
            self.state["boldness"] = float(np.clip(b0 + np.clip(0.02 * r, -STEP, STEP), BOLD_MIN, BOLD_MAX))
            adj["boldness"] = round(self.state["boldness"] - b0, 4)
            votes, strat = t.get("votes"), t.get("strategy")
            if not votes:
                sig = self._signal_for(t["entry_time"])
                if sig:
                    votes, strat = sig.get("votes"), sig.get("strategy")
            if votes:
                om = self.state["organ_mult"]
                trace = self.state.setdefault("nmda", {})
                for organ, v in votes.items():
                    step = nmda_step(v, d, r)
                    if step == 0.0:
                        continue
                    m0 = om.get(organ, 1.0)
                    om[organ] = float(np.clip(m0 + step, MULT_MIN, MULT_MAX))
                    adj[organ] = round(om[organ] - m0, 4)
                    cell = trace.setdefault(organ, {"n": 0, "ltp": 0, "ltd": 0})
                    cell["n"] += 1
                    cell["ltp" if step > 0 else "ltd"] += 1
                s = strat or "organism"
                st = self.state["strategy"].setdefault(s, dict(score=0.0, n=0))
                st["n"] += 1
                st["score"] = float(0.8 * st["score"] + 0.2 * r)
            changes.append(adj)
            if r > 0:
                self.state.setdefault("episodes", []).append(
                    dict(t=key, R=round(float(r), 2), d=t["direction"]))
            p_win, p_life, drive = self._lm_observe(t, r, votes)
            self._tongue(r, t.get("confidence"), p_win, p_life, drive)
        self.state["seen"] = sorted(seen)
        if equity is not None:
            self.state["juice"] = float(equity)
        self.state["history"] = (self.state["history"] + changes)[-20:]
        self.consolidate()
        return changes

    def _lm(self):
        lm = self.state.get("lm")
        if not isinstance(lm, dict) or "win" not in lm or "life" not in lm:
            lm = _blank_lm()
            self.state["lm"] = lm
        lm.setdefault("space", [])
        return lm

    def _lm_observe(self, trade, r, votes):
        """توکن را می‌خواند، احتمال را قبل از دیدن برچسب می‌گوید، بعد وزن را یک قدم جا‌به‌جا می‌کند."""
        lm = self._lm()
        win = r > 0
        life = not died(trade, r)
        x = trade_features(trade.get("direction"), votes, lm.get("prev"))
        p_win = _head_step(lm["win"], x, win)
        p_life = _head_step(lm["life"], x, life)
        drive = update_drive(lm.get("drive"), p_life, not life)
        lm["drive"] = drive
        point = dict(token=trade_token(trade.get("direction"), votes, win, life),
                     x=[round(v, 4) for v in x], win=int(win), life=int(life),
                     R=round(float(r), 2), p_win=round(p_win, 4), p_life=round(p_life, 4),
                     drive=drive)
        lm["space"] = (lm.get("space") or []) + [point]
        d = 1.0 if str(trade.get("direction")).upper() == "LONG" else -1.0
        lm["prev"] = dict(win=float(win), life=float(life), dir=d)
        return p_win, p_life, drive

    def _predict(self, direction, votes):
        lm = self._lm()
        x = trade_features(direction, votes, lm.get("prev"))
        out = []
        for name in ("win", "life"):
            w = list((lm.get(name) or {}).get("w") or [])
            out.append(0.5 if len(w) != len(x) else _sigmoid(sum(a * b for a, b in zip(w, x))))
        return out[0], out[1]

    def motive(self, action, votes, blocked=False):
        """انگیزهٔ حرکت. حد بازار و سرمایه را رد نمی‌کند و جسارت و اهرم را عوض نمی‌کند."""
        lm = self._lm()
        n = int((lm.get("win") or {}).get("n") or 0)
        drive = float(lm.get("drive") or 0.0)
        if blocked or n < DRIVE_MIN_N:
            return action, "ریاضی هنوز انگیزه ندارد"
        if action in ("LONG", "SHORT"):
            _p_win, p_life = self._predict(action, votes)
            if p_life < LIFE_AVOID:
                return "WAIT", "این قدم شبیه مرگ است؛ نمی‌روم"
            return action, "زندگی همین قدم را راه می‌دهد"
        if drive < DRIVE_MOVE:
            return action, "میل به حرکت هنوز کم است"
        best = None
        for direction in ("LONG", "SHORT"):
            if _organ_net(direction, votes) < 1:
                continue
            _p_win, p_life = self._predict(direction, votes)
            if p_life >= LIFE_MOVE and (best is None or p_life > best[0]):
                best = (p_life, direction)
        if best is None:
            return "WAIT", "هیچ جهتِ زنده‌ای برای حرکت نیست"
        return best[1], "انگیزهٔ زندگی: حرکت"

    def _tongue(self, r, confidence, p_win=None, p_life=None, drive=None):
        """زبان خودش: احتمال وزن است، انتظار همان میانگین R است، اهرم ۲۰ جدا از این وزن می‌ماند."""
        tongue = self.state.setdefault("tongue", {"n": 0, "mean_r": 0.0, "buckets": {}})
        tongue["n"] = int(tongue.get("n") or 0) + 1
        tongue["mean_r"] = float(0.9 * float(tongue.get("mean_r") or 0.0) + 0.1 * r)
        if confidence is not None:
            try:
                bucket = f"{min(0.9, max(0.0, round(float(confidence), 1))):.1f}"
            except (TypeError, ValueError):
                bucket = None
            if bucket is not None:
                cell = tongue.setdefault("buckets", {}).setdefault(bucket, {"n": 0, "hit": 0})
                cell["n"] += 1
                cell["hit"] += int(r > 0)
        belief = ""
        if p_win is not None and p_life is not None:
            belief = f" بردار این توکن پیش از دیدن نتیجه {p_win:.2f} برد و {p_life:.2f} زندگی می‌داد."
        will = ""
        if drive is not None:
            will = f" انگیزهٔ حرکت {float(drive):+.2f} است؛ احتمال به‌تنهایی موجود را راه نمی‌اندازد."
        tongue["sentence"] = (
            f"احتمال وزن است نه قول. انتظار فشردهٔ من {tongue['mean_r']:+.2f}R است. "
            "اهرم ۲۰ مانده. سیگنال ارگان است و ریسک جدا است. "
            "خاطره فقط معاملهٔ موفق است. باخت سیناپس را ضعیف می‌کند و در دفتر خاطره نمی‌ماند. "
            "واژهٔ من عدد معامله است نه کلمه و نه باز. مرگ نقطهٔ فضای یادگیری است، خاطره نیست."
            " زندگی دلیل حرکت است و مرگ همان قدم را پس می‌زند."
            + belief + will
        )

    def consolidate(self):
        """خاطرهٔ خام فشرده می‌شود. دفتر خاطره فقط معامله‌های موفق را نگه می‌دارد."""
        sig = self.state.get("signals") or {}
        if sig:
            latest = max(pd.Timestamp(k) for k in sig)
            keep = {k: v for k, v in sig.items() if latest - pd.Timestamp(k) <= pd.Timedelta(hours=48)}
            if len(keep) > 64:
                keep = {k: keep[k] for k in sorted(keep)[-64:]}
            self.state["signals"] = keep
        self.state["episodes"] = (self.state.get("episodes") or [])[-48:]
        self.state["history"] = (self.state.get("history") or [])[-20:]
        lm = self.state.get("lm")
        if isinstance(lm, dict) and lm.get("space"):
            lm["space"] = lm["space"][-SPACE_MAX:]

    # ---- اعمال روی پیکربندی ذهن (قبل از تصمیم) ----
    def apply(self, cfg):
        oc = cfg.organism
        w = {k: float(np.clip(v * self.state["organ_mult"].get(k, 1.0), oc.weight_min, oc.weight_max)) if v else v
             for k, v in oc.initial_weights.items()}
        base = float(min(cfg.max_risk, max(cfg.min_risk, cfg.base_risk * self.state["boldness"])))
        return replace(cfg, organism=replace(oc, initial_weights=w), base_risk=base)

    def seed_mind(self, mind):
        for s, v in self.state["strategy"].items():
            if s in mind.strat:
                mind.strat[s]["score"] = float(v["score"])

    def summary(self):
        return dict(boldness=round(self.state["boldness"], 3),
                    organ_mult={k: round(v, 3) for k, v in self.state["organ_mult"].items()},
                    nmda=self.state.get("nmda") or {},
                    strategy=self.state["strategy"], learned=len(self.state["seen"]), juice=self.state["juice"],
                    tongue=self.state.get("tongue"), episodes=len(self.state.get("episodes") or []),
                    lm=self._lm_summary(),
                    last=self.state["history"][-5:])

    def _lm_summary(self):
        lm = self.state.get("lm") or {}
        space = lm.get("space") or []
        last = space[-1] if space else None
        return dict(dim=LM_DIM, n=int((lm.get("win") or {}).get("n") or 0),
                    space=len(space), deaths=sum(1 for p in space if not p.get("life")),
                    drive=None if lm.get("drive") is None else round(float(lm.get("drive")), 3),
                    p_win=None if last is None else last.get("p_win"),
                    p_life=None if last is None else last.get("p_life"),
                    token=None if last is None else last.get("token"))
