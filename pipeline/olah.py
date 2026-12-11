"""Fungsi pengolahan murni (tanpa API dan tanpa database), supaya mudah diuji."""
import math
import re
from datetime import date, datetime, time as jam, timedelta, timezone

WIB = timezone(timedelta(hours=7))


# ----------------------------------------------------------------------
# Umum
# ----------------------------------------------------------------------
def ke_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def ke_int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def dt_utc(unix):
    """Unix detik -> datetime UTC (atau None)."""
    unix = ke_int(unix)
    if not unix or unix < 946684800 or unix > 4102444800:   # di luar 2000..2100 = tidak valid
        return None
    return datetime.fromtimestamp(unix, timezone.utc)


def jarak_m(lat1, lng1, lat2, lng2):
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat, dlng = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlng / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def potong_rentang(mulai, selesai, ukuran=86400):
    """Bagi [mulai, selesai] (unix) menjadi potongan maksimal `ukuran` detik."""
    hasil, a = [], int(mulai)
    while a < selesai:
        b = min(a + ukuran, int(selesai))
        hasil.append((a, b))
        a = b
    return hasil


def tanggal_wib_dalam(mulai, selesai):
    """Daftar (tanggal, unix_awal, unix_akhir) per hari WIB yang tersentuh rentang."""
    a = datetime.fromtimestamp(mulai, WIB).date()
    b = datetime.fromtimestamp(selesai, WIB).date()
    hasil = []
    while a <= b:
        awal = int(datetime.combine(a, jam(0), WIB).timestamp())
        akhir = min(awal + 86400 - 1, int(selesai))
        hasil.append((a, awal, akhir))
        a += timedelta(days=1)
    return hasil


# ----------------------------------------------------------------------
# Perangkat
# ----------------------------------------------------------------------
_PLAT = re.compile(r"^([A-Z]{1,2})\s*(\d{1,4})\s*([A-Z]{0,3})\b")


def plat_bersih(teks):
    """'bk8235fb - CABUT SERVICE' -> 'BK 8235 FB'. Jika tak cocok pola, kembalikan teks rapi."""
    t = (teks or "").upper().strip()
    m = _PLAT.match(t)
    if m:
        return " ".join(x for x in m.groups() if x)
    return re.sub(r"\s+", " ", t.split(" - ")[0]).strip()


def rapikan(teks):
    """'MITSUBISHI L300' -> 'Mitsubishi L300', 'pickup' -> 'Pickup'; 'Fuso 220 PS' tetap."""
    kata = []
    for w in str(teks or "").split():
        if not any(c.isdigit() for c in w) and len(w) > 2 and (w.isupper() or w.islower()):
            w = w.capitalize()
        kata.append(w)
    return " ".join(kata) or None


def gabung_merek(vb):
    """Merek + model, mis. 'Mitsubishi' + 'L300' -> 'Mitsubishi L300'.

    GoLacak kadang sudah menggabungkan keduanya di carBrand ('Mitsubishi Fuso 220 PS').
    """
    merek = str(vb.get("carBrand") or "").strip()
    model = str(vb.get("carModel") or vb.get("carType") or vb.get("model") or "").strip()
    if model and model.lower() not in merek.lower():
        merek = f"{merek} {model}".strip()
    return rapikan(merek)


def info_kendaraan_kosong(d):
    vb = (d or {}).get("vehicleBean") or {}
    return not any(str(vb.get(k) or "").strip() for k in ("carBrand", "carSeries", "carModel", "carType"))


