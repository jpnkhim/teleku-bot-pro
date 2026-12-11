-- =====================================================================
-- TeleKu Pro — SATU FILE DATABASE (all-in-one, idempotent)
-- =====================================================================
-- Jalankan file INI SAJA di SQL Editor SETIAP project Supabase:
--   * mode 1 database        : 1 project
--   * mode multi (DATABASE_URLS)          : semua project
--   * mode split (USER_/SESSION_DATABASE_URLS): JANGAN pakai file ini —
--     project USER jalankan supabase/teleku_user.sql, project SESSION
--     jalankan supabase/teleku_session.sql.
-- Isi = gabungan migration 001-005 + session_001 (termasuk password_2fa).
-- File migration lama di supabase/migrations/ tetap ada sebagai arsip;
-- untuk setup baru cukup file ini.
--
-- IDEMPOTENT: aman dijalankan ulang di project yang sama (create if not
-- exists / add column if not exists / drop policy if exists). Menjalankan
-- ulang juga cara menerapkan kolom baru ke database lama.
--
-- Catatan desain agar satu file cocok untuk kedua pool:
--   * telegram_accounts.owner_id & group_id TANPA foreign key — di mode
--     split profil/grup tinggal di user DB sedangkan akun di session DB.
--   * account_activity_logs tanpa FK — log di user DB, akun di session DB.
--   Kepemilikan tetap dijaga aplikasi (semua query filter owner_id) +
--   RLS deny publik di semua tabel sebagai lapis kedua.
--   * Mode split punya file terpisah per pool (teleku_user.sql /
--     teleku_session.sql) agar tiap project hanya berisi tabelnya.
--
-- TANPA ENKRIPSI: session/api_hash/password_2fa/token plaintext.
-- Siapa pun yang mengakses database ini bisa memakai semua akun.
-- =====================================================================

-- TeleKu Pro Fase 1 — skema Supabase (semua fitur gratis, donasi QRIS).
-- Tanpa tabel plan/subscription: tidak ada paywall.
-- Akses data hanya dari backend bot (koneksi Postgres langsung / service
-- role yang melewati RLS). RLS diaktifkan + policy deny untuk anon dan
-- authenticated sebagai lapis kedua: client publik tidak bisa membaca
-- apa pun, termasuk session plaintext.


-- ---------------------------------------------------------------- profiles
create table if not exists profiles (
    id               uuid primary key default gen_random_uuid(),
    telegram_user_id bigint not null unique,
    first_name       text,
    username         text,
    status           text not null default 'active'
                     check (status in ('active', 'suspended', 'banned', 'deleted')),
    is_supporter     boolean not null default false,
    created_at       timestamptz not null default now(),
    updated_at       timestamptz not null default now()
);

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

-- ------------------------------------------------------------ user_settings
create table if not exists user_settings (
    owner_id   uuid primary key references profiles (id) on delete cascade,
    settings   jsonb not null default '{}'::jsonb,
    updated_at timestamptz not null default now()
);

-- -------------------------------------------------------------- usage_daily
-- Counter pemakaian harian (UTC) untuk statistik; tanpa limit user.
create table if not exists usage_daily (
    owner_id uuid not null references profiles (id) on delete cascade,
    metric   text not null,
    day      date not null,
    amount   bigint not null default 0 check (amount >= 0),
    primary key (owner_id, metric, day)
);

-- ---------------------------------------------------------------- donations
create table if not exists donations (
    id               uuid primary key default gen_random_uuid(),
    owner_id         uuid references profiles (id) on delete set null,
    telegram_user_id bigint,
    amount_idr       bigint not null check (amount_idr > 0),
    status           text not null default 'claimed'
                     check (status in ('claimed', 'verified', 'rejected')),
    is_anonymous     boolean not null default false,
    note             text,
    verified_by      bigint,
    verified_at      timestamptz,
    created_at       timestamptz not null default now()
);
create index if not exists idx_donations_status_created
    on donations (status, created_at);
create index if not exists idx_donations_owner
    on donations (owner_id, created_at);

-- ------------------------------------------------------------ activity_logs
create table if not exists activity_logs (
    id         uuid primary key default gen_random_uuid(),
    owner_id   uuid references profiles (id) on delete set null,
    action     text not null,
    detail     jsonb not null default '{}'::jsonb,
    created_at timestamptz not null default now()
);
create index if not exists idx_activity_logs_owner_created
    on activity_logs (owner_id, created_at desc);

-- ---------------------------------------------------------------------- RLS
-- Deny-all untuk anon & authenticated di semua tabel. Backend memakai
-- koneksi langsung/service role (bypass RLS) dan WAJIB filter owner_id.
do $$
declare
    t text;
