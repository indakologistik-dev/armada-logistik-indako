"""Sinkronisasi GoLacak -> Supabase.

Pemakaian:
    python -m pipeline.sync                    # run biasa (dipicu cron tiap 10 menit)
    python -m pipeline.sync --backfill-hari 30 # isi data mundur, sekali saja

Run biasa menarik data sejak run sukses terakhir (dikurangi 6 jam tumpang
tindih), jadi perjalanan malam hari dan akhir pekan tetap ikut tertarik
walaupun cron hanya jalan di jam kerja.

Log sengaja hanya berisi jumlah baris, karena log Actions di repo publik
bisa dibaca siapa saja.
"""
import argparse
import os
import sys
import time
from datetime import datetime, time as jam, timezone

import requests

from . import db, olah
from .golacak import GoLacak, GoLacakError

TUMPANG_TINDIH = 6 * 3600        # detik
MUNDUR_PERTAMA = 2 * 86400       # run pertama tanpa backfill
BATAS_MUNDUR = 30 * 86400        # batas API GoLacak (rentang maks 1 bulan)
HITUNG_ULANG_PERJALANAN = 3 * 86400
MAKS_GEOCODE = 40                # per run, Nominatim maksimal 1 permintaan/detik


def log(pesan):
    print(f"[{datetime.now(olah.WIB):%H:%M:%S}] {pesan}", flush=True)


# ----------------------------------------------------------------------
def sinkron_perangkat(api, cur):
    pohon = api.pohon_akun()
    akun = []

    def jelajah(node):
        if isinstance(node, dict) and node.get("accountId") is not None:
            akun.append((int(node["accountId"]), node.get("account") or node.get("userName")))
            for anak in node.get("childAccounts") or []:
                jelajah(anak)
    jelajah(pohon)

    akun_perangkat = []
    for account_id, nama in akun:
        for row in api.perangkat_akun(account_id):
            akun_perangkat.append((account_id, nama, row))
    imeis = sorted({str(r.get("imei")) for _, _, r in akun_perangkat if r.get("imei")})
    detail = api.detail_perangkat(imeis) if imeis else []

    # Endpoint batch kadang tidak mengirim info kendaraan (merek/seri) untuk
    # perangkat di akun anak. Lengkapi satu per satu lewat endpoint detail tunggal.
    per_imei = {}
    for d in detail:
        k = str(((d.get("deviceBrief") or {}).get("imei")) or ((d.get("deviceStatus") or {}).get("imei")) or "")
        if k:
            per_imei[k] = d
    kurang = [i for i in imeis if i not in per_imei or olah.info_kendaraan_kosong(per_imei[i])]
    dilengkapi = 0
    for imei in kurang:
        try:
            d = api.detail_satu(imei)
        except GoLacakError:
            continue
        if d and (imei not in per_imei or not olah.info_kendaraan_kosong(d)):
            d.setdefault("deviceBrief", {}).setdefault("imei", imei)
            per_imei[imei] = d
            if not olah.info_kendaraan_kosong(d):
                dilengkapi += 1
    detail = list(per_imei.values())
    kosong = sum(1 for i in imeis if i not in per_imei or olah.info_kendaraan_kosong(per_imei[i]))
    log(f"detail perangkat: batch {len(imeis) - len(kurang)} lengkap, {dilengkapi} dilengkapi "
        f"satu per satu, {kosong} tetap tanpa info kendaraan")

    perangkat, status = olah.susun_perangkat(akun_perangkat, detail)

    for p in perangkat:
        p["diperbarui"] = datetime.now(timezone.utc)
    for s in status:
        s["diperbarui"] = datetime.now(timezone.utc)
    db.upsert(cur, "perangkat", perangkat, ["imei"])
    db.upsert(cur, "status_terkini", status, ["imei"])
    aktif = [p["imei"] for p in perangkat if p["aktif"]]
    log(f"perangkat: {len(perangkat)} ({len(aktif)} aktif) dari {len(akun)} akun")
    return aktif


