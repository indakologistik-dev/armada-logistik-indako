-- =====================================================================
-- Perbaikan 6 Desember 2026: nama alarm dan batas kecepatan alarm penting
-- Untuk database yang sudah berjalan. Instalasi baru cukup 01_skema.sql.
-- Aman dijalankan ulang.
-- =====================================================================

-- CRASH dan SHARPTURN sering muncul di kecepatan 0 (bongkar muat, bak
-- dibanting), jadi baru dianggap penting bila kecepatan >= 10 km/jam.
alter table public.kode_alarm add column if not exists min_kecepatan_penting int;

-- Nama mengikuti menu Catatan Alarm di web GoLacak.
-- REMOVE = "Alarm kegagalan daya" (alat kehilangan daya aki), bukan alat dicabut.
-- "Parkir tidak mematikan mesin" tidak dikirim lewat API alarm; di dashboard
-- kebutuhan yang sama dipenuhi oleh menit_mesin_hidup di v_pemberhentian.
insert into public.kode_alarm (kode, nama, penting, min_kecepatan_penting) values
  ('ACCON',            'Alarm start mesin',       false, null),
  ('ACCOFF',           'Mesin mati',              false, null),
  ('STAYTIMEOUT',      'Alarm lembur parkir',     false, null),
  ('SHAKE',            'Alarm getaran',           false, null),
  ('OFFLINETIMEOUT',   'Alarm offline',           true,  null),
  ('REMOVE',           'Alarm kegagalan daya',    true,  null),
  ('LOWVOT',           'Alarm baterai lemah',     true,  null),
  ('TURNOVER',         'Alarm rollover',          true,  null),
  ('CRASH',            'Alarm tabrakan',          true,  10),
  ('SHARPTURN',        'Alarm belok tajam',       true,  10),
  ('FASTACCELERATION', 'Alarm akselerasi cepat',  true,  null),
  ('FASTDECELERATION', 'Alarm perlambatan cepat', true,  null)
on conflict (kode) do update
  set nama = excluded.nama,
      penting = excluded.penting,
      min_kecepatan_penting = excluded.min_kecepatan_penting;

create or replace view public.v_alarm with (security_invoker = on) as
select a.alarm_id,
       a.imei,
       k.plat,
       k.akun,
       (a.waktu at time zone 'Asia/Jakarta')::date as tanggal,
       a.waktu at time zone 'Asia/Jakarta'         as waktu,
       a.kode,
       coalesce(ka.nama, a.kode)                   as jenis,
       coalesce(ka.penting, true)
         and (ka.min_kecepatan_penting is null
              or coalesce(a.kecepatan, 0) >= ka.min_kecepatan_penting) as penting,
       a.kecepatan,
       a.lat,
       a.lng,
       a.jenis_posisi
from public.alarm a
join public.perangkat k on k.imei = a.imei and k.aktif
left join public.kode_alarm ka on ka.kode = a.kode;

revoke all on public.v_alarm from anon, authenticated;
grant select on public.v_alarm to powerbi_reader;
