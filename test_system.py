"""端到端回归测试：启动独立临时数据库与服务实例，逐项验证业务规则与触发器。
运行：python -B test_system.py    答辩时可现场执行，全部通过会输出通过项数量。
"""
import http.cookiejar
import json
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
PORT = 8771
BASE = 'http://127.0.0.1:%d' % PORT

PASS, FAIL = [], []


def check(name, fn, hint=''):
    """fn 返回真值即通过；返回假值或抛异常记为失败。"""
    try:
        ok = fn()
        if ok:
            PASS.append(name)
            print('  [通过] ' + name)
        else:
            FAIL.append((name, hint or '结果不符合预期'))
            print('  [失败] %s  ->  %s' % (name, hint or '结果不符合预期'))
    except Exception as exc:
        FAIL.append((name, '%s: %s' % (type(exc).__name__, exc)))
        print('  [失败] %s  ->  %s: %s' % (name, type(exc).__name__, exc))


# 模拟浏览器：带 Cookie 发请求，顺便把 JSON 解析好
class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, path, method='GET', body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(BASE + path, data=data, method=method)
        if data:
            req.add_header('Content-Type', 'application/json')
        try:
            with self.opener.open(req, timeout=10) as resp:
                raw = resp.read()
                if resp.headers.get('Content-Type', '').startswith('text/csv'):
                    return {'csv': raw.decode('utf-8-sig')}
                if resp.headers.get('Content-Type', '').startswith('application/sql'):
                    return {'sql': raw.decode('utf-8')}
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                return json.loads(raw)
            except Exception:
                return {'ok': False, 'message': 'HTTP %d' % exc.code}


# 等服务起来，超时就报错退出
def wait_server():
    for _ in range(40):
        try:
            urllib.request.urlopen(BASE + '/api/me', timeout=2)
            return True
        except Exception:
            time.sleep(0.25)
    return False