def simpan_pemberhentian(cur, imei, rows, awal, akhir):
    """Tulis pemberhentian satu potongan waktu tanpa membuat duplikat.

    Pemberhentian yang mulai di awal potongan bisa jadi kelanjutan dari
    pemberhentian di potongan sebelumnya (dipotong oleh rentang kueri), jadi
    digabung ke baris yang sudah ada, bukan ditambah sebagai baris baru.
    """
    batas = olah.dt_utc(awal + 60)
    terpotong = [r for r in rows if r["mulai"] <= batas]
    biasa = [r for r in rows if r["mulai"] > batas]

    # Hapus baris lama di rentang ini yang tidak muncul lagi di data terbaru.
    cur.execute(
        "delete from public.pemberhentian where imei = %s and mulai > to_timestamp(%s) "
        "and mulai <= to_timestamp(%s) and not (mulai = any(%s::timestamptz[]))",
        [imei, awal + 60, akhir, [r["mulai"] for r in biasa]])
    db.upsert(cur, "pemberhentian", biasa, ["imei", "mulai"],
              ["selesai", "lat", "lng", "berlangsung"])

    for r in terpotong:
        cur.execute(
            "update public.pemberhentian set selesai = greatest(selesai, %s), berlangsung = %s "
            "where imei = %s and mulai <= %s and selesai >= to_timestamp(%s)",
            [r["selesai"], r["berlangsung"], imei, batas, awal - 180])
        if cur.rowcount == 0:
            db.upsert(cur, "pemberhentian", [r], ["imei", "mulai"],
                      ["selesai", "lat", "lng", "berlangsung"])


def sinkron_kejadian(api, conn, imeis, mulai, selesai, sekarang):
    gagal = 0
    n_stop = n_alarm = 0
    for a, b in olah.potong_rentang(mulai, selesai):
        with conn.cursor() as cur:
            for imei in imeis:
                try:
                    stops = olah.baris_pemberhentian(imei, api.pemberhentian(imei, a, b), sekarang)
                    alarms = olah.baris_alarm(imei, api.alarm(imei, a, b))
                except GoLacakError as e:
                    gagal += 1
                    log(f"  peringatan: data kejadian 1 perangkat gagal ({e.__class__.__name__})")
                    continue
                simpan_pemberhentian(cur, imei, stops, a, b)
                db.upsert(cur, "alarm", alarms, ["alarm_id"])
                n_stop += len(stops)
                n_alarm += len(alarms)
        conn.commit()
    log(f"pemberhentian: {n_stop} baris, alarm: {n_alarm} baris")
    return gagal


def sinkron_jarak(api, conn, imeis, mulai, selesai):
    gagal, rows = 0, []
    for tanggal, a, b in olah.tanggal_wib_dalam(mulai, selesai):
        for imei in imeis:
            try:
                km, detik = api.jarak(imei, a, b)
            except GoLacakError:
                gagal += 1
                continue
            rows.append({"imei": imei, "tanggal": tanggal, "km": round(km, 2),
                         "menit_jalan": int(round(detik / 60)),
                         "diperbarui": datetime.now(timezone.utc)})
    with conn.cursor() as cur:
        db.upsert(cur, "jarak_harian", rows, ["imei", "tanggal"])
    conn.commit()
    log(f"jarak harian: {len(rows)} baris")
    return gagal


def baca_pengaturan(cur):
    cur.execute("select to_char(jam_mulai, 'HH24:MI'), to_char(jam_selesai, 'HH24:MI'), "
                "array_to_string(hari_kerja, ',') from public.pengaturan where id = 1")
    r = cur.fetchone() or ("08:00", "17:00", "1,2,3,4,5")
    j1, j2 = (jam(*map(int, x.split(":"))) for x in r[:2])
    return j1, j2, {int(x) for x in str(r[2]).split(",") if x}


