#!/usr/bin/env python3
"""Manage invite codes for the Atoms workbench.

Examples:
    python scripts/invite.py mint --label owner
    python scripts/invite.py mint --label 张三 --daily 10
    python scripts/invite.py list
    python scripts/invite.py revoke --label 张三
    python scripts/invite.py rotate --label 张三
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db import cursor, ensure_invite_schema, transaction  # noqa: E402
from app.invite import format_code, generate_code, hash_code  # noqa: E402


def _find_codes(cur, code_id=None, label=None):
    if code_id is not None:
        cur.execute("SELECT * FROM invite_codes WHERE id=%s", (code_id,))
    else:
        cur.execute("SELECT * FROM invite_codes WHERE label=%s ORDER BY id", (label,))
    return cur.fetchall()


def _pick_one(rows, code_id=None, label=None):
    if code_id is not None:
        if not rows:
            raise SystemExit(f"没有找到 id={code_id} 的邀请码")
        return rows[0]
    if not rows:
        raise SystemExit(f"没有找到标签为 {label!r} 的邀请码")
    if len(rows) > 1:
        ids = ", ".join(str(r["id"]) for r in rows)
        raise SystemExit(f"标签 {label!r} 对应多个邀请码（{ids}），请改用 --id")
    return rows[0]


def cmd_mint(args):
    if args.daily < 0:
        raise SystemExit("--daily 不能为负数（0 表示不限）")
    code = generate_code()
    with transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            """INSERT INTO invite_codes (code_hash, label, daily_limit, note)
               VALUES (%s,%s,%s,%s)""",
            (hash_code(code), args.label, args.daily, args.note),
        )
        code_id = cur.lastrowid
    daily = "unlimited" if args.daily == 0 else str(args.daily)
    print(f"id={code_id}  label={args.label}  daily={daily}")
    print(f"code: {format_code(code)}")
    print("只显示这一次，请立即保存；数据库只保存哈希。")


def cmd_list(args):
    with cursor() as cur:
        cur.execute(
            """SELECT c.id, c.label, c.daily_limit, c.revoked_at,
                      c.last_used_at, c.created_at,
                      (SELECT COUNT(*) FROM generation_jobs j
                       WHERE j.invite_code_id=c.id
                         AND j.created_at >= CURDATE()) AS today_jobs
               FROM invite_codes c ORDER BY c.id"""
        )
        rows = cur.fetchall()
    if not rows:
        print("还没有邀请码。")
        return
    print(f"{'id':>4}  {'label':<16} {'daily':>9} {'today':>5}  "
          f"{'revoked':<19} {'last_used':<19}")
    for r in rows:
        daily = "unlimited" if r["daily_limit"] == 0 else str(r["daily_limit"])
        revoked = r["revoked_at"].strftime("%Y-%m-%d %H:%M:%S") if r["revoked_at"] else "-"
        last = r["last_used_at"].strftime("%Y-%m-%d %H:%M:%S") if r["last_used_at"] else "-"
        print(f"{r['id']:>4}  {r['label']:<16} {daily:>9} {r['today_jobs']:>5}  "
              f"{revoked:<19} {last:<19}")


def cmd_revoke(args):
    with transaction() as conn:
        cur = conn.cursor()
        row = _pick_one(_find_codes(cur, args.id, args.label), args.id, args.label)
        if row["revoked_at"]:
            print(f"id={row['id']} 已经处于吊销状态")
            return
        cur.execute("UPDATE invite_codes SET revoked_at=NOW() WHERE id=%s", (row["id"],))
    print(f"已吊销 id={row['id']}  label={row['label']}")


def cmd_rotate(args):
    with transaction() as conn:
        cur = conn.cursor()
        row = _pick_one(_find_codes(cur, args.id, args.label), args.id, args.label)
        cur.execute("UPDATE invite_codes SET revoked_at=NOW() WHERE id=%s", (row["id"],))
        code = generate_code()
        cur.execute(
            """INSERT INTO invite_codes (code_hash, label, daily_limit, note)
               VALUES (%s,%s,%s,%s)""",
            (hash_code(code), row["label"], row["daily_limit"], row["note"]),
        )
        new_id = cur.lastrowid
    daily = "unlimited" if row["daily_limit"] == 0 else str(row["daily_limit"])
    print(f"旧码 id={row['id']} 已吊销；新码 id={new_id}  "
          f"label={row['label']}  daily={daily}")
    print(f"code: {format_code(code)}")
    print("只显示这一次，请立即保存。")


def main():
    parser = argparse.ArgumentParser(description="Atoms 邀请码管理")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("mint", help="生成一张新邀请码")
    p.add_argument("--label", required=True, help="归属人，例如 owner / 张三")
    p.add_argument("--daily", type=int, default=0, help="每日任务上限，0=不限")
    p.add_argument("--note", default=None, help="备注")
    p.set_defaults(func=cmd_mint)

    p = sub.add_parser("list", help="列出邀请码和今日用量")
    p.set_defaults(func=cmd_list)

    for name, func, help_text in (
        ("revoke", cmd_revoke, "吊销邀请码"),
        ("rotate", cmd_rotate, "吊销并重新生成一张"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--id", type=int, default=None)
        p.add_argument("--label", default=None)
        p.set_defaults(func=func)

    args = parser.parse_args()
    if args.cmd in ("revoke", "rotate") and args.id is None and args.label is None:
        parser.error("revoke/rotate 需要 --id 或 --label")
    ensure_invite_schema()
    args.func(args)


if __name__ == "__main__":
    main()
