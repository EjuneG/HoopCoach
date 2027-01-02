#!/usr/bin/env python3
"""
技能推荐 v2 回归与边界单测（tests/test_skill_advisor_v2.py）：
1. 技能库 3 类规则误标回归 + 双维触发域结构化字段验真；
2. 全游 49 位角色双维进攻画像（get_char_offense_profile）零异常与语义抽检；
3. 佐久间 / 龙宫寺 / 闪堂 / 真崎 / 希雅 / 羽田 / 百目鬼 在 score(评分优先) 与 combat(实战优先) 双模式下的 12+ 组严格对照。
"""

import json
import os
import sys
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(BASE_DIR, "src")
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (TESTS_DIR, SRC_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from helpers import isolated_dashboard_server  # noqa: E402
import skill_advisor as sa  # noqa: E402


class TestSkillCatalogV2Rules(unittest.TestCase):
    """第 1 刀：3 类误标修复与双维结构化字段验证。"""

    def test_three_mislabeling_fixes(self):
        # 1) 纯防守选卡技不得误标得分手，必须归防守者
        for sid in (210297, 210298, 210299, 210300, 210301, 210338, 210339, 210340):
            entry = sa.get_skill_entry(sid)
            self.assertIsNotNone(entry, f"missing {sid}")
            roles = entry.get("preferred_roles") or []
            self.assertIn("防守者", roles, f"{sid} should include 防守者")
            self.assertNotIn("得分手", roles, f"{sid} must not include 得分手")
            self.assertNotIn("stance_zone", entry, f"防守回合技 {sid} 不应打进攻 stance_zone")

        # 2) 削弱对位投篮的妨碍/妨害/干扰技必须标 defense_counter 且归防守者（非得分手）
        for sid in (201801, 201901, 202001, 202101, 202201, 205601, 205701, 205801, 206001, 210255, 210256, 210259, 210264):
            entry = sa.get_skill_entry(sid)
            self.assertIsNotNone(entry, f"missing {sid}")
            self.assertEqual(entry.get("skill_trigger_domain"), "defense_counter", f"{sid} domain mismatch")
            roles = entry.get("preferred_roles") or []
            self.assertEqual(roles, ["防守者"], f"{sid} roles mismatch: {roles}")

        # 3) 渐入佳境 / 渐入佳境+ 应从动作威力公式提取 ['投射', '弹跳']，绝不抓敌方防守词
        for sid in (210389, 210433):
            entry = sa.get_skill_entry(sid)
            self.assertIsNotNone(entry, f"missing {sid}")
            attrs = entry.get("preferred_attrs") or []
            self.assertEqual(set(attrs), {"投射", "弹跳"}, f"{sid} attrs mismatch: {attrs}")
            self.assertNotIn("防守", attrs)

    def test_stance_zone_vs_shot_action_domains(self):
        # 站位距离选卡技：绝不打 shot_actions
        expected_zones = {
            210295: "near",
            210334: "near",
            210293: "mid",
            210332: "mid",
            210426: "mid",
            210427: "mid",
            210296: "far",
            210335: "far",
        }
        for sid, zone in expected_zones.items():
            entry = sa.get_skill_entry(sid)
            self.assertIsNotNone(entry)
            self.assertEqual(entry.get("skill_trigger_domain"), "stance_zone", f"{sid}")
            self.assertEqual(entry.get("stance_zone"), zone, f"{sid}")
            self.assertFalse(entry.get("shot_actions"), f"站位技 {sid} 不应含 shot_actions")

        # 动作卡兼距离触发（无惧重围/从容一箭）同时具备 shot_actions 与 stance_zone
        e386 = sa.get_skill_entry(210386)
        self.assertEqual(e386.get("skill_trigger_domain"), "shot_action")
        self.assertEqual(e386.get("shot_actions"), ["layup"])
        self.assertEqual(e386.get("stance_zone"), "mid")

        e401 = sa.get_skill_entry(210401)
        self.assertEqual(e401.get("shot_actions"), ["layup"])
        self.assertEqual(e401.get("stance_zone"), "near")

        e388 = sa.get_skill_entry(210388)
        self.assertEqual(e388.get("shot_actions"), ["three"])
        self.assertEqual(e388.get("stance_zone"), "far")

    def test_root_catalog_six_systemic_fixes(self):
        # 1) 助攻/传球给「得分人」的辅助技必须纯归组织者，不得因「得分」子串串台得分手
        for sid in (210321, 210360, 210319, 210358, 210318, 210357, 2023001):
            entry = sa.get_skill_entry(sid)
            self.assertIsNotNone(entry, f"missing {sid}")
            self.assertEqual(entry.get("preferred_roles"), ["组织者"], f"{sid} roles={entry.get('preferred_roles')}")

        # 2) 公测 5 张蓝动作卡(210396~210400)必须标 rarity="蓝" + is_action_card=True；掌落无声(210390)标 defense_action
        for sid in (210396, 210397, 210398, 210399, 210400):
            entry = sa.get_skill_entry(sid)
            self.assertEqual(entry.get("rarity"), "蓝", f"{sid} should be 蓝")
            self.assertTrue(entry.get("is_action_card"), f"{sid} should be is_action_card")
        self.assertEqual(sa.get_skill_entry(210400).get("skill_trigger_domain"), "defense_action")
        self.assertEqual(sa.get_skill_entry(210390).get("skill_trigger_domain"), "defense_action")
        self.assertTrue(sa.get_skill_entry(210389).get("is_action_card"))

        # 3) 攻防双端通用的回合开始/上下半场选卡威力技归为空(通用)，不再硬挂得分手
        for sid in (210308, 210309, 210310, 210314, 210347, 210348, 210349, 210353, 210409, 210410, 210419, 210420):
            self.assertFalse(sa.get_skill_entry(sid).get("preferred_roles"), f"{sid} should be 通用")

        # 4) 进攻专注/进攻抗干扰(210379/210381)补回得分手；防守篮板擅长/磁铁(210304/210343)纯归篮板手
        for sid in (210379, 210381):
            self.assertEqual(sa.get_skill_entry(sid).get("preferred_roles"), ["得分手"], f"{sid}")
        for sid in (210304, 210343):
            self.assertEqual(sa.get_skill_entry(sid).get("preferred_roles"), ["篮板手"], f"{sid}")

        # 5) 动作卡主副属性权重按系数降序排列：无惧重围(弹跳*80%+投射*40%)、渐入佳境(投射*80%+弹跳*40%)
        e386 = sa.get_skill_entry(210386)
        self.assertEqual(e386.get("preferred_attrs"), ["弹跳", "投射"])
        self.assertEqual(e386.get("action_attr_weights"), {"弹跳": 80, "投射": 40})
        e389 = sa.get_skill_entry(210389)
        self.assertEqual(e389.get("preferred_attrs"), ["投射", "弹跳"])
        self.assertEqual(e389.get("action_attr_weights"), {"投射": 80, "弹跳": 40})

        # 6) 老池多职责串台修复：接球快投/挡拆三分/快攻扣篮纯得分手，抢断/盖帽快攻狂热纯组织者
        for sid in (210127, 210146, 210155, 210156, 210179, 210180):
            self.assertEqual(sa.get_skill_entry(sid).get("preferred_roles"), ["得分手"], f"{sid}")
        for sid in (210175, 210176):
            self.assertEqual(sa.get_skill_entry(sid).get("preferred_roles"), ["组织者"], f"{sid}")

    def test_invariant_enemy_style_counter_never_tagged_preferred_style(self):
        # 全库结构性不变量守卫：凡是「对方/对位使用某色卡」或「降低对位某色卡威力」的敌方反制技，严禁误标 preferred_style
        catalog = sa.reload_skill_catalog().get("skills") or {}
        enemy_style_markers = (
            "对方使用速卡",
            "对方使用力卡",
            "对方使用技卡",
            "对位球员使用速卡",
            "对位球员使用力卡",
            "对位球员使用技卡",
            "降低对位球员速卡",
            "降低对位球员力卡",
            "降低对位球员技卡",
        )
        checked = 0
        for sid_str, entry in catalog.items():
            desc = str(entry.get("desc") or "")
            if any(m in desc for m in enemy_style_markers):
                checked += 1
                self.assertFalse(
                    entry.get("preferred_style"),
                    f"敌方反制技 {sid_str}({entry.get('name')}) 不得误标 preferred_style={entry.get('preferred_style')}",
                )
        self.assertGreaterEqual(checked, 18)

        # 同时确认「自身使用」克制增强/加深仍正确保留 preferred_style
        self.assertEqual(sa.get_skill_entry(202501).get("preferred_style"), "速度")
        self.assertEqual(sa.get_skill_entry(210004).get("preferred_style"), "力量")
        self.assertEqual(sa.get_skill_entry(210005).get("preferred_style"), "技巧")


class TestCharOffenseProfiles(unittest.TestCase):
    """第 2 刀：全游 49 角色画像零异常与重点角色语义校验。"""

    def test_all_49_characters_profiles_valid(self):
        with open(sa.CHARS_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        chars = list(raw.values()) if isinstance(raw, dict) else raw
        self.assertGreaterEqual(len(chars), 49)

        for ch in chars:
            cid = int(ch["id"])
            prof = sa.get_char_offense_profile(cid)
            self.assertEqual(prof["char_id"], cid)
            self.assertTrue(prof["known_char"])
            self.assertTrue(prof["archetype_label"])
            self.assertTrue(prof["stance_label"])
            for k in ("near", "mid", "far"):
                self.assertIn(k, prof["stance_weights"])
                self.assertGreaterEqual(prof["stance_weights"][k], 0.0)
                self.assertLessEqual(prof["stance_weights"][k], 1.0)
            for k in ("dunk", "layup", "mid_shot", "three", "drive"):
                self.assertIn(k, prof["shot_weights"])
                self.assertGreaterEqual(prof["shot_weights"][k], 0.0)
                self.assertLessEqual(prof["shot_weights"][k], 1.0)

        # 未知角色返回中性兜底不报错
        unk = sa.get_char_offense_profile(999999)
        self.assertFalse(unk["known_char"])
        self.assertTrue(unk["is_neutral"])

        # 关键纠偏抽检：清水(PG)不得被误判扣篮核心；森田(PG)应为外线突破而非外线三分
        p_shimizu = sa.get_char_offense_profile(1023)
        self.assertLess(p_shimizu["shot_weights"]["dunk"], 0.30)
        p_morita = sa.get_char_offense_profile(1026)
        self.assertGreaterEqual(p_morita["shot_weights"]["drive"], 0.85)
        self.assertLess(p_morita["shot_weights"]["three"], 0.70)


class TestSkillAdvisorV2DualMode(unittest.TestCase):
    """第 2 刀：双维画像 + score / combat 双模式打分严格对照断言。"""

    def _eval_map(self, char_id: int, skill_ids: list[int], skill_mode: str = "score", learned=()):
        res = sa.evaluate_skill_choices(
            char_id,
            [{"skill_id": sid} for sid in skill_ids],
            learned_skills=learned,
            skill_mode=skill_mode,
        )
        return {r["skill_id"]: r for r in res}

    def test_sakuma_same_rarity_three_tier_order(self):
        # 佐久间(1020) 同品质白卡分级：核心高优(扣篮/中投好手) > 次级可用(上篮/中投擅长/近框) > 射程错配(三分/远投)
        for mode in ("score", "combat"):
            m = self._eval_map(1020, [201701, 210293, 201301, 201501, 210295, 201401, 210296], skill_mode=mode)
            self.assertEqual(m[201701]["offense_fit"], "core")
            self.assertEqual(m[210293]["offense_fit"], "core")
            self.assertEqual(m[201301]["offense_fit"], "secondary")
            self.assertEqual(m[201501]["offense_fit"], "secondary")
            self.assertEqual(m[210295]["offense_fit"], "secondary")
            self.assertEqual(m[201401]["offense_fit"], "mismatch")
            self.assertEqual(m[210296]["offense_fit"], "mismatch")

            # 核心 > 次级 > 错配
            self.assertGreater(m[201701]["score"], m[201301]["score"])
            self.assertGreater(m[210293]["score"], m[201301]["score"])
            self.assertGreater(m[201301]["score"], m[201401]["score"])
            self.assertGreater(m[201501]["score"], m[201401]["score"])
            self.assertGreater(m[210295]["score"], m[210296]["score"])

    def test_sakuma_score_vs_combat_cross_rarity(self):
        # 佐久间：核心白技(扣篮擅长/中投好手/力量优势) vs 错配金卡(三分精通 205201 / 远程部署 210335) vs 契合金卡(扣篮精通 205501 / 中投大师 210332)
        cards = [205501, 210332, 205201, 210335, 201701, 210293, 210287, 201401]

        # 1) score(评分优先)：金卡整体仍压过白卡以保总评，错配金附带「冲分」提示
        ms = self._eval_map(1020, cards, skill_mode="score")
        self.assertGreater(ms[205501]["score"], ms[205201]["score"])
        self.assertGreater(ms[210332]["score"], ms[210335]["score"])
        self.assertGreater(ms[205201]["score"], ms[201701]["score"])
        self.assertGreater(ms[210335]["score"], ms[210293]["score"])
        self.assertIn("冲分", ms[205201]["reason"])
        self.assertIn("冲分", ms[210335]["reason"])

        # 2) combat(实战优先)：契合金 > 契合核心白(扣篮/中投好手/力量优势) > 错配金 > 错配白
        mc = self._eval_map(1020, cards, skill_mode="combat")
        self.assertGreater(mc[205501]["score"], mc[201701]["score"])
        self.assertGreater(mc[210332]["score"], mc[210293]["score"])
        self.assertGreater(mc[201701]["score"], mc[205201]["score"])
        self.assertGreater(mc[210293]["score"], mc[210335]["score"])
        self.assertGreater(mc[210287]["score"], mc[205201]["score"])
        self.assertGreater(mc[205201]["score"], mc[201401]["score"])
        self.assertEqual(mc[205201]["style_key"], "mismatch")
        self.assertIn("空转慎选", mc[205201]["reason"])

    def test_sakuma_combat_full_gradient_with_warn_and_dup(self):
        # 完整梯度：彩/金契合 > 契合白 > 错配金 > 错配白 > 职责空转(210171限组织) > 已学重复
        m = self._eval_map(
            1020,
            [210432, 201701, 205201, 201401, 210171, 210293],
            skill_mode="combat",
            learned={210293},
        )
        ordered = [m[sid]["rank"] for sid in (210432, 201701, 205201, 201401, 210171, 210293)]
        self.assertEqual(ordered, [1, 2, 3, 4, 5, 6])

    def test_ryuguji_pf_three_beats_dunk_despite_pf_bonus(self):
        # 龙宫寺(1002 外线投射 PF)：201401 三分擅长 & 201501 中投擅长 必须高于 201701 扣篮擅长（尽管扣篮带 PF 额外位置加成）
        for mode in ("score", "combat"):
            m = self._eval_map(1002, [201701, 201401, 201501, 210293], skill_mode=mode)
            self.assertGreater(m[201401]["score"], m[201701]["score"], f"mode={mode}")
            self.assertGreater(m[201501]["score"], m[201701]["score"], f"mode={mode}")
            self.assertGreater(m[210293]["score"], m[201701]["score"], f"mode={mode}")
            # 龙宫寺近/中/远均衡站位，近框与远投均不应误判错配
            mz = self._eval_map(1002, [210295, 210293, 210296], skill_mode=mode)
            self.assertEqual(mz[210293]["offense_fit"], "core")
            self.assertEqual(mz[210296]["offense_fit"], "secondary")
            self.assertEqual(mz[210295]["offense_fit"], "secondary")

    def test_shando_mid_stance_and_layup_core(self):
        # 闪堂(1007 中距起手冲筐上篮 SG)：中投好手(中距起手) & 上篮擅长 核心；远投/三分错配；combat 下核心白压过三分精通金卡
        m_score = self._eval_map(1007, [210293, 201301, 210295, 210296, 201401], skill_mode="score")
        self.assertEqual(m_score[210293]["offense_fit"], "core")
        self.assertEqual(m_score[201301]["offense_fit"], "core")
        self.assertEqual(m_score[210295]["offense_fit"], "secondary")
        self.assertEqual(m_score[210296]["offense_fit"], "mismatch")
        self.assertEqual(m_score[201401]["offense_fit"], "mismatch")
        self.assertGreater(m_score[210293]["score"], m_score[210295]["score"])
        self.assertGreater(m_score[210295]["score"], m_score[210296]["score"])

        m_combat = self._eval_map(1007, [201301, 210293, 205201], skill_mode="combat")
        self.assertGreater(m_combat[201301]["score"], m_combat[205201]["score"])
        self.assertGreater(m_combat[210293]["score"], m_combat[205201]["score"])

    def test_masaki_far_stance_beats_near_stance(self):
        # 真崎(1030 外线起手突破 PG)：远投擅长(210296) & 中投好手(210293) 为核心，近框擅长(210295) 与 扣篮擅长(201701) 错配
        for mode in ("score", "combat"):
            m = self._eval_map(1030, [210296, 210293, 210295, 201701], skill_mode=mode)
            self.assertEqual(m[210296]["offense_fit"], "core")
            self.assertEqual(m[210293]["offense_fit"], "core")
            self.assertEqual(m[210295]["offense_fit"], "mismatch")
            self.assertEqual(m[201701]["offense_fit"], "mismatch")
            self.assertGreater(m[210296]["score"], m[210295]["score"])
            self.assertGreater(m[210293]["score"], m[201701]["score"])

    def test_masaki_foresee_beats_blue_block_and_defender_kept(self):
        # 2026-12-01 实机复现与 74 场回放校准：
        # 1) 技能库：蓝防卡 210030 标 defense_action；自身看破技 210376/210377 放开全职责通用
        e_blk = sa.get_skill_entry(210030)
        self.assertEqual(e_blk.get("skill_trigger_domain"), "defense_action")
        for sid in (210376, 210377, 210269, 210271):
            self.assertFalse(sa.get_skill_entry(sid).get("preferred_roles"))

        # 2) 看破机制联动自动识别：真崎(1030)/阵野(1031)/林原(1039) 为 True，龙宫寺(1002 仅队友光环) 为 False
        for cid in (1030, 1031, 1039):
            self.assertTrue(sa._get_char_profile(cid)["foresee_synergy"], f"cid={cid}")
        self.assertFalse(sa._get_char_profile(1002)["foresee_synergy"])

        # 3) 真崎(1030) 面对 [灵活盖帽 210030, 看破擅长 210376, 前期加持 210413]：双模式均 看破擅长 > 前期加持 > 灵活盖帽
        for mode in ("score", "combat"):
            m = self._eval_map(1030, [210030, 210376, 210413], skill_mode=mode)
            self.assertEqual(m[210376]["rank"], 1, f"mode={mode}")
            self.assertEqual(m[210413]["rank"], 2, f"mode={mode}")
            self.assertEqual(m[210030]["rank"], 3, f"mode={mode}")
            self.assertIn("看破机制", m[210376]["reason"])
            if mode == "combat":
                self.assertEqual(m[210030]["offense_fit"], "mismatch")
                self.assertEqual(m[210030]["style_key"], "mismatch")
                self.assertIn("矮个盖帽慎选", m[210030]["reason"])

        # 4) 契合真崎主攻的进攻蓝卡(203401 灵活突破)仍稳压看破擅长；金卡看破提升(210377)压前期赋能(210423)
        for mode in ("score", "combat"):
            m_atk = self._eval_map(1030, [203401, 210376], skill_mode=mode)
            self.assertGreater(m_atk[203401]["score"], m_atk[210376]["score"], f"mode={mode}")
            m_gold = self._eval_map(1030, [210377, 210423], skill_mode=mode)
            self.assertGreater(m_gold[210377]["score"], m_gold[210423]["score"], f"mode={mode}")

        # 5) 不误伤纯防守者高个内线(1006 洺瑶 184cm 防守者)：灵活盖帽不判错配且高于前期加持
        for mode in ("score", "combat"):
            m_def = self._eval_map(1006, [210030, 210413], skill_mode=mode)
            self.assertEqual(m_def[210030]["offense_fit"], "neutral", f"mode={mode}")
            self.assertGreater(m_def[210030]["score"], m_def[210413]["score"], f"mode={mode}")

    def test_xiya_near_stance_core_beats_far(self):
        # 希雅(1046 篮下禁区双塔 C)：近框擅长(210295) 核心 > 中投好手(210293) 次级 > 远投擅长(210296) 错配
        for mode in ("score", "combat"):
            m = self._eval_map(1046, [210295, 210293, 210296, 201701, 201401], skill_mode=mode)
            self.assertEqual(m[210295]["offense_fit"], "core")
            self.assertEqual(m[210293]["offense_fit"], "secondary")
            self.assertEqual(m[210296]["offense_fit"], "mismatch")
            self.assertGreater(m[210295]["score"], m[210293]["score"])
            self.assertGreater(m[210293]["score"], m[210296]["score"])
            self.assertGreater(m[201701]["score"], m[201401]["score"])

    def test_haneda_and_domeki_archetypes(self):
        # 羽田(1011 外线三分 SG)：三分/远投核心，扣篮/近框错配
        mh = self._eval_map(1011, [201401, 210296, 201701, 210295], skill_mode="combat")
        self.assertEqual(mh[201401]["offense_fit"], "core")
        self.assertEqual(mh[210296]["offense_fit"], "core")
        self.assertEqual(mh[201701]["offense_fit"], "mismatch")
        self.assertEqual(mh[210295]["offense_fit"], "mismatch")

        # 百目鬼(1013 中投核心 SF)：中投擅长/中投好手核心，近框擅长错配
        md = self._eval_map(1013, [201501, 210293, 210295], skill_mode="score")
        self.assertEqual(md[201501]["offense_fit"], "core")
        self.assertEqual(md[210293]["offense_fit"], "core")
        self.assertEqual(md[210295]["offense_fit"], "mismatch")

    def test_defense_skills_no_longer_boost_pure_scorers(self):
        # 对纯得分手佐久间(1020)，纯防守选卡技(210299 内线防守)与对位妨碍技(201901 三分妨碍)归为跨职责泛用，低于自身核心进攻白技
        m = self._eval_map(1020, [210299, 201901, 210293], skill_mode="score")
        self.assertGreater(m[210293]["score"], m[210299]["score"])
        self.assertGreater(m[210293]["score"], m[201901]["score"])
        self.assertIn("跨职责", m[210299]["reason"])
        self.assertIn("跨职责", m[201901]["reason"])

    def test_non_scorer_role_priority_and_cross_rarity_gold_kept(self):
        # 2026-12-01 76 场回放校准：非得分手（纯组织/篮板）正向进攻加分折减，
        # 既保证跨品质金卡（如无惧重围）仍压白卡，又保证同品质下本职金/白卡稳压跨职责得分技，同时保留错配惩罚。
        for mode in ("score", "combat"):
            # 1) 皆川(1017 纯组织 SF)：跨品质 金·无惧重围(210386) > 白·排兵布阵(210319) > 白·看破擅长(210376)
            m_cross = self._eval_map(1017, [210386, 210319, 210376], skill_mode=mode)
            self.assertGreater(m_cross[210386]["score"], m_cross[210319]["score"], f"mode={mode}")
            self.assertGreater(m_cross[210319]["score"], m_cross[210376]["score"], f"mode={mode}")

            # 2) 皆川(1017 纯组织 SF)：同品质金卡 组织金(运筹帷幄 210358 / 节奏掌控 210360) > 得分金(无惧重围 210386 / 千锤百炼 210427)
            m_gold = self._eval_map(1017, [210358, 210360, 210386, 210427], skill_mode=mode)
            self.assertGreater(m_gold[210358]["score"], m_gold[210386]["score"], f"mode={mode}")
            self.assertGreater(m_gold[210358]["score"], m_gold[210427]["score"], f"mode={mode}")
            self.assertGreater(m_gold[210360]["score"], m_gold[210386]["score"], f"mode={mode}")

            # 3) 皆川(1017 纯组织 SF)：同品质白卡 组织白(场上指挥 210318 / 排兵布阵 210319) > 得分白(上篮擅长 201301 / 中投好手 210293)
            m_white = self._eval_map(1017, [210318, 210319, 201301, 210293], skill_mode=mode)
            self.assertGreater(m_white[210318]["score"], m_white[201301]["score"], f"mode={mode}")
            self.assertGreater(m_white[210319]["score"], m_white[201301]["score"], f"mode={mode}")
            self.assertGreater(m_white[210318]["score"], m_white[210293]["score"], f"mode={mode}")

            # 4) 千圣(1021 纯篮板 C)：同品质本职压得分技，且空转错配惩罚完整保留
            m_reb = self._eval_map(1021, [210421, 210386, 210411, 201301, 210295, 210296, 201401], skill_mode=mode)
            self.assertGreater(m_reb[210421]["score"], m_reb[210386]["score"], f"mode={mode}")
            self.assertGreater(m_reb[210411]["score"], m_reb[201301]["score"], f"mode={mode}")
            self.assertGreater(m_reb[210411]["score"], m_reb[210295]["score"], f"mode={mode}")
            self.assertEqual(m_reb[210296]["offense_fit"], "mismatch")
            self.assertEqual(m_reb[201401]["offense_fit"], "mismatch")
            self.assertGreater(m_reb[210295]["score"], m_reb[210296]["score"], f"mode={mode}")

        # 5) 实战模式下，千圣本职白技(篮板擅长 210411) 仍稳压完全空转的错配金卡(三分精通 205201)
        m_chisato_combat = self._eval_map(1021, [210411, 205201], skill_mode="combat")
        self.assertGreater(m_chisato_combat[210411]["score"], m_chisato_combat[205201]["score"])

    def test_sakuma_assist_and_secondary_action_card_calibration(self):
        # 实机截图 1：佐久间(1020) 面对 [节奏掌控 210360, 前期赋能 210423, 快速中投 210399]
        # 双模式下 前期赋能(通用金) 均稳压 节奏掌控(组织金) 与 快速中投(蓝动作卡)
        for mode in ("score", "combat"):
            m1 = self._eval_map(1020, [210360, 210423, 210399], skill_mode=mode)
            self.assertEqual(m1[210423]["rank"], 1, f"mode={mode}")
            self.assertIn("跨职责", m1[210360]["reason"])
            self.assertEqual(m1[210399]["rarity"], "蓝")

        # 实机截图 2：佐久间(1020 力量扣篮 弹跳+体能) 面对 [看破提升 210377, 渐入佳境 210389, 后段稳固 210418]
        # 2026-12-13 校准：三张同为 +50 评价分的金技，双模式下 看破提升(T0通用金) 与 后段稳固(通用金) 均应压过
        # 副系吃80%投射行为卡 渐入佳境，且 score 模式下 渐入佳境 仍稳压任意白技(保 +50 总评)
        for mode in ("combat", "score"):
            m2 = self._eval_map(1020, [210377, 210389, 210418], skill_mode=mode)
            self.assertEqual(m2[210377]["rank"], 1, f"mode={mode}")
            self.assertGreater(m2[210377]["score"], m2[210389]["score"], f"mode={mode}")
            self.assertGreater(m2[210418]["score"], m2[210389]["score"], f"mode={mode}")
            self.assertIn("副系行为卡", m2[210389]["reason"], f"mode={mode}")

    def test_baishin_red_oracle_beats_late_defense_and_fast_lock(self):
        # 2026-12-24 实机反馈复现：3★ 神谕之牌红技 210459 掌落无声+ 录入后，
        # 白神(1045 防守者/组织者 PG) 面对 [掌落无声+ 210459, 后期防线 210337, 快速锁防 210464]
        # 不再触发「含未收录卡免贴错位」，UI 排序严格左红中金右白，双模式均以 掌落无声+ 为首选。
        e459 = sa.get_base_skill_entry(210459)
        self.assertIsNotNone(e459)
        self.assertEqual(e459.get("name"), "掌落无声+")
        self.assertEqual(e459.get("rarity"), "彩")
        self.assertEqual(e459.get("quality"), 4)
        self.assertTrue(e459.get("is_action_card"))
        self.assertEqual(e459.get("preferred_roles"), ["防守者"])
        self.assertEqual(e459.get("action_attr_weights"), {"防守": 90, "弹跳": 50})
        self.assertEqual(e459.get("skill_trigger_domain"), "defense_action")

        raw_cards = [{"skill_id": 210464}, {"skill_id": 210337}, {"skill_id": 210459}]
        for mode in ("score", "combat"):
            res = sa.evaluate_skill_choices(1045, raw_cards, skill_mode=mode)
            self.assertEqual([r["skill_id"] for r in res], [210459, 210337, 210464], f"mode={mode}")
            self.assertFalse(any(r["slot_uncertain"] for r in res), f"mode={mode}")
            by_id = {r["skill_id"]: r for r in res}
            self.assertEqual(by_id[210459]["rank"], 1, f"mode={mode}")
            self.assertEqual(by_id[210459]["style_key"], "best", f"mode={mode}")
            self.assertEqual(by_id[210337]["rank"], 2, f"mode={mode}")
            self.assertEqual(by_id[210464]["rank"], 3, f"mode={mode}")
            self.assertGreater(by_id[210459]["score"], by_id[210337]["score"], f"mode={mode}")

        m2_score_vs_white = self._eval_map(1020, [210389, 210376], skill_mode="score")
        self.assertEqual(m2_score_vs_white[210389]["rank"], 1)
        self.assertGreater(m2_score_vs_white[210389]["score"], m2_score_vs_white[210376]["score"])

        # 实机截图 3（2026-12-13）：佐久间(1020) 面对 [节奏掌控 210360, 看破提升 210377, 渐入佳境 210389]
        # 双模式下均为 看破提升 > 渐入佳境 > 节奏掌控
        for mode in ("combat", "score"):
            m3 = self._eval_map(1020, [210360, 210377, 210389], skill_mode=mode)
            self.assertEqual(m3[210377]["rank"], 1, f"mode={mode}")
            self.assertEqual(m3[210389]["rank"], 2, f"mode={mode}")
            self.assertEqual(m3[210360]["rank"], 3, f"mode={mode}")

        # 不误伤：1) 佐久间拿主吃弹跳*80%的无惧重围(210386)仍高于看破提升；2) 中投核心百目鬼(1013)拿渐入佳境仍稳居第一
        m_layup = self._eval_map(1020, [210386, 210377], skill_mode="combat")
        self.assertGreater(m_layup[210386]["score"], m_layup[210377]["score"])
        m_domeki = self._eval_map(1013, [210389, 210377], skill_mode="combat")
        self.assertGreater(m_domeki[210389]["score"], m_domeki[210377]["score"])

        # 公测真蓝卡 210400 快速盖帽 对 166cm 非防守者真崎(1030) 在 combat 下正确触发「矮个盖帽慎选」
        m_masaki_blk = self._eval_map(1030, [210400, 210376, 210413], skill_mode="combat")
        self.assertEqual(m_masaki_blk[210376]["rank"], 1)
        self.assertEqual(m_masaki_blk[210400]["rank"], 3)
        self.assertEqual(m_masaki_blk[210400]["offense_fit"], "mismatch")
        self.assertIn("矮个盖帽慎选", m_masaki_blk[210400]["reason"])

    def test_jiying_suofang_catalog_and_baishin_zone_mismatch(self):
        # 2027-01-01 实机详情截图 + 上游 skills.json：13004 黑星瑜伽垫上位金技 210465 疾影锁防入库
        # 1) 词条与上下位覆盖链：210464 快速锁防 <-> 210465 疾影锁防
        e464 = sa.get_base_skill_entry(210464)
        e465 = sa.get_base_skill_entry(210465)
        self.assertIsNotNone(e464)
        self.assertIsNotNone(e465)
        self.assertEqual(e465.get("name"), "疾影锁防")
        self.assertEqual(e465.get("rarity"), "金")
        self.assertEqual(e465.get("quality"), 2)
        self.assertEqual(e465.get("skill_group"), 210464)
        self.assertEqual(e465.get("replaces_skill_ids"), [210464])
        self.assertEqual(e465.get("net_score_delta_on_upgrade"), 25)
        self.assertEqual(e464.get("replaced_by_skill_ids"), [210465])
        self.assertEqual(e465.get("preferred_roles"), ["防守者"])
        self.assertEqual(e465.get("preferred_style"), "速度")

        # 2) 外线纯 PG 白神(1045) 面对 [后段稳固 210418, 疾影锁防 210465, 看破擅长(白) 210376]：
        #    双模式下疾影锁防均不得靠「契合速度流」反超稳定通用金 后段稳固；
        #    combat 标 mismatch「外线内防空转」；score 模式跨品质仍压白技保 +50 总评。
        m_combat = self._eval_map(1045, [210418, 210465, 210376], skill_mode="combat")
        self.assertEqual(m_combat[210465]["offense_fit"], "mismatch")
        self.assertIn("外线内防空转", m_combat[210465]["reason"])
        self.assertNotIn("契合速度流", m_combat[210465]["reason"])
        self.assertGreater(m_combat[210418]["score"], m_combat[210465]["score"])

        m_score = self._eval_map(1045, [210418, 210465, 210376], skill_mode="score")
        self.assertIn("内防偏窄", m_score[210465]["reason"])
        self.assertGreater(m_score[210418]["score"], m_score[210465]["score"])
        self.assertGreater(m_score[210465]["score"], m_score[210376]["score"])

        # 3) 已学 210464 快速锁防时，210465 疾影锁防正确识别覆盖下位（净评 +25）
        res_upg = sa.evaluate_skill_choices(
            1045,
            [{"skill_id": 210465}, {"skill_id": 210418}, {"skill_id": 210376}],
            learned_skills={210464},
            skill_mode="combat",
        )
        by_id = {r["skill_id"]: r for r in res_upg}
        self.assertTrue(by_id[210465]["upgrades_learned"])
        self.assertIn("覆盖下位(净评+25)", by_id[210465]["reason"])

    def test_shando_style_card_and_dual_restricted_stance_invariants(self):
        # 2026-12-01 实机截图复现 & 79 场回放校准：
        # 1) 闪堂(1007 速度型) 面对 [速度强势 210325, 千锤百炼 210427, 转体上篮 210396]：双模式均为 速度强势 稳居第 1
        for mode in ("score", "combat"):
            m = self._eval_map(1007, [210325, 210427, 210396], skill_mode=mode)
            self.assertEqual(m[210325]["rank"], 1, f"mode={mode}")
            self.assertGreater(m[210325]["score"], m[210427]["score"], f"mode={mode}")
            self.assertGreater(m[210427]["score"], m[210396]["score"], f"mode={mode}")
            if mode == "combat":
                self.assertIn("跨色[技巧卡]", m[210427]["reason"])

        # 2) 双限站位防倒挂不变量：限中距的 千锤百炼(210427)/稳步精进(210426) 对任何角色绝不得反超无距离限制的 技术强势(210327)/技术优势(210288)
        for cid in (1007, 1013, 1020, 1011, 1046):
            for mode in ("score", "combat"):
                mg = self._eval_map(cid, [210327, 210427], skill_mode=mode)
                self.assertGreater(
                    mg[210327]["score"],
                    mg[210427]["score"],
                    f"cid={cid} mode={mode}: 技术强势必须高于限距版千锤百炼",
                )
                mw = self._eval_map(cid, [210288, 210426], skill_mode=mode)
                self.assertGreater(
                    mw[210288]["score"],
                    mw[210426]["score"],
                    f"cid={cid} mode={mode}: 技术优势必须高于限距版稳步精进",
                )

        # 3) 全卡色站位核(中投大师 210332) 对中距核心仍稳压单色全场金卡；远距羽田(1011)拿千锤百炼仍触发站位避坑
        for cid, same_style_gold in ((1007, 210325), (1013, 210327)):
            for mode in ("score", "combat"):
                m = self._eval_map(cid, [210332, same_style_gold, 210427], skill_mode=mode)
                self.assertGreater(m[210332]["score"], m[same_style_gold]["score"], f"cid={cid} mode={mode}")
        mh = self._eval_map(1011, [210427, 210327], skill_mode="combat")
        self.assertGreater(mh[210327]["score"], mh[210427]["score"])

        # 4) 三色流派白/金卡完全对称不变量（消灭历史 速度优势/力量优势 无条件 +6 偏置）
        for cid, own_w, other_w1, other_w2 in (
            (1007, 210286, 210287, 210288),  # 速度闪堂
            (1020, 210287, 210286, 210288),  # 力量佐久间
            (1013, 210288, 210286, 210287),  # 技巧百目鬼
        ):
            for mode in ("score", "combat"):
                m = self._eval_map(cid, [own_w, other_w1, other_w2], skill_mode=mode)
                self.assertGreater(m[own_w]["score"], m[other_w1]["score"], f"cid={cid} mode={mode}")
                self.assertGreater(m[own_w]["score"], m[other_w2]["score"], f"cid={cid} mode={mode}")

        # 5) 2026-12-04 90 场实机回放校准：「全能/球商」并非三色等价，由三维潜力+大招/实机出牌决定；
        #    定位符合但属性/色卡不符时（得分手与防守者对称生效），双模式下同品质均低于稳效通用技（耐力恢复/后段稳固）。
        #    5a) 希雅(1046 全能 C 得分手/防守者，130 场实机攻 力49.5%/技42.4%/速8.1%，防 盖帽78.1%/盯防10.7%/抢断8.9%)
        for mode in ("combat", "score"):
            mx_shot = self._eval_map(1046, [210007, 210325, 210418], skill_mode=mode)
            self.assertEqual(mx_shot[210325]["rank"], 3, f"希雅截图场景 mode={mode}: 速度强势必须垫底")
            self.assertGreater(mx_shot[210007]["score"], mx_shot[210325]["score"], f"mode={mode}")
            self.assertGreater(mx_shot[210418]["score"], mx_shot[210325]["score"], f"mode={mode}")
            if mode == "combat":
                self.assertEqual(mx_shot[210325]["offense_fit"], "mismatch")
                self.assertEqual(mx_shot[210325]["style_key"], "mismatch")
                self.assertIn("属性不符[速度卡]", mx_shot[210325]["reason"])

            mx_all = self._eval_map(
                1046,
                [210326, 210249, 210007, 210418, 210327, 210325, 210250, 210274, 210339, 210370, 210373],
                skill_mode=mode,
            )
            # 主色力量/盖帽稳居第一梯队 > 通用金 > 跨色/非主防/非主属性
            self.assertGreater(mx_all[210326]["score"], mx_all[210007]["score"], f"mode={mode}")
            self.assertGreater(mx_all[210249]["score"], mx_all[210007]["score"], f"mode={mode}")
            for bad_sid in (210325, 210327, 210250, 210274, 210339, 210370, 210373):
                self.assertGreater(
                    mx_all[210007]["score"],
                    mx_all[bad_sid]["score"],
                    f"希雅 mode={mode}: 通用金耐力恢复必须高于不契合属性的 {bad_sid}",
                )

            # 希雅白技同品质：[前期加持, 后段稳定, 速度优势] -> 速度优势垫底
            mx_w = self._eval_map(1046, [210413, 210408, 210286], skill_mode=mode)
            self.assertEqual(mx_w[210286]["rank"], 3, f"希雅白技 mode={mode}")

        #    5b) 全能外线 PG 防守者 白神(1045，速55%/技32%/力13%) 与 全能重炮 PF 野上(1037，技72%/力20%/速8%)
        for mode in ("combat", "score"):
            ms_def = self._eval_map(1045, [210250, 210007, 210249, 210338, 210048], skill_mode=mode)
            self.assertGreater(ms_def[210250]["score"], ms_def[210007]["score"], f"白神 mode={mode}")
            for bad_sid in (210249, 210338, 210048):
                self.assertGreater(ms_def[210007]["score"], ms_def[bad_sid]["score"], f"白神 mode={mode} sid={bad_sid}")
            mn_off = self._eval_map(1037, [210327, 210007, 210325], skill_mode=mode)
            self.assertGreater(mn_off[210327]["score"], mn_off[210007]["score"], f"野上 mode={mode}")
            self.assertGreater(mn_off[210007]["score"], mn_off[210325]["score"], f"野上 mode={mode}")

        #    5c) 三原色得分手通用对称：佐久间(力)/百目鬼(技)/羽田(技) 跨弱色金技均低于同品质通用金，但 score 下仍高于低品质白技
        for cid, bad_gold, own_white in ((1020, 210325, 210287), (1013, 210325, 210288), (1011, 210326, 210288)):
            for mode in ("combat", "score"):
                mg = self._eval_map(cid, [210007, 210418, bad_gold], skill_mode=mode)
                self.assertGreater(mg[210007]["score"], mg[bad_gold]["score"], f"cid={cid} mode={mode}")
                self.assertGreater(mg[210418]["score"], mg[bad_gold]["score"], f"cid={cid} mode={mode}")
            ms_cross = self._eval_map(cid, [bad_gold, own_white], skill_mode="score")
            self.assertGreater(ms_cross[bad_gold]["score"], ms_cross[own_white]["score"], f"cid={cid} score 保总评")

        # 6) 2026-12-01 皆川(1017 技巧·纯组织) 实机截图校准：[速度强势 210325, 步步为营 210321, 前期加持 210413]
        #    combat 实战模式：本职白技 步步为营(1.32次/场) 稳压 非得分手+跨色准空转金 速度强势(~0.20次/场，标 mismatch)；
        #    score 评分模式：速度强势 仍压 步步为营 保 +25 总评；且不误伤本色金(技术强势 210327) 与 动作金(无惧重围 210386)。
        mm_combat = self._eval_map(1017, [210325, 210321, 210413], skill_mode="combat")
        self.assertEqual(mm_combat[210321]["rank"], 1)
        self.assertGreater(mm_combat[210321]["score"], mm_combat[210325]["score"])
        self.assertEqual(mm_combat[210325]["offense_fit"], "mismatch")
        self.assertEqual(mm_combat[210325]["style_key"], "mismatch")
        self.assertIn("跨色准空转", mm_combat[210325]["reason"])

        mm_score = self._eval_map(1017, [210325, 210321, 210413], skill_mode="score")
        self.assertEqual(mm_score[210325]["rank"], 1)
        self.assertGreater(mm_score[210325]["score"], mm_score[210321]["score"])

        mm_keep = self._eval_map(1017, [210327, 210386, 210321], skill_mode="combat")
        self.assertGreater(mm_keep[210327]["score"], mm_keep[210321]["score"])
        self.assertGreater(mm_keep[210386]["score"], mm_keep[210321]["score"])

    def test_backward_compat_default_mode_and_reason_prefix(self):
        # 默认不传 skill_mode 等价于 "score"；核心结论前置适配 HUD [:10] 截断
        res_default = sa.evaluate_skill_choices(1020, [{"skill_id": 210293}, {"skill_id": 210296}])
        res_score = sa.evaluate_skill_choices(1020, [{"skill_id": 210293}, {"skill_id": 210296}], skill_mode="score")
        self.assertEqual(res_default, res_score)
        by_id = {r["skill_id"]: r for r in res_default}
        self.assertEqual(by_id[210293]["skill_mode"], "score")
        self.assertTrue(by_id[210293]["reason"].startswith("中距起手核心"))
        self.assertTrue(by_id[210296]["reason"].startswith("射程偏外·冲分"))


class TestHudConfigAndBadgesSkillMode(unittest.TestCase):
    """第 3 刀：hud_config.json 缺省兼容、规范化持久化与 HUD 角标模式标记/错配样式验证。"""

    def test_hud_config_legacy_upgrade_and_normalization(self):
        import tempfile
        import live_coach as lc

        orig_cfg_file = lc.HUD_CONFIG_FILE
        orig_cfg_dir = lc.CONFIG_DIR
        try:
            with tempfile.TemporaryDirectory() as td:
                lc.CONFIG_DIR = td
                lc.HUD_CONFIG_FILE = os.path.join(td, "hud_config.json")

                # 1) 旧版配置文件缺少 skill_mode 时无缝升级为 "score"
                with open(lc.HUD_CONFIG_FILE, "w", encoding="utf-8") as f:
                    json.dump({"diegetic_mode": True, "strategy_name": "training_flow"}, f)
                loaded = lc.load_hud_config()
                self.assertEqual(loaded["skill_mode"], "score")

                # 2) 保存 "combat" 持久生效，非法值回落 "score"
                loaded["skill_mode"] = "combat"
                saved = lc.save_hud_config(loaded)
                self.assertEqual(saved["skill_mode"], "combat")
                self.assertEqual(lc.load_hud_config()["skill_mode"], "combat")

                saved_bad = lc.save_hud_config({"skill_mode": "invalid_mode"})
                self.assertEqual(saved_bad["skill_mode"], "score")
        finally:
            lc.HUD_CONFIG_FILE = orig_cfg_file
            lc.CONFIG_DIR = orig_cfg_dir

    def test_hud_badges_skill_mode_tag_and_mismatch_style(self):
        import hud_badges
        import win_diegetic_hud

        self.assertIn("mismatch", hud_badges.ACCENT_PALETTES)
        state = {
            "main_char_id": 1020,
            "props": {"101": 650, "102": 1180, "103": 720, "104": 960, "105": 680, "106": 640},
        }
        evals_combat = sa.evaluate_skill_choices(
            1020,
            [{"skill_id": 201701}, {"skill_id": 205201}, {"skill_id": 210293}],
            skill_mode="combat",
        )
        specs, trough = hud_badges.build_badges_for_mode(
            "skill_choice",
            state,
            last_skill_evals=evals_combat,
            hud_config={"skill_mode": "combat"},
        )
        self.assertIn("⚔️实战", trough)
        stats_sp = next(sp for sp in specs if sp.get("left") == "当前六维")
        self.assertIn("⚔️实战", stats_sp["right"])
        mismatch_specs = [sp for sp in specs if sp.get("style") == "mismatch"]
        self.assertEqual(len(mismatch_specs), 1)
        if win_diegetic_hud.PIL_AVAILABLE:
            img = win_diegetic_hud.render_badge_rgba(mismatch_specs[0], dpi_scale=1.0, gh=1080)
            self.assertGreater(img.width, 80)

        evals_score = sa.evaluate_skill_choices(
            1020,
            [{"skill_id": 201701}, {"skill_id": 205201}],
            skill_mode="score",
        )
        specs_s, trough_s = hud_badges.build_badges_for_mode(
            "skill_choice",
            state,
            last_skill_evals=evals_score,
            hud_config={"skill_mode": "score"},
        )
        self.assertIn("🏆评分", trough_s)
        stats_s = next(sp for sp in specs_s if sp.get("left") == "当前六维")
        self.assertIn("🏆评分", stats_s["right"])


class TestDashboardPlannerAndHudConfigAPI(unittest.TestCase):
    """第 4 刀：作战室 /api/planner 双维画像输出与 GET/POST /api/hud-config 双向同步验收。"""

    def test_planner_offense_profile_and_hud_config_http_roundtrip(self):
        import urllib.request
        import urllib.error
        import live_coach as lc

        with isolated_dashboard_server(prefix="hc_skill_v2_") as srv:
            url = srv.url

            # 1) GET /api/hud-config 默认为 score
            with urllib.request.urlopen(f"{url}/api/hud-config", timeout=5) as resp:
                cfg0 = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(cfg0["ok"])
            self.assertEqual(cfg0["skill_mode"], "score")

            # 2) GET /api/planner?char_id=1020 返回佐久间双维画像与当前 skill_mode
            with urllib.request.urlopen(f"{url}/api/planner?char_id=1020", timeout=5) as resp:
                pl0 = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(pl0["skill_mode"], "score")
            op = pl0.get("offense_profile") or {}
            self.assertEqual(op.get("archetype_label"), "内线扣篮")
            self.assertEqual(op.get("stance_label"), "中距起手")
            self.assertIn("扣篮", op.get("prefer_hints") or [])
            self.assertIn("三分", op.get("avoid_hints") or [])

            # 3) POST /api/hud-config 切换至 combat 并持久落盘
            req = urllib.request.Request(
                f"{url}/api/hud-config",
                data=json.dumps({"skill_mode": "combat"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                upd = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(upd["ok"])
            self.assertEqual(upd["skill_mode"], "combat")
            self.assertEqual(lc.load_hud_config()["skill_mode"], "combat")

            # 4) 再查 /api/planner 立即反映 combat
            with urllib.request.urlopen(f"{url}/api/planner?char_id=1002", timeout=5) as resp:
                pl1 = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(pl1["skill_mode"], "combat")
            self.assertEqual(pl1["offense_profile"]["archetype_label"], "外线投射")

            # 5) 非法值返回 400
            bad_req = urllib.request.Request(
                f"{url}/api/hud-config",
                data=json.dumps({"skill_mode": "hack"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_req, timeout=5)
            self.assertEqual(ctx.exception.code, 400)


class TestSkillCatalogCoverageAndSlotGuard(unittest.TestCase):
    """自原 test_win_feedback_bugfixes.py 迁入：蓝卡/未知槽位防贴错与技能目录全覆盖升级链。"""

    def test_skill_choice_blue_rarity_and_unknown_slot_guard(self):
        import hud_badges as hb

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

    def test_verified_skill_210539_and_210540_upgrade_chain(self):
        """实锤收录 210539 克制提升(白) 与上位金技 210540 克制加深 构成 +25 净增覆盖链。"""
        cat = sa.reload_skill_catalog()
        skills = cat.get("skills") or {}
        e_low = skills.get("210539")
        e_high = skills.get("210540")
        self.assertIsNotNone(e_low)
        self.assertIsNotNone(e_high)
        self.assertEqual(e_low["name"], "克制提升")
        self.assertEqual(e_low["rarity"], "白")
        self.assertEqual(e_low["rank"], 25)
        self.assertEqual(e_low["pt_cost"], 10)
        self.assertEqual(e_low.get("replaced_by_skill_ids"), [210540])
        self.assertEqual(e_high["name"], "克制加深")
        self.assertEqual(e_high["rarity"], "金")
        self.assertEqual(e_high["rank"], 50)
        self.assertEqual(e_high["pt_cost"], 20)
        self.assertEqual(e_high.get("replaces_skill_ids"), [210539])
        self.assertEqual(e_high.get("net_score_delta_on_upgrade"), 25)

        # 已学下位 210539 时，选 210540 按覆盖下位净增 +25 计分，低于全新同档通用金技 210416(+50)
        ev_upg = sa.evaluate_skill_choices(
            1001,
            [{"skill_id": 210540}, {"skill_id": 210416}],
            learned_skills={210539},
        )
        by_upg = {x["skill_id"]: x for x in ev_upg}
        self.assertTrue(by_upg[210540]["upgrades_learned"])
        self.assertIn("覆盖下位", by_upg[210540]["reason"])
        self.assertGreater(by_upg[210416]["score"], by_upg[210540]["score"])

        # 已学上位 210540 时，下位 210539 自动标 ♻️ 已学上位
        ev_sup = sa.evaluate_skill_choices(
            1001,
            [{"skill_id": 210539}, {"skill_id": 210406}],
            learned_skills={210540},
        )
        by_sup = {x["skill_id"]: x for x in ev_sup}
        self.assertTrue(by_sup[210539]["is_learned"])
        self.assertTrue(by_sup[210539]["is_superseded"])
        self.assertIn("已学上位", by_sup[210539]["badge_text"])

    def test_issue49_210398_blue_and_210531_beidiqianjun(self):
        """Issue #49 回归：210398 蓝卡修正为「从容一箭」(投射70%+意识30%)，210531 收录「背抵千钧」(瓶中青芽0★金技)。"""
        import hud_badges as hb

        cat = sa.reload_skill_catalog()
        skills = cat.get("skills") or {}
        e_blue = skills.get("210398")
        e_gold = skills.get("210531")
        self.assertIsNotNone(e_blue)
        self.assertIsNotNone(e_gold)

        self.assertEqual(e_blue["name"], "从容一箭")
        self.assertEqual(e_blue["rarity"], "蓝")
        self.assertTrue(e_blue.get("is_action_card"))
        self.assertEqual(e_blue.get("action_attr_weights"), {"投射": 70, "意识": 30})
        self.assertEqual(e_blue.get("preferred_attrs"), ["投射", "意识"])
        self.assertEqual(e_blue.get("stance_zone"), "far")
        self.assertEqual(e_blue.get("shot_actions"), ["three"])

        self.assertEqual(e_gold["name"], "背抵千钧")
        self.assertEqual(e_gold["rarity"], "金")
        self.assertEqual(e_gold["quality"], 2)
        self.assertTrue(e_gold.get("is_action_card"))
        self.assertEqual(e_gold.get("preferred_roles"), ["得分手"])
        self.assertEqual(e_gold.get("action_attr_weights"), {"弹跳": 80, "体能": 40})
        self.assertEqual(e_gold.get("stance_zone"), "near")

        # 复现 Issue #49 实机三选一（210531 背抵千钧 / 210286 速度优势 / 210398 从容一箭）：不再出现快速三分与免贴错位
        evals = sa.evaluate_skill_choices(
            1013,
            [
                {"skill_id": 210531, "skill_lib_type": 3, "supactor_card_id": 1279831534855466},
                {"skill_id": 210398, "skill_lib_type": 4, "note_id": 1288077883207498},
                {"skill_id": 210286, "skill_lib_type": 4, "note_id": 0},
            ],
        )
        self.assertFalse(any(x.get("is_unknown") for x in evals))
        self.assertFalse(any(x.get("slot_uncertain") for x in evals))
        names = [x["skill_name"] for x in evals]
        self.assertIn("背抵千钧", names)
        self.assertIn("从容一箭", names)
        self.assertNotIn("快速三分", names)
        specs, trough = hb.build_badges_for_mode("skill_choice", {"main_char_id": 1013}, last_skill_evals=evals)
        self.assertGreaterEqual(len(specs), 1)
        self.assertNotIn("快速三分", trough)
        self.assertNotIn("免贴错位", trough)

    def test_issue77_equip_advisor_aligns_with_offense_profile_mismatch(self):
        """#77 回归：局外配装 evaluate_skill_match 须与局内进攻画像对齐，避免推荐错配射程动作卡。"""
        import equipment_advisor as ea

        with open(os.path.join(ea.BASE_DIR, "data", "equipment_guide_db.json"), encoding="utf-8") as f:
            eqs_raw = json.load(f).get("equipments", {})
        eq_map = {int(e["id"]): e for e in (eqs_raw.values() if isinstance(eqs_raw, dict) else eqs_raw)}
        with open(os.path.join(ea.BASE_DIR, "data", "hoopgirls", "characters.json"), encoding="utf-8") as f:
            raw_chars = json.load(f)
        chars_list = raw_chars.get("characters", raw_chars) if isinstance(raw_chars, dict) else raw_chars
        chars = {int(c["id"]): c for c in (chars_list.values() if isinstance(chars_list, dict) else chars_list) if c.get("id")}

        # 岚山吟子(1041 内线扣篮 PF 得分手) 带 千金一掷(36001 从容一箭·三分动作) -> 射程错配，降分移出推荐且不加反向说教标签
        res_arashiyama_three = ea.evaluate_skill_match(eq_map[36001], chars[1041])
        self.assertFalse(res_arashiyama_three["active"])
        self.assertLess(res_arashiyama_three["score"], 0.0)
        self.assertEqual(res_arashiyama_three["badge"], "")
        self.assertEqual(res_arashiyama_three["warn"], "")

        # 岚山吟子 带 瓶中青芽(36004 背抵千钧·篮下) -> 保持本命生效
        res_arashiyama_near = ea.evaluate_skill_match(eq_map[36004], chars[1041])
        self.assertTrue(res_arashiyama_near["active"])
        self.assertGreaterEqual(res_arashiyama_near["score"], 24.0)

        # 望月透(1012 外线得分手) 带 千金一掷(36001) -> 保持本命；带 瓶中青芽(36004 篮下) -> 射程错配
        res_mochizuki_three = ea.evaluate_skill_match(eq_map[36001], chars[1012])
        self.assertTrue(res_mochizuki_three["active"])
        self.assertGreaterEqual(res_mochizuki_three["score"], 24.0)
        res_mochizuki_near = ea.evaluate_skill_match(eq_map[36004], chars[1012])
        self.assertFalse(res_mochizuki_near["active"])
        self.assertLess(res_mochizuki_near["score"], 0.0)

    def test_xiya_dali_qiangduan_real_card_style_and_overlay_hotfix(self):
        """2027-01-02 实机截图回归：希雅(1046) 拿【力】大力抢断(210029, 防70%+弹30%)绝不得标错配慎选，
        且未实锤三色的防守动作卡(210279 强力盯防)优雅降级中性；同时验证云端 skill_overrides 热更补丁与 disable_mismatch 熔断。"""
        e29 = sa.get_base_skill_entry(210029)
        self.assertIsNotNone(e29)
        self.assertEqual(e29.get("card_style"), "力量")
        self.assertEqual(e29.get("action_attr_weights"), {"防守": 70, "弹跳": 30})

        # 1) 希雅(1046, 防守者+得分手, 力78%/速11%/技11%) 面对 [后段稳固 210418, 大力抢断 210029, 稳步精进 210288]
        res = sa.evaluate_skill_choices(
            1046,
            [{"skill_id": 210418}, {"skill_id": 210029}, {"skill_id": 210288}],
            skill_mode="combat",
        )
        by_id = {r["skill_id"]: r for r in res}
        self.assertEqual(by_id[210418]["rank"], 1)
        self.assertEqual(by_id[210418]["style_key"], "best")
        self.assertEqual(by_id[210029]["offense_fit"], "neutral")
        self.assertNotEqual(by_id[210029]["style_key"], "mismatch")
        self.assertNotIn("错配", by_id[210029]["badge_text"])

        # 2) 已实锤【速】防卡 210028 快速盯防（色=速度11% 且 动作盯防=技巧11% 均 <18%）对希雅仍正确标错配
        res_bad = sa.evaluate_skill_choices(
            1046,
            [{"skill_id": 210418}, {"skill_id": 210028}],
            skill_mode="combat",
        )
        by_bad = {r["skill_id"]: r for r in res_bad}
        self.assertEqual(by_bad[210028]["offense_fit"], "mismatch")
        self.assertEqual(by_bad[210028]["style_key"], "mismatch")
        self.assertIn("属性不符[速度防卡]", by_bad[210028]["reason"])

        # 3) 未实锤 card_style 的防守动作卡 210279 强力盯防 -> 优雅降级中性，绝不按动作名盲猜标错配
        e279 = sa.get_base_skill_entry(210279)
        self.assertFalse(e279.get("card_style"))
        res_unverified = sa.evaluate_skill_choices(
            1046,
            [{"skill_id": 210418}, {"skill_id": 210279}],
            skill_mode="combat",
        )
        by_unv = {r["skill_id"]: r for r in res_unverified}
        self.assertEqual(by_unv[210279]["offense_fit"], "neutral")
        self.assertNotEqual(by_unv[210279]["style_key"], "mismatch")

        # 4) 云端 Data Pack skill_overrides 热更补丁：disable_mismatch 紧急熔断 + 免发 EXE 热补新技能 ID
        fake_overlay = {
            210028: {"disable_mismatch": True, "notes": "紧急热修熔断"},
            299991: {
                "name": "雪原秘技",
                "rarity": "金",
                "quality": 2,
                "role_tag": "通用",
                "desc": "云端热补新技能测试",
            },
        }
        prev_provider = sa._OVERLAY_SKILL_PROVIDER
        try:
            sa.register_overlay_skill_provider(lambda sid: fake_overlay.get(int(sid)))
            res_hotfix = sa.evaluate_skill_choices(
                1046,
                [{"skill_id": 210418}, {"skill_id": 210028}, {"skill_id": 299991}],
                skill_mode="combat",
            )
            by_hf = {r["skill_id"]: r for r in res_hotfix}
            self.assertEqual(by_hf[210028]["offense_fit"], "neutral")
            self.assertNotEqual(by_hf[210028]["style_key"], "mismatch")
            self.assertFalse(by_hf[299991]["is_unknown"])
            self.assertFalse(by_hf[299991]["slot_uncertain"])
            self.assertEqual(by_hf[299991]["skill_name"], "雪原秘技")
            self.assertEqual(by_hf[299991]["rarity"], "金")
        finally:
            sa.register_overlay_skill_provider(prev_provider)


if __name__ == "__main__":
    unittest.main()