begin
    foreach t in array array[
        'profiles', 'telegram_accounts', 'user_settings',
        'usage_daily', 'donations', 'activity_logs'
    ] loop
        execute format('alter table %I enable row level security', t);
        execute format('revoke all on table %I from anon, authenticated', t);
        execute format('drop policy if exists deny_public on %I', t);
        execute format(
            'create policy deny_public on %I for all to anon, authenticated '
            'using (false) with check (false)', t);
    end loop;
end $$;

-- TeleKu Pro Fase 2 — automation, jadwal, job (semua fitur gratis).
-- Semua tabel milik owner (profiles.id);
-- backend wajib filter owner_id, RLS deny publik sebagai lapis kedua.


-- --------------------------------------------------------------- automations
create table if not exists automations (
    id         uuid primary key default gen_random_uuid(),
    owner_id   uuid not null references profiles (id) on delete cascade,
    name       text not null check (length(trim(name)) > 0),
    steps      jsonb not null check (
                   jsonb_typeof(steps) = 'array'
                   and jsonb_array_length(steps) between 1 and 50),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    unique (id, owner_id)
);
create index if not exists idx_automations_owner
    on automations (owner_id, created_at);

-- ----------------------------------------------------------------- schedules
-- Composite FK (automation_id, owner_id): jadwal secara fisik tidak bisa
-- menunjuk automation milik user lain. Hapus automation -> jadwal ikut hapus.
create table if not exists schedules (
    id            uuid primary key default gen_random_uuid(),
    owner_id      uuid not null references profiles (id) on delete cascade,
    automation_id uuid not null,
    mode          text not null check (mode in ('daily', 'interval')),
    value         text not null,
    target        text not null check (length(trim(target)) > 0),
    timezone      text not null default 'Asia/Jakarta',
    enabled       boolean not null default true,
    next_run_at   timestamptz not null,
    last_run_at   timestamptz,
    created_at    timestamptz not null default now(),
    updated_at    timestamptz not null default now(),
    foreign key (automation_id, owner_id)
        references automations (id, owner_id) on delete cascade
);
create index if not exists idx_schedules_owner
    on schedules (owner_id, created_at);
create index if not exists idx_schedules_due
    on schedules (next_run_at) where enabled = true;

