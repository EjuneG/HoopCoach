"""专项回归测试：好友/协会借用额度感知推荐、今日已借过滤、source_type 归桶与 /api/planner 渠道切换。"""

import datetime
import json
import os
import sys
import tempfile
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
TESTS = os.path.dirname(os.path.abspath(__file__))
for _p in (SRC, TESTS, ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import daily_tracker  # noqa: E402
import note_advisor as na  # noqa: E402
from helpers import isolated_dashboard_server  # noqa: E402


def _make_note(
    note_id: str,
    actor_id: int,
    actor_name: str,
    score: int,
    *,
    rank: int = 7,
    friend: str = "",
    friend_eid: int = 0,
    borrow_sources=None,
    borrowed_today: bool = False,
    visual_seen_at: float = 0.0,
) -> dict:
    obj = {
        "note_id": note_id,
        "actor_id": actor_id,
        "actor_name": actor_name,
        "rank": rank,
        "score": score,
        "entry_num": 10,
        "harmony_targets": {},
        "cap_bonuses": {"101": 60},
        "stat_bonuses": {"101": 40},
        "special_entries": [],
        "skill_entries": [],
    }
    if friend:
        obj["friend"] = friend
    if friend_eid:
        obj["friend_eid"] = friend_eid
    if borrow_sources is not None:
        obj["borrow_sources"] = list(borrow_sources)
    if borrowed_today:
        obj["borrowed_today"] = True
    if visual_seen_at:
        obj["visual_seen_at"] = visual_seen_at
    return obj


class TestBorrowQuotaRecommend(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.chars, cls.rules, cls.rel_scores, cls.entries_cat = na.load_static_db()
        # 选定一个确定存在的角色及 4 名高相性搭档，避免受外部数据微调干扰
        cls.core_id = 1002
        rel_map = cls.rel_scores.get(cls.core_id, {})
        partners = [
            cid for cid, _ in sorted(rel_map.items(), key=lambda kv: (-kv[1], kv[0]))
            if cid != cls.core_id and cid in cls.chars
        ]
        cls.p_own1, cls.p_own2, cls.p_bor_a, cls.p_bor_b = partners[:4]

    def _build_sample_pool(self, *, day_start_ts: float = 1_700_000_000.0) -> dict:
        c = self.chars
        own_notes = {
            "own_1": _make_note("own_1", self.p_own1, c[self.p_own1]["short_name"], 8600),
            "own_2": _make_note("own_2", self.p_own2, c[self.p_own2]["short_name"], 8200),
        }
        borrowed_notes = {
            # 最高分纯好友卡（正常应排第 1）
            "bor_friend_top": _make_note(
                "bor_friend_top",
                self.p_bor_a,
                c[self.p_bor_a]["short_name"],
                9900,
                friend="大佬好友",
                friend_eid=10001,
                borrow_sources=["friend"],
            ),
            # 次高分协会卡（好友没次数时应自动切到这里）
            "bor_guild_1": _make_note(
                "bor_guild_1",
                self.p_bor_a,
                c[self.p_bor_a]["short_name"],
                9100,
                friend="协会会长",
                friend_eid=20001,
                borrow_sources=["guild"],
                borrowed_today=True,
                visual_seen_at=day_start_ts - 3600.0,  # 昨天扫灰的：跨日应已失效，照常可借！
            ),
            # 另一张协会+好友双桶交集卡
            "bor_both_2": _make_note(
                "bor_both_2",
                self.p_bor_b,
                c[self.p_bor_b]["short_name"],
                8700,
                friend="双桶战友",
                friend_eid=20002,
                borrow_sources=["friend", "guild"],
            ),
            # 无来源老记录（单桶强筛时不应混入协会）
            "bor_legacy": _make_note(
                "bor_legacy",
                self.p_bor_a,
                c[self.p_bor_a]["short_name"],
                9800,
                friend="历史旧卡",
                friend_eid=30001,
            ),
        }
        return {
            "owned_actors": [self.core_id, self.p_own1, self.p_own2],
            "own_notes": own_notes,
            "borrowed_notes": borrowed_notes,
            "min_kept_rank": 5,
        }

    def test_friend_depleted_auto_switches_to_guild_and_formats_hud(self) -> None:
        day_ts = 1_700_000_000.0
        pool = self._build_sample_pool(day_start_ts=day_ts)

        # 1) 不传 quota 时默认全池：最高分好友胜出
        adv_all = na.recommend_notes_for_character(
            self.core_id, self.chars, self.rules, self.rel_scores, pool
        )
        self.assertEqual(adv_all["borrow_combos"][0]["note2"]["note_id"], "bor_friend_top")
        self.assertEqual(adv_all["borrow_availability"]["status"], "all")

        # 2) 好友 0 次、协会剩 2 次：自动切到协会最优卡（且跳过无来源老卡与好友卡，不误杀昨天变灰的协会卡）
        quota_guild_only = {
            "day_start_ts": day_ts,
            "note_borrow": {
                "friend": {"done": 3, "target": 3, "remaining": 0},
                "guild": {"done": 1, "target": 3, "remaining": 2},
                "borrowed_eids": [],
            },
        }
        adv_g = na.recommend_notes_for_character(
            self.core_id,
            self.chars,
            self.rules,
            self.rel_scores,
            pool,
            borrow_quota=quota_guild_only,
            borrow_scope="auto",
        )
        self.assertEqual(adv_g["borrow_availability"]["status"], "guild_only")
        self.assertEqual(adv_g["borrow_availability"]["allowed_sources"], ["guild"])
        # 好友卡与老无来源卡应被额度筛掉
        bor_ids = [cb["note2"]["note_id"] for cb in adv_g["borrow_combos"]]
        self.assertNotIn("bor_friend_top", bor_ids)
        self.assertNotIn("bor_legacy", bor_ids)
        self.assertEqual(bor_ids[0], "bor_guild_1")
        self.assertIn("bor_both_2", bor_ids)

        # 校验 HUD 卡片与终端文案
        markup = na.format_character_note_advice_hud_markup(adv_g)
        card = adv_g["pregame_card"]
        self.assertTrue(card["rows"][0]["badge_text"].startswith("协借 "))
        self.assertEqual(card["rows"][0]["borrow_source"], "协")
        self.assertEqual(card["rows"][0]["borrow_source_long"], "协会")
        self.assertIn("好友次数已用完", card["note_hint"])
        self.assertIn("协会剩 2 次", card["note_hint"])
        self.assertIn("协借 ", markup)
        self.assertIn("协会", markup)

        term = na.format_character_note_advice_terminal(adv_g)
        self.assertIn("自动切换协会池", term)
        self.assertIn("[协会:协会会长]", term)

    def test_borrowed_today_eid_and_same_day_visual_gray_excluded(self) -> None:
        day_ts = 1_700_000_000.0
        pool = self._build_sample_pool(day_start_ts=day_ts)

        # 协会会长今天已借过（经日志 eid 实锤），自动顺延到双桶战友
        quota = {
            "day_start_ts": day_ts,
            "note_borrow": {
                "friend": {"done": 3, "target": 3, "remaining": 0},
                "guild": {"done": 1, "target": 3, "remaining": 2},
                "borrowed_eids": [20001],
            },
        }
        adv = na.recommend_notes_for_character(
            self.core_id,
            self.chars,
            self.rules,
            self.rel_scores,
            pool,
            borrow_quota=quota,
        )
        self.assertEqual(adv["borrow_combos"][0]["note2"]["note_id"], "bor_both_2")
        self.assertEqual(adv["borrow_availability"]["excluded_by_today_count"], 1)

        # 若双桶战友也在今天 05:00 后被视觉扫成灰卡，两张协会卡全被跳过 → 优雅提示今日均已借过
        pool["borrowed_notes"]["bor_both_2"]["borrowed_today"] = True
        pool["borrowed_notes"]["bor_both_2"]["visual_seen_at"] = day_ts + 1800.0
        adv2 = na.recommend_notes_for_character(
            self.core_id,
            self.chars,
            self.rules,
            self.rel_scores,
            pool,
            borrow_quota=quota,
        )
        self.assertEqual(adv2["borrow_combos"], [])
        self.assertEqual(adv2["borrow_availability"]["empty_reason"], "all_borrowed_today")
        na.format_character_note_advice_hud_markup(adv2)
        self.assertEqual(adv2["pregame_card"]["rows"][0]["kind"], "own")
        self.assertTrue(adv2["pregame_card"]["rows"][0]["primary"])
        self.assertIn("今日均已借过", adv2["pregame_card"]["note_hint"])

    def test_both_exhausted_and_guild_empty_pool_fallbacks(self) -> None:
        day_ts = 1_700_000_000.0
        pool = self._build_sample_pool(day_start_ts=day_ts)

        # 1) 友0 协0 全用完 → 切纯自备
        adv_ex = na.recommend_notes_for_character(
            self.core_id,
            self.chars,
            self.rules,
            self.rel_scores,
            pool,
            borrow_quota={
                "day_start_ts": day_ts,
                "friend_remaining": 0,
                "guild_remaining": 0,
            },
        )
        self.assertEqual(adv_ex["borrow_combos"], [])
        self.assertEqual(adv_ex["borrow_availability"]["status"], "exhausted")
        self.assertEqual(adv_ex["borrow_availability"]["empty_reason"], "exhausted")
        na.format_character_note_advice_hud_markup(adv_ex)
        self.assertEqual(adv_ex["pregame_card"]["rows"][0]["kind"], "own")
        self.assertIn("今日借用次数已用完", adv_ex["pregame_card"]["note_hint"])

        # 2) 协会有次数但池里只有好友卡 → no_guild_notes 引导提示
        friend_only_pool = {
            "owned_actors": pool["owned_actors"],
            "own_notes": pool["own_notes"],
            "borrowed_notes": {"bor_friend_top": pool["borrowed_notes"]["bor_friend_top"]},
            "min_kept_rank": 5,
        }
        adv_ng = na.recommend_notes_for_character(
            self.core_id,
            self.chars,
            self.rules,
            self.rel_scores,
            friend_only_pool,
            borrow_quota={
                "day_start_ts": day_ts,
                "friend_remaining": 0,
                "guild_remaining": 3,
            },
        )
        self.assertEqual(adv_ng["borrow_combos"], [])
        self.assertEqual(adv_ng["borrow_availability"]["empty_reason"], "no_guild_notes")
        na.format_character_note_advice_hud_markup(adv_ng)
        self.assertIn("协会剩 3 次", adv_ng["pregame_card"]["note_hint"])

        # 3) 对称：协会用完、好友剩 1 次 → 仅推好友并标「友借」
        adv_fo = na.recommend_notes_for_character(
            self.core_id,
            self.chars,
            self.rules,
            self.rel_scores,
            pool,
            borrow_quota={
                "day_start_ts": day_ts,
                "friend_remaining": 1,
                "guild_remaining": 0,
            },
        )
        self.assertEqual(adv_fo["borrow_availability"]["status"], "friend_only")
        self.assertEqual(adv_fo["borrow_combos"][0]["note2"]["note_id"], "bor_friend_top")
        na.format_character_note_advice_hud_markup(adv_fo)
        self.assertTrue(adv_fo["pregame_card"]["rows"][0]["badge_text"].startswith("友借 "))
        self.assertIn("协会次数已用完", adv_fo["pregame_card"]["note_hint"])

    def test_daily_tracker_records_borrowed_eids_and_upgrades_old_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_dir = os.path.join(td, "Logs")
            os.makedirs(log_dir)
            cache_file = os.path.join(td, "daily_status.json")
            now_dt = datetime.datetime(2026, 12, 29, 20, 0, 0)

            log_path = os.path.join(log_dir, "12_29___19_00_00___log.txt")
            log_txt = """\
[12-29 19:10:00]:[INFO]    [NETWORK]    request_call:    education.cs_start_education    {
  borrow_note_eid = 55501,
  note_source_type = 1
}
[12-29 19:10:01]:[INFO]    [NETWORK]    dispatch:    education.cs_start_education    {
  code = 0,
  ok = true
}
[12-29 19:20:00]:[INFO]    [NETWORK]    request_call:    education.cs_start_education    {
  borrow_note_eid = 55502,
  note_source_type = 1
}
[12-29 19:20:01]:[INFO]    [NETWORK]    dispatch:    education.cs_start_education    {
  code = 1001,
  ok = false
}
[12-29 19:30:00]:[INFO]    [NETWORK]    request_call:    education.cs_preview_auto_education    {
  borrow_note_eid = 66601,
  note_source_type = 2
}
[12-29 19:30:10]:[INFO]    [NETWORK]    dispatch:    education.cs_start_auto_education    {
  code = 0,
  ok = true
}
"""
            with open(log_path, "w", encoding="utf-8") as f:
                f.write(log_txt)
            ts = now_dt.timestamp()
            os.utime(log_path, (ts, ts))

            # 先写入一份缺 note_borrowed_eids 的旧格式缓存，验证无痛自愈重扫
            st = os.stat(log_path)
            old_cache = {
                "schema_version": daily_tracker.SCHEMA_VERSION,
                "day_key": "2026-12-29",
                "file_cache": {
                    os.path.basename(log_path): {
                        "size": st.st_size,
                        "mtime_ns": st.st_mtime_ns,
                        "offset": st.st_size,
                        "summary": {"note_friend": 1, "note_guild": 1},
                    }
                },
                "manual_overrides": {k: 0 for k in daily_tracker.MANUAL_OVERRIDE_KEYS},
            }
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump(old_cache, f)

            prog = daily_tracker.get_daily_progress(logs_dir=log_dir, cache_file=cache_file, now_dt=now_dt)
            self.assertEqual(prog["note_borrow"]["borrowed_eids"], [55501, 66601])
            self.assertGreater(prog["day_start_ts"], 0.0)
            self.assertEqual(prog["note_borrow"]["friend"]["done"], 1)
            self.assertEqual(prog["note_borrow"]["guild"]["done"], 1)

    def test_sync_log_borrow_note_uses_source_type_before_is_friend(self) -> None:
        """实机反例回归（#62）：source_type=1 且 is_friend=false（推荐位路人）既不能误归协会桶，也不能写入持久好友池；真好友与协会卡各自归桶，且旧池路人污染可自动洗白。"""
        with tempfile.TemporaryDirectory() as td:
            log_dir = os.path.join(td, "Logs")
            os.makedirs(log_dir)
            pool_file = os.path.join(td, "note_pool.json")
            # 预先模拟旧版本已将 990001（无 visual_seen_at 的纯日志路人）误写入好友池
            with open(pool_file, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "owned_actors": [],
                        "own_notes": {},
                        "borrowed_notes": {
                            "990001": {
                                "note_id": 990001,
                                "actor_id": 1002,
                                "actor_name": "老路人",
                                "rank": 7,
                                "score": 9100,
                                "borrow_sources": ["friend"],
                                "precision_layer": "log_gt",
                            }
                        },
                        "scanned_logs": {},
                    },
                    f,
                    ensure_ascii=False,
                )
            log_path = os.path.join(log_dir, "12_29___22_48_41___log.txt")
            log_txt = """\
[12-29 22:50:00] [EDU_MODEL] 更新育成数据
borrow_note_info = {
  abbr_info = {
    eid = 88801,
    nick_name = "推荐位路人"
  },
  eid = 88801,
  is_friend = false,
  note_data = {
    note_data = {
      entry = {
      },
      entry_num = 6,
      initactor_id = 1002,
      is_locked = false,
      mark_type = 0,
      note_id = 990001,
      note_rank = 7,
      note_score = 9100
    }
  },
  source_type = 1
}
borrow_note_info = {
  abbr_info = {
    eid = 88802,
    nick_name = "正牌协会队友"
  },
  eid = 88802,
  is_friend = false,
  note_data = {
    note_data = {
      entry = {
      },
      entry_num = 6,
      initactor_id = 1003,
      is_locked = false,
      mark_type = 0,
      note_id = 990002,
      note_rank = 7,
      note_score = 8800
    }
  },
  source_type = 2
}
borrow_note_info = {
  abbr_info = {
    eid = 88803,
    nick_name = "正牌好友"
  },
  eid = 88803,
  is_friend = true,
  note_data = {
    note_data = {
      entry = {
      },
      entry_num = 6,
      initactor_id = 1004,
      is_locked = false,
      mark_type = 0,
      note_id = 990003,
      note_rank = 7,
      note_score = 8900
    }
  },
  source_type = 1
}
edu_note_list = {
  [1] = {
    note_data = {
      entry = {
      },
      entry_num = 6,
      initactor_id = 1002,
      is_locked = false,
      mark_type = 0,
      note_id = 990001,
      note_rank = 7,
      note_score = 9100
    }
  }
}
"""
            with open(log_path, "w", encoding="utf-8") as f:
                f.write(log_txt)

            old_pool = na.NOTE_POOL_CACHE_FILE
            old_resolve = na._get_note_pool_file
            try:
                na.NOTE_POOL_CACHE_FILE = pool_file
                na._get_note_pool_file = lambda ensure_parent=False: pool_file
                pool = na.sync_note_and_actor_pool(
                    self.chars,
                    self.entries_cat,
                    force_rescan=True,
                    docs_dir=td,
                    log_dir=log_dir,
                )
            finally:
                na.NOTE_POOL_CACHE_FILE = old_pool
                na._get_note_pool_file = old_resolve

            bor = pool["borrowed_notes"]
            self.assertNotIn("990001", bor, "推荐位路人不得进入持久借用池，且旧池无视觉核验污染应洗白")
            self.assertNotIn("990001", pool["own_notes"], "推荐位路人不得被误归为玩家自备笔记")
            self.assertEqual(bor["990002"]["borrow_sources"], ["guild"])
            self.assertEqual(bor["990003"]["borrow_sources"], ["friend"])

    def test_hud_badge_prefix_distinguishes_friend_guild_both_in_all_modes(self) -> None:
        """回归 #62：无论 both/all 还是单桶模式，HUD 均清晰区分 友借 / 协借 / 友协借 / 借，避免跑错页签找不到卡。"""
        base_pool = self._build_sample_pool()
        cases = [
            ("bor_friend_top", "友借 "),
            ("bor_guild_1", "协借 "),
            ("bor_both_2", "友协借 "),
            ("bor_legacy", "借 "),
        ]
        for nid, expected_prefix in cases:
            sub_pool = {
                "owned_actors": base_pool["owned_actors"],
                "own_notes": base_pool["own_notes"],
                "borrowed_notes": {nid: base_pool["borrowed_notes"][nid]},
                "min_kept_rank": 5,
            }
            adv = na.recommend_notes_for_character(
                self.core_id,
                self.chars,
                self.rules,
                self.rel_scores,
                sub_pool,
                borrow_quota={"friend_remaining": 3, "guild_remaining": 3},
                borrow_scope="auto",
            )
            markup = na.format_character_note_advice_hud_markup(adv)
            badge = adv["pregame_card"]["rows"][0]["badge_text"]
            self.assertTrue(badge.startswith(expected_prefix), f"{nid}: got {badge!r}, expected prefix {expected_prefix!r}")
            self.assertIn(expected_prefix, markup)

    def test_dashboard_planner_api_borrow_scope_auto_and_manual(self) -> None:
        pool = self._build_sample_pool()
        with isolated_dashboard_server() as srv:
            with open(srv.env.note_pool_path, "w", encoding="utf-8") as f:
                json.dump(pool, f, ensure_ascii=False)

            def _get(qs: str) -> dict:
                with urllib.request.urlopen(f"{srv.url}/api/planner?char_id={self.core_id}&{qs}", timeout=5) as r:
                    return json.loads(r.read().decode("utf-8"))

            # 通过官方 /api/daily/adjust 模拟今日好友 3 次用完、协会剩 3 次（全时段稳定不挑跨日）
            for _ in range(3):
                req = urllib.request.Request(
                    f"{srv.url}/api/daily/adjust",
                    data=json.dumps({"key": "note_friend", "action": "inc"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as r:
                    json.loads(r.read().decode("utf-8"))

            res_auto = _get("borrow_scope=auto")
            notes_auto = res_auto["notes"]
            self.assertEqual(notes_auto["borrow_availability"]["status"], "guild_only")
            self.assertEqual(notes_auto["borrow_combos"][0]["note2"]["note_id"], "bor_guild_1")
            self.assertEqual(notes_auto["borrow_combos"][0]["note2"]["borrow_source_short"], "协")

            res_all = _get("borrow_scope=all")
            self.assertEqual(res_all["notes"]["borrow_availability"]["status"], "all")
            self.assertEqual(res_all["notes"]["borrow_combos"][0]["note2"]["note_id"], "bor_friend_top")
            self.assertEqual(res_all["notes"]["borrow_combos"][0]["note2"]["borrow_source_short"], "友")

            res_guild = _get("borrow_scope=guild")
            self.assertEqual(res_guild["notes"]["borrow_availability"]["status"], "manual_guild")
            self.assertTrue(
                all("guild" in cb["note2"]["borrow_sources"] for cb in res_guild["notes"]["borrow_combos"])
            )

    def test_issue56_duplicate_score_note_disambig_and_issue61_equip_inactive_tag(self) -> None:
        """回归测试(#56 & #61)：同名同分笔记撞车自动标差异短标、常态零噪音；器材金技不适配保留属性字不显示[白]。"""
        n_snow = {
            "actor_id": 1005,
            "actor_name": "闪堂",
            "score": 455,
            "rank": 7,
            "stat_bonuses": {106: 63},
            "cap_bonuses": {103: 138},
            "special_entries": [{"entry_id": 600001, "name": "雪原的历练", "star": 3, "type": 104}],
        }
        n_east = {
            "actor_id": 1005,
            "actor_name": "闪堂",
            "score": 455,
            "rank": 7,
            "stat_bonuses": {102: 71},
            "cap_bonuses": {103: 153},
            "position_sticker": "SG",
            "special_entries": [{"entry_id": 500001, "name": "东部", "star": 2, "type": 101}],
        }
        n_unique = {
            "actor_id": 1010,
            "actor_name": "百目鬼",
            "score": 481,
            "rank": 8,
            "stat_bonuses": {101: 70},
            "cap_bonuses": {101: 150},
        }
        tag_map = na._build_note_disambig_tag_map([n_snow, n_east, n_unique])
        self.assertEqual(tag_map.get(id(n_snow)), "雪原3★")
        self.assertEqual(tag_map.get(id(n_east)), "东部2★")
        self.assertNotIn(id(n_unique), tag_map)

        # 两本同剧本同分时降级到主属性区分（意识+63 vs 弹跳+71）
        n_snow2 = dict(n_east, special_entries=[{"entry_id": 600001, "name": "雪原的历练", "star": 3, "type": 104}])
        tag_map2 = na._build_note_disambig_tag_map([n_snow, n_snow2])
        self.assertEqual(tag_map2.get(id(n_snow)), "意识+63")
        self.assertEqual(tag_map2.get(id(n_snow2)), "弹跳+71")

        # 端到端写入 pregame_card left_tag 并由 Windows 选人卡片无异常渲染
        adv_dup = {
            "character": self.chars[self.core_id],
            "rec_stats_str": "投射/弹跳",
            "borrow_combos": [],
            "pure_own_combos": [
                {
                    "note1": n_snow,
                    "note2": n_unique,
                    "total_compat": 27,
                    "rank_name": "良",
                    "disambig_tag_1": "雪原3★",
                    "disambig_tag_2": "",
                }
            ],
        }
        mk = na.format_character_note_advice_hud_markup(adv_dup)
        self.assertIn("·雪原3★", mk)
        row0 = adv_dup["pregame_card"]["rows"][0]
        self.assertEqual(row0["left_tag"], "雪原3★")
        self.assertEqual(row0["right_tag"], "")

        # #61: 定位不匹配器材摘要保留擅长属性字并标为 (弹·无技)，绝不显示 [白]
        import equipment_advisor as eq_adv
        import win_diegetic_hud as wdh

        summary = eq_adv.build_equip_hud_summary(1016)
        for item in summary.get("icon_items") or []:
            self.assertNotIn("[白]", str(item.get("label") or ""))
            if not item.get("active", True) and not item.get("is_borrow", False):
                self.assertIn("无技", str(item.get("label") or ""))

        card_for_render = dict(adv_dup["pregame_card"])
        card_for_render["equip_items"] = [
            {"id": 36004, "name": "瓶中青芽", "pref": "弹跳", "icon_path": "", "active": False, "is_borrow": False}
        ]
        rgba = wdh.render_pregame_card_rgba(card_for_render, dpi_scale=1.0)
        self.assertIsNotNone(rgba)


if __name__ == "__main__":
    unittest.main()
