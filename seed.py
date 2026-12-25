"""演示数据生成器：4 栋楼 / 8 间自习室 / 218 个座位 / 6 个时段 / 84 名学生 / 三个月预约流水。
历史预约状态通过 UPDATE 驱动，因此签到记录、违约记录、信用分扣减
全部由 schema.sql 中的触发器自动写出，保证演示数据与业务规则自洽。
"""
import hashlib
import os
import random
import secrets
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = Path(os.environ.get('STUDY_DB', ROOT / 'data' / 'study.sqlite3'))
TZ = timezone(timedelta(hours=8))

SLOTS = [('清晨', '07:00', '09:00'), ('上午', '09:00', '12:00'), ('午间', '12:00', '14:00'),
         ('下午', '14:00', '17:00'), ('傍晚', '17:00', '19:00'), ('晚间', '19:00', '22:00')]

BUILDINGS = [
    ('知行楼', '江安校区', 1),
    ('明远楼', '江安校区', 1),
    ('文汇楼', '望江校区', 1),
    ('格致楼', '望江校区', 1),
]

ROOMS = [
    # (楼栋序号, 名称, 楼层, 座位数, 描述)
    (1, '静读空间 A', 2, 28, '安静阅读 · 自然采光 · 适合长时段自习'),
    (1, '静读空间 B', 3, 24, '独立桌位 · 电源充足'),
    (2, '研习空间 C', 2, 30, '考研专区 · 桌面宽敞'),
    (2, '研习空间 D', 4, 26, '小组讨论 · 隔音良好'),
    (3, '专注空间 E', 1, 22, '深度专注 · 靠窗座位'),
    (3, '专注空间 F', 3, 24, '静音区 · 禁止交谈'),
    (4, '共享空间 G', 2, 32, '通宵开放 · 带台灯与插座'),
    (4, '共享空间 H', 5, 32, '宽敞开放 · 可带书籍入内'),
]

SURNAMES = '赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜'
GIVEN = ['子墨', '雨桐', '嘉禾', '文轩', '思远', '晨曦', '若虚', '亦航', '嘉懿', '明哲',
         '清和', '书瑶', '亦辰', '知微', '牧川', '静姝', '予安', '南星', '望舒', '时宜',
         '以宁', '云舒', '锦书', '怀瑾', '长夏', '木言', '沁园', '若初', '岚溪', '星野']


# 和 app.py 保持同一套口令哈希算法，不然演示账号登不进去
def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 310_000).hex()
    return f'{salt}:{digest}'


# 时间转成入库格式
def stamp(value):
    return value.isoformat(timespec='seconds')


# 东八区当前时间
def now():
    return datetime.now(TZ)


# 日期加时刻拼成时间点
def moment(day, clock):
    return datetime.fromisoformat(f'{day}T{clock}').replace(tzinfo=TZ)


