# Deploy TeleKu Pro di Koyeb Free Tier

Koyeb free tier menjalankan 1 service web kecil (instance free/eco,
region Singapore `sin` di koyeb.yaml) — cukup untuk bot ini karena
semua data di Supabase dan prosesnya ringan.

## Persiapan
1. Database Supabase sudah terpasang SQL (teleku_user.sql di project
   USER, teleku_session.sql di project SESSION).
2. Token bot dari @BotFather + ID Telegram owner.
3. Akun Koyeb (koyeb.com) + akun GitHub.

## Langkah deploy (lewat GitHub)
1. Buat repo GitHub baru (private disarankan), upload isi folder ini.
   JANGAN upload file .env — .gitignore sudah mengecualikannya.
2. Koyeb dashboard > Create Web Service > GitHub > pilih repo.
3. Builder: Dockerfile, path `Dockerfile.pro`.
4. Instance: Free, region Singapore, scaling min 1 max 1 (jangan lebih:
   scheduler + polling hanya boleh 1 proses).
5. Port 8000, health check HTTP `/health`.
6. Environment variables / Secrets — isi:
   - TELEKU_BOT_TOKEN
   - OWNER_USER_IDS
   - USER_DATABASE_URLS (pooler port 6543, pisah koma)
   - SESSION_DATABASE_URLS (pooler port 6543, pisah koma)
   - DB_CAPACITY_PER_SHARD=10000
   - PORT=8000
   Mode 1 database: cukup DATABASE_URL, tanpa USER/SESSION_DATABASE_URLS.
7. Deploy. Tunggu status Healthy, cek log:
   `Split DB aktif: X user DB + Y session DB`.
8. Koyeb memberi domain https://<nama>.koyeb.app — tambahkan env
   WEBAPP_URL=https://<nama>.koyeb.app/app lalu redeploy agar tombol
   Mini App muncul. Opsional pasang Menu Button di @BotFather.
9. Chat bot /start untuk verifikasi.

## Catatan free tier
- 1 instance saja; jangan aktifkan autoscaling.
- Redeploy otomatis tiap push ke repo GitHub.
- Backup database lewat menu Admin > Migrasi/Backup Server di bot.
- Urutan URL database jangan ditukar/dihapus setelah ada user;
  database baru ditambah di akhir daftar lalu redeploy.
- Session/API hash/password 2FA plaintext di database session:
  jaga Secrets Koyeb dan akses Supabase seketat mungkin.
