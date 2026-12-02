import json

import pandas as pd
import pytest

from core.live_learning import BOLD_MAX, MULT_MAX, STEP, LiveLearner
from core.mind import Mind, MindConfig


def _t(entry, r, d="LONG"):
    return dict(entry_time=entry, exit_time="2026-10-12 12:00", direction=d, R=r, pnl=r)


def test_learns_only_closed_once_and_persists(tmp_path):
    L = LiveLearner(tmp_path / "learning_gold.json")
    L.note_signal("2026-10-12 09:00", "LONG", {"respiration": 1.0, "optical": -0.5}, "organism")
    ch = L.learn([_t("2026-10-12 10:00", 2.0), dict(entry_time="x", exit_time=None, direction="LONG", R=None)], 650)
    assert len(ch) == 1 and L.state["boldness"] > 1 and L.state["organ_mult"]["respiration"] > 1
    assert L.state["organ_mult"]["optical"] < 1                     # opposed a winner
    assert L.learn([_t("2026-10-12 10:00", 2.0)]) == []             # same trade never twice
    L.save()
    L2 = LiveLearner(tmp_path / "learning_gold.json")               # survives restart
    assert L2.state["boldness"] == L.state["boldness"] and L2.summary()["learned"] == 1
    assert L2.state["strategy"]["organism"]["n"] == 1


def test_adaptation_capped(tmp_path):
    L = LiveLearner(tmp_path / "l.json")
    for i in range(200):
        L.note_signal(f"2026-01-01 {i % 24:02d}:00" if False else str(pd.Timestamp("2026-01-01") + pd.Timedelta(hours=2 * i)),
                      "LONG", {"respiration": 1.0}, "organism")
        b0 = L.state["boldness"]
        L.learn([_t(str(pd.Timestamp("2026-01-01") + pd.Timedelta(hours=2 * i + 1)), 100.0)])
        assert L.state["boldness"] - b0 <= STEP + 1e-9
    assert L.state["boldness"] == BOLD_MAX and L.state["organ_mult"]["respiration"] == MULT_MAX


def test_apply_keeps_risk_cap_and_seeds_strategy(tmp_path):
    L = LiveLearner(tmp_path / "l.json")
    L.state.update(boldness=1.5, organ_mult={"respiration": 1.3}, strategy={"trend": dict(score=0.4, n=3)})
    cfg = MindConfig()
    c2 = L.apply(cfg)
    assert c2.base_risk <= cfg.max_risk and c2.base_risk > cfg.base_risk
    assert c2.organism.initial_weights["respiration"] == pytest.approx(1.3)
    assert c2.organism.initial_weights["cross"] == 0.0 and cfg.organism.initial_weights["respiration"] == 1.0
    m = Mind(c2); L.seed_mind(m)
    assert m.strat["trend"]["score"] == 0.4


def test_default_learner_is_identity(tmp_path):
    cfg = MindConfig()
    c2 = LiveLearner(tmp_path / "none.json").apply(cfg)
    assert c2.base_risk == cfg.base_risk and c2.organism.initial_weights == cfg.organism.initial_weights


def test_compresses_episodes_and_speaks_expectancy(tmp_path):
    L = LiveLearner(tmp_path / "l.json")
    start = pd.Timestamp("2026-01-01")
    for i in range(80):
        when = start + pd.Timedelta(hours=3 * i)
        L.note_signal(str(when), "LONG", {"respiration": 1.0}, "organism")
        L.learn([_t(str(when + pd.Timedelta(hours=1)), 1.0)])
    assert len(L.state["signals"]) <= 64
    assert len(L.state["episodes"]) <= 48
    assert all(ep["R"] > 0 for ep in L.state["episodes"])
    assert L.state["organ_mult"]["respiration"] > 1
    assert "احتمال وزن است" in L.summary()["tongue"]["sentence"]
    assert L.state["seen"] and len(L.state["seen"]) == 80


def test_losses_weaken_synapse_but_are_not_memories(tmp_path):
    L = LiveLearner(tmp_path / "l.json")
    loss = _t("2026-10-12 10:00", -1.0)
    loss["votes"] = {"motor": 1.0}
    loss["strategy"] = "organism"
    L.learn([loss])
    assert L.state["organ_mult"]["motor"] < 1
    assert L.state.get("episodes") in (None, [])
    assert L.state["nmda"]["motor"]["ltd"] == 1


