"""MoCi CLI for passphrase hashing and API token lifecycle (`python -m backend.cli`)."""

from __future__ import annotations

import argparse
import getpass
import sys
from datetime import datetime, timezone

from backend.auth import generate_raw_token, hash_passphrase, hash_token
from backend.db import init_db_sync, now_ms, open_sync_connection


def cmd_hash_passphrase(args: argparse.Namespace) -> int:
    passphrase = args.passphrase
    if passphrase is None:
        pw1 = getpass.getpass("Enter passphrase: ")
        pw2 = getpass.getpass("Confirm passphrase: ")
        if pw1 != pw2:
            print("Error: Passphrases do not match.", file=sys.stderr)
            return 1
        passphrase = pw1
    if not passphrase:
        print("Error: Passphrase cannot be empty.", file=sys.stderr)
        return 1
    hashed = hash_passphrase(passphrase)
    print(hashed)
    return 0


def cmd_create_token(args: argparse.Namespace) -> int:
    init_db_sync()
    label = args.label.strip()
    if not label:
        print("Error: --label cannot be empty.", file=sys.stderr)
        return 1

    raw = generate_raw_token()
    thash = hash_token(raw)
    now = now_ms()
    expires_at = (
        now + int(args.expires_days) * 86400 * 1000
        if args.expires_days is not None
        else None
    )

    conn = open_sync_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO auth_tokens (token_hash, kind, label, created_at, expires_at) "
            "VALUES (?, 'api_token', ?, ?, ?)",
            (thash, label, now, expires_at),
        )
        conn.execute("COMMIT")
    finally:
        conn.close()

    print(f"Created API token for '{label}':")
    print(f"  Token (save now — shown once): {raw}")
    print(f"  Hash prefix:                   {thash[:12]}")
    return 0


def cmd_list_tokens(_args: argparse.Namespace) -> int:
    init_db_sync()
    conn = open_sync_connection()
    try:
        rows = conn.execute(
            "SELECT token_hash, kind, label, created_at, last_used_at, expires_at, revoked_at "
            "FROM auth_tokens ORDER BY created_at DESC"
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        print("No tokens found.")
        return 0

    for r in rows:
        status = "REVOKED" if r["revoked_at"] is not None else "ACTIVE"
        created = datetime.fromtimestamp(r["created_at"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
        print(f"{r['token_hash'][:12]}  {status:<7}  {r['kind']:<14}  {created}  {r['label']}")
    return 0


def cmd_revoke_token(args: argparse.Namespace) -> int:
    init_db_sync()
    target = args.target.strip()
    if not target:
        print("Error: Token hash prefix or label is required.", file=sys.stderr)
        return 1

    now = now_ms()
    conn = open_sync_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if args.by_label:
            cur = conn.execute(
                "UPDATE auth_tokens SET revoked_at = ? "
                "WHERE label = ? AND revoked_at IS NULL",
                (now, target),
            )
        else:
            cur = conn.execute(
                "UPDATE auth_tokens SET revoked_at = ? "
                "WHERE (token_hash = ? OR token_hash LIKE ?) AND revoked_at IS NULL",
                (now, target, f"{target}%"),
            )
        count = cur.rowcount or 0
        conn.execute("COMMIT")
    finally:
        conn.close()

    if count == 0:
        print(f"No active tokens matched '{target}'.", file=sys.stderr)
        return 1
    print(f"Revoked {count} token(s).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.cli",
        description="MoCi authentication & administration CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_hash = sub.add_parser("hash-passphrase", help="Generate scrypt hash for MOCI_PASSPHRASE_HASH")
    p_hash.add_argument("--passphrase", default=None, help="Passphrase (prompts interactively if omitted)")
    p_hash.set_defaults(func=cmd_hash_passphrase)

    p_create = sub.add_parser("create-token", help="Create a revocable Bearer API token")
    p_create.add_argument("--label", required=True, help="Human label (e.g. 'iOS Shortcut')")
    p_create.add_argument("--expires-days", type=int, default=None, help="Optional TTL in days")
    p_create.set_defaults(func=cmd_create_token)

    p_list = sub.add_parser("list-tokens", help="List stored sessions and API tokens")
    p_list.set_defaults(func=cmd_list_tokens)

    p_revoke = sub.add_parser("revoke-token", help="Revoke an active token by hash prefix or label")
    p_revoke.add_argument("target", help="Token hash, hash prefix, or label (with --by-label)")
    p_revoke.add_argument("--by-label", action="store_true", help="Match by exact token label instead of hash")
    p_revoke.set_defaults(func=cmd_revoke_token)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
