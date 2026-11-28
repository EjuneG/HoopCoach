-- HoopCoach 零隐私匿名活跃与官网访客统计（Cloudflare D1）
-- 原则：绝不落盘原始 IP；visitor_hash 由 SHA-256(当日盐 + IP) 单向截断生成，跨天无法关联，定期自动清理。

CREATE TABLE IF NOT EXISTS app_daily_visitors (
  day TEXT NOT NULL,
  visitor_hash TEXT NOT NULL,
  version TEXT NOT NULL,
  checks INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (day, visitor_hash)
);

CREATE TABLE IF NOT EXISTS app_daily_summary (
  day TEXT NOT NULL,
  version TEXT NOT NULL,
  checks INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, version)
);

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