def sinkron_perjalanan(api, conn, imeis, mulai_window, sekarang):
    with conn.cursor() as cur:
        cur.execute("select nama, lat, lng, radius_m from public.master_lokasi "
                    "where aktif and jenis = 'gudang'")
        gudang = [{"nama": r[0], "lat": float(r[1]), "lng": float(r[2]), "radius_m": float(r[3])}
                  for r in cur.fetchall()]
        if not gudang:
            log("perjalanan: dilewati, belum ada lokasi jenis 'gudang' di master_lokasi")
            return 0
        jam_mulai, jam_selesai, hari_kerja = baca_pengaturan(cur)
        cur.execute("select imei, min(extract(epoch from berangkat))::float8 "
                    "from public.perjalanan where kembali is null group by imei")
        terbuka = {r[0]: float(r[1]) for r in cur.fetchall()}

    gagal = total = 0
    for imei in imeis:
        dari = mulai_window - HITUNG_ULANG_PERJALANAN
        if imei in terbuka:
            dari = min(dari, terbuka[imei])
        with conn.cursor() as cur:
            cur.execute(
                "select extract(epoch from mulai)::float8, extract(epoch from selesai)::float8, "
                "lat, lng, berlangsung::int from public.pemberhentian "
                "where imei = %s and selesai >= to_timestamp(%s) order by mulai",
                [imei, dari - 2 * 86400])
            stops = [{"mulai": float(r[0]), "selesai": float(r[1]), "lat": float(r[2]),
                      "lng": float(r[3]), "berlangsung": str(r[4]) in ("1", "True", "true", "t")}
                     for r in cur.fetchall()]
            cur.execute(
                "select extract(epoch from berangkat)::float8, extract(epoch from kembali)::float8, "
                "km, menit_jalan from public.perjalanan where imei = %s and berangkat >= to_timestamp(%s)",
                [imei, dari])
            lama = {round(float(r[0])): r for r in cur.fetchall()}

        baru = []
        for t in olah.deteksi_perjalanan(stops, gudang):
            if t["berangkat"] < dari:
                continue
            akhir = t["kembali"] or sekarang
            km = menit = None
            r = lama.get(round(t["berangkat"]))
            if (t["kembali"] and r is not None and r[1] is not None and r[2] is not None
                    and round(float(r[1])) == round(t["kembali"])):
                km, menit = float(r[2]), int(r[3] or 0)          # perjalanan selesai, tidak berubah
            elif akhir - t["berangkat"] < BATAS_MUNDUR:
                try:
                    k, d = api.jarak(imei, t["berangkat"], akhir)
                    km, menit = round(k, 2), int(round(d / 60))
                except GoLacakError:
                    gagal += 1
            baru.append({
                "imei": imei,
                "berangkat": olah.dt_utc(t["berangkat"]),
                "kembali": olah.dt_utc(t["kembali"]) if t["kembali"] else None,
                "gudang": t["gudang"],
                "km": km,
                "menit_jalan": menit,
                "menit_luar_jam": olah.menit_jalan_luar_jam(t["berangkat"], akhir, stops,
                                                            jam_mulai, jam_selesai, hari_kerja),
            })
        with conn.cursor() as cur:
            cur.execute("delete from public.perjalanan where imei = %s and berangkat >= to_timestamp(%s)",
                        [imei, dari])
            db.upsert(cur, "perjalanan", baru, ["imei", "berangkat"])
        conn.commit()
        total += len(baru)
    log(f"perjalanan: {total} baris dihitung ulang")
    return gagal


