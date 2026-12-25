"""校园自习室预约管理系统设计要点：
1. 数据库层承担完整性：主外键、CHECK、部分唯一索引、视图、7 个触发器。
2. 服务层只做业务编排与事务控制：预约写入使用 BEGIN IMMEDIATE 串行化。
3. 鉴权：服务端会话表 + HttpOnly/SameSite 的 Cookie，令牌只存 SHA-256 摘要。
"""
import argparse
import csv
import hashlib
import io
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import sys
import time
import traceback
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent
DB = Path(os.environ.get('STUDY_DB', ROOT / 'data' / 'study.sqlite3'))
TZ = timezone(timedelta(hours=8))
COOKIE = 'sr_session'
WINDOW_DAYS = 7          # 可预约天数（含今天）
CHECKIN_EARLY = 10       # 开始前多少分钟可签到
CHECKIN_LATE = 15        # 开始后多少分钟仍可签到
MIN_CREDIT = 60          # 低于该信用分禁止预约

STATUS_CN = {'booked': '待签到', 'checked': '使用中', 'done': '已完成',
             'cancelled': '已取消', 'missed': '已爽约'}


# 基础工具
class Problem(Exception):
    # 业务异常：默认按 400 返回，具体状态码由抛出处指定
    def __init__(self, message, status=400, code='BAD_REQUEST', keep=False):
        self.message, self.status, self.code = message, status, code
        # keep=True：即便本次请求失败，也要把事务里已完成的结算（如爽约判定）落盘
        self.keep = keep


# 当前时间统一走东八区，避免服务器时区不同把签到窗口算歪
def now():
    return datetime.now(TZ)


# 时间转成入库格式：年-月-日T时:分:秒
def stamp(v):
    return v.isoformat(timespec='seconds')


# 把「日期 + 时段时刻」拼成带时区的时间点，用来比较先后
def moment(day, clock):
    return datetime.fromisoformat(f'{day}T{clock}').replace(tzinfo=TZ)


