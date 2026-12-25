"""把管理端导出的 .sql 备份还原到一个新库。

用法：
    python3 restore.py --backup study_room_2026-12-01.sql --db data/restored.sqlite3

先用 schema.sql 建空库（结构、视图、触发器、索引），再执行备份里的 INSERT，
最后跑一遍完整性检查并打印各表行数。备份文件里已经带 DROP/重建触发器语句，所以导入过程不会重复写审计。
"""
import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


# 还原入口：先用 schema.sql 建空库，再执行备份里的 INSERT，最后做完整性检查
def main():
    ap = argparse.ArgumentParser(description='还原 SQL 备份')
    ap.add_argument('--backup', required=True, help='管理端导出的 .sql 文件')
    ap.add_argument('--db', required=True, help='还原目标库路径')
    ap.add_argument('--force', action='store_true', help='目标库已存在时覆盖')
    args = ap.parse_args()

    backup = Path(args.backup)
    target = Path(args.db)
    if not backup.exists():
        sys.exit(f'找不到备份文件：{backup}')
    if target.exists() and target.stat().st_size > 0:
        if not args.force:
            sys.exit(f'{target} 已存在。确认要覆盖请加 --force')
        target.unlink()

    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target)
    conn.row_factory = sqlite3.Row
    conn.executescript((ROOT / 'schema.sql').read_text(encoding='utf-8'))
    script = backup.read_text(encoding='utf-8')
    try:
        conn.executescript(script)
        conn.commit()
    except sqlite3.Error as exc:
        conn.close()
        sys.exit(f'导入失败：{exc}')

    print(f'完整性检查：{conn.execute("PRAGMA integrity_check").fetchone()[0]}')
    orphans = list(conn.execute('PRAGMA foreign_key_check'))
    print(f'外键检查：{"无异常" if not orphans else orphans[:5]}')
    for name in ('users', 'buildings', 'rooms', 'seats', 'slots', 'reservations',
                 'checkins', 'violations', 'feedback', 'announcements', 'audit_logs'):
        n = conn.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0]
        print(f'  {name:14s}{n:>8d}')
    print(f'已还原到 {target}，用 python3 app.py 指向该库即可（STUDY_DB={target}）。')
    conn.close()


if __name__ == '__main__':
    main()
