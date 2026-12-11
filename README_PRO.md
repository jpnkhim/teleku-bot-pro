# TeleKu Pro — Panduan Deploy (Fase 1 MVP Multi-User + Supabase)

TeleKu Pro adalah versi publik multi-user: **semua fitur gratis dan tanpa
limit untuk semua user**, tiap user
mengelola akun Telegram-nya sendiri, data tersimpan di **Supabase (Postgres)**,
dan monetisasi hanya **donasi sukarela via QRIS**.

App ini terpisah dari versi legacy:

| | Legacy | Pro (Fase 1) |
|---|---|---|
| Entry point | `main.py` | `main_pro.py` |
| Database | MongoDB | Supabase Postgres |
| Pengguna | Admin saja | Semua user, data terisolasi per user |
| Session akun | Plaintext di Mongo | **Plaintext** di Supabase (tanpa enkripsi) |

Jangan jalankan keduanya dengan token bot yang sama secara bersamaan
(Telegram akan memberi error `409 Conflict`). Gunakan token bot terpisah
untuk TeleKu Pro, atau matikan legacy dulu.

---

## 1. Buat project Supabase

1. Buka [supabase.com](https://supabase.com) → **New project**.
2. Isi nama project (mis. `teleku-pro`), buat **database password** yang kuat
   dan simpan di password manager — password ini dipakai di `DATABASE_URL`.
3. Pilih region terdekat dengan server bot (mis. Singapore) agar latency kecil.
4. Tunggu project selesai dibuat (±1–2 menit). Paket gratis cukup untuk MVP.

## 2. Jalankan SQL database (1 file saja)

1. Di dashboard Supabase, buka **SQL Editor** → **New query**.
2. Salin seluruh isi file **`supabase/teleku_all_in_one.sql`**, tempel,
   lalu klik **Run**. Itu saja — satu file ini berisi seluruh skema
   (gabungan migration 001–005 + session, termasuk `password_2fa`).
3. Pastikan tidak ada error. File membuat 20 tabel (`profiles`,
   `telegram_accounts`, `automations`, `schedules`, `jobs`,
   `workspaces`, template, grup akun, token API, dll.), mengaktifkan
   **RLS** di semua tabel, dan menolak akses `anon`/`authenticated` —
   data hanya bisa diakses backend bot lewat koneksi Postgres langsung.
   Ini disengaja: jangan buat policy publik.
4. Verifikasi di **Table Editor**: tabel-tabel di atas muncul dan kosong.

> File ini **idempotent**: aman dijalankan ulang di project yang sama,
> termasuk untuk menerapkan kolom baru ke database lama. File yang sama
> persis dipakai di **setiap** project pada mode 1 database dan
> multi-Supabase (bagian 17). Khusus mode **split** user/session
> (bagian 18) pakai file terpisah: project USER menjalankan
> `supabase/teleku_user.sql` (19 tabel data user, tanpa akun) dan
> project SESSION menjalankan `supabase/teleku_session.sql` (hanya
> `telegram_accounts`). File migration lama di `supabase/migrations/`
> hanya arsip.

## 3. Ambil DATABASE_URL (pooler)

Bot memakai koneksi Postgres langsung via asyncpg, bukan REST API Supabase.

1. Di dashboard: **Project Settings → Database → Connection string**.
2. Pilih mode **Session pooler** (atau Transaction pooler) — **bukan**
   koneksi direct `db.<project>.supabase.co`, karena direct biasanya hanya
   IPv6 dan jumlah koneksinya terbatas.
3. Salin URI-nya, bentuknya kira-kira:

   ```
   postgresql://postgres.<project-ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres
   ```

4. Ganti `<password>` dengan database password dari langkah 1. Bila password
   mengandung karakter khusus (`@`, `#`, `/`, dll.), URL-encode dulu
   (mis. `@` → `%40`) atau ganti password dengan yang aman untuk URL.
5. Simpan sebagai env `DATABASE_URL`. **Jangan** commit ke repo, jangan
   tempel di chat/log.

Catatan: `SUPABASE_URL` dan `service_role key` **tidak dipakai** Fase 1.
Jangan pernah menaruh `service_role key` di client/user.

## 4. Tanpa enkripsi — peringatan penting

Keputusan owner: **semua enkripsi dihapus.** String session, api_hash,
nomor telepon, dan token API disimpan **plaintext apa adanya** di database.
Tidak ada vault key atau pepper yang perlu dibuat; env lama
`TELEKU_VAULT_KEY`/`TELEKU_PHONE_PEPPER` bila masih terisi akan diabaikan.

Konsekuensi yang wajib dipahami:

- **Siapa pun yang bisa mengakses database (atau file backup) bisa
  langsung memakai semua akun Telegram user** — session plaintext sama
  nilainya dengan login penuh ke akun tersebut.
- Jaga `DATABASE_URL` dan akses dashboard Supabase seketat mungkin:
  password kuat, 2FA di akun Supabase, jangan bagikan ke siapa pun.
- File backup/migrasi berisi session + password 2FA plaintext = akses penuh ke semua
  akun. Simpan terenkripsi di luar bot (mis. arsip berpassword) dan
  jangan pernah dibagikan.
- Beri tahu user secara jujur bahwa session dan password 2FA mereka
  disimpan plaintext tanpa enkripsi, agar mereka bisa memutuskan sendiri.

## 5. Environment variables

| Env | Wajib | Keterangan |
|---|---|---|
| `TELEKU_BOT_TOKEN` (atau `BOT_TOKEN`) | ✅ | Token bot dari @BotFather. Buat bot baru khusus Pro. |
| `DATABASE_URL` | ✅ | URI pooler Supabase dari langkah 3. |
| `DB_CAPACITY_PER_SHARD` | — | Ambang kapasitas per shard multi/split DB (default `10000`); user/akun baru ditempatkan ke shard di bawah ambang ini yang paling lega. |
| `OWNER_USER_IDS` | ✅ | Telegram user ID owner, pisahkan koma bila >1. Dipakai untuk verifikasi donasi (`/donasi_pending`). |
| `QRIS_IMAGE_PATH` | — | Path file gambar QRIS donasi (mis. `qris.png`). Bila kosong, menu Donasi tampil tanpa gambar. |
| `PORT` | — | Port health server (default mengikuti platform, mis. 8000). |

Bot **fail-fast**: bila token/`DATABASE_URL` kosong atau
tidak valid, `main_pro.py` langsung berhenti dengan pesan error — tidak jalan
setengah-setengah.

Contoh lokal (file `.env`, jangan di-commit):

```bash
TELEKU_BOT_TOKEN=<token-dari-botfather>
DATABASE_URL=postgresql://postgres.<project-ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres
OWNER_USER_IDS=<telegram-user-id-anda>
QRIS_IMAGE_PATH=qris.png
PORT=8000
```

Cara tahu Telegram user ID Anda: chat bot @userinfobot, atau lihat log bot
saat pertama kali Anda `/start`.

## 6. Jalankan bot

Lokal:

```bash
pip install -r requirements.txt
python main_pro.py
```

Deploy (Koyeb/VPS/container): entry command `python main_pro.py`, set semua
env di atas di dashboard platform, expose `PORT` untuk health check.
Pastikan **hanya satu instance** yang polling dengan token yang sama
(scaling min=max=1 untuk Fase 1).

Smoke test setelah deploy:

1. Chat `/start` ke bot → dashboard muncul (akun 0, kirim hari ini 0).
2. **Akun Saya → Tambah Akun** → ikuti alur api_id → api_hash → nomor →
   string session. Pesan berisi api_hash/session dihapus bot otomatis.
3. Akun muncul di daftar dengan nomor penuh milik sendiri; coba **Test** koneksi.
4. **Kirim** → target → pesan → konfirmasi; pesan terkirim dari akun Anda.
5. Minta orang lain `/start` dari akun Telegram berbeda: dashboard dan
   daftar akunnya harus kosong/terpisah dari punya Anda. Ini uji isolasi
   paling penting sebelum dibuka publik.

## 7. Menu donasi QRIS

- Siapkan gambar QRIS statis Anda (dari e-wallet/bank), simpan sebagai file
  di server (mis. `qris.png` di folder app) dan set `QRIS_IMAGE_PATH`.
  Jangan commit gambar QRIS berisi data pribadi ke repo publik bila tidak
  ingin tersebar — upload langsung ke server/platform.
- User membuka menu **Donasi** → bot menampilkan gambar QRIS + teks
  apresiasi → user donasi nominal bebas → tombol klaim → user isi nominal.
- Klaim tercatat status `claimed`. Owner menjalankan `/donasi_pending`
  untuk melihat klaim menunggu, mencocokkan dengan mutasi e-wallet/bank,
  lalu memverifikasi. Setelah terverifikasi, user mendapat badge
  **Supporter** di dashboard.
- Donasi **tidak** mengubah fitur apa pun. Semua user sama: gratis,
  tanpa limit, tanpa paket.
- Klaim palsu tidak memberi keuntungan selain badge, dan badge hanya aktif
  setelah verifikasi owner — jadi aman dari fraud.

## 8. Migrasi data lama (MongoDB → Supabase)

Untuk memindahkan akun legacy milik owner ke profil Pro-nya:

```bash
# 1) Dry-run dulu: hanya membaca & melaporkan, tidak menulis apa pun
MONGO_URL=<uri-mongo-legacy> python scripts/migrate_mongo_to_supabase.py \
  --owner-telegram-id <telegram-user-id-owner> --dry-run

# 2) Eksekusi: butuh DATABASE_URL (+ MONGO_URL)
MONGO_URL=<uri-mongo-legacy> DATABASE_URL=<pooler-uri> \
python scripts/migrate_mongo_to_supabase.py \
  --owner-telegram-id <telegram-user-id-owner>
```

Catatan:

- Session/api_hash dan nomor dari Mongo dipindah apa adanya (plaintext,
  tanpa enkripsi) ke Supabase.
- Akun yang nomornya sudah ada di profil tujuan dilewati (duplikat per user),
  bukan menimpa.
- Backup Mongo dulu sebelum migrasi, dan jangan hapus data Mongo sampai
  hasil migrasi terverifikasi di bot Pro (daftar akun + test koneksi).
- Token bot legacy yang pernah terekspos di `.env.example` lama tetap harus
  di-revoke di @BotFather bila zip lama pernah dibagikan.

## 9. Tanpa limit untuk semua user

Keputusan owner (2026-12-11): **semua user tidak ada limit.** Tidak ada
kuota akun, kirim/hari, join/hari, automation, jadwal, workspace, member,
maupun rate limit aksi — dan donasi tidak mengubah apa pun karena memang
tidak ada yang perlu dibuka. Pemakaian harian tetap dicatat untuk
statistik admin (Top Pengguna), bukan untuk menolak aksi.

Yang tetap ada hanyalah **batas per proses** (keamanan teknis, bukan limit
user; prosesnya bisa diulang tanpa batas harian):

| Batas proses | Nilai |
|---|---|
| Target join per proses | 50 |
| File TXT per proses | 2 MB / 5.000 baris |
| Step per automation | 50 |
| Loop automation per jalan | 100 |

Delay antar aksi bisa diatur user di menu **Pengaturan** (tersimpan
persisten di Supabase). Bila akun kena FloodWait dari Telegram, bot
menghormatinya — bukan retry agresif. Peringatan spam, ban/suspend oleh
admin, dan isolasi data antar user tetap berlaku.

## 10. Keamanan — yang wajib dijaga owner

- **Isolasi per user:** semua query database terfilter `owner_id`; RLS aktif
  dan akses publik ditolak. Jangan membuat policy RLS yang membuka tabel
  ke `anon`/`authenticated`.
- **Rahasia:** token bot dan `DATABASE_URL` hanya di env platform. Bila
  salah satu bocor, rotasi segera (token via BotFather, password DB via
  dashboard Supabase). Ingat: database berisi session plaintext, jadi
  kebocoran database = semua akun user bisa dipakai orang lain.
- **Session user bukan milik owner:** tidak ada menu untuk melihat/export
  session user lain. Jangan menambahkannya.
- **Password 2FA disimpan plaintext:** kolom `password_2fa` di tabel
  `telegram_accounts` (database session). Login OTP menyimpan password
  yang berhasil otomatis; tambah manual menanyakannya opsional (bisa
  dilewati). Kode OTP tetap tidak disimpan. Akses database = akses penuh
  akun termasuk 2FA. Ingatkan user hanya menambahkan akun miliknya.
- **Backup:** aktifkan backup Supabase (paket berbayar untuk PITR) dan/atau
  `pg_dump` berkala ke storage terpisah. File backup berisi session +
  password 2FA plaintext — simpan terenkripsi di luar bot, jangan dibagikan.
  Uji restore minimal sekali sebelum publik.
- **User bermasalah:** status profil `banned` membuat user ditolak guard
  bot. Kelola lewat SQL Editor Supabase untuk Fase 1 (panel admin menyusul).

## 11. Troubleshooting

| Gejala | Penyebab & solusi |
|---|---|
| Bot langsung berhenti saat start | Env wajib kosong/invalid. Cek pesan error: token atau `DATABASE_URL`. |
| `password authentication failed` | Password di `DATABASE_URL` salah / belum di-URL-encode. Ambil ulang dari Project Settings → Database, reset password bila perlu. |
| Koneksi DB timeout / tidak bisa connect | Pakai URI **pooler**, bukan direct. Cek region dan port (5432 session pooler). |
| `relation ... does not exist` | Skema belum dijalankan di project yang sama dengan `DATABASE_URL`. Jalankan `supabase/teleku_all_in_one.sql` di SQL Editor project tersebut. |
| `409 Conflict: terminated by other getUpdates` | Dua instance polling token sama (lokal + server, atau legacy + Pro). Matikan salah satu. |
| Menu Donasi tanpa gambar QR | `QRIS_IMAGE_PATH` kosong atau path salah. Pastikan file ada di server dan path relatif terhadap folder kerja app. |
| `/donasi_pending` tidak merespons untuk owner | `OWNER_USER_IDS` belum berisi Telegram user ID Anda, atau bot belum direstart setelah env diubah. |
| Akun gagal ditambah: duplikat | Nomor yang sama sudah ada di akun **Anda sendiri**. Hapus yang lama dulu bila ingin mengganti session. |
| Akun gagal validasi session | String session kedaluwarsa/dicabut, atau api_id/api_hash tidak cocok dengan session. Buat session baru dari akun tersebut. |
| Kirim berhenti di tengah | Akun kena FloodWait dari Telegram atau target tidak bisa diakses. Tunggu akun pulih; tidak ada kuota bot yang habis. |
| Dashboard user lain menampilkan akun saya | **Berhenti, jangan buka publik.** Ini bug isolasi kritis — laporkan dan perbaiki sebelum lanjut. |

## 12. Batasan Fase 1 (menyusul di fase berikutnya)

Automation/scheduler multi-user, gabung grup, login via OTP, panel admin
web, QRIS dinamis otomatis, Mini App, dan workspace tim belum termasuk
Fase 1. Fokus Fase 1: onboarding, akun per user, kirim pesan,
pengaturan persisten, donasi QRIS manual, dan isolasi data yang terbukti.

## 13. Fase 2 — Paritas Fitur

Fase 2 menambah fitur berikut ke bot Pro (tetap semua gratis, tanpa paket):

- **Gabung Grup**: wizard target (public `@username`/`t.me/...` dan invite
  private `t.me/+...`, maks 50 target/proses, dedup otomatis) memakai akun
  aktif milik user sendiri, dengan jeda antar-aksi dan penanganan FloodWait
  (akun ditandai `flood_wait`, proses lanjut akun lain).
- **Kirim File TXT**: upload `.txt` maks 2 MB / 5.000 baris, dikirim
  round-robin dari akun aktif sendiri ke satu target.
- **Automation**: buat script multi-step (kirim teks, delay, klik tombol,
  kirim TXT per-baris/acak; maks 50 step, loop maks 100), daftar, jalankan
  manual, hapus. Jumlah automation per user tanpa limit.
- **Jadwal**: automation dijalankan otomatis mode harian `HH:MM` (timezone
  user, default `Asia/Jakarta`) atau interval detik (min 60). Jumlah
  jadwal per user tanpa limit; bisa di-toggle on/off dan dihapus.
- **Aktivitas**: riwayat job terakhir user (automation/jadwal yang berjalan).
- **Tambah akun via OTP**: selain string session manual, user bisa login
  dengan nomor + kode OTP (+ password 2FA bila ada) setelah menyetujui
  peringatan keamanan. Kode OTP tidak disimpan dan pesan sensitif dihapus
  bot; session hasil login dan password 2FA yang berhasil tersimpan
  plaintext di database session. Hanya tambahkan akun milik sendiri.

### Skema Fase 2 (sudah termasuk di file all-in-one)

1. Buka Supabase Dashboard → SQL Editor pada project yang sama dengan
   `DATABASE_URL`.
2. Jalankan (ulang) isi `supabase/teleku_all_in_one.sql`: membuat tabel
   `automations`, `schedules`, dan `jobs` beserta index dan RLS deny
   publik. Idempotent, aman dijalankan ulang.
3. Restart bot (`python main_pro.py`). Tanpa skema ini, menu
   Automation/Jadwal/Aktivitas akan error `relation ... does not exist`.

Tidak ada env baru untuk Fase 2; `DATABASE_URL`, `OWNER_USER_IDS`, dan
`QRIS_IMAGE_PATH` tetap sama.

### Scheduler/worker

Scheduler berjalan sebagai task di dalam proses `main_pro.py` yang sama
dengan polling (interval cek 30 detik): mengambil jadwal yang jatuh tempo,
membuat job, menjalankan automation atas nama pemilik jadwal, mencatat hasil
ke Aktivitas, lalu menghitung `next_run_at` berikutnya. Konsekuensi:

- Jalankan **satu instance** bot Pro saja. Dua instance dengan token sama
  memicu `409 Conflict` dan berisiko jadwal jalan dobel.
- Bila bot mati saat jadwal jatuh tempo, jadwal dijalankan pada cek pertama
  setelah bot hidup lagi (tidak ada run yang hilang diam-diam; cek menu
  Aktivitas untuk hasilnya).
- Jadwal harian mengikuti timezone user; pastikan jam server benar (UTC)
  agar perhitungan `HH:MM` tidak meleset.

### Tanpa limit (Fase 2 dan seterusnya)

Akun, kirim pesan, gabung grup, automation, dan jadwal **tanpa limit**
per user dan tanpa batas harian. Yang tersisa hanya batas per proses:
maks 50 target join/proses, file TXT maks 2 MB / 5.000 baris, maks 50
step per automation, loop maks 100 per jalan — semuanya bisa diulang
lagi setelah proses selesai. Delay antar aksi dan penanganan FloodWait
tetap menjaga akun dari limit/ban Telegram; donasi QRIS tidak mengubah
apa pun.

### Troubleshooting tambahan Fase 2

| Gejala | Penyebab & solusi |
|---|---|
| Menu Automation/Jadwal error `relation ... does not exist` | Skema belum dijalankan di project yang sama dengan `DATABASE_URL` — jalankan `supabase/teleku_all_in_one.sql`. |
| Jadwal tidak jalan | Bot mati saat jatuh tempo (jalan saat hidup lagi), jadwal dalam keadaan off, atau automation-nya sudah dihapus. Cek menu Jadwal & Aktivitas. |
| Join berhenti di tengah | Akun kena FloodWait dari Telegram. Tunggu akun pulih; tidak ada kuota join bot. Jangan paksa dengan akun lain secara agresif. |
| Login OTP gagal terus | Kode kedaluwarsa (minta ulang, ada cooldown), nomor salah, atau akun memakai 2FA — masukkan password 2FA saat diminta. Maks 3× salah per sesi login. |
| Automation gagal sebagian | Target tidak bisa diakses akun tersebut atau step klik tombol tidak menemukan tombol. Lihat log hasil run di Aktivitas. |

## 14. Fase 3 — Admin Panel + Anti-Abuse

Semua fitur tetap gratis untuk semua user; Fase 3 menambah panel pengelola
dan perlindungan anti-penyalahgunaan. Admin adalah Telegram ID di
`OWNER_USER_IDS`. Admin **tidak bisa** melihat session, api_hash, atau nomor
penuh user lain lewat panel — hanya metadata agregat. (Catatan: di
database session tersimpan plaintext, jadi akses database tetap sama
nilainya dengan akses semua akun.) Setiap aksi
admin (ban/unban dll.) tercatat di audit log.

### Skema Fase 3 (sudah termasuk di file all-in-one)

1. Buka Supabase Dashboard → SQL Editor pada project yang sama dengan
   `DATABASE_URL`.
2. Jalankan (ulang) isi `supabase/teleku_all_in_one.sql` (tabel
   `audit_logs` + index + RLS deny untuk `anon`/`authenticated`).
3. Restart bot (`python main_pro.py`). Tanpa skema ini, menu Admin /
   Audit Log akan error `relation ... does not exist`.

Tidak ada env baru untuk panel admin; `OWNER_USER_IDS` yang sudah ada
menentukan siapa admin. Pastikan hanya ID pengelola yang masuk daftar itu.

### Panel admin

Hanya owner yang melihat tombol **Admin** di menu utama (atau perintah
`/admin`); user biasa yang mencoba callback admin ditolak. Isi panel:

- **Statistik** — total user, user aktif/ter-ban, supporter, total akun
  (aktif/bermasalah), kirim & join hari ini, job hari ini (termasuk gagal),
  donasi pending, total donasi terverifikasi.
- **User Terbaru** — daftar user + jumlah akunnya, dengan tombol
  ban/unban per user (ada konfirmasi). User `banned`/`suspended` langsung
  ditolak guard di semua menu; unban mengembalikan akses.
- **Top Pengguna** — pemakaian kirim tertinggi hari ini.
- **Sinyal Abuse** — indikasi penyalahgunaan: nomor yang sama dipakai
  ≥3 user (`shared_phone`), user dengan pemakaian kirim sangat tinggi
  hari ini (`heavy_sender`, murni statistik — tidak ada kuota yang
  dilanggar), user dengan ≥5 akun bermasalah
  (`many_problem_accounts`). Sinyal hanya bahan pertimbangan admin,
  tidak ada ban otomatis.
- **Donasi Pending** — verifikasi klaim donasi QRIS seperti sebelumnya.
- **Audit Log** — riwayat aksi admin (siapa, aksi apa, target siapa).

### Anti-abuse tanpa limit user

Tidak ada rate limit aksi dan tidak ada kuota harian: user boleh
mengirim, join, menambah akun, menjalankan automation, dan klaim donasi
tanpa batas jumlah. Perlindungan yang tetap berjalan: peringatan spam,
delay antar aksi, penanganan FloodWait, sinyal abuse untuk admin, serta
ban/suspend manual oleh admin bila ada penyalahgunaan.

Preview kirim memberi **peringatan spam** bila teks mengandung banyak
link/mention, huruf kapital berlebihan, atau karakter berulang. Peringatan
saja, tidak memblokir — keputusan tetap di user, tapi teks seperti itu
berisiko membuat akunnya kena limit/ban Telegram.

### Backup & restore Supabase

Backup berkala sangat disarankan (mis. harian, simpan di luar server bot):

```bash
# Dump semua tabel Pro ke JSON. PERINGATAN: session/api_hash plaintext
# di dalam file — file ini sama nilainya dengan akses penuh semua akun.
DATABASE_URL='postgresql://...' python scripts/backup_supabase.py \
    --out backup-teleku-pro.json

# Restore: dry-run dulu untuk melihat rencana, baru eksekusi.
DATABASE_URL='postgresql://...' python scripts/restore_supabase.py \
    --in backup-teleku-pro.json --dry-run
DATABASE_URL='postgresql://...' python scripts/restore_supabase.py \
    --in backup-teleku-pro.json
```

Restore melakukan upsert per `id` dengan urutan tabel mengikuti foreign
key. **File backup berisi session plaintext** — siapa pun yang memegang
file ini bisa memakai semua akun user. Simpan terenkripsi di luar bot,
jangan dibagikan, dan hapus salinan yang tidak perlu.

### Rotasi vault key — tidak ada lagi

Enkripsi sudah dihapus, jadi tidak ada vault key yang perlu dirotasi.
`scripts/rotate_vault_key.py` dinonaktifkan dan akan menolak jalan
dengan pesan jelas. Bila database/file backup diduga bocor, satu-satunya
pemulihan adalah user login ulang (session lama dicabut dari Telegram)
dan password database diganti.

### Health & observability

- `GET /health` mengembalikan JSON `{status, uptime_seconds, metrics}`
  (counter internal: update masuk, error, dll.) — cocok untuk uptime
  monitor. `GET /` tetap teks biasa.
- Log terstruktur format `key=value` dan tidak pernah memuat token,
  session, api_hash, kode OTP, atau password.
- Error tak terduga di handler dicatat ke log + metrik `errors`, dan user
  menerima pesan ramah (bukan traceback).

### Troubleshooting tambahan Fase 3

| Gejala | Penyebab & solusi |
|---|---|
| Tombol Admin tidak muncul | Telegram ID kamu belum ada di `OWNER_USER_IDS`, atau bot belum di-restart setelah env diubah. |
| Menu Admin/Audit error `relation ... does not exist` | Skema belum dijalankan di project yang sama dengan `DATABASE_URL` — jalankan `supabase/teleku_all_in_one.sql`. |
| Aksi berhenti karena FloodWait | Batas dari Telegram untuk akun tersebut, bukan limit bot. Tunggu sesuai waktu FloodWait, lalu ulangi. |
| User ter-ban masih bisa chat bot | Status belum `banned`/`suspended` di panel, atau yang di-ban ID lain. Cek User Terbaru & Audit Log. |


---

## 15. Fase 4 — Mini App + Workspace Tim

Fase 4 menambah dua hal: **Mini App** (dashboard web di dalam Telegram)
dan **workspace tim** (berbagi template automation). Semua fitur tetap
gratis; donasi QRIS tetap satu-satunya monetisasi.

### Skema Fase 4 (sudah termasuk di file all-in-one)

Jalankan (ulang) `supabase/teleku_all_in_one.sql` di SQL Editor Supabase,
lalu restart bot. Skema ini membuat
tabel `workspaces` dan `workspace_members`, menambah kolom
`automations.workspace_id` (nullable, untuk template yang di-share),
index, dan RLS deny untuk client publik — pola yang sama dengan
skema lainnya. Tanpa skema ini, menu Tim dan endpoint workspace di
Mini App akan error.

### Mini App: set WEBAPP_URL (https) + menu button BotFather

Mini App diserve bot sendiri: `GET /app` (halaman), `/app/app.js`,
`/app/style.css`, dan API JSON di `/api/*`. Syarat Telegram: URL harus
**https** publik. Langkahnya:

1. Deploy bot di host dengan domain https (mis. Koyeb/Railway/Fly +
   domain bawaan https-nya, atau reverse proxy + sertifikat sendiri).
2. Set env `WEBAPP_URL=https://domain-kamu/app` lalu restart bot.
   Bila `WEBAPP_URL` kosong, tombol Dashboard disembunyikan dan bot
   tetap jalan normal lewat menu inline. URL non-https ditolak saat
   startup.
3. Di @BotFather: `/mybots` → pilih bot → **Bot Settings → Menu
   Button → Configure menu button**, isi URL yang sama
   (`https://domain-kamu/app`) dan teks tombol, mis. `Dashboard`.
   Setelah itu tombol menu di samping kolom chat membuka Mini App.
   Tombol **📱 Dashboard** di menu utama bot juga muncul otomatis
   bila `WEBAPP_URL` terisi.

Tab Mini App: **Dashboard, Akun, Automation, Aktivitas, Tim**.
Keamanan: setiap request API membawa header `X-Telegram-Init-Data`;
server memverifikasi HMAC-SHA256 `initData` dengan token bot dan
menolak data kedaluwarsa (>24 jam) atau tanda tangan tidak cocok
(401). User banned/suspended menerima 403. API hanya mengembalikan
data milik user yang terautentikasi, akun hanya metadata + nomor penuh
milik sendiri — session/api_hash tidak pernah keluar lewat API.

### Workspace tim: aturan main

Prinsip utama: **akun Telegram tidak pernah dibagi antar user.**
Workspace hanya berbagi **template automation**; siapa pun yang
menjalankan template memakai akun miliknya sendiri (tanpa limit,
sama untuk semua user).

- Buat workspace dari menu **Tim**; pembuat otomatis jadi role
  **owner** dan mendapat **invite code** 10 karakter untuk dibagikan
  ke anggota. Jumlah workspace yang dimiliki dan jumlah member per
  workspace tanpa limit.
- Gabung memakai invite code. Kode salah → ditolak; sudah member →
  tidak dobel.
- Role: **owner** (pembuat), **admin**, **member**. Hanya owner yang
  bisa mengubah role (admin/member). Owner dan admin bisa mengeluarkan
  member; **owner tidak bisa dikeluarkan dan tidak bisa leave**
  workspace-nya sendiri. Member/admin bisa leave kapan saja.
- Member bisa men-share automation **miliknya sendiri** ke workspace;
  automation orang lain tidak bisa di-share. Template bersama hanya
  terlihat oleh member workspace itu — non-member tidak bisa melihat
  daftar member, daftar template, maupun isi template.
- Member yang dikeluarkan atau leave langsung kehilangan akses ke
  template bersama.
- Jalankan automation bersama dari menu Tim: target + loop seperti
  automation biasa, dieksekusi dengan akun aktif penjalan (tanpa limit),
  tercatat sebagai job di Aktivitas penjalan.

### Troubleshooting tambahan Fase 4

| Gejala | Penyebab & solusi |
|---|---|
| Tombol Dashboard tidak muncul | `WEBAPP_URL` belum di-set atau bot belum di-restart setelah env diubah. |
| Bot gagal start, error `WEBAPP_URL` | URL harus diawali `https://` (syarat Telegram Mini App). |
| Mini App terbuka tapi semua tab error 401 | `initData` tidak valid/kedaluwarsa, atau `WEBAPP_URL` menunjuk bot/token yang berbeda. Buka ulang dari tombol menu bot yang benar. |
| Mini App error 403 | Akun kamu berstatus banned/suspended. Hubungi owner bot. |
| Menu Tim error `relation ... does not exist` | Skema belum dijalankan di project yang sama dengan `DATABASE_URL` — jalankan `supabase/teleku_all_in_one.sql`. |
| Invite code ditolak | Kode salah/typo. Minta kode yang benar ke owner workspace. |
| Owner tidak bisa keluar workspace | Memang disengaja: owner harus tetap di workspace-nya. Keluarkan member lain bila tim dibubarkan. |

---

## 16. Fase 5 — 18 Fitur Baru (gratis, tanpa limit)

Semua fitur Fase 5 gratis untuk semua user dan tanpa limit jumlah/harian,
sama seperti fase sebelumnya. Donasi QRIS tetap sukarela; badge Supporter
tidak memberi perbedaan fitur.

### Skema Fase 5 (sudah termasuk di file all-in-one)

Jalankan (ulang) `supabase/teleku_all_in_one.sql` di SQL Editor Supabase,
lalu restart bot. Skema ini menambah tabel
template pesan, grup akun, target favorit, referral, galeri publik +
rating, log aktivitas per akun, token API, fingerprint
login, pengaturan platform, serta kolom pendukung antrean job
(lease/progres) dan donatur publik. RLS deny untuk client publik tetap
berlaku: akses data hanya lewat backend bot. Tanpa skema ini, menu-menu baru
Fase 5 dan endpoint API barunya akan error.

### Fitur untuk user

1. **Health check akun otomatis** — bot memeriksa akun secara berkala,
   memperbarui status aktif/bermasalah, dan hanya memberi notifikasi
   bila status berubah (mis. session mati atau FloodWait), bukan spam
   laporan rutin.
2. **Notifikasi job** — automation/jadwal/kirim yang selesai atau gagal
   mengirim ringkasan hasil ke pemiliknya, jadi tidak perlu menunggu
   di chat.
3. **Template pesan + variabel** — menu Template menyimpan teks dengan
   variabel `{nama}`, `{username}`, `{tanggal}`, `{waktu}`, `{target}`;
   variabel tak dikenal dibiarkan apa adanya. Template bisa dipilih saat
   kirim pesan.
4. **Grup akun** — menu Grup Akun mengelompokkan akun per keperluan;
   kirim/join/automation bisa memakai grup tertentu saja. Menghapus
   grup tidak menghapus akunnya.
5. **Target favorit** — menu Target Favorit menyimpan grup/channel
   tujuan beserta label, bisa dipilih saat kirim/join tanpa ketik ulang.
6. **Referral** — menu Referral memberi kode + link undang
   (`/start ref_KODE`). Kode hanya bisa dipakai sekali per user dan
   tidak bisa memakai kode sendiri; statistik jumlah undangan terlihat
   di menu. Apresiasi bersifat badge/statistik, tanpa beda fitur.
7. **Galeri template publik** — user bisa mempublikasikan automation
   miliknya; user lain melihat daftar galeri (jumlah pemakaian +
   rating), menyalinnya menjadi automation milik sendiri, dan memberi
   rating 1–5 bintang. Menyalin tidak pernah memberi akses ke akun
   pembuatnya.
8. **Halaman donatur + target donasi** — menu Donatur dan tab Donatur
   di Mini App menampilkan hanya donatur yang **opt-in** dan donasinya
   **terverifikasi**, beserta progres target donasi bulanan yang
   diatur owner. Donatur yang tidak opt-in tidak ditampilkan.
9. **Export/import data sendiri** — export file JSON berisi template,
   automation, jadwal, target favorit, grup akun, dan pengaturan
   milik sendiri. Export **tidak pernah** memuat session, api_hash,
   password 2FA, nomor penuh, atau token API. Import memvalidasi bentuk file sebelum
   menulis apa pun.
10. **Statistik grafik** — statistik pemakaian 7 hari (bisa diganti
    rentang) di bot dan grafik batang di Mini App, hanya data sendiri.
11. **Multi-bahasa** — menu Bahasa: Indonesia/English untuk menu
    utama, dashboard, dan bantuan; pilihan tersimpan per user.
12. **Log aktivitas per akun** — riwayat aksi tiap akun (kirim/join/
    automation, target, hasil) untuk melacak akun bermasalah; hanya
    pemilik akun yang bisa melihatnya.
13. **Webhook/API pribadi** — menu API Token membuat token pribadi;
    token ditampilkan saat dibuat dan disimpan **plaintext** di database
    (tanpa enkripsi/hash, sesuai keputusan owner). Token dipakai sebagai header
    `X-API-Token` ke `POST /api/webhook/run` dengan body
    `{"automation_id": "...", "target": "..."}` untuk memicu automation
    milik sendiri dari sistem eksternal; respons berisi `job_id`.
    Token bisa dicabut kapan saja dari menu yang sama. Jaga token
    seperti password: siapa pun yang memegangnya bisa menjalankan
    automation atas nama akunmu.
14. **Antrean job persisten** — job masuk antrean database dengan
    lease dan progres 0–100%; job yang macet (worker mati di tengah)
    otomatis diantrekan ulang, jadi pekerjaan besar tidak hilang saat
    bot restart.
15. **Peringatan login baru** — bila akun terdeteksi dipakai dari
    fingerprint/lokasi baru, pemiliknya menerima alert agar bisa
    memeriksa dan mencabut session bila bukan dirinya.
16. **QRIS dinamis** — nominal donasi disisipkan ke payload QRIS
    (EMVCo) dan CRC dihitung ulang, sehingga nominal tampil otomatis
    di aplikasi pembayaran dan klaim donasi lebih mudah dicocokkan.
    Verifikasi akhir tetap oleh owner di panel admin.

### Fitur untuk owner/admin

17. **Broadcast admin** — dari panel admin, kirim pengumuman ke semua
    user bot dengan konfirmasi dan pengiriman bertahap (tidak
    sekaligus) agar tidak kena limit Telegram.
18. **Mode maintenance + pesan sambutan + target donasi** — owner bisa
    menyalakan maintenance (non-owner ditolak dengan pesan maintenance,
    owner tetap bisa masuk), mengganti pesan sambutan `/start`, dan
    mengatur target donasi bulanan yang tampil di halaman donatur.

### API & Mini App Fase 5

Endpoint baru (auth `X-Telegram-Init-Data` seperti sebelumnya, kecuali
webhook): `GET /api/stats?days=7`, `GET /api/gallery`,
`GET /api/donors`, `GET /api/templates`, `GET /api/favorites`, dan
`POST /api/webhook/run` (auth `X-API-Token`). Mini App mendapat grafik
batang statistik serta tab **Galeri** dan **Donatur**. Semua endpoint
hanya mengembalikan data milik user terautentikasi (galeri/donatur
memang publik sesuai aturan opt-in di atas) dan tidak pernah memuat
session/api_hash/token.

### Troubleshooting tambahan Fase 5

| Gejala | Penyebab & solusi |
|---|---|
| Menu Template/Galeri/API Token error `relation ... does not exist` | Skema belum dijalankan di project yang sama dengan `DATABASE_URL` — jalankan `supabase/teleku_all_in_one.sql`. |
| Semua user ditolak "maintenance" | Mode maintenance masih menyala di panel admin. Matikan dari akun owner. |
| Webhook balas 401 | Header `X-API-Token` salah/sudah dicabut. Buat token baru di menu API Token (token lama tidak bisa dilihat lagi). |
| Nama tidak muncul di halaman donatur | Donasi belum terverifikasi owner, atau opt-in publik belum dinyalakan di menu Donatur. |
| Referral tidak terhitung | Kode dipakai user yang sudah pernah memakai referral, atau kode milik sendiri. Satu user hanya bisa satu kali. |
| Import JSON ditolak | File bukan hasil export TeleKu Pro atau bentuknya rusak; export ulang dari bot lalu import file itu. |

## 17. Multi-Supabase (sharding per user)

Untuk kapasitas besar, data user bisa disebar ke beberapa project
Supabase sekaligus. Satu project tetap cukup untuk mulai; multi-Supabase
dipakai bila satu project mulai penuh (storage/koneksi) atau user sudah
sangat banyak.

### Cara kerja

- Env `DATABASE_URLS` berisi pooler URL tiap project, dipisah koma atau
  baris baru. Bila kosong, bot memakai `DATABASE_URL` tunggal seperti
  biasa (perilaku lama, tidak berubah).
- **Penempatan berbasis kapasitas**: user lama tetap di shard asalnya
  (dicari dari profil yang sudah ada). User **baru** ditempatkan ke
  shard yang masih punya ruang — database pertama yang belum penuh
  di bawah kapasitas per shard. Jadi database yang mau penuh berhenti
  menerima user baru, user baru mengalir ke database yang masih lega.
  Seluruh data satu user tetap tinggal di satu project, tidak menyebar.
- **Kapasitas per shard**: env `DB_CAPACITY_PER_SHARD` (default
  `10000` profil per shard). Bila semua shard penuh, user baru tetap
  diterima di shard paling sedikit isinya — tidak ada user ditolak.
- Di layer aplikasi `owner_id` diberi prefix shard (`s0:`, `s1:`, ...)
  agar routing selalu pasti; prefix ini murni urusan routing, tidak ada
  perubahan untuk user.
- Fitur global tetap jalan lintas shard: statistik admin diagregasi,
  galeri publik & daftar donatur digabung, antrean job & jadwal dicek
  di semua shard, token API dan verifikasi donasi dicari ke semua shard,
  gabung workspace/referral/galeri lintas shard ditangani otomatis.
  Pengaturan platform (maintenance, welcome, target donasi) disimpan
  di shard 0.
- Bila satu shard gagal connect saat startup, bot berhenti dengan error
  yang menyebut nomor shard (tanpa menampilkan DSN/password).

### Setup

1. Buat 2+ project Supabase (region sama agar latensi merata).
2. Di **setiap** project, jalankan satu file yang sama di SQL Editor:
   `supabase/teleku_all_in_one.sql`. Skema tiap shard identik.
3. Ambil **Transaction pooler** URL tiap project, gabungkan ke env:

   ```
   DATABASE_URLS=postgresql://...shard0...,postgresql://...shard1...
   ```

   Urutan URL menentukan nomor shard — jangan ditukar setelah jalan.
4. Restart bot. User baru otomatis ditempatkan ke shard yang masih
   punya ruang (database pertama di bawah kapasitas).

### Menambah database saat mulai penuh

Penempatan kapasitas membuat penambahan project jadi aman:

- **Boleh menambah project baru kapan saja**: buat project, jalankan
  `supabase/teleku_all_in_one.sql`, tambahkan pooler URL-nya di
  **akhir** `DATABASE_URLS`, restart bot. User lama tidak pindah;
  user baru mulai mengalir ke project baru begitu shard lama mendekati
  kapasitas (atau langsung, setelah database sebelumnya mencapai kapasitas).
- **Jangan menukar urutan atau menghapus URL** yang sudah ada: nomor
  shard melekat pada user lama (`owner_id` berprefix `s0:`, `s1:`, …),
  menukar urutan membuat bot mencari user di project yang salah.
- Atur `DB_CAPACITY_PER_SHARD` sesuai ukuran project: project gratis
  Supabase (500 MB) nyaman di kisaran ribuan profil tergantung
  aktivitas; default 10000 adalah titik awal, turunkan bila storage
  lebih dulu penuh daripada jumlah profil.
- Backup tiap shard terpisah (`scripts/backup_supabase.py` per
  `DATABASE_URL` shard) dan catat shard mana backup itu berasal, atau
  pakai backup penuh admin (bagian 19).

### Kapan perlu multi-Supabase?

- Satu project mendekati batas storage (session + log
  aktivitas adalah penyumbang terbesar) atau batas koneksi pooler.
- User aktif sudah ribuan dan query admin mulai berat.
- Belum perlu bila user masih ratusan — satu project lebih sederhana
  dirawat. Nanti bila mulai penuh, tambahkan project baru di akhir
  `DATABASE_URLS` (lihat di atas); user lama tidak terganggu.

## 18. Split Database: User DB x N + Session DB x N (mis. 5+5)

Kapasitas bisa diperbesar lebih jauh dengan memisah dua pool database:
pool **user** untuk data aplikasi dan pool **session** khusus akun
Telegram. Contoh: **5 database user + 5 database session** = 10 project
Supabase, beban tersebar di dua dimensi sekaligus. Jumlah keduanya
bebas, tidak harus sama (mis. 3 user + 8 session bila akun user sangat
banyak, atau sebaliknya).

### Cara kerja

- `USER_DATABASE_URLS`: pooler URL project untuk data user — profiles,
  automation, jadwal, job, workspace, template, donasi, dll.
- `SESSION_DATABASE_URLS`: pooler URL project khusus session — hanya
  tabel `telegram_accounts` (session/api_hash plaintext).
- Routing dua lapis dan independen, keduanya berbasis kapasitas:
  - **User shard**: user lama tetap di shard asalnya; user baru masuk
    user DB pertama yang di bawah
    `DB_CAPACITY_PER_SHARD` (mekanisme bagian 17).
  - **Session shard**: akun pertama seorang user masuk session DB yang
    akunnya di bawah kapasitas; akun berikutnya
    mengikuti shard akun yang sudah ada. Semua akun milik satu user
    tinggal di satu session shard yang sama, terpisah dari tempat
    data usernya.
- Fitur yang menggabungkan keduanya ditangani otomatis: dashboard &
  statistik admin (usage dari user DB + hitungan akun dari session DB),
  daftar user admin (jumlah akun dari session DB), sinyal abuse
  (nomor sama/akun bermasalah dari session DB, pengirim berat dari
  user DB), log per akun (validasi akun di session DB, log di user DB).
- Fallback: bila `USER_DATABASE_URLS` dan `SESSION_DATABASE_URLS`
  keduanya kosong, bot memakai `DATABASE_URLS`/`DATABASE_URL` lama
  (satu pool untuk semua, perilaku bagian 17). Bila hanya satu yang
  diisi, bot menolak start dengan error jelas — keduanya wajib
  berpasangan.
- Bila satu shard gagal connect saat startup, error menyebut pool
  (user/session) + nomor shard, tanpa menampilkan DSN/password.

### Setup contoh 5+5

1. Buat **10 project** Supabase (region sama): 5 untuk user, 5 untuk
   session. Beri nama jelas, mis. `teleku-user-0` … `teleku-user-4`
   dan `teleku-session-0` … `teleku-session-4`.
2. Jalankan file SQL terpisah per pool di SQL Editor:
   - 5 project **user** → `supabase/teleku_user.sql`
     (19 tabel data user, tanpa `telegram_accounts`)
   - 5 project **session** → `supabase/teleku_session.sql`
     (hanya `telegram_accounts`)
   Keduanya idempotent — aman dijalankan ulang untuk update skema.
3. Ambil **Transaction pooler** URL tiap project, isi env
   (pisah koma atau baris baru; urutan menentukan nomor shard):

   ```
   USER_DATABASE_URLS=postgresql://...user0...,postgresql://...user1...,postgresql://...user2...,postgresql://...user3...,postgresql://...user4...
   SESSION_DATABASE_URLS=postgresql://...session0...,postgresql://...session1...,postgresql://...session2...,postgresql://...session3...,postgresql://...session4...
   ```

   Pada mode split, `DATABASE_URL`/`DATABASE_URLS` tidak perlu diisi.
5. Restart bot. User baru ditempatkan ke user DB yang masih punya
   ruang, akun pertamanya ke session DB yang masih punya ruang.

### Menambah database saat mulai penuh

Sama seperti bagian 17, berlaku untuk **kedua pool**:

- Pool user mulai penuh → buat project user baru, jalankan
  `supabase/teleku_user.sql`, tambahkan URL-nya di **akhir**
  `USER_DATABASE_URLS`. User baru mengalir ke sana; user lama tetap.
- Pool session mulai penuh → buat project session baru, jalankan
  `supabase/teleku_session.sql`, tambahkan URL-nya di **akhir**
  `SESSION_DATABASE_URLS`; akun pertama user baru masuk session DB
  baru, akun user lama tidak pindah.
- **Jangan menukar urutan atau menghapus URL** yang sudah ada di kedua
  pool — nomor shard melekat pada data lama.
- `DB_CAPACITY_PER_SHARD` mengatur ambang "penuh" per shard
  (default 10000 profil untuk pool user / akun untuk pool session);
  semua penuh pun user baru tetap diterima di shard paling lega.
- Beralih dari mode lama (satu pool) ke split, atau sebaliknya, pada
  deployment yang sudah punya user memerlukan migrasi data
  (bagian 19), bukan sekadar ganti env.
- **Backup tiap pool terpisah** per shard, atau backup penuh admin
  (bagian 19). Backup berisi session plaintext — simpan terenkripsi
  di luar bot. Restore harus ke pool/shard asal yang sama.

### Kapan perlu split 5+5?

- Session adalah data terbesar & paling sering diakses (tiap kirim/
  join/health-check membaca session); memisahkannya membuat pool
  session bisa diskalakan sendiri tanpa mengganggu data user.
- User sudah ribuan dan akun per user banyak, sehingga satu pool
  (bagian 17) mulai berat di storage/koneksi.
- Belum perlu bila user masih ratusan: satu project, atau multi-
  Supabase satu pool (bagian 17), jauh lebih sederhana. Project baru
  bisa ditambahkan di akhir pool kapan saja saat mulai penuh.

## 19. Migrasi ke Server Lain (Admin)

Panel Admin → 🧳 Migrasi/Backup Server: buat backup penuh (semua user DB +
session DB, mode tunggal/multi/split) jadi satu file JSON ber-checksum,
atau restore dari file (dry-run → ketik `MIGRASI`). CLI:
`python scripts/migrate_server.py export --out backup.json`,
`verify --in backup.json`, `import --in backup.json --dry-run` lalu tanpa
`--dry-run`. Jumlah shard tujuan boleh berbeda (mis. 5+5 → 3+1 atau
tunggal), data di-shard ulang otomatis dan restore idempotent.
**Peringatan keras: file backup berisi session + password 2FA plaintext** — siapa pun
yang memegang file ini bisa memakai semua akun user. Simpan terenkripsi
di luar bot dan jangan pernah dibagikan.
