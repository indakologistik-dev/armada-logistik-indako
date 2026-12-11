"""Klien API GoLacak, HANYA BACA.

Hanya endpoint di ALLOWLIST yang bisa dipanggil. Endpoint perintah (putus
bensin/listrik, transfer, recharge, ubah data, pagar, dashcam, dll.) ditolak
di kode, jadi pipeline ini tidak mungkin mengubah apa pun di GoLacak.
"""
import hashlib
import time

import requests

ALLOWLIST = {
    ("POST", "/api/auth"),
    ("GET", "/api/account/tree"),
    ("GET", "/api/device"),
    ("POST", "/api/device/detail/page"),   # kueri batch, tidak mengubah data
    ("GET", "/api/device/detail"),
    ("GET", "/api/vehicle/stay/v2"),
    ("GET", "/api/device/alarm"),
    ("GET", "/api/device/miles"),
}

JEDA_MIN = 0.12          # detik antar panggilan; batas GoLacak 10 panggilan/detik
PERCOBAAN = 3


class GoLacakError(Exception):
    pass


class GoLacak:
    def __init__(self, base_url, app_id, secret_key):
        self.base = base_url.rstrip("/")
        self.app_id = app_id
        self.secret_key = secret_key
        self.sesi = requests.Session()
        self._terakhir = 0.0
        self.jumlah_panggilan = 0

    # ------------------------------------------------------------------
    def _panggil(self, method, path, params=None, body=None, pakai_token=True):
        if (method, path) not in ALLOWLIST:
            raise GoLacakError(f"Endpoint {method} {path} tidak diizinkan")
        for percobaan in range(1, PERCOBAAN + 1):
            jeda = JEDA_MIN - (time.monotonic() - self._terakhir)
            if jeda > 0:
                time.sleep(jeda)
            self._terakhir = time.monotonic()
            self.jumlah_panggilan += 1
            try:
                r = self.sesi.request(method, self.base + path, params=params, json=body,
                                      timeout=60)
                if r.status_code >= 500:
                    raise GoLacakError(f"HTTP {r.status_code}")
                data = r.json()
            except (requests.RequestException, ValueError, GoLacakError) as e:
                if percobaan == PERCOBAAN:
                    raise GoLacakError(f"{method} {path} gagal: {e}") from None
                time.sleep(2 * percobaan)
                continue
            kode = data.get("code")
            if kode not in (0, "0", None):
                pesan = data.get("result") or data.get("message") or data.get("msg")
                raise GoLacakError(f"{method} {path} membalas code={kode}: {pesan}")
            return data
        raise GoLacakError("tidak terjangkau")

    def masuk(self):
        """Ambil access token (berlaku 2 jam). Dipanggil sekali per run."""
        t = int(time.time())
        md5_key = hashlib.md5(self.secret_key.encode("utf-8")).hexdigest()
        tanda = hashlib.md5(f"{md5_key}{t}".encode("utf-8")).hexdigest()
        data = self._panggil("POST", "/api/auth",
                             body={"appid": self.app_id, "time": t, "signature": tanda},
                             pakai_token=False)
        token = data.get("accessToken")
        if not token:
            raise GoLacakError("Login berhasil tetapi accessToken kosong")
        self.sesi.headers["accessToken"] = token

    # ------------------------------------------------------------------
    def pohon_akun(self):
        return self._panggil("GET", "/api/account/tree")

    def perangkat_akun(self, account_id):
        hasil, halaman = [], 1
        while True:
            data = self._panggil("GET", "/api/device", params={
                "id": str(account_id), "currentPage": str(halaman), "pagesize": "100"})
            baris = data.get("data") or []
            hasil.extend(baris)
            if len(baris) < 100:
                return hasil
            halaman += 1

    def detail_perangkat(self, imeis):
        """POST /api/device/detail/page untuk banyak IMEI (maks 100 per halaman)."""
        hasil = []
        for i in range(0, len(imeis), 100):
            potong = imeis[i:i + 100]
            data = self._panggil("POST", "/api/device/detail/page", body={
                "imei": potong, "pageSize": "100", "currentPage": "1"})
            isi = data.get("data") or {}
            hasil.extend(isi.get("deviceDetails") or [])
        return hasil

    def detail_satu(self, imei):
        """GET /api/device/detail untuk satu IMEI (cadangan bila batch tidak lengkap)."""
        data = self._panggil("GET", "/api/device/detail", params={"imei": imei})
        return data.get("data") or {}

    def pemberhentian(self, imei, mulai, selesai):
        data = self._panggil("GET", "/api/vehicle/stay/v2", params={
            "imei": imei, "startTime": str(int(mulai)), "endTime": str(int(selesai))})
        beans = []
        for grup in data.get("data") or []:
            beans.extend(grup.get("beans") or [])
        return beans

    def alarm(self, imei, mulai, selesai):
        data = self._panggil("GET", "/api/device/alarm", params={
            "imei": imei, "startTime": str(int(mulai)), "endTime": str(int(selesai))})
        return data.get("details") or []

    def jarak(self, imei, mulai, selesai):
        """Jarak (km) dan waktu jalan (detik) untuk rentang waktu apa pun (maks 1 bulan)."""
        data = self._panggil("GET", "/api/device/miles", params={
            "imei": imei, "startTime": str(int(mulai)), "endTime": str(int(selesai))})
        return float(data.get("miles") or 0), int(data.get("runTime") or 0)
