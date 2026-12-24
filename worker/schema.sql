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
