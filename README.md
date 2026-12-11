# Pipeline armada Indako: GoLacak → Supabase → Power BI

Repo ini menarik data GPS armada dari API GoLacak tiap 10 menit, mengolahnya
(pemberhentian, perjalanan dari gudang, status mesin, jarak harian, alarm),
lalu menyimpannya di Supabase. Power BI tinggal membaca view `v_*` yang sudah
bersih.

Pipeline ini **hanya membaca** dari GoLacak. Endpoint perintah (putus
bensin/listrik, transfer alat, ubah data, dll.) ditolak di kode
(`pipeline/golacak.py`, daftar `ALLOWLIST`).

> Repo ini publik. Jangan pernah commit file `.env`, hasil uji API, atau file
> Excel/CSV daftar dealer. `.gitignore` sudah menolak file-file itu, tapi tetap
> cek sebelum push.

## Isi repo

```
pipeline/golacak.py   klien API GoLacak (hanya baca, dengan batas laju)
pipeline/olah.py      pengolahan murni: plat, pemberhentian, perjalanan, jam operasional
pipeline/sync.py      alur sinkronisasi (dijalankan workflow)
pipeline/db.py        akses Postgres
sql/01_skema.sql      tabel + view untuk Power BI (jalankan sekali)
sql/02_role_powerbi.sql   user database khusus Power BI, hanya baca
sql/03_perbaikan_20261204.sql   perbaikan untuk database yang sudah dipasang sebelum 04/12
master_lokasi/template_master_lokasi.csv   contoh isi (baris gudang saja)
.github/workflows/sync.yml
```

## Cara kerja singkat

- **Rentang tarik**: setiap run menarik data sejak run sukses terakhir, dikurangi
  6 jam tumpang tindih. Run pertama Senin pagi otomatis mengambil semua data
  sejak Jumat sore, termasuk perjalanan malam dan akhir pekan.
- **Pemberhentian** diambil dari `/api/vehicle/stay/v2` (ambang GoLacak ±10
  menit). Pemberhentian yang terpotong batas rentang digabung kembali, jadi
  tidak ada duplikat.
- **Perjalanan** = dari akhir pemberhentian di gudang sampai awal pemberhentian
  berikutnya di gudang, jam berapa pun. Jaraknya diambil dari `/api/device/miles`
  untuk rentang perjalanan itu.
- **Menit di luar jam operasional** hanya menghitung waktu kendaraan berjalan,
  bukan waktu parkir (truk yang menginap di luar gudang tidak dihitung semalaman).
- **Mesin hidup saat berhenti** dihitung dari alarm `ACCON`/`ACCOFF`.
- **Kategori lokasi** (dealer, titik bongkar, tak dikenal) dicocokkan ke
  `master_lokasi` di dalam view saat dibaca. Jadi begitu dealer baru
  dimasukkan, pemberhentian lama di lokasi itu langsung ikut berubah kategori.
- **Riwayat rute (track history) tidak disimpan**: satu truk menghasilkan ±5.000
  titik per hari, terlalu besar untuk Supabase gratis, dan tidak dibutuhkan
  untuk dashboard.
- **Alamat pemberhentian** diisi lewat OpenStreetMap Nominatim (maks 40 per run,
  1 permintaan per detik, hasil dipakai ulang untuk titik yang sama). Opsional,
  aktif bila secret `GEOCODE_EMAIL` diisi.

## Langkah pemasangan

### 1. Supabase

1. Buka proyek Supabase → **SQL Editor** → tempel isi `sql/01_skema.sql` → **Run**.
2. Buka `sql/02_role_powerbi.sql`, ganti `GANTI_DENGAN_PASSWORD_KUAT` dengan
   password baru (simpan di tempat aman, jangan di repo), lalu **Run**.
3. Tabel lama `df_*` dari pipeline sebelumnya tidak dipakai lagi. Hapus setelah
   pipeline baru terbukti jalan.

### 2. Master lokasi

1. Isi template Excel (minimal baris gudang; koordinat gudang di template
   perlu dicek ulang di lapangan).
2. Simpan sebagai **CSV UTF-8**.
3. Supabase → **Table Editor** → `master_lokasi` → **Insert** → **Import data from CSV**.

