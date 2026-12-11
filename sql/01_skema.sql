-- =====================================================================
-- Skema database dashboard armada Indako (GoLacak -> Supabase -> Power BI)
-- Jalankan SEKALI di Supabase: SQL Editor -> tempel seluruh isi file -> Run.
-- Aman dijalankan ulang (memakai IF NOT EXISTS / CREATE OR REPLACE).
--
-- Lapisan:
--   1. Tabel isian pipeline : perangkat, status_terkini, pemberhentian,
--                             alarm, jarak_harian, perjalanan, sync_state
--   2. Tabel isian manusia  : master_lokasi, pengaturan, kode_alarm
--   3. View untuk Power BI  : v_kendaraan, v_status_terkini, v_pemberhentian,
--                             v_perjalanan, v_jarak_harian, v_alarm
--
-- Semua waktu disimpan sebagai timestamptz (UTC). View mengubahnya ke WIB.
-- =====================================================================

-- ---------------------------------------------------------------------
-- Fungsi bantu: jarak dua koordinat dalam meter (haversine)
-- ---------------------------------------------------------------------
create or replace function public.jarak_m(lat1 double precision, lng1 double precision,
                                          lat2 double precision, lng2 double precision)
returns double precision
language sql immutable parallel safe
as $$
  select 6371000 * 2 * asin(sqrt(
           power(sin(radians(lat2 - lat1) / 2), 2) +
           cos(radians(lat1)) * cos(radians(lat2)) * power(sin(radians(lng2 - lng1) / 2), 2)
         ))
$$;

-- ---------------------------------------------------------------------
-- 1. Tabel yang diisi pipeline
-- ---------------------------------------------------------------------
create table if not exists public.perangkat (
  imei            text primary key,
  nama_perangkat  text not null,          -- deviceName di GoLacak, mis. "BK 8235 FB - CABUT SERVICE"
  plat            text not null,          -- plat bersih, mis. "BK 8235 FB"
  akun            text,                   -- indakobaru / indako2
  account_id      bigint,
  tipe_alat       text,                   -- GT06N dst.
  merek           text,                   -- carBrand
  jenis_kendaraan text,                   -- carSeries
  aktif           boolean not null default true,  -- false bila nama mengandung CABUT / dilepas
  diperbarui      timestamptz not null default now()
);

create table if not exists public.status_terkini (
  imei          text primary key references public.perangkat(imei) on delete cascade,
  status_kode   int,                      -- 0 diam, 1 jalan, 10 offline (kode GoLacak)
  acc_hidup     boolean,
  kecepatan     int,                      -- km/j
  lat           double precision,
  lng           double precision,
  waktu_gps     timestamptz,
  waktu_sinyal  timestamptz,              -- heartbeat terakhir alat
  alamat        text,
  diperbarui    timestamptz not null default now()
);

create table if not exists public.pemberhentian (
  imei        text not null references public.perangkat(imei) on delete cascade,
  mulai       timestamptz not null,
  selesai     timestamptz not null,
  lat         double precision not null,
  lng         double precision not null,
  berlangsung boolean not null default false,   -- true bila kendaraan masih berhenti saat sinkron terakhir
  alamat      text,                              -- diisi reverse geocoding (opsional)
  primary key (imei, mulai)
);
create index if not exists pemberhentian_selesai_idx on public.pemberhentian (imei, selesai);

create table if not exists public.alarm (
  alarm_id      bigint primary key,          -- deviceAlarmId
  imei          text not null references public.perangkat(imei) on delete cascade,
  waktu         timestamptz not null,
  kode          text not null,               -- ACCON, ACCOFF, STAYTIMEOUT, ...
  tipe          int,
  lat           double precision,
  lng           double precision,
  kecepatan     int,
  jenis_posisi  text                         -- GPS / LBS
);
create index if not exists alarm_imei_waktu_idx on public.alarm (imei, waktu);

create table if not exists public.jarak_harian (
  imei        text not null references public.perangkat(imei) on delete cascade,
  tanggal     date not null,               -- tanggal WIB
  km          numeric(10,2) not null,
  menit_jalan int not null,
  diperbarui  timestamptz not null default now(),
  primary key (imei, tanggal)
);

create table if not exists public.perjalanan (
  imei              text not null references public.perangkat(imei) on delete cascade,
  berangkat         timestamptz not null,   -- akhir pemberhentian di gudang
  kembali           timestamptz,            -- awal pemberhentian berikutnya di gudang; null = belum kembali
  gudang            text,
  km                numeric(10,2),
  menit_jalan       int,
  menit_luar_jam    int not null default 0, -- menit perjalanan di luar jam operasional
  primary key (imei, berangkat)
);

create table if not exists public.sync_state (
  kunci     text primary key,
  nilai     text,
  diperbarui timestamptz not null default now()
);

