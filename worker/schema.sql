-- HoopCoach 零隐私匿名活跃与官网访客统计（Cloudflare D1）
-- 原则：绝不落盘原始 IP；visitor_hash 由 SHA-256(当日盐 + IP) 单向截断生成，跨天无法关联，定期自动清理。

CREATE TABLE IF NOT EXISTS app_daily_visitors (
  day TEXT NOT NULL,
  visitor_hash TEXT NOT NULL,
  version TEXT NOT NULL,
  checks INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (day, visitor_hash)
);

-- 注：app_daily_summary 已合并由 app_daily_visitors 聚合统计，不再单独冗余写入。

CREATE TABLE IF NOT EXISTS site_daily_visitors (
  day TEXT NOT NULL,
  visitor_hash TEXT NOT NULL,
  views INTEGER NOT NULL DEFAULT 0,
  downloads INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, visitor_hash)
);

CREATE TABLE IF NOT EXISTS site_daily_events (
  day TEXT NOT NULL,
  event_key TEXT NOT NULL,
  count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, event_key)
);

-- HoopCoach 零知识端到端加密云漫游槽位（Cloudflare D1）
-- 原则：仅盲存匿名 slot_id 与端到端认证密文（Encrypt-then-MAC），服务端无法反推 UID 或解密明文。
CREATE TABLE IF NOT EXISTS sync_slots (
  slot_id TEXT PRIMARY KEY,
  version INTEGER NOT NULL,
  payload_b64 TEXT NOT NULL,
  size_bytes INTEGER NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sync_slots_updated_at ON sync_slots (updated_at);

-- HoopCoach 玩家反馈临时附带截图盲存（Cloudflare D1）
-- 原则：仅存玩家主动附带并压缩后的图片二进制（随机 32 位 hex token 索引），30 天后自动清理。
CREATE TABLE IF NOT EXISTS feedback_images (
  token TEXT PRIMARY KEY,
  mime TEXT NOT NULL,
  data_b64 TEXT NOT NULL,
  size_bytes INTEGER NOT NULL,
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_feedback_images_created_at ON feedback_images (created_at);

-- HoopCoach 玩家匿名共享词典观测池（Cloudflare D1）
-- 原则：仅存零隐私结构化数值与不可逆哈希，60 天自动清理。
CREATE TABLE IF NOT EXISTS dict_observations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  obs_key TEXT NOT NULL,
  obs_kind TEXT NOT NULL,
  chapter_family TEXT NOT NULL,
  app_version TEXT NOT NULL,
  dict_version TEXT NOT NULL,
  device_hash TEXT NOT NULL,
  ip_day_hash TEXT NOT NULL,
  clean_grade TEXT NOT NULL,
  conflict_local INTEGER NOT NULL DEFAULT 0,
  payload_json TEXT NOT NULL,
  day TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(obs_key, obs_kind, app_version, dict_version, device_hash, day)
);

CREATE INDEX IF NOT EXISTS idx_dict_obs_key_day ON dict_observations (obs_key, day);
CREATE INDEX IF NOT EXISTS idx_dict_obs_created_at ON dict_observations (created_at);

-- HoopCoach 人工审核签发的轻量热更叠加词典（Cloudflare D1）
-- 原则：仅保留历史快照，最新版本走边缘缓存下发，支持随时回滚或停用上报。
CREATE TABLE IF NOT EXISTS dict_overlays (
  dict_version TEXT PRIMARY KEY,
  sha256 TEXT NOT NULL,
  ingest_enabled INTEGER NOT NULL DEFAULT 1,
  min_client_version TEXT NOT NULL DEFAULT '0.32.0',
  payload_json TEXT NOT NULL,
  notes TEXT NOT NULL DEFAULT '',
  is_active INTEGER NOT NULL DEFAULT 0,
  published_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_dict_overlays_active ON dict_overlays (is_active, published_at);

-- HoopCoach 选技「叛逆率雷达」纯聚合统计（Cloudflare D1）
-- 原则：零 PII、零设备标识，仅按 (日, 客户端版本, 角色, 技能, 模式, HUD徽章样式) 累计曝光/被选/逆选次数，60 天自动清理。
CREATE TABLE IF NOT EXISTS skill_choice_stats (
  day TEXT NOT NULL,
  app_version TEXT NOT NULL,
  char_id INTEGER NOT NULL,
  skill_id INTEGER NOT NULL,
  skill_mode TEXT NOT NULL,
  style_key TEXT NOT NULL,
  shown_cnt INTEGER NOT NULL DEFAULT 0,
  picked_cnt INTEGER NOT NULL DEFAULT 0,
  override_picked_cnt INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, app_version, char_id, skill_id, skill_mode, style_key)
);

CREATE INDEX IF NOT EXISTS idx_skill_choice_stats_day ON skill_choice_stats (day, skill_mode);