# 起一个独立临时库跑全部检查项，最后汇总通过和失败的数量
def main():
    tmp = tempfile.mkdtemp(prefix='sr_test_')
    db_path = os.path.join(tmp, 'test.sqlite3')
    env = dict(os.environ, STUDY_DB=db_path, STUDY_ADMIN_PASSWORD='Admin123!')
    print('启动测试服务（使用独立临时数据库）…')
    proc = subprocess.Popen(
        [sys.executable, '-B', os.path.join(ROOT, 'app.py'), '--port', str(PORT)],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not wait_server():
        proc.terminate()
        print('测试服务启动失败')
        return 1

    stu, adm = Client(), Client()
    today = date.today()
    conn = lambda: sqlite3.connect(db_path)          # noqa: E731

    def one(sql, args=()):
        c = conn()
        c.row_factory = sqlite3.Row
        try:
            row = c.execute(sql, args).fetchone()
            return row[0] if row else None
        finally:
            c.close()

    try:
        print('\n[一] 认证与权限')
        r = stu.call('/api/login', 'POST', {'username': 'student', 'password': 'Study123!'})
        check('学生登录成功', lambda: r['ok'], r.get('message'))
        check('错误密码被拒绝',
              lambda: stu.call('/api/login', 'POST', {'username': 'student', 'password': 'wrong'})['ok'] is False)
        check('未登录不能访问我的预约', lambda: Client().call('/api/reservations/mine')['ok'] is False)
        r = adm.call('/api/login', 'POST', {'username': 'admin', 'password': 'Admin123!'})
        check('管理员登录成功', lambda: r['ok'], r.get('message'))
        check('学生不能访问管理接口', lambda: stu.call('/api/admin/dashboard')['ok'] is False)

        print('\n[二] 预约主流程与唯一约束')
        # 用一个新注册的干净学生做预约，避免与演示种子数据的时间段冲突
        fresh = Client()
        uname = 'tester%04d' % random.randint(1, 9999)
        fresh.call('/api/register', 'POST',
                   {'username': uname, 'name': '测试同学', 'student_no': '202399990001',
                    'password': 'Test1234!'})
        lg = fresh.call('/api/login', 'POST', {'username': uname, 'password': 'Test1234!'})
        if not lg['ok']:
            print('  注册的测试账号登录失败：', lg.get('message'))
        stu = fresh
        cat = stu.call('/api/catalog')['data']
        room = cat['rooms'][0]
        day = (today + timedelta(days=1)).isoformat()
        slot = cat['slots'][1]['id']
        board = stu.call('/api/board?room_id=%d&slot_id=%d&day=%s' % (room['id'], slot, day))['data']
        seat = next(s for s in board['seats'] if s['state'] == 'free')
        r = stu.call('/api/reservations', 'POST', {'seat_id': seat['id'], 'slot_id': slot, 'day': day})
        check('学生成功预约空闲座位', lambda: r['ok'], r.get('message'))
        rid = r['data']['id'] if r['ok'] else 0
        check('预约写入审计日志（触发器 T2）',
              lambda: one("SELECT COUNT(*) FROM audit_logs WHERE action='create_reservation' AND entity_id=?", (rid,)) == 1)
        board2 = stu.call('/api/board?room_id=%d&slot_id=%d&day=%s' % (room['id'], slot, day))['data']
        check('预约后座位变为已占用',
              lambda: next(s for s in board2['seats'] if s['id'] == seat['id'])['state'] == 'occupied')

        other = Client()
        other.call('/api/login', 'POST', {'username': 'demo01', 'password': 'Study123!'})
        r2 = other.call('/api/reservations', 'POST', {'seat_id': seat['id'], 'slot_id': slot, 'day': day})
        check('他人抢同一座位被拒绝', lambda: r2['ok'] is False, r2.get('message'))

        free2 = next(s for s in board2['seats'] if s['state'] == 'free')
        r3 = stu.call('/api/reservations', 'POST', {'seat_id': free2['id'], 'slot_id': slot, 'day': day})
        check('同一学生同一时段不可重复预约', lambda: r3['ok'] is False, r3.get('message'))

        far = (today + timedelta(days=30)).isoformat()
        r4 = stu.call('/api/reservations', 'POST', {'seat_id': seat['id'], 'slot_id': slot, 'day': far})
        check('超出 7 天预约窗口被拒绝', lambda: r4['ok'] is False, r4.get('message'))

        print('\n[三] 取消与资源释放')
        stu.call('/api/reservations/%d/cancel' % rid, 'POST')
        board3 = stu.call('/api/board?room_id=%d&slot_id=%d&day=%s' % (room['id'], slot, day))['data']
        st3 = next(s for s in board3['seats'] if s['id'] == seat['id'])['state']
        check('取消后座位恢复空闲', lambda: st3 == 'free', '座位状态=' + st3)
        check('取消记录仍保留在历史中',
              lambda: one('SELECT status FROM reservations WHERE id=?', (rid,)) == 'cancelled')

        print('\n[四] 换座（预约记录的修改操作）')
        r5 = stu.call('/api/reservations', 'POST', {'seat_id': seat['id'], 'slot_id': slot, 'day': day})
        rid2 = r5['data']['id']
        free_a = next(s for s in stu.call('/api/board?room_id=%d&slot_id=%d&day=%s'
                                          % (room['id'], slot, day))['data']['seats']
                      if s['state'] == 'free' and s['id'] != seat['id'])
        mv = stu.call('/api/reservations/%d/move' % rid2, 'POST', {'seat_id': free_a['id']})
        check('待签到的预约可换到同自习室空闲座位',
              lambda: mv['ok'] and mv['data']['seat_id'] == free_a['id'], mv.get('message'))
        board_m = stu.call('/api/board?room_id=%d&slot_id=%d&day=%s' % (room['id'], slot, day))['data']
        check('换座后原座位立即释放',
              lambda: next(s for s in board_m['seats'] if s['id'] == seat['id'])['state'] == 'free')
        free_b = next(s for s in board_m['seats'] if s['state'] == 'free')
        other2 = Client()
        uname2 = 'tester%04d' % random.randint(1, 9999)
        other2.call('/api/register', 'POST',
                    {'username': uname2, 'name': '占座同学', 'student_no': '202399990002',
                     'password': 'Test1234!'})
        other2.call('/api/login', 'POST', {'username': uname2, 'password': 'Test1234!'})
        other2.call('/api/reservations', 'POST', {'seat_id': free_b['id'], 'slot_id': slot, 'day': day})
        mv2 = stu.call('/api/reservations/%d/move' % rid2, 'POST', {'seat_id': free_b['id']})
        check('换座目标已被占用时被拒绝', lambda: mv2['ok'] is False, mv2.get('message'))

        print('\n[五] 状态流转与触发器')
        adm.call('/api/admin/reservations/%d/checkin' % rid2, 'POST')
        st2 = one('SELECT status FROM reservations WHERE id=?', (rid2,))
        check('管理员强制签到后状态为使用中', lambda: st2 == 'checked', '当前状态=' + str(st2))
        check('签到自动生成签到记录（触发器 T3）',
              lambda: one('SELECT COUNT(*) FROM checkins WHERE reservation_id=?', (rid2,)) == 1)
        stu.call('/api/reservations/%d/checkout' % rid2, 'POST')
        check('签退后自动置为已完成（触发器 T5）',
              lambda: one('SELECT status FROM reservations WHERE id=?', (rid2,)) == 'done')

        past = (today - timedelta(days=1)).isoformat()
        uid = one("SELECT id FROM users WHERE username='student'")
        seat_id = one('SELECT id FROM seats LIMIT 1')
        before_credit = one('SELECT credit_score FROM users WHERE id=?', (uid,))
        before_vio = one('SELECT COUNT(*) FROM violations WHERE user_id=?', (uid,))
        c = conn()
        c.execute("""INSERT INTO reservations(user_id,seat_id,slot_id,day,status,created_at)
                     VALUES (?,?,1,?,'booked',?)""", (uid, seat_id, past, past + 'T07:00:00+08:00'))
        c.commit()
        c.close()
        adm.call('/api/admin/reservations?day=' + past)     # 任意读取请求触发过期结算
        st4 = one('SELECT status FROM reservations WHERE day=? AND user_id=? ORDER BY id DESC LIMIT 1', (past, uid))
        check('过期未签到自动置为爽约', lambda: st4 == 'missed', '当前状态=' + str(st4))
        check('爽约自动写违约记录（触发器 T4）',
              lambda: one('SELECT COUNT(*) FROM violations WHERE user_id=?', (uid,)) == before_vio + 1)
        check('爽约自动扣 2 分信用分（触发器 T4）',
              lambda: one('SELECT credit_score FROM users WHERE id=?', (uid,)) == before_credit - 2)

        print('\n[六] 信用分风控（触发器 T1）')
        uid2 = stu.call('/api/me')['data']['id']
        adm.call('/api/admin/users/%d' % uid2, 'POST', {'credit_score': 50})
        s4 = cat['slots'][3]['id']
        board4 = stu.call('/api/board?room_id=%d&slot_id=%d&day=%s' % (room['id'], s4, day))['data']
        fs = next(s for s in board4['seats'] if s['state'] == 'free')
        r6 = stu.call('/api/reservations', 'POST', {'seat_id': fs['id'], 'slot_id': s4, 'day': day})
        check('信用分低于 60 禁止预约', lambda: r6['ok'] is False, r6.get('message'))
        adm.call('/api/admin/users/%d' % uid2, 'POST', {'credit_score': 100})
        r7 = stu.call('/api/reservations', 'POST', {'seat_id': fs['id'], 'slot_id': s4, 'day': day})
        check('信用分恢复后可正常预约', lambda: r7['ok'], r7.get('message'))

        print('\n[七] 管理端 CRUD 与统计')
        r8 = adm.call('/api/admin/rooms', 'POST',
                      {'building_id': 1, 'name': '测试空间 X', 'floor': 5, 'description': '测试用'})
        check('新增自习室成功', lambda: r8['ok'], r8.get('message'))
        r9 = adm.call('/api/admin/rooms', 'POST',
                      {'building_id': 1, 'name': '测试空间 X', 'floor': 5, 'description': '重复'})
        check('同教学楼重名被拒绝', lambda: r9['ok'] is False, r9.get('message'))
        new_room = r8['data']['id'] if r8['ok'] else 1
        r10 = adm.call('/api/admin/seats/batch', 'POST', {'room_id': new_room, 'count': 12, 'prefix': 'X'})
        check('批量生成座位成功', lambda: r10['ok'] and r10['data']['created'] == 12, str(r10.get('data')))
        adm.call('/api/admin/rooms/%d' % new_room, 'DELETE')
        check('删除自习室同时清理座位',
              lambda: one('SELECT COUNT(*) FROM rooms WHERE id=?', (new_room,)) == 0)

        dash = adm.call('/api/admin/dashboard')
        check('运营看板返回完整统计结构',
              lambda: all(k in dash['data'] for k in ('overview', 'trend', 'rooms', 'slots', 'violations')))
        check('看板履约率与使用率在合理区间',
              lambda: 0 <= dash['data']['overview']['attend_rate'] <= 100
              and 0 <= dash['data']['overview']['today_usage'] <= 100)

        r11 = adm.call('/api/admin/announcements', 'POST',
                       {'title': '测试公告标题', 'body': '这是一条用于自动化测试的公告正文内容。'})
        check('发布公告成功', lambda: r11['ok'], r11.get('message'))
        check('公告发布写审计（触发器 T6）',
              lambda: one("SELECT COUNT(*) FROM audit_logs WHERE action='publish_announcement' AND entity_id=?",
                          (r11['data']['id'],)) == 1)

        fb_room = cat['rooms'][0]['id']
        r12 = stu.call('/api/feedback', 'POST',
                       {'room_id': fb_room, 'rating': 4, 'content': '座位整洁，希望能增加插座位置。'})
        check('学生提交反馈成功', lambda: r12['ok'], r12.get('message'))
        adm.call('/api/admin/feedback/%d/reply' % r12['data']['id'], 'POST', {'reply': '感谢反馈，已安排处理。'})
        check('管理员回复后状态更新',
              lambda: one('SELECT status FROM feedback WHERE id=?', (r12['data']['id'],)) == 'replied')

        out = adm.call('/api/admin/export.csv?days=30')
        check('CSV 导出含表头与数据',
              lambda: '日期' in out.get('csv', '') and len(out['csv'].splitlines()) > 1)

        demo2 = one("SELECT id FROM users WHERE username='demo02'")
        r13 = adm.call('/api/admin/users/%d' % demo2, 'POST', {'active': False})
        check('停用学生账号成功', lambda: r13['ok'], r13.get('message'))
        check('被停用账号无法登录',
              lambda: Client().call('/api/login', 'POST',
                                    {'username': 'demo02', 'password': 'Study123!'})['ok'] is False)

        print('\n[八] 本轮问题修复回归')
        tag = random.randint(1000, 9999)

        # 7.1 注册密码强度：8 位纯数字应被拒绝，字母+数字可注册
        weak = Client().call('/api/register', 'POST',
                             {'username': 'weak%d' % tag, 'name': '弱密码', 'password': '12345678'})
        check('8 位纯数字密码被拒绝', lambda: weak['ok'] is False and '字母' in weak.get('message', ''),
              weak.get('message'))
        bad_name = Client().call('/api/register', 'POST',
                                 {'username': 'nm%d' % tag, 'name': '123', 'password': 'Abcd1234'})
        check('纯数字姓名被拒绝',
              lambda: bad_name['ok'] is False and '姓名' in bad_name.get('message', ''),
              bad_name.get('message'))
        bad_name2 = Client().call('/api/register', 'POST',
                                  {'username': 'nm%db' % tag, 'name': '张三123', 'password': 'Abcd1234'})
        check('姓名含数字被拒绝',
              lambda: bad_name2['ok'] is False and '姓名' in bad_name2.get('message', ''),
              bad_name2.get('message'))
        good_name = Client().call('/api/register', 'POST',
                                  {'username': 'nm%dok' % tag, 'name': 'John Smith', 'password': 'Abcd1234'})
        check('中文或字母姓名可注册', lambda: good_name['ok'], good_name.get('message'))
        sno = '2099%06d' % tag
        ok_reg = Client().call('/api/register', 'POST',
                               {'username': 'sno%d' % tag, 'name': '学号重复', 'password': 'Abcd1234',
                                'student_no': sno})
        check('字母数字混合密码可注册', lambda: ok_reg['ok'], ok_reg.get('message'))
        dup = Client().call('/api/register', 'POST',
                            {'username': 'sno%d_b' % tag, 'name': '学号重复', 'password': 'Abcd1234',
                             'student_no': sno})
        check('同一学号不能重复注册', lambda: dup['ok'] is False, dup.get('message'))

        # 7.2 我的预约分页
        stu2 = Client()
        stu2.call('/api/login', 'POST', {'username': 'student', 'password': 'Study123!'})
        uid_s = one("SELECT id FROM users WHERE username='student'")
        p1 = stu2.call('/api/reservations/mine?page=1&size=10')['data']
        p2 = stu2.call('/api/reservations/mine?page=2&size=10')['data']
        total_hist = one("""SELECT COUNT(*) FROM reservations WHERE user_id=?
                            AND status NOT IN ('booked','checked')""", (uid_s,))
        check('我的预约历史每页返回 10 条',
              lambda: len(p1['history']) == 10 and p1['total'] == total_hist,
              '第 1 页 %d 条，total=%s' % (len(p1['history']), p1['total']))
        check('第 2 页与第 1 页内容不同',
              lambda: p2['page'] == 2 and p2['history'][0]['id'] != p1['history'][0]['id'])

        # 7.3 超时签到后爽约状态立即落库（不再等下一次查询）
        newbie = Client()
        newbie.call('/api/register', 'POST',
                    {'username': 'fix%d' % tag, 'name': '回归同学', 'password': 'Abcd1234'})
        newbie.call('/api/login', 'POST', {'username': 'fix%d' % tag, 'password': 'Abcd1234'})
        uid_n = newbie.call('/api/me')['data']['id']
        day_y = (today - timedelta(days=1)).isoformat()
        seat_y = one("""SELECT s.id FROM seats s WHERE s.active=1 AND NOT EXISTS
                        (SELECT 1 FROM reservations r WHERE r.seat_id=s.id AND r.day=? AND r.slot_id=1)
                        LIMIT 1""", (day_y,))
        c = conn()
        cur = c.execute("""INSERT INTO reservations(user_id,seat_id,slot_id,day,status,created_at)
                           VALUES (?,?,1,?,'booked',?)""",
                        (uid_n, seat_y, day_y, day_y + 'T07:00:00+08:00'))
        rid_y = cur.lastrowid
        c.commit()
        c.close()
        late = newbie.call('/api/reservations/%d/checkin' % rid_y, 'POST')
        st_y = one('SELECT status FROM reservations WHERE id=?', (rid_y,))
        check('超时签到被拒后库里立即是爽约状态',
              lambda: late['ok'] is False and st_y == 'missed', '状态=%s' % st_y)

        # 7.4 取消预约不扣信用分
        credit_before = one('SELECT credit_score FROM users WHERE id=?', (uid_n,))
        vio_before = one('SELECT COUNT(*) FROM violations WHERE user_id=?', (uid_n,))
        board5 = newbie.call('/api/board?room_id=%d&slot_id=%d&day=%s' % (room['id'], slot, day))['data']
        free5 = next(s for s in board5['seats'] if s['state'] == 'free')
        r_c = newbie.call('/api/reservations', 'POST', {'seat_id': free5['id'], 'slot_id': slot, 'day': day})
        newbie.call('/api/reservations/%d/cancel' % r_c['data']['id'], 'POST')
        check('取消预约不新增违约、不扣分',
              lambda: one('SELECT credit_score FROM users WHERE id=?', (uid_n,)) == credit_before
              and one('SELECT COUNT(*) FROM violations WHERE user_id=?', (uid_n,)) == vio_before)

        # 7.5 预约管理按学号搜索
        by_sno = adm.call('/api/admin/reservations?keyword=' + '2023141531001')['data']['items']
        check('预约管理可按学号搜到记录',
              lambda: len(by_sno) > 0 and all(r['student_no'] == '2023141531001' for r in by_sno),
              '命中 %d 条' % len(by_sno))

        # 7.6 有历史预约的自习室 / 座位拒绝删除
        del_room = adm.call('/api/admin/rooms/1', 'DELETE')
        check('有历史预约的自习室被拒绝删除',
              lambda: del_room['ok'] is False and one('SELECT COUNT(*) FROM rooms WHERE id=1') == 1,
              del_room.get('message'))
        sid_hist = one('SELECT seat_id FROM reservations LIMIT 1')
        del_seat = adm.call('/api/admin/seats/%d' % sid_hist, 'DELETE')
        check('有历史预约的座位被拒绝删除',
              lambda: del_seat['ok'] is False and one('SELECT COUNT(*) FROM seats WHERE id=?',
                                                      (sid_hist,)) == 1,
              del_seat.get('message'))

        # 7.7 当前上座率只算当前时段、且不含已离场
        ov = adm.call('/api/admin/dashboard')['data']['overview']
        clock = datetime.now(timezone(timedelta(hours=8))).strftime('%H:%M')
        slot_now = one("""SELECT id FROM slots WHERE active=1 AND start_time <= ? AND end_time > ?
                          ORDER BY start_time LIMIT 1""", (clock, clock))
        expect_now = one("""SELECT COUNT(*) FROM reservations WHERE day=? AND slot_id=?
                            AND status IN ('booked','checked')""",
                         (cat['today'], slot_now)) if slot_now else 0
        check('上座率口径与当前时段在座人数一致',
              lambda: ov['occupied_now'] == expect_now
              and ov['today_usage'] == (round(expect_now / ov['seat_total'] * 100, 1) if slot_now else 0.0),
              '看板 %s 人 / 实际 %s 人' % (ov['occupied_now'], expect_now))

        # 7.8 CSV 不含未来日期
        csv_text = adm.call('/api/admin/export.csv?days=30')['csv']
        days_in_csv = [ln.split(',')[0] for ln in csv_text.splitlines()[1:] if ln.strip()]
        check('近 30 天 CSV 不含未来预约',
              lambda: bool(days_in_csv) and all(d <= cat['today'] for d in days_in_csv),
              '最大日期=%s' % (max(days_in_csv) if days_in_csv else '-'))

        # 7.9 备份可在空库重放
        backup = adm.call('/api/admin/backup.sql')['sql']
        restore_db = os.path.join(tmp, 'restore.sqlite3')
        c2 = sqlite3.connect(restore_db)
        c2.executescript(open(os.path.join(ROOT, 'schema.sql'), encoding='utf-8').read())
        c2.executescript(backup)
        u_new = c2.execute('SELECT COUNT(*) FROM users').fetchone()[0]
        r_new = c2.execute('SELECT COUNT(*) FROM reservations').fetchone()[0]
        c2.close()
        check('SQL 备份可在空库完整重放',
              lambda: u_new == one('SELECT COUNT(*) FROM users')
              and r_new == one('SELECT COUNT(*) FROM reservations'),
              '用户 %d/%s，预约 %d/%s' % (u_new, one('SELECT COUNT(*) FROM users'),
                                       r_new, one('SELECT COUNT(*) FROM reservations')))

        # 7.10 管理员可以强制取消使用中的预约
        b6 = newbie.call('/api/board?room_id=%d&slot_id=%d&day=%s' % (room['id'], slot, day))['data']
        free6 = next(s for s in b6['seats'] if s['state'] == 'free')
        r_h = newbie.call('/api/reservations', 'POST', {'seat_id': free6['id'], 'slot_id': slot, 'day': day})
        adm.call('/api/admin/reservations/%d/checkin' % r_h['data']['id'], 'POST')
        r_x = adm.call('/api/admin/reservations/%d/cancel' % r_h['data']['id'], 'POST')
        check('使用中的预约可被管理员强制取消',
              lambda: r_x['ok'] and one('SELECT status FROM reservations WHERE id=?',
                                        (r_h['data']['id'],)) == 'cancelled'
              and one('SELECT COUNT(*) FROM checkins WHERE reservation_id=? AND checkout_at IS NOT NULL',
                      (r_h['data']['id'],)) == 1,
              r_x.get('message'))

        # 7.11 停用的自习室不再开放选座与预约
        adm.call('/api/admin/rooms', 'POST',
                 {'id': room['id'], 'building_id': room['building_id'], 'name': room['name'],
                  'floor': room['floor'], 'description': room.get('description', ''), 'active': False})
        closed = newbie.call('/api/board?room_id=%d&slot_id=%d&day=%s' % (room['id'], slot, day))
        check('停用自习室不开放选座', lambda: closed['ok'] is False, closed.get('message'))
        adm.call('/api/admin/rooms', 'POST',
                 {'id': room['id'], 'building_id': room['building_id'], 'name': room['name'],
                  'floor': room['floor'], 'description': room.get('description', ''), 'active': True})

        # 7.12 教学楼 CRUD：空楼可删，有房间拒绝
        nb1 = adm.call('/api/admin/buildings', 'POST',
                       {'name': '临时楼 %d' % tag, 'campus': '江安校区'})['data']['id']
        rm1 = adm.call('/api/admin/buildings/%d' % nb1, 'DELETE')
        check('空教学楼可以删除', lambda: rm1['ok'], rm1.get('message'))
        nb2 = adm.call('/api/admin/buildings', 'POST',
                       {'name': '占用楼 %d' % tag, 'campus': '江安校区'})['data']['id']
        rm2 = adm.call('/api/admin/rooms', 'POST',
                       {'building_id': nb2, 'name': '临时室 %d' % tag, 'floor': 1})['data']['id']
        rm3 = adm.call('/api/admin/buildings/%d' % nb2, 'DELETE')
        check('还有自习室的教学楼拒绝删除',
              lambda: rm3['ok'] is False and one('SELECT COUNT(*) FROM buildings WHERE id=?',
                                                 (nb2,)) == 1, rm3.get('message'))
        adm.call('/api/admin/rooms/%d' % rm2, 'DELETE')
        adm.call('/api/admin/buildings/%d' % nb2, 'DELETE')

        # 7.12b 编辑停用对象不能把它悄悄改回启用
        tb = adm.call('/api/admin/buildings', 'POST',
                      {'name': '停用楼 %d' % tag, 'campus': '望江校区'})['data']['id']
        adm.call('/api/admin/buildings', 'POST',
                 {'id': tb, 'name': '停用楼 %d' % tag, 'campus': '望江校区', 'active': False})
        adm.call('/api/admin/buildings', 'POST',
                 {'id': tb, 'name': '改名楼 %d' % tag, 'campus': '望江校区'})
        check('编辑停用教学楼不会自动重新启用',
              lambda: one('SELECT active FROM buildings WHERE id=?', (tb,)) == 0, '')
        adm.call('/api/admin/buildings', 'POST',
                 {'id': tb, 'name': '改名楼 %d' % tag, 'campus': '望江校区', 'active': True})
        tr = adm.call('/api/admin/rooms', 'POST',
                      {'building_id': tb, 'name': '停用室 %d' % tag, 'floor': 2})['data']['id']
        adm.call('/api/admin/rooms', 'POST',
                 {'id': tr, 'building_id': tb, 'name': '停用室 %d' % tag, 'floor': 2, 'active': False})
        adm.call('/api/admin/rooms', 'POST',
                 {'id': tr, 'building_id': tb, 'name': '停用室 %d' % tag, 'floor': 3})
        check('编辑停用自习室不会自动重新开放',
              lambda: one('SELECT active FROM rooms WHERE id=?', (tr,)) == 0, '')
        adm.call('/api/admin/rooms', 'POST',
                 {'id': tr, 'building_id': tb, 'name': '停用室 %d' % tag, 'floor': 3, 'active': True})
        adm.call('/api/admin/rooms/%d' % tr, 'DELETE')
        adm.call('/api/admin/buildings/%d' % tb, 'DELETE')

        na = adm.call('/api/admin/announcements', 'POST',
                      {'title': '撤下公告 %d' % tag, 'body': '这是一条用于测试撤下后编辑的公告正文。'})['data']['id']
        adm.call('/api/admin/announcements/%d' % na, 'DELETE')
        adm.call('/api/admin/announcements', 'POST',
                 {'id': na, 'title': '撤下公告 %d（改）' % tag,
                  'body': '这是一条用于测试撤下后编辑的公告正文。'})
        check('编辑已撤下公告不会自动重新展示',
              lambda: one('SELECT active FROM announcements WHERE id=?', (na,)) == 0, '')
        adm.call('/api/admin/announcements', 'POST',
                 {'id': na, 'title': '撤下公告 %d（改）' % tag,
                  'body': '这是一条用于测试撤下后编辑的公告正文。', 'active': True})
        check('显式重新发布公告可以恢复展示',
              lambda: one('SELECT active FROM announcements WHERE id=?', (na,)) == 1, '')
        adm.call('/api/admin/announcements/%d' % na, 'DELETE')

        # 7.13 管理端预约列表分页与参数校验
        pg1 = adm.call('/api/admin/reservations?page=1&size=20')['data']
        pg2 = adm.call('/api/admin/reservations?page=2&size=20')['data']
        check('管理端预约列表分页返回总数',
              lambda: pg1['total'] > 20 and len(pg1['items']) == 20, str(pg1['total']))
        check('管理端预约第 2 页与第 1 页不重复',
              lambda: pg2['items'] and pg1['items'][0]['id'] != pg2['items'][0]['id'],
              str(len(pg2['items'])))
        bad_day = stu2.call('/api/board?room_id=%d&slot_id=%d&day=2026-13-45' % (room['id'], slot))
        check('非法日期被拒绝', lambda: bad_day['ok'] is False, bad_day.get('message'))
        v1 = adm.call('/api/admin/violations?page=1&size=20')['data']
        v2 = adm.call('/api/admin/violations?page=2&size=20')['data']
        check('违约记录分页返回总数', lambda: v1['total'] > 20 and len(v1['items']) == 20, str(v1['total']))
        check('违约记录第 2 页与第 1 页不重复',
              lambda: v2['items'] and v1['items'][0]['id'] != v2['items'][0]['id'], '')

        # 7.14 标记完成与库层约束（另拿一条待签到的预约，避免复用上面被取消的那条）
        keep = adm.call('/api/admin/reservations?status=booked&page=1&size=20')['data']['items']
        keep_id = keep[0]['id'] if keep else r_h['data']['id']
        adm.call('/api/admin/reservations/%d/checkin' % keep_id, 'POST')
        adm.call('/api/admin/reservations/%d/complete' % keep_id, 'POST')
        check('管理员标记完成后签到记录有离场时间',
              lambda: one('SELECT COUNT(*) FROM checkins WHERE reservation_id=? '
                          'AND checkout_at IS NOT NULL', (keep_id,)) == 1, '')
        check('触发器数量为 7（含 UPDATE 版信用守卫）',
              lambda: one("SELECT COUNT(*) FROM sqlite_master WHERE type='trigger'") == 7, '')
        def bad_insert():
            c = conn()
            try:
                c.execute("PRAGMA foreign_keys=ON")
                c.execute("INSERT INTO reservations(user_id,seat_id,slot_id,day,status,created_at) "
                          "VALUES (2,1,1,'2026-13-45','booked','2026-12-01T00:00:00')")
                c.rollback()
                return False
            except sqlite3.IntegrityError:
                c.rollback()
                return True
            finally:
                c.close()

        check('非法日期直接入库被 CHECK 拒绝', bad_insert)

        # 7.15 取消后改回「待签到」被 UPDATE 版信用守卫拦下
        uid_low = one("SELECT id FROM users WHERE role='student' ORDER BY id LIMIT 1")
        cancelled_id = one("SELECT id FROM reservations WHERE user_id=? AND status='cancelled' "
                           "ORDER BY id DESC LIMIT 1", (uid_low,))
        if cancelled_id is None:
            adm.call('/api/admin/reservations/%d/cancel' % r_h['data']['id'], 'POST')
            cancelled_id = r_h['data']['id']
            uid_low = one('SELECT user_id FROM reservations WHERE id=?', (cancelled_id,))

        def guard_update():
            c = conn()
            try:
                c.execute('PRAGMA foreign_keys=ON')
                c.execute('UPDATE users SET credit_score=50 WHERE id=?', (uid_low,))
                try:
                    c.execute("UPDATE reservations SET status='booked' WHERE id=?", (cancelled_id,))
                    c.rollback()
                    return False
                except sqlite3.IntegrityError:
                    c.rollback()
                    return True
                finally:
                    c.execute('UPDATE users SET credit_score=90 WHERE id=?', (uid_low,))
            finally:
                c.close()

        check('信用分不足时改回待签到被拒绝', guard_update)

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

    print('\n通过 %d 项，失败 %d 项' % (len(PASS), len(FAIL)))
    if FAIL:
        for name, msg in FAIL:
            print('  - %s: %s' % (name, msg))
        return 1
    print('全部测试通过。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