-- ---------------------------------------------------------------------
-- 2. Tabel yang diisi manusia
-- ---------------------------------------------------------------------
create table if not exists public.master_lokasi (
  id        bigint generated always as identity primary key,
  nama      text not null,
  jenis     text not null check (jenis in ('gudang', 'dealer', 'titik bongkar', 'lainnya')),
  alamat    text,
  lat       double precision not null check (lat between -90 and 90),
  lng       double precision not null check (lng between -180 and 180),
  radius_m  int not null default 150 check (radius_m between 20 and 5000),
  cabang    text,
  aktif     boolean not null default true
);

-- Satu baris saja. Ubah nilainya lewat Table Editor bila aturan berubah.
create table if not exists public.pengaturan (
  id                  int primary key default 1 check (id = 1),
  durasi_min_menit    int  not null default 10,      -- pemberhentian yang dilaporkan
  jam_mulai           time not null default '08:00',
  jam_selesai         time not null default '17:00',
  hari_kerja          int[] not null default '{1,2,3,4,5}', -- ISO: 1 = Senin ... 7 = Minggu
  offline_menit       int  not null default 120,             -- tanpa sinyal selama ini = offline
  min_km_perjalanan   numeric not null default 1.0           -- perjalanan selesai < ini km diabaikan (geser parkir)
);
alter table public.pengaturan add column if not exists min_km_perjalanan numeric not null default 1.0;
insert into public.pengaturan (id) values (1) on conflict (id) do nothing;

-- Terjemahan kode alarm. Kode yang belum ada di sini tetap muncul di v_alarm
-- dengan nama = kodenya dan dianggap penting, supaya tidak terlewat.
create table if not exists public.kode_alarm (
  kode    text primary key,
  nama    text not null,
  penting boolean not null default true
);
insert into public.kode_alarm (kode, nama, penting) values
  ('ACCON',       'Mesin hidup',            false),
  ('ACCOFF',      'Mesin mati',             false),
  ('STAYTIMEOUT', 'Berhenti terlalu lama',  false)
on conflict (kode) do nothing;

-- ---------------------------------------------------------------------
-- 3. View untuk Power BI (semua waktu dalam WIB, tanpa zona)
-- ---------------------------------------------------------------------
create or replace view public.v_kendaraan with (security_invoker = on) as
select p.imei,
       p.plat,
       p.nama_perangkat,
       p.akun,
       p.merek,
       p.jenis_kendaraan,
       p.tipe_alat
from public.perangkat p
where p.aktif;

create or replace view public.v_status_terkini with (security_invoker = on) as
select p.imei,
       p.plat,
       p.akun,
       case
         when s.status_kode = 10
           or now() - coalesce(s.waktu_sinyal, s.waktu_gps) > make_interval(mins => cfg.offline_menit)
                                 then 'Offline'
         when s.status_kode = 1  then 'Jalan'
         when g.id is not null   then 'Diam di gudang'
         else 'Diam di luar gudang'
       end                                         as status,
       s.acc_hidup,
       s.kecepatan,
       s.lat,
       s.lng,
       s.alamat,
       s.waktu_gps at time zone 'Asia/Jakarta'     as waktu_gps,
       round(extract(epoch from (now() - s.waktu_gps)) / 60)::int as menit_sejak_gps,
       s.diperbarui at time zone 'Asia/Jakarta'    as diperbarui
from public.perangkat p
join public.status_terkini s using (imei)
cross join (select offline_menit from public.pengaturan where id = 1) cfg
left join lateral (
  select ml.id from public.master_lokasi ml
  where ml.aktif and ml.jenis = 'gudang'
    and public.jarak_m(s.lat, s.lng, ml.lat, ml.lng) <= ml.radius_m
  limit 1
) g on true
where p.aktif;

-- Interval status mesin dari alarm ACCON/ACCOFF
create or replace view public.v_acc_interval with (security_invoker = on) as
select imei,
       waktu                                                       as mulai,
       coalesce(lead(waktu) over (partition by imei order by waktu, alarm_id), now()) as selesai,
       kode = 'ACCON'                                              as hidup
from public.alarm
where kode in ('ACCON', 'ACCOFF');

