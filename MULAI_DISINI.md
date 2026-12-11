# TeleKu Pro — Tinggal Jalankan

## 1. Setup + install dependency (sekali saja, otomatis)
Dependency terinstall otomatis saat pertama kali menjalankan launcher.
Alternatif manual: isi `env-template.txt` lalu simpan sebagai `.env`
(SQL tetap perlu dipasang lewat wizard atau SQL Editor Supabase).
Windows: klik dua kali `jalankan.bat`
Linux/Mac: `./jalankan.sh`

Setup akan menanyakan token bot, ID Telegram kamu, mode database
(1=tunggal, 2=multi, 3=split user+session), dan URL pooler Supabase
tiap project (Connect > Transaction pooler, port 6543).
SQL terpasang otomatis ke semua database dan file `.env` ditulis
otomatis. Password tidak tampil di layar saat diketik.

## 3. Jalankan
Klik dua kali `jalankan.bat` / `./jalankan.sh`, atau:
```
python main_pro.py
```
Lalu chat bot kamu `/start`.

## Catatan
- Jalankan hanya 1 instance.
- Urutan URL database jangan ditukar/dihapus setelah ada user;
  database baru ditambah di akhir daftar lalu setup ulang.
- Semua fitur gratis, donasi QRIS, tanpa limit.
- Session/API hash/password 2FA plaintext di database session:
  jaga file .env dan akses Supabase seketat mungkin.
