#!/usr/bin/env python3
"""
雪原越冬合训纯迭代同步（第一刀）专项回归单测：
1. equipment_advisor: 11010 薪火之灯 3★ 满破达标线（自有3★灯+自有3+借1缺失SSR / 未满3★借好友满破灯+自有4）、
   根治 11010 掉入普通卡 42 分 Bug、11004 彻底退出普通训练位、2+2/3+1 阵型计数正确排除双协助卡；
2. note_advisor: 评分 & 实战双模式下任意品质/星级『雪原的历练』绝对优先于任意等级老『经理的超能力』、
   同梯队高星雪原稳压低星雪原、剪枝分桶护栏不误杀低阶雪原、跨位解锁优先护栏、零雪原池 100% 兼容；
3. dashboard_server: /api/planner 正确透传 skill_ok / skill_reason 与 snow_exp_count，
   /api/live 正确透传雪原权威字段（ch6/ch7 max_rounds、气温、三建筑、雪灯祭、温泉、小灯）。
"""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_ROOT, "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import dashboard_server as ds
import edu_state_machine as esm
import equipment_advisor as eq_adv
import note_advisor as na


def _make_note(
    nid: str,
    actor_id: int,
    actor_name: str,
    rank: int,
    score: int,
    *,
    sp_kind: str = "",
    sp_star: int = 0,
    pos_apt: str = "",
    pos_star: int = 0,
    harmony_ids: list[int] | None = None,
) -> dict:
    specials = []
    if sp_kind == "snow_exp":
        specials.append({"entry_id": 0, "name": "雪原的历练", "star": sp_star or 1})
    elif sp_kind == "superpower":
        eid = {7: 314, 6: 317, 5: 316, 4: 315}.get(rank, 314)
        specials.append({"entry_id": eid, "name": "经理的超能力", "star": sp_star or 1})
    if pos_apt:
        specials.append({"entry_id": 0, "name": f"{pos_apt}位置适性", "star": pos_star or 2})
    h_map = {str(cid): 2 for cid in (harmony_ids or [])}
    return {
        "note_id": nid,
        "actor_id": actor_id,
        "actor_name": actor_name,
        "rank": rank,
        "score": score,
        "precision_layer": "log_gt",
        "special_entries": specials,
        "cap_bonuses": {"101": 60, "102": 40},
        "stat_bonuses": {"101": 40, "102": 30},
        "harmony_by_actor": h_map,
        "position_sticker": pos_apt,
    }


