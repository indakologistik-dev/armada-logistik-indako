-- =====================================================================
-- Akun database khusus Power BI: hanya bisa MEMBACA view v_*.
-- Jalankan sekali di Supabase SQL Editor SETELAH 01_skema.sql.
-- Ganti GANTI_DENGAN_PASSWORD_KUAT sebelum menjalankan, dan simpan
-- password itu di tempat aman (jangan di repo).
--
-- Di Power BI, login dengan user:  powerbi_reader.<project-ref>
-- (format user untuk Session pooler Supabase; project-ref ada di URL proyek).
-- =====================================================================

do $$
begin
  if not exists (select from pg_roles where rolname = 'powerbi_reader') then
    create role powerbi_reader login password 'GANTI_DENGAN_PASSWORD_KUAT';
  end if;
end $$;

grant usage on schema public to powerbi_reader;
grant execute on function public.jarak_m(double precision, double precision, double precision, double precision)
  to powerbi_reader;
grant select on public.v_acc_interval,   -- view bantu yang dibaca v_pemberhentian
                public.v_kendaraan,
                public.v_status_terkini,
                public.v_pemberhentian,
                public.v_perjalanan,
                public.v_jarak_harian,
                public.v_alarm
  to powerbi_reader;

-- View memakai security_invoker, jadi pembaca juga butuh izin baca ke tabel
-- di bawahnya. RLS tetap menolak baris untuk role ini kecuali ada policy,
-- maka buat policy baca khusus powerbi_reader.
grant select on public.perangkat, public.status_terkini, public.pemberhentian,
                public.alarm, public.jarak_harian, public.perjalanan,
                public.master_lokasi, public.pengaturan, public.kode_alarm
  to powerbi_reader;

do $$
declare t text;
begin
  foreach t in array array['perangkat','status_terkini','pemberhentian','alarm',
                           'jarak_harian','perjalanan','master_lokasi','pengaturan','kode_alarm']
  loop
    if not exists (select from pg_policies where schemaname = 'public' and tablename = t
                   and policyname = 'powerbi_baca') then
      execute format('create policy powerbi_baca on public.%I for select to powerbi_reader using (true)', t);
    end if;
  end loop;
end $$;