-- Pemberhentian di luar gudang yang memenuhi durasi minimal, lengkap dengan
-- kategori lokasi (dicocokkan ke master_lokasi saat dibaca, jadi lokasi baru
-- langsung mengubah kategori pemberhentian lama).
create or replace view public.v_pemberhentian with (security_invoker = on) as
with cfg as (select * from public.pengaturan where id = 1)
select p.imei,
       k.plat,
       k.akun,
       (p.mulai at time zone 'Asia/Jakarta')::date            as tanggal,
       p.mulai   at time zone 'Asia/Jakarta'                  as mulai,
       p.selesai at time zone 'Asia/Jakarta'                  as selesai,
       round(extract(epoch from (p.selesai - p.mulai)) / 60)::int as durasi_menit,
       p.berlangsung,
       p.lat,
       p.lng,
       coalesce(loc.nama, p.alamat)                           as lokasi,
       p.alamat,
       case loc.jenis
         when 'dealer'        then 'Dealer'
         when 'titik bongkar' then 'Titik bongkar'
         when 'lainnya'       then 'Lainnya'
         else 'Tak dikenal'
       end                                                    as kategori,
       loc.jenis is null                                      as tak_dikenal,
       coalesce(acc.menit_hidup, 0)                           as menit_mesin_hidup,
       extract(isodow from p.mulai at time zone 'Asia/Jakarta')::int = any (cfg.hari_kerja)
         and (p.mulai at time zone 'Asia/Jakarta')::time >= cfg.jam_mulai
         and (p.mulai at time zone 'Asia/Jakarta')::time <  cfg.jam_selesai
                                                              as di_jam_operasional,
       extract(hour from p.mulai at time zone 'Asia/Jakarta')::int as jam_mulai
from public.pemberhentian p
cross join cfg
join public.perangkat k on k.imei = p.imei and k.aktif
left join lateral (
  select ml.nama, ml.jenis
  from public.master_lokasi ml
  where ml.aktif and public.jarak_m(p.lat, p.lng, ml.lat, ml.lng) <= ml.radius_m
  order by public.jarak_m(p.lat, p.lng, ml.lat, ml.lng)
  limit 1
) loc on true
left join lateral (
  select round(sum(extract(epoch from (least(a.selesai, p.selesai) - greatest(a.mulai, p.mulai)))) / 60)::int as menit_hidup
  from public.v_acc_interval a
  where a.imei = p.imei and a.hidup and a.mulai < p.selesai and a.selesai > p.mulai
) acc on true
where (loc.jenis is distinct from 'gudang')
  and p.selesai - p.mulai >= make_interval(mins => cfg.durasi_min_menit);

create or replace view public.v_perjalanan with (security_invoker = on) as
select t.imei,
       k.plat,
       k.akun,
       (t.berangkat at time zone 'Asia/Jakarta')::date   as tanggal,
       t.berangkat at time zone 'Asia/Jakarta'           as berangkat,
       t.kembali   at time zone 'Asia/Jakarta'           as kembali,
       t.kembali is null                                 as belum_kembali,
       round(extract(epoch from (coalesce(t.kembali, now()) - t.berangkat)) / 60)::int as durasi_menit,
       t.gudang,
       t.km,
       t.menit_jalan,
       t.menit_luar_jam,
       t.menit_luar_jam > 0                              as ada_luar_jam
from public.perjalanan t
join public.perangkat k on k.imei = t.imei and k.aktif
cross join (select min_km_perjalanan from public.pengaturan where id = 1) cfg
where t.kembali is null or t.km is null or t.km >= cfg.min_km_perjalanan;

create or replace view public.v_jarak_harian with (security_invoker = on) as
select j.imei,
       k.plat,
       k.akun,
       j.tanggal,
       j.km,
       j.menit_jalan,
       j.km > 0 as dipakai
from public.jarak_harian j
join public.perangkat k on k.imei = j.imei and k.aktif;

create or replace view public.v_alarm with (security_invoker = on) as
select a.alarm_id,
       a.imei,
       k.plat,
       k.akun,
       (a.waktu at time zone 'Asia/Jakarta')::date as tanggal,
       a.waktu at time zone 'Asia/Jakarta'         as waktu,
       a.kode,
       coalesce(ka.nama, a.kode)                   as jenis,
       coalesce(ka.penting, true)                  as penting,
       a.kecepatan,
       a.lat,
       a.lng,
       a.jenis_posisi
from public.alarm a
join public.perangkat k on k.imei = a.imei and k.aktif
left join public.kode_alarm ka on ka.kode = a.kode;

-- ---------------------------------------------------------------------
-- 4. Keamanan
-- Tabel di schema public bisa diakses lewat REST API Supabase memakai
-- anon key. RLS tanpa policy = tidak ada baris yang bisa dibaca lewat API.
-- Pipeline dan Power BI memakai koneksi Postgres langsung, jadi tidak terpengaruh.
-- ---------------------------------------------------------------------
alter table public.perangkat      enable row level security;
alter table public.status_terkini enable row level security;
alter table public.pemberhentian  enable row level security;
alter table public.alarm          enable row level security;
alter table public.jarak_harian   enable row level security;
alter table public.perjalanan     enable row level security;
alter table public.sync_state     enable row level security;
alter table public.master_lokasi  enable row level security;
alter table public.pengaturan     enable row level security;
alter table public.kode_alarm     enable row level security;

revoke all on public.v_kendaraan, public.v_status_terkini, public.v_acc_interval,
              public.v_pemberhentian, public.v_perjalanan, public.v_jarak_harian,
              public.v_alarm
  from anon, authenticated;
