-- =====================================================================
-- TeleKu Pro — DATABASE SESSION (mode split, idempotent)
-- =====================================================================
-- Jalankan file ini di SQL Editor SETIAP project SESSION pada mode
-- split (SESSION_DATABASE_URLS). Project USER memakai file terpisah:
-- supabase/teleku_user.sql. Mode 1 database / multi (DATABASE_URLS)
-- memakai supabase/teleku_all_in_one.sql, BUKAN file ini.
--
-- Isi: HANYA tabel telegram_accounts (akun Telegram milik user)
-- lengkap dengan index + RLS deny anon/authenticated. owner_id dan
-- group_id tanpa foreign key karena profil/grup tinggal di database
-- user; kepemilikan dijaga aplikasi (semua query filter owner_id).
--
-- IDEMPOTENT: aman dijalankan ulang di project yang sama, termasuk
-- untuk menerapkan kolom baru (mis. password_2fa) ke database lama.
--
-- ⚠️ PERINGATAN PLAINTEXT: session, api_hash, password_2fa, dan nomor
-- telepon disimpan plaintext TANPA enkripsi. Siapa pun yang mengakses
-- database ini bisa memakai SEMUA akun, termasuk melewati 2FA.
-- Jaga password Supabase seketat mungkin + aktifkan 2FA.
-- =====================================================================

-- -------------------------------------------------------- telegram_accounts
-- TANPA ENKRIPSI: session/api_hash/password_2fa disimpan plaintext apa
-- adanya (session/api_hash di kolom *_ciphertext, nama kolom lama).
-- phone_masked = nomor penuh, phone_hash = nomor ternormalisasi untuk
-- dedup per owner. Siapa pun yang mengakses database ini bisa memakai
-- semua akun, termasuk melewati 2FA.
create table if not exists telegram_accounts (
    id                    uuid primary key default gen_random_uuid(),
    owner_id              uuid not null,
    group_id              uuid,
    name                  text not null default '',
    username              text,
    phone_masked          text not null,
    phone_hash            text not null,
    api_id                bigint not null,
    session_ciphertext    text not null,
    api_hash_ciphertext   text not null,
    password_2fa          text,
    key_version           integer not null default 1,
    status                text not null default 'aktif',
    created_at            timestamptz not null default now(),
    updated_at            timestamptz not null default now(),
    unique (owner_id, phone_hash),
    unique (id, owner_id)
);
-- Untuk database lama yang sudah menjalankan migration ini sebelum
-- kolom password_2fa ada (idempotent saat migration dijalankan ulang).
alter table telegram_accounts add column if not exists password_2fa text;
alter table telegram_accounts add column if not exists group_id uuid;
create index if not exists idx_telegram_accounts_owner
    on telegram_accounts (owner_id, created_at);
create index if not exists idx_telegram_accounts_owner_status
    on telegram_accounts (owner_id, status);

-- Index pendukung query admin/abuse + grup akun.
create index if not exists idx_telegram_accounts_phone_hash
    on telegram_accounts (phone_hash);
create unique index if not exists idx_telegram_accounts_id_owner
    on telegram_accounts (id, owner_id);
create index if not exists idx_telegram_accounts_group
    on telegram_accounts (group_id) where group_id is not null;

-- ---------------------------------------------------------------------- RLS
-- Deny-all untuk anon & authenticated. Backend memakai koneksi
-- langsung/service role (bypass RLS) dan WAJIB filter owner_id.
do $$
declare
    t text;
begin
    foreach t in array array['telegram_accounts'] loop
        execute format('alter table %I enable row level security', t);
        execute format('revoke all on table %I from anon, authenticated', t);
        execute format('drop policy if exists deny_public on %I', t);
        execute format(
            'create policy deny_public on %I for all to anon, authenticated '
            'using (false) with check (false)', t);
    end loop;
end $$;
