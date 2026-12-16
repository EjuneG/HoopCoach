#!/usr/bin/env python3
"""Regression tests for Windows/cross-platform bugfixes reported from real-world usage:
1. Settlement rank extraction ignores card.sc_team_rank_reward & pvp.cs_challenge_pvp new_rank.
2. LiveLogMirror resets state cleanly on cs_start_education, advances round on train/rest,
   and does not leak previous run's equipment into [01训] synergy warning.
3. Weekend HUD & advisor labels do not expose internal building IDs ('6号扭蛋', '3号街机', etc.).
4. LiveLogMirror marks fired_70/fired_71 on LoadStory 70/71, and weekday trough line never lets
   whistle-70 event tips hide actionable shop alerts.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _d in (SRC_DIR, TESTS_DIR):
    if _d not in sys.path:
        sys.path.insert(0, _d)

import analyzer as az  # noqa: E402
from helpers import DummyHUD as _DummyHud, DummyVar as _DummyVar, FakeUrlopenResponse  # noqa: E402
import hud_badges as hb  # noqa: E402
import live_coach as lc  # noqa: E402
from log_mirror import LiveLogMirror  # noqa: E402


def _make_edu_block(
    *,
    exp_round: int = 1,
    main_char_id: int = 1020,
    supactors: list[tuple[int, int, int]] | None = None,
) -> str:
    supactors = supactors or [(90001, 11004, 0), (90002, 11002, 20), (90003, 32003, 25)]
    sup_str = ", ".join(
        f"[{cid}] = {{awake_level = 1,break_level = 4,card_id = {cid},cfg_id = {cfg},event_progress = 0,level = 50,trammel = {tr}}}"
        for cid, cfg, tr in supactors
    )
    return (
        "[EDU_MODEL] 更新育成数据 {\n"
        f"  experience_round = {exp_round},\n"
        "  round_type = 1,\n"
        "  ps = 120,\n"
        "  ps_max = 130,\n"
        "  currency_list = { {key = 1,value = 180} },\n"
        f"  initactor = {{ cfg_id = {main_char_id} }},\n"
        f"  supactor_dict = {{ {sup_str} }}\n"
        "}\n"
    )


class TestReportedBugfixes(unittest.TestCase):
    def test_bug1_extract_education_result_ignores_team_rank_and_pvp_new_rank(self):
        seg = (
            "request_call:    education.cs_start_education    {initactor_cfg_id = 1020}\n"
            "[11-27 02:46:47]:[INFO]    [NETWORK]    dispatch:    education.sc_education_result    {\n"
            "  favor_exp_change = {...},\n"
            "  new_rank = 10420,\n"
            "  new_record = true\n"
            "}\n"
            "[11-27 02:47:01]:[INFO]    [NETWORK]    dispatch:    card.sc_team_rank_reward    {\n"
            "  new_rank = 19865,\n"
            "  old_rank = 19120,\n"
            "  reward_idx_list = {...}\n"
            "}\n"
            "[11-27 02:49:10]:[INFO]    [NETWORK]    dispatch:    pvp.cs_challenge_pvp    {\n"
            "  home_pvp_score = 4659,\n"
            "  new_rank = 14212,\n"
            "  ok = true,\n"
            "  old_rank = 14500\n"
            "}\n"
        )
        self.assertEqual(lc.extract_education_result_ranks(seg), [10420])
        self.assertTrue(lc.has_education_result(seg))

        unsettled_with_pvp = (
            "request_call:    education.cs_start_education    {initactor_cfg_id = 1020}\n"
            "[11-27 02:47:01]:[INFO]    [NETWORK]    dispatch:    card.sc_team_rank_reward    {\n"
            "  new_rank = 18562,\n"
            "  old_rank = 18100,\n"
            "  reward_idx_list = {...}\n"
            "}\n"
            "[11-27 02:49:10]:[INFO]    [NETWORK]    dispatch:    pvp.cs_challenge_pvp    {\n"
            "  home_pvp_score = 4659,\n"
            "  new_rank = 17046,\n"
            "  ok = true,\n"
            "  old_rank = 17200\n"
            "}\n"
        )
        self.assertEqual(lc.extract_education_result_ranks(unsettled_with_pvp), [])
        self.assertFalse(lc.has_education_result(unsettled_with_pvp))

    def test_bug1_schema_v4_auto_rebuilds_stale_v3_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = os.path.join(tmp, "Logs")
            runs_dir = os.path.join(tmp, "runs")
            arch_dir = os.path.join(runs_dir, "archive")
            os.makedirs(log_dir)
            os.makedirs(arch_dir)

            log_fp = os.path.join(log_dir, "11_27___10_00_00___log.txt")
            from test_analyzer_regression import _make_train_cmds_block, _make_opening_notes_block

            parts = [
                "request_call:    education.cs_start_education    {initactor_cfg_id = 1020}\n",
                _make_opening_notes_block((620, 610, 600)),
            ]
            for turn in range(1, 17):
                parts.append(_make_train_cmds_block(exp_round=turn, highlight_idx=1))
                parts.append("request_call:    education.cs_train    {cmd_idx = 1}\n")
            parts.append(
                "[11-27 10:20:00]:[INFO]    [NETWORK]    dispatch:    education.sc_education_result    {\n"
                "  new_rank = 10388,\n"
                "  new_record = true\n"
                "}\n"
                "[11-27 10:20:05]:[INFO]    [NETWORK]    dispatch:    card.sc_team_rank_reward    {\n"
                "  new_rank = 19865,\n"
                "  old_rank = 19000,\n"
                "  reward_idx_list = {...}\n"
                "}\n"
            )
            with open(log_fp, "w", encoding="utf-8") as f:
                f.write("".join(parts))

            st = os.stat(log_fp)
            manifest_path = os.path.join(runs_dir, "archive_manifest.json")
            out_path = os.path.join(runs_dir, "detailed_runs.json")
            # 模拟旧版 v3 manifest 已缓存了错误的 19865 分数
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "schema_version": 3,
                        "log_meta": {
                            "11_27___10_00_00___log.txt": {"mtime": round(st.st_mtime, 2), "size": st.st_size}
                        },
                        "runs_order": ["11_27___10_00_00_r1"],
                        "runs_meta": [
                            {
                                "run_id": "11_27___10_00_00_r1",
                                "log": "11_27___10_00_00___log.txt",
                                "end_log": "11_27___10_00_00___log.txt",
                            }
                        ],
                    },
                    f,
                )
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump([{"run_id": "11_27___10_00_00_r1", "seq_no": 1, "final_rank": 19865}], f)

            with patch.object(az, "LOG_DIR", log_dir), \
                 patch.object(az, "RUNS_DIR", runs_dir), \
                 patch.object(az, "ARCHIVE_DIR", arch_dir), \
                 patch.object(az, "MANIFEST_PATH", manifest_path), \
                 patch.object(az, "OUT_PATH", out_path):
                runs = az.extract_all_runs(force_rebuild=False)
                self.assertEqual(len(runs), 1)
                self.assertEqual(runs[0]["final_rank"], 10388)
                with open(manifest_path, "r", encoding="utf-8") as mf:
                    m_after = json.load(mf)
                self.assertEqual(m_after["schema_version"], az.MANIFEST_SCHEMA_VERSION)

    def test_bug1_schema_upgrade_recovers_archived_runs_and_filters_v3_polluted_orphans(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = os.path.join(tmp, "Logs")
            runs_dir = os.path.join(tmp, "runs")
            arch_dir = os.path.join(runs_dir, "archive")
            os.makedirs(log_dir)
            os.makedirs(arch_dir)

            # 现存新日志：1 局正常结算 (9603)
            log_fp = os.path.join(log_dir, "11_25___00_55_44___log.txt")
            from test_analyzer_regression import _make_train_cmds_block, _make_opening_notes_block

            parts = [
                "request_call:    education.cs_start_education    {initactor_cfg_id = 1046}\n",
                _make_opening_notes_block((620, 610, 600)),
            ]
            for turn in range(1, 17):
                parts.append(_make_train_cmds_block(exp_round=turn, highlight_idx=1))
                parts.append("request_call:    education.cs_train    {cmd_idx = 1}\n")
            parts.append(
                "[11-25 01:10:00]:[INFO]    [NETWORK]    dispatch:    education.sc_education_result    {\n"
                "  new_rank = 9603,\n"
                "  new_record = true\n"
                "}\n"
            )
            with open(log_fp, "w", encoding="utf-8") as f:
                f.write("".join(parts))

            # 1) 原始日志已被游戏轮转清理的合法老归档（希雅 10247）：必须被召回
            old_good_arch = {
                "seq_no": 1,
                "run_id": "11_17___15_27_34_r1",
                "log": "11_17___15_27_34___log.txt",
                "end_log": "11_17___15_27_34___log.txt",
                "final_rank": 10247,
                "lineup": "⭐希雅+真崎/百目鬼/闪堂/望月",
                "final_stats": {"101": 1600, "102": 1650, "103": 1700, "104": 1650, "105": 1622, "106": 1650},
                "stat_sum": 9872,
            }
            with open(os.path.join(arch_dir, "11_17___15_27_34_r1.json"), "w", encoding="utf-8") as f:
                json.dump(old_good_arch, f, ensure_ascii=False)

            # 2) 原始日志已被清理但曾被旧版 v3 误采为队伍总评价 (19865) 的坏归档：必须被过滤
            old_bad_arch = {
                "seq_no": 2,
                "run_id": "11_16___12_00_00_r1",
                "log": "11_16___12_00_00___log.txt",
                "end_log": "11_16___12_00_00___log.txt",
                "final_rank": 19865,
                "lineup": "⭐希雅+真崎/百目鬼/闪堂/望月",
                "final_stats": {"101": 1500, "102": 1500, "103": 1500, "104": 1500, "105": 1500, "106": 1500},
                "stat_sum": 9000,
            }
            with open(os.path.join(arch_dir, "11_16___12_00_00_r1.json"), "w", encoding="utf-8") as f:
                json.dump(old_bad_arch, f, ensure_ascii=False)

            # 3) 对应现存日志但已被新解析器淘汰的幽灵假局归档：不得复活
            stale_current_ghost = {
                "seq_no": 3,
                "run_id": "11_25___00_55_44_r99",
                "log": "11_25___00_55_44___log.txt",
                "end_log": "11_25___00_55_44___log.txt",
                "final_rank": 10500,
                "lineup": "⭐希雅+真崎/百目鬼/闪堂/望月",
                "final_stats": {"101": 1700, "102": 1700, "103": 1700, "104": 1700, "105": 1700, "106": 1600},
                "stat_sum": 10100,
            }
            with open(os.path.join(arch_dir, "11_25___00_55_44_r99.json"), "w", encoding="utf-8") as f:
                json.dump(stale_current_ghost, f, ensure_ascii=False)

            # 模拟旧版 v4 manifest（已把老归档丢掉，仅登记了现存新日志的 1 局）
            st = os.stat(log_fp)
            manifest_path = os.path.join(runs_dir, "archive_manifest.json")
            out_path = os.path.join(runs_dir, "detailed_runs.json")
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "schema_version": 4,
                        "log_meta": {
                            "11_25___00_55_44___log.txt": {"mtime": round(st.st_mtime, 2), "size": st.st_size}
                        },
                        "runs_order": ["11_25___00_55_44_r1"],
                        "runs_meta": [
                            {
                                "run_id": "11_25___00_55_44_r1",
                                "log": "11_25___00_55_44___log.txt",
                                "end_log": "11_25___00_55_44___log.txt",
                            }
                        ],
                    },
                    f,
                )

            with patch.object(az, "LOG_DIR", log_dir), \
                 patch.object(az, "RUNS_DIR", runs_dir), \
                 patch.object(az, "ARCHIVE_DIR", arch_dir), \
                 patch.object(az, "MANIFEST_PATH", manifest_path), \
                 patch.object(az, "OUT_PATH", out_path):
                runs = az.extract_all_runs(force_rebuild=False)
                run_ids = [r["run_id"] for r in runs]
                self.assertEqual(run_ids, ["11_17___15_27_34_r1", "11_25___00_55_44_r1"])
                self.assertEqual([r["final_rank"] for r in runs], [10247, 9603])
                self.assertEqual([r["seq_no"] for r in runs], [1, 2])

    def test_bug2_and_bug4_log_mirror_resets_run_advances_round_and_marks_fired_70(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_fp = os.path.join(tmp, "11_27___12_00_00___log.txt")
            # 模拟同一日志文件（超过 1.5MB 触发快速回放）包含：
            # 第 1 局带了组织者戒指(如 36001)且触发了哨子 70 事件；
            # 第 2 局开新局练佐久间(1020)，只带 11004/11002/32003（没带戒指），并在第 2 训后触发 LoadStory 70。
            pad = ("# padding line\n" * 110000)  # ~1.65 MB
            run1 = (
                "request_call:    education.cs_start_education    {initactor_cfg_id = 1009}\n"
                + _make_edu_block(
                    exp_round=1,
                    main_char_id=1009,
                    supactors=[(10001, 11004, 75), (10002, 36001, 40), (10003, 11002, 20)],
                )
                + pad
                + "[EDU_MODEL]_LoadStory:    70    器材加成-70熟练度    0\n"
            )
            run2 = (
                "request_call:    education.cs_start_education    {initactor_cfg_id = 1020}\n"
                + _make_edu_block(
                    exp_round=1,
                    main_char_id=1020,
                    supactors=[(20001, 11004, 72), (20002, 11002, 20), (20003, 32003, 25)],
                )
            )
            with open(log_fp, "w", encoding="utf-8") as f:
                f.write(run1 + run2)

            mirror = LiveLogMirror(tmp)
            try:
                self.assertTrue(mirror.attach_latest())
                # 新局不应携带上局的 36001 器材，且 fired_70 已重置为 False、round == 1
                self.assertEqual(set(mirror.state["supactor_card_to_cfg"].values()), {11004, 11002, 32003})
                self.assertEqual(mirror.state["round"], 1)
                self.assertFalse(mirror.state["fired_70"])
                ctx_before = lc.get_upcoming_schedule_context(mirror.state)
                self.assertTrue(ctx_before["queued_id70"])

                # 模拟进行 1 次训练 + 触发 LoadStory 70
                with open(log_fp, "a", encoding="utf-8") as f:
                    f.write("request_call:    education.cs_train    {cmd_idx = 1}\n")
                    f.write("[EDU_MODEL]_LoadStory:    70    器材加成-70熟练度    0\n")
                mirror.poll()

                self.assertEqual(mirror.state["round"], 2)
                self.assertTrue(mirror.state["fired_70"])
                ctx_after = lc.get_upcoming_schedule_context(mirror.state)
                self.assertFalse(ctx_after["queued_id70"])
                self.assertNotIn("ID70", ctx_after["weekday_heal_note"])
            finally:
                mirror.close()

    def test_bug3_no_internal_building_numbers_in_weekend_hud_and_advisor(self):
        state = lc.make_initial_state()
        state["round_type"] = 2
        state["exp_round"] = 6
        state["ps"] = 100
        state["gold"] = 160
        state["gashapon_list"] = [
            {"idx": 1, "cfg_id": 20002, "price": 10, "mates": 0},
            {"idx": 2, "cfg_id": 100, "price": 100, "mates": 1},
        ]
        state["minigame_list"] = [
            {"idx": 1, "game_id": 1, "price": 60, "mates": 0},
        ]
        strat = lc.load_strategy("training_flow")
        wk = lc.evaluate_weekend_and_shop(state, strat)
        for text in (wk.get("best_compact", ""), wk.get("headline", "")):
            for bad in ("6号", "3号街机", "8号", "1号外出", "1号公园"):
                self.assertNotIn(bad, text)

        specs_main, _ = hb.build_badges_for_mode("weekend_main", state, last_wk_adv=wk)
        specs_map, _ = hb.build_badges_for_mode("weekend_map", state, last_wk_adv=wk)
        for sp in specs_main + specs_map:
            right_s = str(sp.get("right") or "")
            self.assertNotIn("6号", right_s)
            self.assertNotIn("3号", right_s)

    def test_bug4_weekday_trough_does_not_hide_shop_alert_under_whistle_70(self):
        state = lc.make_initial_state()
        state["round"] = 6
        state["exp_round"] = 8
        state["round_type"] = 1
        state["ps"] = 100
        state["gold"] = 180
        state["supactor_trammel"] = {11004: 75}
        state["fired_70"] = False
        state["store_items"] = [{"id": 1151, "price": 0, "num": 1}]

        trough = hb.build_weekday_trough_line(state, [], include_shop=True)
        clean = hb.strip_markup_to_clean_text(trough)
        self.assertIn("0金免费", clean)
        self.assertIn("哨70", clean)

        # 触发 ID70 后，哨子 70 提示立即消失，仅保留商店提示
        state["fired_70"] = True
        trough_after = hb.build_weekday_trough_line(state, [], include_shop=True)
        clean_after = hb.strip_markup_to_clean_text(trough_after)
        self.assertIn("0金免费", clean_after)
        self.assertNotIn("哨70", clean_after)
        self.assertNotIn("ID70", clean_after)

    def test_feedback_super_diag_zip_compact_log_and_worker_relay(self):
        import io
        import zipfile
        import issue_reporter as ir
        import dashboard_server as ds

        with tempfile.TemporaryDirectory() as tmp:
            log_fp = os.path.join(tmp, "11_27___12_30_00___log.txt")
            sample_log = (
                "UnityEngine.Logger:Log(LogType, Object)\n"
                "XLua.DelegateBridge:PCall(IntPtr, Int32, Int32, Int32)\n"
                "request_call:    education.cs_start_education    {initactor_cfg_id = 1020}\n"
                "request_call:    cs_heartbeat    {}\n"
                r"[11-27 12:31:00]:[INFO] path=C:\Users\SecretPlayer\Desktop\LQSN" + "\n"
                "[EDU_MODEL]_LoadStory:    70    器材加成-70熟练度    0\n"
                "[11-27 12:35:00]:[INFO]    [NETWORK]    dispatch:    education.sc_education_result    {\n"
                "  new_rank = 10520,\n"
                "  new_record = true\n"
                "}\n"
            )
            with open(log_fp, "w", encoding="utf-8") as f:
                f.write(sample_log)

            compact = ir.extract_compact_run_log(log_fp, max_chars=8000)
            self.assertIn("education.cs_start_education", compact)
            self.assertIn("器材加成-70熟练度", compact)
            self.assertIn("new_rank = 10520", compact)
            self.assertNotIn("UnityEngine.Logger", compact)
            self.assertNotIn("cs_heartbeat", compact)
            self.assertNotIn("SecretPlayer", compact)

            st = lc.make_initial_state()
            st["round"] = 5
            st["fired_70"] = True
            snap = ir.build_state_snapshot(st)
            self.assertEqual(snap["round"], 5)
            self.assertTrue(snap["fired_70"])

            diag = ir.collect_diagnostic_info({"active_view_mode": "ycjm01", "round": 5})
            zpath = ir.export_diagnostic_zip(
                diag,
                log_path=log_fp,
                out_dir=tmp,
                hud_config={"diegetic_mode": True},
                state_snapshot=snap,
            )
            with zipfile.ZipFile(zpath, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("diagnostic_env.json", names)
                self.assertIn("state_snapshot.json", names)
                self.assertIn("edu_log_compact.txt", names)
                self.assertIn("log_tail_sanitized.txt", names)

            # 验证 Worker 直投封装（mock urllib.request.urlopen）
            captured = {}

            def _fake_urlopen(req, timeout=15.0):
                captured["url"] = req.full_url
                captured["headers"] = dict(req.header_items())
                captured["body"] = json.loads(req.data.decode("utf-8"))
                return FakeUrlopenResponse(
                    {"ok": True, "issue_number": 42, "issue_url": "https://github.com/EjuneG/HoopCoach/issues/42"}
                )

            with patch.object(ir.urllib.request, "urlopen", side_effect=_fake_urlopen):
                ok, res = ir.submit_feedback_via_worker(
                    "https://hoopcoach.example.workers.dev",
                    "bug",
                    "测试标题",
                    "测试描述",
                    diag,
                    include_diag=True,
                    state_snapshot=snap,
                    log_path=log_fp,
                    app_key="demo-key",
                )
            self.assertTrue(ok)
            self.assertEqual(res["issue_number"], 42)
            self.assertEqual(captured["url"], "https://hoopcoach.example.workers.dev/api/feedback")
            self.assertEqual(captured["headers"].get("X-app-key"), "demo-key")
            self.assertIn("education.cs_start_education", captured["body"]["compact_log"])
            self.assertIn('"fired_70": true', captured["body"]["state_snapshot"])

            # 验证作战室诊断包导出
            engine = ds.DashboardEngine()
            zbytes, zname = ds.build_dashboard_diagnostic_zip_bytes(engine, live_monitor=None)
            self.assertTrue(zname.startswith("hoopcoach_dashboard_diag_"))
            with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
                self.assertIn("diagnostic_env.json", zf.namelist())
                self.assertIn("detailed_runs_sanitized.json", zf.namelist())


    def test_skill_choice_blue_rarity_and_unknown_slot_guard(self):
        import skill_advisor as sa

        sa.reload_skill_catalog()
        # 1. 按实机品质降序 + skill_id 升序：金卡 210418(q=2) 居左，同为 q=1 的蓝卡 210223 < 白卡 210408 居中/居右
        known_cards = [
            {"skill_id": 210408},  # 白(q=1) · 后段稳定
            {"skill_id": 210223},  # 蓝(q=1) · 灵巧背打（动作卡）
            {"skill_id": 210418},  # 金(q=2) · 后段稳固
        ]
        evals_known = sa.evaluate_skill_choices(1001, known_cards)
        self.assertEqual([x["skill_id"] for x in evals_known], [210418, 210223, 210408])
        self.assertEqual([x["slot_idx"] for x in evals_known], [0, 1, 2])
        self.assertFalse(any(x.get("slot_uncertain") for x in evals_known))
        specs_k, trough_k = hb.build_badges_for_mode("skill_choice", {"main_char_id": 1001}, last_skill_evals=evals_known)
        self.assertGreaterEqual(len(specs_k), 1)
        self.assertIn("后段稳固", trough_k)

        # 2. 同品质三金卡按 skill_id 升序对齐左/中/右（复现 2026-11-29 实机截图三金卡案例）
        all_gold_cards = [
            {"skill_id": 210386},  # 无惧重围 (金/q=2)
            {"skill_id": 210007},  # 耐力恢复 (金/q=2)
            {"skill_id": 210377},  # 看破提升 (金/q=2)
        ]
        evals_gold = sa.evaluate_skill_choices(1001, all_gold_cards)
        self.assertEqual([x["skill_id"] for x in evals_gold], [210007, 210377, 210386])
        self.assertEqual([x["slot_idx"] for x in evals_gold], [0, 1, 2])

        # 3. 混入未收录技能时标记 slot_uncertain=True，隐藏可能贴错槽位的卡顶角标，仅在底槽按名称提示已知优选
        mixed_cards = [
            {"skill_id": 219999},  # 未收录
            {"skill_id": 210418},  # 金 · 后段稳固
            {"skill_id": 210408},  # 白 · 后段稳定
        ]
        evals_mixed = sa.evaluate_skill_choices(1001, mixed_cards)
        self.assertTrue(all(x.get("slot_uncertain") for x in evals_mixed))
        self.assertTrue(any(x["skill_id"] == 219999 and x["is_unknown"] and x["style_key"] == "unknown" for x in evals_mixed))
        specs_m, trough_m = hb.build_badges_for_mode("skill_choice", {"main_char_id": 1001}, last_skill_evals=evals_mixed)
        self.assertEqual(specs_m, [])
        self.assertIn("后段稳固", trough_m)
        self.assertIn("免贴错位", trough_m)

    def test_skill_catalog_full_coverage_and_upgrade_chain(self):
        import skill_advisor as sa

        cat = sa.reload_skill_catalog()
        skills = cat.get("skills") or {}
        self.assertGreaterEqual(len(skills), 600)
        # 校验真值纠偏：200101=投射擅长，210286=速度优势，210413=前期加持，2001001=澪奈被动斗志昂扬
        self.assertEqual(skills["200101"]["name"], "投射擅长")
        self.assertEqual(skills["210286"]["name"], "速度优势")
        self.assertEqual(skills["210413"]["name"], "前期加持")
        self.assertEqual(skills["2001001"]["name"], "斗志昂扬")
        self.assertEqual(skills["2001001"]["owner_char_id"], 1001)

        # 1) 已学上位金技 210418(后段稳固) 时，下位白技 210408(后段稳定) 自动识别为 ♻️ 已学上位
        ev_sup = sa.evaluate_skill_choices(
            1001,
            [{"skill_id": 210408}, {"skill_id": 210406}],
            learned_skills={210418},
        )
        by_sid = {x["skill_id"]: x for x in ev_sup}
        self.assertTrue(by_sid[210408]["is_learned"])
        self.assertTrue(by_sid[210408]["is_superseded"])
        self.assertIn("已学上位", by_sid[210408]["badge_text"])
        self.assertEqual(by_sid[210406]["rank"], 1)

        # 2) 已学下位白技 210408 时，覆盖升级金技 210418(净评+25) 优先级低于全新同档金技 210416(净评+50)
        ev_upg = sa.evaluate_skill_choices(
            1001,
            [{"skill_id": 210418}, {"skill_id": 210416}],
            learned_skills={210408},
        )
        by_upg = {x["skill_id"]: x for x in ev_upg}
        self.assertTrue(by_upg[210418]["upgrades_learned"])
        self.assertIn("覆盖下位", by_upg[210418]["reason"])
        self.assertEqual(by_upg[210416]["rank"], 1)
        self.assertGreater(by_upg[210416]["score"], by_upg[210418]["score"])

        # 3) 硬性限定（210171 快攻倾向 受组织者天赋加成；203201 篮板倾向 限中锋）对纯得分手小前 1001(澪奈) 判空转，
        #    但普通跨职责白技（210307 二次手感）不误判空转，仅评分低于契合得分手白技（210296 远投擅长）
        ev_roles = sa.evaluate_skill_choices(
            1001,
            [{"skill_id": 210171}, {"skill_id": 210307}, {"skill_id": 210296}],
        )
        by_r = {x["skill_id"]: x for x in ev_roles}
        self.assertFalse(by_r[210171]["role_match"])
        self.assertEqual(by_r[210171]["style_key"], "warn")
        self.assertTrue(by_r[210307]["role_match"])
        self.assertEqual(by_r[210296]["rank"], 1)
        self.assertGreater(by_r[210296]["score"], by_r[210307]["score"])

        ev_pos = sa.evaluate_skill_choices(1001, [{"skill_id": 203201}, {"skill_id": 210408}])
        by_p = {x["skill_id"]: x for x in ev_pos}
        self.assertFalse(by_p[203201]["role_match"])
        self.assertFalse(by_p[203201]["pos_match"])
        self.assertIn("位置不符", by_p[203201]["badge_text"])

        # 4) note_id > 0 仅表示来源为笔记 #601 词条（提高出现率），不消耗/节省 PT，不得拼“省PT”文案或附加虚高加权
        ev_plain = sa.evaluate_skill_choices(1001, [{"skill_id": 210286, "note_id": 0}, {"skill_id": 210408, "note_id": 0}])
        ev_noted = sa.evaluate_skill_choices(
            1001,
            [{"skill_id": 210286, "note_id": 1011000949050545}, {"skill_id": 210408, "note_id": 0}],
        )
        plain_map = {x["skill_id"]: x for x in ev_plain}
        noted_map = {x["skill_id"]: x for x in ev_noted}
        self.assertEqual(plain_map[210286]["score"], noted_map[210286]["score"])
        self.assertTrue(noted_map[210286]["from_note"])
        self.assertFalse(noted_map[210286]["has_note_discount"])
        self.assertNotIn("省PT", noted_map[210286]["badge_text"])
        self.assertNotIn("省PT", noted_map[210286]["reason"])

    def test_cross_day_no_stale_train_cmds_or_sig_swallow_and_partial_line(self):
        import win_launcher as wl

        def _make_cmds_block(boost_idx: int, gain: int) -> str:
            parts = []
            for i in range(1, 7):
                g = gain if i == boost_idx else 10
                parts.append(
                    f"[{i}] = {{"
                    f"before_bonus_property_tbl = {{ [1] = {{key = {100 + i},value = {g}}} }},"
                    f"company_supactor_tbl = {{}},"
                    f"company_teammate_tbl = {{}},"
                    f"fail_rate = 0,"
                    f"idx = {i},"
                    f"is_edu_manager = false,"
                    f"ps = -15,"
                    f"pt = 10,"
                    f"train_type = {i}"
                    f"}}"
                )
            return "[EDU_MODEL] 更新育成数据 {\n  train_cmds = { " + ", ".join(parts) + " }\n}\n"

        with tempfile.TemporaryDirectory() as tmp:
            log_fp = os.path.join(tmp, "11_28___09_00_00___log.txt")
            day1 = (
                "request_call:    education.cs_start_education    {initactor_cfg_id = 1002}\n"
                "[SceneMgr] SetActiveScene: ycjm02\n"
                "[EDU_MODEL] 更新育成数据    {\n"
                "  experience_round = 11,\n"
                "  round_type = 1,\n"
                "  ps = 100\n"
                "}\n"
                + _make_cmds_block(boost_idx=1, gain=90)
            )
            with open(log_fp, "w", encoding="utf-8") as f:
                f.write(day1)

            mirror = LiveLogMirror(tmp)
            try:
                self.assertTrue(mirror.attach_latest())
                self.assertEqual(len(mirror.last_train_cmds), 6)

                app = wl.LQSNCoachDesktopApp.__new__(wl.LQSNCoachDesktopApp)
                app.mirror = mirror
                app.hud = _DummyHud()
                app.strategy_name = "training_flow"
                app.strategy = lc.load_strategy("training_flow")
                app.hud_cfg = {"focus": {"stat": None, "bonus": 1.15}}
                app._last_rendered_sig = ""
                app._logged_runtime_errors = set()
                app.var_live_preview = _DummyVar()

                app._render_current_state(force=False)
                self.assertEqual(app.hud.turn_renders[-1], (11, 1))

                # 玩家在 Day 11 点击训练 -> 立即清空旧训练面板与 HUD 缓存，绝不把 Day 11 提示带入 Day 12
                with open(log_fp, "a", encoding="utf-8") as f:
                    f.write("request_call:    education.cs_train    {cmd_idx = 1}\n")
                    f.write("[EDU_MODEL]UnlockData\n")
                    f.write("[EDU_MODEL] 更新育成数据    {\n  experience_round = 12,\n  round_type = 1,\n  ps = 130\n}\n")
                mirror.poll()
                self.assertEqual(mirror.last_train_cmds, [])
                app._render_current_state(force=False)
                self.assertIsNone(app.hud._last_turn_scored)

                # 先写入半截行（无换行符），poll 应暂存等待完整行，随后补完新一天 train_cmds（首选变为 4 号）
                day2_cmds = _make_cmds_block(boost_idx=4, gain=120)
                half = len(day2_cmds) // 2
                with open(log_fp, "a", encoding="utf-8") as f:
                    f.write(day2_cmds[:half])
                mirror.poll()
                self.assertEqual(mirror.last_train_cmds, [])

                with open(log_fp, "a", encoding="utf-8") as f:
                    f.write(day2_cmds[half:])
                evs = mirror.poll()
                self.assertTrue(evs)
                self.assertEqual(len(mirror.last_train_cmds), 6)

                # 即使 mode/exp_round/round/ps/gold 与上一包完全一致，也绝不吞掉新一天的 train_cmds
                app._render_current_state(force=False)
                self.assertEqual(app.hud.turn_renders[-1], (12, 4))
            finally:
                mirror.close()

    def test_dashboard_refresh_all_scans_new_completed_runs(self):
        import dashboard_server as ds
        import note_advisor as na
        import equipment_advisor as ea
        from test_analyzer_regression import _make_synthetic_run_text

        with tempfile.TemporaryDirectory() as tmp:
            docs_dir = os.path.join(tmp, "Documents")
            log_dir = os.path.join(docs_dir, "Logs")
            runs_dir = os.path.join(tmp, "runs")
            arch_dir = os.path.join(runs_dir, "archive")
            os.makedirs(log_dir, exist_ok=True)
            os.makedirs(arch_dir, exist_ok=True)

            runs_json = os.path.join(runs_dir, "detailed_runs.json")
            manifest_json = os.path.join(runs_dir, "manifest.json")
            note_cache = os.path.join(tmp, "note_pool.json")
            equip_cache = os.path.join(tmp, "equip_pool.json")
            snap_dir = os.path.join(tmp, "dash_data")
            os.makedirs(snap_dir, exist_ok=True)
            snap_js = os.path.join(snap_dir, "snapshot.js")

            with (
                patch.object(az, "RUNS_DIR", runs_dir),
                patch.object(az, "ARCHIVE_DIR", arch_dir),
                patch.object(az, "OUT_PATH", runs_json),
                patch.object(az, "MANIFEST_PATH", manifest_json),
                patch.object(ds, "DETAILED_RUNS_FILE", runs_json),
                patch.object(ds, "ARCHIVE_DIR", arch_dir),
                patch.object(ds, "NOTE_POOL_FILE", note_cache),
                patch.object(ds, "EQUIP_POOL_FILE", equip_cache),
                patch.object(ds, "DASHBOARD_DATA_DIR", snap_dir),
                patch.object(na, "NOTE_POOL_CACHE_FILE", note_cache),
                patch.object(na, "NOTE_OVERRIDES_FILE", os.path.join(tmp, "no_ov.json")),
                patch.object(ea, "EQUIP_POOL_FILE", equip_cache),
            ):
                eng = ds.DashboardEngine()
                eng.set_game_dirs(docs_dir=docs_dir, log_dir=log_dir)
                self.assertEqual(len(eng.get_overview()["runs"]), 0)

                # 模拟玩家刚打完一局新完赛日志，直接在网页点击『重新加载』(/api/refresh -> engine.refresh_all)
                log_fp = os.path.join(log_dir, "11_28___12_30_00___log.txt")
                with open(log_fp, "w", encoding="utf-8") as f:
                    f.write(_make_synthetic_run_text())

                res = eng.refresh_all()
                self.assertTrue(res["ok"])
                self.assertTrue(res["runs_scanned"])
                self.assertEqual(res["new_runs"], 1)
                self.assertEqual(res["runs_total"], 1)
                self.assertEqual(len(eng.get_overview()["runs"]), 1)
                self.assertTrue(os.path.isfile(snap_js))

    def test_win_launcher_initial_geometry_and_combobox_wheel_guard(self):
        import win_launcher as wl
        from unittest.mock import MagicMock

        if wl.tk is None:
            self.skipTest("tkinter unavailable")

        app = None
        try:
            with (
                patch.object(wl.pc, "resolve_game_dirs", return_value=("", "")),
                patch.object(wl, "WindowsFloatingHUD", return_value=MagicMock(diegetic_mode=True)),
                patch.object(wl.LQSNCoachDesktopApp, "_prompt_first_time_dir", lambda self: None),
                patch.object(wl.LQSNCoachDesktopApp, "_start_check_updates", lambda self, silent=True: None),
            ):
                try:
                    app = wl.LQSNCoachDesktopApp()
                except Exception as exc:
                    if "display" in str(exc).lower() or "tclerror" in type(exc).__name__.lower():
                        self.skipTest(f"headless display unavailable: {exc}")
                    raise

                # 移到屏幕外完成真实布局测量与事件派发，避免测试闪烁抢焦点
                cur_size = app.root.geometry().split("+")[0]
                app.root.geometry(f"{cur_size}+10000+10000")
                app.root.update()

                avail_w, avail_h = app._get_screen_work_area()
                if avail_h >= 780:
                    self.assertFalse(
                        bool(app._scroll_bar.winfo_ismapped()),
                        "常规桌面分辨率下初始窗口应完整展示首页卡片，无需出现滚动条",
                    )
                    btn_bottom = (
                        app.btn_open_dashboard.winfo_rooty()
                        - app._scroll_canvas.winfo_rooty()
                        + app.btn_open_dashboard.winfo_height()
                    )
                    self.assertLessEqual(
                        btn_bottom,
                        app._scroll_canvas.winfo_height() + 2,
                        "『打开作战室网页』按钮在初始窗口中必须无需滚动直接可见",
                    )

                # 验证鼠标滚轮划过中间三个下拉框时绝不篡改当前选中项
                strat_before = app.var_strategy.get()
                fstat_before = app.var_focus_stat.get()
                fbonus_before = app.var_focus_bonus.get()
                for cb in (app.cb_strategy, app.cb_focus_stat, app.cb_focus_bonus):
                    self.assertIsNotNone(cb)
                    res = app._on_combobox_mousewheel(
                        type("Ev", (), {"widget": cb, "delta": -120, "num": None})()
                    )
                    self.assertEqual(res, "break")
                    cb.event_generate("<MouseWheel>", delta=-120)
                    cb.event_generate("<MouseWheel>", delta=120)
                    app.root.update()

                self.assertEqual(app.var_strategy.get(), strat_before)
                self.assertEqual(app.var_focus_stat.get(), fstat_before)
                self.assertEqual(app.var_focus_bonus.get(), fbonus_before)

                # 当窗口被手动压矮需要滚动时，在中间下拉框上滚轮应顺畅滚动外层页面且仍不改值
                app.root.minsize(468, 400)
                app.root.geometry("520x420+10000+10000")
                app.root.update()
                app._sync_scroll_layout()
                app.root.update()
                y0 = app._scroll_canvas.yview()[0]
                app._on_combobox_mousewheel(
                    type("Ev", (), {"widget": app.cb_strategy, "delta": -120, "num": None})()
                )
                y1 = app._scroll_canvas.yview()[0]
                self.assertGreater(y1, y0)
                self.assertEqual(app.var_strategy.get(), strat_before)
        finally:
            if app is not None:
                app._closing = True
                try:
                    app.root.destroy()
                except Exception:
                    pass

    def test_minigame_ui_slot_matches_lua_table_sort_all_real_cases(self):
        """2026-11-16 ~ 2026-12-03 五组实机回归：小游戏槽位严格复现 Lua table.sort 单档不稳定快排（含 3≺12≺36≺3 环）。"""
        import ev_engine

        # 5 组实机日志 games_list -> 屏幕左到右 game_id 顺序（全部 5/5 命中）
        real_cases = [
            (
                "2026-11-16 [H1,H2,L] 首尾交换翻转平手项",
                [
                    {"idx": 1, "game_id": 36, "price": 100, "mates": 0},
                    {"idx": 2, "game_id": 12, "price": 100, "mates": 0},
                    {"idx": 3, "game_id": 32, "price": 80, "mates": 0},
                ],
                [32, 12, 36],
            ),
            (
                "2026-11-17 异价乱序",
                [
                    {"idx": 1, "game_id": 35, "price": 40, "mates": 0},
                    {"idx": 2, "game_id": 21, "price": 50, "mates": 0},
                    {"idx": 3, "game_id": 34, "price": 30, "mates": 0},
                ],
                [34, 35, 21],
            ),
            (
                "2026-12-01 异价乱序",
                [
                    {"idx": 1, "game_id": 11, "price": 65, "mates": 0},
                    {"idx": 2, "game_id": 19, "price": 45, "mates": 0},
                    {"idx": 3, "game_id": 3, "price": 85, "mates": 0},
                ],
                [19, 11, 3],
            ),
            (
                "2026-12-02 [H1,H2,L] 首尾交换翻转平手项 (3 ≺ 12)",
                [
                    {"idx": 1, "game_id": 12, "price": 100, "mates": 0},
                    {"idx": 2, "game_id": 3, "price": 100, "mates": 0},
                    {"idx": 3, "game_id": 31, "price": 60, "mates": 0},
                ],
                [31, 3, 12],
            ),
            (
                "2026-12-03 [L,H1,H2] 无交换保原序 (36 ≺ 3)",
                [
                    {"idx": 1, "game_id": 10, "price": 60, "mates": 0},
                    {"idx": 2, "game_id": 36, "price": 100, "mates": 0},
                    {"idx": 3, "game_id": 3, "price": 100, "mates": 0},
                ],
                [10, 36, 3],
            ),
        ]
        for label, mg_list, expected_gids in real_cases:
            ordered = [int(m["game_id"]) for m in ev_engine.sort_minigames_for_ui(mg_list)]
            self.assertEqual(ordered, expected_gids, msg=label)

        # 补充验证 [H, L1, L2] 同样触发首尾交换翻转 L1/L2，而 [H1, L, H2] / [L1, H, L2] / 全同档保原序
        self.assertEqual(
            [int(m["game_id"]) for m in ev_engine.sort_minigames_for_ui([
                {"idx": 1, "game_id": 3, "price": 100, "mates": 0},
                {"idx": 2, "game_id": 10, "price": 60, "mates": 0},
                {"idx": 3, "game_id": 31, "price": 60, "mates": 0},
            ])],
            [31, 10, 3],
        )
        self.assertEqual(
            [int(m["game_id"]) for m in ev_engine.sort_minigames_for_ui([
                {"idx": 1, "game_id": 36, "price": 100, "mates": 0},
                {"idx": 2, "game_id": 10, "price": 60, "mates": 0},
                {"idx": 3, "game_id": 3, "price": 100, "mates": 0},
            ])],
            [10, 36, 3],
        )

        # 端到端角标位置校验：12-02 实机 ([12, 3, 31] -> 中卡投射3、右卡防守12) & 12-03 实机 ([10, 36, 3] -> 中卡运控36、右卡投射3)
        strat = lc.load_strategy("training_flow")
        m_opts = hb.DEFAULT_HUD_ANCHORS["minigame_screen"]["options"]

        for mg_list, exp_slots, exp_mid, exp_right in [
            (
                [
                    {"idx": 1, "game_id": 12, "price": 100, "mates": 0},
                    {"idx": 2, "game_id": 3, "price": 100, "mates": 0},
                    {"idx": 3, "game_id": 31, "price": 60, "mates": 0},
                ],
                {31: 1, 3: 2, 12: 3},
                "投射",
                "防守",
            ),
            (
                [
                    {"idx": 1, "game_id": 10, "price": 60, "mates": 0},
                    {"idx": 2, "game_id": 36, "price": 100, "mates": 0},
                    {"idx": 3, "game_id": 3, "price": 100, "mates": 0},
                ],
                {10: 1, 36: 2, 3: 3},
                "运控",
                "投射",
            ),
        ]:
            state = lc.make_initial_state()
            state["round_type"] = 2
            state["exp_round"] = 27
            state["weekend_day"] = 1
            state["ps"] = 100
            state["gold"] = 200
            state["props"] = {101: 1250, 102: 900, 103: 1175, 104: 800, 105: 900, 106: 900}
            state["prop_max"] = {101: 1800, 102: 1800, 103: 1800, 104: 1800, 105: 1800, 106: 1800}
            state["minigame_list"] = mg_list
            wk = lc.evaluate_weekend_and_shop(state, strat)
            slot_by_gid = {int(m["game_id"]): int(m["ui_slot"]) for m in wk["scored_minigame"]}
            self.assertEqual(slot_by_gid, exp_slots)
            specs, _ = hb.build_badges_for_mode("weekend_minigame", state, last_wk_adv=wk)
            by_rx = {round(float(sp["rx"]), 4): str(sp.get("right") or "") for sp in specs}
            self.assertIn(exp_mid, by_rx.get(round(float(m_opts["2"]["rx"]), 4), ""))
            self.assertIn(exp_right, by_rx.get(round(float(m_opts["3"]["rx"]), 4), ""))

    def test_issue14_hud_controller_base_set_hud_config_in_initactor_without_attr_error(self):
        """Issue #14 回归：WindowsFloatingHUD 停在 initactor 时触发 set_hud_config 不得缺 _last_note_scan_badge。"""
        import hud_controller_base

        class _MinimalWinLikeHUD(hud_controller_base.HUDControllerBase):
            def __init__(self):
                self._init_controller_base(
                    hud_config={"diegetic_mode": True, "recommendations": {"note": True}},
                    note_markup_fn=lambda adv, scan_status_line="": f"NOTE:{adv['character']['short_name']}|{scan_status_line}",
                )
                self.headers = []
                self.markups = []

            def _update_header(self, header_markup: str) -> None:
                self.headers.append(header_markup)

            def set_markup(self, markup_str: str, **kwargs) -> None:
                self.markups.append(markup_str)

            def hide_all_badges(self) -> None:
                pass

            def _apply_current_markup(self, sync_badges=None) -> None:
                pass

            def sync_position_and_raise(self, force: bool = False, sync_badges=None):
                pass

        hud = _MinimalWinLikeHUD()
        self.assertEqual(hud._last_note_scan_badge, "")
        self.assertEqual(hud._last_note_scan_status, "")

        adv = {
            "character": {"id": 1022, "short_name": "测试球员", "best_pos": "SG"},
            "borrow_combos": [],
            "pure_own_combos": [],
            "equip_icon_items": [],
        }
        hud._active_view_mode = "initactor"
        hud.render_note_selection(adv, scan_badge="跟拍就绪", scan_status_line="已收录12张")
        self.assertEqual(hud._last_note_scan_badge, "跟拍就绪")
        self.assertEqual(hud._last_note_scan_status, "已收录12张")

        # 模拟外部修改 hud_config.json 触发 set_hud_config 热同步（不应抛 AttributeError）
        hud.set_hud_config({"diegetic_mode": True, "recommendations": {"note": True}})
        self.assertGreaterEqual(len(hud.headers), 2)
        self.assertEqual(hud._last_note_scan_badge, "跟拍就绪")
        self.assertIn("测试球员", hud.headers[-1])
        self.assertIn("已收录12张", hud.markups[-1])

    def test_issue14_screen_capture_win32_64bit_handles_safe_and_fallback(self):
        """Issue #14 runtime_error 回归：64 位 GDI 句柄不得炸 OverflowError 穿透 capture_game_frame，且清理不漏。"""
        import ctypes
        import types
        import screen_capture

        cleaned = {"select": 0, "del_obj": 0, "del_dc": 0, "rel_dc": 0}

        class _FakeRect(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        class _FakePoint(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        class _FakeUser32:
            def GetWindowRect(self, _hwnd, ref):
                ref._obj.right, ref._obj.bottom = 1280, 720
                return 1

            def GetClientRect(self, _hwnd, ref):
                ref._obj.right, ref._obj.bottom = 1280, 720
                return 1

            def ClientToScreen(self, _hwnd, ref):
                ref._obj.x, ref._obj.y = 0, 0
                return 1

            def GetWindowDC(self, _hwnd):
                return 0xFFFFFFFF92011234

            def PrintWindow(self, _hwnd, _dc, _flag):
                raise ctypes.ArgumentError("argument 2: OverflowError: int too long to convert")

            def ReleaseDC(self, _hwnd, _dc):
                cleaned["rel_dc"] += 1
                return 1

        class _FakeGdi32:
            def CreateCompatibleDC(self, _dc):
                return 0xFFFFFFFF88001122

            def CreateCompatibleBitmap(self, _dc, _w, _h):
                return 0xFFFFFFFF77003344

            def SelectObject(self, _dc, _obj):
                cleaned["select"] += 1
                return 0xFFFFFFFF66005566

            def DeleteObject(self, _obj):
                cleaned["del_obj"] += 1
                return 1

            def DeleteDC(self, _dc):
                cleaned["del_dc"] += 1
                return 1

        fake_windll = types.SimpleNamespace(user32=_FakeUser32(), gdi32=_FakeGdi32())
        fake_wintypes = types.SimpleNamespace(
            RECT=_FakeRect,
            POINT=_FakePoint,
            DWORD=ctypes.c_ulong,
            LONG=ctypes.c_long,
            WORD=ctypes.c_ushort,
        )

        # 1) PrintWindow 内部报错必须被吞掉返回 None，同时完整释放 GDI 句柄
        with patch.object(screen_capture, "IS_WINDOWS", True), \
             patch.object(ctypes, "windll", fake_windll, create=True), \
             patch.object(ctypes, "wintypes", fake_wintypes, create=True):
            res = screen_capture._capture_windows_hwnd_printwindow(0x1234)
            self.assertIsNone(res)
            self.assertEqual(cleaned, {"select": 2, "del_obj": 1, "del_dc": 1, "rel_dc": 1})

            # 2) capture_game_frame 应顺利回退到 _capture_windows_hwnd_imagegrab 而非抛异常
            sentinel_img = screen_capture.Image.new("RGB", (640, 360), (80, 90, 100)) if screen_capture.Image else None
            with patch.object(screen_capture, "_capture_windows_hwnd_imagegrab", return_value=sentinel_img) as m_fb:
                out = screen_capture.capture_game_frame(hwnd=0x1234)
                if sentinel_img is not None:
                    self.assertIsNotNone(out)
                    m_fb.assert_called_once()

    def test_issue14_feedback_dialog_high_dpi_geometry_and_bottom_pinned(self):
        """Issue #14 fbtoy 回归：高 DPI（4K 1.5x / 1080p 1.5x / 矮屏）弹窗尺寸自适应且底部提交栏优先固定。"""
        import inspect
        import issue_reporter

        # 1. 4K @ 1.5x（fbtoy 实机环境：3840x2160 @ 1.5x）应按 DPI 放大，不再被写死 580x690 挤掉按钮
        w4k, h4k, mw4k, mh4k = issue_reporter.compute_feedback_dialog_geometry(
            1.5, 3840, 2100, has_auto_banner=True
        )
        self.assertGreater(w4k, 700)
        self.assertGreater(h4k, 900)
        self.assertLessEqual(mw4k, w4k)
        self.assertLessEqual(mh4k, h4k)

        # 2. 1080p @ 1.5x 与 768p 矮屏均严格限幅在屏幕可用工作区内
        w1080, h1080, _, _ = issue_reporter.compute_feedback_dialog_geometry(
            1.5, 1920, 1032, has_auto_banner=True
        )
        self.assertLessEqual(w1080, 1920 - 40)
        self.assertLessEqual(h1080, 1032 - 48)

        w768, h768, mw768, mh768 = issue_reporter.compute_feedback_dialog_geometry(
            1.25, 1366, 720, has_auto_banner=True
        )
        self.assertLessEqual(h768, 720 - 48)
        self.assertLessEqual(mh768, h768)
        self.assertLessEqual(mw768, w768)

        # 3. 布局顺序守卫：底部固定栏 footer_wrap 必须在中间表单 body_wrap 之前 pack(side="bottom")
        src = inspect.getsource(issue_reporter.open_feedback_dialog)
        idx_footer = src.index('footer_wrap.pack(side="bottom"')
        idx_body = src.index('body_wrap.pack(side="top", fill="both", expand=True')
        self.assertLess(idx_footer, idx_body, "底部按钮栏必须早于中间可伸缩表单 pack(side='bottom')")

    def test_issue14_sanitize_text_redacts_custom_app_dir(self):
        """脱敏增强：非 Users 盘自定义路径（如 E:\\dev\\HoopCoach\\HoopCoach）同步脱敏为 <APP_DIR>。"""
        import issue_reporter
        import platform_compat as pc

        with patch.object(pc, "BASE_DIR", r"E:\dev\HoopCoach\HoopCoach"), \
             patch.object(pc, "IS_WINDOWS", True):
            raw = 'File "e:\\dev\\HoopCoach\\HoopCoach\\src\\win_launcher.py", line 3126'
            cleaned = issue_reporter.sanitize_text(raw)
            self.assertNotIn("E:\\dev", cleaned)
            self.assertNotIn("e:\\dev", cleaned)
            self.assertIn("<APP_DIR>", cleaned)
            self.assertIn("win_launcher.py", cleaned)

    def test_enter_training_hud_visibility_self_heal_and_topmost(self):
        """回归：进入训练(ycjm01 / ycjm02)时清理残留遮挡态，Windows HUD 具备显隐自愈与周期置顶保活。"""
        import edu_state_machine as esm
        import win_floating_hud as wfh

        # 1) 从加载/剧情进入育成主界面 ycjm01：自动清理残留 loading 与 edu_state_id=2，不卡在 hidden
        st = esm.make_initial_state()
        st["active_ui_views"] = {"ui.view.edu_train_loading_view", "ui.view.common_loading_view"}
        st["edu_state_id"] = 2
        st["train_anim_lock"] = False
        esm.update_ui_state_from_line(st, "[SceneMgr] SetActiveScene: ycjm01")
        self.assertEqual(esm.compute_active_hud_view_mode(st), "ycjm01")

        # 1b) 若剧情对话 story_view 仍处于活跃展示且 edu_state_id==2，切入 ycjm01 不得误清 story_view
        st_story = esm.make_initial_state()
        st_story["active_ui_views"] = {"ui.view.story_view", "ui.view.common_loading_view"}
        st_story["edu_state_id"] = 2
        esm.update_ui_state_from_line(st_story, "[SceneMgr] SetActiveScene: ycjm01")
        self.assertEqual(st_story["edu_state_id"], 2)
        self.assertIn("ui.view.story_view", st_story["active_ui_views"])

        # 2) 进入 6 选 1 训练界面 ycjm02（即使有残留 train_anim_lock / loading / edu_state_id=2）稳定返回 ycjm02
        st2 = esm.make_initial_state()
        st2["ycjm_scene"] = "ycjm01"
        st2["edu_state_id"] = 2
        st2["train_anim_lock"] = True
        st2["active_ui_views"] = {"ui.view.edu_train_loading_view"}
        esm.update_ui_state_from_line(st2, "[SceneMgr] SetActiveScene: ycjm02")
        self.assertFalse(st2["train_anim_lock"])
        self.assertEqual(esm.compute_active_hud_view_mode(st2), "ycjm02")

        # 3) CameraStack 提前切镜到 EduSceneCamera2-1 时同样清掉残留 edu_state_id=2
        st3 = esm.make_initial_state()
        st3["ycjm_scene"] = "ycjm01"
        st3["edu_state_id"] = 2
        esm.update_ui_state_from_line(st3, "[CameraStack]ResetBaseCamera: [EduSceneCamera1-1] => [EduSceneCamera2-1]")
        self.assertEqual(esm.compute_active_hud_view_mode(st3), "ycjm02")

        # 4) WindowsFloatingHUD.sync_position_and_raise 具备失步自愈与周期置顶保活
        class _DummyWin:
            def __init__(self):
                self._visible = True

        class _DummyBadgePool:
            def __init__(self):
                self.windows = [_DummyWin()]
                self.topmost_calls = 0
                self.apply_calls = 0

            def get_hwnds(self):
                return set()

            def apply_specs(self, specs, rect):
                self.apply_calls += 1

            def ensure_topmost(self):
                self.topmost_calls += 1

            def hide_all(self):
                pass

        class _DummyTkRoot:
            def update_idletasks(self):
                pass

            def winfo_reqwidth(self):
                return 260

            def winfo_reqheight(self):
                return 30

            def winfo_x(self):
                return 100

            def winfo_y(self):
                return 20

            def geometry(self, _g):
                pass

        hud = wfh.WindowsFloatingHUD.__new__(wfh.WindowsFloatingHUD)
        hud._closing = False
        hud.drag_active = False
        hud.user_enabled = True
        hud.follow_game_focus = False
        hud.diegetic_mode = True
        hud._active_view_mode = "hidden"
        hud._scene_hidden = True
        hud._scene_suppressed_by_config = False
        hud._in_scene_refresh = False
        hud._pending_hide_job = None
        hud._last_state = st2
        hud._is_shown = True
        hud.collapsed = False
        hud._header_hwnd = 0
        hud._body_hwnd = 0
        hud._cached_game_hwnd = 0
        hud.last_game_rect = (0, 0, 1920, 1080)
        hud.anchors = {}
        hud._top_slot_custom_offset = None
        hud._trough_custom_offset = None
        hud.custom_offset = None
        hud.manual_pos = None
        hud._active_badge_specs = [{"left": "★", "right": "测试", "rx": 0.74, "ry": 0.3}]
        hud.badge_pool = _DummyBadgePool()
        hud.root = _DummyTkRoot()
        hud._compute_view_mode = esm.compute_active_hud_view_mode
        hud._resolve_effective_view_mode = lambda real_mode, _s=None: real_mode
        hud._sync_live_scan_overlay = lambda *_a, **_kw: None
        hud._set_windows_visible = lambda *_a, **_kw: None
        hud._uses_bottom_trough = lambda: False

        refreshed = []
        hud.refresh_scene_overlay = lambda s: refreshed.append(s)
        with patch.object(wfh, "IS_WINDOWS", False):
            hud.sync_position_and_raise(force=False)
        self.assertEqual(len(refreshed), 1, "当真实模式为 ycjm02 但 _scene_hidden=True 时应自动自愈重刷")

        hud._scene_hidden = False
        hud._active_view_mode = "ycjm02"
        with patch.object(wfh, "IS_WINDOWS", True), \
             patch.object(wfh, "win32_find_game_hwnd", return_value=12345), \
             patch.object(wfh, "win32_query_game_rect", return_value=(0, 0, 1920, 1080)):
            hud.sync_position_and_raise(force=False)
        self.assertEqual(hud.badge_pool.topmost_calls, 1, "可见状态下周期同步应保活角标 HWND_TOPMOST")

    def test_screen_capture_win32_sig_does_not_break_hud_game_rect(self):
        """回归：选器材页触发 screen_capture._configure_win32_capture_apis 后，platform_compat.win32_query_game_rect 不得因 LP_RECT 冲突返回 None。"""
        import ctypes
        import platform_compat as pc
        import screen_capture as sc

        if not pc.IS_WINDOWS:
            self.skipTest("仅在 Windows 平台验证 user32 ctypes 签名兼容性")

        import ctypes.wintypes as wt
        self.assertIs(pc._RECT, wt.RECT)
        self.assertIs(pc._POINT, wt.POINT)

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        sc._configure_win32_capture_apis(user32, gdi32)

        desktop_hwnd = int(user32.GetDesktopWindow())
        self.assertGreater(desktop_hwnd, 0)

        crect = pc._RECT()
        self.assertTrue(bool(user32.GetClientRect(desktop_hwnd, ctypes.byref(crect))))
        self.assertGreater(crect.right - crect.left, 100)
        pt = pc._POINT(0, 0)
        user32.ClientToScreen(desktop_hwnd, ctypes.byref(pt))

        class _CustomRect(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        r_custom = _CustomRect()
        self.assertTrue(bool(user32.GetWindowRect(desktop_hwnd, ctypes.byref(r_custom))))
        self.assertGreater(r_custom.right - r_custom.left, 100)

        with patch.object(pc, "win32_find_game_hwnd", return_value=desktop_hwnd):
            rect = pc.win32_query_game_rect()
        self.assertIsNotNone(rect)
        self.assertGreater(rect[2], 100)
        self.assertGreater(rect[3], 100)

    def test_hud_default_positions_initactor_centered_and_training_shifted_down(self):
        """回归：选人阶段弹窗默认水平居中；进入训练后置顶浮窗默认水平居中且竖直下移避开顶部金币栏。"""
        import hud_badges as hb
        import win_floating_hud as wfh

        class _DummyTkRoot:
            def __init__(self, reqw=360, reqh=32):
                self._reqw = reqw
                self._reqh = reqh
                self._x = 0
                self._y = 0
                self.geoms = []

            def update_idletasks(self):
                pass

            def winfo_reqwidth(self):
                return self._reqw

            def winfo_reqheight(self):
                return self._reqh

            def winfo_x(self):
                return self._x

            def winfo_y(self):
                return self._y

            def geometry(self, spec):
                self.geoms.append(spec)
                if spec.startswith("+"):
                    parts = spec[1:].split("+")
                    self._x = int(parts[0])
                    self._y = int(parts[1])

        class _DummyBadgePool:
            def hide_all(self):
                pass

            def get_hwnds(self):
                return set()

            def apply_specs(self, _specs, _rect):
                pass

            def ensure_topmost(self):
                pass

        # 1. 验证默认锚点配置
        top_slot = hb.DEFAULT_HUD_ANCHORS["top_bar_slot"]
        self.assertAlmostEqual(top_slot["rx"], 0.500, places=3)
        self.assertGreaterEqual(top_slot["ry"], 0.085)

        hud = object.__new__(wfh.WindowsFloatingHUD)
        hud._closing = False
        hud.drag_active = False
        hud.user_enabled = True
        hud.diegetic_mode = True
        hud.follow_game_focus = False
        hud._scene_hidden = False
        hud._scene_suppressed_by_config = False
        hud._in_scene_refresh = False
        hud._pending_hide_job = None
        hud._last_state = None
        hud._is_shown = True
        hud.collapsed = False
        hud._header_hwnd = 0
        hud._body_hwnd = 0
        hud._cached_game_hwnd = 0
        hud.last_game_rect = None
        hud.anchors = hb.load_ui_anchor_coords(coords_file="__nonexistent_coords__.json")
        hud._top_slot_custom_offset = None
        hud._trough_custom_offset = None
        hud.custom_offset = None
        hud.manual_pos = None
        hud._active_badge_specs = []
        hud.badge_pool = _DummyBadgePool()
        hud._sync_live_scan_overlay = lambda *_a, **_kw: None
        hud._set_windows_visible = lambda *_a, **_kw: None
        hud._sync_body_geometry = lambda *_a, **_kw: None

        # 2. 选人阶段 (initactor)：1920x1080 下宽度 400 的弹窗应默认水平居中 x = (1920 - 400) // 2 = 760
        hud._active_view_mode = "initactor"
        hud.root = _DummyTkRoot(reqw=400, reqh=32)
        with patch.object(wfh, "IS_WINDOWS", True), \
             patch.object(wfh, "win32_find_game_hwnd", return_value=12345), \
             patch.object(wfh, "win32_query_game_rect", return_value=(0, 0, 1920, 1080)):
            hud.sync_position_and_raise(force=True)
        self.assertEqual(hud.root._x, (1920 - 400) // 2)
        self.assertEqual(hud.root._y, 12)

        # 3. 进入训练后 (ycjm02)：1920x1080 下宽度 280、高 32 的置顶浮窗应默认水平居中且竖直下移避开顶部金币栏（顶边 > 70px）
        hud._active_view_mode = "ycjm02"
        hud.root = _DummyTkRoot(reqw=280, reqh=32)
        with patch.object(wfh, "IS_WINDOWS", True), \
             patch.object(wfh, "win32_find_game_hwnd", return_value=12345), \
             patch.object(wfh, "win32_query_game_rect", return_value=(0, 0, 1920, 1080)):
            hud.sync_position_and_raise(force=True)
        self.assertEqual(hud.root._x, (1920 - 280) // 2)
        self.assertGreater(hud.root._y, 70, "训练置顶浮窗顶边应明显低于顶部金币状态栏")
        self.assertLess(hud.root._y, 130, "训练置顶浮窗不应下移过多遮挡主画面")

    def test_hold_to_drag_state_machine_and_center_snap(self):
        """回归：140ms 静默零闪屏、520ms 先慢后快蓄力解锁、未满松手平滑退条回缩、解锁微弹、中线磁吸与松手绿闪。"""
        from hud_controller_base import HoldToDragController

        clock = [10.0]
        ctrl = HoldToDragController(now_fn=lambda: clock[0])

        # 1. 普通短点（<=140ms）松手：零进度、直接归 idle 不闪条
        ctrl.begin_press(500, 100, 400, 80)
        self.assertTrue(ctrl.is_arming())
        clock[0] = 10.12  # 静默期内进度恒为 0
        self.assertEqual(ctrl.get_visual_state()["progress"], 0.0)
        self.assertFalse(ctrl.finish_release())
        self.assertEqual(ctrl.phase, "idle")

        # 2. 半蓄力（300ms）松手：先慢后快蓄力中，松手进入平滑退条回缩（receding）而非瞬间闪灭
        clock[0] = 12.0
        ctrl.begin_press(500, 100, 400, 80)
        clock[0] = 12.30  # 超静默 160ms，尚未满 520ms
        mid_prog = ctrl.get_visual_state()["progress"]
        self.assertGreater(mid_prog, 0.05)
        self.assertLess(mid_prog, 0.40)  # ease-in 起步克制不猛冲
        self.assertFalse(ctrl.finish_release())
        self.assertEqual(ctrl.phase, "receding")
        clock[0] = 12.39  # 退条中段应平滑缩小
        rec_prog = ctrl.get_visual_state()["progress"]
        self.assertGreater(rec_prog, 0.0)
        self.assertLess(rec_prog, mid_prog)
        clock[0] = 12.50  # 180ms 退条完成回 idle
        self.assertEqual(ctrl.tick(), "recede_done")
        self.assertEqual(ctrl.phase, "idle")

        # 3. 蓄力中途移动超过容差（8px）立即取消
        clock[0] = 15.0
        ctrl.begin_press(500, 100, 400, 80)
        clock[0] = 15.10
        self.assertEqual(ctrl.update_pointer(520, 100), "cancelled")
        self.assertEqual(ctrl.phase, "idle")

        # 4. 完整长按 520ms 解锁 + 上浮微弹 + 中线磁吸 + 松手绿闪落锁
        clock[0] = 20.0
        ctrl.begin_press(500, 100, 400, 80)
        clock[0] = 20.53
        self.assertEqual(ctrl.tick(), "just_unlocked")
        self.assertTrue(ctrl.is_unlocked())
        clock[0] = 20.61  # 解锁后 80ms 处于上浮轻弹期
        self.assertLess(ctrl.get_visual_state()["unlock_pop_dy"], 0)

        # 1920x1080 下宽度 280 的中线位置 x = (1920 - 280) // 2 = 820；移到 826（偏 6px <= 12px）应磁吸到 820
        nx, ny, snapped = ctrl.compute_drag_pos(
            500 + (826 - 400),
            100 + (150 - 80),
            (0, 0, 1920, 1080),
            280,
            32,
        )
        self.assertTrue(snapped)
        self.assertEqual(nx, 820)
        self.assertEqual(ny, 150)

        # 移远离开中线应解除磁吸
        nx2, _ny2, snapped2 = ctrl.compute_drag_pos(
            500 + (600 - 400),
            100 + (150 - 80),
            (0, 0, 1920, 1080),
            280,
            32,
        )
        self.assertFalse(snapped2)
        self.assertEqual(nx2, 600)

        # 松手返回 True（触发持久化）并切入 saved_flash，超时后回归 idle
        self.assertTrue(ctrl.finish_release())
        self.assertEqual(ctrl.phase, "saved_flash")
        self.assertGreater(ctrl.get_visual_state()["flash_alpha"], 0.5)
        clock[0] = 21.10
        self.assertEqual(ctrl.tick(), "flash_done")
        self.assertEqual(ctrl.phase, "idle")

    def test_hud_positions_normalization_resolution_scaling_and_reset(self):
        """回归：hud_positions 白名单规范化、跨分辨率等比还原与 reset_position 清空持久化。"""
        import coach_catalogs as cc
        import hud_badges as hb
        import win_floating_hud as wfh

        norm_cfg = cc._normalize_hud_config_dict({
            "hud_positions": {
                "top_bar_slot": {"rx": 0.25, "ry": 0.15},
                "initactor": {"rx": 1.5, "ry": -0.3},  # 越界应自动钳位
                "unknown_slot": {"rx": 0.5, "ry": 0.5},  # 非白名单丢弃
                "compact_card": {"rx": "bad", "ry": 0.2},  # 非法值丢弃
            }
        })
        hp = norm_cfg["hud_positions"]
        self.assertIn("top_bar_slot", hp)
        self.assertEqual(hp["top_bar_slot"], {"rx": 0.25, "ry": 0.15})
        self.assertEqual(hp["initactor"], {"rx": 0.98, "ry": 0.005})
        self.assertNotIn("unknown_slot", hp)
        self.assertNotIn("compact_card", hp)

        # 构造轻量 HUD 验证 1080p 保存 -> 2560x1440 等比还原 -> reset_position 清空
        class _DummyTkRoot:
            def __init__(self, reqw=280, reqh=32):
                self._reqw = reqw
                self._reqh = reqh
                self._x = 0
                self._y = 0

            def update_idletasks(self):
                pass

            def winfo_reqwidth(self):
                return self._reqw

            def winfo_reqheight(self):
                return self._reqh

            def winfo_x(self):
                return self._x

            def winfo_y(self):
                return self._y

            def geometry(self, spec):
                if spec.startswith("+"):
                    parts = spec[1:].split("+")
                    self._x = int(parts[0])
                    self._y = int(parts[1])

        class _DummyBadgePool:
            def hide_all(self):
                pass

            def get_hwnds(self):
                return set()

            def apply_specs(self, _specs, _rect):
                pass

            def ensure_topmost(self):
                pass

        persisted_log = []
        hud = object.__new__(wfh.WindowsFloatingHUD)
        hud._closing = False
        hud.drag_active = False
        hud.user_enabled = True
        hud.diegetic_mode = True
        hud.follow_game_focus = False
        hud._scene_hidden = False
        hud._scene_suppressed_by_config = False
        hud._in_scene_refresh = False
        hud._pending_hide_job = None
        hud._last_state = None
        hud._is_shown = True
        hud.collapsed = False
        hud._header_hwnd = 0
        hud._body_hwnd = 0
        hud._cached_game_hwnd = 0
        hud.last_game_rect = None
        hud.hud_config = {"diegetic_mode": True, "hud_positions": {}}
        hud.anchors = hb.load_ui_anchor_coords(coords_file="__nonexistent_coords__.json")
        hud._top_slot_custom_offset = None
        hud._trough_custom_offset = None
        hud.custom_offset = None
        hud.manual_pos = None
        hud._active_badge_specs = []
        hud.badge_pool = _DummyBadgePool()
        hud._sync_live_scan_overlay = lambda *_a, **_kw: None
        hud._set_windows_visible = lambda *_a, **_kw: None
        hud._sync_body_geometry = lambda *_a, **_kw: None
        hud.on_positions_changed_cb = lambda pos: persisted_log.append(dict(pos))
        hud._active_view_mode = "ycjm02"
        hud.root = _DummyTkRoot(reqw=280, reqh=32)

        # 在 1920x1080 将训练顶栏拖到左上区域 (x=340, y=146 -> 中心 rx=0.25, ry=0.15)
        rel = hud._save_slot_position("top_bar_slot", 340, 146, (0, 0, 1920, 1080), 280, 32)
        self.assertIsNotNone(rel)
        self.assertAlmostEqual(rel["rx"], 0.25, places=3)
        self.assertAlmostEqual(rel["ry"], 0.15, places=3)
        self.assertEqual(len(persisted_log), 1)

        # 切换到 2560x1440 分辨率应按相对比例精准还原 (cx=640 -> x=500, cy=216 -> y=200)
        with patch.object(wfh, "IS_WINDOWS", True), \
             patch.object(wfh, "win32_find_game_hwnd", return_value=12345), \
             patch.object(wfh, "win32_query_game_rect", return_value=(0, 0, 2560, 1440)):
            hud.sync_position_and_raise(force=True)
        self.assertEqual(hud.root._x, 500)
        self.assertEqual(hud.root._y, 200)

        # 复位后清空持久化并回到 2560x1440 默认水平居中
        with patch.object(wfh, "IS_WINDOWS", True), \
             patch.object(wfh, "win32_find_game_hwnd", return_value=12345), \
             patch.object(wfh, "win32_query_game_rect", return_value=(0, 0, 2560, 1440)):
            hud.reset_position()
        self.assertEqual(hud.hud_config["hud_positions"], {})
        self.assertEqual(persisted_log[-1], {})
        self.assertEqual(hud.root._x, (2560 - 280) // 2)

    def test_hud_right_click_no_longer_toggles_diegetic_style(self):
        """回归：风格切换收归控制台，浮窗右键不再误触切换贴身/紧凑模式；仅紧凑模式右键折叠。"""
        import win_floating_hud as wfh

        hud = object.__new__(wfh.WindowsFloatingHUD)
        hud.diegetic_mode = True
        hud._active_view_mode = "ycjm02"
        hud.collapsed = False
        apply_calls = []
        hud._apply_current_markup = lambda *_a, **_kw: apply_calls.append(1)

        # 贴身模式右键：绝不切换 diegetic_mode，也不折叠
        hud._on_header_right_click(None)
        self.assertTrue(hud.diegetic_mode)
        self.assertFalse(hud.collapsed)
        self.assertEqual(len(apply_calls), 0)

        # 选人卡片右键：仅在完整贴纸卡与单行胶囊之间折叠/展开，绝不切风格
        hud._active_view_mode = "initactor"
        hud._on_header_right_click(None)
        self.assertTrue(hud.diegetic_mode)
        self.assertTrue(hud.collapsed)
        self.assertEqual(len(apply_calls), 1)
        hud._on_header_right_click(None)
        self.assertTrue(hud.diegetic_mode)
        self.assertFalse(hud.collapsed)
        self.assertEqual(len(apply_calls), 2)

        # 紧凑卡片模式右键：仅折叠/展开正文，不切风格
        hud.diegetic_mode = False
        hud._active_view_mode = "ycjm02"
        hud._on_header_right_click(None)
        self.assertFalse(hud.diegetic_mode)
        self.assertTrue(hud.collapsed)
        self.assertEqual(len(apply_calls), 3)


if __name__ == "__main__":
    unittest.main()
