#!/usr/bin/env python3
"""Migrasi server TeleKu Pro: backup penuh / restore re-sharding.

Export seluruh data (semua user DB + semua session DB) ke satu file,
lalu import ke server lain dengan jumlah shard boleh berbeda.

Env pool (sama seperti bot):
  USER_DATABASE_URLS + SESSION_DATABASE_URLS   mode split (mis. 5+5)
  DATABASE_URLS / DATABASE_URL                 mode multi/tunggal lama

Contoh:
  python scripts/migrate_server.py export --out backup-penuh.json
  python scripts/migrate_server.py verify --in backup-penuh.json
  python scripts/migrate_server.py import --in backup-penuh.json --dry-run
  python scripts/migrate_server.py import --in backup-penuh.json

PERINGATAN KERAS: file ini berisi session + api_hash PLAINTEXT — siapa pun yang memegang file ini bisa memakai SEMUA akun. Simpan privat, jangan dibagikan/di-upload publik.
Script tidak mencetak DSN/secret, hanya counts.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from botaku.pro.migration import (  # noqa: E402
    collect_full_backup,
    read_backup_file,
    restore_full_backup,
    validate_full_backup,
    write_backup_file,
)


def _parse_urls(raw, name):
    urls = []
    for part in (raw or "").replace("\n", ",").split(","):
        part = part.strip()
        if part and part not in urls:
            urls.append(part)
    for url in urls:
        if not url.startswith(("postgres://", "postgresql://")):
            raise ValueError(f"{name} harus URI postgres:// atau postgresql://")
    return urls


def pool_urls_from_env(env=None):
    """(user_urls, session_urls) dari env; session kosong = mode lama."""
    e = os.environ if env is None else env
    user_urls = _parse_urls(e.get("USER_DATABASE_URLS"), "USER_DATABASE_URLS")
    session_urls = _parse_urls(
        e.get("SESSION_DATABASE_URLS"), "SESSION_DATABASE_URLS")
    if bool(user_urls) != bool(session_urls):
        raise ValueError(
            "USER_DATABASE_URLS dan SESSION_DATABASE_URLS pasangan wajib: "
            "isi keduanya untuk split DB, atau kosongkan keduanya untuk "
            "memakai DATABASE_URL/DATABASE_URLS lama")
    if user_urls:
        return user_urls, session_urls
    urls = _parse_urls(e.get("DATABASE_URLS"), "DATABASE_URL(S)")
    if not urls:
        urls = _parse_urls(e.get("DATABASE_URL"), "DATABASE_URL(S)")
    if not urls:
        raise ValueError(
            "DATABASE_URL/DATABASE_URLS belum di-set, atau isi "
            "USER_DATABASE_URLS + SESSION_DATABASE_URLS untuk split DB")
    return urls, []


def build_repos(env=None):
    """(user_repos, session_repos) PostgresRepository dari env pool."""
    from botaku.pro.repository import PostgresRepository

    user_urls, session_urls = pool_urls_from_env(env)
    user_repos = [PostgresRepository(url) for url in user_urls]
    session_repos = [PostgresRepository(url, session_only=True)
                     for url in session_urls]
    return user_repos, session_repos


async def _close_all(repos):
    for repo in repos:
        try:
            await repo.close()
        except Exception:
            pass


async def run_export(out_path, env=None) -> dict:
    user_repos, session_repos = build_repos(env)
    try:
        data = await collect_full_backup(user_repos, session_repos or None)
    finally:
        await _close_all(user_repos + session_repos)
    write_backup_file(data, out_path)
    return data["manifest"]


async def run_import(in_path, *, dry_run=False, env=None) -> dict:
    data = read_backup_file(in_path)
    user_repos, session_repos = build_repos(env)
    try:
        return await restore_full_backup(
            data, user_repos, session_repos or None, dry_run=dry_run)
    finally:
        await _close_all(user_repos + session_repos)


def _print_counts(title, counts):
    print(title)
    for table in sorted(counts):
        if counts[table]:
            print(f"  {table}: {counts[table]} baris")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Migrasi server TeleKu Pro (backup penuh + restore "
                    "re-sharding).")
    sub = parser.add_subparsers(dest="command", required=True)

    p_export = sub.add_parser("export", help="Backup penuh ke satu file")
    p_export.add_argument(
        "--out",
        default=f"teleku-full-backup-"
                f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.json",
        help="File output JSON")

    p_import = sub.add_parser("import", help="Restore ke pool tujuan (env)")
    p_import.add_argument("--in", dest="input", required=True,
                          help="File backup penuh")
    p_import.add_argument("--dry-run", action="store_true",
                          help="Hitung rencana per shard saja, jangan menulis")
    p_import.add_argument("--yes", action="store_true",
                          help="Lewati konfirmasi ketik MIGRASI")

    p_verify = sub.add_parser("verify", help="Validasi checksum + manifest")
    p_verify.add_argument("--in", dest="input", required=True,
                          help="File backup penuh")

    args = parser.parse_args(argv)

    try:
        if args.command == "verify":
            data = read_backup_file(args.input)
            manifest = validate_full_backup(data)
            print(f"Backup valid: dibuat {manifest.get('created_at')}, "
                  f"{manifest.get('user_shards')} user shard + "
                  f"{manifest.get('session_shards')} session shard asal.")
            _print_counts("Isi backup:", manifest.get("counts") or {})
            return 0

        if args.command == "export":
            manifest = asyncio.run(run_export(args.out))
            print(f"Backup penuh tertulis: {args.out}")
            print(f"Pool asal: {manifest['user_shards']} user DB + "
                  f"{manifest['session_shards']} session DB.")
            _print_counts("Isi backup:", manifest["counts"])
            print("PERINGATAN KERAS: file ini berisi session + api_hash PLAINTEXT — siapa pun yang memegang file ini bisa memakai SEMUA akun. Simpan privat, jangan dibagikan/di-upload publik.")
            return 0

        # import
        data = read_backup_file(args.input)
        manifest = data["manifest"]
        print(f"Backup: dibuat {manifest.get('created_at')}, asal "
              f"{manifest.get('user_shards')} user shard + "
              f"{manifest.get('session_shards')} session shard.")
        _print_counts("Isi backup:", manifest.get("counts") or {})
        if not args.dry_run and not args.yes:
            try:
                answer = input(
                    "Restore akan menulis (upsert) ke pool tujuan dari env. "
                    "Ketik MIGRASI untuk lanjut: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("Dibatalkan.")
                return 1
            if answer != "MIGRASI":
                print("Dibatalkan.")
                return 1
        report = asyncio.run(run_import(args.input, dry_run=args.dry_run))
        if args.dry_run:
            print("DRY-RUN: tidak ada data ditulis. Rencana per shard:")
        else:
            print("Restore selesai (upsert, re-sharding otomatis).")
        _print_counts("Baris per tabel:", report["counts"])
        for pool in ("user_shards", "session_shards"):
            for shard in sorted(report[pool], key=int):
                total = sum(report[pool][shard].values())
                print(f"  {pool[:-1]} {shard}: {total} baris")
        if report.get("shadow_profiles"):
            print(f"  profil bayangan workspace: "
                  f"{report['shadow_profiles']}")
        if report.get("skipped"):
            _print_counts("Dilewati:", report["skipped"])
        print("PERINGATAN KERAS: file ini berisi session + api_hash PLAINTEXT — siapa pun yang memegang file ini bisa memakai SEMUA akun. Simpan privat, jangan dibagikan/di-upload publik.")
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # jangan bocorkan DSN/isi baris
        print(f"ERROR: migrasi gagal ({type(exc).__name__}).",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
