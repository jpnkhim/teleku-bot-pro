# Deploy TeleKu Pro — Checklist (Supabase + Koyeb)

> Catatan penting: `Dockerfile` + `koyeb.yaml` lama menjalankan bot **legacy**
> (`main.py`). Untuk TeleKu Pro pakai **`Dockerfile.pro`** + **`koyeb.pro.yaml`**
> (sudah disiapkan, entry point `main_pro.py`).

## 1. Supabase (sekali saja)
- [ ] Buat project di supabase.com (region terdekat, mis. Singapore)
- [ ] SQL Editor → jalankan **satu file saja**:
      `supabase/teleku_all_in_one.sql` (seluruh skema: profil, akun,
      automation, jadwal, job, workspace, template, grup akun, token
      API, antrean job, password_2fa, dll.). Idempotent — aman
      dijalankan ulang, termasuk untuk update skema database lama.
- [ ] Project Settings → Database → Connection string → **Transaction pooler**
      → salin sebagai `DATABASE_URL` (password di-URL-encode bila ada karakter khusus)
- [ ] (Opsional, kapasitas besar) **Multi-Supabase**: buat 2+ project,
      jalankan `supabase/teleku_all_in_one.sql` di **setiap** project,
      gabungkan pooler URL-nya ke `DATABASE_URLS` (pisah koma/baris
      baru). Penempatan berbasis kapasitas: user lama tetap di shard
      asalnya, user baru masuk shard yang masih punya ruang
      (`DB_CAPACITY_PER_SHARD`, default 10000 profil/shard; semua penuh
      tetap diterima di shard paling lega). Project baru boleh
      ditambahkan kapan saja di **akhir** daftar URL saat database
      mulai penuh — jangan menukar urutan/menghapus URL lama.
      Detail: README_PRO.md bagian 17.
- [ ] (Opsional, skala besar) **Split DB 5+5**: 5 project user +
      5 project session (jumlah bebas, tidak harus sama).
      - Project **user**: jalankan `supabase/teleku_user.sql`
        (19 tabel data user). Project **session**: jalankan
        `supabase/teleku_session.sql` (hanya `telegram_accounts`).
        Keduanya idempotent.
      - Env: `USER_DATABASE_URLS` (5 pooler URL user) +
        `SESSION_DATABASE_URLS` (5 pooler URL session), pisah
        koma/baris baru; `DATABASE_URL(S)` tidak dipakai pada mode ini.
        Keduanya wajib berpasangan — satu saja terisi = bot menolak start.
      - Kapasitas: user baru → user DB paling lega, akun pertama →
        session DB paling lega (`DB_CAPACITY_PER_SHARD`); database
        penuh berhenti menerima yang baru. Project baru ditambahkan
        di **akhir** pool yang penuh kapan saja; jangan menukar
        urutan/menghapus URL lama. Backup tiap pool terpisah per
        shard. Detail: README_PRO.md bagian 18.

## 2. Token & akses (buat sekali, simpan aman)
- [ ] Bot baru di @BotFather (token terpisah dari bot legacy) → `TELEKU_BOT_TOKEN`
- [ ] ⚠️ **Tanpa enkripsi**: session/api_hash/password 2FA/nomor/token API disimpan
      plaintext di database. Tidak ada vault key/pepper yang perlu dibuat.
      Siapa pun yang mengakses database atau file backup bisa memakai
      semua akun user — jaga password Supabase + aktifkan 2FA, dan simpan
      file backup terenkripsi di luar bot.
- [ ] `OWNER_USER_IDS` = Telegram user ID kamu
- [ ] Gambar QRIS (opsional) → `QRIS_IMAGE_PATH`

Jangan kirim nilai-nilai di atas lewat chat. Isi langsung di dashboard hosting.

## 3. Koyeb

- [ ] Buat app dari repo/folder proyek, Dockerfile: `Dockerfile.pro`
      (atau pakai `koyeb.pro.yaml`)
- [ ] Scaling **min 1 / max 1** — scheduler + polling ada di satu proses,
      instance kedua bikin job dobel
- [ ] Env/Secrets: `TELEKU_BOT_TOKEN`, `DATABASE_URL`,
      `OWNER_USER_IDS`, `PORT=8000`,
      (atau `DATABASE_URLS` bila multi-Supabase, atau pasangan
      `USER_DATABASE_URLS` + `SESSION_DATABASE_URLS` bila split DB),
      `WEBAPP_URL=https://<domain-koyeb-kamu>/app`
- [ ] Health check: `GET /health` port 8000

## 4. BotFather (Mini App)
- [ ] @BotFather → /mybots → Bot Settings → Menu Button →
      URL `https://<domain-koyeb-kamu>/app`

## 5. Smoke test (urutan ini)
- [ ] Buka `https://<domain>/health` → status healthy
- [ ] `/start` sebagai owner → dashboard muncul, tombol Admin terlihat
- [ ] `/start` dari akun Telegram kedua → dashboard kosong, tanpa tombol Admin
- [ ] Tambah 1 akun (manual atau OTP) → muncul di Akun Saya (nomor penuh milik sendiri)
- [ ] Akun kedua tidak bisa melihat/menghapus akun pertama
- [ ] Kirim 1 pesan tes → masuk, tercatat di Aktivitas
- [ ] Menu Donasi → QRIS tampil; klaim donasi → verifikasi dari panel owner →
      badge Supporter aktif
- [ ] Buka Mini App dari menu button → dashboard tampil
- [ ] Fase 5: buat 1 template + 1 grup akun + 1 target favorit → muncul
      di menu masing-masing, user kedua tidak bisa melihatnya
- [ ] Fase 5: buat token API → `POST /api/webhook/run` dengan header
      `X-API-Token` membalas `job_id`; token salah membalas 401
- [ ] Fase 5: nyalakan maintenance dari panel admin → user kedua
      ditolak pesan maintenance, owner tetap bisa; matikan lagi

## Catatan limit
- Semua user **tanpa limit**: akun, kirim, join, automation, jadwal,
  workspace, member, dan aksi lain tidak dibatasi jumlah/harian.
- Batas yang tetap hanya per proses: 50 target join, file TXT
  2 MB/5.000 baris, 50 step automation, loop 100 per jalan — proses
  bisa diulang tanpa batas. Delay antar aksi, FloodWait Telegram,
  peringatan spam, dan ban admin tetap berlaku.
- Pemakaian tetap dicatat untuk statistik admin, bukan untuk menolak aksi.

## Kalau gagal start
- Log "config tidak valid" → env wajib ada yang kosong/salah format
- Error koneksi DB → pastikan URL versi **pooler**, bukan direct;
  multi-Supabase/split DB: error menyebut pool + nomor shard yang
  gagal — cek project itu; split DB error "pasangan wajib" → salah
  satu dari `USER_DATABASE_URLS`/`SESSION_DATABASE_URLS` kosong
- Bot tidak merespons tapi /health sehat → cek token, dan pastikan hanya
  satu instance yang polling token yang sama