# 密码加盐哈希：PBKDF2-HMAC-SHA256 迭代 31 万次，存成「盐:摘要」两段
def hash_pwd(raw, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', raw.encode(), bytes.fromhex(salt), 310_000).hex()
    return f'{salt}:{digest}'


# 用同一把盐重算一遍再恒定时间比较，避免按比较耗时去猜密码
def verify_pwd(raw, stored):
    try:
        salt, digest = stored.split(':', 1)
    except ValueError:
        return False
    import hmac
    return hmac.compare_digest(hash_pwd(raw, salt), stored)


# 会话令牌只存 SHA-256 摘要，即使库被拿走也还原不出原始令牌
def token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


@contextmanager
# 连接与事务的统一入口：开外键、关自动提交；immediate 为真时先拿写锁，异常回滚，Problem 标了 keep 才提交
def database(immediate=False):
    conn = sqlite3.connect(DB, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    try:
        conn.execute('BEGIN IMMEDIATE' if immediate else 'BEGIN')
        yield conn
        conn.execute('COMMIT')
    except Problem as exc:
        if getattr(exc, 'keep', False):
            conn.execute('COMMIT')
        else:
            conn.execute('ROLLBACK')
        raise
    except Exception:
        conn.execute('ROLLBACK')
        raise
    finally:
        conn.close()


# 查多行，转成字典列表
def q(conn, sql, args=()):
    return [dict(r) for r in conn.execute(sql, args)]


# 查单行，查不到返回 None
def q1(conn, sql, args=()):
    row = conn.execute(sql, args).fetchone()
    return dict(row) if row else None


# 写一条操作日志，actor 为空表示系统自己触发
def log(conn, actor, action, entity, entity_id, detail=''):
    conn.execute("""INSERT INTO audit_logs(actor_id,action,entity,entity_id,detail,created_at)
                    VALUES (?,?,?,?,?,?)""", (actor, action, entity, entity_id, detail, stamp(now())))


# 状态结算
def settle(conn, at=None):
    """把到期未签到的预约置为爽约、把已结束的在馆预约置为完成。

    扫描范围是"今天及以前仍未结束的有效预约"，不设天数下限，
    避免几天前就卡在 booked 的记录永远不被结算。
    状态变更交给 UPDATE 语句，违约记录与扣分由触发器 trg_violation_on_missed 完成。
    """
    at = at or now()
    rows = q(conn, """SELECT r.id, r.status, r.day, s.start_time, s.end_time
                      FROM reservations r JOIN slots s ON s.id = r.slot_id
                      WHERE r.status IN ('booked','checked') AND r.day <= ?""",
             (at.date().isoformat(),))
    for row in rows:
        start = moment(row['day'], row['start_time'])
        end = moment(row['day'], row['end_time'])
        if row['status'] == 'booked' and at > start + timedelta(minutes=CHECKIN_LATE):
            conn.execute("UPDATE reservations SET status='missed', ended_at=? WHERE id=?",
                         (stamp(start + timedelta(minutes=CHECKIN_LATE)), row['id']))
        elif row['status'] == 'checked' and at > end:
            # 到点未签退：先关掉签到记录，触发器 T5 会把预约落到 done 并审计；
            # 这样"已完成"的记录不会留下空的离场时间，按时长统计才有数据可用。
            conn.execute("UPDATE checkins SET checkout_at=? "
                         "WHERE reservation_id=? AND checkout_at IS NULL",
                         (stamp(end), row['id']))
            conn.execute("UPDATE reservations SET status='done', ended_at=? WHERE id=?",
                         (stamp(end), row['id']))


def settle_now():
    """在写操作校验之前先单独提交一次结算。

    签到、取消等接口失败时会回滚整笔事务，如果结算和校验共用一个事务，
    "超时未签到"已经被判定出来的爽约记录会跟着回滚，出现接口提示已爽约、
    库里却仍是待签到的现象。所以先把结算单独提交，再进业务事务。
    """
    with database(immediate=True) as conn:
        settle(conn)


# 业务函数
def seat_board(conn, room_id, day, slot_id):
    settle(conn)
    rows = q(conn, """SELECT s.id, s.code, s.zone, s.power, s.active,
                             b.id AS res_id, b.status, b.user_id
                      FROM seats s
                      LEFT JOIN reservations b
                             ON b.seat_id = s.id AND b.day = ? AND b.slot_id = ?
                            AND b.status IN ('booked','checked')
                      WHERE s.room_id = ?
                      ORDER BY s.code""", (day, slot_id, room_id))
    result = []
    for r in rows:
        state = 'free'
        if not r['active']:
            state = 'disabled'
        elif r['res_id']:
            state = 'occupied'
        result.append({'id': r['id'], 'code': r['code'], 'zone': r['zone'],
                       'power': bool(r['power']), 'state': state,
                       'owner_id': r['user_id']})
    return result


# 预约主流程：日期窗口、时段未开始、资源启用、信用分、学生时段唯一、座位唯一，六项都过才写入
def create_reservation(conn, user_id, seat_id, slot_id, day):
    at = now()
    settle(conn, at)
    today = at.date()
    try:
        target = date.fromisoformat(day)
    except ValueError:
        raise Problem('日期格式应为 YYYY-MM-DD')
    if not (today <= target <= today + timedelta(days=WINDOW_DAYS - 1)):
        raise Problem(f'只能预约今天起 {WINDOW_DAYS} 天内的时段')

    slot = q1(conn, 'SELECT * FROM slots WHERE id=? AND active=1', (slot_id,))
    if not slot:
        raise Problem('时段不存在或已停用', 404)
    start = moment(day, slot['start_time'])
    if start <= at:
        raise Problem('该时段已开始，不能预约')

    seat = q1(conn, """SELECT s.*, r.active AS room_active, r.id AS room_id, b.active AS building_active
                       FROM seats s JOIN rooms r ON r.id = s.room_id
                       JOIN buildings b ON b.id = r.building_id WHERE s.id=?""", (seat_id,))
    if not seat:
        raise Problem('座位不存在', 404)
    if not seat['active'] or not seat['room_active'] or not seat['building_active']:
        raise Problem('该座位或所在自习室已停用', 409)

    user = q1(conn, 'SELECT * FROM users WHERE id=?', (user_id,))
    if user['credit_score'] < MIN_CREDIT:
        raise Problem(f'信用分 {user["credit_score"]} 低于 {MIN_CREDIT}，暂不能预约，请联系管理员', 403)

    dup = q1(conn, """SELECT id FROM reservations
                      WHERE user_id=? AND day=? AND slot_id=? AND status IN ('booked','checked')""",
             (user_id, day, slot_id))
    if dup:
        raise Problem('你在该时段已有预约，请先取消或选择其他时段', 409)
    taken = q1(conn, """SELECT id FROM reservations
                        WHERE seat_id=? AND day=? AND slot_id=? AND status IN ('booked','checked')""",
               (seat_id, day, slot_id))
    if taken:
        raise Problem('该座位在该时段已被预约，请另选座位', 409)

    try:
        rid = conn.execute("""INSERT INTO reservations(user_id,seat_id,slot_id,day,status,created_at)
                              VALUES (?,?,?,?,'booked',?)""",
                           (user_id, seat_id, slot_id, day, stamp(at))).lastrowid
    except sqlite3.IntegrityError as exc:
        msg = str(exc)
        if 'CREDIT_LOW' in msg:
            raise Problem('信用分不足，无法预约', 403, 'CREDIT_LOW')
        raise Problem('该座位在该时段已被预约，请另选座位', 409, 'SEAT_TAKEN')
    return q1(conn, 'SELECT * FROM v_reservation WHERE id=?', (rid,))


# 取消预约：学生只能撤销自己的待签到记录，管理员可以强制取消使用中的记录
def cancel_reservation(conn, rid, actor_id, is_admin=False, reason=''):
    row = q1(conn, 'SELECT * FROM reservations WHERE id=?', (rid,))
    if not row:
        raise Problem('预约不存在', 404)
    if not is_admin and row['user_id'] != actor_id:
        raise Problem('无权操作他人的预约', 403)
    settle(conn)
    row = q1(conn, 'SELECT * FROM reservations WHERE id=?', (rid,))
    # 学生只能取消自己的待签到预约；管理员可以把使用中的预约强制取消，腾出座位
    allowed = ('booked', 'checked') if is_admin else ('booked',)
    if row['status'] not in allowed:
        raise Problem('当前状态不可取消', 409)
    if not is_admin:
        slot = q1(conn, 'SELECT * FROM slots WHERE id=?', (row['slot_id'],))
        if moment(row['day'], slot['start_time']) <= now():
            raise Problem('时段已开始，无法取消', 409)
    if is_admin and row['status'] == 'checked':
        # 强制取消使用中的预约要先关掉签到记录，否则会留下一条没有离场时间的签到，
        # 与"已取消"的状态对不上，按在馆时长统计时也会缺数据。
        conn.execute("UPDATE checkins SET checkout_at=? "
                     "WHERE reservation_id=? AND checkout_at IS NULL",
                     (stamp(now()), rid))
    conn.execute("UPDATE reservations SET status='cancelled', cancel_reason=? WHERE id=?",
                 (reason or '用户主动取消', rid))
    log(conn, actor_id, 'cancel_reservation', 'reservations', rid,
        '管理员取消' if is_admin else '学生取消')


# 签到：先核对归属和状态，再卡签到窗口（开始前 10 分钟到开始后 15 分钟）
def check_in(conn, rid, user_id, force=False):
    settle(conn)
    row = q1(conn, """SELECT r.*, s.start_time, s.end_time, s.name AS slot_name
                     FROM reservations r JOIN slots s ON s.id=r.slot_id WHERE r.id=?""", (rid,))
    if not row:
        raise Problem('预约不存在', 404)
    if user_id and row['user_id'] != user_id:
        raise Problem('无权操作他人的预约', 403)
    if row['status'] != 'booked':
        # 走到这里多半是刚刚被判定为爽约，结算结果要落盘再报错
        raise Problem(f'当前状态为「{STATUS_CN.get(row["status"], row["status"])}」，无法签到',
                      409, keep=(row['status'] == 'missed'))
    at = now()
    start = moment(row['day'], row['start_time'])
    if not force and not (start - timedelta(minutes=CHECKIN_EARLY) <= at <= start + timedelta(minutes=CHECKIN_LATE)):
        raise Problem('不在签到时间窗口内（开始前 10 分钟至开始后 15 分钟）', 409)
    conn.execute("UPDATE reservations SET status='checked', checked_at=? WHERE id=?",
                 (stamp(at), rid))          # 触发器 trg_checkin_create 自动登记签到记录
    return q1(conn, 'SELECT * FROM v_reservation WHERE id=?', (rid,))


# 签退：这里只写离场时间，预约状态交给触发器 trg_checkout_stamp 改成已完成
def check_out(conn, rid, user_id):
    row = q1(conn, 'SELECT * FROM reservations WHERE id=?', (rid,))
    if not row:
        raise Problem('预约不存在', 404)
    if row['user_id'] != user_id:
        raise Problem('无权操作他人的预约', 403)
    if row['status'] != 'checked':
        raise Problem('尚未签到或已结束，无需签退', 409)
    at = stamp(now())
    n = conn.execute('UPDATE checkins SET checkout_at=? WHERE reservation_id=? AND checkout_at IS NULL',
                     (at, rid)).rowcount           # 触发器 trg_checkout_stamp 回写预约状态
    if not n:                                      # 签到记录已有关闭时间时兜底，避免状态卡在使用中
        conn.execute("UPDATE reservations SET status='done', ended_at=? WHERE id=? AND status='checked'",
                     (at, rid))
    return q1(conn, 'SELECT * FROM v_reservation WHERE id=?', (rid,))


def move_reservation(conn, rid, user_id, seat_id):
    """换座：同一天同一时段在本自习室内调整座位，等价于对预约记录的修改操作。"""
    row = q1(conn, 'SELECT * FROM reservations WHERE id=?', (rid,))
    if not row:
        raise Problem('预约不存在', 404)
    if row['user_id'] != user_id:
        raise Problem('无权操作他人的预约', 403)
    if row['status'] != 'booked':
        raise Problem('只有待签到的预约可以换座', 409)
    slot = q1(conn, 'SELECT * FROM slots WHERE id=?', (row['slot_id'],))
    if moment(row['day'], slot['start_time']) <= now():
        raise Problem('时段已开始，无法换座', 409)
    old = q1(conn, 'SELECT * FROM seats WHERE id=?', (row['seat_id'],))
    seat = q1(conn, """SELECT s.*, r.active AS room_active, r.id AS room_id, b.active AS building_active
                       FROM seats s JOIN rooms r ON r.id=s.room_id
                       JOIN buildings b ON b.id=r.building_id WHERE s.id=?""", (seat_id,))
    if not seat:
        raise Problem('座位不存在', 404)
    if seat['room_id'] != old['room_id']:
        raise Problem('只能在本自习室内换座', 400)
    if not seat['active'] or not seat['room_active'] or not seat['building_active']:
        raise Problem('该座位或所在自习室已停用', 409)
    if seat['id'] == old['id']:
        raise Problem('当前已经在该座位', 409)
    taken = q1(conn, """SELECT id FROM reservations
                        WHERE seat_id=? AND day=? AND slot_id=? AND status IN ('booked','checked')""",
               (seat_id, row['day'], row['slot_id']))
    if taken:
        raise Problem('该座位在该时段已被预约，请另选座位', 409)
    try:
        conn.execute('UPDATE reservations SET seat_id=? WHERE id=?', (seat_id, rid))
    except sqlite3.IntegrityError:
        raise Problem('该座位在该时段已被预约，请另选座位', 409, 'SEAT_TAKEN')
    log(conn, user_id, 'move_reservation', 'reservations', rid, f'{old["code"]} → {seat["code"]}')
    return q1(conn, 'SELECT * FROM v_reservation WHERE id=?', (rid,))


# 统计聚合
def current_slot(conn, clock=None):
    """当前正在开放的时段；不在任何时段内返回 None。"""
    clock = clock or now().strftime('%H:%M')
    return q1(conn, """SELECT * FROM slots
                       WHERE active=1 AND start_time <= ? AND end_time > ?
                       ORDER BY start_time LIMIT 1""", (clock, clock))


# 看板顶部的五个指标：今日预约、在馆人数、座位总数、开放时段数、累计违约
def stats_overview(conn):
    today = now().date().isoformat()
    settle(conn)
    # 今日有效预约：不含已取消，取消的单子不占座位
    booked_today = q1(conn, """SELECT COUNT(*) n FROM reservations
                               WHERE day=? AND status IN ('booked','checked','done','missed')""",
                      (today,))['n']
    in_use = q1(conn, "SELECT COUNT(*) n FROM reservations WHERE day=? AND status='checked'", (today,))['n']
    seats = q1(conn, "SELECT COUNT(*) n FROM seats s JOIN rooms r ON r.id=s.room_id WHERE s.active=1 AND r.active=1")['n']
    slots_today = q1(conn, 'SELECT COUNT(*) n FROM slots WHERE active=1')['n']
    capacity = seats * slots_today

    # 当前上座率只看"正在进行的那个时段"里的待签到/使用中预约，
    # 已经签退、爽约或时段已过的不算，否则在馆 0 人时上座率仍然不为 0。
    slot_now = current_slot(conn)
    if slot_now and seats:
        occupied_now = q1(conn, """SELECT COUNT(*) n FROM reservations
                                   WHERE day=? AND slot_id=? AND status IN ('booked','checked')""",
                          (today, slot_now['id']))['n']
        usage = round(occupied_now / seats * 100, 1)
    else:
        occupied_now, usage = 0, 0.0

    since = (now().date() - timedelta(days=29)).isoformat()
    agg = q1(conn, """SELECT COUNT(*) total,
                             SUM(status IN ('checked','done')) attended,
                             SUM(status='missed') missed,
                             SUM(status='cancelled') cancelled
                      FROM reservations WHERE day >= ? AND day <= ?""", (since, today))
    total = agg['total'] or 0
    attended = agg['attended'] or 0
    finished = attended + (agg['missed'] or 0)
    return {
        'today_booked': booked_today, 'in_use': in_use, 'seat_total': seats,
        'slot_total': slots_today, 'today_usage': usage, 'capacity_today': capacity,
        'now_slot': slot_now['name'] if slot_now else '',
        'occupied_now': occupied_now,
        'total_30d': total, 'attended_30d': attended,
        'missed_30d': agg['missed'] or 0, 'cancelled_30d': agg['cancelled'] or 0,
        'attend_rate': round(attended / finished * 100, 1) if finished else 0.0,
        'active_students': q1(conn, """SELECT COUNT(DISTINCT user_id) n FROM reservations
                                       WHERE day >= ?""", (since,))['n'],
        'pending_feedback': q1(conn, "SELECT COUNT(*) n FROM feedback WHERE status='pending'")['n'],
        'low_credit': q1(conn, 'SELECT COUNT(*) n FROM users WHERE role=\'student\' AND credit_score<=?',
                         (MIN_CREDIT,))['n'],
    }


# 近 N 天的预约量与签到量，没有数据的日期补 0，折线才不会断
def stats_trend(conn, days=14):
    today = now().date()
    since = (today - timedelta(days=days - 1)).isoformat()
    rows = {r['day']: r for r in q(conn, """SELECT day, COUNT(*) total,
                  SUM(status IN ('checked','done')) attended,
                  SUM(status='missed') missed, SUM(status='cancelled') cancelled
                  FROM reservations WHERE day >= ? GROUP BY day""", (since,))}
    out = []
    for i in range(days):
        d = (today - timedelta(days=days - 1 - i)).isoformat()
        r = rows.get(d, {})
        out.append({'day': d, 'total': r.get('total', 0), 'attended': r.get('attended', 0) or 0,
                    'missed': r.get('missed', 0) or 0, 'cancelled': r.get('cancelled', 0) or 0})
    return out


# 自习室使用率：用「座位数 × 时段数」估出可用容量，再算实际占用比例
def stats_rooms(conn, days=30):
    today = now().date()
    since = (today - timedelta(days=days - 1)).isoformat()
    seats = {r['room_id']: r['n'] for r in q(conn, """SELECT room_id, COUNT(*) n FROM seats
                                                     WHERE active=1 GROUP BY room_id""")}
    slot_n = q1(conn, 'SELECT COUNT(*) n FROM slots WHERE active=1')['n'] or 1
    rows = q(conn, """SELECT room_id, room_name, building_name,
                             COUNT(*) total, SUM(status IN ('checked','done')) attended,
                             SUM(status='missed') missed
                      FROM v_reservation WHERE day >= ? AND day <= ?
                      GROUP BY room_id, room_name, building_name""", (since, today.isoformat()))
    out = []
    for r in rows:
        cap = seats.get(r['room_id'], 0) * slot_n * days
        out.append({**r, 'attended': r['attended'] or 0, 'missed': r['missed'] or 0,
                    'usage': round(r['total'] / cap * 100, 1) if cap else 0.0,
                    'attend_rate': round((r['attended'] or 0) / r['total'] * 100, 1) if r['total'] else 0.0})
    out.sort(key=lambda x: x['usage'], reverse=True)
    return out


# 时段热度：近 N 天各个时段被预约多少次，用来判断哪些时段该多开放
def stats_slots(conn, days=30):
    today = now().date()
    since = (today - timedelta(days=days - 1)).isoformat()
    rows = q(conn, """SELECT slot_id, slot_name, start_time, end_time, COUNT(*) total,
                             SUM(status IN ('checked','done')) attended,
                             SUM(status='missed') missed
                      FROM v_reservation WHERE day >= ? AND day <= ?
                      GROUP BY slot_id, slot_name, start_time, end_time
                      ORDER BY start_time""", (since, today.isoformat()))
    for r in rows:
        r['attended'] = r['attended'] or 0
        r['missed'] = r['missed'] or 0
        r['attend_rate'] = round(r['attended'] / r['total'] * 100, 1) if r['total'] else 0.0
    return rows


# 违约统计：类型分布、信用分档、信用最低的八人、违约最多的人
def stats_violations(conn, days=90):
    since = (now().date() - timedelta(days=days - 1)).isoformat()
    types = q(conn, """SELECT type, COUNT(*) n, SUM(points) pts FROM violations
                       WHERE created_at >= ? GROUP BY type""", (since,))
    dist = q(conn, """SELECT CASE WHEN credit_score>=90 THEN '90-100'
                                   WHEN credit_score>=80 THEN '80-89'
                                   WHEN credit_score>=70 THEN '70-79'
                                   WHEN credit_score>=60 THEN '60-69'
                                   ELSE '60 以下' END band, COUNT(*) n
                      FROM users WHERE role='student' GROUP BY band""")
    rank = q(conn, 'SELECT * FROM v_credit_rank ORDER BY credit_score ASC, total_points DESC LIMIT 8')
    top = q(conn, """SELECT u.name, u.student_no, COUNT(*) n,
                            SUM(r.status IN ('checked','done')) attended,
                            SUM(r.status='missed') missed
                     FROM reservations r JOIN users u ON u.id=r.user_id
                     WHERE r.day >= ? GROUP BY u.id ORDER BY n DESC LIMIT 10""",
            (since,))
    for t in top:
        t['attended'] = t['attended'] or 0
        t['missed'] = t['missed'] or 0
    return {'types': types, 'credit_band': dist, 'lowest': rank, 'top_users': top}


# HTTP 层
class Handler(BaseHTTPRequestHandler):
    server_version = 'StudyRoom/2.0'
    protocol_version = 'HTTP/1.1'

    # 输出辅助
    def send_json(self, payload, status=200, cookie=None):
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        if cookie:
            self.send_header('Set-Cookie', cookie)
        self.end_headers()
        self.wfile.write(body)

    # 成功响应
    def ok(self, data=None, message='ok', cookie=None):
        self.send_json({'ok': True, 'message': message, 'data': data}, 200, cookie)

    # 失败响应：Problem 带自己的状态码，其余异常一律按服务端错误处理
    def fail(self, exc):
        if isinstance(exc, Problem):
            self.send_json({'ok': False, 'message': exc.message, 'code': exc.code}, exc.status)
        else:
            traceback.print_exc()
            self.send_json({'ok': False, 'message': '服务器内部错误', 'code': 'SERVER_ERROR'}, 500)

    # 读请求体并解析 JSON，空体当空对象处理
    def body(self):
        length = int(self.headers.get('Content-Length') or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode('utf-8') or '{}')
        except Exception:
            raise Problem('请求体不是合法 JSON')

    # 取查询串参数，同名参数保留最后一个
    def params(self):
        return {k: v[-1] for k, v in parse_qs(urlsplit(self.path).query).items()}

    # 默认不刷访问日志，排查问题的时候把 STUDY_VERBOSE 设成 1 才输出
    def log_message(self, fmt, *args):
        if os.environ.get('STUDY_VERBOSE'):
            sys.stderr.write('%s - %s\n' % (self.address_string(), fmt % args))

    # 会话
    def current(self):
        raw = SimpleCookie(self.headers.get('Cookie') or '').get(COOKIE)
        if not raw:
            return None
        token = token_digest(raw.value)
        with database() as conn:
            row = q1(conn, """SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id
                              WHERE s.token=? AND s.expires_at > ?""", (token, int(now().timestamp())))
        if not row or not row['active']:
            return None
        return row

    # 确认已登录，再校验角色够不够
    def need(self, role=None):
        user = self.current()
        if not user:
            raise Problem('请先登录', 401, 'UNAUTHORIZED')
        if role and user['role'] != role:
            raise Problem('当前角色无权访问', 403, 'FORBIDDEN')
        return user

    # 路由
    def do_GET(self):
        self.dispatch('GET')

    # POST 请求交给 dispatch
    def do_POST(self):
        self.dispatch('POST')

    # PUT 请求交给 dispatch
    def do_PUT(self):
        self.dispatch('PUT')

    # DELETE 请求交给 dispatch
    def do_DELETE(self):
        self.dispatch('DELETE')

    # 分发入口：先看是不是静态资源，再逐条匹配路由表，都不中就是 404
    def dispatch(self, method):
        path = urlsplit(self.path).path
        try:
            if not path.startswith('/api/'):
                return self.static(path)
            for rx, methods, handler in ROUTES:
                m = rx.fullmatch(path)
                if m and method in methods:
                    return handler(self, *m.groups())
            raise Problem('接口不存在', 404, 'NOT_FOUND')
        except Problem as exc:
            self.fail(exc)
        except Exception as exc:
            self.fail(exc)

    # 静态文件：只允许读 static 目录里的文件，拼出来的路径要再确认没跑出目录
    def static(self, path):
        if path in ('/', '/index.html'):
            target = ROOT / 'static' / 'index.html'
        else:
            part = path.lstrip('/').replace('\\', '/')
            if part.startswith('static/'):
                part = part[len('static/'):]
            target = (ROOT / 'static' / part).resolve()
            if not str(target).startswith(str((ROOT / 'static').resolve())):
                raise Problem('禁止访问', 403)
        if not target.exists() or not target.is_file():
            return self.send_json({'ok': False, 'message': '页面不存在'}, 404)
        ctype = mimetypes.guess_type(target.name)[0] or 'application/octet-stream'
        if target.suffix in ('.html', '.css', '.js', '.svg', '.json'):
            ctype += '; charset=utf-8'
        data = target.read_bytes()
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-cache')
        self.end_headers()
        self.wfile.write(data)


# 接口实现
def api_login(h):
    b = h.body()
    username = (b.get('username') or '').strip()
    password = b.get('password') or ''
    if not username or not password:
        raise Problem('请输入账号和密码')
    with database() as conn:
        user = q1(conn, 'SELECT * FROM users WHERE username=?', (username,))
    if not user or not verify_pwd(password, user['password_hash']):
        raise Problem('账号或密码不正确', 401, 'BAD_CREDENTIALS')
    if not user['active']:
        raise Problem('账号已被停用，请联系管理员', 403, 'DISABLED')
    raw = secrets.token_urlsafe(32)
    with database() as conn:
        conn.execute('DELETE FROM sessions WHERE expires_at < ?', (int(now().timestamp()),))
        conn.execute('INSERT INTO sessions(token,user_id,expires_at) VALUES (?,?,?)',
                     (token_digest(raw), user['id'], int(now().timestamp()) + 86400 * 2))
        log(conn, user['id'], 'login', 'users', user['id'], '登录系统')
    cookie = f'{COOKIE}={raw}; Path=/; HttpOnly; SameSite=Strict; Max-Age=172800'
    me = {k: user[k] for k in ('id', 'username', 'name', 'role', 'student_no', 'credit_score')}
    h.ok(me, '登录成功', cookie)


# 退出：删掉服务端的会话记录，同时清掉浏览器的 Cookie
def api_logout(h):
    raw = SimpleCookie(h.headers.get('Cookie') or '').get(COOKIE)
    if raw:
        with database() as conn:
            conn.execute('DELETE FROM sessions WHERE token=?', (token_digest(raw.value),))
    h.ok(None, '已退出', f'{COOKIE}=; Path=/; Max-Age=0')


# 当前登录人；没登录就返回空
def api_me(h):
    user = h.current()
    if not user:
        return h.send_json({'ok': True, 'data': None}, 200)
    h.ok({k: user[k] for k in ('id', 'username', 'name', 'role', 'student_no', 'credit_score')})


# 注册：账号、密码强度、姓名、学号逐项校验，学号重复由唯一索引兜底
def api_register(h):
    b = h.body()
    username = (b.get('username') or '').strip()
    name = (b.get('name') or '').strip()
    student_no = (b.get('student_no') or '').strip() or None
    password = b.get('password') or ''
    if not re.fullmatch(r'[A-Za-z0-9_]{4,20}', username):
        raise Problem('账号需为 4–20 位字母、数字或下划线')
    name = re.sub(r'\s+', ' ', name)
    if not 2 <= len(name) <= 20:
        raise Problem('姓名需为 2–20 个字符')
    if not re.fullmatch(r"[ \u4e00-\u9fa5A-Za-z·.'-]{2,20}", name):
        raise Problem('姓名须为 2–20 字，只能含中文或字母')
    if not re.search(r'[\u4e00-\u9fa5A-Za-z]', name):
        raise Problem('姓名须为 2–20 字，只能含中文或字母')
    if not 8 <= len(password) <= 64:
        raise Problem('密码长度需为 8–64 位')
    if not re.search(r'[A-Za-z]', password) or not re.search(r'[0-9]', password):
        raise Problem('密码需同时包含字母和数字，不能是纯数字或纯字母')
    if student_no and not re.fullmatch(r'[0-9]{6,20}', student_no):
        raise Problem('学号应为 6–20 位数字')
    with database(immediate=True) as conn:
        if q1(conn, 'SELECT id FROM users WHERE username=?', (username,)):
            raise Problem('该账号已被注册', 409, 'DUP_USERNAME')
        if student_no and q1(conn, 'SELECT id FROM users WHERE student_no=?', (student_no,)):
            raise Problem('该学号已注册过账号', 409, 'DUP_STUDENT_NO')
        uid = conn.execute("""INSERT INTO users(username,name,password_hash,role,student_no,created_at)
                              VALUES (?,?,?,'student',?,?)""",
                           (username, name, hash_pwd(password), student_no, stamp(now()))).lastrowid
        log(conn, uid, 'register', 'users', uid, f'新学生账号 {username}')
    h.ok({'id': uid, 'username': username}, '注册成功，请登录')


def api_catalog(h):
    """公开目录：楼栋、自习室、时段、最近公告。"""
    with database() as conn:
        settle(conn)
        buildings = q(conn, 'SELECT id,name,campus FROM buildings WHERE active=1 ORDER BY id')
        rooms = q(conn, """SELECT r.id, r.name, r.floor, r.description, b.name AS building_name,
                                  b.id AS building_id,
                                  (SELECT COUNT(*) FROM seats s WHERE s.room_id=r.id AND s.active=1) AS seat_count
                           FROM rooms r JOIN buildings b ON b.id=r.building_id
                           WHERE r.active=1 AND b.active=1 ORDER BY b.id, r.floor, r.id""")
        slots = q(conn, 'SELECT id,name,start_time,end_time FROM slots WHERE active=1 ORDER BY start_time')
        notices = q(conn, """SELECT a.id,a.title,a.body,a.created_at,u.name AS author
                             FROM announcements a JOIN users u ON u.id=a.author_id
                             WHERE a.active=1 ORDER BY a.created_at DESC LIMIT 6""")
        clock = now().strftime('%H:%M')
        slot_now = current_slot(conn, clock)
        room_today = q(conn, """SELECT s.room_id, COUNT(*) n FROM reservations b
                                JOIN seats s ON s.id = b.seat_id
                                WHERE b.day=? AND b.slot_id=? AND b.status IN ('booked','checked')
                                GROUP BY s.room_id""",
                       (now().date().isoformat(), slot_now['id'] if slot_now else 0))
    used = {r['room_id']: r['n'] for r in room_today}
    for r in rooms:
        cap = r['seat_count']
        r['today_usage'] = round(used.get(r['id'], 0) / cap * 100, 1) if cap else 0.0
    h.ok({'buildings': buildings, 'rooms': rooms, 'slots': slots, 'notices': notices,
          'window_days': WINDOW_DAYS, 'today': now().date().isoformat(),
          'now_slot': slot_now['name'] if slot_now else ''})


def parse_day(text, window=False, action='查看'):
    """统一收口日期参数：先卡格式，再按需要卡在预约窗口内。"""
    try:
        target = date.fromisoformat(str(text))
    except ValueError:
        raise Problem('日期格式应为 YYYY-MM-DD')
    if window:
        today = now().date()
        if not (today <= target <= today + timedelta(days=WINDOW_DAYS - 1)):
            suffix = '座位情况' if action == '查看' else '时段'
            raise Problem(f'只能{action}今天起 {WINDOW_DAYS} 天内的{suffix}')
    return target.isoformat()


# 座位图接口：参数校验完交给 seat_board 取数
def api_board(h):
    p = h.params()
    try:
        room_id, slot_id = int(p['room_id']), int(p['slot_id'])
    except (KeyError, ValueError):
        raise Problem('缺少 room_id / slot_id 参数')
    day = parse_day(p.get('day', ''), window=True)
    with database() as conn:
        room = q1(conn, """SELECT r.*, b.name AS building_name, b.active AS building_active
                           FROM rooms r JOIN buildings b ON b.id=r.building_id WHERE r.id=?""", (room_id,))
        if not room:
            raise Problem('自习室不存在', 404)
        if not room['active'] or not room['building_active']:
            raise Problem('该自习室已停用，暂不开放选座', 409, 'ROOM_CLOSED')
        slot = q1(conn, 'SELECT * FROM slots WHERE id=? AND active=1', (slot_id,))
        if not slot:
            raise Problem('时段不存在或已停用', 404)
        seats = seat_board(conn, room_id, day, slot_id)
    h.ok({'room': room, 'slot': slot, 'seats': seats, 'day': day})


# 提交预约
def api_reserve(h):
    user = h.need('student')
    b = h.body()
    try:
        seat_id, slot_id = int(b['seat_id']), int(b['slot_id'])
    except (KeyError, ValueError, TypeError):
        raise Problem('参数不完整')
    day = parse_day(b.get('day', ''), window=True, action='预约')
    settle_now()
    with database(immediate=True) as conn:
        res = create_reservation(conn, user['id'], seat_id, slot_id, day)
    h.ok(res, '预约成功')


def api_my_reservations(h):
    """我的预约：进行中的全部列出，历史记录按页返回（默认每页 10 条）。"""
    user = h.need('student')
    p = h.params()
    try:
        page = max(1, int(p.get('page', 1)))
        size = min(max(int(p.get('size', 10)), 5), 50)
    except ValueError:
        raise Problem('分页参数应为整数')
    with database() as conn:
        settle(conn)
        live = q(conn, """SELECT * FROM v_reservation
                          WHERE user_id=? AND status IN ('booked','checked')
                          ORDER BY day, start_time""", (user['id'],))
        total = q1(conn, """SELECT COUNT(*) n FROM reservations
                            WHERE user_id=? AND status NOT IN ('booked','checked')""",
                   (user['id'],))['n']
        history = q(conn, """SELECT * FROM v_reservation
                             WHERE user_id=? AND status NOT IN ('booked','checked')
                             ORDER BY day DESC, start_time DESC LIMIT ? OFFSET ?""",
                    (user['id'], size, (page - 1) * size))
        summary = q1(conn, """SELECT COUNT(*) all_count, SUM(status='done') done, SUM(status='missed') missed,
                                     SUM(status='cancelled') cancelled, SUM(status IN ('booked','checked')) active
                              FROM reservations WHERE user_id=?""", (user['id'],))
        credit = q1(conn, 'SELECT credit_score FROM users WHERE id=?', (user['id'],))
        violations = q(conn, """SELECT v.*, r.day, s.name AS slot_name FROM violations v
                                LEFT JOIN reservations r ON r.id=v.reservation_id
                                LEFT JOIN slots s ON s.id=r.slot_id
                                WHERE v.user_id=? ORDER BY v.created_at DESC LIMIT 20""", (user['id'],))
    for r in live + history:
        r['status_cn'] = STATUS_CN.get(r['status'], r['status'])
    pages = max(1, (total + size - 1) // size)
    h.ok({'live': live, 'history': history, 'total': total, 'page': page, 'size': size,
          'pages': pages,
          'summary': {k: (summary[k] or 0) for k in ('all_count', 'done', 'missed', 'cancelled', 'active')},
          'credit': credit['credit_score'], 'violations': violations})


# 我的预约上的四类操作：签到、签退、取消、换座
def api_res_action(h, rid, action):
    user = h.need('student')
    rid = int(rid)
    if action not in ('cancel', 'checkin', 'checkout', 'move'):
        raise Problem('未知操作', 404)
    seat_id = None
    if action == 'move':
        b = h.body()
        try:
            seat_id = int(b['seat_id'])
        except (KeyError, ValueError, TypeError):
            raise Problem('请选择要换到的座位')
    res, msg = None, ''
    settle_now()
    with database(immediate=True) as conn:
        if action == 'cancel':
            cancel_reservation(conn, rid, user['id'], False)
            msg = '已取消预约'
        elif action == 'checkin':
            res = check_in(conn, rid, user['id'])
            msg = '签到成功'
        elif action == 'checkout':
            res = check_out(conn, rid, user['id'])
            msg = '签退成功，座位已释放'
        else:
            res = move_reservation(conn, rid, user['id'], seat_id)
            msg = '换座成功，座位已更新'
    h.ok(res, msg)


# 反馈页数据：可以评价的自习室，加上自己提过的反馈
def api_feedback_list(h):
    user = h.need('student')
    with database() as conn:
        rooms = q(conn, """SELECT r.id, r.name, b.name AS building_name FROM rooms r
                           JOIN buildings b ON b.id=r.building_id WHERE r.active=1""")
        mine = q(conn, """SELECT f.*, r.name AS room_name FROM feedback f
                          JOIN rooms r ON r.id=f.room_id
                          WHERE f.user_id=? ORDER BY f.created_at DESC""", (user['id'],))
    h.ok({'rooms': rooms, 'items': mine})


# 提交反馈：评分 1–5，内容 5–300 字
def api_feedback_create(h):
    user = h.need('student')
    b = h.body()
    content = (b.get('content') or '').strip()
    try:
        room_id, rating = int(b['room_id']), int(b['rating'])
    except (KeyError, ValueError, TypeError):
        raise Problem('请选择自习室并给出评分')
    if not 1 <= rating <= 5:
        raise Problem('评分需在 1–5 之间')
    if not 5 <= len(content) <= 300:
        raise Problem('反馈内容需 5–300 字')
    with database(immediate=True) as conn:
        if not q1(conn, 'SELECT id FROM rooms WHERE id=?', (room_id,)):
            raise Problem('自习室不存在', 404)
        fid = conn.execute("""INSERT INTO feedback(user_id,room_id,rating,content,created_at)
                              VALUES (?,?,?,?,?)""",
                           (user['id'], room_id, rating, content, stamp(now()))).lastrowid
        log(conn, user['id'], 'create_feedback', 'feedback', fid, f'评分 {rating}')
    h.ok({'id': fid}, '反馈已提交')


# 公告列表
def api_notices(h):
    with database() as conn:
        rows = q(conn, """SELECT a.*, u.name AS author FROM announcements a
                          JOIN users u ON u.id=a.author_id WHERE a.active=1
                          ORDER BY a.created_at DESC""")
    h.ok(rows)


# 管理端
def api_admin_dashboard(h):
    h.need('admin')
    with database(immediate=True) as conn:
        overview = stats_overview(conn)
        trend = stats_trend(conn, 14)
        rooms = stats_rooms(conn, 30)
        slots = stats_slots(conn, 30)
        vio = stats_violations(conn)
    h.ok({'overview': overview, 'trend': trend, 'rooms': rooms, 'slots': slots, 'violations': vio})


# 趋势图数据，days 限制在合理范围内，防止一次查太多
def api_admin_trend(h):
    h.need('admin')
    try:
        days = min(max(int(h.params().get('days', 14)), 7), 90)
    except ValueError:
        raise Problem('days 应为整数')
    with database() as conn:
        h.ok(stats_trend(conn, days))


def api_admin_reservations(h):
    """管理端预约列表：按条件筛，分页返回，不再一刀切截断。"""
    h.need('admin')
    p = h.params()
    where, args = ['1=1'], []
    if p.get('day'):
        where.append('day = ?')
        args.append(parse_day(p['day']))
    status = p.get('status')
    if status:
        if status not in STATUS_CN:
            raise Problem('状态取值不合法')
        where.append('status = ?')
        args.append(status)
    if p.get('room_id'):
        try:
            where.append('room_id = ?')
            args.append(int(p['room_id']))
        except ValueError:
            raise Problem('room_id 应为整数')
    if p.get('keyword'):
        kw = f"%{p['keyword']}%"
        where.append('(user_name LIKE ? OR seat_code LIKE ? OR username LIKE ? OR student_no LIKE ?)')
        args += [kw, kw, kw, kw]
    try:
        page = max(1, int(p.get('page', 1)))
        size = min(max(int(p.get('size', 20)), 10), 100)
    except ValueError:
        raise Problem('分页参数应为整数')
    cond = ' AND '.join(where)
    order = ("ORDER BY CASE status WHEN 'booked' THEN 0 WHEN 'checked' THEN 1 "
             "WHEN 'missed' THEN 2 ELSE 3 END, day ASC, start_time ASC, id ASC")
    with database() as conn:
        settle(conn)
        total = q1(conn, f'SELECT COUNT(*) n FROM v_reservation WHERE {cond}', tuple(args))['n']
        rows = q(conn, f'SELECT * FROM v_reservation WHERE {cond} {order} LIMIT ? OFFSET ?',
                 tuple(args + [size, (page - 1) * size]))
    for r in rows:
        r['status_cn'] = STATUS_CN.get(r['status'], r['status'])
    h.ok({'items': rows, 'total': total, 'page': page, 'size': size,
          'pages': max(1, (total + size - 1) // size)})


# 管理端的三类处置：强制签到、标记完成、强制取消
def api_admin_res_action(h, rid, action):
    admin = h.need('admin')
    rid = int(rid)
    if action not in ('cancel', 'checkin', 'complete'):
        raise Problem('未知操作', 404)
    res, msg = None, ''
    settle_now()
    with database(immediate=True) as conn:
        if action == 'cancel':
            cancel_reservation(conn, rid, admin['id'], True, '管理员强制取消')
            msg = '已取消该预约，座位释放'
        elif action == 'checkin':
            res = check_in(conn, rid, None, force=True)
            msg = '已强制签到'
        else:
            row = q1(conn, 'SELECT * FROM reservations WHERE id=?', (rid,))
            if not row:
                raise Problem('预约不存在', 404)
            if row['status'] != 'checked':
                raise Problem('仅使用中的预约可标记完成', 409)
            # 与签退同一口径：先补签到记录的离场时间，T5 会把预约状态落到 done
            at = stamp(now())
            done = conn.execute('UPDATE checkins SET checkout_at=? '
                                'WHERE reservation_id=? AND checkout_at IS NULL', (at, rid))
            if not done.rowcount:
                conn.execute("UPDATE reservations SET status='done', ended_at=? WHERE id=?", (at, rid))
            log(conn, admin['id'], 'force_complete', 'reservations', rid, '管理员标记完成')
            msg = '已标记完成'
    h.ok(res, msg)


# 教学楼与自习室列表，带上座位数统计
def api_admin_rooms(h):
    h.need('admin')
    with database() as conn:
        buildings = q(conn, """SELECT b.*, (SELECT COUNT(*) FROM rooms r WHERE r.building_id=b.id) AS room_count
                               FROM buildings b ORDER BY b.id""")
        rooms = q(conn, """SELECT r.*, b.name AS building_name,
                                  (SELECT COUNT(*) FROM seats s WHERE s.room_id=r.id) AS seat_total,
                                  (SELECT COUNT(*) FROM seats s WHERE s.room_id=r.id AND s.active=1) AS seat_active
                           FROM rooms r JOIN buildings b ON b.id=r.building_id
                           ORDER BY b.id, r.floor, r.id""")
    h.ok({'buildings': buildings, 'rooms': rooms})


# 新增或编辑自习室，同一栋楼里不允许重名
def api_admin_room_save(h):
    h.need('admin')
    b = h.body()
    try:
        bidding, floor = int(b['building_id']), int(b['floor'])
    except (KeyError, ValueError, TypeError):
        raise Problem('请选择教学楼并填写楼层')
    name = (b.get('name') or '').strip()
    if not 2 <= len(name) <= 20:
        raise Problem('自习室名称需 2–20 字')
    if not 1 <= floor <= 30:
        raise Problem('楼层需在 1–30 之间')
    desc = (b.get('description') or '').strip()
    with database(immediate=True) as conn:
        building = q1(conn, 'SELECT * FROM buildings WHERE id=?', (bidding,))
        if not building:
            raise Problem('教学楼不存在，请先在教室管理中添加', 404)
        if not building['active'] and not b.get('id'):
            raise Problem('该教学楼已停用，不能在其下新增自习室', 409)
        existing = None
        if b.get('id'):
            rid = int(b['id'])
            existing = q1(conn, 'SELECT * FROM rooms WHERE id=?', (rid,))
            if not existing:
                raise Problem('自习室不存在或已被删除', 404)
        # 编辑时没显式带 active 就保持原状态，避免改个描述把停用的自习室又放出来
        if existing and 'active' not in b:
            active = existing['active']
        else:
            active = 1 if b.get('active', True) else 0
        try:
            if existing:
                conn.execute('UPDATE rooms SET building_id=?, name=?, floor=?, description=?, active=? WHERE id=?',
                             (bidding, name, floor, desc, active, rid))
            else:
                rid = conn.execute("""INSERT INTO rooms(building_id,name,floor,description,active,created_at)
                                      VALUES (?,?,?,?,?,?)""",
                                   (bidding, name, floor, desc, active, stamp(now()))).lastrowid
        except sqlite3.IntegrityError:
            raise Problem('同一教学楼内已存在同名自习室', 409, 'DUP_ROOM')
        log(conn, h.current()['id'], 'save_room', 'rooms', rid, name)
    h.ok({'id': rid}, '已保存')


# 删除自习室：有历史预约或者反馈就拒绝，引导改成停用
def api_admin_room_delete(h, rid):
    h.need('admin')
    rid = int(rid)
    with database(immediate=True) as conn:
        row = q1(conn, """SELECT r.*, (SELECT COUNT(*) FROM reservations b JOIN seats s ON s.id=b.seat_id
                          WHERE s.room_id=r.id) n,
                          (SELECT COUNT(*) FROM feedback f WHERE f.room_id=r.id) fb
                          FROM rooms r WHERE r.id=?""", (rid,))
        if not row:
            raise Problem('自习室不存在', 404)
        # 有历史预约就拒绝删除。物理删除座位会连带让这些预约变成孤儿数据，
        # 履约率、上座率、违约记录都会失真，所以只允许"停用"下线。
        if row['n']:
            raise Problem(f'该自习室有 {row["n"]} 条历史预约记录，不能删除。请改为停用，'
                          '停用后不再对师生开放，历史数据也保留下来', 409, 'ROOM_IN_USE')
        # 意见反馈同样属于历史数据，不能跟着房间一起物理删掉
        if row['fb']:
            raise Problem(f'该自习室还有 {row["fb"]} 条意见反馈，不能删除。请改为停用',
                          409, 'ROOM_IN_USE')
        conn.execute('DELETE FROM seats WHERE room_id=?', (rid,))
        conn.execute('DELETE FROM rooms WHERE id=?', (rid,))
        log(conn, h.current()['id'], 'delete_room', 'rooms', rid, row['name'])
    h.ok(None, '已删除')


# 某间自习室的座位列表，带上各自的预约次数
def api_admin_seats(h):
    h.need('admin')
    rid = h.params().get('room_id')
    try:
        rid = int(rid)
    except (TypeError, ValueError):
        raise Problem('room_id 应为整数')
    with database() as conn:
        if not q1(conn, 'SELECT id FROM rooms WHERE id=?', (rid,)):
            raise Problem('自习室不存在', 404)
        rows = q(conn, """SELECT s.*, (SELECT COUNT(*) FROM reservations b
                                      WHERE b.seat_id=s.id AND b.status IN ('booked','checked')
                                        AND b.day>=?) AS active_res
                          FROM seats s WHERE s.room_id=? ORDER BY s.code""",
                 (now().date().isoformat(), rid))
    h.ok(rows)


# 新增或编辑座位，编号格式和区域取值范围都在这里卡
def api_admin_seat_save(h):
    h.need('admin')
    b = h.body()
    try:
        room_id = int(b['room_id'])
    except (KeyError, ValueError, TypeError):
        raise Problem('缺少 room_id')
    code = (b.get('code') or '').strip()
    if not re.fullmatch(r'[A-Z]{1,2}[0-9]{2,3}', code):
        raise Problem('座位编号格式应为字母加数字，如 A01')
    zone = b.get('zone') or '中间'
    if zone not in ('靠窗', '中间', '内侧'):
        raise Problem('区域只能是靠窗 / 中间 / 内侧')
    power = 1 if b.get('power') else 0
    active = 1 if b.get('active', True) else 0
    with database(immediate=True) as conn:
        if b.get('id'):
            if not q1(conn, 'SELECT id FROM seats WHERE id=?', (int(b['id']),)):
                raise Problem('座位不存在', 404)
        else:
            room = q1(conn, 'SELECT * FROM rooms WHERE id=?', (room_id,))
            if not room:
                raise Problem('自习室不存在', 404)
            if not room['active']:
                raise Problem('该自习室已停用，不能新增座位', 409)
        try:
            if b.get('id'):
                sid = int(b['id'])
                conn.execute('UPDATE seats SET code=?,zone=?,power=?,active=? WHERE id=?',
                             (code, zone, power, active, sid))
            else:
                sid = conn.execute("""INSERT INTO seats(room_id,code,zone,power,active)
                                      VALUES (?,?,?,?,?)""", (room_id, code, zone, power, active)).lastrowid
        except sqlite3.IntegrityError:
            raise Problem('该自习室内座位编号重复', 409, 'DUP_SEAT')
        log(conn, h.current()['id'], 'save_seat', 'seats', sid, code)
    h.ok({'id': sid}, '已保存')


def api_admin_seats_batch(h):
    """按行数与起止编号批量生成座位。"""
    h.need('admin')
    b = h.body()
    try:
        room_id = int(b['room_id'])
        count = int(b['count'])
        start = int(b.get('start') or 1)
    except (KeyError, ValueError, TypeError):
        raise Problem('参数不完整')
    if not 1 <= count <= 80:
        raise Problem('单次生成数量需在 1–80 之间')
    prefix = (b.get('prefix') or 'A').strip().upper()
    if not re.fullmatch(r'[A-Z]{1,2}', prefix):
        raise Problem('编号前缀应为 1–2 个字母')
    with database(immediate=True) as conn:
        room = q1(conn, 'SELECT * FROM rooms WHERE id=?', (room_id,))
        if not room:
            raise Problem('自习室不存在', 404)
        if not room['active']:
            raise Problem('该自习室已停用，不能批量生成座位', 409)
        created = 0
        for i in range(count):
            n = start + i
            code = f'{prefix}{n:02d}'
            zone = '靠窗' if n <= count // 3 else ('中间' if n <= count * 2 // 3 else '内侧')
            try:
                conn.execute("""INSERT INTO seats(room_id,code,zone,power,active)
                                VALUES (?,?,?,?,1)""", (room_id, code, zone, int(n % 3 != 0))).lastrowid
                created += 1
            except sqlite3.IntegrityError:
                continue
        skipped = count - created
        log(conn, h.current()['id'], 'batch_seats', 'rooms', room_id,
            f'新增 {created} 个座位，跳过 {skipped} 个')
    msg = f'已新增 {created} 个座位'
    if skipped:
        msg += f'，跳过 {skipped} 个（编号已存在）'
    h.ok({'created': created, 'skipped': skipped}, msg)


# 删除座位：有历史预约就拒绝，引导改成停用
def api_admin_seat_delete(h, sid):
    h.need('admin')
    sid = int(sid)
    with database(immediate=True) as conn:
        row = q1(conn, """SELECT s.*, (SELECT COUNT(*) FROM reservations b WHERE b.seat_id=s.id) n
                          FROM seats s WHERE s.id=?""", (sid,))
        if not row:
            raise Problem('座位不存在', 404)
        if row['n']:
            raise Problem('该座位存在历史预约，不能删除，请改为停用座位', 409, 'SEAT_IN_USE')
        conn.execute('DELETE FROM seats WHERE id=?', (sid,))
        log(conn, h.current()['id'], 'delete_seat', 'seats', sid, row['code'])
    h.ok(None, '已删除')


# 教学楼列表，带上各自的房间数
def api_admin_buildings(h):
    h.need('admin')
    with database() as conn:
        h.ok(q(conn, """SELECT b.*, (SELECT COUNT(*) FROM rooms r WHERE r.building_id=b.id) room_count
                        FROM buildings b ORDER BY b.id"""))


# 新增或编辑教学楼
def api_admin_building_save(h):
    h.need('admin')
    b = h.body()
    name = (b.get('name') or '').strip()
    campus = (b.get('campus') or '').strip()
    if not 2 <= len(name) <= 20 or not 2 <= len(campus) <= 20:
        raise Problem('楼栋名称与校区需为 2–20 字')
    with database(immediate=True) as conn:
        existing = None
        if b.get('id'):
            bid = int(b['id'])
            existing = q1(conn, 'SELECT * FROM buildings WHERE id=?', (bid,))
            if not existing:
                raise Problem('教学楼不存在或已被删除', 404)
        # 同自习室：编辑时没带 active 就保留原状态
        if existing and 'active' not in b:
            active = existing['active']
        else:
            active = 1 if b.get('active', True) else 0
        try:
            if existing:
                conn.execute('UPDATE buildings SET name=?, campus=?, active=? WHERE id=?',
                             (name, campus, active, bid))
            else:
                bid = conn.execute('INSERT INTO buildings(name,campus,active,created_at) VALUES (?,?,?,?)',
                                   (name, campus, active, stamp(now()))).lastrowid
        except sqlite3.IntegrityError:
            raise Problem('楼栋名称重复', 409, 'DUP_BUILDING')
        log(conn, h.current()['id'], 'save_building', 'buildings', bid, name)
    h.ok({'id': bid}, '已保存')


# 删除教学楼：底下还有自习室就拒绝，先清空或者迁移
def api_admin_building_delete(h, bid):
    h.need('admin')
    bid = int(bid)
    with database(immediate=True) as conn:
        row = q1(conn, 'SELECT * FROM buildings WHERE id=?', (bid,))
        if not row:
            raise Problem('教学楼不存在', 404)
        rooms = q1(conn, 'SELECT COUNT(*) n FROM rooms WHERE building_id=?', (bid,))['n']
        if rooms:
            raise Problem(f'该教学楼还有 {rooms} 间自习室，先把自习室删除或迁移出去', 409, 'BUILDING_IN_USE')
        conn.execute('DELETE FROM buildings WHERE id=?', (bid,))
        log(conn, h.current()['id'], 'delete_building', 'buildings', bid, row['name'])
    h.ok(None, '已删除')


# 用户列表，带预约数和违约数，可以按角色筛
def api_admin_users(h):
    h.need('admin')
    p = h.params()
    sql = """SELECT u.*, (SELECT COUNT(*) FROM reservations r WHERE r.user_id=u.id) res_count,
                    (SELECT COUNT(*) FROM violations v WHERE v.user_id=u.id) vio_count
             FROM users u WHERE 1=1"""
    args = []
    if p.get('keyword'):
        sql += ' AND (u.name LIKE ? OR u.username LIKE ? OR u.student_no LIKE ?)'
        kw = f"%{p['keyword']}%"
        args += [kw, kw, kw]
    sql += ' ORDER BY u.role DESC, u.id LIMIT 200'
    with database() as conn:
        rows = q(conn, sql, tuple(args))
    h.ok(rows)


# 改用户：启停用或者调整信用分，管理员账号不允许停用
def api_admin_user_update(h, uid):
    h.need('admin')
    b = h.body()
    uid = int(uid)
    with database(immediate=True) as conn:
        row = q1(conn, 'SELECT * FROM users WHERE id=?', (uid,))
        if not row:
            raise Problem('用户不存在', 404)
        if 'active' in b:
            if row['role'] == 'admin':
                raise Problem('不能停用管理员账号', 403)
            conn.execute('UPDATE users SET active=? WHERE id=?', (1 if b['active'] else 0, uid))
            log(conn, h.current()['id'], 'toggle_user', 'users', uid,
                '启用' if b['active'] else '停用')
        if 'credit_score' in b:
            try:
                score = int(b['credit_score'])
            except (TypeError, ValueError):
                raise Problem('信用分需为 0–100 的整数')
            if not 0 <= score <= 100:
                raise Problem('信用分需为 0–100 的整数')
            conn.execute('UPDATE users SET credit_score=? WHERE id=?', (score, uid))
            log(conn, h.current()['id'], 'adjust_credit', 'users', uid, f'调整为 {score}')
    h.ok(None, '已更新')


# 违约记录列表，可以按用户和类型筛
def api_admin_violations(h):
    h.need('admin')
    p = h.params()
    base = """SELECT v.*, u.name, u.student_no, u.credit_score, r.day, s.name AS slot_name,
                     b.name AS building_name, rm.name AS room_name
              FROM violations v JOIN users u ON u.id=v.user_id
              LEFT JOIN reservations r ON r.id=v.reservation_id
              LEFT JOIN slots s ON s.id=r.slot_id
              LEFT JOIN seats st ON st.id=r.seat_id
              LEFT JOIN rooms rm ON rm.id=st.room_id
              LEFT JOIN buildings b ON b.id=rm.building_id
              WHERE 1=1"""
    args = []
    if p.get('user_id'):
        try:
            args.append(int(p['user_id']))
        except ValueError:
            raise Problem('user_id 应为整数')
        base += ' AND v.user_id=?'
    try:
        page = max(1, int(p.get('page', 1)))
        size = min(max(int(p.get('size', 20)), 10), 100)
    except ValueError:
        raise Problem('分页参数应为整数')
    with database() as conn:
        total = q1(conn, 'SELECT COUNT(*) n FROM violations WHERE 1=1' + (
            ' AND user_id=?' if args else ''), tuple(args))['n']
        rows = q(conn, base + ' ORDER BY v.created_at DESC LIMIT ? OFFSET ?',
                 tuple(args + [size, (page - 1) * size]))
    h.ok({'items': rows, 'total': total, 'page': page, 'size': size,
          'pages': max(1, (total + size - 1) // size)})


# 反馈列表，按处理状态筛
def api_admin_feedback(h):
    h.need('admin')
    p = h.params()
    sql = """SELECT f.*, u.name, u.student_no, r.name AS room_name, b.name AS building_name
             FROM feedback f JOIN users u ON u.id=f.user_id
             JOIN rooms r ON r.id=f.room_id JOIN buildings b ON b.id=r.building_id WHERE 1=1"""
    args = []
    if p.get('status'):
        sql += ' AND f.status=?'
        args.append(p['status'])
    sql += ' ORDER BY f.created_at DESC LIMIT 100'
    with database() as conn:
        h.ok(q(conn, sql, tuple(args)))


# 回复反馈，状态同步改成已回复
def api_admin_feedback_reply(h, fid):
    h.need('admin')
    b = h.body()
    reply = (b.get('reply') or '').strip()
    if not 2 <= len(reply) <= 300:
        raise Problem('回复内容需 2–300 字')
    with database(immediate=True) as conn:
        if not q1(conn, 'SELECT id FROM feedback WHERE id=?', (fid,)):
            raise Problem('反馈不存在', 404)
        conn.execute("UPDATE feedback SET reply=?, status='replied', replied_at=? WHERE id=?",
                     (reply, stamp(now()), fid))
        log(conn, h.current()['id'], 'reply_feedback', 'feedback', fid, reply[:40])
    h.ok(None, '已回复')


# 公告列表，管理端连已下架的一起看到
def api_admin_announcements(h):
    h.need('admin')
    with database() as conn:
        h.ok(q(conn, """SELECT a.*, u.name AS author FROM announcements a
                        JOIN users u ON u.id=a.author_id ORDER BY a.created_at DESC"""))


# 新增或编辑公告
def api_admin_announcement_save(h):
    admin = h.need('admin')
    b = h.body()
    title = (b.get('title') or '').strip()
    body_text = (b.get('body') or '').strip()
    if not 4 <= len(title) <= 40:
        raise Problem('标题需 4–40 字')
    if not 10 <= len(body_text) <= 500:
        raise Problem('正文需 10–500 字')
    with database(immediate=True) as conn:
        existing = None
        if b.get('id'):
            aid = int(b['id'])
            existing = q1(conn, 'SELECT * FROM announcements WHERE id=?', (aid,))
            if not existing:
                raise Problem('公告不存在或已被删除', 404)
        # 编辑已撤下的公告不应顺手把它重新放出来，除非显式传 active
        if existing and 'active' not in b:
            active = existing['active']
        else:
            active = 1 if b.get('active', True) else 0
        if existing:
            conn.execute('UPDATE announcements SET title=?, body=?, active=? WHERE id=?',
                         (title, body_text, active, aid))
            log(conn, admin['id'], 'update_announcement', 'announcements', aid, title)
        else:
            aid = conn.execute("""INSERT INTO announcements(title,body,author_id,active,created_at)
                                  VALUES (?,?,?,?,?)""",
                               (title, body_text, admin['id'], active, stamp(now()))).lastrowid
    h.ok({'id': aid}, '已发布')


# 下架公告：只把 active 置 0，不物理删除，历史还能查到
def api_admin_announcement_delete(h, aid):
    h.need('admin')
    with database(immediate=True) as conn:
        if not q1(conn, 'SELECT id FROM announcements WHERE id=?', (aid,)):
            raise Problem('公告不存在', 404)
        conn.execute("UPDATE announcements SET active=0 WHERE id=?", (aid,))
        log(conn, h.current()['id'], 'hide_announcement', 'announcements', aid, '撤下公告')
    h.ok(None, '已撤下')


# 操作日志，带上操作人的姓名和账号
def api_admin_logs(h):
    h.need('admin')
    p = h.params()
    sql = """SELECT l.*, u.name AS actor_name, u.username AS actor_username FROM audit_logs l
             LEFT JOIN users u ON u.id=l.actor_id WHERE 1=1"""
    args = []
    if p.get('action'):
        sql += ' AND l.action=?'
        args.append(p['action'])
    sql += ' ORDER BY l.created_at DESC, l.id DESC LIMIT 200'
    with database() as conn:
        h.ok(q(conn, sql, tuple(args)))


# 导出预约明细 CSV，只导已经发生的日期，避免把未来的预约导进去
def api_admin_export(h):
    admin = h.need('admin')
    p = h.params()
    try:
        days = min(max(int(p.get('days', 30)), 1), 180)
    except ValueError:
        raise Problem('days 应为整数')
    today = now().date().isoformat()
    since = (now().date() - timedelta(days=days - 1)).isoformat()
    with database() as conn:
        settle(conn)
        # 导出的是"选定区间内已经发生的预约"，未来日期的单子不在统计口径里
        rows = q(conn, """SELECT day, slot_name, start_time, end_time, building_name, room_name,
                                 seat_code, user_name, student_no, status, created_at, checked_at, ended_at
                          FROM v_reservation WHERE day >= ? AND day <= ?
                          ORDER BY day, start_time""", (since, today))
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(['日期', '时段', '开始', '结束', '教学楼', '自习室', '座位', '姓名', '学号',
                     '状态', '创建时间', '签到时间', '结束时间'])
    for r in rows:
        writer.writerow([r['day'], r['slot_name'], r['start_time'], r['end_time'], r['building_name'],
                         r['room_name'], r['seat_code'], r['user_name'], r['student_no'] or '',
                         STATUS_CN.get(r['status'], r['status']), r['created_at'],
                         r['checked_at'] or '', r['ended_at'] or ''])
    data = '\ufeff' + buf.getvalue()
    self_body = data.encode('utf-8')
    h.send_response(200)
    h.send_header('Content-Type', 'text/csv; charset=utf-8')
    h.send_header('Content-Disposition',
                  f'attachment; filename="reservations_{since}_{now().date().isoformat()}.csv"')
    h.send_header('Content-Length', str(len(self_body)))
    h.end_headers()
    h.wfile.write(self_body)
    with database() as conn:
        log(conn, admin['id'], 'export_csv', 'reservations', 0, f'导出 {len(rows)} 条')


def sql_literal(v):
    """把 Python 值写成 SQL 字面量。"""
    if v is None:
        return 'NULL'
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, bytes):
        return "X'" + v.hex() + "'"
    return "'" + str(v).replace("'", "''") + "'"


def api_admin_backup(h):
    """导出整库数据为 INSERT 脚本，配合 schema.sql 可完整还原。

    重放数据前先把触发器 DROP 掉，导完再按原定义重建：
    否则每插入一条预约都会再触发一次审计/签到写入，还原出来的数据会翻倍。
    """
    admin = h.need('admin')
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    order = ['users', 'buildings', 'rooms', 'seats', 'slots', 'reservations',
             'checkins', 'violations', 'feedback', 'announcements', 'audit_logs']
    # sessions 是登录令牌表，属于运行时数据，既不进备份也不还原，避免把会话带出去
    skip = {'sessions'}
    existing = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    tables = [t for t in order if t in existing] + sorted(existing - set(order) - skip)
    triggers = list(conn.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'"))
    lines = ['-- 校园自习室预约管理系统 数据备份',
             f'-- 导出时间：{stamp(now())}',
             '-- 还原：sqlite3 new.db < schema.sql，再执行本文件',
             'PRAGMA foreign_keys=OFF;',
             'BEGIN TRANSACTION;']
    for trg in triggers:
        lines.append(f'DROP TRIGGER IF EXISTS {trg["name"]};')
    total = 0
    for table in tables:
        cols = [d[1] for d in conn.execute(f'PRAGMA table_info({table})')]
        for row in conn.execute(f'SELECT * FROM {table}'):
            lines.append(f'INSERT INTO {table} ({",".join(cols)}) VALUES '
                         f'({",".join(sql_literal(v) for v in row)});')
            total += 1
    for trg in triggers:
        lines.append(trg['sql'].rstrip(';') + ';')
    lines.append('COMMIT;')
    conn.close()
    payload = '\n'.join(lines).encode('utf-8')
    h.send_response(200)
    h.send_header('Content-Type', 'application/sql; charset=utf-8')
    h.send_header('Content-Disposition',
                  f'attachment; filename="study_room_{now().date().isoformat()}.sql"')
    h.send_header('Content-Length', str(len(payload)))
    h.end_headers()
    h.wfile.write(payload)
    with database() as conn:
        log(conn, admin['id'], 'export_sql', 'database', 0, f'备份 {len(tables)} 张表 {total} 行')


ROUTES = [
    (re.compile(r'/api/login'), {'POST'}, api_login),
    (re.compile(r'/api/logout'), {'POST'}, api_logout),
    (re.compile(r'/api/me'), {'GET'}, api_me),
    (re.compile(r'/api/register'), {'POST'}, api_register),
    (re.compile(r'/api/catalog'), {'GET'}, api_catalog),
    (re.compile(r'/api/board'), {'GET'}, api_board),
    (re.compile(r'/api/reservations'), {'POST'}, api_reserve),
    (re.compile(r'/api/reservations/mine'), {'GET'}, api_my_reservations),
    (re.compile(r'/api/reservations/(\d+)/(cancel|checkin|checkout|move)'), {'POST'}, api_res_action),
    (re.compile(r'/api/feedback'), {'GET'}, api_feedback_list),
    (re.compile(r'/api/feedback'), {'POST'}, api_feedback_create),
    (re.compile(r'/api/notices'), {'GET'}, api_notices),
    (re.compile(r'/api/admin/dashboard'), {'GET'}, api_admin_dashboard),
    (re.compile(r'/api/admin/trend'), {'GET'}, api_admin_trend),
    (re.compile(r'/api/admin/reservations'), {'GET'}, api_admin_reservations),
    (re.compile(r'/api/admin/reservations/(\d+)/(cancel|checkin|complete)'), {'POST'}, api_admin_res_action),
    (re.compile(r'/api/admin/rooms'), {'GET'}, api_admin_rooms),
    (re.compile(r'/api/admin/rooms'), {'POST'}, api_admin_room_save),
    (re.compile(r'/api/admin/rooms/(\d+)'), {'DELETE'}, api_admin_room_delete),
    (re.compile(r'/api/admin/seats'), {'GET'}, api_admin_seats),
    (re.compile(r'/api/admin/seats'), {'POST'}, api_admin_seat_save),
    (re.compile(r'/api/admin/seats/batch'), {'POST'}, api_admin_seats_batch),
    (re.compile(r'/api/admin/seats/(\d+)'), {'DELETE'}, api_admin_seat_delete),
    (re.compile(r'/api/admin/buildings'), {'GET'}, api_admin_buildings),
    (re.compile(r'/api/admin/buildings'), {'POST'}, api_admin_building_save),
    (re.compile(r'/api/admin/buildings/(\d+)'), {'DELETE'}, api_admin_building_delete),
    (re.compile(r'/api/admin/users'), {'GET'}, api_admin_users),
    (re.compile(r'/api/admin/users/(\d+)'), {'POST'}, api_admin_user_update),
    (re.compile(r'/api/admin/violations'), {'GET'}, api_admin_violations),
    (re.compile(r'/api/admin/feedback'), {'GET'}, api_admin_feedback),
    (re.compile(r'/api/admin/feedback/(\d+)/reply'), {'POST'}, api_admin_feedback_reply),
    (re.compile(r'/api/admin/announcements'), {'GET'}, api_admin_announcements),
    (re.compile(r'/api/admin/announcements'), {'POST'}, api_admin_announcement_save),
    (re.compile(r'/api/admin/announcements/(\d+)'), {'DELETE'}, api_admin_announcement_delete),
    (re.compile(r'/api/admin/logs'), {'GET'}, api_admin_logs),
    (re.compile(r'/api/admin/export.csv'), {'GET'}, api_admin_export),
    (re.compile(r'/api/admin/backup.sql'), {'GET'}, api_admin_backup),
]


# 启动
DEMO_STATE = DB.parent / (DB.name + '.demo.json')
DEMO_MAX_AGE = 6 * 3600      # 演示库超过 6 小时没用过就重灌


# 读演示数据记下的时间戳和时段，用来判断要不要重铺
def demo_state():
    try:
        return json.loads(DEMO_STATE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def demo_is_stale():
    """演示数据是"某一时刻的现场"：时段一走，当天未签到的预约会被结算成爽约，
    信用分越跑越低。所以时段换了、或放了大半天，就重新生成一份。"""
    state = demo_state()
    if not state:
        # 没有状态文件（比如从压缩包里第一次解出来），按数据库文件时间判断
        return (datetime.now().timestamp() - DB.stat().st_mtime) > 3600
    conn = sqlite3.connect(DB)
    try:
        conn.row_factory = sqlite3.Row
        slot = current_slot(conn)
        name = slot['name'] if slot else 'closed'
    finally:
        conn.close()                    # Windows 上不关闭连接就没法删除库文件
    if name != state.get('slot'):
        return True
    return (datetime.now().timestamp() - float(state.get('ts', 0))) > DEMO_MAX_AGE


# 记下这次演示数据是什么时候、在哪个时段生成的
def mark_demo_state():
    conn = sqlite3.connect(DB)
    try:
        conn.row_factory = sqlite3.Row
        slot = current_slot(conn)
        name = slot['name'] if slot else 'closed'
    finally:
        conn.close()
    DEMO_STATE.write_text(json.dumps({'slot': name, 'ts': datetime.now().timestamp()}),
                          encoding='utf-8')


# 启动前检查：没有库就建库灌演示数据，演示数据过期就重铺一份
def ensure_db(demo=True):
    stale = False
    fresh = True
    if DB.exists() and DB.stat().st_size > 0:
        conn = sqlite3.connect(DB)
        try:
            has_table = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
        finally:
            conn.close()                # 必须先释放句柄，否则 Windows 下 unlink 会报 WinError 32
        if has_table:
            fresh = False
            if not demo or not demo_is_stale():
                mark_demo_state()
                return
            print('演示数据需要按当前时段重建，正在生成（约 10 秒，请勿关闭窗口）…')
            stale = True
    if fresh:
        print('首次启动，正在初始化数据库与演示数据（约 10 秒，请勿关闭窗口）…')
    if stale:
        # 先删 WAL/SHM，再删主库；被其他进程占用时重试几次，仍失败就沿用旧库，不让服务起不来
        for path in (DB.with_name(DB.name + '-wal'), DB.with_name(DB.name + '-shm'), DB):
            if not path.exists():
                continue
            for attempt in range(5):
                try:
                    path.unlink()
                    break
                except PermissionError:
                    if attempt < 4:
                        time.sleep(0.3)
                        continue
                    print('数据库文件被其他程序占用，无法重建演示数据。')
                    print('请关闭另一个正在运行的服务窗口、SQLite 工具或同步软件后重试；本次先沿用现有数据。')
                    mark_demo_state()
                    return
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import seed
    seed.initialize(DB, demo=demo)
    mark_demo_state()


# 命令行入口：解析端口和监听地址，启动多线程的 HTTP 服务
def main():
    parser = argparse.ArgumentParser(description='校园自习室预约管理系统')
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--no-demo', action='store_true', help='不灌入演示数据')
    args = parser.parse_args()
    ensure_db(demo=not args.no_demo)
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f'服务已启动：http://{args.host}:{args.port}  （Ctrl+C 停止）')
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print('\n已停止。')


if __name__ == '__main__':
    main()
