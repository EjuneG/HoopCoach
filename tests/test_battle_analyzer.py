#!/usr/bin/env python3
"""
tests/test_battle_analyzer.py — 统一战报引擎 (battle_analyzer.py) 单元测试

覆盖：
  1. 技能拆口 (N行为(M金)+K被动) 与协会赛整百投射加成
  2. 协会赛 away 视角自动翻转与 BO3 系列赛归组
  3. 严禁触碰加密 K3_PVP_REPLAY 目录硬拦截
  4. PVP 三层战报结构（诊断告警 / BoxScore / 技能触发与 0 触发 / 士气与关键回合）
  5. 圣山模拟战流式日志解析：full vs skipped (ForceFinishMatch)、破盾节点与大招时间轴
  6. 角色跨场聚合与多成卡版本指纹对比
  7. 增量水印零重扫、短标签持久化与空目录冷启动零崩溃
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(REPO_ROOT, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import battle_analyzer as ba


def _make_player(
    role_id: int,
    card_cfg_id: int,
    rank: int,
    shoot: int = 1500,
    jump: int = 2000,
    skills: list[int] | None = None,
    suit: int = 4,
) -> dict:
    return {
        "role_id": role_id,
        "card_cfg_id": card_cfg_id,
        "rank": rank,
        "star_level": 3,
        "duty_suit": [suit, suit, suit, suit, suit],
        "skill_cfg_id_list": skills
        if skills is not None
        else [6800103, 6400102, 210252, 210244, card_cfg_id * 1000 + 1, (card_cfg_id + 1000) * 1000 + 1, 3000015],
        "property": {
            "101": shoot,
            "102": jump,
            "103": 1600,
            "104": 1500,
            "105": 1700,
            "106": 1800,
        },
    }


def _make_stat(pts: int, fg: int = 3, fga: int = 6, reb: int = 2, orb: int = 1, tov: int = 0) -> dict:
    return {
        "PTS": pts,
        "FG": fg,
        "FGA": fga,
        "EPM": fg,
        "EPA": fga,
        "TPM": 0,
        "TPA": 0,
        "REB": reb,
        "ORB": orb,
        "AST": 2,
        "STL": 1,
        "BLK": 0,
        "CGFS": 2,
        "TOV": tov,
        "SKC": 2,
        "LKC": 1,
        "JKC": 3,
    }


def _make_sample_replay(
    match_id: str,
    home_role: int,
    away_role: int,
    home_score: int,
    away_score: int,
    home_c_jump: int = 2000,
    away_c_jump: int = 1800,
    home_pg_rank: int = 10200,
    home_pg_shoot: int = 1580,
    match_reason: int = 2,
    match_template_id: int = 9,
    home_pvp_score: int | None = 5280,
    away_pvp_score: int | None = 5350,
) -> dict:
    home_ids = [1030, 1007, 1013, 1024, 1046]
    away_ids = [1004, 1011, 1012, 1008, 1005]
    players = []
    for i, cid in enumerate(home_ids):
        players.append(
            _make_player(
                role_id=home_role,
                card_cfg_id=cid,
                rank=home_pg_rank if i == 0 else 10000,
                shoot=home_pg_shoot if i == 0 else 1450,
                jump=home_c_jump if i == 4 else 1950,
            )
        )
    for i, cid in enumerate(away_ids):
        players.append(
            _make_player(
                role_id=away_role,
                card_cfg_id=cid,
                rank=9900,
                shoot=1400,
                jump=away_c_jump if i == 4 else 1900,
            )
        )

    stats = [
        _make_stat(pts=home_score // 5 + (home_score % 5 if i == 0 else 0), reb=2, tov=2 if i == 1 else 0)
        for i in range(5)
    ] + [
        _make_stat(pts=away_score // 5 + (away_score % 5 if i == 0 else 0), reb=4, orb=2)
        for i in range(5)
    ]

    battle_info: dict = {
        "match_reason": match_reason,
        "match_template_id": match_template_id,
    }
    if home_pvp_score is not None and away_pvp_score is not None:
        battle_info["home_pvp_score"] = home_pvp_score
        battle_info["away_pvp_score"] = away_pvp_score

    return {
        "match_id": match_id,
        "pre_match_data": {
            "battle_info": battle_info,
            "meta_data": {
                "home_team_name": "主队测试",
                "away_team_name": "客队测试",
                "home_team_rank": 50200,
                "away_team_rank": 49500,
                "home_team_all_property_effect_list": [
                    {"source_type": 1, "source_id": 10107, "match_player_all_property_tbl": {"3": 0.06}}
                ],
                "away_team_all_property_effect_list": [],
                "players": players,
            }
        },
        "post_match_data": {
            "score_data": {"home_score": home_score, "away_score": away_score},
            "mvp_player_info": {
                "home_mvp": 1,
                "away_mvp": 6,
                "home_player_mvp_score_tbl": [75, 60, 55, 50, 48],
                "away_player_mvp_score_tbl": {"6": 70, "7": 50, "8": 45, "9": 40, "10": 35},
            },
            "statistics": stats,
        },
        "in_match_data": {
            "rounds": [
                {"round_idx": 1, "period_idx": 1, "period_left_time": 230, "home_off": True, "home_score": 2, "away_score": 0, "round_end_reason": 1},
                {"round_idx": 2, "period_idx": 1, "period_left_time": 215, "home_off": False, "home_score": 2, "away_score": 3, "round_end_reason": 1},
                {"round_idx": 3, "period_idx": 2, "period_left_time": 12, "home_off": True, "home_score": home_score, "away_score": away_score, "round_end_reason": 1, "is_match_burst": True},
            ],
            "steps": [
                {
                    "step_idx": 1,
                    "round_idx": 1,
                    "core_player_idx": 1,
                    "versus": {"versus": 1011, "versus_off_player_idx": 1, "versus_def_player_idx": 6, "restrain_ratio": 0.1},
                },
                {
                    "step_idx": 2,
                    "round_idx": 2,
                    "core_player_idx": 6,
                    "versus": {"versus": 1014, "versus_off_player_idx": 6, "versus_def_player_idx": 1, "restrain_ratio": 0.0},
                },
            ],
            "skills": [
                {"player_idx": 1, "round_idx": 1, "step_idx": 1, "skill_info": {"skill_id": 1030001}},
                {"player_idx": 1, "round_idx": 1, "step_idx": 1, "skill_info": {"skill_id": 210252}},
                {"player_idx": 6, "round_idx": 2, "step_idx": 2, "skill_info": {"skill_id": 1004001}},
            ],
            "ultimate_skill": {
                "2": [
                    {
                        "player_idx": 2,
                        "round_idx": 2,
                        "step_idx": 2,
                        "skill_id": 1007001,
                        "fail_params": {"fail_type": "condition_is_not_met"},
                    }
                ]
            },
            "morale": [
                {"round": 1, "step": 1, "team_name": 1, "morale_val": 25},
                {"round": 2, "step": 2, "team_name": 2, "morale_val": 30},
            ],
        },
    }


SAMPLE_HM_LOG = """\
[12-07 17:23:44]:[INFO][t=100ms][f=1]    [NETWORK]    dispatch:    match_mirror.sc_point_challenge_match_result    {
  chapter_id = 1003,
  level = 5,
  new_mark = true,
  new_rank = 345,
  ok = true,
  total_point = 274086
}
[12-07 17:23:46]:[INFO]InitBossBuffFx:    1003    15    6
[12-07 17:23:50]:[INFO] [UIManager] OpenUIView 90 true ui.view.match.match_show_boss_entrance_pop_view
[12-07 17:23:55]:[INFO] [UIManager] OpenUIView 91 true ui.view.match.match_game_play_jump_ball_view
[12-07 17:23:55]:[LuaApp]所有路径都没有找到Lua文件, fileName = performance/skill_210386
[12-07 17:23:55]:[LuaApp]所有路径都没有找到Lua文件, fileName = performance/skill_210388
[12-07 17:23:57]:[INFO] [UIManager] OpenUIView 92 true ui.view.match.mainview.match_main_view
[12-07 17:24:02]:[LuaApp]所有路径都没有找到Lua文件, fileName = performance/skill_210388
[12-07 17:24:10]:[LuaApp]所有路径都没有找到Lua文件, fileName = performance/skill_1013
[12-07 17:24:11]:[INFO]触发的时候有大招,step_id=    40
[12-07 17:24:11]:[INFO]触发的时候有大招,step_id=    40
[12-07 17:24:35]:[LuaApp]所有路径都没有找到Lua文件, fileName = performance/skill_1011
[12-07 17:24:36]:[INFO]触发的时候有大招,step_id=    72
[12-07 17:24:36]:[AudioMgr] PostEvent no such event UI_LEGEND_CHALLENGE_BREAK
[12-07 17:24:38]:[INFO] [UIManager] OpenUIView 100 true ui.view.match.match_boss_debuff_pop_view
...ipt\\match\\view\\cutscene\\handler\\cutscene_boss_reduce.lua:31: in function <cutscene_boss_reduce.lua:23>
[12-07 17:24:40]:[INFO] [UIManager] CloseUIView 101 ui.view.match.match_boss_debuff_pop_view
...match_boss_debuff_pop_view.lua:94: in function 'ui.view.match.match_boss_debuff_pop_view.CutInAnimPlayFinish'
[12-07 17:26:12]:[INFO][MATCH_DEBUG]MatchFinish:    43    42
[12-07 17:26:20]:[INFO][NETWORK]    request_call:    match_mirror.cs_get_point_challenge_rank    {chapter_id = 1003}
[12-07 17:30:00]:[INFO][t=200ms][f=2]    [NETWORK]    dispatch:    match_mirror.sc_point_challenge_match_result    {
  chapter_id = 1003,
  level = 4,
  new_mark = false,
  new_rank = 280,
  ok = true,
  total_point = 252176
}
[12-07 17:30:02]:[INFO]InitBossBuffFx:    1003    14    5
[12-07 17:30:12]:[LuaApp]所有路径都没有找到Lua文件, fileName = performance/skill_1042
[12-07 17:30:13]:[INFO]触发的时候有大招,step_id=    28
[12-07 17:30:22]:[INFO][MATCH_DEBUG]MatchFinish:    29    37
\t...\\ui\\view\\match\\progress_opt\\match_skip_stage_manager.lua:621: in method 'ForceFinishMatch'
[12-07 17:30:22]:[INFO] [UIManager] OpenUIView 200 true ui.view.match.match_point_challenge_win_pop_view
...cutscene_match_game_over.lua:28: in function 'match.view.cutscene.handler.cutscene_match_game_over.Play'
[12-07 17:30:30]:[INFO][NETWORK]    request_call:    match_mirror.cs_get_point_challenge_rank    {chapter_id = 1003}
[12-07 17:35:00]:[INFO][t=300ms][f=3]    [NETWORK]    dispatch:    match_mirror.sc_point_challenge_match_result    {
  chapter_id = 1003,
  level = 5,
  new_mark = false,
  new_rank = 345,
  ok = true,
  total_point = 198000
}
[12-07 17:35:02]:[INFO]InitBossBuffFx:    1003    15    6
[12-07 17:35:12]:[LuaApp]所有路径都没有找到Lua文件, fileName = performance/skill_1042
[12-07 17:35:13]:[INFO]触发的时候有大招,step_id=    28
[12-07 17:35:22]:[INFO][MATCH_DEBUG]MatchFinish:    35    43
\t...\\ui\\view\\match\\progress_opt\\match_skip_stage_manager.lua:621: in method 'ForceFinishMatch'
[12-07 17:35:30]:[INFO][NETWORK]    request_call:    match_mirror.cs_get_point_challenge_rank    {chapter_id = 1003}
[12-07 17:40:00]:[INFO][t=400ms][f=4]    [NETWORK]    dispatch:    match_mirror.sc_point_challenge_match_result    {
  chapter_id = 1004,
  level = 5,
  new_mark = true,
  new_rank = 180,
  ok = true,
  total_point = 213686
}
[12-07 17:40:02]:[INFO]InitBossBuffFx:    1004    20    6
\t...\\ui\\view\\match\\progress_opt\\match_skip_stage_manager.lua:653: in method '_DoJumpTo'
[12-07 17:40:15]:[INFO] [UIManager] OpenUIView 13076 ui.view.match.mainview.match_main_view
\t...\\ui\\view\\match\\progress_opt\\match_skip_stage_manager.lua:653: in method '_DoJumpTo'
[12-07 17:41:24]:[AudioMgr] PostEvent no such event UI_LEGEND_CHALLENGE_BREAK
[12-07 17:42:35]:[INFO][MATCH_DEBUG]MatchFinish:    38    37
\t...\\ui\\view\\match\\progress_opt\\match_skip_stage_manager.lua:621: in method 'ForceFinishMatch'
[12-07 17:42:40]:[INFO][NETWORK]    request_call:    match_mirror.cs_get_point_challenge_rank    {chapter_id = 1004}
[12-07 17:45:00]:[INFO][t=500ms][f=5]    [NETWORK]    dispatch:    match_mirror.sc_point_challenge_match_result    {
  chapter_id = 1004,
  level = 5,
  new_mark = false,
  new_rank = 210,
  ok = true,
  total_point = 260094
}
[12-07 17:45:02]:[INFO]InitBossBuffFx:    1004    20    6
[12-07 17:45:12]:[INFO] [UIManager] OpenUIView 13076 ui.view.match.mainview.match_main_view
[12-07 17:45:18]:[INFO] [UIManager] CloseUIView 13200
\t...\\ui\\view\\match\\progress_opt\\match_skip_stage_manager.lua:653: in method '_DoJumpTo'
[12-07 17:45:29]:[INFO][MATCH_DEBUG]MatchFinish:    43    43
\t...\\ui\\view\\match\\progress_opt\\match_skip_stage_manager.lua:621: in method 'ForceFinishMatch'
[12-07 17:45:35]:[INFO][NETWORK]    request_call:    match_mirror.cs_get_point_challenge_rank    {chapter_id = 1004}
"""


class TestBattleAnalyzer(unittest.TestCase):
    def test_classify_skill_ids_and_guild_war_bonus(self):
        cls = ba.classify_skill_ids([6800103, 6400103, 6500102, 210252, 210244, 1030001, 2030001, 3000015])
        self.assertEqual(cls["action_count"], 3)
        self.assertEqual(cls["gold_action_count"], 2)
        self.assertEqual(cls["passive_count"], 2)
        self.assertEqual(cls["summary_text"], "3行为(2金)+2被动")

        b_scorer = ba.calc_guild_war_shoot_bonus(1980, is_scorer=True)
        # 1200..1599: 4*2.0=8.0; 1600..1999: 3*2.5=7.5 -> 15.5%; gap=20 -> near_threshold=True
        self.assertEqual(b_scorer["bonus_pct"], 15.5)
        self.assertEqual(b_scorer["next_target"], 2000)
        self.assertEqual(b_scorer["gap"], 20)
        self.assertTrue(b_scorer["near_threshold"])

        b_sup = ba.calc_guild_war_shoot_bonus(1650, is_scorer=False)
        # 1200..1599: 4*1.0=4.0; >=1600: 0 -> wait tiers=(1650-1200)//100=4 -> 4.0%
        self.assertEqual(b_sup["bonus_pct"], 4.0)
        self.assertFalse(b_sup["near_threshold"])

    def test_group_pvp_away_perspective_bo3_and_true_guild_war_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            docs = os.path.join(tmp, "Documents")
            gp_dir = os.path.join(docs, "ob_115689", "65e0_116308", "2026_11_07_05")
            gw_dir = os.path.join(docs, "ob_115689", "GUILD_WAR_CRITICAL_REPORT")
            k3_dir = os.path.join(docs, "ob_115689", "K3_PVP_REPLAY")
            os.makedirs(gp_dir, exist_ok=True)
            os.makedirs(gw_dir, exist_ok=True)
            os.makedirs(k3_dir, exist_ok=True)

            # 假造一个加密目录里的 JSON，必须被硬拦截
            with open(os.path.join(k3_dir, "forbidden.json"), "w", encoding="utf-8") as f:
                json.dump(_make_sample_replay("forb1", 115689, 999999, 50, 10), f)

            # 小组杯赛 BO3 (match_reason=15)：我方 115689 在 away 客队
            g1 = _make_sample_replay(
                "gp_g1", home_role=116308, away_role=115689, home_score=28, away_score=38,
                away_c_jump=1820, match_reason=15, match_template_id=27,
                home_pvp_score=None, away_pvp_score=None,
            )
            g2 = _make_sample_replay(
                "gp_g2", home_role=116308, away_role=115689, home_score=34, away_score=26,
                away_c_jump=1820, match_reason=15, match_template_id=27,
                home_pvp_score=None, away_pvp_score=None,
            )
            with open(os.path.join(gp_dir, "group_pvp_116308-115689_bo3_1_sub_1_1793999107.json"), "w", encoding="utf-8") as f:
                json.dump(g1, f)
            with open(os.path.join(gp_dir, "group_pvp_116308-115689_bo3_2_sub_1_1793999108.json"), "w", encoding="utf-8") as f:
                json.dump(g2, f)

            # 真正协会赛 (GUILD_WAR_CRITICAL_REPORT)：home PG 投射 1580 距 1600 差 20，应触发协会赛投射卡线
            gw1 = _make_sample_replay(
                "gw_real1", home_role=115689, away_role=222222, home_score=40, away_score=32,
                home_pg_shoot=1580, match_reason=16, match_template_id=99,
                home_pvp_score=None, away_pvp_score=None,
            )
            with open(os.path.join(gw_dir, "guild_war_115689-222222_1796000001.json"), "w", encoding="utf-8") as f:
                json.dump(gw1, f)

            bdir = os.path.join(tmp, "battles_cache")
            res = ba.sync_battles(docs_root=docs, log_dir=None, data_dir=bdir)
            self.assertEqual(res["total"], 3)
            self.assertEqual(res["parsed_files"], 3)

            # 第二次增量同步必须零重扫
            res2 = ba.sync_battles(docs_root=docs, log_dir=None, data_dir=bdir)
            self.assertEqual(res2["parsed_files"], 0)
            self.assertEqual(res2["skipped_files"], 3)

            ov = ba.load_battles_overview(data_dir=bdir)
            self.assertEqual(ov["counts"]["group_pvp"], 2)
            self.assertEqual(ov["counts"]["guild_war"], 1)
            self.assertEqual(len(ov["bo3_series"]), 1)

            g1_detail = ba.load_battle_detail("gp_gp_g1", data_dir=bdir)
            self.assertIsNotNone(g1_detail)
            assert g1_detail is not None
            self.assertEqual(g1_detail["mode"], "group_pvp")
            self.assertEqual(g1_detail["my_side"], "away")
            self.assertTrue(g1_detail["win"])
            self.assertEqual(g1_detail["my_score"], 38)
            self.assertEqual(g1_detail["opp_score"], 28)
            self.assertEqual(g1_detail["my_team_name"], "客队测试")
            # 小组杯赛绝不能误挂协会赛投射卡线
            self.assertFalse(any(a["code"] == "gw_shoot_threshold" for a in g1_detail["alerts"]))
            self.assertIsNone(g1_detail["my_players"][0]["guild_war_bonus"])
            # 我方 C 弹跳 1820 < 1900 应触发告警（供独立提升建议专区消费）
            self.assertTrue(any(a["code"] == "low_c_jump" for a in g1_detail["alerts"]))
            self.assertEqual(len(g1_detail["series_info"]["games"]), 2)

            # 真正协会赛保留投射卡线计算
            gw_detail = ba.load_battle_detail("gw_gw_real1", data_dir=bdir)
            self.assertIsNotNone(gw_detail)
            assert gw_detail is not None
            self.assertEqual(gw_detail["mode"], "guild_war")
            self.assertIsNotNone(gw_detail["my_players"][0]["guild_war_bonus"])
            self.assertTrue(any(a["code"] == "gw_shoot_threshold" for a in gw_detail["alerts"]))

    def test_pvp_detail_triggers_timeline_and_character_versions(self):
        with tempfile.TemporaryDirectory() as tmp:
            docs = os.path.join(tmp, "Documents")
            pvp_dir = os.path.join(docs, "ob_115689", "c5cc_115689_match_detail", "2026_12_04", "15-02-23_1")
            os.makedirs(pvp_dir, exist_ok=True)

            # 同角色 1030 两张不同成卡（评分/投射不同）
            m1 = _make_sample_replay("pvp_m1", 115689, 222222, 42, 34, home_pg_rank=10000, home_pg_shoot=1500)
            m2 = _make_sample_replay("pvp_m2", 115689, 333333, 40, 30, home_pg_rank=10500, home_pg_shoot=1660)
            with open(os.path.join(pvp_dir, "replay_Pvp_vs_222222_a.json"), "w", encoding="utf-8") as f:
                json.dump(m1, f)
            with open(os.path.join(pvp_dir, "replay_Pvp_vs_333333_b.json"), "w", encoding="utf-8") as f:
                json.dump(m2, f)

            bdir = os.path.join(tmp, "battles_cache")
            ba.sync_battles(docs_root=docs, log_dir=None, data_dir=bdir)

            d1 = ba.load_battle_detail("ar_pvp_m1", data_dir=bdir)
            self.assertIsNotNone(d1)
            assert d1 is not None
            self.assertEqual(d1["mode"], "arena")
            self.assertEqual(d1["my_pvp_score"], 5280)
            self.assertEqual(d1["opp_pvp_score"], 5350)
            self.assertEqual(d1["pvp_score_diff"], -70)
            pg = d1["my_players"][0]
            self.assertEqual(pg["ult_triggers"], 1)
            # 210244 携带但 0 触发应进入 zero_triggers
            self.assertTrue(any(z["skill_id"] == 210244 for z in pg["zero_triggers"]))
            # 2 号位 ultimate_skill 失败原因应被捕获
            sg = d1["my_players"][1]
            self.assertTrue(any(f["reason"] == "条件未满足" for f in sg["ult_fails"]))
            self.assertEqual(len(d1["timeline_points"]), 3)
            self.assertTrue(any("大招" in r["tags"] for r in d1["rounds"]))

            # 角色跨场多版本聚合
            cstats = ba.build_character_combat_stats(1030, data_dir=bdir)
            self.assertEqual(cstats["overall"]["games"], 2)
            self.assertEqual(cstats["overall"]["win_rate"], 100.0)
            self.assertEqual(cstats["version_count"], 2)
            deltas = [v["stat_deltas"].get("101") for v in cstats["versions"] if v["stat_deltas"]]
            self.assertTrue(any(abs(x) == 160 for x in deltas if x is not None))

    def test_tactical_axis_ults_stamina_energy_and_overtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            docs = os.path.join(tmp, "Documents")
            pvp_dir = os.path.join(docs, "ob_115689", "c5cc_115689", "2026_12_07")
            os.makedirs(pvp_dir, exist_ok=True)

            rep = _make_sample_replay("axis_1", 115689, 222222, 44, 42)
            # 替换成带 克拉丽丝(1009, P1)、闪堂(1007, P2)、皆川(1017, P3)、希雅(1046, P5) 的精准节奏样本
            rep["pre_match_data"]["meta_data"]["players"][0]["card_cfg_id"] = 1009
            rep["pre_match_data"]["meta_data"]["players"][2]["card_cfg_id"] = 1017
            rep["in_match_data"]["rounds"] = [
                {"round_idx": 1, "period_idx": 1, "period_left_time": 180, "home_off": True, "home_score": 0, "away_score": 0, "round_end_reason": 1},
                {"round_idx": 10, "period_idx": 1, "period_left_time": 110, "home_off": True, "home_score": 16, "away_score": 14, "round_end_reason": 1},
                {"round_idx": 12, "period_idx": 1, "period_left_time": 95, "home_off": True, "home_score": 18, "away_score": 16, "round_end_reason": 1},
                {"round_idx": 20, "period_idx": 2, "period_left_time": 12, "home_off": True, "home_score": 44, "away_score": 42, "round_end_reason": 1},
            ]
            rep["in_match_data"]["property"] = [
                {
                    "round_idx": 0,
                    "occasion_type": 5,
                    "player_property_tbl": [
                        {"201": 1500, "202": 1500, "301": 0, "302": 80} for _ in range(10)
                    ],
                },
                # R10 S30: 希雅通过 9 位子技 204600102 能量 20->30
                {"round_idx": 10, "step_idx": 29, "occasion_type": 2, "player_property_tbl": {"5": {"301": 20}, "2": {"201": 300, "301": 50}}},
                {"round_idx": 10, "step_idx": 30, "occasion_type": 2, "player_property_tbl": {"5": {"301": 30}}},
                # R12 S35: 皆川大招充能给闪堂 50->80 (hit_cap)，同时克拉丽丝大招给闪堂回体 300->1050
                {"round_idx": 12, "step_idx": 35, "occasion_type": 1, "player_property_tbl": {"3": {"301": 0}, "2": {"301": 80, "201": 1050}}},
                # R20 S60 (加时 OT1): 闪堂开大 80->0 后系统同 step 返还 0->43，必须过滤掉自身返还不污染充能轴
                {"round_idx": 20, "step_idx": 60, "occasion_type": 1, "player_property_tbl": {"2": {"301": 0}}},
                {"round_idx": 20, "step_idx": 60, "occasion_type": 2, "player_property_tbl": {"2": {"301": 43}}},
            ]
            rep["in_match_data"]["skills"] = [
                {
                    "player_idx": 1,
                    "round_idx": 10,
                    "step_idx": 30,
                    "skill_info": {"skill_id": 204600102, "action_target_player_tbl": {"204600102": [5]}},
                },
                {
                    "player_idx": 3,
                    "round_idx": 12,
                    "step_idx": 35,
                    "skill_info": {"skill_id": 1017001, "action_target_player_tbl": {"101701": [2]}},
                },
                {
                    "player_idx": 1,
                    "round_idx": 12,
                    "step_idx": 35,
                    "skill_info": {"skill_id": 1009001, "action_target_player_tbl": {"100901": [2]}},
                },
                {
                    "player_idx": 2,
                    "round_idx": 20,
                    "step_idx": 60,
                    "skill_info": {"skill_id": 1007001, "action_target_player_tbl": {"100701": [2]}},
                },
            ]

            with open(os.path.join(pvp_dir, "115689-222222_1796200000_1.json"), "w", encoding="utf-8") as f:
                json.dump(rep, f)

            bdir = os.path.join(tmp, "battles_cache")
            ba.sync_battles(docs_root=docs, log_dir=None, data_dir=bdir)
            det = ba.load_battle_detail("ar_axis_1", data_dir=bdir)
            self.assertIsNotNone(det)
            assert det is not None

            axis = det["tactical_axis"]
            ts = det["tactical_summary"]
            self.assertEqual(ts["my_ult_count"], 3)
            # 1) 9 位子技 204600102 必须解析为中文名（不能是数字串）
            e_node = next((e for e in axis if e["type"] == "energy" and e["round"] == 10), None)
            self.assertIsNotNone(e_node)
            assert e_node is not None
            self.assertFalse(e_node["skill_name"].isdigit())
            self.assertEqual(e_node["effects"][0]["target_idx"], 5)
            self.assertEqual(e_node["effects"][0]["delta"], 10)
            self.assertEqual(e_node["clock"], "01:10")

            # 2) R12 皆川大招关联闪堂能量 +30 满能，克拉丽丝大招关联闪堂精力 +750
            r12_ults = [e for e in axis if e["type"] == "ult" and e["round"] == 12]
            self.assertEqual(len(r12_ults), 2)
            r12_effs = [ef for u in r12_ults for ef in u["effects"]]
            ener_eff = next((ef for ef in r12_effs if ef["kind"] == "energy"), None)
            stam_eff = next((ef for ef in r12_effs if ef["kind"] == "stamina"), None)
            self.assertIsNotNone(ener_eff)
            self.assertIsNotNone(stam_eff)
            assert ener_eff is not None and stam_eff is not None
            self.assertEqual(ener_eff["delta"], 30)
            self.assertTrue(ener_eff["hit_cap"])
            self.assertEqual(stam_eff["delta"], 750)

            # 3) 加时赛 OT1 闪堂开大时钟正确，且系统自身返还 +43 不作为充能节点漏出
            ot_ult = next((e for e in axis if e["type"] == "ult" and e["round"] == 20), None)
            self.assertIsNotNone(ot_ult)
            assert ot_ult is not None
            self.assertTrue(ot_ult["clock"].startswith("OT1 "))
            self.assertEqual(ot_ult["effects"], [])
            self.assertFalse(any(e["type"] == "energy" and e["round"] == 20 for e in axis))

            # 4) 汇总去向包含闪堂与希雅
            self.assertTrue(any(t["player_idx"] == 2 and t["total"] == 750 for t in ts["my_stamina_targets"]))
            self.assertTrue(any(t["player_idx"] == 2 and t["total"] == 30 and t["hit_cap_count"] == 1 for t in ts["my_energy_targets"]))

    def test_holy_mountain_full_vs_skipped_and_user_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = os.path.join(tmp, "Logs")
            os.makedirs(logs_dir, exist_ok=True)
            lp = os.path.join(logs_dir, "12_07___16_29_24___log.txt")
            with open(lp, "w", encoding="utf-8") as f:
                f.write(SAMPLE_HM_LOG)

            bdir = os.path.join(tmp, "battles_cache")
            res = ba.sync_battles(docs_root=None, log_dir=logs_dir, data_dir=bdir)
            self.assertEqual(res["total"], 5)

            ov = ba.load_battles_overview(data_dir=bdir)
            hm = [b for b in ov["battles"] if b["mode"] == "holy_mountain"]
            self.assertEqual(len(hm), 5)

            by_pt = {b["total_point"]: b for b in hm}
            full_loss = by_pt[274086]
            skip_win = by_pt[252176]
            skip_loss = by_pt[198000]
            tail_skip_full = by_pt[213686]
            mid_jump_skip = by_pt[260094]

            # 1) 完整播完但无 win_pop：即使 MatchFinish 为 43 42 也必须判负且不伪造比分；
            #    破盾时间对齐真正击碎瞬间 UI_LEGEND_CHALLENGE_BREAK (17:24:36 - 17:23:46 = 50s)，
            #    后续 OpenUIView / CloseUIView / CutInAnimPlayFinish 合并为 1 条；
            #    开球前 match_game_play_jump_ball_view 的批量预加载假触发 (210386/210388) 必须被过滤
            self.assertEqual(full_loss["playback_status"], "full")
            self.assertEqual(full_loss["break_count"], 1)
            self.assertEqual(full_loss["first_break_sec"], 50)
            self.assertEqual(full_loss["ult_count"], 2)
            self.assertFalse(full_loss["win"])
            self.assertIsNone(full_loss["my_score"])
            self.assertIsNone(full_loss["opp_score"])
            self.assertEqual(full_loss["played_rounds"], 42)
            self.assertEqual(full_loss["total_rounds"], 42)
            self.assertEqual(full_loss["boss_break_style"], "技")
            full_detail = ba.load_battle_detail(full_loss["battle_id"], data_dir=bdir)
            assert full_detail is not None
            action_evts = [e for e in full_detail["timeline"] if e["type"] == "action_skill"]
            self.assertEqual(len(action_evts), 1)
            self.assertEqual(action_evts[0]["skill_id"], 210388)
            self.assertEqual(action_evts[0]["offset_sec"], 16)

            # 2) 中途跳过但弹出 match_point_challenge_win_pop_view：即使 MatchFinish 为 29 37 也必须判胜
            self.assertEqual(skip_win["playback_status"], "skipped")
            self.assertTrue(skip_win["win"])
            self.assertIsNone(skip_win["my_score"])
            self.assertEqual(skip_win["played_rounds"], 29)
            self.assertEqual(skip_win["total_rounds"], 37)

            # 3) 中途跳过且未弹 win_pop：判负，且绝不能误报「全场未触发破盾动画」
            self.assertEqual(skip_loss["playback_status"], "skipped")
            self.assertEqual(skip_loss["break_count"], 0)
            self.assertFalse(skip_loss["win"])
            skip_detail = ba.load_battle_detail(skip_loss["battle_id"], data_dir=bdir)
            assert skip_detail is not None
            self.assertFalse(any(a["code"] == "hm_zero_break" for a in skip_detail["alerts"]))
            self.assertTrue(any(a["code"] == "hm_loss" for a in skip_detail["alerts"]))
            # same_boss_history 按同 Boss + 同难度归组（本样本 1003 L5 共 2 场、L4 共 1 场）
            self.assertEqual(len(skip_detail["same_boss_history"]), 2)

            # 4) 仅开场跳入场 + 终场过场按跳过（MatchFinish 38/37 + ForceFinishMatch，无战斗中 _DoJumpTo）：必须判 full
            self.assertEqual(tail_skip_full["playback_status"], "full")
            self.assertEqual(tail_skip_full["played_rounds"], 37)
            self.assertEqual(tail_skip_full["total_rounds"], 37)
            self.assertEqual(tail_skip_full["break_count"], 1)

            # 5) 战斗中途 _DoJumpTo 跳回合到终盘（MatchFinish 43/43 但中途快进）：必须判 skipped
            self.assertEqual(mid_jump_skip["playback_status"], "skipped")
            self.assertEqual(mid_jump_skip["played_rounds"], 43)
            self.assertEqual(mid_jump_skip["total_rounds"], 43)

            # 用户短标签持久化（超 40 字自动截断，空串清除）
            long_note = "换远野+3觉千金一掷测试首破节奏" + "x" * 50
            saved = ba.save_battle_note(full_loss["battle_id"], long_note, data_dir=bdir)
            self.assertEqual(len(saved["note"]), 40)
            d_full = ba.load_battle_detail(full_loss["battle_id"], data_dir=bdir)
            assert d_full is not None
            self.assertEqual(d_full["note"], saved["note"])

            ba.save_battle_note(full_loss["battle_id"], "", data_dir=bdir)
            d_cleared = ba.load_battle_detail(full_loss["battle_id"], data_dir=bdir)
            assert d_cleared is not None
            self.assertEqual(d_cleared["note"], "")

    def test_empty_dirs_cold_start_zero_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            bdir = os.path.join(tmp, "empty_battles")
            ov = ba.load_battles_overview(data_dir=bdir, auto_sync=True, docs_root=os.path.join(tmp, "no_docs"), log_dir=os.path.join(tmp, "no_logs"))
            self.assertEqual(ov["counts"]["all"], 0)
            self.assertEqual(ov["battles"], [])
            self.assertIsNone(ba.load_battle_detail("not_exist", data_dir=bdir))
            self.assertIsNone(ba.load_battle_detail("../escape", data_dir=bdir))


if __name__ == "__main__":
    unittest.main()
