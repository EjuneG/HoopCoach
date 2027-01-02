/**
 * HoopCoach Edge Relay — Cloudflare Worker (Zero-Dependency ESM)
 *
 * 功能：
 * 1. `POST /` | `POST /api/feedback`：客户端免登一键提交脱敏 Bug / 改进建议，支持短窗防连点去重与可选附带截图盲存，自动创建 GitHub Issue；
 * 2. `GET /api/feedback-img/<token>.(jpg|png)`：公开只读返回反馈附带临时截图（30 天自动过期清理）；
 * 3. `GET /manifest.json`：边缘缓存加速转发 GitHub Release `manifest.json`，顺带按当日盐值哈希记录客户端去重日活（不存 IP、零客户端 ID）；
 * 4. `POST /pv`：官网零 Cookie 访客与下载点击计数（仅记录当日不可逆哈希与来源域名，不存 IP）；
 * 5. `GET /stats`：仅作者凭 `STATS_KEY` 查询的聚合报表接口（软件 DAU/版本分布 + 官网 UV/PV/下载点击/来源）；
 * 6. `GET/PUT /api/sync`：零知识端到端加密多端云漫游盲存接口（128 KB 上限、IP 限流与版本号乐观锁）；
 * 7. `GET /api/dict/overlay.json`、`POST /api/dict/observe`、`GET /api/dict/candidates`、`PUT /api/dict/overlay`：玩家共享匿名词典与暗改雷达接口。
 *
 * 需要在 Cloudflare Worker -> Settings -> Variables and Secrets 中配置：
 * - GitHub 鉴权（二选一，优先使用 GitHub App Bot 身份发帖，显示为 `<app>[bot]`）：
 *   1) GitHub App（推荐，带官方 [bot] 徽章、不挂个人账号）：
 *      - GITHUB_APP_ID              (Text/Secret): GitHub App ID
 *      - GITHUB_APP_INSTALLATION_ID (Text/Secret): 安装到目标仓库后的 Installation ID
 *      - GITHUB_APP_PRIVATE_KEY     (Secret)     : GitHub App RSA 私钥 PEM（自动兼容 PKCS#1 与 PKCS#8）
 *   2) Fine-grained PAT（向后兼容回退）：
 *      - GITHUB_TOKEN               (Secret)     : 仅授予目标仓库 Issues: Read and write 权限
 * - GITHUB_REPO  (Text)  : 目标公开仓库，如 "EjuneG/HoopCoach"
 * - APP_KEY      (Text, 可选): 若配置，则校验反馈请求头 X-App-Key 防止无关扫描
 * - STATS_KEY    (Secret, 可选): 保护 GET /stats 接口的管理员密钥
 * - STATS_SALT   (Secret, 可选): 参与当日去重哈希的私有盐值（不配置时自动回退内置默认盐）
 * - STATS_DB     (D1 Binding, 可选): 绑定的 Cloudflare D1 数据库（未绑定时所有接口照常工作，仅跳过统计）
 */

const MAX_PAYLOAD_BYTES = 420 * 1024;
const MAX_FEEDBACK_IMAGE_BYTES = 220 * 1024;
const MAX_PV_BYTES = 2 * 1024;
const MAX_SYNC_PAYLOAD_BYTES = 128 * 1024;
const MAX_SYNC_BODY_BYTES = 144 * 1024;
const MAX_DICT_OBSERVE_BODY_BYTES = 16 * 1024;
const MAX_DICT_OBSERVE_ITEMS = 10;
const MAX_DICT_ITEM_PAYLOAD_BYTES = 2048;
const MAX_DICT_OVERLAY_BODY_BYTES = 256 * 1024;
const MAX_BODY_CHARS = 58000;
const RATE_WINDOW_MS = 60 * 1000;
const RATE_MAX_REQ = 5;
const PV_RATE_MAX_REQ = 30;
const SYNC_RATE_MAX_REQ = 30;
const DICT_OBSERVE_RATE_MAX_REQ = 20;
const MANIFEST_CACHE_TTL_SEC = 180;
const DICT_OVERLAY_CACHE_TTL_SEC = 300;
const VISITOR_RETENTION_DAYS = 90;
const SYNC_SLOT_RETENTION_DAYS = 180;
const FEEDBACK_IMAGE_RETENTION_DAYS = 30;
const DICT_OBS_RETENTION_DAYS = 60;
const FEEDBACK_IMAGE_CACHE_TTL_SEC = 86400;
const SYNC_PRUNE_INTERVAL_MS = 6 * 3600 * 1000;
const FEEDBACK_DEDUP_WINDOW_MS = 120 * 1000;
const FEEDBACK_DEDUP_MAX_ENTRIES = 500;
const DICT_OVERLAY_CACHE_URL = "https://hoopcoach-cache.internal/api/dict/overlay.json";
const DEFAULT_MIN_CLIENT_VERSION = "0.32.0";

const SLOT_ID_RE = /^[0-9a-f]{64}$/;
const FEEDBACK_IMAGE_TOKEN_RE = /^[0-9a-f]{32}$/;
const FEEDBACK_IMAGE_ROUTE_RE = /^\/api\/feedback-img\/([^/]+)\.(jpg|png)$/;
const DATA_IMAGE_URI_PREFIX_RE = /^data:image\/[a-zA-Z0-9.+-]+;base64,/i;
const STRICT_BASE64_RE = /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=|[A-Za-z0-9+/]{4})$/;
const APP_VERSION_RE = /^v?([0-9]{1,2}\.[0-9]{1,3}\.[0-9]{1,3}(?:[-+][A-Za-z0-9._-]{1,24})?)$/;
const DICT_VERSION_RE = /^[A-Za-z0-9._-]{1,32}$/;
const DEVICE_HASH_RE = /^[0-9a-f]{16}$/;
const OBS_KEY_RE = /^(?:store|gasha|event|state|equip|wish|skill|unknown):[a-z0-9_]{1,16}:[0-9]{1,12}(?:_[0-9]{1,12})?$/;
const SIG_STR_RE = /^[A-Za-z0-9+/=._:-]{0,256}$/;
const NUMERIC_ID_RE = /^[1-9][0-9]{0,8}$/;
const BLIZZARD_GASHA_KEY_RE = /^3[0-9]{4}$/;
const CANDIDATES_KIND_RE = /^[a-z0-9_]{1,32}$/;

const OBSERVE_TOP_KEYS = new Set(["schema", "app_version", "dict_version", "device_hash", "items"]);
const OBSERVE_ITEM_KEYS = new Set([
  "obs_key",
  "obs_kind",
  "chapter_family",
  "clean_grade",
  "conflict_local",
  "payload",
]);
const OBSERVE_KINDS = new Set([
  "unknown_id",
  "store_diff",
  "store_ocr",
  "gasha_ocr",
  "gasha_diff",
  "gasha_card",
  "event_branch_diff",
  "wish_task_obs",
  "skill_choice",
]);
const CHAPTER_FAMILIES = new Set(["blizzard", "ch5", "other"]);
const CLEAN_GRADES = new Set(["gold", "silver", "info_only"]);
const OBSERVE_STAT_DELTA_KEYS = new Set(["101", "102", "103", "104", "105", "106"]);
const OBSERVE_MAP_KEYS = new Set([
  "stat_deltas",
  "prop_deltas",
  "prop_max_deltas",
  "reward_prop_deltas",
  "reward_prop_max_deltas",
]);
const OBSERVE_INT_ARRAY_KEYS = new Set([
  "states_added",
  "trans_id_list",
  "reward_states_added",
  "cand_skill_ids",
  "cand_mismatch_ids",
  "cand_warn_ids",
]);
const OBSERVE_STATS_LIST_KEYS = new Set(["stats"]);
const OBSERVE_BOOL_KEYS = new Set([
  "price_clean",
  "known_probabilistic",
  "is_probabilistic",
  "uses_store_ppa",
  "clean_stat",
  "clean_ps",
  "has_cashback",
  "has_ponto",
  "rec_one_stat",
  "rec_two_stats",
  "drain_all_ps",
  "no_drain_ps",
  "atomic_clean",
  "is_override",
]);
const OBSERVE_INT_KEYS = new Set([
  "item_id",
  "cfg_id",
  "entity_id",
  "round",
  "price",
  "price_paid",
  "orig_price",
  "gold_delta",
  "gold_gain",
  "ps_delta",
  "ps_before",
  "ps_after",
  "ps_cap",
  "max_ps_delta",
  "ps",
  "max_ps",
  "ppa_bucket",
  "ppa_pct",
  "eff66_s2",
  "mult_num",
  "mult_den",
  "base_lo",
  "base_hi",
  "gain",
  "per_stat_gain",
  "gain_min",
  "gain_max",
  "stat",
  "per_stat",
  "ps_gain",
  "ps_cap_delta",
  "extra_gold",
  "instant_gold",
  "train_ps_cost_pct",
  "train_ps_cost_turns",
  "sure_success_days",
  "gasha_high_tier_prob_pct",
  "gasha_price_add",
  "inferred_stat",
  "inferred_per_stat_lo",
  "inferred_per_stat_hi",
  "inferred_ps_lo",
  "inferred_ps_hi",
  "mates",
  "base_cfg_id",
  "upgrade_tier",
  "main_char_id",
  "event_id",
  "branch_idx",
  "task_cfg_id",
  "progress_before",
  "progress_after",
  "left_round",
  "inferred_stat_id",
  "reward_ps_delta",
  "reward_gold_delta",
  "picked_skill_id",
  "picked_rank",
  "top1_skill_id",
]);
const SKILL_CHOICE_MODES = new Set(["score", "combat"]);
const SKILL_CHOICE_STYLE_KEYS = new Set(["best", "second", "mismatch", "warn", "dup", "unknown"]);
const OBSERVE_ENTITY_KINDS = new Set(["event", "state", "equip"]);
const WISH_TASK_KINDS = new Set([
  "gold_hold",
  "stat_gain",
  "train_count",
  "shop_buy",
  "gasha_buy",
  "teammate_count",
  "custom",
]);
const WISH_TASK_OBS_INFERRED_KINDS = new Set([...WISH_TASK_KINDS, "unknown"]);
const WISH_TASK_OBS_PHASES = new Set(["progress", "completed", "failed"]);
const OBSERVE_FREE_TEXT_KEYS = new Set(["local_conflict_reason", "name", "title", "reason"]);
const OBSERVE_PAYLOAD_ALLOWED_KEYS = new Set([
  ...OBSERVE_MAP_KEYS,
  ...OBSERVE_INT_ARRAY_KEYS,
  ...OBSERVE_STATS_LIST_KEYS,
  ...OBSERVE_BOOL_KEYS,
  ...OBSERVE_INT_KEYS,
  "confidence",
  "local_expected",
  "entity_kind",
  "cat",
  "mode",
  "inferred_mode",
  "tier_color",
  "card_title",
  "card_desc",
  "event_name",
  "obs_phase",
  "inferred_kind",
  "skill_mode",
  "picked_style_key",
  "top1_style_key",
  ...OBSERVE_FREE_TEXT_KEYS,
]);
const DICT_SENSITIVE_PATTERNS = [
  /[A-Za-z]:(?:\\+|\/+)Users(?:\\+|\/+)/i,
  /\/(?:home|Users)\//,
  /authorization\s*:/i,
  /\bBearer\s+\S{6,}/i,
  /\bob_\d+/i,
  /\bwx_[A-Za-z0-9_-]+/i,
  /\bgh[pousr]_\S+/,
  /\bgithub_pat_\S+/,
  /\bsk-[A-Za-z0-9_\-]{8,}/,
  /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/,
  /(?:https?:\/\/|www\.)/i,
  /(?:^|[^\d])1[3-9]\d{9}(?:[^\d]|$)/,
  /(?:^|[^\d])\d{9,12}(?:[^\d]|$)/,
];
const CARD_TEXT_CHAT_DENY_PATTERNS = [
  /\d{1,2}:\d{2}/,
  /@/,
  /[!?！？。.]{3,}/,
  /^\s*(?!(?:效果|条件|说明|强化|增强|超增强)\s*[:：])\S{1,16}\s*[:：]/,
];
const CARD_TITLE_CHAT_COLON_RE = /[:：]/;
const EVENT_NAME_ALLOWED_CHARS_RE = /^[\u4e00-\u9fffA-Za-z0-9 \-_·・,，、.。!！?？~～+＋()（）「」『』《》【】]+$/;
const CARD_DESC_ALLOWED_CHARS_RE = /^[\u4e00-\u9fffA-Za-z0-9\s+\-%~～·.,，。()（）\[\]【】/:：、]+$/;
const CARD_DESC_GAME_ANCHOR_WORDS = [
  "属性",
  "精力",
  "体力",
  "金币",
  "零用钱",
  "训练",
  "推荐",
  "随机",
  "体能",
  "弹跳",
  "防守",
  "投射",
  "运控",
  "意识",
  "上限",
  "提升",
  "恢复",
  "获得",
  "消耗",
  "小游戏",
  "商店",
  "扭蛋",
  "成功率",
  "必定",
  "失败",
  "回合",
  "天",
  "周",
  "设施",
  "等级",
  "概率",
  "价格",
  "额外",
];
const OVERLAY_PUT_KEYS = new Set([
  "schema",
  "dict_version",
  "ingest_enabled",
  "min_client_version",
  "notes",
  "sig",
  "store_items",
  "blizzard_gashapon",
  "gasha_specs",
  "event_choices",
  "wish_tasks",
  "wish_guides",
  "skill_overrides",
  "verified_overrides",
  "sha256",
  "published_at",
]);
const OVERLAY_SET_INGEST_KEYS = new Set([
  "action",
  "ingest_enabled",
  "dict_version",
  "notes",
  "min_client_version",
]);
const OVERLAY_STORE_BUCKETS = new Set(["blizzard", "ch5", "other"]);
const OVERLAY_VERIFIED_OVERRIDE_CHAPTERS = new Set(["blizzard", "ch5"]);
const OVERLAY_STORE_ITEM_KEYS = new Set([
  "name",
  "cat",
  "orig_price",
  "ps",
  "max_ps",
  "ps_cap_delta",
  "gain",
  "gain_min",
  "gain_max",
  "mode",
  "stat",
  "per_stat",
  "ppa_bucket",
  "uses_store_ppa",
  "is_probabilistic",
  "tier",
  "desc",
]);
const OVERLAY_STORE_CATS = new Set([
  "stamina",
  "stat",
  "gold",
  "skill",
  "special",
  "buff",
  "note",
  "other",
]);
const OVERLAY_STORE_MODES = new Set([
  "",
  "single",
  "all_6",
  "all_5",
  "random_1",
  "random_2",
  "random_3",
  "multi",
  "random",
]);
const OVERLAY_STORE_TIERS = new Set(["", "T0", "T1", "T2", "T3"]);
const OVERLAY_TIER_COLORS = new Set(["", "white", "blue", "purple", "gold", "rainbow"]);
const OVERLAY_GASHA_ITEM_KEYS = new Set([
  "base_cfg_id",
  "upgrade_tier",
  "name",
  "tier_color",
  "notes",
]);
const OVERLAY_GASHA_SPEC_KEYS = new Set([
  "name",
  "short",
  "tier_color",
  "orig_price",
  "upgrade_tier",
  "ppa_bucket",
  "stat",
  "stats",
  "per_stat_gain",
  "gain_min",
  "gain_max",
  "rec_one_stat",
  "rec_two_stats",
  "ps_gain",
  "ps_cap_delta",
  "drain_all_ps",
  "no_drain_ps",
  "extra_gold",
  "instant_gold",
  "train_ps_cost_pct",
  "train_ps_cost_turns",
  "sure_success_days",
  "gasha_high_tier_prob_pct",
  "gasha_price_add",
  "provisional",
  "notes",
]);
const OVERLAY_EVENT_CHOICE_KEYS = new Set(["name", "branches"]);
const OVERLAY_EVENT_BRANCH_KEYS = new Set(["ps", "coins", "props", "max_props", "label"]);
const OVERLAY_WISH_TASK_KEYS = new Set([
  "char_id",
  "name",
  "kind",
  "target",
  "stat_id",
  "reward_ev",
  "reward_mode",
  "short",
]);
const OVERLAY_WISH_GUIDE_KEYS = new Set(["wish_name", "headline", "short", "trigger_views"]);
const OVERLAY_SKILL_OVERRIDE_KEYS = new Set([
  "name",
  "rarity",
  "quality",
  "role_tag",
  "desc",
  "short_desc",
  "is_action_card",
  "card_style",
  "preferred_style",
  "preferred_roles",
  "required_positions",
  "bonus_positions",
  "preferred_attrs",
  "action_attr_weights",
  "skill_trigger_domain",
  "stance_zone",
  "shot_actions",
  "rank",
  "pt_cost",
  "disable_mismatch",
  "notes",
]);
const OVERLAY_SKILL_RARITIES = new Set(["彩", "金", "蓝", "银", "白"]);
const OVERLAY_SKILL_ROLE_TAGS = new Set(["通用", "得分手", "组织者", "防守者", "篮板手"]);
const OVERLAY_SKILL_DUTY_ROLES = new Set(["得分手", "组织者", "防守者", "篮板手"]);
const OVERLAY_SKILL_STYLES = new Set(["", "速度", "力量", "技巧"]);
const OVERLAY_SKILL_POSITIONS = new Set(["PG", "SG", "SF", "PF", "C"]);
const OVERLAY_SKILL_ATTRS = new Set(["投射", "弹跳", "防守", "体能", "运控", "意识"]);
const OVERLAY_SKILL_DOMAINS = new Set(["", "stance_zone", "shot_action", "defense_action", "defense_counter"]);
const OVERLAY_SKILL_STANCE_ZONES = new Set(["", "near", "mid", "far"]);
const OVERLAY_SKILL_SHOT_ACTIONS = new Set(["dunk", "layup", "mid_shot", "three", "drive"]);
const OVERLAY_VERIFIED_OVERRIDE_BUCKETS = new Set([
  "store_items",
  "gasha_specs",
  "event_choices",
  "wish_tasks",
]);
const MAX_OVERLAY_EVENT_CHOICES = 500;
const MAX_OVERLAY_WISH_TASKS = 300;
const MAX_OVERLAY_WISH_GUIDES = 200;
const MAX_OVERLAY_SKILL_OVERRIDES = 300;
const MAX_OVERLAY_VERIFIED_OVERRIDES_PER_BUCKET = 100;

const DEFAULT_SITE_ORIGINS = [
  "https://ejuneg.github.io",
];

const ipBuckets = new Map();
const pvIpBuckets = new Map();
const syncIpBuckets = new Map();
const dictObserveIpBuckets = new Map();
const feedbackDedupCache = new Map();
const feedbackInFlight = new Map();
let lastSyncPruneMs = 0;

// GitHub App Installation Token 内存缓存（按 appId:installationId 索引，提前 120 秒刷新）
const githubAppTokenCache = new Map();
const GITHUB_APP_TOKEN_REFRESH_MARGIN_MS = 120 * 1000;
const PKCS8_RSA_ALGO_HEADER = new Uint8Array([
  0x02, 0x01, 0x00, // INTEGER 0 (version)
  0x30, 0x0d, // SEQUENCE (AlgorithmIdentifier)
  0x06, 0x09, 0x2a, 0x86, 0x48, 0x86, 0xf7, 0x0d, 0x01, 0x01, 0x01, // OID 1.2.840.113549.1.1.1 (rsaEncryption)
  0x05, 0x00, // NULL
]);

const CATEGORY_META = {
  new_season: { prefix: "[新剧本]", label: "❄️ 新剧本适配", ghLabels: ["bug", "new-season", "from-app"] },
  badge_offset: { prefix: "[角标偏移]", label: "📐 角标没出/偏了", ghLabels: ["bug", "ui", "from-app"] },
  advice: { prefix: "[策略建议]", label: "🧮 建议算得怪", ghLabels: ["enhancement", "from-app"] },
  recognition: { prefix: "[识别异常]", label: "🃏 识别/战绩异常", ghLabels: ["bug", "from-app"] },
  feature: { prefix: "[建议]", label: "💡 点子/许愿", ghLabels: ["enhancement", "from-app"] },
  bug: { prefix: "[Bug]", label: "🐛 Bug 反馈", ghLabels: ["bug", "from-app"] },
  crash: { prefix: "[自动报错]", label: "🚨 程序异常自动上报", ghLabels: ["bug", "auto-report", "from-app"] },
};

const SOURCE_LABELS = {
  desktop: "桌面客户端一键直投",
  dashboard: "作战室网页一键直投",
  bootstrap: "启动器异常上报",
};

function corsHeaders() {
  return {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, PUT, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, X-App-Key, X-Stats-Key, Authorization, If-None-Match",
  };
}

function jsonResp(data, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      ...corsHeaders(),
      ...extraHeaders,
    },
  });
}