def build(conn, demo=True):
    """建立基础数据；demo=True 时再灌入三个月流水。"""
    cur = conn.cursor()
    cur.execute('PRAGMA foreign_keys = ON')

    base = now()
    for name, start, end in SLOTS:
        cur.execute('INSERT OR IGNORE INTO slots(name,start_time,end_time) VALUES (?,?,?)',
                    (name, start, end))

    if cur.execute('SELECT COUNT(*) FROM users').fetchone()[0]:
        return False

    admin_pwd = os.environ.get('STUDY_ADMIN_PASSWORD') or ('Admin123!' if demo else '')
    generated = False
    if not admin_pwd:
        # 空库模式没给密码：随机生成一个并打印出来，免得直接退出、建不出库
        admin_pwd, generated = secrets.token_urlsafe(12), True
    if not 8 <= len(admin_pwd) <= 128:
        raise SystemExit('管理员密码需 8–128 位，请用 STUDY_ADMIN_PASSWORD 指定。')
    cur.execute("""INSERT INTO users(username,name,password_hash,role,student_no,created_at)
                   VALUES ('admin','系统管理员',?, 'admin', NULL, ?)""",
                (hash_password(admin_pwd), stamp(base)))

    if generated:
        print(f'已创建空库与管理员账号 admin，初始密码：{admin_pwd}（请记录，重启后不再显示）')

    if not demo:
        return True

    # 教学楼
    for name, campus, active in BUILDINGS:
        cur.execute('INSERT INTO buildings(name,campus,active,created_at) VALUES (?,?,?,?)',
                    (name, campus, active, stamp(base)))

    # 自习室 + 座位
    seat_map = {}
    for bid, rname, floor, count, desc in ROOMS:
        cur.execute('INSERT INTO rooms(building_id,name,floor,description,created_at) VALUES (?,?,?,?,?)',
                    (bid, rname, floor, desc, stamp(base)))
        rid = cur.lastrowid
        codes = []
        for n in range(1, count + 1):
            code = f'{chr(64 + bid)}{n:02d}'
            zone = '靠窗' if n <= count // 3 else ('中间' if n <= count * 2 // 3 else '内侧')
            power = 1 if n % 3 else 0
            cur.execute('INSERT INTO seats(room_id,code,zone,power,active) VALUES (?,?,?,?,1)',
                        (rid, code, zone, power))
            codes.append(cur.lastrowid)
        seat_map[rid] = codes

    # 学生账号
    students = [('student', '林知夏', '2023141531001'),
                ('demo01', '周子墨', '2023141531002'),
                ('demo02', '陈雨桐', '2023141531003'),
                ('demo03', '李承泽', '2023141531004'),
                ('demo04', '王思远', '2023141531005')]
    for i in range(1, 80):
        s = SURNAMES[i % len(SURNAMES)]
        students.append((f'demo{i + 5:02d}', s + GIVEN[i % len(GIVEN)], f'2023141531{i + 5:03d}'))

    student_ids = []
    for username, name, sno in students:
        cur.execute("""INSERT INTO users(username,name,password_hash,role,student_no,created_at)
                       VALUES (?,?,?, 'student', ?, ?)""",
                    (username, name, hash_password('Study123!'), sno, stamp(base)))
        student_ids.append(cur.lastrowid)

    # 公告
    notices = [
        ('关于自习室延时开放的通知', '自本周起，知行楼静读空间 A、B 与格致楼共享空间 G 的开放时间延长至 22:30，请同学们合理安排离场时间。'),
        ('考试周预约规则说明', '考试周期间（本学期第 17–18 周）每日预约窗口仍为 7 天，单时段单座位限约一次；连续三次爽约将暂停预约权限 7 天。'),
        ('自习室静音公约', '请勿在自习室内接打电话、外放音视频；离开超过 30 分钟请及时签退，方便他人使用座位。'),
        ('共享空间设备升级完成', '格致楼共享空间 H 新增 32 个带独立插座的工位，台灯与网络设备已完成检修。'),
    ]
    for title, body in notices:
        cur.execute('INSERT INTO announcements(title,body,author_id,created_at) VALUES (?,?,1,?)',
                    (title, body, stamp(base - timedelta(days=random.randint(0, 20)))))

    if not demo:
        return True

    # ---------------- 三个月预约流水 ----------------
    random.seed(20261128)
    today = base.date()
    slot_rows = cur.execute('SELECT id,name,start_time,end_time FROM slots ORDER BY id').fetchall()
    rooms = list(seat_map.items())

    def pick_seat(room_id, used_seats):
        pool = seat_map[room_id]
        for _ in range(40):
            s = random.choice(pool)
            if s not in used_seats:
                used_seats.add(s)
                return s
        return None

    missed_count = {uid: 0 for uid in student_ids}
    missed_limit = {uid: random.randint(5, 14) for uid in student_ids}
    demo_uid = student_ids[0]              # 林知夏：演示账号只保留少量预约，避免“一人 20 多条进行中”的假数据观感

    for delta in range(-59, 8):
        day = today + timedelta(days=delta)
        weekday = day.weekday()
        # 周末人流略低；当天（含已开始时段）按工作日的上座强度铺，便于看板演示
        if delta == 0:
            density = 0.86
        else:
            density = (0.55 if weekday >= 5 else 0.78)
        for slot in slot_rows:
            used_seats = set()
            used_users = set()
            target = int(random.uniform(55, 85) * density) + 6
            for _ in range(target):
                if random.random() > density:
                    continue
                pool = [s for s in student_ids if s not in used_users]
                if demo_uid in pool and len(pool) > 1 and random.random() > 0.12:
                    pool.remove(demo_uid)
                if not pool:
                    break
                uid = random.choice(pool)
                used_users.add(uid)
                rid = random.choice(rooms)[0]
                seat = pick_seat(rid, used_seats)
                if seat is None:
                    continue
                created = moment(day - timedelta(days=1), f'{random.randint(8, 22):02d}:{random.randint(0,59):02d}')
                if created > base:
                    created = base - timedelta(minutes=random.randint(30, 600))
                try:
                    cur.execute("""INSERT INTO reservations(user_id,seat_id,slot_id,day,status,created_at)
                                   VALUES (?,?,?,?, 'booked', ?)""",
                                (uid, seat, slot[0], day.isoformat(), stamp(created)))
                except sqlite3.IntegrityError:
                    continue
                res_id = cur.lastrowid

                start = moment(day, slot[2])
                if delta < 0:
                    roll = random.random()
                    if roll < 0.87:
                        cur.execute('UPDATE reservations SET status=\'checked\', checked_at=? WHERE id=?',
                                    (stamp(start + timedelta(minutes=random.randint(-8, 12))), res_id))
                        cur.execute('UPDATE checkins SET checkout_at=? WHERE reservation_id=?',
                                    (stamp(start + timedelta(minutes=random.randint(60, 175))), res_id))
                    elif roll < 0.95 and missed_count[uid] < missed_limit[uid]:
                        missed_count[uid] += 1
                        cur.execute("UPDATE reservations SET status='missed', ended_at=? WHERE id=?",
                                    (stamp(start + timedelta(minutes=20)), res_id))
                    else:
                        cur.execute("UPDATE reservations SET status='cancelled', cancel_reason='临时有事，提前取消' WHERE id=?",
                                    (res_id,))
                elif delta == 0:
                    if start + timedelta(minutes=15) < base:
                        roll = random.random()
                        if roll < 0.82:
                            cur.execute('UPDATE reservations SET status=\'checked\', checked_at=? WHERE id=?',
                                        (stamp(start + timedelta(minutes=random.randint(-8, 10))), res_id))
                            # 只有时段已经结束才视为离场，正在进行的时段保持"在馆"
                            if moment(day, slot[3]) < base:
                                cur.execute('UPDATE checkins SET checkout_at=? WHERE reservation_id=?',
                                            (stamp(start + timedelta(minutes=random.randint(80, 170))), res_id))
                        else:
                            cur.execute("UPDATE reservations SET status='missed', ended_at=? WHERE id=?",
                                        (stamp(start + timedelta(minutes=20)), res_id))
                    elif start - timedelta(minutes=10) <= base <= start + timedelta(minutes=15):
                        cur.execute('UPDATE reservations SET status=\'checked\', checked_at=? WHERE id=?',
                                    (stamp(base - timedelta(minutes=3)), res_id))

    # 反馈
    comments = [
        (5, '静读空间 A 采光很好，插座也够用，学习效率高。'),
        (5, '共享空间 G 通宵开放对赶论文非常友好。'),
        (4, '研习空间 C 桌面宽敞，但晚间空调有点冷。'),
        (3, '专注空间 F 隔音不错，只是高峰时段座位太紧张。'),
        (4, '希望开放时间能再早一点，早上七点前到的同学比较多。'),
        (2, '昨天座位上有前一晚留下的垃圾，保洁频次建议增加。'),
        (5, '签到流程很顺畅，扫码确认很快。'),
        (4, '建议在选座页面标注哪些座位靠近插座。'),
    ]
    for i, (rating, content) in enumerate(comments):
        room_id = random.choice(rooms)[0]
        cur.execute("""INSERT INTO feedback(user_id,room_id,rating,content,status,created_at)
                       VALUES (?,?,?,?, 'pending', ?)""",
                    (random.choice(student_ids), room_id, rating, content,
                     stamp(base - timedelta(days=random.randint(1, 25), hours=random.randint(0, 12)))))
    # 两条已回复
    replied = cur.execute('SELECT id FROM feedback ORDER BY id LIMIT 2').fetchall()
    for i, row in enumerate(replied):
        cur.execute("""UPDATE feedback SET reply=?, status='replied', replied_at=?
                       WHERE id=?""",
                    ('感谢反馈，已安排后勤在本周内处理，请留意后续通知。',
                     stamp(base - timedelta(days=1)), row[0]))

    return True


# 建库并灌演示数据：按 schema.sql 建表，再铺楼栋、房间、座位和三个月的预约流水
def initialize(path=DB, demo=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    conn.executescript((ROOT / 'schema.sql').read_text(encoding='utf-8'))
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        build(conn, demo=demo)
        conn.commit()
    conn.close()


if __name__ == '__main__':
    import sys
    demo = '--no-demo' not in sys.argv
    initialize(demo=demo)
    print(f'初始化完成：{DB}')