class TestBlizzardEquipmentIteration(unittest.TestCase):
    def test_11010_3star_threshold_and_no_42pt_bench_bug(self):
        """验证 11010 3★ 满破分界、未满 3★ 借好友灯且不掉入普通卡/板凳、11004 不混入训练位。"""
        with tempfile.TemporaryDirectory() as tmp:
            pool_path = os.path.join(tmp, "equip_pool.json")
            base_owned = {
                "11002": {"cfg_id": 11002, "level": 50, "break_level": 4, "awake_level": 1},
                "16002": {"cfg_id": 16002, "level": 50, "break_level": 4, "awake_level": 1},
                "16003": {"cfg_id": 16003, "level": 50, "break_level": 4, "awake_level": 1},
                "16004": {"cfg_id": 16004, "level": 50, "break_level": 4, "awake_level": 1},
                # 老赛季口哨也在库中，绝不能混入 4 张普通训练位或板凳位
                "11004": {"cfg_id": 11004, "level": 50, "break_level": 4, "awake_level": 3},
            }
            with (
                mock.patch.object(eq_adv, "EQUIP_POOL_FILE", pool_path),
                mock.patch.object(eq_adv, "_CACHED_DATA", None),
                mock.patch.object(eq_adv, "_CACHED_MTIMES", None),
            ):
                # 1) 自有 11010 为 2★ (awake=2) -> 未满 3★，应借好友满破 3★ 灯 + 自有 4
                owned_2star = dict(base_owned)
                owned_2star["11010"] = {"cfg_id": 11010, "level": 50, "break_level": 4, "awake_level": 2}
                with open(pool_path, "w", encoding="utf-8") as f:
                    json.dump(
                        {
                            "owned_cards": owned_2star,
                            "borrow_lenders": {
                                "11010": [
                                    {"cfg_id": 11010, "lender_name": "雪原大佬", "level": 50, "break_level": 4, "awake_level": 3}
                                ]
                            },
                        },
                        f,
                        ensure_ascii=False,
                    )
                os.utime(pool_path, (1000.0, 1000.0))

                rec_2s = eq_adv.recommend_equipments_for_character(1002, focus_stat=None)
                loadout_2s = rec_2s["owned_loadout"]
                self.assertEqual(len(loadout_2s), 5)
                self.assertEqual(int(loadout_2s[0]["equip"]["id"]), 11010)
                self.assertTrue(loadout_2s[0]["is_borrow"])
                self.assertEqual(loadout_2s[0]["borrow_lender"], "雪原大佬")
                self.assertEqual(loadout_2s[0]["total_score"], 999.0)
                self.assertEqual(loadout_2s[0]["skill_eval"]["badge"], "🏮雪原核心")
                # 4 张训练位和板凳位均严禁出现 11010 或 11004
                train_ids_2s = [int(x["equip"]["id"]) for x in loadout_2s[1:]]
                bench_ids_2s = [int(x["equip"]["id"]) for x in rec_2s["owned_benched"]]
                self.assertNotIn(11010, train_ids_2s)
                self.assertNotIn(11004, train_ids_2s)
                self.assertNotIn(11010, bench_ids_2s)
                self.assertNotIn(11004, bench_ids_2s)

                # 2) 自有 11010 为 3★ 满破 (break=4, awake=3) -> 自有3★灯 + 自有3 + 借1缺失SSR
                owned_3star = dict(base_owned)
                owned_3star["11010"] = {"cfg_id": 11010, "level": 50, "break_level": 4, "awake_level": 3}
                with open(pool_path, "w", encoding="utf-8") as f:
                    json.dump({"owned_cards": owned_3star}, f, ensure_ascii=False)
                os.utime(pool_path, (2000.0, 2000.0))

                rec_3s = eq_adv.recommend_equipments_for_character(1002, focus_stat=None)
                loadout_3s = rec_3s["owned_loadout"]
                self.assertEqual(len(loadout_3s), 5)
                self.assertEqual(int(loadout_3s[0]["equip"]["id"]), 11010)
                self.assertFalse(loadout_3s[0]["is_borrow"])
                self.assertIsNotNone(loadout_3s[0].get("owned_info"))
                borrowed_3s = [x for x in loadout_3s if x.get("is_borrow")]
                self.assertEqual(len(borrowed_3s), 1)
                self.assertNotIn(str(borrowed_3s[0]["equip"]["id"]), owned_3star)

                # 3) 阵型统计正确排除 11010 与 11004
                pat_22 = eq_adv.classify_loadout_pattern(rec_3s["pvp_22_loadout"], rec_3s["character"])
                self.assertEqual(sum(pat_22["counts"].values()), 4)
                self.assertEqual(pat_22["archetype"], "pvp_22")
                self.assertNotIn("协助", pat_22["counts"])

    def test_validate_equip_loadout_lamp_and_legacy_whistle(self):
        r1 = eq_adv.validate_equip_loadout([11010, 11002, 16002, 16003, 16004])
        self.assertTrue(r1["ok"])
        self.assertTrue(r1["has_lamp"])
        self.assertFalse(r1["has_whistle"])

        r2 = eq_adv.validate_equip_loadout([11004, 11002, 16002, 16003, 16004])
        self.assertTrue(r2["ok"])
        self.assertFalse(r2["has_lamp"])
        self.assertTrue(r2["has_whistle"])

    def test_legacy_11004_skill_eval_demoted_and_guide_db_refreshed(self):
        guide_db, _, chars_by_id = eq_adv.load_equip_data(force_reload=True)
        equips = guide_db["equipments"]
        self.assertEqual(equips["11010"]["community_tier"], "顶级")
        self.assertEqual(equips["11004"]["community_tier"], "旧赛季")
        self.assertNotEqual(equips["33002"]["community_tier"], "未上榜")
        self.assertNotEqual(equips["36001"]["community_tier"], "未上榜")

        ev_11004 = eq_adv.evaluate_skill_match(equips["11004"], chars_by_id[1002])
        self.assertFalse(ev_11004["active"])
        self.assertEqual(ev_11004["badge"], "旧赛季协助")


