-- merchant-copilot SQLite 表结构
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS products (
  sku TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  category TEXT NOT NULL,
  list_price REAL NOT NULL,
  current_price REAL NOT NULL,
  currency TEXT NOT NULL DEFAULT 'CNY',
  status TEXT NOT NULL DEFAULT 'on_sale'
);

CREATE TABLE IF NOT EXISTS stock (
  sku TEXT PRIMARY KEY REFERENCES products(sku),
  on_hand INTEGER NOT NULL,
  reserved INTEGER NOT NULL DEFAULT 0,
  inbound INTEGER NOT NULL DEFAULT 0,
  lead_time_days INTEGER NOT NULL DEFAULT 7,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sales (
  sku TEXT NOT NULL REFERENCES products(sku),
  date TEXT NOT NULL,
  units INTEGER NOT NULL,
  revenue REAL NOT NULL,
  returns INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (sku, date)
);

CREATE TABLE IF NOT EXISTS changes (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  sku TEXT NOT NULL,
  payload TEXT NOT NULL,
  rationale TEXT NOT NULL,
  evidence TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  created_at TEXT NOT NULL,
  decided_at TEXT,
  decided_by TEXT,
  reject_reason TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  change_id TEXT,
  action TEXT NOT NULL,
  actor TEXT,
  detail TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memories (
  id TEXT PRIMARY KEY,
  content TEXT NOT NULL,
  category TEXT NOT NULL DEFAULT 'fact',
  created_at TEXT NOT NULL,
  deleted_at TEXT
);

-- 会话列表：整份 OpenAI 契约历史按行存 JSON，标题取首条用户消息
CREATE TABLE IF NOT EXISTS conversations (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL DEFAULT '',
  history TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