def susun_perangkat(akun_perangkat, detail):
    """Gabungkan daftar perangkat per akun dengan detail batch.

    akun_perangkat: list of (account_id, nama_akun, baris_api_device)
    detail: list deviceDetails dari /api/device/detail/page
    Hasil: (list baris perangkat, list baris status_terkini)
    """
    det = {}
    for d in detail:
        imei = str(((d.get("deviceBrief") or {}).get("imei"))
                   or ((d.get("deviceStatus") or {}).get("imei")) or "")
        if imei:
            det[imei] = d

    perangkat, status = [], []
    for account_id, nama_akun, row in akun_perangkat:
        imei = str(row.get("imei") or "")
        if not imei:
            continue
        d = det.get(imei, {})
        vb, ds, br = d.get("vehicleBean") or {}, d.get("deviceStatus") or {}, d.get("deviceBrief") or {}
        nama = (row.get("deviceName") or br.get("name") or imei).strip()
        plat = plat_bersih(vb.get("licenseNumber") or nama)
        dilepas = any(k in nama.upper() for k in ("CABUT", "LEPAS", "RUSAK", "NONAKTIF"))
        if str(br.get("useStatus", 1)) == "0":
            dilepas = True
        perangkat.append({
            "imei": imei,
            "nama_perangkat": nama,
            "plat": plat,
            "akun": nama_akun,
            "account_id": account_id,
            "tipe_alat": row.get("deviceType") or br.get("deviceType"),
            "merek": gabung_merek(vb),
            "jenis_kendaraan": rapikan(vb.get("carSeries")),
            "aktif": not dilepas,
            "_gps": ke_int(ds.get("gpsTime")) or 0,
        })
        if ds:
            status.append({
                "imei": imei,
                "status_kode": ke_int(ds.get("status")),
                "acc_hidup": ds.get("accStatus") if isinstance(ds.get("accStatus"), bool) else None,
                "kecepatan": ke_int(ds.get("speed")),
                "lat": ke_float(ds.get("lat")),
                "lng": ke_float(ds.get("lng")),
                "waktu_gps": dt_utc(ds.get("gpsTime")),
                "waktu_sinyal": dt_utc(ds.get("heartTime")),
                "alamat": (ds.get("address") or "").strip() or None,
            })

    # Satu plat hanya boleh punya satu alat aktif: pertahankan yang sinyal GPS-nya terbaru.
    per_plat = {}
    for p in perangkat:
        if p["aktif"]:
            per_plat.setdefault(p["plat"], []).append(p)
    for daftar in per_plat.values():
        if len(daftar) > 1:
            daftar.sort(key=lambda p: p["_gps"], reverse=True)
            for p in daftar[1:]:
                p["aktif"] = False
    for p in perangkat:
        p.pop("_gps", None)
    return perangkat, status


# ----------------------------------------------------------------------
# Pemberhentian dan alarm
# ----------------------------------------------------------------------
def baris_pemberhentian(imei, beans, sekarang):
    hasil = {}
    for b in beans:
        mulai, selesai = dt_utc(b.get("startTime")), dt_utc(b.get("endTime"))
        lat, lng = ke_float(b.get("lat")), ke_float(b.get("lng"))
        if not mulai or not selesai or lat is None or lng is None or selesai < mulai:
            continue
        hasil[mulai] = {
            "imei": imei, "mulai": mulai, "selesai": selesai, "lat": lat, "lng": lng,
            "berlangsung": int(b.get("endTime")) >= sekarang - 180,
        }
    return sorted(hasil.values(), key=lambda r: r["mulai"])


def baris_alarm(imei, details):
    hasil = []
    for a in details:
        aid, waktu = ke_int(a.get("deviceAlarmId")), dt_utc(a.get("alarmTime") or a.get("time"))
        if not aid or not waktu:
            continue
        hasil.append({
            "alarm_id": aid, "imei": imei, "waktu": waktu,
            "kode": str(a.get("alarmCode") or a.get("alarmType") or "LAINNYA"),
            "tipe": ke_int(a.get("alarmType")),
            "lat": ke_float(a.get("lat")), "lng": ke_float(a.get("lng")),
            "kecepatan": ke_int(a.get("speed")),
            "jenis_posisi": a.get("positionType"),
        })
    return hasil