class TestBlizzardNotePriorityIteration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.chars, cls.rules, cls.rel_scores = na.load_static_db()[:3]

    def test_any_snow_note_beats_any_rainbow_superpower_in_both_modes(self):
        """验证 6 阶红/7 阶彩雪原在评分/实战双模式下稳压 7 阶彩 3★ 老超能力；5 阶金及以下（无技能）不享雪原优先、不压老彩超能力。"""
        # 目标角色 1002（稻叶，原生 SG）
        own_notes = {
            "old_a": _make_note("old_a", 1005, "角色A", 7, 11200, sp_kind="superpower", sp_star=3, harmony_ids=[1002]),
            "old_b": _make_note("old_b", 1012, "角色B", 7, 11100, sp_kind="superpower", sp_star=3, harmony_ids=[1002]),
            "snow_g2": _make_note("snow_g2", 1013, "角色C", 5, 7800, sp_kind="snow_exp", sp_star=2),
            "snow_r2": _make_note("snow_r2", 1014, "角色D", 6, 9200, sp_kind="snow_exp", sp_star=2),
            "snow_r3": _make_note("snow_r3", 1015, "角色E", 6, 9400, sp_kind="snow_exp", sp_star=3),
            # 同名目标角色(1002)红雪原：关系分 0，不得享有雪原优先压过非同名高契合组合
            "snow_self_r3": _make_note("snow_self_r3", 1002, "稻叶", 6, 9600, sp_kind="snow_exp", sp_star=3),
        }
        pool = {"min_kept_rank": 5, "own_notes": own_notes, "borrowed_notes": {}}

        for mode in ("score", "combat"):
            # 默认（未观测 / <230 档，踏雪 Lv.3）：保底 1 本非同名红雪原，释放第 2 槽位走黄金混搭
            adv_low = na.recommend_notes_for_character(
                1002, self.chars, self.rules, self.rel_scores, pool, plan_mode=mode
            )
            combos_low = adv_low["pure_own_combos"]
            self.assertGreaterEqual(len(combos_low), 3)
            self.assertGreaterEqual(combos_low[0]["snow_exp_count"], 1, f"mode={mode} 低强化 top1 至少保底 1 本红雪原")
            self.assertNotIn("snow_self_r3", {combos_low[0]["note1"]["note_id"], combos_low[0]["note2"]["note_id"]})
            if mode == "combat":
                self.assertGreater(combos_low[0]["snow_combat_bonus"], 0.0)
            else:
                self.assertEqual(combos_low[0]["snow_combat_bonus"], 0.0)

            # 高强化（>=410 档，解锁踏雪 Lv.5）：自动进阶保底 2 本非同名红雪原
            adv_hi = na.recommend_notes_for_character(
                1002, self.chars, self.rules, self.rel_scores, pool, plan_mode=mode, enhance_lv=410
            )
            combos_hi = adv_hi["pure_own_combos"]
            self.assertEqual(combos_hi[0]["snow_exp_count"], 2, f"mode={mode} 高强化 top1 应进阶为双红雪原")
            top_ids = {combos_hi[0]["note1"]["note_id"], combos_hi[0]["note2"]["note_id"]}
            self.assertEqual(top_ids, {"snow_r3", "snow_r2"}, f"mode={mode} 非同名红3★+红2★ 应排第一")

        # 仅保留 1 本 5 阶金/4 阶紫雪原（无技能）+ 2 本 7 阶彩 3★ 老超能力：金及以下绝不能反超老彩超能力
        pool_gold_only = {
            "min_kept_rank": 5,
            "own_notes": {
                "old_a": own_notes["old_a"],
                "old_b": own_notes["old_b"],
                "snow_g2": own_notes["snow_g2"],
                "snow_p1": _make_note("snow_p1", 1016, "角色F", 4, 7200, sp_kind="snow_exp", sp_star=1),
            },
            "borrowed_notes": {},
        }
        for mode in ("score", "combat"):
            adv = na.recommend_notes_for_character(
                1002, self.chars, self.rules, self.rel_scores, pool_gold_only, plan_mode=mode
            )
            top = adv["pure_own_combos"][0]
            self.assertEqual(top["snow_exp_count"], 0, f"mode={mode} 5阶金及以下雪原不享优先，老彩3★超能力应稳居首位")
            self.assertEqual({top["note1"]["note_id"], top["note2"]["note_id"]}, {"old_a", "old_b"})

    def test_pruning_guardrail_protects_low_rank_snow_notes(self):
        """同一角色堆 10 本高分 7 阶彩 3★ 老超能力 + 1 本 6 阶红 1★ 雪原，剪枝后红雪原绝不被误杀。"""
        own_notes = {}
        for i in range(10):
            nid = f"old_1005_{i}"
            own_notes[nid] = _make_note(nid, 1005, "搭档A", 7, 11500 - i * 10, sp_kind="superpower", sp_star=3)
        own_notes["snow_1005_r1"] = _make_note("snow_1005_r1", 1005, "搭档A", 6, 8200, sp_kind="snow_exp", sp_star=1)
        for i in range(5):
            nid = f"old_1012_{i}"
            own_notes[nid] = _make_note(nid, 1012, "搭档B", 7, 11400 - i * 10, sp_kind="superpower", sp_star=3)

        pool = {"min_kept_rank": 5, "own_notes": own_notes, "borrowed_notes": {}}
        for mode in ("score", "combat"):
            adv = na.recommend_notes_for_character(
                1002, self.chars, self.rules, self.rel_scores, pool, plan_mode=mode
            )
            top = adv["pure_own_combos"][0]
            self.assertEqual(top["snow_exp_count"], 1, f"mode={mode} 剪枝不能误杀同角色红雪原")
            self.assertIn("snow_1005_r1", {top["note1"]["note_id"], top["note2"]["note_id"]})

    def test_cross_pos_unlock_guardrail_beats_unplayable_snow_combo(self):
        """跨位练卡(SG练SF)：无 SF 适性的双雪原组合绝不能反超可解锁 SF 位置的组合；都能解锁时再雪原优先。"""
        own_notes = {
            # 双雪原但完全没有 SF 位置适性（无法解锁目标跨位 SF）
            "snow_no_sf_1": _make_note("snow_no_sf_1", 1005, "A", 6, 9800, sp_kind="snow_exp", sp_star=3),
            "snow_no_sf_2": _make_note("snow_no_sf_2", 1012, "B", 6, 9700, sp_kind="snow_exp", sp_star=3),
            # 老笔记但携带 SF 位置适性（可解锁 SF）
            "old_sf_1": _make_note("old_sf_1", 1013, "C", 7, 10500, sp_kind="superpower", sp_star=3, pos_apt="SF", pos_star=3),
        }
        pool = {"min_kept_rank": 5, "own_notes": own_notes, "borrowed_notes": {}}
        adv = na.recommend_notes_for_character(
            1002, self.chars, self.rules, self.rel_scores, pool, plan_mode="combat", target_pos="SF"
        )
        top = adv["pure_own_combos"][0]
        self.assertGreater(top["pos_apt_count"], 0, "跨位练卡必须先保证能解锁目标位置")
        self.assertEqual(top["snow_exp_count"], 1, "同为可解锁 SF 的组合中，1雪原+SF 应排首位")

    def test_zero_snow_pool_fallback_clean(self):
        """零雪原池时 snow_exp_count 全为 0，评分/实战均正常产出非空推荐。"""
        pool = {
            "min_kept_rank": 5,
            "own_notes": {
                "o1": _make_note("o1", 1005, "A", 7, 10800, sp_kind="superpower", sp_star=3),
                "o2": _make_note("o2", 1012, "B", 7, 10400, sp_kind="superpower", sp_star=2),
            },
            "borrowed_notes": {},
        }
        for mode in ("score", "combat"):
            adv = na.recommend_notes_for_character(
                1002, self.chars, self.rules, self.rel_scores, pool, plan_mode=mode
            )
            self.assertEqual(len(adv["pure_own_combos"]), 1)
            self.assertEqual(adv["pure_own_combos"][0]["snow_exp_count"], 0)
            self.assertEqual(adv["pure_own_combos"][0]["snow_combat_bonus"], 0.0)

    def test_s2_log_chapter_cfg_id_and_type104_snow_ingestion_and_borrow_priority(self):
        """回归测试：S2 日志含 chapter_cfg_id 前置字段的 note_data、entry_type=104 未知红雪原 ID，以及好友红雪原+自备红雪原绝对压过老彩超能力。"""
        import tempfile
        from unittest.mock import patch

        # 1. 存量池里旧名「词条#319」+ type=104 或未知红雪原 320 + type=104 必须被双轨识别为 snow_exp
        legacy_gold_snow = {
            "note_id": "1274883734960022",
            "actor_id": 1046,
            "actor_name": "希雅",
            "rank": 5,
            "score": 300,
            "precision_layer": "log_gt",
            "special_entries": [{"entry_id": 319, "name": "词条#319", "star": 1, "type": 104}],
            "harmony_targets": {},
            "harmony_entries": {},
            "stat_bonuses": {},
            "cap_bonuses": {},
        }
        unknown_red_snow = {
            "note_id": "999000111",
            "actor_id": 1030,
            "actor_name": "真崎",
            "rank": 6,
            "score": 420,
            "precision_layer": "log_gt",
            "special_entries": [{"entry_id": 320, "name": "词条#320", "star": 2, "type": 104}],
            "harmony_targets": {},
            "harmony_entries": {},
            "stat_bonuses": {},
            "cap_bonuses": {},
        }
        self.assertEqual(na.get_note_superpower_info(legacy_gold_snow)["kind"], "snow_exp")
        self.assertEqual(na.get_note_superpower_info(unknown_red_snow)["kind"], "snow_exp")
        self.assertEqual(na.get_note_superpower_info(unknown_red_snow)["star"], 2)

        # 2. 好友红雪原 + 自备红雪原 必须稳压任何 7 阶彩 3★ 老超能力（借用推荐第一顺位）
        borrow_pool = {
            "min_kept_rank": 5,
            "own_notes": {
                "old_own": _make_note("old_own", 1005, "角色A", 7, 11200, sp_kind="superpower", sp_star=3, harmony_ids=[1002]),
                "my_red_snow": unknown_red_snow,
            },
            "borrowed_notes": {
                "old_bor": _make_note("old_bor", 1012, "角色B", 7, 11500, sp_kind="superpower", sp_star=3, harmony_ids=[1002]),
                "fr_red_snow": {
                    "note_id": "999000222",
                    "actor_id": 1013,
                    "actor_name": "好友红雪原",
                    "rank": 6,
                    "score": 410,
                    "friend": "测试好友",
                    "precision_layer": "log_gt",
                    "special_entries": [{"entry_id": 320, "name": "词条#320", "star": 3, "type": 104}],
                    "harmony_targets": {},
                    "harmony_entries": {},
                    "stat_bonuses": {},
                    "cap_bonuses": {},
                },
            },
        }
        for mode in ("score", "combat"):
            # 默认（<230 档）：保底 1 雪原 + 允许另一槽混搭高契合 7 阶彩 3★
            adv_low = na.recommend_notes_for_character(
                1002, self.chars, self.rules, self.rel_scores, borrow_pool, plan_mode=mode
            )
            top_b_low = adv_low["borrow_combos"][0]
            self.assertGreaterEqual(top_b_low["snow_exp_count"], 1, f"mode={mode} 借用推荐应至少保底 1 雪原")
            # 高强化（>=410 档，解锁踏雪 Lv.5）：自备红雪原 + 好友红雪原保底 2 雪稳居首位
            adv_hi = na.recommend_notes_for_character(
                1002, self.chars, self.rules, self.rel_scores, borrow_pool, plan_mode=mode, enhance_lv=410
            )
            top_b = adv_hi["borrow_combos"][0]
            self.assertEqual(top_b["snow_exp_count"], 2, f"mode={mode} 高强化借用推荐应优先自备雪原+好友雪原")
            self.assertEqual({top_b["note1"]["note_id"], top_b["note2"]["note_id"]}, {"999000111", "999000222"})

        # 3. 真实 S2 日志含 chapter_cfg_id = 6, 前置字段的 note_data 必须成功被 sync_note_and_actor_pool 入池并归名『雪原的历练』
        sample_log = """[12-25 17:40:00]:[INFO][EDU_MODEL] init
        borrow_note_info = {
          eid = 12345,
          is_friend = true,
          name = "雪原好友",
          note_data = {
            chapter_cfg_id = 6,
            entry = {
              [1] = {
                ancestor_add_prob = false,
                entry_id = 320,
                entry_star_id = 2,
                entry_type = 104,
                entry_value = {}
              }
            },
            entry_num = 1,
            initactor_id = 1013,
            is_locked = false,
            mark_type = 0,
            note_id = 888000001,
            note_rank = 6,
            note_score = 455,
            season_id = 2
          }
        },
        edu_note_list = {
          [1] = {
            note_data = {
              chapter_cfg_id = 6,
              entry = {
                [1] = {
                  ancestor_add_prob = false,
                  entry_id = 319,
                  entry_star_id = 2,
                  entry_type = 104,
                  entry_value = {}
                }
              },
              entry_num = 1,
              initactor_id = 1030,
              is_locked = false,
              mark_type = 0,
              note_id = 888000002,
              note_rank = 6,
              note_score = 430,
              season_id = 2
            }
          }
        }
        """
        with tempfile.TemporaryDirectory() as td:
            lp = os.path.join(td, "12_25___17_40_00___log.txt")
            pf = os.path.join(td, "note_pool.json")
            vf = os.path.join(td, "note_visual_cache.json")
            of = os.path.join(td, "note_overrides.json")
            with open(lp, "w", encoding="utf-8") as f:
                f.write(sample_log)
            with (
                patch.object(na, "NOTE_POOL_CACHE_FILE", pf),
                patch.object(na, "NOTE_VISUAL_CACHE_FILE", vf),
                patch.object(na, "NOTE_OVERRIDES_FILE", of),
            ):
                synced = na.sync_note_and_actor_pool(
                    self.chars,
                    {},
                    force_rescan=True,
                    docs_dir=td,
                    log_dir=td,
                    max_new_logs=5,
                )
            self.assertIn("888000001", synced["borrowed_notes"], "含 chapter_cfg_id 的借用雪原笔记不能漏抓")
            self.assertIn("888000002", synced["own_notes"], "含 chapter_cfg_id 的自备雪原笔记不能漏抓")
            own_sp = synced["own_notes"]["888000002"]["special_entries"]
            bor_sp = synced["borrowed_notes"]["888000001"]["special_entries"]
            self.assertEqual(own_sp[0]["name"], na.SNOW_EXP_NAME)
            self.assertEqual(bor_sp[0]["name"], na.SNOW_EXP_NAME)
            self.assertEqual(na.get_note_superpower_info(synced["own_notes"]["888000002"])["kind"], "snow_exp")
            self.assertEqual(na.get_note_superpower_info(synced["borrowed_notes"]["888000001"])["kind"], "snow_exp")