function sanitizeText(text) {
  if (!text) return "";
  let out = String(text);
  out = out.replace(/([A-Za-z]:\\Users\\)([^\\/\r\n"'<>]+)/gi, "$1<USER>");
  out = out.replace(/([A-Za-z]:\/Users\/)([^\\/\r\n"'<>]+)/gi, "$1<USER>");
  out = out.replace(/(\/home\/)([^/\r\n"'<>:\s]+)/g, "$1<USER>");
  out = out.replace(/(\/Users\/)([^/\r\n"'<>:\s]+)/g, "$1<USER>");
  out = out.replace(/\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{12,}\b/g, "<REDACTED_TOKEN>");
  out = out.replace(/\bgithub_pat_[A-Za-z0-9_]{20,}\b/g, "<REDACTED_TOKEN>");
  out = out.replace(/\bsk-[A-Za-z0-9_\-]{16,}\b/g, "<REDACTED_KEY>");
  out = out.replace(/(Bearer\s+)[A-Za-z0-9._\-]{16,}/gi, "$1<REDACTED>");
  out = out.replace(/\bob_[A-Za-z0-9_.\-]{4,64}\b/g, "ob_<UID>");
  out = out.replace(/\bv_nick_[0-9a-fA-F]{6,}\b/g, "v_nick_<REDACTED>");
  out = out.replace(
    /((?:\\?["'])?(?:passphrase|account_uid_override|account_uid|auth_token|api_key|x-api-key|crowd_dict_install_salt|feedback_app_key|role_name|friend_name|nick_name|nickname)(?:\\?["'])?\s*[:=]\s*\\?["'])([^"'\\\r\n]+)(\\?["'])/gi,
    "$1<REDACTED_SECRET>$3"
  );
  out = out.replace(
    /((?:\\?["'])?(?:passphrase|account_uid_override|account_uid|auth_token|api_key|x-api-key|crowd_dict_install_salt|feedback_app_key|role_name|friend_name|nick_name|nickname)(?:\\?["'])?\s*[:=]\s*)([^\s"'\\\r\n,}]+)/gi,
    "$1<REDACTED_SECRET>"
  );
  return out;
}

function clipText(val, maxLen) {
  const s = sanitizeText(val == null ? "" : String(val)).trim();
  if (s.length <= maxLen) return s;
  return `${s.slice(0, maxLen)}\n... (truncated ${s.length - maxLen} chars)`;
}

function checkRateLimitBucket(buckets, ip, maxReq) {
  const now = Date.now();
  const key = ip || "unknown";
  let arr = buckets.get(key) || [];
  arr = arr.filter((ts) => now - ts < RATE_WINDOW_MS);
  if (arr.length >= maxReq) {
    buckets.set(key, arr);
    return false;
  }
  arr.push(now);
  buckets.set(key, arr);
  if (buckets.size > 800) {
    for (const [k, v] of buckets.entries()) {
      if (!v.length || now - v[v.length - 1] > RATE_WINDOW_MS) {
        buckets.delete(k);
      }
    }
  }
  return true;
}

function checkRateLimit(ip) {
  return checkRateLimitBucket(ipBuckets, ip, RATE_MAX_REQ);
}

/**
 * 返回北京时间（UTC+8）日期串 YYYY-MM-DD。
 */
export function getBeijingDay(nowMs = Date.now()) {
  const shifted = new Date(nowMs + 8 * 3600 * 1000);
  return shifted.toISOString().slice(0, 10);
}

/**
 * 从标准 User-Agent 提取 HoopCoach 客户端版本号。
 * 仅识别 `HoopCoach-Updater/<ver>`，其余浏览器/爬虫返回 null（不计入软件 DAU）。
 */
export function parseClientVersion(userAgent) {
  const ua = String(userAgent || "").trim();
  const m = ua.match(/^HoopCoach-Updater\/([A-Za-z0-9._\-]{1,32})\b/i);
  if (!m) return null;
  const ver = m[1];
  if (ver === "1.0") return "legacy";
  return ver;
}

/**
 * 规范化官网来源域名，绝不保存完整路径或查询参数。
 */
export function normalizeRefHost(rawRef) {
  const s = String(rawRef || "").trim().toLowerCase();
  if (!s || s === "direct") return "direct";
  let host = s;
  try {
    if (s.includes("://")) {
      host = new URL(s).hostname.toLowerCase();
    }
  } catch {
    host = s.split("/")[0];
  }
  host = host.replace(/[^a-z0-9.\-]/g, "").slice(0, 64);
  if (!host || host === "ejuneg.github.io" || host === "localhost" || host === "127.0.0.1") {
    return "direct";
  }
  return host;
}

/**
 * 计算不可逆当日访客哈希：SHA-256(salt + ":" + scope + ":" + day + ":" + ip) 前 24 位 hex。
 * 原始 IP 绝不落盘，跨天因 day 变化自动无法关联。
 */
export async function computeDailyHash(ip, day, scope, salt = "") {
  const cleanIp = String(ip || "unknown").trim() || "unknown";
  const secretSalt = String(salt || "hoopcoach-anon-daily-v1").trim() || "hoopcoach-anon-daily-v1";
  const input = `${secretSalt}:${scope}:${day}:${cleanIp}`;
  const bytes = new TextEncoder().encode(input);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  const hex = Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
  return hex.slice(0, 24);
}

function logWorkerError(event, err, extra = {}) {
  try {
    console.error(
      JSON.stringify({
        event,
        error: sanitizeText(err && err.message ? err.message : String(err || "unknown")),
        ...extra,
      })
    );
  } catch {
    // 忽略日志序列化失败，避免影响主响应
  }
}

function timingSafeEqual(a, b) {
  const sa = String(a || "");
  const sb = String(b || "");
  if (!sa || sa.length !== sb.length) return false;
  let diff = 0;
  for (let i = 0; i < sa.length; i++) {
    diff |= sa.charCodeAt(i) ^ sb.charCodeAt(i);
  }
  return diff === 0;
}

function getClientIp(request) {
  const cfIp = (request.headers.get("CF-Connecting-IP") || "").trim();
  if (cfIp) return cfIp;
  const xff = (request.headers.get("X-Forwarded-For") || "").split(",")[0].trim();
  return xff || "unknown";
}

function isAllowedSiteOrigin(request, env) {
  const origin = (request.headers.get("Origin") || "").trim().toLowerCase();
  if (!origin) return false;
  const extra = String(env.ALLOWED_SITE_ORIGINS || "")
    .split(",")
    .map((s) => s.trim().toLowerCase())
    .filter(Boolean);
  const allowed = new Set([...DEFAULT_SITE_ORIGINS, ...extra]);
  return allowed.has(origin);
}

async function recordAppCheck(env, clientIp, version, nowMs = Date.now()) {
  if (!env || !env.STATS_DB || !version) return;
  try {
    const day = getBeijingDay(nowMs);
    const visitorHash = await computeDailyHash(clientIp, day, "app", env.STATS_SALT);
    await env.STATS_DB.prepare(
      "INSERT INTO app_daily_visitors (day, visitor_hash, version, checks) VALUES (?1, ?2, ?3, 1) " +
        "ON CONFLICT(day, visitor_hash) DO UPDATE SET version = excluded.version, checks = checks + 1"
    )
      .bind(day, visitorHash, version)
      .run();
  } catch (err) {
    // 统计写入失败绝不影响更新清单正常返回
    logWorkerError("record_app_check_failed", err);
  }
}

async function recordSiteEvent(env, clientIp, eventType, detail, nowMs = Date.now()) {
  if (!env || !env.STATS_DB) return;
  try {
    const day = getBeijingDay(nowMs);
    const visitorHash = await computeDailyHash(clientIp, day, "site", env.STATS_SALT);
    if (eventType === "download") {
      const target = detail === "mirror" ? "dl:mirror" : "dl:direct";
      await env.STATS_DB.batch([
        env.STATS_DB.prepare(
          "INSERT INTO site_daily_visitors (day, visitor_hash, views, downloads) VALUES (?1, ?2, 0, 1) " +
            "ON CONFLICT(day, visitor_hash) DO UPDATE SET downloads = downloads + 1"
        ).bind(day, visitorHash),
        env.STATS_DB.prepare(
          "INSERT INTO site_daily_events (day, event_key, count) VALUES (?1, ?2, 1) " +
            "ON CONFLICT(day, event_key) DO UPDATE SET count = count + 1"
        ).bind(day, target),
      ]);
      return;
    }

    const refKey = `ref:${normalizeRefHost(detail)}`;
    await env.STATS_DB.batch([
      env.STATS_DB.prepare(
        "INSERT INTO site_daily_visitors (day, visitor_hash, views, downloads) VALUES (?1, ?2, 1, 0) " +
          "ON CONFLICT(day, visitor_hash) DO UPDATE SET views = views + 1"
      ).bind(day, visitorHash),
      env.STATS_DB.prepare(
        "INSERT INTO site_daily_events (day, event_key, count) VALUES (?1, ?2, 1) " +
          "ON CONFLICT(day, event_key) DO UPDATE SET count = count + 1"
      ).bind(day, refKey),
    ]);
  } catch (err) {
    // 统计写入失败静默忽略
    logWorkerError("record_site_event_failed", err);
  }
}

async function fetchUpstreamManifest(repo) {
  const upstreamUrl = `https://github.com/${repo}/releases/latest/download/manifest.json`;
  const resp = await fetch(upstreamUrl, {
    method: "GET",
    redirect: "follow",
    headers: {
      "User-Agent": "HoopCoach-Manifest-Relay/1.0",
      Accept: "application/json, */*",
    },
  });
  if (!resp.ok) {
    return null;
  }
  const text = await resp.text();
  // 校验上游确为合法 JSON 对象，避免把错误 HTML 页缓存下来
  let parsed;
  try {
    parsed = JSON.parse(text);
  } catch {
    return null;
  }
  if (!parsed || typeof parsed !== "object" || !parsed.version) {
    return null;
  }
  return text;
}

async function handleManifestRequest(request, env, ctx) {
  const repo = (env.GITHUB_REPO || "").trim().replace(/^\/+|\/+$/g, "");
  if (!/^[A-Za-z0-9_.\-]+\/[A-Za-z0-9_.\-]+$/.test(repo)) {
    return jsonResp({ ok: false, error: "服务端未配置合法的 GITHUB_REPO" }, 500);
  }

  // 仅当请求来自 HoopCoach 客户端更新器时记入匿名日活（过滤普通浏览器与扫描器）
  const clientVer = parseClientVersion(request.headers.get("User-Agent"));
  if (clientVer && env.STATS_DB) {
    const clientIp = getClientIp(request);
    const task = recordAppCheck(env, clientIp, clientVer);
    if (ctx && typeof ctx.waitUntil === "function") {
      ctx.waitUntil(task);
    } else {
      await task;
    }
  }

  // 使用 Workers 边缘缓存（TTL 180s），极速响应且保护 GitHub 不受高频回源压力
  const cache = typeof caches !== "undefined" ? caches.default : null;
  const cacheKey = new Request(`https://hoopcoach-cache.internal/${repo}/manifest.json`, {
    method: "GET",
  });

  if (cache) {
    try {
      const hit = await cache.match(cacheKey);
      if (hit) {
        const body = await hit.text();
        return new Response(body, {
          status: 200,
          headers: {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
            "X-HoopCoach-Cache": "HIT",
            ...corsHeaders(),
          },
        });
      }
    } catch (err) {
      // 缓存不可用时直接回源
      logWorkerError("manifest_cache_read_failed", err);
    }
  }

  const manifestText = await fetchUpstreamManifest(repo);
  if (!manifestText) {
    return jsonResp({ ok: false, error: "无法从上游仓库获取有效 manifest.json" }, 502);
  }

  if (cache) {
    const toStore = new Response(manifestText, {
      status: 200,
      headers: {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": `public, max-age=${MANIFEST_CACHE_TTL_SEC}`,
      },
    });
    const putTask = cache.put(cacheKey, toStore).catch(() => {});
    if (ctx && typeof ctx.waitUntil === "function") {
      ctx.waitUntil(putTask);
    } else {
      await putTask;
    }
  }

  return new Response(manifestText, {
    status: 200,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      "X-HoopCoach-Cache": "MISS",
      ...corsHeaders(),
    },
  });
}

async function handleSitePvRequest(request, env, ctx) {
  if (!isAllowedSiteOrigin(request, env)) {
    return new Response(null, { status: 204, headers: corsHeaders() });
  }
  const clientIp = getClientIp(request);
  if (!checkRateLimitBucket(pvIpBuckets, clientIp, PV_RATE_MAX_REQ)) {
    return new Response(null, { status: 204, headers: corsHeaders() });
  }

  let payload = {};
  try {
    const txt = await request.text();
    if (txt && new TextEncoder().encode(txt).byteLength <= MAX_PV_BYTES) {
      const parsed = JSON.parse(txt);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        payload = parsed;
      }
    }
  } catch {
    payload = {};
  }

  const eventType = payload.event === "download" ? "download" : "view";
  const detail = eventType === "download" ? String(payload.target || "direct") : String(payload.ref || "direct");

  if (env.STATS_DB) {
    const task = recordSiteEvent(env, clientIp, eventType, detail);
    if (ctx && typeof ctx.waitUntil === "function") {
      ctx.waitUntil(task);
    } else {
      await task;
    }
  }

  return new Response(null, { status: 204, headers: corsHeaders() });
}

async function handleStatsRequest(request, env, ctx) {
  const expectedKey = (env.STATS_KEY || "").trim();
  if (!expectedKey) {
    return jsonResp({ ok: false, error: "服务端尚未配置 STATS_KEY Secret" }, 503);
  }
  const headerKey = (request.headers.get("X-Stats-Key") || "").trim();
  const authHdr = (request.headers.get("Authorization") || "").trim();
  const bearerKey = authHdr.toLowerCase().startsWith("bearer ") ? authHdr.slice(7).trim() : "";
  const gotKey = headerKey || bearerKey;
  if (!timingSafeEqual(gotKey, expectedKey)) {
    return jsonResp({ ok: false, error: "Unauthorized" }, 403);
  }
  if (!env.STATS_DB) {
    return jsonResp({ ok: false, error: "服务端尚未绑定 STATS_DB (D1 数据库)" }, 503);
  }

  const url = new URL(request.url);
  const rawDays = Number(url.searchParams.get("days") || "14");
  const days = Math.max(1, Math.min(90, Number.isFinite(rawDays) ? Math.floor(rawDays) : 14));

  const nowMs = Date.now();
  const today = getBeijingDay(nowMs);
  const startDay = getBeijingDay(nowMs - (days - 1) * 86400 * 1000);
  const pruneBefore = getBeijingDay(nowMs - VISITOR_RETENTION_DAYS * 86400 * 1000);
  const syncPruneBefore = new Date(nowMs - SYNC_SLOT_RETENTION_DAYS * 86400 * 1000).toISOString();
  const feedbackImagePruneBefore = new Date(
    nowMs - FEEDBACK_IMAGE_RETENTION_DAYS * 86400 * 1000
  ).toISOString();

  // 顺手异步清理超过 90 天的临时哈希行、超过 180 天的陈旧云漫游槽位及超过 30 天的反馈临时截图
  const pruneTask = Promise.allSettled([
    env.STATS_DB.batch([
      env.STATS_DB.prepare("DELETE FROM app_daily_visitors WHERE day < ?1").bind(pruneBefore),
      env.STATS_DB.prepare("DELETE FROM site_daily_visitors WHERE day < ?1").bind(pruneBefore),
      env.STATS_DB.prepare("DELETE FROM sync_slots WHERE updated_at < ?1").bind(syncPruneBefore),
    ]).catch((err) => {
      logWorkerError("stats_prune_failed", err);
    }),
    env.STATS_DB.prepare("DELETE FROM feedback_images WHERE created_at < ?1")
      .bind(feedbackImagePruneBefore)
      .run()
      .catch((err) => {
        logWorkerError("stats_feedback_image_prune_failed", err);
      }),
  ]);
  if (ctx && typeof ctx.waitUntil === "function") {
    ctx.waitUntil(pruneTask);
  }

  let appDailyRes;
  let appVerRes;
  let siteDailyRes;
  let siteEventsRes;
  try {
    [appDailyRes, appVerRes, siteDailyRes, siteEventsRes] = await env.STATS_DB.batch([
      env.STATS_DB.prepare(
        "SELECT day, COUNT(*) AS dau, COALESCE(SUM(checks), 0) AS checks " +
          "FROM app_daily_visitors WHERE day >= ?1 GROUP BY day ORDER BY day DESC"
      ).bind(startDay),
      env.STATS_DB.prepare(
        "SELECT day, version, COUNT(*) AS users, COALESCE(SUM(checks), 0) AS checks " +
          "FROM app_daily_visitors WHERE day >= ?1 GROUP BY day, version ORDER BY day DESC, users DESC"
      ).bind(startDay),
      env.STATS_DB.prepare(
        "SELECT day, " +
          "SUM(CASE WHEN views > 0 THEN 1 ELSE 0 END) AS uv, " +
          "COALESCE(SUM(views), 0) AS pv, " +
          "SUM(CASE WHEN downloads > 0 THEN 1 ELSE 0 END) AS dl_users, " +
          "COALESCE(SUM(downloads), 0) AS dl_clicks " +
          "FROM site_daily_visitors WHERE day >= ?1 GROUP BY day ORDER BY day DESC"
      ).bind(startDay),
      env.STATS_DB.prepare(
        "SELECT day, event_key, count FROM site_daily_events WHERE day >= ?1 ORDER BY day DESC, count DESC"
      ).bind(startDay),
    ]);
  } catch (err) {
    logWorkerError("stats_query_failed", err);
    return jsonResp({ ok: false, error: "stats_query_error" }, 500, { "Cache-Control": "no-store" });
  }

  const appVersionsByDay = new Map();
  for (const row of appVerRes.results || []) {
    const arr = appVersionsByDay.get(row.day) || [];
    arr.push({
      version: row.version,
      users: Number(row.users || 0),
      checks: Number(row.checks || 0),
    });
    appVersionsByDay.set(row.day, arr);
  }

  const appDaily = (appDailyRes.results || []).map((r) => ({
    day: r.day,
    dau: Number(r.dau || 0),
    checks: Number(r.checks || 0),
    versions: appVersionsByDay.get(r.day) || [],
  }));

  const siteEventsByDay = new Map();
  const siteRefsTotal = new Map();
  const siteDlTotal = { direct: 0, mirror: 0 };
  for (const row of siteEventsRes.results || []) {
    const key = String(row.event_key || "");
    const cnt = Number(row.count || 0);
    const bucket = siteEventsByDay.get(row.day) || { refs: {}, downloads: { direct: 0, mirror: 0 } };
    if (key.startsWith("ref:")) {
      const host = key.slice(4);
      bucket.refs[host] = (bucket.refs[host] || 0) + cnt;
      siteRefsTotal.set(host, (siteRefsTotal.get(host) || 0) + cnt);
    } else if (key === "dl:direct") {
      bucket.downloads.direct += cnt;
      siteDlTotal.direct += cnt;
    } else if (key === "dl:mirror") {
      bucket.downloads.mirror += cnt;
      siteDlTotal.mirror += cnt;
    }
    siteEventsByDay.set(row.day, bucket);
  }

  const siteDaily = (siteDailyRes.results || []).map((r) => {
    const ev = siteEventsByDay.get(r.day) || { refs: {}, downloads: { direct: 0, mirror: 0 } };
    return {
      day: r.day,
      uv: Number(r.uv || 0),
      pv: Number(r.pv || 0),
      dl_users: Number(r.dl_users || 0),
      dl_clicks: Number(r.dl_clicks || 0),
      downloads: ev.downloads,
      refs: ev.refs,
    };
  });

  const todayApp = appDaily.find((d) => d.day === today) || { day: today, dau: 0, checks: 0, versions: [] };
  const todaySite = siteDaily.find((d) => d.day === today) || {
    day: today,
    uv: 0,
    pv: 0,
    dl_users: 0,
    dl_clicks: 0,
    downloads: { direct: 0, mirror: 0 },
    refs: {},
  };

  const topRefs = Array.from(siteRefsTotal.entries())
    .sort((a, b) => b[1] - a[1])
    .slice(0, 12)
    .map(([host, count]) => ({ host, count }));

  return jsonResp(
    {
      ok: true,
      timezone: "Asia/Shanghai",
      today,
      days,
      app: {
        today: todayApp,
        daily: appDaily,
      },
      site: {
        today: todaySite,
        daily: siteDaily,
        downloads_total: siteDlTotal,
        top_refs: topRefs,
      },
    },
    200,
    { "Cache-Control": "no-store" }
  );
}

export function deriveTitleFromDescription(description, maxLen = 36) {
  const sanitized = sanitizeText(description == null ? "" : String(description));
  const lines = sanitized.split(/\r?\n/);
  let firstLine = "";
  for (const line of lines) {
    const trimmed = line.trim();
    if (trimmed) {
      firstLine = trimmed;
      break;
    }
  }
  if (!firstLine) return "";
  const normalized = firstLine.replace(/\s+/g, " ").trim();
  const cleaned =
    normalized.replace(/^[\s\-*#•·,，.。:：;；!！?？]+|[\s,，.。:：;；!！?？]+$/g, "").trim() || normalized;
  const chars = Array.from(cleaned);
  if (chars.length <= maxLen) return cleaned;
  return chars.slice(0, maxLen).join("").trim();
}

function formatFeedbackSource(rawSource) {
  const key = String(rawSource || "").trim().toLowerCase();
  if (!key) return "客户端一键直投";
  if (Object.prototype.hasOwnProperty.call(SOURCE_LABELS, key)) {
    return SOURCE_LABELS[key];
  }
  const safe = sanitizeText(key).replace(/[^\w\-.:/]/g, "").slice(0, 32);
  return safe ? `客户端一键直投 · ${safe}` : "客户端一键直投";
}

function extractClientVersionFromUserAgent(userAgent) {
  const m = String(userAgent || "").match(/\bHoopCoach\/v?(\d+\.\d+\.\d+(?:[.-][0-9A-Za-z.]+)?)/i);
  return m ? `v${m[1]}` : "";
}

function buildIssueBody(payload, catMeta, { imageUrl = "", userAgent = "" } = {}) {
  const desc = clipText(payload.description, 4000) || "（未填写详细描述）";
  const envMd = clipText(payload.env_markdown, 4000);
  const stateSnap = clipText(payload.state_snapshot, 14000);
  const scanDiag = clipText(payload.scan_diag, 8500);
  let compactLog = clipText(payload.compact_log, 30000);
  const runtimeErr = clipText(payload.runtime_error, 6000);
  const contact = clipText(payload.reporter_note, 120);
  const sourceLabel = formatFeedbackSource(payload.source);
  const uaVersion = extractClientVersionFromUserAgent(userAgent);

  const sections = [
    `### 反馈类型\n${catMeta.label}（${sourceLabel}）`,
    `### 问题描述 / 复现步骤\n${desc}`,
  ];

  if (imageUrl) {
    sections.push(`### 玩家附带画面（30 天自动清理）\n![玩家附带画面](${imageUrl})`);
  }
  if (contact) {
    sections.push(`### 反馈人备注\n${contact}`);
  }
  if (envMd) {
    sections.push(`### 自动采集的脱敏环境信息\n${envMd}`);
  } else if (uaVersion) {
    sections.push(`### 客户端版本（请求头兜底）\n- 客户端版本：\`${uaVersion}\`（玩家未勾选附带完整诊断信息）`);
  }
  if (stateSnap) {
    sections.push(
      `<details>\n<summary>🧠 实时内存状态快照 (state_snapshot.json)</summary>\n\n\`\`\`json\n${stateSnap}\n\`\`\`\n</details>`
    );
  }
  if (scanDiag) {
    sections.push(
      `<details>\n<summary>🔍 扫描 / 资产池 / 词典脱敏体检 (scan_diag.json)</summary>\n\n\`\`\`json\n${scanDiag}\n\`\`\`\n</details>`
    );
  }
  if (runtimeErr) {
    sections.push(
      `<details>\n<summary>⚠️ 客户端运行异常日志 (runtime_error.log)</summary>\n\n\`\`\`text\n${runtimeErr}\n\`\`\`\n</details>`
    );
  }
  if (compactLog) {
    // 优先在精简日志块内按总预算优雅收窄（保留头 25% + 尾 75%），避免总正文截断破坏上方 JSON 与 <details> 闭合
    const prefixBody = sections.join("\n\n");
    const logWrapperOverhead = 140;
    const availForLog = MAX_BODY_CHARS - prefixBody.length - logWrapperOverhead;
    if (availForLog >= 1200 && compactLog.length > availForLog) {
      const headLen = Math.max(300, Math.floor(availForLog * 0.25));
      const tailLen = Math.max(600, availForLog - headLen - 80);
      const omitted = Math.max(1, compactLog.length - headLen - tailLen);
      compactLog = `${compactLog.slice(0, headLen)}\n... [Worker按总预算省略中间 ${omitted} 字符] ...\n${compactLog.slice(-tailLen)}`;
    }
    sections.push(
      `<details>\n<summary>📜 本局精简脱敏日志 (已剥离 Unity 堆栈)</summary>\n\n\`\`\`text\n${compactLog}\n\`\`\`\n</details>`
    );
  }

  let body = sections.join("\n\n") + "\n";
  if (body.length > MAX_BODY_CHARS) {
    body = `${body.slice(0, MAX_BODY_CHARS)}\n\n> ⚠️ 诊断附带内容已按上限自动截断。\n`;
  }
  return body;
}

function detectImageMagic(bytes) {
  if (!(bytes instanceof Uint8Array)) return null;
  if (bytes.length >= 3 && bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) {
    return { mime: "image/jpeg", ext: "jpg" };
  }
  if (
    bytes.length >= 4 &&
    bytes[0] === 0x89 &&
    bytes[1] === 0x50 &&
    bytes[2] === 0x4e &&
    bytes[3] === 0x47
  ) {
    return { mime: "image/png", ext: "png" };
  }
  return null;
}

function generateFeedbackImageToken() {
  const raw = new Uint8Array(16);
  crypto.getRandomValues(raw);
  return Array.from(raw)
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

async function storeFeedbackImageIfPresent(request, env, payload) {
  if (payload.screenshot_b64 == null) {
    return { imageUrl: "", token: "", skippedReason: "" };
  }
  if (typeof payload.screenshot_b64 !== "string") {
    return { imageUrl: "", token: "", skippedReason: "invalid_base64" };
  }
  const rawInput = payload.screenshot_b64.trim();
  if (!rawInput) {
    return { imageUrl: "", token: "", skippedReason: "" };
  }

  const rawMime = payload.screenshot_mime == null ? "" : String(payload.screenshot_mime).trim().toLowerCase();
  if (rawMime && rawMime !== "image/jpeg" && rawMime !== "image/png") {
    return { imageUrl: "", token: "", skippedReason: "unsupported_mime" };
  }

  if (!env || !env.STATS_DB) {
    return { imageUrl: "", token: "", skippedReason: "storage_unavailable" };
  }

  const stripped = rawInput.replace(DATA_IMAGE_URI_PREFIX_RE, "").replace(/\s+/g, "");
  if (!stripped || !isValidBase64(stripped)) {
    return { imageUrl: "", token: "", skippedReason: "invalid_base64" };
  }

  let bytes;
  try {
    bytes = base64ToBytes(stripped);
  } catch {
    return { imageUrl: "", token: "", skippedReason: "invalid_base64" };
  }
  if (!bytes.byteLength) {
    return { imageUrl: "", token: "", skippedReason: "invalid_base64" };
  }
  if (bytes.byteLength > MAX_FEEDBACK_IMAGE_BYTES) {
    return { imageUrl: "", token: "", skippedReason: "image_too_large" };
  }

  const detected = detectImageMagic(bytes);
  if (!detected) {
    return { imageUrl: "", token: "", skippedReason: "invalid_image_magic" };
  }

  const token = generateFeedbackImageToken();
  const createdAt = new Date().toISOString();
  try {
    await env.STATS_DB.prepare(
      "INSERT INTO feedback_images (token, mime, data_b64, size_bytes, created_at) VALUES (?1, ?2, ?3, ?4, ?5)"
    )
      .bind(token, detected.mime, stripped, bytes.byteLength, createdAt)
      .run();
  } catch (err) {
    logWorkerError("feedback_image_store_failed", err);
    return { imageUrl: "", token: "", skippedReason: "storage_write_failed" };
  }

  const origin = new URL(request.url).origin;
  return {
    imageUrl: `${origin}/api/feedback-img/${token}.${detected.ext}`,
    token,
    skippedReason: "",
  };
}

async function handleFeedbackImageGetRequest(request, path, env) {
  const noSniff = { "X-Content-Type-Options": "nosniff" };
  const match = path.match(FEEDBACK_IMAGE_ROUTE_RE);
  if (!match) {
    return jsonResp({ ok: false, error: "Not Found" }, 404, noSniff);
  }
  const token = match[1];
  const ext = match[2];
  if (!FEEDBACK_IMAGE_TOKEN_RE.test(token)) {
    return jsonResp({ ok: false, error: "Not Found" }, 404, noSniff);
  }
  if (!env || !env.STATS_DB) {
    return jsonResp({ ok: false, error: "Not Found" }, 404, noSniff);
  }

  let row;
  try {
    row = await env.STATS_DB.prepare(
      "SELECT token, mime, data_b64, size_bytes, created_at FROM feedback_images WHERE token = ?1"
    )
      .bind(token)
      .first();
  } catch (err) {
    logWorkerError("feedback_image_get_failed", err, { token_prefix: token.slice(0, 8) });
    return jsonResp({ ok: false, error: "image_storage_error" }, 500, noSniff);
  }

  if (!row) {
    return jsonResp({ ok: false, error: "Not Found" }, 404, noSniff);
  }

  const mime = row.mime === "image/png" ? "image/png" : row.mime === "image/jpeg" ? "image/jpeg" : "";
  const expectedExt = mime === "image/png" ? "png" : mime === "image/jpeg" ? "jpg" : "";
  if (!mime || ext !== expectedExt) {
    return jsonResp({ ok: false, error: "Not Found" }, 404, noSniff);
  }

  const createdMs = Date.parse(String(row.created_at || ""));
  if (!Number.isFinite(createdMs) || Date.now() - createdMs > FEEDBACK_IMAGE_RETENTION_DAYS * 86400 * 1000) {
    return jsonResp({ ok: false, error: "Not Found" }, 404, noSniff);
  }

  let bytes;
  try {
    bytes = base64ToBytes(row.data_b64);
  } catch (err) {
    logWorkerError("feedback_image_decode_failed", err, { token_prefix: token.slice(0, 8) });
    return jsonResp({ ok: false, error: "Not Found" }, 404, noSniff);
  }

  return new Response(request.method === "HEAD" ? null : bytes, {
    status: 200,
    headers: {
      "Content-Type": mime,
      "Cache-Control": `public, max-age=${FEEDBACK_IMAGE_CACHE_TTL_SEC}`,
      "X-Content-Type-Options": "nosniff",
      ...corsHeaders(),
    },
  });
}

function pruneFeedbackDedupCache(nowMs = Date.now()) {
  for (const [key, entry] of feedbackDedupCache.entries()) {
    if (!entry || nowMs - entry.createdAtMs >= FEEDBACK_DEDUP_WINDOW_MS) {
      feedbackDedupCache.delete(key);
    }
  }
  while (feedbackDedupCache.size > FEEDBACK_DEDUP_MAX_ENTRIES) {
    const oldestKey = feedbackDedupCache.keys().next().value;
    if (oldestKey === undefined) break;
    feedbackDedupCache.delete(oldestKey);
  }
}

async function computeFeedbackDedupKey(clientIp, catKey, cleanTitle, cleanDesc) {
  const material = `${catKey}\n${cleanTitle}\n${String(cleanDesc || "").slice(0, 400)}`;
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(material));
  const hex = Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
  return `${clientIp || "unknown"}::${hex}`;
}

export function resetFeedbackDedupCache() {
  feedbackDedupCache.clear();
  feedbackInFlight.clear();
}

function bytesToBase64Url(bytes) {
  let bin = "";
  for (let i = 0; i < bytes.length; i++) {
    bin += String.fromCharCode(bytes[i]);
  }
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

function base64ToBytes(b64) {
  const clean = String(b64 || "").replace(/\s+/g, "");
  const bin = atob(clean);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) {
    out[i] = bin.charCodeAt(i);
  }
  return out;
}

function encodeAsn1Length(len) {
  if (len < 0x80) {
    return new Uint8Array([len]);
  }
  const octets = [];
  let n = len;
  while (n > 0) {
    octets.unshift(n & 0xff);
    n >>>= 8;
  }
  return new Uint8Array([0x80 | octets.length, ...octets]);
}

/**
 * 将 GitHub App 默认下载的 PKCS#1 RSA 私钥 DER 包装为 Web Crypto 所需的 PKCS#8 DER。
 */
export function pkcs1DerToPkcs8Der(pkcs1Bytes) {
  const keyBytes = pkcs1Bytes instanceof Uint8Array ? pkcs1Bytes : new Uint8Array(pkcs1Bytes);
  const octLen = encodeAsn1Length(keyBytes.length);
  const innerLen = PKCS8_RSA_ALGO_HEADER.length + 1 + octLen.length + keyBytes.length;
  const seqLen = encodeAsn1Length(innerLen);
  const out = new Uint8Array(1 + seqLen.length + innerLen);
  let offset = 0;
  out[offset++] = 0x30; // SEQUENCE
  out.set(seqLen, offset);
  offset += seqLen.length;
  out.set(PKCS8_RSA_ALGO_HEADER, offset);
  offset += PKCS8_RSA_ALGO_HEADER.length;
  out[offset++] = 0x04; // OCTET STRING
  out.set(octLen, offset);
  offset += octLen.length;
  out.set(keyBytes, offset);
  return out;
}

function parsePrivateKeyPemToPkcs8(rawPem) {
  const normalized = String(rawPem || "")
    .replace(/\\r\\n/g, "\n")
    .replace(/\\n/g, "\n")
    .trim();
  if (!normalized) {
    throw new Error("GITHUB_APP_PRIVATE_KEY is empty");
  }
  const pkcs8Match = normalized.match(/-----BEGIN PRIVATE KEY-----([\s\S]+?)-----END PRIVATE KEY-----/);
  if (pkcs8Match) {
    return base64ToBytes(pkcs8Match[1]);
  }
  const pkcs1Match = normalized.match(/-----BEGIN RSA PRIVATE KEY-----([\s\S]+?)-----END RSA PRIVATE KEY-----/);
  if (pkcs1Match) {
    return pkcs1DerToPkcs8Der(base64ToBytes(pkcs1Match[1]));
  }
  throw new Error("Unsupported PEM format (expected PKCS#1 or PKCS#8 RSA private key)");
}

export function hasGitHubAppConfig(env) {
  if (!env) return false;
  return Boolean(
    String(env.GITHUB_APP_ID || "").trim() &&
      String(env.GITHUB_APP_INSTALLATION_ID || "").trim() &&
      String(env.GITHUB_APP_PRIVATE_KEY || "").trim()
  );
}

export function resetGitHubAppTokenCache() {
  githubAppTokenCache.clear();
}

/**
 * 使用 Web Crypto (RSASSA-PKCS1-v1_5 + SHA-256) 签发 GitHub App JWT（有效期 9 分钟）。
 */
export async function signGitHubAppJwt(appId, privateKeyPem, nowMs = Date.now()) {
  const iss = String(appId || "").trim();
  if (!iss) {
    throw new Error("GITHUB_APP_ID is empty");
  }
  const pkcs8Der = parsePrivateKeyPemToPkcs8(privateKeyPem);
  const cryptoKey = await crypto.subtle.importKey(
    "pkcs8",
    pkcs8Der,
    { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const nowSec = Math.floor(nowMs / 1000);
  const headerB64 = bytesToBase64Url(new TextEncoder().encode(JSON.stringify({ alg: "RS256", typ: "JWT" })));
  const payloadB64 = bytesToBase64Url(
    new TextEncoder().encode(
      JSON.stringify({
        iat: nowSec - 60,
        exp: nowSec + 540,
        iss,
      })
    )
  );
  const signingInput = `${headerB64}.${payloadB64}`;
  const sigBuf = await crypto.subtle.sign(
    "RSASSA-PKCS1-v1_5",
    cryptoKey,
    new TextEncoder().encode(signingInput)
  );
  const sigB64 = bytesToBase64Url(new Uint8Array(sigBuf));
  return `${signingInput}.${sigB64}`;
}

async function fetchGitHubAppInstallationToken(env, { forceRefresh = false, nowMs = Date.now() } = {}) {
  const appId = String(env.GITHUB_APP_ID || "").trim();
  const installationId = String(env.GITHUB_APP_INSTALLATION_ID || "").trim();
  const privateKeyPem = String(env.GITHUB_APP_PRIVATE_KEY || "").trim();
  const cacheKey = `${appId}:${installationId}`;

  if (!forceRefresh) {
    const cached = githubAppTokenCache.get(cacheKey);
    if (cached && cached.expiresAtMs - nowMs > GITHUB_APP_TOKEN_REFRESH_MARGIN_MS) {
      return { ok: true, token: cached.token, mode: "github_app", cacheKey };
    }
  }

  let jwt;
  try {
    jwt = await signGitHubAppJwt(appId, privateKeyPem, nowMs);
  } catch (err) {
    logWorkerError("github_app_jwt_sign_failed", err);
    return { ok: false, status: 500, error: "GitHub App 私钥配置无效，无法签发 JWT" };
  }

  const tokenUrl = `https://api.github.com/app/installations/${encodeURIComponent(installationId)}/access_tokens`;
  let resp;
  try {
    resp = await fetch(tokenUrl, {
      method: "POST",
      headers: {
        Accept: "application/vnd.github+json",
        Authorization: `Bearer ${jwt}`,
        "User-Agent": "HoopCoach-Feedback-Worker/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
      },
    });
  } catch (err) {
    logWorkerError("github_app_token_fetch_failed", err);
    return { ok: false, status: 502, error: "获取 GitHub App 令牌网络失败" };
  }

  if (!resp.ok) {
    const errTxt = (await resp.text()).slice(0, 200);
    logWorkerError("github_app_token_http_error", `status=${resp.status}`);
    return { ok: false, status: 502, error: `GitHub App 令牌交换失败 (${resp.status}): ${sanitizeText(errTxt)}` };
  }

  let data;
  try {
    data = await resp.json();
  } catch {
    return { ok: false, status: 502, error: "GitHub App 令牌响应解析失败" };
  }
  const token = String((data && data.token) || "").trim();
  if (!token) {
    return { ok: false, status: 502, error: "GitHub App 未返回有效访问令牌" };
  }
  const parsedExp = Date.parse((data && data.expires_at) || "");
  const expiresAtMs = Number.isFinite(parsedExp) ? parsedExp : nowMs + 50 * 60 * 1000;
  githubAppTokenCache.set(cacheKey, { token, expiresAtMs });
  return { ok: true, token, mode: "github_app", cacheKey };
}

export async function resolveGitHubAuthToken(env, opts = {}) {
  if (hasGitHubAppConfig(env)) {
    return fetchGitHubAppInstallationToken(env, opts);
  }
  const pat = String((env && env.GITHUB_TOKEN) || "").trim();
  if (pat) {
    return { ok: true, token: pat, mode: "pat", cacheKey: null };
  }
  return {
    ok: false,
    status: 500,
    error: "服务端未配置 GitHub App 凭据或 GITHUB_TOKEN Secret",
  };
}

async function createGitHubIssue(env, { title, body, labels }) {
  const repo = (env.GITHUB_REPO || "").trim().replace(/^\/+|\/+$/g, "");
  if (!/^[A-Za-z0-9_.\-]+\/[A-Za-z0-9_.\-]+$/.test(repo)) {
    return { ok: false, status: 500, error: "服务端未配置合法的 GITHUB_REPO" };
  }

  let auth = await resolveGitHubAuthToken(env);
  if (!auth.ok) {
    return auth;
  }

  const url = `https://api.github.com/repos/${repo}/issues`;
  const buildHeaders = (token) => ({
    Accept: "application/vnd.github+json",
    Authorization: `Bearer ${token}`,
    "User-Agent": "HoopCoach-Feedback-Worker/1.0",
    "X-GitHub-Api-Version": "2022-11-28",
    "Content-Type": "application/json",
  });

  const postIssue = async (token, withLabels) => {
    const reqBody = withLabels && labels && labels.length ? { title, body, labels } : { title, body };
    return fetch(url, {
      method: "POST",
      headers: buildHeaders(token),
      body: JSON.stringify(reqBody),
    });
  };

  let resp;
  try {
    resp = await postIssue(auth.token, true);

    // 若缓存的 GitHub App Installation Token 提前失效，强制刷新一次并重试
    if (resp.status === 401 && auth.mode === "github_app") {
      if (auth.cacheKey) {
        githubAppTokenCache.delete(auth.cacheKey);
      }
      auth = await resolveGitHubAuthToken(env, { forceRefresh: true });
      if (!auth.ok) {
        return auth;
      }
      resp = await postIssue(auth.token, true);
    }

    // 若目标仓库尚未创建某些自定义 label 导致 422，自动降级为不带 labels 重试一次
    if (resp.status === 422 && labels && labels.length) {
      resp = await postIssue(auth.token, false);
    }
  } catch (err) {
    logWorkerError("github_issue_fetch_failed", err);
    return { ok: false, status: 502, error: "GitHub API 网络请求失败" };
  }

  if (!resp.ok) {
    const errTxt = (await resp.text()).slice(0, 300);
    logWorkerError("github_issue_http_error", `status=${resp.status}`);
    return { ok: false, status: 502, error: `GitHub API 返回 ${resp.status}: ${sanitizeText(errTxt)}` };
  }

  const created = await resp.json();
  return {
    ok: true,
    status: 201,
    issue_number: created.number,
    issue_url: created.html_url,
    auth_mode: auth.mode,
  };
}

export function isValidSlotId(slot) {
  return typeof slot === "string" && SLOT_ID_RE.test(slot);
}

export function isValidBase64(b64) {
  return typeof b64 === "string" && b64.length >= 4 && b64.length % 4 === 0 && STRICT_BASE64_RE.test(b64);
}

export function resetSyncRateLimits() {
  syncIpBuckets.clear();
  lastSyncPruneMs = 0;
}

export async function pruneStaleSyncSlots(db, ctx, nowMs = Date.now(), force = false) {
  if (!db) return false;
  if (!force && nowMs - lastSyncPruneMs < SYNC_PRUNE_INTERVAL_MS) {
    return false;
  }
  lastSyncPruneMs = nowMs;
  const cutoffIso = new Date(nowMs - SYNC_SLOT_RETENTION_DAYS * 86400 * 1000).toISOString();
  const task = db
    .prepare("DELETE FROM sync_slots WHERE updated_at < ?1")
    .bind(cutoffIso)
    .run()
    .catch((err) => {
      logWorkerError("sync_prune_failed", err);
    });
  if (ctx && typeof ctx.waitUntil === "function") {
    ctx.waitUntil(task);
    return true;
  }
  await task;
  return true;
}

async function fetchSyncSlotRow(db, slotId) {
  return db
    .prepare("SELECT slot_id, version, payload_b64, size_bytes, updated_at FROM sync_slots WHERE slot_id = ?1")
    .bind(slotId)
    .first();
}

async function handleSyncGetRequest(request, env) {
  const noStore = { "Cache-Control": "no-store" };
  const clientIp = getClientIp(request);
  if (!checkRateLimitBucket(syncIpBuckets, clientIp, SYNC_RATE_MAX_REQ)) {
    return jsonResp({ ok: false, error: "rate_limited" }, 429, noStore);
  }
  if (!env || !env.STATS_DB) {
    return jsonResp({ ok: false, error: "sync_storage_unavailable" }, 503, noStore);
  }

  const url = new URL(request.url);
  const slotId = (url.searchParams.get("slot") || "").trim();
  if (!isValidSlotId(slotId)) {
    return jsonResp({ ok: false, error: "invalid_slot_id" }, 400, noStore);
  }

  try {
    const row = await fetchSyncSlotRow(env.STATS_DB, slotId);
    if (!row) {
      return jsonResp({ ok: true, exists: false, version: 0 }, 404, noStore);
    }
    return jsonResp(
      {
        ok: true,
        exists: true,
        version: Number(row.version || 0),
        payload_b64: String(row.payload_b64 || ""),
        updated_at: String(row.updated_at || ""),
      },
      200,
      noStore
    );
  } catch (err) {
    logWorkerError("sync_get_failed", err, { slot_prefix: slotId.slice(0, 8) });
    return jsonResp({ ok: false, error: "sync_storage_error" }, 500, noStore);
  }
}

async function handleSyncPutRequest(request, env, ctx) {
  const noStore = { "Cache-Control": "no-store" };
  const clientIp = getClientIp(request);
  if (!checkRateLimitBucket(syncIpBuckets, clientIp, SYNC_RATE_MAX_REQ)) {
    return jsonResp({ ok: false, error: "rate_limited" }, 429, noStore);
  }
  if (!env || !env.STATS_DB) {
    return jsonResp({ ok: false, error: "sync_storage_unavailable" }, 503, noStore);
  }

  const contentLen = Number(request.headers.get("Content-Length") || "0");
  if (Number.isFinite(contentLen) && contentLen > MAX_SYNC_BODY_BYTES) {
    return jsonResp(
      { ok: false, error: "payload_too_large", max_bytes: MAX_SYNC_PAYLOAD_BYTES },
      413,
      noStore
    );
  }

  let rawText = "";
  try {
    rawText = await request.text();
  } catch {
    return jsonResp({ ok: false, error: "invalid_body" }, 400, noStore);
  }
  if (new TextEncoder().encode(rawText).byteLength > MAX_SYNC_BODY_BYTES) {
    return jsonResp(
      { ok: false, error: "payload_too_large", max_bytes: MAX_SYNC_PAYLOAD_BYTES },
      413,
      noStore
    );
  }

  let payload;
  try {
    payload = JSON.parse(rawText);
  } catch {
    return jsonResp({ ok: false, error: "invalid_json" }, 400, noStore);
  }
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
    return jsonResp({ ok: false, error: "invalid_json" }, 400, noStore);
  }

  const slotId = typeof payload.slot_id === "string" ? payload.slot_id.trim() : "";
  if (!isValidSlotId(slotId)) {
    return jsonResp({ ok: false, error: "invalid_slot_id" }, 400, noStore);
  }

  const baseVersion = payload.base_version;
  if (typeof baseVersion !== "number" || !Number.isInteger(baseVersion) || baseVersion < 0) {
    return jsonResp({ ok: false, error: "invalid_base_version" }, 400, noStore);
  }

  const payloadB64 = typeof payload.payload_b64 === "string" ? payload.payload_b64.trim() : "";
  if (!payloadB64) {
    return jsonResp({ ok: false, error: "invalid_payload_b64" }, 400, noStore);
  }
  const sizeBytes = new TextEncoder().encode(payloadB64).byteLength;
  if (sizeBytes > MAX_SYNC_PAYLOAD_BYTES) {
    return jsonResp(
      { ok: false, error: "payload_too_large", max_bytes: MAX_SYNC_PAYLOAD_BYTES },
      413,
      noStore
    );
  }
  if (!isValidBase64(payloadB64)) {
    return jsonResp({ ok: false, error: "invalid_payload_b64" }, 400, noStore);
  }

  const updatedAt = new Date().toISOString();

  try {
    if (baseVersion === 0) {
      try {
        await env.STATS_DB.prepare(
          "INSERT INTO sync_slots (slot_id, version, payload_b64, size_bytes, updated_at) VALUES (?1, 1, ?2, ?3, ?4)"
        )
          .bind(slotId, payloadB64, sizeBytes, updatedAt)
          .run();
        await pruneStaleSyncSlots(env.STATS_DB, ctx);
        return jsonResp(
          {
            ok: true,
            version: 1,
            size_bytes: sizeBytes,
            updated_at: updatedAt,
          },
          200,
          noStore
        );
      } catch (insertErr) {
        const cur = await fetchSyncSlotRow(env.STATS_DB, slotId);
        if (cur) {
          return jsonResp(
            {
              ok: false,
              error: "version_conflict",
              version: Number(cur.version || 0),
              payload_b64: String(cur.payload_b64 || ""),
              updated_at: String(cur.updated_at || ""),
            },
            409,
            noStore
          );
        }
        logWorkerError("sync_insert_failed", insertErr, { slot_prefix: slotId.slice(0, 8) });
        return jsonResp({ ok: false, error: "sync_storage_error" }, 500, noStore);
      }
    }

    const updateRes = await env.STATS_DB.prepare(
      "UPDATE sync_slots SET version = version + 1, payload_b64 = ?1, size_bytes = ?2, updated_at = ?3 WHERE slot_id = ?4 AND version = ?5"
    )
      .bind(payloadB64, sizeBytes, updatedAt, slotId, baseVersion)
      .run();
    const changes = Number(updateRes?.meta?.changes ?? updateRes?.changes ?? 0);
    if (changes > 0) {
      await pruneStaleSyncSlots(env.STATS_DB, ctx);
      return jsonResp(
        {
          ok: true,
          version: baseVersion + 1,
          size_bytes: sizeBytes,
          updated_at: updatedAt,
        },
        200,
        noStore
      );
    }

    const cur = await fetchSyncSlotRow(env.STATS_DB, slotId);
    if (cur) {
      return jsonResp(
        {
          ok: false,
          error: "version_conflict",
          version: Number(cur.version || 0),
          payload_b64: String(cur.payload_b64 || ""),
          updated_at: String(cur.updated_at || ""),
        },
        409,
        noStore
      );
    }
    return jsonResp(
      {
        ok: false,
        error: "version_conflict",
        version: 0,
        payload_b64: "",
        updated_at: "",
      },
      409,
      noStore
    );
  } catch (err) {
    logWorkerError("sync_put_failed", err, { slot_prefix: slotId.slice(0, 8) });
    return jsonResp({ ok: false, error: "sync_storage_error" }, 500, noStore);
  }
}

// ============================================================================
// Crowd Dict v1: 玩家共享匿名词典与暗改雷达
// ============================================================================

function isPlainObject(val) {
  if (!val || typeof val !== "object" || Array.isArray(val)) return false;
  const proto = Object.getPrototypeOf(val);
  return proto === Object.prototype || proto === null;
}

export function canonicalizeJsonValue(val) {
  if (Array.isArray(val)) {
    return val.map(canonicalizeJsonValue);
  }
  if (isPlainObject(val)) {
    const out = {};
    const keys = Object.keys(val).sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
    for (const k of keys) {
      if (val[k] !== undefined) {
        out[k] = canonicalizeJsonValue(val[k]);
      }
    }
    return out;
  }
  return val;
}

export function stringifyCanonicalJson(val) {
  if (val === null || typeof val !== "object") {
    return JSON.stringify(val);
  }
  if (Array.isArray(val)) {
    return (
      "[" +
      val
        .map((item) => (item === undefined || typeof item === "function" || typeof item === "symbol" ? "null" : stringifyCanonicalJson(item)))
        .join(",") +
      "]"
    );
  }
  if (isPlainObject(val)) {
    // 严格按 UTF-16/codepoint 字典序拼接，彻底规避 V8 JSON.stringify 将纯整数字符串键按数值升序重排
    // （否则多位数事件/商品 ID 如 "81074" 与 "31003014" 会与 Python json.dumps(sort_keys=True) 产生 SHA-256 漂移）
    const keys = Object.keys(val)
      .filter((k) => val[k] !== undefined && typeof val[k] !== "function" && typeof val[k] !== "symbol")
      .sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
    return "{" + keys.map((k) => `${JSON.stringify(k)}:${stringifyCanonicalJson(val[k])}`).join(",") + "}";
  }
  return JSON.stringify(val);
}

export function canonicalOverlayJson(overlay) {
  const copy = {};
  if (isPlainObject(overlay)) {
    for (const k of Object.keys(overlay)) {
      if (k !== "sha256" && overlay[k] !== undefined) {
        copy[k] = overlay[k];
      }
    }
  }
  return stringifyCanonicalJson(copy);
}

export async function computeOverlaySha256(overlay) {
  const canonical = canonicalOverlayJson(overlay);
  const bytes = new TextEncoder().encode(canonical);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

export function normalizeAppVersion(raw) {
  if (typeof raw !== "string") return null;
  const s = raw.trim();
  if (!s || s.length > 32) return null;
  const m = s.match(APP_VERSION_RE);
  if (!m) return null;
  return m[1];
}

function parseSemverParts(ver) {
  const norm = normalizeAppVersion(ver);
  if (!norm) return null;
  const withoutBuild = norm.split("+")[0];
  const dashIdx = withoutBuild.indexOf("-");
  const coreStr = dashIdx >= 0 ? withoutBuild.slice(0, dashIdx) : withoutBuild;
  const preStr = dashIdx >= 0 ? withoutBuild.slice(dashIdx + 1) : "";
  const core = coreStr.split(".").map((n) => Number.parseInt(n, 10));
  if (core.length !== 3 || core.some((n) => !Number.isFinite(n))) return null;
  const pre = preStr ? preStr.split(".") : [];
  return { core, pre };
}

export function compareSemver(a, b) {
  const pa = parseSemverParts(a);
  const pb = parseSemverParts(b);
  if (!pa || !pb) {
    const sa = String(a || "");
    const sb = String(b || "");
    return sa < sb ? -1 : sa > sb ? 1 : 0;
  }
  for (let i = 0; i < 3; i++) {
    if (pa.core[i] !== pb.core[i]) {
      return pa.core[i] < pb.core[i] ? -1 : 1;
    }
  }
  if (pa.pre.length === 0 && pb.pre.length === 0) return 0;
  if (pa.pre.length === 0) return 1;
  if (pb.pre.length === 0) return -1;
  const len = Math.max(pa.pre.length, pb.pre.length);
  for (let i = 0; i < len; i++) {
    if (i >= pa.pre.length) return -1;
    if (i >= pb.pre.length) return 1;
    const sa = pa.pre[i];
    const sb = pb.pre[i];
    const na = /^[0-9]+$/.test(sa);
    const nb = /^[0-9]+$/.test(sb);
    if (na && nb) {
      const ia = Number.parseInt(sa, 10);
      const ib = Number.parseInt(sb, 10);
      if (ia !== ib) return ia < ib ? -1 : 1;
    } else if (na !== nb) {
      return na ? -1 : 1;
    } else if (sa !== sb) {
      return sa < sb ? -1 : 1;
    }
  }
  return 0;
}

export function resetDictRateLimits() {
  dictObserveIpBuckets.clear();
}

function getEdgeCache() {
  return typeof caches !== "undefined" && caches && caches.default ? caches.default : null;
}

function isCleanDictText(val, maxLen) {
  if (typeof val !== "string") return false;
  if (val.length > maxLen) return false;
  if (sanitizeText(val) !== val) return false;
  for (const re of DICT_SENSITIVE_PATTERNS) {
    if (re.test(val)) return false;
  }
  return true;
}

function isAuthorizedStatsAdmin(request, env) {
  const expectedKey = String((env && env.STATS_KEY) || "").trim();
  if (!expectedKey) return false;
  const headerKey = (request.headers.get("X-Stats-Key") || "").trim();
  const authHdr = (request.headers.get("Authorization") || "").trim();
  const bearerKey = authHdr.toLowerCase().startsWith("bearer ") ? authHdr.slice(7).trim() : "";
  const gotKey = headerKey || bearerKey;
  return timingSafeEqual(gotKey, expectedKey);
}

function normalizeEtagToken(token) {
  let s = String(token || "").trim();
  if (s.startsWith("W/") || s.startsWith("w/")) {
    s = s.slice(2).trim();
  }
  if (s.startsWith('"') && s.endsWith('"') && s.length >= 2) {
    s = s.slice(1, -1);
  }
  return s.trim();
}

function ifNoneMatchMatches(ifNoneMatchHeader, sha256) {
  if (!ifNoneMatchHeader || !sha256) return false;
  const parts = String(ifNoneMatchHeader).split(",");
  for (const part of parts) {
    const cleaned = normalizeEtagToken(part);
    if (cleaned === "*" || cleaned === sha256) {
      return true;
    }
  }
  return false;
}

function isSafeCardTitle(val) {
  if (typeof val !== "string") return false;
  const s = val.trim();
  if (!s || s.length > 24) return false;
  if (!isCleanDictText(s, 24)) return false;
  if (CARD_TITLE_CHAT_COLON_RE.test(s)) return false;
  for (const re of CARD_TEXT_CHAT_DENY_PATTERNS) {
    if (re.test(s)) return false;
  }
  return true;
}

function isSafeEventName(val) {
  if (typeof val !== "string") return false;
  const s = val.trim();
  if (!s || s !== val || s.length > 24) return false;
  if (!isCleanDictText(s, 24)) return false;
  if (CARD_TITLE_CHAT_COLON_RE.test(s)) return false;
  for (const re of CARD_TEXT_CHAT_DENY_PATTERNS) {
    if (re.test(s)) return false;
  }
  return EVENT_NAME_ALLOWED_CHARS_RE.test(s);
}

function isSafeCardDesc(val) {
  if (typeof val !== "string") return false;
  const s = val.trim();
  if (s.length < 2 || s.length > 80) return false;
  if (!isCleanDictText(s, 80)) return false;
  for (const re of CARD_TEXT_CHAT_DENY_PATTERNS) {
    if (re.test(s)) return false;
  }
  if (!CARD_DESC_ALLOWED_CHARS_RE.test(s)) return false;
  let hits = 0;
  for (const w of CARD_DESC_GAME_ANCHOR_WORDS) {
    if (s.includes(w)) hits += 1;
  }
  return hits >= 2;
}

async function buildDefaultEmptyOverlay() {
  const base = {
    schema: 1,
    dict_version: "0",
    ingest_enabled: true,
    min_client_version: DEFAULT_MIN_CLIENT_VERSION,
    published_at: "",
    notes: "",
    sig: "",
    store_items: { blizzard: {}, ch5: {} },
    blizzard_gashapon: {},
    gasha_specs: { blizzard: {}, ch5: {} },
    event_choices: {},
    wish_tasks: {},
    wish_guides: {},
    skill_overrides: {},
    verified_overrides: {},
  };
  const sha256 = await computeOverlaySha256(base);
  return { ...base, sha256 };
}

async function fetchActiveOverlayRow(db) {
  if (!db) return null;
  return db
    .prepare(
      "SELECT dict_version, sha256, ingest_enabled, min_client_version, payload_json, notes, published_at " +
        "FROM dict_overlays WHERE is_active = 1 ORDER BY published_at DESC LIMIT 1"
    )
    .first();
}

function validateObservePayloadField(key, val) {
  if (OBSERVE_MAP_KEYS.has(key)) {
    if (!isPlainObject(val)) return `payload_invalid_map:${key}`;
    const mapKeys = Object.keys(val);
    if (mapKeys.length > 6) return `payload_map_too_large:${key}`;
    for (const mk of mapKeys) {
      if (!OBSERVE_STAT_DELTA_KEYS.has(mk)) {
        return `payload_invalid_stat_key:${key}`;
      }
      const mv = val[mk];
      if (typeof mv !== "number" || !Number.isInteger(mv) || mv < -2000 || mv > 2000) {
        return `payload_invalid_delta_value:${key}`;
      }
    }
    return null;
  }
  if (OBSERVE_STATS_LIST_KEYS.has(key)) {
    if (!Array.isArray(val) || val.length < 2 || val.length > 6) {
      return `payload_invalid_array:${key}`;
    }
    const seen = new Set();
    for (const elem of val) {
      if (typeof elem !== "number" || !Number.isInteger(elem) || elem < 101 || elem > 106 || seen.has(elem)) {
        return `payload_invalid_array_elem:${key}`;
      }
      seen.add(elem);
    }
    return null;
  }
  if (OBSERVE_INT_ARRAY_KEYS.has(key)) {
    if (!Array.isArray(val)) return `payload_invalid_array:${key}`;
    if (val.length > 16) return `payload_array_too_long:${key}`;
    for (const elem of val) {
      if (typeof elem !== "number" || !Number.isInteger(elem) || elem < 0 || elem > 999999999) {
        return `payload_invalid_array_elem:${key}`;
      }
    }
    return null;
  }
  if (OBSERVE_BOOL_KEYS.has(key)) {
    if (typeof val !== "boolean") return `payload_invalid_bool:${key}`;
    return null;
  }
  if (OBSERVE_INT_KEYS.has(key)) {
    if (typeof val !== "number" || !Number.isInteger(val) || !Number.isSafeInteger(val)) {
      return `payload_invalid_int:${key}`;
    }
    if (key === "inferred_stat_id" && val !== 0 && (val < 101 || val > 106)) {
      return "payload_invalid_inferred_stat_id";
    }
    return null;
  }
  if (key === "confidence") {
    if (typeof val !== "number" || !Number.isFinite(val) || val < 0 || val > 1) {
      return "payload_invalid_confidence";
    }
    return null;
  }
  if (key === "local_expected") {
    if (typeof val === "number") {
      return Number.isFinite(val) ? null : "payload_invalid_local_expected";
    }
    if (typeof val === "string") {
      return isCleanDictText(val, 64) ? null : "payload_unsafe_or_long_local_expected";
    }
    return "payload_invalid_local_expected";
  }
  if (key === "entity_kind") {
    if (typeof val !== "string" || !OBSERVE_ENTITY_KINDS.has(val)) {
      return "payload_invalid_entity_kind";
    }
    return null;
  }
  if (key === "obs_phase") {
    if (typeof val !== "string" || !WISH_TASK_OBS_PHASES.has(val)) {
      return "payload_invalid_obs_phase";
    }
    return null;
  }
  if (key === "inferred_kind") {
    if (typeof val !== "string" || !WISH_TASK_OBS_INFERRED_KINDS.has(val)) {
      return "payload_invalid_inferred_kind";
    }
    return null;
  }
  if (key === "skill_mode") {
    if (typeof val !== "string" || !SKILL_CHOICE_MODES.has(val)) {
      return "payload_invalid_skill_mode";
    }
    return null;
  }
  if (key === "picked_style_key" || key === "top1_style_key") {
    if (typeof val !== "string" || !SKILL_CHOICE_STYLE_KEYS.has(val)) {
      return `payload_invalid_${key}`;
    }
    return null;
  }
  if (key === "cat") {
    if (typeof val !== "string" || !OVERLAY_STORE_CATS.has(val)) {
      return "payload_invalid_cat";
    }
    return null;
  }
  if (key === "mode" || key === "inferred_mode") {
    if (typeof val !== "string" || !OVERLAY_STORE_MODES.has(val)) {
      return `payload_invalid_${key}`;
    }
    return null;
  }
  if (key === "tier_color") {
    if (typeof val !== "string" || !OVERLAY_TIER_COLORS.has(val)) {
      return "payload_invalid_tier_color";
    }
    return null;
  }
  if (key === "card_title") {
    if (!isSafeCardTitle(val)) {
      return "payload_unsafe_card_title";
    }
    return null;
  }
  if (key === "event_name") {
    if (!isSafeEventName(val)) {
      return "payload_unsafe_event_name";
    }
    return null;
  }
  if (key === "card_desc") {
    if (!isSafeCardDesc(val)) {
      return "payload_unsafe_card_desc";
    }
    return null;
  }
  if (OBSERVE_FREE_TEXT_KEYS.has(key)) {
    const maxLen = key === "name" ? 40 : 120;
    if (!isCleanDictText(val, maxLen)) {
      return `payload_unsafe_or_long_string:${key}`;
    }
    return null;
  }
  return `unknown_payload_key:${key}`;
}

function validateObserveItem(rawItem) {
  if (!isPlainObject(rawItem)) {
    return { ok: false, error: "invalid_item" };
  }
  const keys = Object.keys(rawItem);
  if (keys.length !== OBSERVE_ITEM_KEYS.size) {
    return { ok: false, error: "invalid_item_keys" };
  }
  for (const k of keys) {
    if (!OBSERVE_ITEM_KEYS.has(k)) {
      return { ok: false, error: `unknown_item_key:${k}` };
    }
  }

  const obsKey = rawItem.obs_key;
  if (typeof obsKey !== "string" || obsKey.length > 64 || !OBS_KEY_RE.test(obsKey)) {
    return { ok: false, error: "invalid_obs_key" };
  }
  const obsKind = rawItem.obs_kind;
  if (typeof obsKind !== "string" || !OBSERVE_KINDS.has(obsKind)) {
    return { ok: false, error: "invalid_obs_kind" };
  }
  const chapterFamily = rawItem.chapter_family;
  if (typeof chapterFamily !== "string" || !CHAPTER_FAMILIES.has(chapterFamily)) {
    return { ok: false, error: "invalid_chapter_family" };
  }
  const cleanGrade = rawItem.clean_grade;
  if (typeof cleanGrade !== "string" || !CLEAN_GRADES.has(cleanGrade)) {
    return { ok: false, error: "invalid_clean_grade" };
  }

  let conflictLocal;
  if (rawItem.conflict_local === 0 || rawItem.conflict_local === false) {
    conflictLocal = 0;
  } else if (rawItem.conflict_local === 1 || rawItem.conflict_local === true) {
    conflictLocal = 1;
  } else {
    return { ok: false, error: "invalid_conflict_local" };
  }

  const payload = rawItem.payload;
  if (!isPlainObject(payload)) {
    return { ok: false, error: "invalid_item_payload" };
  }
  const payloadKeys = Object.keys(payload);
  if (payloadKeys.length > 32) {
    return { ok: false, error: "payload_too_many_keys" };
  }
  for (const k of payloadKeys) {
    if (!OBSERVE_PAYLOAD_ALLOWED_KEYS.has(k)) {
      return { ok: false, error: `unknown_payload_key:${k}` };
    }
    const err = validateObservePayloadField(k, payload[k]);
    if (err) {
      return { ok: false, error: err };
    }
  }

  const payloadJson = JSON.stringify(payload);
  if (new TextEncoder().encode(payloadJson).byteLength > MAX_DICT_ITEM_PAYLOAD_BYTES) {
    return { ok: false, error: "item_payload_too_large" };
  }

  return {
    ok: true,
    item: {
      obs_key: obsKey,
      obs_kind: obsKind,
      chapter_family: chapterFamily,
      clean_grade: cleanGrade,
      conflict_local: conflictLocal,
      payload_json: payloadJson,
    },
  };
}

function validateStoreItemEntry(entry) {
  if (!isPlainObject(entry)) {
    return { ok: false, error: "invalid_store_item_entry" };
  }
  const keys = Object.keys(entry);
  if (keys.length === 0) {
    return { ok: false, error: "empty_store_item_entry" };
  }
  const clean = {};
  for (const k of keys) {
    if (!OVERLAY_STORE_ITEM_KEYS.has(k)) {
      return { ok: false, error: `unknown_store_item_key:${k}` };
    }
    const v = entry[k];
    switch (k) {
      case "name":
        if (!isCleanDictText(v, 40)) {
          return { ok: false, error: "invalid_store_item_name" };
        }
        clean[k] = v;
        break;
      case "cat":
        if (typeof v !== "string" || !OVERLAY_STORE_CATS.has(v)) {
          return { ok: false, error: "invalid_store_item_cat" };
        }
        clean[k] = v;
        break;
      case "orig_price":
        if (typeof v !== "number" || !Number.isInteger(v) || v < 0 || v > 2000) {
          return { ok: false, error: "invalid_store_item_orig_price" };
        }
        clean[k] = v;
        break;
      case "ps":
        if (typeof v !== "number" || !Number.isInteger(v) || v < -200 || v > 300) {
          return { ok: false, error: "invalid_store_item_ps" };
        }
        clean[k] = v;
        break;
      case "max_ps":
        if (typeof v !== "number" || !Number.isInteger(v) || v < -50 || v > 200) {
          return { ok: false, error: "invalid_store_item_max_ps" };
        }
        clean[k] = v;
        break;
      case "ps_cap_delta":
        if (typeof v !== "number" || !Number.isInteger(v) || v < -50 || v > 50) {
          return { ok: false, error: "invalid_store_item_ps_cap_delta" };
        }
        clean[k] = v;
        break;
      case "gain":
      case "gain_min":
      case "gain_max":
        if (typeof v !== "number" || !Number.isInteger(v) || v < 0 || v > 1000) {
          return { ok: false, error: `invalid_store_item_${k}` };
        }
        clean[k] = v;
        break;
      case "mode":
        if (typeof v !== "string" || !OVERLAY_STORE_MODES.has(v)) {
          return { ok: false, error: "invalid_store_item_mode" };
        }
        clean[k] = v;
        break;
      case "stat":
        if (typeof v !== "number" || !Number.isInteger(v) || (v !== 0 && (v < 101 || v > 106))) {
          return { ok: false, error: "invalid_store_item_stat" };
        }
        clean[k] = v;
        break;
      case "per_stat":
        if (typeof v !== "number" || !Number.isInteger(v) || v < 0 || v > 500) {
          return { ok: false, error: "invalid_store_item_per_stat" };
        }
        clean[k] = v;
        break;
      case "ppa_bucket":
        if (typeof v !== "number" || !Number.isInteger(v) || v < 0 || v > 5) {
          return { ok: false, error: "invalid_store_item_ppa_bucket" };
        }
        clean[k] = v;
        break;
      case "uses_store_ppa":
        if (typeof v !== "boolean") {
          return { ok: false, error: "invalid_store_item_uses_store_ppa" };
        }
        clean[k] = v;
        break;
      case "is_probabilistic":
        if (typeof v !== "boolean") {
          return { ok: false, error: "invalid_store_item_is_probabilistic" };
        }
        clean[k] = v;
        break;
      case "tier":
        if (typeof v !== "string" || !OVERLAY_STORE_TIERS.has(v)) {
          return { ok: false, error: "invalid_store_item_tier" };
        }
        clean[k] = v;
        break;
      case "desc":
        if (!isCleanDictText(v, 100)) {
          return { ok: false, error: "invalid_store_item_desc" };
        }
        clean[k] = v;
        break;
      default:
        return { ok: false, error: `unknown_store_item_key:${k}` };
    }
  }
  if (clean.cat === undefined) {
    return { ok: false, error: "missing_store_item_cat" };
  }
  if (clean.orig_price === undefined) {
    return { ok: false, error: "missing_store_item_orig_price" };
  }
  if (clean.name === undefined) {
    clean.name = "";
  }
  if (
    clean.gain_min !== undefined &&
    clean.gain_max !== undefined &&
    clean.gain_min > clean.gain_max
  ) {
    return { ok: false, error: "invalid_store_item_gain_range" };
  }
  if (clean.mode === "single" && !(typeof clean.stat === "number" && clean.stat >= 101 && clean.stat <= 106)) {
    return { ok: false, error: "invalid_store_item_single_stat" };
  }
  return { ok: true, value: clean };
}

function validateOverlayStoreItems(rawStoreItems) {
  if (!isPlainObject(rawStoreItems)) {
    return { ok: false, error: "invalid_store_items" };
  }
  for (const bucketName of Object.keys(rawStoreItems)) {
    if (!OVERLAY_STORE_BUCKETS.has(bucketName)) {
      return { ok: false, error: `unknown_store_bucket:${bucketName}` };
    }
  }
  const cleanStoreItems = { blizzard: {}, ch5: {} };
  for (const bucketName of ["blizzard", "ch5", "other"]) {
    if (rawStoreItems[bucketName] === undefined) continue;
    const bucket = rawStoreItems[bucketName];
    if (!isPlainObject(bucket)) {
      return { ok: false, error: `invalid_store_bucket:${bucketName}` };
    }
    const targetBucket =
      bucketName === "blizzard" || bucketName === "ch5" ? cleanStoreItems[bucketName] : {};
    for (const itemKey of Object.keys(bucket)) {
      if (!NUMERIC_ID_RE.test(itemKey)) {
        return { ok: false, error: `invalid_store_item_id:${itemKey}` };
      }
      const checked = validateStoreItemEntry(bucket[itemKey]);
      if (!checked.ok) {
        return checked;
      }
      targetBucket[itemKey] = checked.value;
    }
    if (bucketName === "other" && Object.keys(targetBucket).length > 0) {
      cleanStoreItems.other = targetBucket;
    }
  }
  return { ok: true, value: cleanStoreItems };
}

function validateOverlayBlizzardGashapon(rawGasha) {
  if (!isPlainObject(rawGasha)) {
    return { ok: false, error: "invalid_blizzard_gashapon" };
  }
  const clean = {};
  for (const key of Object.keys(rawGasha)) {
    if (!BLIZZARD_GASHA_KEY_RE.test(key)) {
      return { ok: false, error: `invalid_gasha_cfg_id:${key}` };
    }
    const entry = rawGasha[key];
    if (!isPlainObject(entry)) {
      return { ok: false, error: "invalid_gasha_entry" };
    }
    for (const k of Object.keys(entry)) {
      if (!OVERLAY_GASHA_ITEM_KEYS.has(k)) {
        return { ok: false, error: `unknown_gasha_key:${k}` };
      }
    }
    if (
      typeof entry.base_cfg_id !== "number" ||
      !Number.isInteger(entry.base_cfg_id) ||
      entry.base_cfg_id < 1 ||
      entry.base_cfg_id > 99999
    ) {
      return { ok: false, error: "invalid_gasha_base_cfg_id" };
    }
    if (
      typeof entry.upgrade_tier !== "number" ||
      !Number.isInteger(entry.upgrade_tier) ||
      entry.upgrade_tier < 0 ||
      entry.upgrade_tier > 2
    ) {
      return { ok: false, error: "invalid_gasha_upgrade_tier" };
    }
    const cleanEntry = {
      base_cfg_id: entry.base_cfg_id,
      upgrade_tier: entry.upgrade_tier,
    };
    if (entry.name !== undefined) {
      if (!isCleanDictText(entry.name, 40)) {
        return { ok: false, error: "invalid_gasha_name" };
      }
      cleanEntry.name = entry.name;
    }
    if (entry.tier_color !== undefined) {
      if (typeof entry.tier_color !== "string" || !OVERLAY_TIER_COLORS.has(entry.tier_color)) {
        return { ok: false, error: "invalid_gasha_tier_color" };
      }
      cleanEntry.tier_color = entry.tier_color;
    }
    if (entry.notes !== undefined) {
      if (!isCleanDictText(entry.notes, 100)) {
        return { ok: false, error: "invalid_gasha_notes" };
      }
      cleanEntry.notes = entry.notes;
    }
    clean[key] = cleanEntry;
  }
  return { ok: true, value: clean };
}

function validateGashaSpecEntry(entry) {
  if (!isPlainObject(entry)) {
    return { ok: false, error: "invalid_gasha_spec_entry" };
  }
  const keys = Object.keys(entry);
  if (keys.length === 0) {
    return { ok: false, error: "empty_gasha_spec_entry" };
  }
  const clean = {};
  const intBounds = {
    orig_price: [0, 300],
    upgrade_tier: [0, 2],
    ppa_bucket: [0, 4],
    per_stat_gain: [0, 300],
    gain_min: [0, 300],
    gain_max: [0, 300],
    ps_gain: [-120, 200],
    ps_cap_delta: [-50, 50],
    extra_gold: [0, 500],
    instant_gold: [0, 500],
    train_ps_cost_pct: [-50, 100],
    train_ps_cost_turns: [0, 30],
    sure_success_days: [0, 20],
    gasha_high_tier_prob_pct: [0, 100],
    gasha_price_add: [0, 100],
  };
  const strLimits = { name: 40, short: 24, notes: 100 };
  const boolKeys = new Set(["rec_one_stat", "rec_two_stats", "drain_all_ps", "no_drain_ps", "provisional"]);

  for (const k of keys) {
    if (!OVERLAY_GASHA_SPEC_KEYS.has(k)) {
      return { ok: false, error: `unknown_gasha_spec_key:${k}` };
    }
    const v = entry[k];
    if (k in strLimits) {
      if (!isCleanDictText(v, strLimits[k])) {
        return { ok: false, error: `invalid_gasha_spec_${k}` };
      }
      clean[k] = v.trim();
    } else if (k === "tier_color") {
      if (typeof v !== "string" || !OVERLAY_TIER_COLORS.has(v)) {
        return { ok: false, error: "invalid_gasha_spec_tier_color" };
      }
      clean[k] = v;
    } else if (k in intBounds) {
      const [lo, hi] = intBounds[k];
      if (typeof v !== "number" || !Number.isInteger(v) || v < lo || v > hi) {
        return { ok: false, error: `invalid_gasha_spec_${k}` };
      }
      clean[k] = v;
    } else if (k === "stat") {
      if (typeof v !== "number" || !Number.isInteger(v) || (v !== 0 && (v < 101 || v > 106))) {
        return { ok: false, error: "invalid_gasha_spec_stat" };
      }
      clean[k] = v;
    } else if (k === "stats") {
      if (!Array.isArray(v) || v.length < 2 || v.length > 6) {
        return { ok: false, error: "invalid_gasha_spec_stats" };
      }
      const seen = new Set();
      const out = [];
      for (const elem of v) {
        if (typeof elem !== "number" || !Number.isInteger(elem) || elem < 101 || elem > 106 || seen.has(elem)) {
          return { ok: false, error: "invalid_gasha_spec_stats" };
        }
        seen.add(elem);
        out.push(elem);
      }
      clean[k] = out;
    } else if (boolKeys.has(k)) {
      if (typeof v !== "boolean") {
        return { ok: false, error: `invalid_gasha_spec_${k}` };
      }
      clean[k] = v;
    }
  }
  if (clean.rec_one_stat && clean.rec_two_stats) {
    return { ok: false, error: "conflicting_gasha_spec_rec_stats" };
  }
  if (clean.drain_all_ps && clean.no_drain_ps) {
    return { ok: false, error: "conflicting_gasha_spec_drain_ps" };
  }
  if (clean.gain_min !== undefined && clean.gain_max !== undefined && clean.gain_min > clean.gain_max) {
    return { ok: false, error: "invalid_gasha_spec_gain_range" };
  }
  const statModeCnt =
    (typeof clean.stat === "number" && clean.stat >= 101 && clean.stat <= 106 ? 1 : 0) +
    (Array.isArray(clean.stats) && clean.stats.length >= 2 ? 1 : 0) +
    (clean.rec_one_stat ? 1 : 0) +
    (clean.rec_two_stats ? 1 : 0);
  if (statModeCnt > 1) {
    return { ok: false, error: "conflicting_gasha_spec_stat_target" };
  }
  return { ok: true, value: clean };
}

function validateOverlayGashaSpecs(rawSpecs) {
  if (rawSpecs === undefined) {
    return { ok: true, value: { blizzard: {}, ch5: {} } };
  }
  if (!isPlainObject(rawSpecs)) {
    return { ok: false, error: "invalid_gasha_specs" };
  }
  for (const bucketName of Object.keys(rawSpecs)) {
    if (!OVERLAY_STORE_BUCKETS.has(bucketName)) {
      return { ok: false, error: `unknown_gasha_specs_bucket:${bucketName}` };
    }
  }
  const cleanSpecs = { blizzard: {}, ch5: {} };
  for (const bucketName of ["blizzard", "ch5", "other"]) {
    if (rawSpecs[bucketName] === undefined) continue;
    const bucket = rawSpecs[bucketName];
    if (!isPlainObject(bucket)) {
      return { ok: false, error: `invalid_gasha_specs_bucket:${bucketName}` };
    }
    const targetBucket =
      bucketName === "blizzard" || bucketName === "ch5" ? cleanSpecs[bucketName] : {};
    for (const itemKey of Object.keys(bucket)) {
      if (bucketName === "blizzard") {
        if (!BLIZZARD_GASHA_KEY_RE.test(itemKey)) {
          return { ok: false, error: `invalid_gasha_spec_id:${itemKey}` };
        }
      } else {
        if (!NUMERIC_ID_RE.test(itemKey) || Number.parseInt(itemKey, 10) > 999999) {
          return { ok: false, error: `invalid_gasha_spec_id:${itemKey}` };
        }
      }
      const checked = validateGashaSpecEntry(bucket[itemKey]);
      if (!checked.ok) {
        return checked;
      }
      targetBucket[itemKey] = checked.value;
    }
    if (bucketName === "other" && Object.keys(targetBucket).length > 0) {
      cleanSpecs.other = targetBucket;
    }
  }
  return { ok: true, value: cleanSpecs };
}

function validateEventChoiceEntry(entry) {
  if (!isPlainObject(entry) || Object.keys(entry).length === 0) {
    return { ok: false, error: "invalid_event_choice_entry" };
  }
  for (const k of Object.keys(entry)) {
    if (!OVERLAY_EVENT_CHOICE_KEYS.has(k)) {
      return { ok: false, error: `unknown_event_choice_key:${k}` };
    }
  }
  const clean = {};
  if (entry.name !== undefined) {
    if (!isCleanDictText(entry.name, 32)) {
      return { ok: false, error: "invalid_event_choice_name" };
    }
    clean.name = entry.name.trim();
  }
  if (!isPlainObject(entry.branches)) {
    return { ok: false, error: "invalid_event_choice_branches" };
  }
  const branchKeys = Object.keys(entry.branches);
  if (branchKeys.length < 1 || branchKeys.length > 10) {
    return { ok: false, error: "invalid_event_choice_branches" };
  }
  const cleanBranches = {};
  for (const bk of branchKeys) {
    if (!NUMERIC_ID_RE.test(bk)) {
      return { ok: false, error: `invalid_event_branch_idx:${bk}` };
    }
    const bIdx = Number.parseInt(bk, 10);
    if (bIdx < 1 || bIdx > 10) {
      return { ok: false, error: `invalid_event_branch_idx:${bk}` };
    }
    const bv = entry.branches[bk];
    if (!isPlainObject(bv)) {
      return { ok: false, error: "invalid_event_branch_entry" };
    }
    const cb = {};
    for (const fk of Object.keys(bv)) {
      if (!OVERLAY_EVENT_BRANCH_KEYS.has(fk)) {
        return { ok: false, error: `unknown_event_branch_key:${fk}` };
      }
      const fv = bv[fk];
      if (fk === "ps") {
        if (typeof fv !== "number" || !Number.isInteger(fv) || fv < -120 || fv > 200) {
          return { ok: false, error: "invalid_event_branch_ps" };
        }
        cb.ps = fv;
      } else if (fk === "coins") {
        if (typeof fv !== "number" || !Number.isInteger(fv) || fv < -500 || fv > 800) {
          return { ok: false, error: "invalid_event_branch_coins" };
        }
        cb.coins = fv;
      } else if (fk === "props" || fk === "max_props") {
        if (!isPlainObject(fv) || Object.keys(fv).length > 6) {
          return { ok: false, error: `invalid_event_branch_${fk}` };
        }
        const lo = fk === "props" ? -100 : 0;
        const hi = fk === "props" ? 200 : 300;
        const cpm = {};
        for (const sk of Object.keys(fv)) {
          if (!OBSERVE_STAT_DELTA_KEYS.has(sk)) {
            return { ok: false, error: `invalid_event_branch_${fk}_key` };
          }
          const sv = fv[sk];
          if (typeof sv !== "number" || !Number.isInteger(sv) || sv < lo || sv > hi) {
            return { ok: false, error: `invalid_event_branch_${fk}_val` };
          }
          cpm[sk] = sv;
        }
        cb[fk] = cpm;
      } else if (fk === "label") {
        if (!isCleanDictText(fv, 48)) {
          return { ok: false, error: "invalid_event_branch_label" };
        }
        cb.label = fv.trim();
      }
    }
    cleanBranches[bk] = cb;
  }
  clean.branches = cleanBranches;
  return { ok: true, value: clean };
}

function validateOverlayEventChoices(rawChoices) {
  if (rawChoices === undefined) {
    return { ok: true, value: {} };
  }
  if (!isPlainObject(rawChoices)) {
    return { ok: false, error: "invalid_event_choices" };
  }
  const keys = Object.keys(rawChoices);
  if (keys.length > MAX_OVERLAY_EVENT_CHOICES) {
    return { ok: false, error: "too_many_event_choices" };
  }
  const clean = {};
  for (const key of keys) {
    if (!NUMERIC_ID_RE.test(key)) {
      return { ok: false, error: `invalid_event_choice_id:${key}` };
    }
    const checked = validateEventChoiceEntry(rawChoices[key]);
    if (!checked.ok) {
      return checked;
    }
    clean[key] = checked.value;
  }
  return { ok: true, value: clean };
}

function validateWishTaskEntry(entry) {
  if (!isPlainObject(entry) || Object.keys(entry).length === 0) {
    return { ok: false, error: "invalid_wish_task_entry" };
  }
  for (const k of Object.keys(entry)) {
    if (!OVERLAY_WISH_TASK_KEYS.has(k)) {
      return { ok: false, error: `unknown_wish_task_key:${k}` };
    }
  }
  if (typeof entry.kind !== "string" || !WISH_TASK_KINDS.has(entry.kind)) {
    return { ok: false, error: "invalid_wish_task_kind" };
  }
  if (typeof entry.target !== "number" || !Number.isInteger(entry.target) || entry.target < 1 || entry.target > 5000) {
    return { ok: false, error: "invalid_wish_task_target" };
  }
  const clean = { kind: entry.kind, target: entry.target };
  if (entry.char_id !== undefined) {
    if (typeof entry.char_id !== "number" || !Number.isInteger(entry.char_id) || entry.char_id < 0 || entry.char_id > 100000) {
      return { ok: false, error: "invalid_wish_task_char_id" };
    }
    clean.char_id = entry.char_id;
  }
  if (entry.stat_id !== undefined) {
    if (typeof entry.stat_id !== "number" || !Number.isInteger(entry.stat_id) || (entry.stat_id !== 0 && (entry.stat_id < 101 || entry.stat_id > 106))) {
      return { ok: false, error: "invalid_wish_task_stat_id" };
    }
    clean.stat_id = entry.stat_id;
  }
  if (entry.reward_ev !== undefined) {
    if (typeof entry.reward_ev !== "number" || !Number.isInteger(entry.reward_ev) || entry.reward_ev < 0 || entry.reward_ev > 800) {
      return { ok: false, error: "invalid_wish_task_reward_ev" };
    }
    clean.reward_ev = entry.reward_ev;
  }
  const strLimits = { name: 24, reward_mode: 32, short: 40 };
  for (const sk of Object.keys(strLimits)) {
    if (entry[sk] !== undefined) {
      if (!isCleanDictText(entry[sk], strLimits[sk])) {
        return { ok: false, error: `invalid_wish_task_${sk}` };
      }
      clean[sk] = entry[sk].trim();
    }
  }
  return { ok: true, value: clean };
}

function validateOverlayWishTasks(rawTasks) {
  if (rawTasks === undefined) {
    return { ok: true, value: {} };
  }
  if (!isPlainObject(rawTasks)) {
    return { ok: false, error: "invalid_wish_tasks" };
  }
  const keys = Object.keys(rawTasks);
  if (keys.length > MAX_OVERLAY_WISH_TASKS) {
    return { ok: false, error: "too_many_wish_tasks" };
  }
  const clean = {};
  for (const key of keys) {
    if (!NUMERIC_ID_RE.test(key)) {
      return { ok: false, error: `invalid_wish_task_id:${key}` };
    }
    const checked = validateWishTaskEntry(rawTasks[key]);
    if (!checked.ok) {
      return checked;
    }
    clean[key] = checked.value;
  }
  return { ok: true, value: clean };
}

function validateWishGuideEntry(entry) {
  if (!isPlainObject(entry) || Object.keys(entry).length === 0) {
    return { ok: false, error: "invalid_wish_guide_entry" };
  }
  for (const k of Object.keys(entry)) {
    if (!OVERLAY_WISH_GUIDE_KEYS.has(k)) {
      return { ok: false, error: `unknown_wish_guide_key:${k}` };
    }
  }
  if (typeof entry.headline !== "string" || !entry.headline.trim() || !isCleanDictText(entry.headline, 120)) {
    return { ok: false, error: "invalid_wish_guide_headline" };
  }
  const clean = { headline: entry.headline.trim() };
  for (const [sk, maxLen] of [["wish_name", 24], ["short", 48]]) {
    if (entry[sk] !== undefined) {
      if (!isCleanDictText(entry[sk], maxLen)) {
        return { ok: false, error: `invalid_wish_guide_${sk}` };
      }
      clean[sk] = entry[sk].trim();
    }
  }
  if (entry.trigger_views !== undefined) {
    if (!Array.isArray(entry.trigger_views) || entry.trigger_views.length > 16) {
      return { ok: false, error: "invalid_wish_guide_trigger_views" };
    }
    const cleanTvs = [];
    for (const tv of entry.trigger_views) {
      if (typeof tv !== "string" || !tv.trim() || !isCleanDictText(tv, 64)) {
        return { ok: false, error: "invalid_wish_guide_trigger_views" };
      }
      cleanTvs.push(tv.trim());
    }
    clean.trigger_views = cleanTvs;
  }
  return { ok: true, value: clean };
}

function validateOverlayWishGuides(rawGuides) {
  if (rawGuides === undefined) {
    return { ok: true, value: {} };
  }
  if (!isPlainObject(rawGuides)) {
    return { ok: false, error: "invalid_wish_guides" };
  }
  const keys = Object.keys(rawGuides);
  if (keys.length > MAX_OVERLAY_WISH_GUIDES) {
    return { ok: false, error: "too_many_wish_guides" };
  }
  const clean = {};
  for (const key of keys) {
    if (!NUMERIC_ID_RE.test(key)) {
      return { ok: false, error: `invalid_wish_guide_id:${key}` };
    }
    const checked = validateWishGuideEntry(rawGuides[key]);
    if (!checked.ok) {
      return checked;
    }
    clean[key] = checked.value;
  }
  return { ok: true, value: clean };
}

function validateSkillOverrideEntry(rawEntry) {
  if (!isPlainObject(rawEntry) || Object.keys(rawEntry).length === 0) {
    return { ok: false, error: "invalid_skill_override_entry" };
  }
  for (const k of Object.keys(rawEntry)) {
    if (!OVERLAY_SKILL_OVERRIDE_KEYS.has(k)) {
      return { ok: false, error: `unknown_skill_override_key:${k}` };
    }
  }
  const clean = {};
  if (rawEntry.name !== undefined && rawEntry.name !== null) {
    if (typeof rawEntry.name !== "string" || !rawEntry.name.trim() || !isCleanDictText(rawEntry.name.trim(), 24)) {
      return { ok: false, error: "invalid_skill_override_name" };
    }
    clean.name = rawEntry.name.trim();
  }
  if (rawEntry.rarity !== undefined && rawEntry.rarity !== null) {
    if (typeof rawEntry.rarity !== "string" || !OVERLAY_SKILL_RARITIES.has(rawEntry.rarity)) {
      return { ok: false, error: "invalid_skill_override_rarity" };
    }
    clean.rarity = rawEntry.rarity;
  }
  if (rawEntry.quality !== undefined && rawEntry.quality !== null) {
    if (!Number.isInteger(rawEntry.quality) || rawEntry.quality < 1 || rawEntry.quality > 4) {
      return { ok: false, error: "invalid_skill_override_quality" };
    }
    clean.quality = rawEntry.quality;
  }
  if (rawEntry.role_tag !== undefined && rawEntry.role_tag !== null) {
    if (typeof rawEntry.role_tag !== "string" || !OVERLAY_SKILL_ROLE_TAGS.has(rawEntry.role_tag)) {
      return { ok: false, error: "invalid_skill_override_role_tag" };
    }
    clean.role_tag = rawEntry.role_tag;
  }
  for (const [sk, maxLen] of [
    ["desc", 240],
    ["short_desc", 120],
    ["notes", 120],
  ]) {
    if (rawEntry[sk] !== undefined && rawEntry[sk] !== null) {
      if (typeof rawEntry[sk] !== "string" || !isCleanDictText(rawEntry[sk].trim(), maxLen)) {
        return { ok: false, error: `invalid_skill_override_${sk}` };
      }
      clean[sk] = rawEntry[sk].trim();
    }
  }
  for (const bk of ["is_action_card", "disable_mismatch"]) {
    if (rawEntry[bk] !== undefined && rawEntry[bk] !== null) {
      if (typeof rawEntry[bk] !== "boolean") {
        return { ok: false, error: `invalid_skill_override_${bk}` };
      }
      clean[bk] = rawEntry[bk];
    }
  }
  for (const stKey of ["card_style", "preferred_style"]) {
    if (rawEntry[stKey] !== undefined && rawEntry[stKey] !== null) {
      if (typeof rawEntry[stKey] !== "string" || !OVERLAY_SKILL_STYLES.has(rawEntry[stKey])) {
        return { ok: false, error: `invalid_skill_override_${stKey}` };
      }
      clean[stKey] = rawEntry[stKey];
    }
  }
  for (const [lk, allowedSet, maxN] of [
    ["preferred_roles", OVERLAY_SKILL_DUTY_ROLES, 4],
    ["required_positions", OVERLAY_SKILL_POSITIONS, 5],
    ["bonus_positions", OVERLAY_SKILL_POSITIONS, 5],
    ["preferred_attrs", OVERLAY_SKILL_ATTRS, 6],
    ["shot_actions", OVERLAY_SKILL_SHOT_ACTIONS, 5],
  ]) {
    if (rawEntry[lk] !== undefined && rawEntry[lk] !== null) {
      if (!Array.isArray(rawEntry[lk]) || rawEntry[lk].length > maxN) {
        return { ok: false, error: `invalid_skill_override_${lk}` };
      }
      const dedup = [];
      for (const elem of rawEntry[lk]) {
        if (typeof elem !== "string" || !allowedSet.has(elem)) {
          return { ok: false, error: `invalid_skill_override_${lk}` };
        }
        if (!dedup.includes(elem)) dedup.push(elem);
      }
      clean[lk] = dedup;
    }
  }
  if (rawEntry.action_attr_weights !== undefined && rawEntry.action_attr_weights !== null) {
    if (!isPlainObject(rawEntry.action_attr_weights)) {
      return { ok: false, error: "invalid_skill_override_action_attr_weights" };
    }
    const awKeys = Object.keys(rawEntry.action_attr_weights);
    if (awKeys.length < 1 || awKeys.length > 6) {
      return { ok: false, error: "invalid_skill_override_action_attr_weights" };
    }
    const cleanAw = {};
    for (const ak of awKeys) {
      const av = rawEntry.action_attr_weights[ak];
      if (!OVERLAY_SKILL_ATTRS.has(ak) || !Number.isInteger(av) || av < 1 || av > 200) {
        return { ok: false, error: "invalid_skill_override_action_attr_weights" };
      }
      cleanAw[ak] = av;
    }
    clean.action_attr_weights = cleanAw;
  }
  if (rawEntry.skill_trigger_domain !== undefined && rawEntry.skill_trigger_domain !== null) {
    if (typeof rawEntry.skill_trigger_domain !== "string" || !OVERLAY_SKILL_DOMAINS.has(rawEntry.skill_trigger_domain)) {
      return { ok: false, error: "invalid_skill_override_domain" };
    }
    clean.skill_trigger_domain = rawEntry.skill_trigger_domain;
  }
  if (rawEntry.stance_zone !== undefined && rawEntry.stance_zone !== null) {
    if (typeof rawEntry.stance_zone !== "string" || !OVERLAY_SKILL_STANCE_ZONES.has(rawEntry.stance_zone)) {
      return { ok: false, error: "invalid_skill_override_stance_zone" };
    }
    clean.stance_zone = rawEntry.stance_zone;
  }
  for (const ik of ["rank", "pt_cost"]) {
    if (rawEntry[ik] !== undefined && rawEntry[ik] !== null) {
      if (!Number.isInteger(rawEntry[ik]) || rawEntry[ik] < 0 || rawEntry[ik] > 200) {
        return { ok: false, error: `invalid_skill_override_${ik}` };
      }
      clean[ik] = rawEntry[ik];
    }
  }
  if (Object.keys(clean).length === 0) {
    return { ok: false, error: "empty_skill_override_entry" };
  }
  return { ok: true, value: clean };
}

function validateOverlaySkillOverrides(rawSkills) {
  if (rawSkills === undefined) {
    return { ok: true, value: {} };
  }
  if (!isPlainObject(rawSkills)) {
    return { ok: false, error: "invalid_skill_overrides" };
  }
  const keys = Object.keys(rawSkills);
  if (keys.length > MAX_OVERLAY_SKILL_OVERRIDES) {
    return { ok: false, error: "too_many_skill_overrides" };
  }
  const clean = {};
  for (const key of keys) {
    if (!NUMERIC_ID_RE.test(key)) {
      return { ok: false, error: `invalid_skill_override_id:${key}` };
    }
    const checked = validateSkillOverrideEntry(rawSkills[key]);
    if (!checked.ok) {
      return checked;
    }
    clean[key] = checked.value;
  }
  return { ok: true, value: clean };
}

function validateOverlayVerifiedOverrides(rawOverrides) {
  if (rawOverrides === undefined) {
    return { ok: true, value: {} };
  }
  if (!isPlainObject(rawOverrides)) {
    return { ok: false, error: "invalid_verified_overrides" };
  }
  const clean = {};
  for (const bucketName of Object.keys(rawOverrides)) {
    if (!OVERLAY_VERIFIED_OVERRIDE_BUCKETS.has(bucketName)) {
      return { ok: false, error: `unknown_verified_override_bucket:${bucketName}` };
    }
    const bVal = rawOverrides[bucketName];
    if (!isPlainObject(bVal)) {
      return { ok: false, error: `invalid_verified_override_bucket:${bucketName}` };
    }
    if (bucketName === "store_items" || bucketName === "gasha_specs") {
      const cleanSub = {};
      for (const fam of Object.keys(bVal)) {
        if (!OVERLAY_VERIFIED_OVERRIDE_CHAPTERS.has(fam)) {
          return { ok: false, error: `unknown_verified_override_fam:${fam}` };
        }
        const famMap = bVal[fam];
        if (!isPlainObject(famMap)) {
          return { ok: false, error: `invalid_verified_override_fam:${fam}` };
        }
        const itemKeys = Object.keys(famMap);
        if (itemKeys.length > MAX_OVERLAY_VERIFIED_OVERRIDES_PER_BUCKET) {
          return { ok: false, error: `too_many_verified_overrides:${bucketName}` };
        }
        const famClean = {};
        for (const itemKey of itemKeys) {
          if (bucketName === "gasha_specs" && fam === "blizzard") {
            if (!BLIZZARD_GASHA_KEY_RE.test(itemKey)) {
              return { ok: false, error: `invalid_verified_override_id:${itemKey}` };
            }
          } else if (!NUMERIC_ID_RE.test(itemKey)) {
            return { ok: false, error: `invalid_verified_override_id:${itemKey}` };
          }
          const rawEntry = famMap[itemKey];
          if (!isPlainObject(rawEntry)) {
            return { ok: false, error: "invalid_verified_override_entry" };
          }
          const normMax = normalizeAppVersion(rawEntry.max_client_version);
          if (!normMax) {
            return { ok: false, error: "invalid_verified_override_max_client_version" };
          }
          const body = {};
          for (const k of Object.keys(rawEntry)) {
            if (k !== "max_client_version") body[k] = rawEntry[k];
          }
          const checked =
            bucketName === "store_items"
              ? validateStoreItemEntry(body)
              : validateGashaSpecEntry(body);
          if (!checked.ok) {
            return checked;
          }
          famClean[itemKey] = { ...checked.value, max_client_version: normMax };
        }
        if (Object.keys(famClean).length > 0) {
          cleanSub[fam] = famClean;
        }
      }
      if (Object.keys(cleanSub).length > 0) {
        clean[bucketName] = cleanSub;
      }
    } else {
      const itemKeys = Object.keys(bVal);
      if (itemKeys.length > MAX_OVERLAY_VERIFIED_OVERRIDES_PER_BUCKET) {
        return { ok: false, error: `too_many_verified_overrides:${bucketName}` };
      }
      const flatClean = {};
      for (const itemKey of itemKeys) {
        if (!NUMERIC_ID_RE.test(itemKey)) {
          return { ok: false, error: `invalid_verified_override_id:${itemKey}` };
        }
        const rawEntry = bVal[itemKey];
        if (!isPlainObject(rawEntry)) {
          return { ok: false, error: "invalid_verified_override_entry" };
        }
        const normMax = normalizeAppVersion(rawEntry.max_client_version);
        if (!normMax) {
          return { ok: false, error: "invalid_verified_override_max_client_version" };
        }
        const body = {};
        for (const k of Object.keys(rawEntry)) {
          if (k !== "max_client_version") body[k] = rawEntry[k];
        }
        const checked =
          bucketName === "event_choices"
            ? validateEventChoiceEntry(body)
            : validateWishTaskEntry(body);
        if (!checked.ok) {
          return checked;
        }
        flatClean[itemKey] = { ...checked.value, max_client_version: normMax };
      }
      if (Object.keys(flatClean).length > 0) {
        clean[bucketName] = flatClean;
      }
    }
  }
  return { ok: true, value: clean };
}

function validateOverlaySig(rawSig) {
  if (rawSig === undefined || rawSig === null) {
    return { ok: true, value: "" };
  }
  if (typeof rawSig !== "string" || !SIG_STR_RE.test(rawSig)) {
    return { ok: false, error: "invalid_sig" };
  }
  return { ok: true, value: rawSig };
}

function deriveNextDictVersion(currentVersion, nowMs = Date.now()) {
  const today = getBeijingDay(nowMs);
  const cur = String(currentVersion || "").trim();
  const m = cur.match(/^([0-9]{4}-[0-9]{2}-[0-9]{2})\.([0-9]+)$/);
  if (m && m[1] === today) {
    const nextSeq = Number.parseInt(m[2], 10) + 1;
    return `${today}.${nextSeq}`;
  }
  return `${today}.1`;
}

async function handleDictObserveRequest(request, env) {
  const noStore = { "Cache-Control": "no-store" };

  const expectedKey = String((env && env.APP_KEY) || "").trim();
  if (expectedKey) {
    const gotKey = (request.headers.get("X-App-Key") || "").trim();
    if (!timingSafeEqual(gotKey, expectedKey)) {
      return jsonResp({ ok: false, error: "Unauthorized app key" }, 403, noStore);
    }
  }

  const clientIp = getClientIp(request);
  if (!checkRateLimitBucket(dictObserveIpBuckets, clientIp, DICT_OBSERVE_RATE_MAX_REQ)) {
    return jsonResp({ ok: false, error: "rate_limited" }, 429, noStore);
  }

  const contentLen = Number(request.headers.get("Content-Length") || "0");
  if (Number.isFinite(contentLen) && contentLen > MAX_DICT_OBSERVE_BODY_BYTES) {
    return jsonResp(
      { ok: false, error: "payload_too_large", max_bytes: MAX_DICT_OBSERVE_BODY_BYTES },
      413,
      noStore
    );
  }

  let rawText = "";
  try {
    rawText = await request.text();
  } catch {
    return jsonResp({ ok: false, error: "invalid_body" }, 400, noStore);
  }
  if (new TextEncoder().encode(rawText).byteLength > MAX_DICT_OBSERVE_BODY_BYTES) {
    return jsonResp(
      { ok: false, error: "payload_too_large", max_bytes: MAX_DICT_OBSERVE_BODY_BYTES },
      413,
      noStore
    );
  }

  let body;
  try {
    body = JSON.parse(rawText);
  } catch {
    return jsonResp({ ok: false, error: "invalid_json" }, 400, noStore);
  }
  if (!isPlainObject(body)) {
    return jsonResp({ ok: false, error: "invalid_json" }, 400, noStore);
  }

  const topKeys = Object.keys(body);
  if (topKeys.length !== OBSERVE_TOP_KEYS.size) {
    return jsonResp({ ok: false, error: "invalid_top_keys" }, 400, noStore);
  }
  for (const k of topKeys) {
    if (!OBSERVE_TOP_KEYS.has(k)) {
      return jsonResp({ ok: false, error: `unknown_top_key:${k}` }, 400, noStore);
    }
  }

  if (body.schema !== 1) {
    return jsonResp({ ok: false, error: "invalid_schema" }, 400, noStore);
  }
  const appVersion = normalizeAppVersion(body.app_version);
  if (!appVersion) {
    return jsonResp({ ok: false, error: "invalid_app_version" }, 400, noStore);
  }
  if (typeof body.dict_version !== "string" || !DICT_VERSION_RE.test(body.dict_version)) {
    return jsonResp({ ok: false, error: "invalid_dict_version" }, 400, noStore);
  }
  const clientDictVersion = body.dict_version;
  if (typeof body.device_hash !== "string" || !DEVICE_HASH_RE.test(body.device_hash)) {
    return jsonResp({ ok: false, error: "invalid_device_hash" }, 400, noStore);
  }
  const deviceHash = body.device_hash;

  if (!Array.isArray(body.items) || body.items.length < 1 || body.items.length > MAX_DICT_OBSERVE_ITEMS) {
    return jsonResp({ ok: false, error: "invalid_items" }, 400, noStore);
  }

  const validatedItems = [];
  for (let i = 0; i < body.items.length; i++) {
    const res = validateObserveItem(body.items[i]);
    if (!res.ok) {
      return jsonResp({ ok: false, error: res.error, item_index: i }, 400, noStore);
    }
    validatedItems.push(res.item);
  }

  if (!env || !env.STATS_DB) {
    return jsonResp({ ok: false, error: "dict_storage_unavailable" }, 503, noStore);
  }

  try {
    const activeRow = await fetchActiveOverlayRow(env.STATS_DB);
    const ingestEnabled = activeRow ? Number(activeRow.ingest_enabled) !== 0 : true;
    const activeDictVersion = activeRow ? String(activeRow.dict_version || "0") : "0";
    const minClientVersion =
      activeRow && activeRow.min_client_version
        ? normalizeAppVersion(String(activeRow.min_client_version)) || DEFAULT_MIN_CLIENT_VERSION
        : DEFAULT_MIN_CLIENT_VERSION;

    if (!ingestEnabled) {
      return jsonResp(
        {
          ok: true,
          accepted: 0,
          deduplicated: 0,
          ingest_enabled: false,
          dict_version: activeDictVersion,
        },
        200,
        noStore
      );
    }

    if (compareSemver(appVersion, minClientVersion) < 0) {
      return jsonResp(
        {
          ok: true,
          accepted: 0,
          deduplicated: 0,
          ingest_enabled: true,
          min_client_version: minClientVersion,
          dict_version: activeDictVersion,
          reason: "client_version_too_old",
        },
        200,
        noStore
      );
    }

    const nowMs = Date.now();
    const day = getBeijingDay(nowMs);
    const createdAt = new Date(nowMs).toISOString();
    const ipDayHash = await computeDailyHash(clientIp, day, "dict", env.STATS_SALT);

    let accepted = 0;
    let deduplicated = 0;
    const insertSql =
      "INSERT OR IGNORE INTO dict_observations " +
      "(obs_key, obs_kind, chapter_family, app_version, dict_version, device_hash, ip_day_hash, clean_grade, conflict_local, payload_json, day, created_at) " +
      "VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)";

    for (const item of validatedItems) {
      const writeRes = await env.STATS_DB.prepare(insertSql)
        .bind(
          item.obs_key,
          item.obs_kind,
          item.chapter_family,
          appVersion,
          clientDictVersion,
          deviceHash,
          ipDayHash,
          item.clean_grade,
          item.conflict_local,
          item.payload_json,
          day,
          createdAt
        )
        .run();
      const changes = Number(writeRes?.meta?.changes ?? writeRes?.changes ?? 0);
      if (changes > 0) {
        accepted += 1;
        if (item.obs_kind === "skill_choice") {
          try {
            const pl = JSON.parse(item.payload_json);
            const charId = Number(pl.main_char_id || 0);
            const skillMode = String(pl.skill_mode || "");
            const pickedId = Number(pl.picked_skill_id || 0);
            const pickedStyle = String(pl.picked_style_key || "second");
            const top1Id = Number(pl.top1_skill_id || 0);
            const top1Style = String(pl.top1_style_key || "best");
            const isOverride = Boolean(pl.is_override);
            const candIds = Array.isArray(pl.cand_skill_ids) ? pl.cand_skill_ids : [];
            const mismatchSet = new Set(Array.isArray(pl.cand_mismatch_ids) ? pl.cand_mismatch_ids.map(Number) : []);
            const warnSet = new Set(Array.isArray(pl.cand_warn_ids) ? pl.cand_warn_ids.map(Number) : []);
            if (charId > 0 && pickedId > 0 && SKILL_CHOICE_MODES.has(skillMode) && candIds.length >= 2) {
              const upsertSql =
                "INSERT INTO skill_choice_stats " +
                "(day, app_version, char_id, skill_id, skill_mode, style_key, shown_cnt, picked_cnt, override_picked_cnt) " +
                "VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9) " +
                "ON CONFLICT(day, app_version, char_id, skill_id, skill_mode, style_key) DO UPDATE SET " +
                "shown_cnt = shown_cnt + excluded.shown_cnt, " +
                "picked_cnt = picked_cnt + excluded.picked_cnt, " +
                "override_picked_cnt = override_picked_cnt + excluded.override_picked_cnt";
              const seenCands = new Set();
              for (const rawSid of candIds) {
                const sid = Number(rawSid || 0);
                if (sid <= 0 || seenCands.has(sid)) continue;
                seenCands.add(sid);
                let styleKey = "second";
                if (sid === pickedId) styleKey = pickedStyle;
                else if (sid === top1Id) styleKey = top1Style;
                else if (mismatchSet.has(sid)) styleKey = "mismatch";
                else if (warnSet.has(sid)) styleKey = "warn";
                if (!SKILL_CHOICE_STYLE_KEYS.has(styleKey)) styleKey = "second";
                const pickedInc = sid === pickedId ? 1 : 0;
                const overrideInc = sid === pickedId && isOverride ? 1 : 0;
                await env.STATS_DB.prepare(upsertSql)
                  .bind(day, appVersion, charId, sid, skillMode, styleKey, 1, pickedInc, overrideInc)
                  .run();
              }
            }
          } catch (radarErr) {
            logWorkerError("dict_skill_radar_upsert_failed", radarErr);
          }
        }
      } else {
        deduplicated += 1;
      }
    }

    return jsonResp(
      {
        ok: true,
        accepted,
        deduplicated,
        ingest_enabled: true,
        dict_version: activeDictVersion,
      },
      200,
      noStore
    );
  } catch (err) {
    logWorkerError("dict_observe_failed", err);
    return jsonResp({ ok: false, error: "dict_storage_error" }, 500, noStore);
  }
}

async function handleDictOverlayGetRequest(request, env, ctx) {
  const ifNoneMatch = request.headers.get("If-None-Match") || "";
  const cacheControl = `public, max-age=${DICT_OVERLAY_CACHE_TTL_SEC}`;
  const cache = getEdgeCache();
  const cacheKey = new Request(DICT_OVERLAY_CACHE_URL, { method: "GET" });

  if (cache) {
    try {
      const hit = await cache.match(cacheKey);
      if (hit) {
        const hitEtag = normalizeEtagToken(hit.headers.get("ETag") || "");
        if (hitEtag) {
          const etagHeader = `"${hitEtag}"`;
          if (ifNoneMatchMatches(ifNoneMatch, hitEtag)) {
            return new Response(null, {
              status: 304,
              headers: {
                ETag: etagHeader,
                "Cache-Control": cacheControl,
                "X-HoopCoach-Cache": "HIT",
                ...corsHeaders(),
              },
            });
          }
          const bodyText = request.method === "HEAD" ? null : await hit.text();
          return new Response(bodyText, {
            status: 200,
            headers: {
              "Content-Type": "application/json; charset=utf-8",
              ETag: etagHeader,
              "Cache-Control": cacheControl,
              "X-HoopCoach-Cache": "HIT",
              ...corsHeaders(),
            },
          });
        }
      }
    } catch (err) {
      logWorkerError("dict_overlay_cache_read_failed", err);
    }
  }

  let payloadText = "";
  let sha256 = "";

  try {
    const activeRow = env && env.STATS_DB ? await fetchActiveOverlayRow(env.STATS_DB) : null;
    if (activeRow && typeof activeRow.payload_json === "string" && activeRow.payload_json.trim()) {
      const parsed = JSON.parse(activeRow.payload_json);
      if (isPlainObject(parsed)) {
        const rowSha = typeof activeRow.sha256 === "string" && /^[0-9a-f]{64}$/.test(activeRow.sha256)
          ? activeRow.sha256
          : await computeOverlaySha256(parsed);
        sha256 = rowSha;
        payloadText = activeRow.payload_json;
      }
    }
  } catch (err) {
    logWorkerError("dict_overlay_db_read_failed", err);
  }

  if (!payloadText || !sha256) {
    const emptyOverlay = await buildDefaultEmptyOverlay();
    sha256 = emptyOverlay.sha256;
    payloadText = stringifyCanonicalJson(emptyOverlay);
  }

  const etagHeader = `"${sha256}"`;
  if (cache) {
    const toStore = new Response(payloadText, {
      status: 200,
      headers: {
        "Content-Type": "application/json; charset=utf-8",
        ETag: etagHeader,
        "Cache-Control": cacheControl,
      },
    });
    const putTask = cache.put(cacheKey, toStore).catch(() => {});
    if (ctx && typeof ctx.waitUntil === "function") {
      ctx.waitUntil(putTask);
    } else {
      await putTask;
    }
  }

  if (ifNoneMatchMatches(ifNoneMatch, sha256)) {
    return new Response(null, {
      status: 304,
      headers: {
        ETag: etagHeader,
        "Cache-Control": cacheControl,
        "X-HoopCoach-Cache": "MISS",
        ...corsHeaders(),
      },
    });
  }

  return new Response(request.method === "HEAD" ? null : payloadText, {
    status: 200,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      ETag: etagHeader,
      "Cache-Control": cacheControl,
      "X-HoopCoach-Cache": "MISS",
      ...corsHeaders(),
    },
  });
}

async function handleDictCandidatesRequest(request, env) {
  const noStore = { "Cache-Control": "no-store" };
  if (!isAuthorizedStatsAdmin(request, env)) {
    return jsonResp({ ok: false, error: "Unauthorized" }, 403, noStore);
  }
  if (!env || !env.STATS_DB) {
    return jsonResp({ ok: false, error: "dict_storage_unavailable" }, 503, noStore);
  }

  const url = new URL(request.url);
  const rawDays = Number(url.searchParams.get("days") || "14");
  const days = Math.max(1, Math.min(90, Number.isFinite(rawDays) ? Math.floor(rawDays) : 14));

  const kindParam = (url.searchParams.get("kind") || "").trim();
  if (kindParam && !CANDIDATES_KIND_RE.test(kindParam)) {
    return jsonResp({ ok: false, error: "invalid_kind" }, 400, noStore);
  }

  const rawConflict = (url.searchParams.get("conflict_only") || "0").trim().toLowerCase();
  let conflictOnly = false;
  if (rawConflict === "1" || rawConflict === "true") {
    conflictOnly = true;
  } else if (rawConflict === "0" || rawConflict === "false" || rawConflict === "") {
    conflictOnly = false;
  } else {
    return jsonResp({ ok: false, error: "invalid_conflict_only" }, 400, noStore);
  }

  const obsKeyParam = (url.searchParams.get("obs_key") || "").trim();
  if (obsKeyParam && obsKeyParam.length > 64) {
    return jsonResp({ ok: false, error: "invalid_obs_key" }, 400, noStore);
  }

  const rawMinAppVersion = (url.searchParams.get("min_app_version") || "").trim();
  let minAppVersion = "";
  if (rawMinAppVersion) {
    const normMinApp = normalizeAppVersion(rawMinAppVersion);
    if (!normMinApp) {
      return jsonResp({ ok: false, error: "invalid_min_app_version" }, 400, noStore);
    }
    minAppVersion = normMinApp;
  }

  const rawLimit = Number(url.searchParams.get("limit") || "200");
  const limit = Math.max(1, Math.min(500, Number.isFinite(rawLimit) ? Math.floor(rawLimit) : 200));

  const rawSampleLimit = Number(url.searchParams.get("sample_limit") || "50");
  const sampleLimit = Math.max(
    1,
    Math.min(100, Number.isFinite(rawSampleLimit) ? Math.floor(rawSampleLimit) : 50)
  );

  const nowMs = Date.now();
  const sinceDay = getBeijingDay(nowMs - (days - 1) * 86400 * 1000);

  try {
    const activeRow = await fetchActiveOverlayRow(env.STATS_DB);
    let activeOverlay;
    if (activeRow) {
      activeOverlay = {
        dict_version: String(activeRow.dict_version || "0"),
        sha256: String(activeRow.sha256 || ""),
        ingest_enabled: Number(activeRow.ingest_enabled) !== 0,
        min_client_version: String(activeRow.min_client_version || DEFAULT_MIN_CLIENT_VERSION),
        notes: String(activeRow.notes || ""),
        published_at: String(activeRow.published_at || ""),
      };
    } else {
      const empty = await buildDefaultEmptyOverlay();
      activeOverlay = {
        dict_version: empty.dict_version,
        sha256: empty.sha256,
        ingest_enabled: empty.ingest_enabled,
        min_client_version: empty.min_client_version,
        notes: empty.notes,
        published_at: empty.published_at,
      };
    }

    const whereClauses = ["day >= ?1"];
    const aggArgs = [sinceDay];
    if (kindParam) {
      aggArgs.push(kindParam);
      whereClauses.push(`obs_kind = ?${aggArgs.length}`);
    }
    if (conflictOnly) {
      whereClauses.push("conflict_local = 1");
    }
    if (obsKeyParam) {
      aggArgs.push(obsKeyParam);
      whereClauses.push(`obs_key = ?${aggArgs.length}`);
    }
    aggArgs.push(limit + 1);
    const limitPlaceholder = `?${aggArgs.length}`;

    const aggSql =
      "SELECT obs_key, obs_kind, chapter_family, " +
      "COUNT(*) AS total_rows, " +
      "COUNT(DISTINCT device_hash) AS distinct_devices, " +
      "COUNT(DISTINCT ip_day_hash) AS distinct_ip_days, " +
      "SUM(CASE WHEN clean_grade = 'gold' THEN 1 ELSE 0 END) AS gold_count, " +
      "SUM(CASE WHEN clean_grade = 'silver' THEN 1 ELSE 0 END) AS silver_count, " +
      "SUM(CASE WHEN clean_grade = 'info_only' THEN 1 ELSE 0 END) AS info_only_count, " +
      "SUM(CASE WHEN conflict_local = 1 THEN 1 ELSE 0 END) AS conflict_count, " +
      "GROUP_CONCAT(DISTINCT app_version) AS app_versions_csv, " +
      "MAX(day) AS latest_day " +
      `FROM dict_observations WHERE ${whereClauses.join(" AND ")} ` +
      "GROUP BY obs_key, obs_kind, chapter_family " +
      "ORDER BY conflict_count DESC, distinct_devices DESC, total_rows DESC, latest_day DESC " +
      `LIMIT ${limitPlaceholder}`;

    const aggRes = await env.STATS_DB.prepare(aggSql).bind(...aggArgs).all();
    const rawAggRows = aggRes?.results || [];
    const truncated = rawAggRows.length > limit;
    const aggRows = truncated ? rawAggRows.slice(0, limit) : rawAggRows;

    const sampleSql =
      "SELECT app_version, dict_version, device_hash, ip_day_hash, clean_grade, conflict_local, payload_json, day, created_at " +
      "FROM dict_observations " +
      "WHERE day >= ?1 AND obs_key = ?2 AND obs_kind = ?3 AND chapter_family = ?4 " +
      (conflictOnly ? "AND conflict_local = 1 " : "") +
      "ORDER BY created_at DESC, id DESC LIMIT ?5";

    const sampleResultsByIdx = [];
    const CHUNK_SIZE = 50;
    for (let offset = 0; offset < aggRows.length; offset += CHUNK_SIZE) {
      const slice = aggRows.slice(offset, offset + CHUNK_SIZE);
      const stmts = slice.map((r) =>
        env.STATS_DB.prepare(sampleSql).bind(
          sinceDay,
          r.obs_key,
          r.obs_kind,
          r.chapter_family,
          sampleLimit
        )
      );
      const batchOut = await env.STATS_DB.batch(stmts);
      for (const res of batchOut) {
        sampleResultsByIdx.push(res?.results || []);
      }
    }

    const candidates = aggRows.map((r, idx) => {
      const sampleRows = sampleResultsByIdx[idx] || [];
      const versionSet = new Set();
      if (typeof r.app_versions_csv === "string" && r.app_versions_csv) {
        for (const v of r.app_versions_csv.split(",")) {
          const trimmed = v.trim();
          if (trimmed) versionSet.add(trimmed);
        }
      }
      const samples = sampleRows
        .filter((sr) => !minAppVersion || compareSemver(String(sr.app_version || ""), minAppVersion) >= 0)
        .map((sr) => {
          if (sr.app_version) versionSet.add(String(sr.app_version));
          let parsedPayload = {};
          try {
            parsedPayload = JSON.parse(String(sr.payload_json || "{}"));
          } catch {
            parsedPayload = {};
          }
          return {
            app_version: String(sr.app_version || ""),
            dict_version: String(sr.dict_version || ""),
            device_hash: String(sr.device_hash || ""),
            ip_day_hash: String(sr.ip_day_hash || ""),
            clean_grade: String(sr.clean_grade || ""),
            conflict_local: Number(sr.conflict_local || 0),
            day: String(sr.day || ""),
            created_at: String(sr.created_at || ""),
            payload: parsedPayload,
          };
        });
      const appVersions = Array.from(versionSet)
        .filter((v) => !minAppVersion || compareSemver(v, minAppVersion) >= 0)
        .sort((a, b) => compareSemver(b, a));
      if (minAppVersion) {
        const devSet = new Set(samples.map((s) => s.device_hash));
        const ipSet = new Set(samples.map((s) => s.ip_day_hash));
        return {
          obs_key: String(r.obs_key || ""),
          obs_kind: String(r.obs_kind || ""),
          chapter_family: String(r.chapter_family || ""),
          total_rows: samples.length,
          distinct_devices: devSet.size,
          distinct_ip_days: ipSet.size,
          gold_count: samples.filter((s) => s.clean_grade === "gold").length,
          silver_count: samples.filter((s) => s.clean_grade === "silver").length,
          info_only_count: samples.filter((s) => s.clean_grade === "info_only").length,
          conflict_count: samples.filter((s) => s.conflict_local === 1).length,
          app_versions: appVersions,
          latest_day: samples.length > 0 ? samples[0].day : "",
          samples,
        };
      }
      return {
        obs_key: String(r.obs_key || ""),
        obs_kind: String(r.obs_kind || ""),
        chapter_family: String(r.chapter_family || ""),
        total_rows: Number(r.total_rows || 0),
        distinct_devices: Number(r.distinct_devices || 0),
        distinct_ip_days: Number(r.distinct_ip_days || 0),
        gold_count: Number(r.gold_count || 0),
        silver_count: Number(r.silver_count || 0),
        info_only_count: Number(r.info_only_count || 0),
        conflict_count: Number(r.conflict_count || 0),
        app_versions: appVersions,
        latest_day: String(r.latest_day || ""),
        samples,
      };
    });
    const filteredCandidates = minAppVersion
      ? candidates.filter((c) => c.total_rows > 0)
      : candidates;

    return jsonResp(
      {
        ok: true,
        days,
        since_day: sinceDay,
        limit,
        truncated,
        active_overlay: activeOverlay,
        candidates: filteredCandidates,
      },
      200,
      noStore
    );
  } catch (err) {
    logWorkerError("dict_candidates_failed", err);
    return jsonResp({ ok: false, error: "dict_query_error" }, 500, noStore);
  }
}

async function handleDictSkillRadarRequest(request, env) {
  const noStore = { "Cache-Control": "no-store" };
  if (!isAuthorizedStatsAdmin(request, env)) {
    return jsonResp({ ok: false, error: "Unauthorized" }, 403, noStore);
  }
  if (!env || !env.STATS_DB) {
    return jsonResp({ ok: false, error: "dict_storage_unavailable" }, 503, noStore);
  }

  const url = new URL(request.url);
  const days = Math.max(1, Math.min(90, Number.parseInt(url.searchParams.get("days") || "14", 10) || 14));
  const modeParam = (url.searchParams.get("mode") || "").trim().toLowerCase();
  if (modeParam && !SKILL_CHOICE_MODES.has(modeParam)) {
    return jsonResp({ ok: false, error: "invalid_mode" }, 400, noStore);
  }
  const charParam = (url.searchParams.get("char_id") || "").trim();
  let charIdFilter = 0;
  if (charParam) {
    if (!NUMERIC_ID_RE.test(charParam)) {
      return jsonResp({ ok: false, error: "invalid_char_id" }, 400, noStore);
    }
    charIdFilter = Number.parseInt(charParam, 10);
  }
  const minShown = Math.max(
    1,
    Math.min(1000, Number.parseInt(url.searchParams.get("min_shown") || "3", 10) || 3)
  );
  const onlyAnomalies = ["1", "true", "yes"].includes(
    (url.searchParams.get("only_anomalies") || "").trim().toLowerCase()
  );
  const limit = Math.max(
    1,
    Math.min(200, Number.parseInt(url.searchParams.get("limit") || "50", 10) || 50)
  );

  const sinceDay = getBeijingDay(Date.now() - (days - 1) * 86400 * 1000);
  const whereParts = ["day >= ?1"];
  const binds = [sinceDay];
  if (modeParam) {
    binds.push(modeParam);
    whereParts.push(`skill_mode = ?${binds.length}`);
  }
  if (charIdFilter > 0) {
    binds.push(charIdFilter);
    whereParts.push(`char_id = ?${binds.length}`);
  }

  const sql =
    "SELECT char_id, skill_id, skill_mode, style_key, " +
    "SUM(shown_cnt) AS shown_cnt, SUM(picked_cnt) AS picked_cnt, " +
    "SUM(override_picked_cnt) AS override_picked_cnt, MAX(day) AS latest_day " +
    `FROM skill_choice_stats WHERE ${whereParts.join(" AND ")} ` +
    "GROUP BY char_id, skill_id, skill_mode, style_key";

  try {
    const res = await env.STATS_DB.prepare(sql).bind(...binds).all();
    const rawRows = Array.isArray(res?.results) ? res.results : [];
    const enriched = [];
    for (const r of rawRows) {
      const shown = Number(r.shown_cnt || 0);
      if (shown < minShown) continue;
      const picked = Number(r.picked_cnt || 0);
      const ovPicked = Number(r.override_picked_cnt || 0);
      const pickRate = shown > 0 ? picked / shown : 0;
      const ovRate = shown > 0 ? ovPicked / shown : 0;
      const stKey = String(r.style_key || "");
      let anomalyLevel = "";
      if ((stKey === "mismatch" || stKey === "warn") && pickRate >= 0.25) {
        anomalyLevel = "high";
      } else if (stKey === "second" && ovRate >= 0.35) {
        anomalyLevel = "medium";
      } else if (stKey === "best" && pickRate <= 0.35 && shown >= 5) {
        anomalyLevel = "medium";
      }
      enriched.push({
        char_id: Number(r.char_id || 0),
        skill_id: Number(r.skill_id || 0),
        skill_mode: String(r.skill_mode || ""),
        style_key: stKey,
        shown_cnt: shown,
        picked_cnt: picked,
        override_picked_cnt: ovPicked,
        pick_rate: Number(pickRate.toFixed(4)),
        override_rate: Number(ovRate.toFixed(4)),
        anomaly_level: anomalyLevel,
        latest_day: String(r.latest_day || ""),
      });
    }

    const anomWeight = (lv) => (lv === "high" ? 2 : lv === "medium" ? 1 : 0);
    enriched.sort(
      (a, b) =>
        anomWeight(b.anomaly_level) - anomWeight(a.anomaly_level) ||
        b.override_picked_cnt - a.override_picked_cnt ||
        b.pick_rate - a.pick_rate ||
        b.shown_cnt - a.shown_cnt
    );
    const anomalyCount = enriched.filter((x) => x.anomaly_level !== "").length;
    const filtered = onlyAnomalies ? enriched.filter((x) => x.anomaly_level !== "") : enriched;
    return jsonResp(
      {
        ok: true,
        days,
        since_day: sinceDay,
        mode: modeParam,
        char_id: charIdFilter,
        min_shown: minShown,
        only_anomalies: onlyAnomalies,
        total_groups: enriched.length,
        anomaly_count: anomalyCount,
        items: filtered.slice(0, limit),
      },
      200,
      noStore
    );
  } catch (err) {
    logWorkerError("dict_skill_radar_failed", err);
    return jsonResp({ ok: false, error: "dict_query_error" }, 500, noStore);
  }
}

async function handleDictOverlayPutRequest(request, env) {
  const noStore = { "Cache-Control": "no-store" };
  if (!isAuthorizedStatsAdmin(request, env)) {
    return jsonResp({ ok: false, error: "Unauthorized" }, 403, noStore);
  }

  const contentLen = Number(request.headers.get("Content-Length") || "0");
  if (Number.isFinite(contentLen) && contentLen > MAX_DICT_OVERLAY_BODY_BYTES) {
    return jsonResp(
      { ok: false, error: "overlay_too_large", max_bytes: MAX_DICT_OVERLAY_BODY_BYTES },
      413,
      noStore
    );
  }

  let rawText = "";
  try {
    rawText = await request.text();
  } catch {
    return jsonResp({ ok: false, error: "invalid_body" }, 400, noStore);
  }
  if (new TextEncoder().encode(rawText).byteLength > MAX_DICT_OVERLAY_BODY_BYTES) {
    return jsonResp(
      { ok: false, error: "overlay_too_large", max_bytes: MAX_DICT_OVERLAY_BODY_BYTES },
      413,
      noStore
    );
  }

  let body;
  try {
    body = JSON.parse(rawText);
  } catch {
    return jsonResp({ ok: false, error: "invalid_json" }, 400, noStore);
  }
  if (!isPlainObject(body)) {
    return jsonResp({ ok: false, error: "invalid_json" }, 400, noStore);
  }

  if (!env || !env.STATS_DB) {
    return jsonResp({ ok: false, error: "dict_storage_unavailable" }, 503, noStore);
  }

  const nowMs = Date.now();
  const publishedAt = new Date(nowMs).toISOString();

  let dictVersion;
  let ingestEnabled;
  let minClientVersion;
  let notes;
  let cleanSig;
  let cleanStoreItems;
  let cleanBlizzardGashapon;
  let cleanGashaSpecs;
  let cleanEventChoices;
  let cleanWishTasks;
  let cleanWishGuides;
  let cleanSkillOverrides;
  let cleanVerifiedOverrides;

  if (body.action === "set_ingest") {
    for (const k of Object.keys(body)) {
      if (!OVERLAY_SET_INGEST_KEYS.has(k)) {
        return jsonResp({ ok: false, error: `unknown_key:${k}` }, 400, noStore);
      }
    }
    if (typeof body.ingest_enabled !== "boolean") {
      return jsonResp({ ok: false, error: "invalid_ingest_enabled" }, 400, noStore);
    }
    ingestEnabled = body.ingest_enabled;

    let currentOverlay = null;
    let currentRow = null;
    try {
      currentRow = await fetchActiveOverlayRow(env.STATS_DB);
      if (currentRow && currentRow.payload_json) {
        const parsed = JSON.parse(currentRow.payload_json);
        if (isPlainObject(parsed)) {
          currentOverlay = parsed;
        }
      }
    } catch (err) {
      logWorkerError("dict_overlay_set_ingest_read_failed", err);
      return jsonResp({ ok: false, error: "dict_storage_error" }, 500, noStore);
    }

    if (body.dict_version !== undefined) {
      if (typeof body.dict_version !== "string" || !DICT_VERSION_RE.test(body.dict_version)) {
        return jsonResp({ ok: false, error: "invalid_dict_version" }, 400, noStore);
      }
      dictVersion = body.dict_version;
    } else {
      dictVersion = deriveNextDictVersion(currentRow ? currentRow.dict_version : "0", nowMs);
    }

    if (body.min_client_version !== undefined) {
      const normMin = normalizeAppVersion(body.min_client_version);
      if (!normMin) {
        return jsonResp({ ok: false, error: "invalid_min_client_version" }, 400, noStore);
      }
      minClientVersion = normMin;
    } else {
      minClientVersion =
        (currentRow && normalizeAppVersion(String(currentRow.min_client_version || ""))) ||
        DEFAULT_MIN_CLIENT_VERSION;
    }

    if (body.notes !== undefined) {
      if (!isCleanDictText(body.notes, 500)) {
        return jsonResp({ ok: false, error: "invalid_notes" }, 400, noStore);
      }
      notes = body.notes;
    } else {
      notes = currentRow ? String(currentRow.notes || "") : "";
    }

    const baseStore =
      currentOverlay && isPlainObject(currentOverlay.store_items)
        ? currentOverlay.store_items
        : { blizzard: {}, ch5: {} };
    const baseGasha =
      currentOverlay && isPlainObject(currentOverlay.blizzard_gashapon)
        ? currentOverlay.blizzard_gashapon
        : {};
    const baseGashaSpecs =
      currentOverlay && isPlainObject(currentOverlay.gasha_specs)
        ? currentOverlay.gasha_specs
        : { blizzard: {}, ch5: {} };
    const baseEventChoices =
      currentOverlay && isPlainObject(currentOverlay.event_choices)
        ? currentOverlay.event_choices
        : {};
    const baseWishTasks =
      currentOverlay && isPlainObject(currentOverlay.wish_tasks)
        ? currentOverlay.wish_tasks
        : {};
    const baseWishGuides =
      currentOverlay && isPlainObject(currentOverlay.wish_guides)
        ? currentOverlay.wish_guides
        : {};
    const baseSkillOverrides =
      currentOverlay && isPlainObject(currentOverlay.skill_overrides)
        ? currentOverlay.skill_overrides
        : {};
    const baseVerifiedOverrides =
      currentOverlay && isPlainObject(currentOverlay.verified_overrides)
        ? currentOverlay.verified_overrides
        : {};
    const baseSig =
      currentOverlay && typeof currentOverlay.sig === "string"
        ? currentOverlay.sig
        : "";

    const checkedStore = validateOverlayStoreItems(baseStore);
    if (!checkedStore.ok) {
      return jsonResp({ ok: false, error: checkedStore.error }, 400, noStore);
    }
    const checkedGasha = validateOverlayBlizzardGashapon(baseGasha);
    if (!checkedGasha.ok) {
      return jsonResp({ ok: false, error: checkedGasha.error }, 400, noStore);
    }
    const checkedGashaSpecs = validateOverlayGashaSpecs(baseGashaSpecs);
    if (!checkedGashaSpecs.ok) {
      return jsonResp({ ok: false, error: checkedGashaSpecs.error }, 400, noStore);
    }
    const checkedEventChoices = validateOverlayEventChoices(baseEventChoices);
    if (!checkedEventChoices.ok) {
      return jsonResp({ ok: false, error: checkedEventChoices.error }, 400, noStore);
    }
    const checkedWishTasks = validateOverlayWishTasks(baseWishTasks);
    if (!checkedWishTasks.ok) {
      return jsonResp({ ok: false, error: checkedWishTasks.error }, 400, noStore);
    }
    const checkedWishGuides = validateOverlayWishGuides(baseWishGuides);
    if (!checkedWishGuides.ok) {
      return jsonResp({ ok: false, error: checkedWishGuides.error }, 400, noStore);
    }
    const checkedSkillOverrides = validateOverlaySkillOverrides(baseSkillOverrides);
    if (!checkedSkillOverrides.ok) {
      return jsonResp({ ok: false, error: checkedSkillOverrides.error }, 400, noStore);
    }
    const checkedVerifiedOverrides = validateOverlayVerifiedOverrides(baseVerifiedOverrides);
    if (!checkedVerifiedOverrides.ok) {
      return jsonResp({ ok: false, error: checkedVerifiedOverrides.error }, 400, noStore);
    }
    const checkedSig = validateOverlaySig(baseSig);
    if (!checkedSig.ok) {
      return jsonResp({ ok: false, error: checkedSig.error }, 400, noStore);
    }
    cleanStoreItems = checkedStore.value;
    cleanBlizzardGashapon = checkedGasha.value;
    cleanGashaSpecs = checkedGashaSpecs.value;
    cleanEventChoices = checkedEventChoices.value;
    cleanWishTasks = checkedWishTasks.value;
    cleanWishGuides = checkedWishGuides.value;
    cleanSkillOverrides = checkedSkillOverrides.value;
    cleanVerifiedOverrides = checkedVerifiedOverrides.value;
    cleanSig = checkedSig.value;
  } else {
    for (const k of Object.keys(body)) {
      if (!OVERLAY_PUT_KEYS.has(k)) {
        return jsonResp({ ok: false, error: `unknown_key:${k}` }, 400, noStore);
      }
    }
    if (body.schema !== undefined && body.schema !== 1) {
      return jsonResp({ ok: false, error: "invalid_schema" }, 400, noStore);
    }
    if (typeof body.dict_version !== "string" || !DICT_VERSION_RE.test(body.dict_version)) {
      return jsonResp({ ok: false, error: "invalid_dict_version" }, 400, noStore);
    }
    dictVersion = body.dict_version;

    if (body.ingest_enabled === undefined) {
      ingestEnabled = true;
    } else if (typeof body.ingest_enabled === "boolean") {
      ingestEnabled = body.ingest_enabled;
    } else {
      return jsonResp({ ok: false, error: "invalid_ingest_enabled" }, 400, noStore);
    }

    if (body.min_client_version === undefined) {
      minClientVersion = DEFAULT_MIN_CLIENT_VERSION;
    } else {
      const normMin = normalizeAppVersion(body.min_client_version);
      if (!normMin) {
        return jsonResp({ ok: false, error: "invalid_min_client_version" }, 400, noStore);
      }
      minClientVersion = normMin;
    }

    if (body.notes === undefined) {
      notes = "";
    } else if (!isCleanDictText(body.notes, 500)) {
      return jsonResp({ ok: false, error: "invalid_notes" }, 400, noStore);
    } else {
      notes = body.notes;
    }

    if (body.sha256 !== undefined && typeof body.sha256 !== "string") {
      return jsonResp({ ok: false, error: "invalid_sha256" }, 400, noStore);
    }
    if (body.published_at !== undefined && typeof body.published_at !== "string") {
      return jsonResp({ ok: false, error: "invalid_published_at" }, 400, noStore);
    }

    const checkedSig = validateOverlaySig(body.sig);
    if (!checkedSig.ok) {
      return jsonResp({ ok: false, error: checkedSig.error }, 400, noStore);
    }
    const checkedStore = validateOverlayStoreItems(body.store_items);
    if (!checkedStore.ok) {
      return jsonResp({ ok: false, error: checkedStore.error }, 400, noStore);
    }
    const checkedGasha = validateOverlayBlizzardGashapon(body.blizzard_gashapon);
    if (!checkedGasha.ok) {
      return jsonResp({ ok: false, error: checkedGasha.error }, 400, noStore);
    }
    const checkedGashaSpecs = validateOverlayGashaSpecs(body.gasha_specs);
    if (!checkedGashaSpecs.ok) {
      return jsonResp({ ok: false, error: checkedGashaSpecs.error }, 400, noStore);
    }
    const checkedEventChoices = validateOverlayEventChoices(body.event_choices);
    if (!checkedEventChoices.ok) {
      return jsonResp({ ok: false, error: checkedEventChoices.error }, 400, noStore);
    }
    const checkedWishTasks = validateOverlayWishTasks(body.wish_tasks);
    if (!checkedWishTasks.ok) {
      return jsonResp({ ok: false, error: checkedWishTasks.error }, 400, noStore);
    }
    const checkedWishGuides = validateOverlayWishGuides(body.wish_guides);
    if (!checkedWishGuides.ok) {
      return jsonResp({ ok: false, error: checkedWishGuides.error }, 400, noStore);
    }
    const checkedSkillOverrides = validateOverlaySkillOverrides(body.skill_overrides);
    if (!checkedSkillOverrides.ok) {
      return jsonResp({ ok: false, error: checkedSkillOverrides.error }, 400, noStore);
    }
    const checkedVerifiedOverrides = validateOverlayVerifiedOverrides(body.verified_overrides);
    if (!checkedVerifiedOverrides.ok) {
      return jsonResp({ ok: false, error: checkedVerifiedOverrides.error }, 400, noStore);
    }
    cleanSig = checkedSig.value;
    cleanStoreItems = checkedStore.value;
    cleanBlizzardGashapon = checkedGasha.value;
    cleanGashaSpecs = checkedGashaSpecs.value;
    cleanEventChoices = checkedEventChoices.value;
    cleanWishTasks = checkedWishTasks.value;
    cleanWishGuides = checkedWishGuides.value;
    cleanSkillOverrides = checkedSkillOverrides.value;
    cleanVerifiedOverrides = checkedVerifiedOverrides.value;
  }

  const overlayNoHash = {
    schema: 1,
    dict_version: dictVersion,
    ingest_enabled: ingestEnabled,
    min_client_version: minClientVersion,
    published_at: publishedAt,
    notes,
    sig: cleanSig,
    store_items: cleanStoreItems,
    blizzard_gashapon: cleanBlizzardGashapon,
    gasha_specs: cleanGashaSpecs,
    event_choices: cleanEventChoices,
    wish_tasks: cleanWishTasks,
    wish_guides: cleanWishGuides,
    skill_overrides: cleanSkillOverrides,
    verified_overrides: cleanVerifiedOverrides,
  };
  const sha256 = await computeOverlaySha256(overlayNoHash);
  const finalOverlay = { ...overlayNoHash, sha256 };
  const payloadJson = stringifyCanonicalJson(finalOverlay);
  const sizeBytes = new TextEncoder().encode(payloadJson).byteLength;
  if (sizeBytes > MAX_DICT_OVERLAY_BODY_BYTES) {
    return jsonResp(
      { ok: false, error: "overlay_too_large", max_bytes: MAX_DICT_OVERLAY_BODY_BYTES },
      413,
      noStore
    );
  }

  try {
    await env.STATS_DB.batch([
      env.STATS_DB.prepare("UPDATE dict_overlays SET is_active = 0 WHERE is_active = 1"),
      env.STATS_DB.prepare(
        "INSERT OR REPLACE INTO dict_overlays " +
          "(dict_version, sha256, ingest_enabled, min_client_version, payload_json, notes, is_active, published_at) " +
          "VALUES (?1, ?2, ?3, ?4, ?5, ?6, 1, ?7)"
      ).bind(
        dictVersion,
        sha256,
        ingestEnabled ? 1 : 0,
        minClientVersion,
        payloadJson,
        notes,
        publishedAt
      ),
    ]);

    const cache = getEdgeCache();
    if (cache && typeof cache.delete === "function") {
      try {
        await cache.delete(new Request(DICT_OVERLAY_CACHE_URL, { method: "GET" }));
      } catch (cacheErr) {
        logWorkerError("dict_overlay_cache_delete_failed", cacheErr);
      }
    }

    return jsonResp(
      {
        ok: true,
        dict_version: dictVersion,
        sha256,
        ingest_enabled: ingestEnabled,
        min_client_version: minClientVersion,
        size_bytes: sizeBytes,
        published_at: publishedAt,
      },
      200,
      noStore
    );
  } catch (err) {
    logWorkerError("dict_overlay_put_failed", err);
    return jsonResp({ ok: false, error: "dict_storage_error" }, 500, noStore);
  }
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";

    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: corsHeaders() });
    }

    if (request.method === "GET" && (path === "/" || path === "/health")) {
      const appConfigured = hasGitHubAppConfig(env);
      const patConfigured = Boolean((env.GITHUB_TOKEN || "").trim());
      return jsonResp({
        ok: true,
        service: "hoopcoach-edge-relay",
        repo_configured: Boolean((env.GITHUB_REPO || "").trim()),
        auth_mode: appConfigured ? "github_app" : patConfigured ? "pat" : "none",
        github_app_configured: appConfigured,
        token_configured: appConfigured || patConfigured,
        app_key_required: Boolean((env.APP_KEY || "").trim()),
        stats_db_configured: Boolean(env.STATS_DB),
        stats_key_configured: Boolean((env.STATS_KEY || "").trim()),
        manifest_proxy: true,
        sync_enabled: Boolean(env.STATS_DB),
        feedback_image_enabled: Boolean(env.STATS_DB),
        dict_enabled: Boolean(env.STATS_DB),
      });
    }

    if (path === "/api/dict/overlay.json") {
      if (request.method === "GET" || request.method === "HEAD") {
        return handleDictOverlayGetRequest(request, env, ctx);
      }
      return jsonResp({ ok: false, error: "Method Not Allowed" }, 405);
    }

    if (path === "/api/dict/observe") {
      if (request.method === "POST") {
        return handleDictObserveRequest(request, env);
      }
      return jsonResp({ ok: false, error: "Method Not Allowed" }, 405);
    }

    if (path === "/api/dict/candidates") {
      if (request.method === "GET") {
        return handleDictCandidatesRequest(request, env);
      }
      return jsonResp({ ok: false, error: "Method Not Allowed" }, 405);
    }

    if (path === "/api/dict/skill-radar") {
      if (request.method === "GET") {
        return handleDictSkillRadarRequest(request, env);
      }
      return jsonResp({ ok: false, error: "Method Not Allowed" }, 405);
    }

    if (path === "/api/dict/overlay") {
      if (request.method === "PUT") {
        return handleDictOverlayPutRequest(request, env);
      }
      return jsonResp({ ok: false, error: "Method Not Allowed" }, 405);
    }

    if ((request.method === "GET" || request.method === "HEAD") && path.startsWith("/api/feedback-img/")) {
      return handleFeedbackImageGetRequest(request, path, env);
    }

    if (request.method === "GET" && path === "/manifest.json") {
      return handleManifestRequest(request, env, ctx);
    }

    if (request.method === "POST" && path === "/pv") {
      return handleSitePvRequest(request, env, ctx);
    }

    if (request.method === "GET" && path === "/stats") {
      return handleStatsRequest(request, env, ctx);
    }

    if (path === "/api/sync") {
      if (request.method === "GET") {
        return handleSyncGetRequest(request, env);
      }
      if (request.method === "PUT") {
        return handleSyncPutRequest(request, env, ctx);
      }
      return jsonResp({ ok: false, error: "Method Not Allowed" }, 405);
    }

    if (request.method !== "POST" || (path !== "/" && path !== "/api/feedback")) {
      return jsonResp({ ok: false, error: "Not Found" }, 404);
    }

    const expectedKey = (env.APP_KEY || "").trim();
    if (expectedKey) {
      const gotKey = (request.headers.get("X-App-Key") || "").trim();
      if (!timingSafeEqual(gotKey, expectedKey)) {
        return jsonResp({ ok: false, error: "Unauthorized app key" }, 403);
      }
    }

    const clientIp = getClientIp(request);
    if (!checkRateLimit(clientIp)) {
      return jsonResp({ ok: false, error: "提交过于频繁，请 1 分钟后再试" }, 429);
    }

    const contentLen = Number(request.headers.get("Content-Length") || "0");
    if (Number.isFinite(contentLen) && contentLen > MAX_PAYLOAD_BYTES) {
      return jsonResp({ ok: false, error: "提交数据超过大小上限 (420 KB)" }, 413);
    }

    let rawText = "";
    try {
      rawText = await request.text();
    } catch {
      return jsonResp({ ok: false, error: "无法读取请求正文" }, 400);
    }
    if (new TextEncoder().encode(rawText).byteLength > MAX_PAYLOAD_BYTES) {
      return jsonResp({ ok: false, error: "提交数据超过大小上限 (420 KB)" }, 413);
    }

    let payload;
    try {
      payload = JSON.parse(rawText);
    } catch {
      return jsonResp({ ok: false, error: "请求体不是合法 JSON" }, 400);
    }
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
      return jsonResp({ ok: false, error: "无效的请求体" }, 400);
    }

    const catKey = Object.prototype.hasOwnProperty.call(CATEGORY_META, payload.category)
      ? payload.category
      : "bug";
    const catMeta = CATEGORY_META[catKey];
    const cleanDesc = clipText(payload.description, 4000);
    let cleanTitle = clipText(payload.title, 120).replace(/[\r\n]+/g, " ").trim();
    if (!cleanTitle) {
      cleanTitle = deriveTitleFromDescription(payload.description, 36);
    }
    if (!cleanTitle) {
      return jsonResp({ ok: false, error: "请填写问题描述或简短标题后再提交" }, 400);
    }
    if (!cleanTitle.startsWith("[")) {
      cleanTitle = `${catMeta.prefix} ${cleanTitle}`;
    }

    const nowMs = Date.now();
    pruneFeedbackDedupCache(nowMs);
    const dedupKey = await computeFeedbackDedupKey(clientIp, catKey, cleanTitle, cleanDesc);
    const cachedDedup = feedbackDedupCache.get(dedupKey);
    if (cachedDedup && nowMs - cachedDedup.createdAtMs < FEEDBACK_DEDUP_WINDOW_MS) {
      return jsonResp(
        {
          ok: true,
          issue_number: cachedDedup.issue_number,
          issue_url: cachedDedup.issue_url,
          deduplicated: true,
        },
        200
      );
    }

    const inFlight = feedbackInFlight.get(dedupKey);
    if (inFlight) {
      const settled = await inFlight;
      if (settled && settled.ok) {
        return jsonResp(
          {
            ok: true,
            issue_number: settled.issue_number,
            issue_url: settled.issue_url,
            deduplicated: true,
          },
          200
        );
      }
    }

    let resolveInFlight;
    const inFlightPromise = new Promise((resolve) => {
      resolveInFlight = resolve;
    });
    feedbackInFlight.set(dedupKey, inFlightPromise);

    try {
      const imageRes = await storeFeedbackImageIfPresent(request, env, payload);
      const body = buildIssueBody(payload, catMeta, {
        imageUrl: imageRes.imageUrl,
        userAgent: request.headers.get("User-Agent") || "",
      });
      const res = await createGitHubIssue(env, {
        title: cleanTitle,
        body,
        labels: catMeta.ghLabels,
      });

      if (!res.ok) {
        if (imageRes.token && env && env.STATS_DB) {
          const cleanupTask = env.STATS_DB.prepare("DELETE FROM feedback_images WHERE token = ?1")
            .bind(imageRes.token)
            .run()
            .catch(() => {});
          if (ctx && typeof ctx.waitUntil === "function") {
            ctx.waitUntil(cleanupTask);
          } else {
            await cleanupTask;
          }
        }
        resolveInFlight({ ok: false });
        return jsonResp({ ok: false, error: res.error }, res.status || 502);
      }

      const savedEntry = {
        issue_number: res.issue_number,
        issue_url: res.issue_url,
        createdAtMs: Date.now(),
      };
      feedbackDedupCache.set(dedupKey, savedEntry);
      pruneFeedbackDedupCache(savedEntry.createdAtMs);
      resolveInFlight({ ok: true, issue_number: res.issue_number, issue_url: res.issue_url });

      const respBody = {
        ok: true,
        issue_number: res.issue_number,
        issue_url: res.issue_url,
      };
      if (imageRes.imageUrl) {
        respBody.image_url = imageRes.imageUrl;
      }
      if (imageRes.skippedReason) {
        respBody.image_skipped_reason = imageRes.skippedReason;
      }
      return jsonResp(respBody, 201);
    } catch (err) {
      resolveInFlight({ ok: false });
      throw err;
    } finally {
      if (feedbackInFlight.get(dedupKey) === inFlightPromise) {
        feedbackInFlight.delete(dedupKey);
      }
    }
  },

  async scheduled(event, env, ctx) {
    if (!env || !env.STATS_DB) return;
    const nowMs = Date.now();
    const pruneBefore = getBeijingDay(nowMs - VISITOR_RETENTION_DAYS * 86400 * 1000);
    const feedbackImagePruneBefore = new Date(
      nowMs - FEEDBACK_IMAGE_RETENTION_DAYS * 86400 * 1000
    ).toISOString();
    const dictObsPruneBefore = new Date(
      nowMs - DICT_OBS_RETENTION_DAYS * 86400 * 1000
    ).toISOString();
    const skillRadarPruneBeforeDay = getBeijingDay(nowMs - DICT_OBS_RETENTION_DAYS * 86400 * 1000);
    const pruneTask = Promise.allSettled([
      env.STATS_DB.batch([
        env.STATS_DB.prepare("DELETE FROM app_daily_visitors WHERE day < ?1").bind(pruneBefore),
        env.STATS_DB.prepare("DELETE FROM site_daily_visitors WHERE day < ?1").bind(pruneBefore),
      ]).catch((err) => {
        logWorkerError("scheduled_visitor_prune_failed", err);
      }),
      env.STATS_DB.prepare("DELETE FROM feedback_images WHERE created_at < ?1")
        .bind(feedbackImagePruneBefore)
        .run()
        .catch((err) => {
          logWorkerError("scheduled_feedback_image_prune_failed", err);
        }),
      env.STATS_DB.prepare("DELETE FROM dict_observations WHERE created_at < ?1")
        .bind(dictObsPruneBefore)
        .run()
        .catch((err) => {
          logWorkerError("scheduled_dict_obs_prune_failed", err);
        }),
      env.STATS_DB.prepare("DELETE FROM skill_choice_stats WHERE day < ?1")
        .bind(skillRadarPruneBeforeDay)
        .run()
        .catch((err) => {
          logWorkerError("scheduled_skill_radar_prune_failed", err);
        }),
    ]);
    if (ctx && typeof ctx.waitUntil === "function") {
      ctx.waitUntil(pruneTask);
    } else {
      await pruneTask;
    }
    await pruneStaleSyncSlots(env.STATS_DB, ctx, nowMs, true);
  },
};
