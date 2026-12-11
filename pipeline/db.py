"""Akses database tipis di atas psycopg2."""
import os


def sambung(url=None):
    import psycopg2  # diimpor di sini supaya modul lain bisa diuji tanpa psycopg2

    url = url or os.environ["DATABASE_URL"]
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    conn = psycopg2.connect(url, connect_timeout=30)
    conn.autocommit = False
    return conn


def upsert(cur, tabel, baris, kunci, kolom_update=None, ukuran=500):
    """INSERT ... ON CONFLICT (kunci) DO UPDATE untuk banyak baris sekaligus."""
    if not baris:
        return 0
    kolom = list(baris[0].keys())
    if kolom_update is None:
        kolom_update = [k for k in kolom if k not in kunci]
    set_sql = ", ".join(f"{k} = excluded.{k}" for k in kolom_update)
    aksi = f"do update set {set_sql}" if set_sql else "do nothing"
    total = 0
    for i in range(0, len(baris), ukuran):
        potong = baris[i:i + ukuran]
        satu = "(" + ", ".join(["%s"] * len(kolom)) + ")"
        sql = (f"insert into public.{tabel} ({', '.join(kolom)}) values "
               + ", ".join([satu] * len(potong))
               + f" on conflict ({', '.join(kunci)}) {aksi}")
        cur.execute(sql, [r[k] for r in potong for k in kolom])
        total += len(potong)
    return total


def baca_state(cur, kunci):
    cur.execute("select nilai from public.sync_state where kunci = %s", [kunci])
    r = cur.fetchone()
    return r[0] if r else None


def tulis_state(cur, kunci, nilai):
    cur.execute(
        "insert into public.sync_state (kunci, nilai, diperbarui) values (%s, %s, now()) "
        "on conflict (kunci) do update set nilai = excluded.nilai, diperbarui = now()",
        [kunci, str(nilai)])