-- ---------------------------------------------------------------------- jobs
create table if not exists jobs (
    id          uuid primary key default gen_random_uuid(),
    owner_id    uuid not null references profiles (id) on delete cascade,
    kind        text not null check (length(trim(kind)) > 0),
    payload     jsonb not null default '{}'::jsonb
                check (jsonb_typeof(payload) = 'object'),
    status      text not null default 'queued'
                check (status in ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    result      text,
    created_at  timestamptz not null default now(),
    finished_at timestamptz
);
create index if not exists idx_jobs_owner_created
    on jobs (owner_id, created_at desc);
create index if not exists idx_jobs_owner_status
    on jobs (owner_id, status);

-- ---------------------------------------------------------------------- RLS
do $$
declare
    t text;
begin
    foreach t in array array['automations', 'schedules', 'jobs'] loop
        execute format('alter table %I enable row level security', t);
        execute format('revoke all on table %I from anon, authenticated', t);
        execute format('drop policy if exists deny_public on %I', t);
        execute format(
            'create policy deny_public on %I for all to anon, authenticated '
            'using (false) with check (false)', t);
    end loop;
end $$;

-- TeleKu Pro Fase 3 — audit log admin (semua fitur tetap gratis).
-- Admin hanya melihat metadata agregat;
-- session/api_hash user lain tidak pernah diekspos lewat panel admin.


-- --------------------------------------------------------------- audit_logs
-- Setiap aksi admin (ban/unban, verifikasi donasi, dll.) tercatat di sini.
-- target/detail teks bebas yang dipotong di aplikasi; jangan simpan secret.
create table if not exists audit_logs (
    id                uuid primary key default gen_random_uuid(),
    actor_telegram_id bigint not null,
    action            text not null check (length(trim(action)) > 0),
    target            text not null default '',
    detail            text not null default '',
    created_at        timestamptz not null default now()
);
create index if not exists idx_audit_logs_created
    on audit_logs (created_at desc);
create index if not exists idx_audit_logs_actor_created
    on audit_logs (actor_telegram_id, created_at desc);
create index if not exists idx_audit_logs_action_created
    on audit_logs (action, created_at desc);

-- Index pendukung query admin/abuse Fase 3 (agregat, bukan secret).
create index if not exists idx_profiles_status
    on profiles (status);
create index if not exists idx_profiles_created
    on profiles (created_at desc);
create index if not exists idx_telegram_accounts_phone_hash
    on telegram_accounts (phone_hash);
create index if not exists idx_usage_daily_metric_day_amount
    on usage_daily (metric, day, amount desc);
create index if not exists idx_jobs_created_status
    on jobs (created_at desc, status);

-- ---------------------------------------------------------------------- RLS
do $$
declare
    t text;
begin
    foreach t in array array['audit_logs'] loop
        execute format('alter table %I enable row level security', t);
        execute format('revoke all on table %I from anon, authenticated', t);
        execute format('drop policy if exists deny_public on %I', t);
        execute format(
            'create policy deny_public on %I for all to anon, authenticated '
            'using (false) with check (false)', t);
    end loop;
end $$;

-- TeleKu Pro Fase 4 — workspace tim + Mini App (semua fitur tetap gratis).
-- Jalankan setelah 003_fase3.sql. Workspace hanya berbagi template
-- automation; akun Telegram tidak pernah dibagi antar user. Menjalankan
-- template bersama memakai akun + kuota fair-use penjalan sendiri.
-- Backend wajib cek membership/role; RLS deny publik sebagai lapis kedua.


-- --------------------------------------------------------------- workspaces
create table if not exists workspaces (
    id          uuid primary key default gen_random_uuid(),
    owner_id    uuid not null references profiles (id) on delete cascade,
    name        text not null check (length(trim(name)) > 0),
    invite_code text not null unique
                check (invite_code ~ '^[A-Za-z0-9]{10}$'),
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now()
);
create index if not exists idx_workspaces_owner
    on workspaces (owner_id, created_at);

-- -------------------------------------------------------- workspace_members
create table if not exists workspace_members (
    workspace_id uuid not null references workspaces (id) on delete cascade,
    profile_id   uuid not null references profiles (id) on delete cascade,
    role         text not null default 'member'
                 check (role in ('owner', 'admin', 'member')),
    created_at   timestamptz not null default now(),
    primary key (workspace_id, profile_id)
);
create index if not exists idx_workspace_members_profile
    on workspace_members (profile_id, created_at);
create index if not exists idx_workspace_members_workspace_role
    on workspace_members (workspace_id, role);

-- ------------------------------------------------- automation dibagikan tim
-- workspace_id nullable: automation pribadi tidak ter-share. Hapus
-- workspace -> automation kembali pribadi (set null), bukan ikut terhapus.
alter table automations
    add column if not exists workspace_id uuid
    references workspaces (id) on delete set null;
create index if not exists idx_automations_workspace
    on automations (workspace_id, created_at)
    where workspace_id is not null;

-- ---------------------------------------------------------------------- RLS
do $$
declare
    t text;
begin
    foreach t in array array['workspaces', 'workspace_members'] loop
        execute format('alter table %I enable row level security', t);
        execute format('revoke all on table %I from anon, authenticated', t);
        execute format('drop policy if exists deny_public on %I', t);
        execute format(
            'create policy deny_public on %I for all to anon, authenticated '
            'using (false) with check (false)', t);
    end loop;
end $$;

-- TeleKu Pro Fase 5 — template, grup akun, target favorit, referral,
-- galeri publik, donatur publik, platform settings, log per akun,
-- API token (plaintext), antrean job persisten, login fingerprint.
-- Semua fitur gratis tanpa limit user. -- Backend wajib filter owner_id; RLS deny publik sebagai lapis kedua.


-- ------------------------------------------------------------ profiles ext
alter table profiles
    add column if not exists referral_code text unique
        check (referral_code is null or referral_code ~ '^[A-Z0-9]{8}$'),
    add column if not exists referred_by uuid
        references profiles (id) on delete set null,
    add column if not exists donor_public boolean not null default false;
create index if not exists idx_profiles_referred_by
    on profiles (referred_by) where referred_by is not null;

-- --------------------------------------------------------- message_templates
create table if not exists message_templates (
    id         uuid primary key default gen_random_uuid(),
    owner_id   uuid not null references profiles (id) on delete cascade,
    name       text not null check (length(trim(name)) > 0),
    body       text not null check (length(trim(body)) > 0),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);
create index if not exists idx_message_templates_owner
    on message_templates (owner_id, created_at);

-- ------------------------------------------------------------ account_groups
create table if not exists account_groups (
    id         uuid primary key default gen_random_uuid(),
    owner_id   uuid not null references profiles (id) on delete cascade,
    name       text not null check (length(trim(name)) > 0),
    created_at timestamptz not null default now(),
    unique (id, owner_id)
);
create index if not exists idx_account_groups_owner
    on account_groups (owner_id, created_at);

-- group_id tanpa FK: grup tinggal di user DB, akun bisa di session DB.
-- Kepemilikan grup divalidasi aplikasi (owner-scoped).
create unique index if not exists idx_telegram_accounts_id_owner
    on telegram_accounts (id, owner_id);
alter table telegram_accounts
    add column if not exists group_id uuid;
create index if not exists idx_telegram_accounts_group
    on telegram_accounts (group_id) where group_id is not null;

-- ---------------------------------------------------------- favorite_targets
create table if not exists favorite_targets (
    id         uuid primary key default gen_random_uuid(),
    owner_id   uuid not null references profiles (id) on delete cascade,
    target     text not null check (length(trim(target)) > 0),
    label      text not null default '',
    created_at timestamptz not null default now(),
    unique (owner_id, target)
);
create index if not exists idx_favorite_targets_owner
    on favorite_targets (owner_id, created_at);

-- ------------------------------------------------------------- galeri publik
alter table automations
    add column if not exists is_public boolean not null default false,
    add column if not exists public_uses integer not null default 0
        check (public_uses >= 0);
create index if not exists idx_automations_public
    on automations (is_public, public_uses desc) where is_public = true;

create table if not exists automation_ratings (
    automation_id uuid not null references automations (id) on delete cascade,
    profile_id    uuid not null references profiles (id) on delete cascade,
    stars         integer not null check (stars between 1 and 5),
    created_at    timestamptz not null default now(),
    updated_at    timestamptz not null default now(),
    primary key (automation_id, profile_id)
);

-- ---------------------------------------------------------- platform_settings
-- maintenance_mode, welcome_message, donation_target_idr, dll (admin).
create table if not exists platform_settings (
    key        text primary key check (length(trim(key)) > 0),
    value      jsonb not null default 'null'::jsonb,
    updated_at timestamptz not null default now()
);

-- ------------------------------------------------------- account_activity_logs
create table if not exists account_activity_logs (
    id         uuid primary key default gen_random_uuid(),
    owner_id   uuid not null,
    account_id uuid not null,
    action     text not null check (length(trim(action)) > 0),
    target     text not null default '',
    result     text not null default '',
    created_at timestamptz not null default now()
);
create index if not exists idx_account_activity_owner_created
    on account_activity_logs (owner_id, created_at desc);
create index if not exists idx_account_activity_account_created
    on account_activity_logs (account_id, created_at desc);

-- ---------------------------------------------------------------- api_tokens
-- TANPA ENKRIPSI: token disimpan plaintext apa adanya di kolom token_hash
-- (nama kolom lama dipertahankan). Akses database = akses semua token.
create table if not exists api_tokens (
    id           uuid primary key default gen_random_uuid(),
    owner_id     uuid not null references profiles (id) on delete cascade,
    name         text not null default '',
    token_hash   text not null unique,  -- plaintext token (bukan hash)
    created_at   timestamptz not null default now(),
    last_used_at timestamptz,
    revoked_at   timestamptz
);
create index if not exists idx_api_tokens_owner
    on api_tokens (owner_id, created_at) where revoked_at is null;

-- ------------------------------------------------------------ antrean job
alter table jobs
    add column if not exists progress integer not null default 0
        check (progress between 0 and 100),
    add column if not exists worker_id text,
    add column if not exists claimed_at timestamptz;
create index if not exists idx_jobs_queue
    on jobs (created_at) where status = 'queued';
create index if not exists idx_jobs_running_claimed
    on jobs (claimed_at) where status = 'running';

-- ---------------------------------------------------------- login_fingerprints
-- Fingerprint disimpan apa adanya di kolom fingerprint_hash (nama lama).
create table if not exists login_fingerprints (
    owner_id         uuid not null references profiles (id) on delete cascade,
    fingerprint_hash text not null,  -- fingerprint mentah (bukan hash)
    first_seen_at    timestamptz not null default now(),
    last_seen_at     timestamptz not null default now(),
    primary key (owner_id, fingerprint_hash)
);

-- ---------------------------------------------------------------------- RLS
do $$
declare
    t text;
begin
    foreach t in array array[
        'message_templates', 'account_groups', 'favorite_targets',
        'automation_ratings', 'platform_settings', 'account_activity_logs',
        'api_tokens', 'login_fingerprints'
    ] loop
        execute format('alter table %I enable row level security', t);
        execute format('revoke all on table %I from anon, authenticated', t);
        execute format('drop policy if exists deny_public on %I', t);
        execute format(
            'create policy deny_public on %I for all to anon, authenticated '
            'using (false) with check (false)', t);
    end loop;
end $$;
