-- =====================================================================
-- 05 - Persiapan web master data lokasi (10 Desember 2026)
-- Jalankan sekali di Supabase SQL Editor, setelah 01 sampai 04.
-- Aman dijalankan ulang.
--
-- Isi:
--   1. Tabel admin_master  : akun yang boleh mengubah master lokasi
--   2. Fungsi is_admin()   : dipakai aturan RLS
--   3. Jejak perubahan     : kolom diubah_pada dan diubah_oleh + trigger
--   4. Aturan akses        : admin boleh lihat, tambah, ubah (tanpa hapus)
--   5. Tabel log_upload    : catatan setiap upload Excel dari web
--
-- Pipeline (user postgres) dan Power BI (powerbi_reader) tidak terpengaruh.
-- =====================================================================

-- ---------------------------------------------------------------------
-- 1. Daftar admin
-- ---------------------------------------------------------------------
create table if not exists public.admin_master (
  user_id      uuid primary key references auth.users (id) on delete cascade,
  email        text not null,
  dibuat_pada  timestamptz not null default now()
);

alter table public.admin_master enable row level security;
revoke all on public.admin_master from anon, authenticated;

-- ---------------------------------------------------------------------
-- 2. Fungsi pengecekan admin
--    security definer: fungsi boleh membaca admin_master walaupun
--    pengguna web sendiri tidak punya izin ke tabel itu.
-- ---------------------------------------------------------------------
create or replace function public.is_admin()
returns boolean
language sql
stable
security definer
set search_path = public
as $$
  select exists (
    select 1 from public.admin_master where user_id = auth.uid()
  );
$$;

revoke all on function public.is_admin() from public, anon;
grant execute on function public.is_admin() to authenticated;

-- ---------------------------------------------------------------------
-- 3. Jejak perubahan di master_lokasi
-- ---------------------------------------------------------------------
alter table public.master_lokasi
  add column if not exists diubah_pada timestamptz not null default now(),
  add column if not exists diubah_oleh text;

create or replace function public.tandai_perubahan_lokasi()
returns trigger
language plpgsql
set search_path = public
as $$
begin
  new.diubah_pada := now();
  new.diubah_oleh := coalesce(auth.jwt() ->> 'email', current_user);
  return new;
end;
$$;

drop trigger if exists trg_tandai_perubahan_lokasi on public.master_lokasi;
create trigger trg_tandai_perubahan_lokasi
  before insert or update on public.master_lokasi
  for each row execute function public.tandai_perubahan_lokasi();

-- ---------------------------------------------------------------------
-- 4. Aturan akses master_lokasi untuk web
--    Tidak ada izin hapus: lokasi dinonaktifkan dengan aktif = false.
-- ---------------------------------------------------------------------
revoke all on public.master_lokasi from anon;
revoke all on public.master_lokasi from authenticated;
grant select, insert, update on public.master_lokasi to authenticated;

do $$
declare
  seq text := pg_get_serial_sequence('public.master_lokasi', 'id');
begin
  if seq is not null then
    execute format('grant usage, select on sequence %s to authenticated', seq);
  end if;
end;
$$;

drop policy if exists admin_lihat_lokasi on public.master_lokasi;
create policy admin_lihat_lokasi on public.master_lokasi
  for select to authenticated
  using (public.is_admin());

drop policy if exists admin_tambah_lokasi on public.master_lokasi;
create policy admin_tambah_lokasi on public.master_lokasi
  for insert to authenticated
  with check (public.is_admin());

drop policy if exists admin_ubah_lokasi on public.master_lokasi;
create policy admin_ubah_lokasi on public.master_lokasi
  for update to authenticated
  using (public.is_admin())
  with check (public.is_admin());

-- ---------------------------------------------------------------------
-- 5. Log upload dari web
-- ---------------------------------------------------------------------
create table if not exists public.log_upload (
  id             bigint generated always as identity primary key,
  waktu          timestamptz not null default now(),
  user_id        uuid not null default auth.uid(),
  email          text default (auth.jwt() ->> 'email'),
  nama_file      text,
  jumlah_baru    int not null default 0,
  jumlah_ubah    int not null default 0,
  jumlah_tolak   int not null default 0,
  catatan        text
);

alter table public.log_upload enable row level security;
revoke all on public.log_upload from anon, authenticated;
grant select, insert on public.log_upload to authenticated;

do $$
declare
  seq text := pg_get_serial_sequence('public.log_upload', 'id');
begin
  if seq is not null then
    execute format('grant usage, select on sequence %s to authenticated', seq);
  end if;
end;
$$;

drop policy if exists admin_lihat_log on public.log_upload;
create policy admin_lihat_log on public.log_upload
  for select to authenticated
  using (public.is_admin());

drop policy if exists admin_tulis_log on public.log_upload;
create policy admin_tulis_log on public.log_upload
  for insert to authenticated
  with check (public.is_admin() and user_id = auth.uid());

-- ---------------------------------------------------------------------
-- Pengecekan (hasilnya tampil di bawah editor)
-- ---------------------------------------------------------------------
select tablename, policyname, cmd, roles
from pg_policies
where schemaname = 'public'
  and tablename in ('master_lokasi', 'log_upload', 'admin_master')
order by tablename, policyname;
