#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_run_pace.py — 独立账号先验与局内发育/撞顶预测模块（ev.run_pace）确定性单测

覆盖：
1. 离线经验贝叶斯先验聚合：冷启动 n=0 退回理论先验、n=1 vs n=12 平滑收敛、右删失补偿、流派分桶隔离、弃局过滤；
2. 局内流速融合：老剧本 ch5 未注入严格 0.000 零漂移；雪原 W1~W6 先验与面板斜率平滑过渡；
3. 三处统一上限 EV 接入：events.py 剧情 +上限、calc_blizzard_cap_ev_single、calc_blizzard_great_cap_ev 单调性与可加性；
4. 外层注入与离线隔离：live_coach.load_account_pace_profiles 临时目录测试 & LogMirror 离线模式零磁盘注入。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(TESTS_DIR)
SRC_DIR = os.path.join(PROJECT_ROOT, "src")
for _p in (TESTS_DIR, SRC_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ev_engine as ev  # noqa: E402
import live_coach as lc  # noqa: E402
from log_mirror import LiveLogMirror  # noqa: E402
from _ev_fixtures import make_state as _fx_make_state  # noqa: E402


def _make_run_record(
    *,
    run_id: str,
    cid: int = 6,
    my_eid: str = "115689",
    stat_val: int = 1800,
    prop_max_val: int = 2400,
    capped_dims: tuple[int, ...] = (),
    store_cnt: int = 120,
    slot_cnt: int = 0,
    ended_at: str = "2026-12-28 20:00:00",
) -> dict:
    final_stats = {}
    prop_max = {}
    capped_names = []
    name_map = {101: "投射", 102: "组织", 103: "防守", 104: "体能", 105: "运控", 106: "意识"}
    for k in range(101, 107):
        if k in capped_dims:
            final_stats[str(k)] = prop_max_val
            prop_max[str(k)] = prop_max_val
            capped_names.append(name_map[k])
        else:
            final_stats[str(k)] = stat_val
            prop_max[str(k)] = prop_max_val
    return {
        "run_id": run_id,
        "chapter_cfg_id": cid,
        "my_eid": my_eid,
        "final_stats": final_stats,
        "prop_max": prop_max,
        "capped_stats": capped_names,
        "stat_sum": sum(final_stats.values()),
        "normal_store_buy_cnt": store_cnt,
        "slot_machine_cnt": slot_cnt,
        "ended_at": ended_at,
    }


def _make_bliz_state(
    *,
    cid: int = 6,
    exp_round: int = 24,
    round_no: int = 17,
    props: dict | None = None,
    prop_max: dict | None = None,
    gold: int = 420,
    lineup: list[int] | None = None,
    **overrides,
) -> dict:
    st = _fx_make_state(
        chapter_cfg_id=cid,
        season_id=2 if cid in (6, 7) else 1,
        exp_round=exp_round,
        round_no=round_no,
        ps=110,
        gold=gold,
        props=props or {k: 1200 for k in range(101, 107)},
        prop_max=prop_max or {k: 2100 for k in range(101, 107)},
        lineup=lineup or [1004, 1019, 1045, 1041, 1011],
        char_id=(lineup or [1004])[0],
    )
    st.update(overrides)
    return st


class TestAccountPriorAggregation(unittest.TestCase):
    def test_cold_start_returns_theory_only(self):
        prior = ev.build_account_pace_prior([], chapter_cfg_id=6, archetype="store")
        self.assertEqual(prior["sample_n"], 0)
        self.assertEqual(prior["prior_pace_scale"], 1.0)
        self.assertEqual(prior["source"], "theory_only")

    def test_empirical_bayes_smoothing_and_bucket_isolation(self):
        # 1 局极高样本 vs 12 局极高样本：n=1 应被 k=3 强阻尼，n=12 更接近实测水平
        whale_runs = [
            _make_run_record(
                run_id=f"w_{i:02d}",
                cid=6,
                stat_val=2300,
                prop_max_val=2500,
                capped_dims=(101, 105),
                store_cnt=130,
                ended_at=f"2026-12-{10+i:02d} 20:00:00",
            )
            for i in range(12)
        ]
        # 混入训练流低分局 + 中途弃局 + 副号记录，校验严格过滤与分桶隔离
        mixed_runs = whale_runs + [
            _make_run_record(run_id="train_low", cid=6, stat_val=1450, store_cnt=10),
            _make_run_record(run_id="aborted", cid=6, stat_val=800, store_cnt=120),
            _make_run_record(run_id="other_acc", cid=6, my_eid="999999", stat_val=1300, store_cnt=120),
        ]

        p1 = ev.build_account_pace_prior(whale_runs[:1], chapter_cfg_id=6, archetype="store", my_eid="115689")
        p12 = ev.build_account_pace_prior(mixed_runs, chapter_cfg_id=6, archetype="store", my_eid="115689")
        p_train = ev.build_account_pace_prior(mixed_runs, chapter_cfg_id=6, archetype="training", my_eid="115689")

        self.assertEqual(p1["sample_n"], 1)
        self.assertEqual(p12["sample_n"], 12)
        self.assertGreater(p1["prior_pace_scale"], 1.0)
        self.assertGreater(p12["prior_pace_scale"], p1["prior_pace_scale"])
        self.assertEqual(p12["historical_cap_hit_rate"], 1.0)
        self.assertEqual(p_train["sample_n"], 1)
        self.assertLess(p_train["prior_pace_scale"], 1.05)

    def test_right_censoring_compensation_monotonic(self):
        uncapped = _make_run_record(run_id="u", stat_val=2000, prop_max_val=2500, capped_dims=())
        capped = _make_run_record(run_id="c", stat_val=2000, prop_max_val=2500, capped_dims=())
        capped["prop_max"]["101"] = 2000
        capped["prop_max"]["102"] = 2000
        capped["capped_stats"] = ["投射", "组织"]
        raw_u, cnt_u = ev.estimate_run_censored_raw_total(uncapped)
        raw_c, cnt_c = ev.estimate_run_censored_raw_total(capped)
        self.assertEqual(cnt_u, 0)
        self.assertEqual(cnt_c, 2)
        self.assertGreater(raw_c, raw_u)

    def test_build_prior_table_keys(self):
        runs = [
            _make_run_record(run_id="s1", cid=6, stat_val=2000, store_cnt=120),
            _make_run_record(run_id="t1", cid=6, stat_val=1550, store_cnt=12),
            _make_run_record(run_id="g1", cid=5, stat_val=1650, store_cnt=8, slot_cnt=15),
        ]
        tbl = ev.build_account_pace_prior_table(runs, my_eid="115689")
        self.assertIn("ch6:store", tbl)
        self.assertIn("ch6:training", tbl)
        self.assertIn("ch5:gacha", tbl)
        self.assertNotIn("ch7:store", tbl)


class TestOnlinePaceAndUnifiedCapEV(unittest.TestCase):
    def test_ch5_strict_zero_drift_without_injected_prior(self):
        strat = ev.load_strategy("training_flow")
        st_ch5 = _fx_make_state(
            chapter_cfg_id=5,
            season_id=1,
            exp_round=22,
            round_no=16,
            props={k: 1350 for k in range(101, 107)},
            prop_max={k: 1700 for k in range(101, 107)},
        )
        pace, meta = ev.estimate_run_pace_multiplier(st_ch5, strat)
        self.assertEqual(pace, 1.0)
        self.assertFalse(meta["has_prior"])

        mu, sig, _ = ev.predict_dim_remaining_raw_flow(101, st_ch5, strat, 12)
        ref_mu, ref_sig = ev.estimate_cap_raw_flow(12)
        self.assertEqual(mu, ref_mu)
        self.assertEqual(sig, ref_sig)

    def test_midgame_prior_boosts_late_blooming_whale_in_w3(self):
        store_strat = ev.load_strategy("store_flow")
        # W3 中期面板偏慢（前慢后快商店流），无先验易低估，注入 15k 大佬先验后准确抬升
        st_base = _make_bliz_state(
            cid=6,
            exp_round=19,
            round_no=14,
            props={k: 950 for k in range(101, 107)},
            prop_max={k: 1950 for k in range(101, 107)},
            gold=380,
            store_ppa={2: 35, 3: 35},
        )
        st_whale = dict(
            st_base,
            player_pace_profile={
                "sample_n": 12,
                "chapter_cfg_id": 6,
                "archetype": "store",
                "prior_pace_scale": 1.42,
                "source": "warroom_bayes",
            },
        )
        st_rookie = dict(
            st_base,
            player_pace_profile={
                "sample_n": 12,
                "chapter_cfg_id": 6,
                "archetype": "store",
                "prior_pace_scale": 0.80,
                "source": "warroom_bayes",
            },
        )

        pace_r, _ = ev.estimate_run_pace_multiplier(st_rookie, store_strat)
        pace_b, _ = ev.estimate_run_pace_multiplier(st_base, store_strat)
        pace_w, _ = ev.estimate_run_pace_multiplier(st_whale, store_strat)
        self.assertLess(pace_r, pace_b)
        self.assertGreater(pace_w, pace_b)

        ev_r = ev.calc_blizzard_great_cap_ev(
            st_rookie, store_strat, next_bliz=21, delta_cap_g=50, success_cap_g=50, rem_tr_g=16, cid=6
        )
        ev_w = ev.calc_blizzard_great_cap_ev(
            st_whale, store_strat, next_bliz=21, delta_cap_g=50, success_cap_g=50, rem_tr_g=16, cid=6
        )
        self.assertGreater(ev_w, ev_r)

    def test_story_event_cap_ev_distinguishes_whale_vs_rookie_in_ch6(self):
        store_strat = ev.load_strategy("store_flow")
        train_strat = ev.load_strategy("training_flow")
        # 模拟 W4（R28）薪火之灯类 +100 上限事件 vs +60 体力（当前体力充裕场景）
        ev_db = {
            "999001": {
                "name": "测试上限抉择",
                "branches": {
                    "1": {"label": "突破上限", "max_props": {"101": 100}},
                    "2": {"label": "小幅属性", "props": {"101": 20}},
                },
            }
        }
        st_rookie = _make_bliz_state(
            cid=6,
            exp_round=28,
            round_no=20,
            props={k: 1100 for k in range(101, 107)},
            prop_max={k: 2200 for k in range(101, 107)},
            gold=120,
            lineup=[1001, 1002, 1003, 1005, 1006],
            player_pace_profile={
                "sample_n": 10,
                "chapter_cfg_id": 6,
                "archetype": "training",
                "prior_pace_scale": 0.80,
            },
        )
        st_whale = _make_bliz_state(
            cid=6,
            exp_round=28,
            round_no=20,
            props={k: 1580 for k in range(101, 107)},
            prop_max={101: 2100, 102: 2400, 103: 2400, 104: 2400, 105: 2400, 106: 2400},
            gold=620,
            store_ppa={2: 50, 3: 50},
            lineup=[1004, 1019, 1045, 1041, 1011],
            player_pace_profile={
                "sample_n": 12,
                "chapter_cfg_id": 6,
                "archetype": "store",
                "prior_pace_scale": 1.40,
            },
        )

        res_r = ev.evaluate_story_event("999001", "测试上限抉择", st_rookie, train_strat, ev_db)
        res_w = ev.evaluate_story_event("999001", "测试上限抉择", st_whale, store_strat, ev_db)
        opt1_r = next(o for o in res_r["scored_options"] if o["b_idx"] == "1")
        opt1_w = next(o for o in res_w["scored_options"] if o["b_idx"] == "1")
        self.assertLess(opt1_r["ev"], 10.0)
        self.assertGreater(opt1_w["ev"], 80.0)

    def test_cap_gain_ev_additivity_and_hit_prob_bounds(self):
        store_strat = ev.load_strategy("store_flow")
        st = _make_bliz_state(
            cid=6,
            exp_round=32,
            round_no=22,
            props={k: 1650 for k in range(101, 107)},
            prop_max={k: 2100 for k in range(101, 107)},
            gold=450,
            store_ppa={2: 40, 3: 40},
        )
        ev_50, p_hit = ev.calc_cap_gain_ev_single(101, 50, st, store_strat, rem_trains=10)
        st_plus50 = dict(st, prop_max={**st["prop_max"], 101: 2150})
        ev_next50, _ = ev.calc_cap_gain_ev_single(101, 50, st_plus50, store_strat, rem_trains=10)
        ev_100, _ = ev.calc_cap_gain_ev_single(101, 100, st, store_strat, rem_trains=10)

        self.assertAlmostEqual(ev_50 + ev_next50, ev_100, places=5)
        self.assertGreaterEqual(p_hit, 0.0)
        self.assertLessEqual(p_hit, 1.0)

        p_prob = ev.predict_dim_cap_hit_prob(101, st, store_strat, rem_trains=10)
        self.assertAlmostEqual(p_prob, p_hit, places=6)

        st_capped = dict(st, props={**st["props"], 101: 2100})
        self.assertEqual(ev.predict_dim_cap_hit_prob(101, st_capped, store_strat, rem_trains=10), 1.0)


class TestLiveInjectionIsolation(unittest.TestCase):
    def test_load_account_pace_profiles_and_log_mirror_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            # 1. 空目录返回空表，零报错
            lc.clear_profile_caches()
            self.assertEqual(lc.load_account_pace_profiles(base_dir=td), {})

            # 2. 离线回放 LogMirror(track_profiles=False) 绝不注入 player_pace_profiles
            runs_dir = os.path.join(td, "data", "runs")
            os.makedirs(runs_dir, exist_ok=True)
            runs_path = os.path.join(runs_dir, "detailed_runs.json")
            with open(runs_path, "w", encoding="utf-8") as f:
                json.dump(
                    [_make_run_record(run_id=f"r{i}", cid=6, stat_val=2050, store_cnt=125) for i in range(4)],
                    f,
                    ensure_ascii=False,
                )

            m_offline = LiveLogMirror(td, profile_base_dir=td, track_profiles=False)
            self.assertNotIn("player_pace_profiles", m_offline.state)

            # 3. 实时运行态 LiveLogMirror(track_profiles=True) 自动注入且可被 resolve_player_pace_profile 解析
            lc.clear_profile_caches()
            m_live = LiveLogMirror(td, profile_base_dir=td, track_profiles=True)
            profs = m_live.state.get("player_pace_profiles") or {}
            self.assertIn("ch6:store", profs)
            self.assertEqual(profs["ch6:store"]["sample_n"], 4)

            m_live.state["chapter_cfg_id"] = 6
            resolved = ev.resolve_player_pace_profile(m_live.state, ev.load_strategy("store_flow"))
            self.assertIsNotNone(resolved)
            self.assertEqual(resolved["sample_n"], 4)


if __name__ == "__main__":
    unittest.main()