class TestBlizzardDashboardApiIteration(unittest.TestCase):
    def test_planner_api_skill_ok_and_snow_exp_count_passthrough(self):
        """验证 /api/planner 正确透传 skill_ok=False（修字段错配 Bug）与 snow_exp_count。"""
        with tempfile.TemporaryDirectory() as tmp:
            pool_path = os.path.join(tmp, "equip_pool.json")
            # 1002(稻叶，得分手) 携带 33002(防守者限定) -> skill_ok 必须为 False 且 skill_reason 非空
            with open(pool_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "owned_cards": {
                            "33002": {"cfg_id": 33002, "level": 50, "break_level": 4, "awake_level": 3},
                            "11002": {"cfg_id": 11002, "level": 50, "break_level": 4, "awake_level": 1},
                        }
                    },
                    f,
                    ensure_ascii=False,
                )
            with (
                mock.patch.object(eq_adv, "EQUIP_POOL_FILE", pool_path),
                mock.patch.object(eq_adv, "_CACHED_DATA", None),
                mock.patch.object(eq_adv, "_CACHED_MTIMES", None),
            ):
                eng = ds.DashboardEngine()
                res = eng.get_planner(1002, plan_mode="score")
                self.assertIn("equipments", res)
                owned_items = res["equipments"]["owned_loadout"]
                card_33002 = next((x for x in owned_items if int(x["id"]) == 33002), None)
                self.assertIsNotNone(card_33002)
                self.assertFalse(card_33002["skill_ok"], "33002 对得分手金技不生效，skill_ok 必须为 False")
                self.assertTrue(bool(card_33002["skill_reason"]), "skill_reason 应透传 warn/badge")
                # 首位协助卡为 11010 薪火之灯
                self.assertEqual(int(owned_items[0]["id"]), 11010)
                self.assertTrue(owned_items[0]["skill_ok"])
                # 若存在推荐组合，检查 snow_exp_count 字段透传
                for bucket in ("borrow_combos", "pure_own_combos"):
                    for cb in res["notes"].get(bucket) or []:
                        self.assertIn("snow_exp_count", cb)

    def test_live_api_blizzard_fields_passthrough(self):
        """验证 /api/live 正确透传 ch6/ch7 雪原权威字段（max_rounds、气温、三建筑、雪灯祭、温泉、小灯）。"""
        from types import SimpleNamespace

        eng = ds.DashboardEngine()
        mon = ds.LiveMonitor(eng, auto_sync_enabled=False)

        for cid, exp_max_r, exp_label in ((6, 49, "雪原大师"), (7, 43, "雪原普通")):
            st = esm.make_initial_state()
            st["in_edu"] = True
            st["main_char_id"] = 1002
            st["exp_round"] = 23
            st["left_round"] = exp_max_r - 23
            st["round_type"] = 1
            st["ps"] = 85
            st["ps_max"] = 130
            st["gold"] = 210
            st["chapter_cfg_id"] = cid
            st["temperature"] = -25
            st["temperature_tier"] = "严寒"
            st["building_levels_by_mat"] = {21: 4, 22: 5, 23: 6}
            st["building_total_level"] = 15
            st["building_materials"] = {21: 30, 22: 20, 23: 45}
            st["witch_burst"] = True
            st["witch_burst_left_rounds"] = 3
            st["is_onsen_scene"] = True
            st["has_lamp"] = True
            st["lamp_trammel"] = 75
            st["lamp_awake_level"] = 3
            st["lamp_break_level"] = 4
            st["supactor_card_to_cfg"] = {9001: 11010}
            st["supactor_card_trammel"] = {9001: 75}

            mon.tailer = SimpleNamespace(
                state=st,
                log_path="/tmp/fake_blizzard_log.txt",
                recent_lines=[],
                last_train_cmds=[],
                has_edu_run=True,
                run_ended=False,
            )

            with (
                mock.patch.object(mon, "_ensure_attached", return_value=[]),
                mock.patch.object(mon, "_probe_log_activity_sig", return_value=("", 0, 0)),
                mock.patch.object(mon, "_detect_processes", return_value={"game_running": True, "hud_running": True, "driver_running": False}),
                mock.patch.object(ds, "_file_mtime", return_value=9999999999.0),
                mock.patch("time.time", return_value=9999999999.0),
            ):
                payload = mon.get_snapshot()

            self.assertTrue(payload["ok"])
            self.assertEqual(payload["status"], "running_edu")
            edu = payload["edu"]
            self.assertEqual(edu["chapter_cfg_id"], cid)
            self.assertTrue(edu["is_blizzard"])
            self.assertEqual(edu["scenario_label"], exp_label)
            self.assertEqual(edu["max_rounds"], exp_max_r)
            self.assertEqual(edu["temperature"], -25)
            self.assertEqual(edu["temperature_tier"], "严寒")
            self.assertEqual(edu["building_levels_by_mat"], {"21": 4, "22": 5, "23": 6})
            self.assertEqual(edu["building_total_level"], 15)
            self.assertEqual(edu["building_materials"], {"21": 30, "22": 20, "23": 45})
            self.assertTrue(edu["witch_burst"])
            self.assertEqual(edu["witch_burst_left_rounds"], 3)
            self.assertTrue(edu["is_onsen_scene"])
            self.assertTrue(edu["has_lamp"])
            self.assertEqual(edu["lamp_trammel"], 75)
            self.assertEqual(edu["lamp_awake_level"], 3)
            self.assertEqual(edu["lamp_break_level"], 4)


if __name__ == "__main__":
    unittest.main()
