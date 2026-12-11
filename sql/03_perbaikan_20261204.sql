-- =====================================================================
-- Perbaikan 04/12/2026 untuk database yang SUDAH menjalankan 01_skema.sql.
-- Jalankan sekali di Supabase SQL Editor.
--   * Perjalanan pendek (< 1 km, mis. truk geser parkir di sekitar gudang)
--     tidak lagi ditampilkan di v_perjalanan. Batasnya bisa diubah di
--     tabel pengaturan, kolom min_km_perjalanan.
-- =====================================================================
alter table public.pengaturan add column if not exists min_km_perjalanan numeric not null default 1.0;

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

revoke all on public.v_perjalanan from anon, authenticated;
grant select on public.v_perjalanan to powerbi_reader;
