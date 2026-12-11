#!/usr/bin/env python3
"""Setup TeleKu Pro sekali jalan: tanya env, pasang SQL, tulis .env.

Jalankan:  python scripts/setup_teleku.py
Setelah selesai:  python main_pro.py   (atau jalankan.bat / jalankan.sh)
"""
import asyncio
import getpass
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def ask(label, default=""):
    suffix = f" [{default}]" if default else ""
    value = input(f"{label}{suffix}: ").strip()
    return value or default


def ask_secret(label):
    return getpass.getpass(f"{label} (tidak tampil di layar): ").strip()


def split_urls(raw):
    return [u.strip() for u in raw.replace("\n", ",").split(",") if u.strip()]


async def run_sql(url, sql_path, label):
    import asyncpg
    sql = open(sql_path, encoding="utf-8").read()
    conn = await asyncpg.connect(url, statement_cache_size=0, timeout=30)
    try:
        await conn.execute(sql)
        rows = await conn.fetch(
            "select tablename from pg_tables where schemaname='public' order by tablename")
        print(f"  {label}: OK, {len(rows)} tabel")
        return [r["tablename"] for r in rows]
    finally:
        await conn.close()


def main():
    print("=== SETUP TELEKU PRO ===")
    print("Siapkan: token bot @BotFather, ID Telegram kamu, URL pooler Supabase")
    print("(Connect > Transaction pooler, port 6543) untuk tiap project.\n")

    token = ask_secret("Token bot")
    owner = ask("ID Telegram owner (pisah koma bila lebih dari satu)")
    mode = ask("Mode database: 1=tunggal 2=multi 3=split user+session", "3")

    env = {"TELEKU_BOT_TOKEN": token, "OWNER_USER_IDS": owner,
           "PORT": ask("Port", "8000"), "DB_CAPACITY_PER_SHARD": "10000"}
    jobs = []  # (url, file sql, label)

    if mode == "1":
        url = ask_secret("DATABASE_URL")
        env["DATABASE_URL"] = url
        jobs.append((url, "supabase/teleku_all_in_one.sql", "database tunggal"))
    elif mode == "2":
        urls = split_urls(ask_secret("DATABASE_URLS (pisah koma)"))
        env["DATABASE_URLS"] = ",".join(urls)
        for i, u in enumerate(urls, 1):
            jobs.append((u, "supabase/teleku_all_in_one.sql", f"database {i}"))
    else:
        users = split_urls(ask_secret("USER_DATABASE_URLS (pisah koma)"))
        sessions = split_urls(ask_secret("SESSION_DATABASE_URLS (pisah koma)"))
        if not users or not sessions:
            print("Mode split wajib dua-duanya terisi."); sys.exit(1)
        env["USER_DATABASE_URLS"] = ",".join(users)
        env["SESSION_DATABASE_URLS"] = ",".join(sessions)
        for i, u in enumerate(users, 1):
            jobs.append((u, "supabase/teleku_user.sql", f"user DB {i}"))
        for i, u in enumerate(sessions, 1):
            jobs.append((u, "supabase/teleku_session.sql", f"session DB {i}"))

    qris = ask("Path gambar QRIS (kosongkan bila belum ada)")
    if qris:
        env["QRIS_IMAGE_PATH"] = qris
    webapp = ask("WEBAPP_URL https (kosongkan bila belum ada domain)")
    if webapp:
        env["WEBAPP_URL"] = webapp

    print("\nMemasang SQL ke semua database...")
    for url, rel, label in jobs:
        try:
            tables = asyncio.run(run_sql(url, os.path.join(ROOT, rel), label))
        except Exception as exc:  # noqa: BLE001
            print(f"  {label}: GAGAL - {type(exc).__name__}: {exc}")
            print("  Periksa URL pooler port 6543 + password (karakter @ harus %40).")
            sys.exit(1)
        if "session" in label and tables != ["telegram_accounts"]:
            print(f"  PERINGATAN {label}: tabelnya {tables}, seharusnya hanya telegram_accounts")
        if "user" in label and "telegram_accounts" in tables:
            print(f"  PERINGATAN {label}: ada telegram_accounts, seharusnya tidak")

    env_path = os.path.join(ROOT, ".env")
    with open(env_path, "w", encoding="utf-8") as fh:
        for key, value in env.items():
            fh.write(f"{key}={value}\n")
    try:
        os.chmod(env_path, 0o600)
    except OSError:
        pass
    print(f"\n.env tertulis di {env_path}")
    print("Selesai. Jalankan bot:  python main_pro.py")
    print("Lalu chat bot kamu /start")


if __name__ == "__main__":
    main()