def test_trade_votes_potentiate_without_signal_log(tmp_path):
    L = LiveLearner(tmp_path / "l.json")
    trade = _t("2026-10-12 10:00", 2.0)
    trade["votes"] = {"motor": 1.0, "optical": 0.0}
    trade["strategy"] = "organism"
    L.learn([trade])
    assert L.state["organ_mult"]["motor"] > 1
    assert "optical" not in L.state["organ_mult"]          # کانال بسته
    assert L.state["nmda"]["motor"]["ltp"] == 1
    assert L.state["strategy"]["organism"]["n"] == 1


def test_signal_lookup_ignores_future(tmp_path):
    L = LiveLearner(tmp_path / "l.json")
    L.note_signal("2026-10-12 11:00", "LONG", {"respiration": 1.0}, "organism")   # after entry → not used
    L.learn([_t("2026-10-12 10:00", 1.0)])
    assert L.state["organ_mult"] == {}


def test_trade_tokens_live_in_a_vector_space(tmp_path):
    L = LiveLearner(tmp_path / "l.json")
    votes = {"respiration": 1.0, "optical": -0.4, "motor": 0.0, "cross": 0.2}
    b0 = L.state["boldness"]
    trade = _t("2026-10-12 10:00", 2.0)
    trade["votes"] = votes
    L.learn([trade])
    point = L.state["lm"]["space"][-1]
    assert point["token"] == "L+-0+W"
    assert len(point["x"]) == 9 and point["x"][0] == 1.0 and point["win"] == 1 and point["life"] == 1
    assert L.state["lm"]["win"]["w"][0] > 0          # بایاس بعد از برد بالا می‌رود
    assert L.state["lm"]["win"]["w"][2] > 0          # علامت تنفس در فضای برد
    assert abs(L.state["boldness"] - b0) <= STEP + 1e-9
    assert "نه کلمه و نه باز" in L.summary()["tongue"]["sentence"]
    assert L.summary()["lm"]["token"] == "L+-0+W"


def test_death_is_a_point_not_a_memory(tmp_path):
    L = LiveLearner(tmp_path / "l.json")
    alive_loss = _t("2026-10-12 10:00", -1.0)
    alive_loss["votes"] = {"motor": 1.0}
    alive_loss["reason"] = "stop"
    death = _t("2026-10-12 13:00", -1.0)
    death["reason"] = "liquidation"
    death["votes"] = {"respiration": 1.0}
    L.learn([alive_loss, death])
    assert L.state.get("episodes") in (None, [])
    tokens = [p["token"] for p in L.state["lm"]["space"]]
    assert tokens == ["L00+0X", "L+000D"]
    assert L.state["lm"]["space"][0]["life"] == 1 and L.state["lm"]["space"][1]["life"] == 0
    assert L.summary()["lm"]["deaths"] == 1
    ruin = _t("2026-10-12 16:00", -2.5)
    L.learn([ruin])
    assert L.state["lm"]["space"][-1]["token"].endswith("D")
    assert L.state["lm"]["space"][-1]["life"] == 0
    assert L.state["lm"]["drive"] < 0


def _repeat(L, start, n, r, votes, reason=None, direction="LONG"):
    for i in range(n):
        when = str(start + pd.Timedelta(hours=i))
        trade = _t(when, r, direction)
        trade["votes"] = votes
        if reason:
            trade["reason"] = reason
        L.learn([trade])


def test_life_is_a_reason_to_move_and_death_is_not(tmp_path):
    alive = LiveLearner(tmp_path / "alive.json")
    votes = {"respiration": 1.0}
    _repeat(alive, pd.Timestamp("2026-01-01"), 40, 1.0, votes)
    assert alive.state["boldness"] <= BOLD_MAX
    assert alive.state["lm"]["drive"] >= 0.25
    assert "انگیزه" in alive.summary()["tongue"]["sentence"]
    moved, why = alive.motive("WAIT", votes, blocked=False)
    assert moved == "LONG" and "حرکت" in why
    stayed, _ = alive.motive("WAIT", votes, blocked=True)
    assert stayed == "WAIT"

    dead = LiveLearner(tmp_path / "dead.json")
    _repeat(dead, pd.Timestamp("2026-02-01"), 40, -3.0, votes, reason="liquidation")
    assert dead.state.get("episodes") in (None, [])
    refused, why = dead.motive("LONG", votes, blocked=False)
    assert refused == "WAIT" and "مرگ" in why
    assert dead.state["boldness"] >= 0.5