def isi_alamat(conn):
    email = os.environ.get("GEOCODE_EMAIL", "").strip()
    if not email:
        log("alamat: dilewati (GEOCODE_EMAIL belum diisi)")
        return
    sesi = requests.Session()
    sesi.headers["User-Agent"] = f"indako-armada-dashboard/1.0 ({email})"
    with conn.cursor() as cur:
        # Salin alamat dari pemberhentian lain di titik yang sama (dibulatkan ~10 m).
        cur.execute("""
            update public.pemberhentian p set alamat = q.alamat
            from (select distinct on (round(lat::numeric, 4), round(lng::numeric, 4))
                         round(lat::numeric, 4) la, round(lng::numeric, 4) ln, alamat
                  from public.pemberhentian where alamat is not null) q
            where p.alamat is null and round(p.lat::numeric, 4) = q.la and round(p.lng::numeric, 4) = q.ln""")
        cur.execute("""
            select p.imei, extract(epoch from p.mulai)::float8, p.lat, p.lng
            from public.pemberhentian p
            where p.alamat is null and p.selesai - p.mulai >= interval '10 minutes'
              and not exists (   -- lokasi terdaftar (gudang, dealer) tidak perlu dicari alamatnya
                select 1 from public.master_lokasi ml
                where ml.aktif and public.jarak_m(p.lat, p.lng, ml.lat, ml.lng) <= ml.radius_m)
            order by p.mulai desc limit %s""", [MAKS_GEOCODE])
        antre = cur.fetchall()
    n = 0
    for imei, mulai, lat, lng in antre:
        try:
            r = sesi.get("https://nominatim.openstreetmap.org/reverse", timeout=20, params={
                "format": "jsonv2", "lat": lat, "lon": lng, "zoom": 17, "accept-language": "id"})
            alamat = olah.alamat_singkat(r.json()) if r.ok else None
        except (requests.RequestException, ValueError):
            alamat = None
        if alamat:
            with conn.cursor() as cur:
                cur.execute("update public.pemberhentian set alamat = %s "
                            "where imei = %s and mulai = to_timestamp(%s)", [alamat, imei, mulai])
            conn.commit()
            n += 1
        time.sleep(1.1)
    log(f"alamat: {n} pemberhentian diberi alamat")


# ----------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill-hari", type=int, default=0,
                    help="tarik ulang data N hari ke belakang (maks 30)")
    ap.add_argument("--tanpa-alamat", action="store_true", help="lewati reverse geocoding")
    args = ap.parse_args(argv)

    api = GoLacak(os.environ["BASE_URL"], os.environ["APP_ID"], os.environ["SECRET_KEY"])
    conn = db.sambung()
    sekarang = int(time.time()) - 60
    gagal = 0
    try:
        api.masuk()
        with conn.cursor() as cur:
            terakhir = db.baca_state(cur, "terakhir_sukses")
            imeis = sinkron_perangkat(api, cur)
        conn.commit()

        if args.backfill_hari:
            mulai = sekarang - min(args.backfill_hari * 86400, BATAS_MUNDUR)
        elif terakhir:
            mulai = int(float(terakhir)) - TUMPANG_TINDIH
        else:
            mulai = sekarang - MUNDUR_PERTAMA
        mulai = max(mulai, sekarang - BATAS_MUNDUR)
        log(f"rentang: {datetime.fromtimestamp(mulai, olah.WIB):%d/%m %H:%M} s/d "
            f"{datetime.fromtimestamp(sekarang, olah.WIB):%d/%m %H:%M} WIB")

        gagal += sinkron_kejadian(api, conn, imeis, mulai, sekarang, sekarang)
        gagal += sinkron_jarak(api, conn, imeis, mulai, sekarang)
        gagal += sinkron_perjalanan(api, conn, imeis, mulai, sekarang)
        if not args.tanpa_alamat:
            isi_alamat(conn)

        with conn.cursor() as cur:
            if gagal == 0:
                db.tulis_state(cur, "terakhir_sukses", sekarang)
            db.tulis_state(cur, "terakhir_run",
                           f"{datetime.now(olah.WIB):%Y-%m-%d %H:%M} WIB, gagal={gagal}, "
                           f"panggilan_api={api.jumlah_panggilan}")
        conn.commit()
    finally:
        conn.close()

    log(f"selesai: {api.jumlah_panggilan} panggilan API, {gagal} gagal")
    if gagal:
        sys.exit(1)   # tandai run merah di GitHub; run berikutnya mengulang rentang yang sama


if __name__ == "__main__":
    main()