Tanpa baris berjenis `gudang`, perjalanan tidak bisa dihitung (pipeline tetap
jalan, hanya bagian perjalanan yang dilewati).

### 3. Secrets GitHub

Repo → **Settings → Secrets and variables → Actions → New repository secret**:

| Nama | Isi |
|---|---|
| `BASE_URL` | `https://www.golacak.id/rest` |
| `APP_ID` | appid GoLacak |
| `SECRET_KEY` | secret key GoLacak |
| `DATABASE_URL` | Supabase → **Connect** → **Session pooler** (URI). GitHub Actions tidak bisa memakai koneksi langsung (IPv6). |
| `GEOCODE_EMAIL` | opsional; email kontak untuk Nominatim. Kosongkan untuk mematikan pengisian alamat. |

### 4. Backfill pertama

Tab **Actions** → **Sinkron GoLacak ke Supabase** → **Run workflow** →
`backfill_hari` = `30` → Run. Butuh ±15–20 menit. Setelah hijau, cek di
Supabase bahwa `v_pemberhentian` dan `v_perjalanan` sudah berisi.

### 5. cron-job.org

1. Buat **fine-grained personal access token** di GitHub: hanya untuk repo ini,
   izin **Actions: Read and write**, tanpa izin lain.
2. Di cron-job.org, ubah job:
   - URL: `https://api.github.com/repos/<user>/<repo>/actions/workflows/sync.yml/dispatches`
   - Method: `POST`
   - Header: `Authorization: Bearer <token>`, `Accept: application/vnd.github+json`
   - Body: `{"ref":"main"}`
   - Jadwal: `*/10 8-17 * * 1-5` (boleh dijarangkan ke `*/30`; Power BI Pro hanya
     refresh 8 kali sehari)
3. Aktifkan **Enable job**.
4. **Matikan job dan workflow lama**, supaya tidak ada dua pipeline yang login
   ke GoLacak bersamaan (login dibatasi 2 kali per menit).

### 6. Power BI

**Get data → PostgreSQL database**

- Server: host Session pooler dari Supabase, port `5432`
  (mis. `aws-0-ap-southeast-1.pooler.supabase.com:5432`)
- Database: `postgres`
- Mode: **Import**
- User: `powerbi_reader.<project-ref>` (project-ref = kode di URL proyek Supabase)

Pilih view berikut:

| View | Untuk halaman | Isi |
|---|---|---|
| `v_kendaraan` | semua (tabel dimensi) | plat, akun, merek, jenis kendaraan |
| `v_status_terkini` | Ringkasan | status (Jalan / Diam di gudang / Diam di luar gudang / Offline), ACC, posisi |
| `v_pemberhentian` | Pemberhentian | pemberhentian di luar gudang ≥ durasi minimal, kategori lokasi, menit mesin hidup, jam mulai |
| `v_perjalanan` | Pemakaian | jam berangkat/kembali, km, menit di luar jam operasional |
| `v_jarak_harian` | Pemakaian | km dan menit jalan per kendaraan per hari |
| `v_alarm` | Alarm | jenis alarm (sudah diterjemahkan), penting atau tidak |

Hubungkan semua view ke `v_kendaraan` lewat kolom `imei`. Semua waktu sudah
dalam WIB.

## Mengubah aturan tanpa mengubah kode

Supabase → Table Editor:

- `pengaturan`: durasi minimal pemberhentian, jam operasional, hari kerja,
  batas menit tanpa sinyal = offline, dan jarak minimal perjalanan
  (`min_km_perjalanan`, default 1 km; perjalanan lebih pendek dianggap geser
  parkir dan tidak tampil di `v_perjalanan`).
- `kode_alarm`: nama dan tingkat penting tiap kode alarm. Kode baru yang belum
  terdaftar otomatis tampil dengan nama = kodenya dan dianggap penting.
- `master_lokasi`: gudang, dealer, titik bongkar.

## Kalau run gagal (merah)

Run berikutnya otomatis mengulang rentang yang sama, karena penanda
"terakhir sukses" hanya maju kalau semua panggilan berhasil. Cek log di tab
Actions; log hanya berisi jumlah baris, tidak ada data kendaraan.
