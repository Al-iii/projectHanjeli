"""Penyimpanan riwayat Telemetry: 1 baris per jam (WIB) per perangkat, maks. 24 baris.

Perangkat mengirim telemetry tiap beberapa detik. Menyimpan semuanya membuat
SQLite membengkak, padahal riwayat hanya dipakai sebagai tren per jam. Aturan:

1. Hourly bucket upsert: slot jam = [HH:00, HH+1:00) waktu Asia/Jakarta.
   Pembacaan dalam slot yang sudah punya baris MEMPERBARUI baris tersebut
   (nilai & waktu terbaru); duplikat ekstra di slot yang sama dibersihkan.
   Slot jam baru -> satu baris baru.
2. Rolling 24 jam: setelah simpan, hanya 24 slot jam terbaru (masing-masing
   satu baris terbaru) yang dipertahankan; sisanya dihapus.

Snapshot terbaru (admin DataWeather/DataSoil) dan logika penyiraman tidak
bergantung pada modul ini; keduanya memakai payload langsung.
"""

from datetime import timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils import timezone

from .models import Telemetry

WIB = ZoneInfo("Asia/Jakarta")
MAKS_BARIS_PER_PERANGKAT = 24


def awal_jam_wib(waktu):
    """Awal slot jam (menit/detik/mikrodetik = 0) dalam zona Asia/Jakarta."""
    return timezone.localtime(waktu, WIB).replace(minute=0, second=0, microsecond=0)


def simpan_pembacaan_sensor_per_jam(device_id, nilai, waktu=None, maks_baris=MAKS_BARIS_PER_PERANGKAT):
    """
    Upsert pembacaan `device_id` ke slot jam WIB `waktu`, lalu pangkas riwayat
    perangkat tersebut menjadi `maks_baris` slot jam terbaru.

    `nilai`: dict field Telemetry selain device_id/received_at (temperature,
    air_humidity, soil_adc, raw_payload berisi ADC channel 17/18/19, dst.).
    Mengembalikan baris Telemetry yang disimpan.
    """
    waktu = waktu or timezone.now()
    awal = awal_jam_wib(waktu)
    milik_perangkat = Telemetry.objects.filter(device_id=device_id)

    with transaction.atomic():
        sejam = list(
            milik_perangkat.filter(received_at__gte=awal, received_at__lt=awal + timedelta(hours=1))
            .order_by("-received_at", "-pk")
        )
        if sejam:
            baris, *duplikat = sejam
            if duplikat:
                milik_perangkat.filter(pk__in=[row.pk for row in duplikat]).delete()
            for field, value in nilai.items():
                setattr(baris, field, value)
            # auto_now_add hanya berlaku saat INSERT; set eksplisit saat update.
            baris.received_at = waktu
            baris.save()
        else:
            baris = Telemetry(device_id=device_id, **nilai)
            baris.save()
            # Telemetry.received_at memakai auto_now_add; samakan dengan `waktu`.
            if baris.received_at != waktu:
                Telemetry.objects.filter(pk=baris.pk).update(received_at=waktu)
                baris.received_at = waktu

        _pangkas_riwayat(milik_perangkat, maks_baris)
    return baris


def _pangkas_riwayat(milik_perangkat, maks_baris):
    """
    Pertahankan baris terbaru dari `maks_baris` slot jam terbaru; hapus sisanya.

    Untuk data baru (sudah 1 baris/jam) ini sama dengan "24 baris terbaru".
    Untuk riwayat lama yang masih detik-an, baris ekstra di jam yang sama juga
    ikut dibersihkan. Iterasi berhenti saat slot ke-(maks_baris + 1) ditemukan,
    dan penghapusan memakai daftar ID yang dipertahankan (maks. 24 parameter).
    """
    dipertahankan = []
    slot_terlihat = set()
    rows = milik_perangkat.order_by("-received_at", "-pk").values_list("pk", "received_at")
    cursor_rows = rows.iterator(chunk_size=500)
    try:
        for pk, received_at in cursor_rows:
            slot = awal_jam_wib(received_at)
            if slot in slot_terlihat:
                continue
            if len(slot_terlihat) >= maks_baris:
                break
            slot_terlihat.add(slot)
            dipertahankan.append(pk)
    finally:
        # Tutup cursor baca sebelum DELETE agar SQLite tidak menahan statement terbuka.
        cursor_rows.close()
    milik_perangkat.exclude(pk__in=dipertahankan).delete()
