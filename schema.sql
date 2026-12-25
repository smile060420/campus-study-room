-- ============================================================
-- 校园自习室预约管理系统  数据库模式定义
-- DBMS: SQLite 3.35+   字符集: UTF-8
-- 含 12 张表、2 个视图、7 个触发器、11 个索引
-- ============================================================
PRAGMA foreign_keys = ON;

-- ---------- 1 用户表（学生 / 管理员） ----------
CREATE TABLE IF NOT EXISTS users (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  username      TEXT    NOT NULL UNIQUE,                 -- 登录名
  name          TEXT    NOT NULL,                        -- 姓名
  password_hash TEXT    NOT NULL,                        -- 盐:PBKDF2 派生值
  role          TEXT    NOT NULL CHECK (role IN ('student','admin')),
  student_no    TEXT,                                    -- 学号（管理员为空，学生唯一）
  credit_score  INTEGER NOT NULL DEFAULT 100
                        CHECK (credit_score BETWEEN 0 AND 100),
  active        INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
  created_at    TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_users_role ON users(role, active);

-- 学号唯一：允许管理员为空，非空值不许重复
CREATE UNIQUE INDEX IF NOT EXISTS ux_users_student_no
  ON users(student_no)
  WHERE student_no IS NOT NULL;

-- ---------- 2 教学楼表 ----------
CREATE TABLE IF NOT EXISTS buildings (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  name      TEXT    NOT NULL UNIQUE,                     -- 教学楼名称
  campus    TEXT    NOT NULL,                            -- 所属校区
  active    INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
  created_at TEXT   NOT NULL
);

-- ---------- 3 自习室表 ----------
CREATE TABLE IF NOT EXISTS rooms (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  building_id INTEGER NOT NULL REFERENCES buildings(id),
  name        TEXT    NOT NULL,                          -- 自习室名称
  floor       INTEGER NOT NULL CHECK (floor BETWEEN 1 AND 30),
  description TEXT    NOT NULL DEFAULT '',
  active      INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
  created_at  TEXT    NOT NULL,
  UNIQUE (building_id, name)                             -- 同一教学楼内不重名
);
CREATE INDEX IF NOT EXISTS idx_rooms_building ON rooms(building_id, active);

-- ---------- 4 座位表 ----------
CREATE TABLE IF NOT EXISTS seats (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  room_id INTEGER NOT NULL REFERENCES rooms(id),
  code    TEXT    NOT NULL,                              -- 座位编号 A01
  zone    TEXT    NOT NULL CHECK (zone IN ('靠窗','中间','内侧')),
  power   INTEGER NOT NULL DEFAULT 0 CHECK (power IN (0,1)),  -- 是否带电源
  active  INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
  UNIQUE (room_id, code)
);
CREATE INDEX IF NOT EXISTS idx_seats_room ON seats(room_id, active);

-- ---------- 5 时段表（字典表） ----------
CREATE TABLE IF NOT EXISTS slots (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  name       TEXT    NOT NULL UNIQUE,
  start_time TEXT    NOT NULL,                           -- HH:MM
  end_time   TEXT    NOT NULL,
  active     INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
  CHECK (end_time > start_time)                          -- 时段合法性
);

-- ---------- 6 预约表（核心联系表） ----------
CREATE TABLE IF NOT EXISTS reservations (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id      INTEGER NOT NULL REFERENCES users(id),
  seat_id      INTEGER NOT NULL REFERENCES seats(id),
  slot_id      INTEGER NOT NULL REFERENCES slots(id),
  day          TEXT    NOT NULL,                         -- 使用日期 YYYY-MM-DD
  status       TEXT    NOT NULL DEFAULT 'booked'
                       CHECK (status IN ('booked','checked','done','cancelled','missed')),
  created_at   TEXT    NOT NULL,
  checked_at   TEXT,                                     -- 签到时间
  ended_at     TEXT,                                     -- 结束时间
  cancel_reason TEXT,
  CHECK (day GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
         AND IFNULL(strftime('%Y-%m-%d', day), '') = day)   -- 形状之外还要能真实还原，挡住 13 月、45 日
);

-- 座位资源排他：同一座位、同一天、同一时段只能有一笔有效预约
CREATE UNIQUE INDEX IF NOT EXISTS ux_seat_occupancy
  ON reservations(seat_id, day, slot_id)
  WHERE status IN ('booked','checked');

-- 学生时段排他：同一学生、同一天、同一时段只能有一笔有效预约
CREATE UNIQUE INDEX IF NOT EXISTS ux_user_occupancy
  ON reservations(user_id, day, slot_id)
  WHERE status IN ('booked','checked');

CREATE INDEX IF NOT EXISTS idx_res_day   ON reservations(day, slot_id, status);
CREATE INDEX IF NOT EXISTS idx_res_user  ON reservations(user_id, day DESC);
CREATE INDEX IF NOT EXISTS idx_res_seat  ON reservations(seat_id, day);

-- ---------- 7 签到记录表（预约与签到的一对一联系） ----------
CREATE TABLE IF NOT EXISTS checkins (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  reservation_id INTEGER NOT NULL UNIQUE REFERENCES reservations(id),
  checkin_at     TEXT    NOT NULL,
  checkout_at    TEXT
);

-- ---------- 8 违约记录表 ----------
CREATE TABLE IF NOT EXISTS violations (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id        INTEGER NOT NULL REFERENCES users(id),
  reservation_id INTEGER REFERENCES reservations(id),
  type           TEXT    NOT NULL CHECK (type IN ('absent')),
  points         INTEGER NOT NULL CHECK (points > 0),
  reason         TEXT    NOT NULL,
  created_at     TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_vio_user ON violations(user_id, created_at DESC);

-- ---------- 9 反馈评价表 ----------
CREATE TABLE IF NOT EXISTS feedback (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id    INTEGER NOT NULL REFERENCES users(id),
  room_id    INTEGER NOT NULL REFERENCES rooms(id),
  rating     INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
  content    TEXT    NOT NULL,
  reply      TEXT,
  status     TEXT    NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending','replied')),
  created_at TEXT    NOT NULL,
  replied_at TEXT
);

-- ---------- 10 公告表 ----------
CREATE TABLE IF NOT EXISTS announcements (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  author_id  INTEGER NOT NULL REFERENCES users(id),
  title      TEXT    NOT NULL,
  body       TEXT    NOT NULL,
  active     INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
  created_at TEXT    NOT NULL
);

-- ---------- 11 操作日志表 ----------
CREATE TABLE IF NOT EXISTS audit_logs (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  actor_id   INTEGER REFERENCES users(id),
  action     TEXT    NOT NULL,
  entity     TEXT    NOT NULL,
  entity_id  INTEGER NOT NULL,
  detail     TEXT    NOT NULL DEFAULT '',
  created_at TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_log_time ON audit_logs(created_at DESC);

-- ---------- 12 会话表 ----------
CREATE TABLE IF NOT EXISTS sessions (
  token      TEXT    PRIMARY KEY,
  user_id    INTEGER NOT NULL REFERENCES users(id),
  expires_at INTEGER NOT NULL
);

-- ============================================================
-- 视图：预约完整信息（五表连接）
-- ============================================================
CREATE VIEW IF NOT EXISTS v_reservation AS
SELECT r.id, r.day, r.status, r.created_at, r.checked_at, r.ended_at,
       u.id AS user_id, u.name AS user_name, u.username, u.student_no,
       s.id AS seat_id, s.code AS seat_code, s.zone, s.power,
       rm.id AS room_id, rm.name AS room_name, rm.floor,
       b.id AS building_id, b.name AS building_name,
       t.id AS slot_id, t.name AS slot_name, t.start_time, t.end_time
FROM reservations r
JOIN users   u ON u.id = r.user_id
JOIN seats   s ON s.id = r.seat_id
JOIN rooms  rm ON rm.id = s.room_id
JOIN buildings b ON b.id = rm.building_id
JOIN slots   t ON t.id = r.slot_id;

-- 视图：信用分排行（数据加工视图，供排行榜统计使用）
CREATE VIEW IF NOT EXISTS v_credit_rank AS
SELECT u.id, u.name, u.student_no, u.credit_score,
       COUNT(v.id) AS violation_count,
       COALESCE(SUM(v.points), 0) AS total_points
FROM users u
LEFT JOIN violations v ON v.user_id = u.id
WHERE u.role = 'student'
GROUP BY u.id;

-- ============================================================
-- 触发器
-- ============================================================

-- T1：信用分不足 60 时禁止预约（业务规则下沉到数据库层）
CREATE TRIGGER IF NOT EXISTS trg_credit_guard
BEFORE INSERT ON reservations
WHEN (SELECT credit_score FROM users WHERE id = NEW.user_id) < 60
BEGIN
  SELECT RAISE(ABORT, 'CREDIT_LOW');
END;

-- T1b：改状态回「待签到/使用中」时同样校验信用分，防止取消后被改回来绕过限制
CREATE TRIGGER IF NOT EXISTS trg_credit_guard_update
BEFORE UPDATE OF status ON reservations
WHEN NEW.status IN ('booked','checked') AND OLD.status NOT IN ('booked','checked')
     AND (SELECT credit_score FROM users WHERE id = NEW.user_id) < 60
BEGIN
  SELECT RAISE(ABORT, 'CREDIT_LOW');
END;

-- T2：预约自动记审计日志
CREATE TRIGGER IF NOT EXISTS trg_res_audit
AFTER INSERT ON reservations
BEGIN
  INSERT INTO audit_logs(actor_id, action, entity, entity_id, detail, created_at)
  VALUES (NEW.user_id, 'create_reservation', 'reservations', NEW.id,
          NEW.day || ' 时段' || NEW.slot_id, NEW.created_at);
END;

-- T3：状态转为「使用中」时自动生成签到记录
CREATE TRIGGER IF NOT EXISTS trg_checkin_create
AFTER UPDATE ON reservations
WHEN NEW.status = 'checked' AND OLD.status = 'booked'
BEGIN
  INSERT INTO checkins(reservation_id, checkin_at)
  VALUES (NEW.id, COALESCE(NEW.checked_at, NEW.ended_at,
          strftime('%Y-%m-%dT%H:%M:%S','now','+8 hours')));

  INSERT INTO audit_logs(actor_id, action, entity, entity_id, detail, created_at)
  VALUES (NEW.user_id, 'checkin', 'reservations', NEW.id, '到场签到', NEW.checked_at);
END;

-- T4：爽约自动写违约记录并扣信用分（2 分）
CREATE TRIGGER IF NOT EXISTS trg_violation_on_missed
AFTER UPDATE ON reservations
WHEN NEW.status = 'missed' AND OLD.status = 'booked'
BEGIN
  INSERT INTO violations(user_id, reservation_id, type, points, reason, created_at)
  VALUES (NEW.user_id, NEW.id, 'absent', 2, '预约后超时未签到，系统判定爽约',
          COALESCE(NEW.ended_at,
                   strftime('%Y-%m-%dT%H:%M:%S','now','+8 hours')));

  UPDATE users
     SET credit_score = MAX(0, credit_score - 2)
   WHERE id = NEW.user_id;
END;

-- T5：签退后自动补写结束时间与审计
CREATE TRIGGER IF NOT EXISTS trg_checkout_stamp
AFTER UPDATE ON checkins
WHEN NEW.checkout_at IS NOT NULL AND OLD.checkout_at IS NULL
BEGIN
  UPDATE reservations
     SET status = 'done', ended_at = NEW.checkout_at
   WHERE id = NEW.reservation_id AND status = 'checked';

  INSERT INTO audit_logs(actor_id, action, entity, entity_id, detail, created_at)
  SELECT r.user_id, 'checkout', 'reservations', r.id, '签退离场', NEW.checkout_at
    FROM reservations r WHERE r.id = NEW.reservation_id;
END;

-- T6：公告发布自动留痕
CREATE TRIGGER IF NOT EXISTS trg_announcement_audit
AFTER INSERT ON announcements
BEGIN
  INSERT INTO audit_logs(actor_id, action, entity, entity_id, detail, created_at)
  VALUES (NEW.author_id, 'publish_announcement', 'announcements', NEW.id,
          NEW.title, NEW.created_at);
END;