# ----------------------------------------------------------------------
# Perjalanan dari gudang
# ----------------------------------------------------------------------
def gudang_terdekat(lat, lng, gudang):
    for g in gudang:
        if jarak_m(lat, lng, g["lat"], g["lng"]) <= g["radius_m"]:
            return g["nama"]
    return None


def deteksi_perjalanan(stops, gudang):
    """stops: list dict {mulai, selesai (unix float), lat, lng, berlangsung}, terurut.

    Perjalanan = dari akhir pemberhentian di gudang sampai awal pemberhentian
    berikutnya di gudang. Kalau kendaraan belum kembali, kembali = None.
    """
    di_gudang = [dict(s, gudang=gudang_terdekat(s["lat"], s["lng"], gudang)) for s in stops]
    di_gudang = [s for s in di_gudang if s["gudang"]]
    hasil = []
    for i, g in enumerate(di_gudang):
        if g["berlangsung"]:
            continue                          # masih parkir di gudang
        berangkat = g["selesai"]
        if i + 1 < len(di_gudang):
            kembali = di_gudang[i + 1]["mulai"]
            if kembali - berangkat < 60:      # jeda < 1 menit: pemberhentian gudang yang terpotong
                continue
        else:
            kembali = None
        hasil.append({"berangkat": berangkat, "kembali": kembali, "gudang": g["gudang"]})
    return hasil


def menit_luar_jam(mulai, selesai, jam_mulai, jam_selesai, hari_kerja):
    """Menit dalam [mulai, selesai] (unix) yang jatuh di luar jam operasional WIB."""
    if selesai <= mulai:
        return 0
    total = 0.0
    hari = datetime.fromtimestamp(mulai, WIB).date()
    akhir_hari = datetime.fromtimestamp(selesai, WIB).date()
    while hari <= akhir_hari:
        awal_h = datetime.combine(hari, jam(0), WIB).timestamp()
        akhir_h = awal_h + 86400
        a, b = max(mulai, awal_h), min(selesai, akhir_h)
        if b > a:
            dalam = 0.0
            if hari.isoweekday() in hari_kerja:
                o1 = datetime.combine(hari, jam_mulai, WIB).timestamp()
                o2 = datetime.combine(hari, jam_selesai, WIB).timestamp()
                dalam = max(0.0, min(b, o2) - max(a, o1))
            total += (b - a) - dalam
        hari += timedelta(days=1)
    return int(round(total / 60))


def interval_jalan(mulai, selesai, stops):
    """Bagian [mulai, selesai] saat kendaraan TIDAK sedang berhenti (unix)."""
    hasil, kursor = [], mulai
    for s in sorted(stops, key=lambda s: s["mulai"]):
        if s["selesai"] <= kursor or s["mulai"] >= selesai:
            continue
        if s["mulai"] > kursor:
            hasil.append((kursor, s["mulai"]))
        kursor = max(kursor, s["selesai"])
    if kursor < selesai:
        hasil.append((kursor, selesai))
    return hasil


def menit_jalan_luar_jam(mulai, selesai, stops, jam_mulai, jam_selesai, hari_kerja):
    """Menit BERJALAN (bukan parkir) di luar jam operasional selama perjalanan."""
    return sum(menit_luar_jam(a, b, jam_mulai, jam_selesai, hari_kerja)
               for a, b in interval_jalan(mulai, selesai, stops))


# ----------------------------------------------------------------------
# Reverse geocoding (OpenStreetMap Nominatim)
# ----------------------------------------------------------------------
def alamat_singkat(nominatim_json):
    a = (nominatim_json or {}).get("address") or {}
    bagian = [
        a.get("road") or a.get("pedestrian") or a.get("hamlet"),
        a.get("village") or a.get("suburb") or a.get("neighbourhood"),
        a.get("city_district") or a.get("municipality"),
        a.get("city") or a.get("town") or a.get("county") or a.get("regency"),
    ]
    hasil = []
    for b in bagian:
        if b and b not in hasil:
            hasil.append(b)
    return ", ".join(hasil) or (nominatim_json or {}).get("display_name")
