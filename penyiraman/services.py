"""Penyimpanan pesan config/control dari perangkat dan deteksi event penyiraman."""

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from admin.models import Device

from .models import EventPenyiraman, KonfigurasiPerangkat, PerintahPerangkat, StatusAktuator
from .protocol import PayloadTidakValid, validasi_config

# Event dianggap dipicu web bila ada PUMP_ON terkirim dalam jendela ini.
JENDELA_PERINTAH_MANUAL = timedelta(seconds=30)


def _to_bool(value):
    return value if isinstance(value, bool) else None


def _to_float(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@transaction.atomic
def simpan_config(device_id, payload, waktu=None):
    data = validasi_config(payload)
    device, _ = Device.objects.get_or_create(device_id=device_id)
    konfig, _ = KonfigurasiPerangkat.objects.get_or_create(device=device)
    for key, value in data.items():
        setattr(konfig, key, value)
    konfig.raw_payload = payload
    konfig.dilaporkan_pada = waktu or timezone.now()
    konfig.save()
    return konfig


def sedang_menyiram(pump, valve):
    """Air mengalir jika pompa ATAU valve aktif.

    Firmware v2.3.5 menyiram lewat valve (state "injection") dengan pump
    tetap false, jadi status pump saja tidak cukup.
    """
    pump, valve = _to_bool(pump), _to_bool(valve)
    if pump is None and valve is None:
        return None
    return bool(pump) or bool(valve)


def _perbarui_status(device, payload, waktu):
    StatusAktuator.objects.update_or_create(
        device=device,
        defaults={
            "pump": _to_bool(payload.get("pump")),
            "valve": _to_bool(payload.get("valve")),
            "state": str(payload.get("state") or "")[:50],
            "flow_lpm": _to_float(payload.get("flow_lpm")),
            "diperbarui_pada": waktu,
        },
    )


@transaction.atomic
def simpan_control_state(device_id, payload, waktu=None):
    if not isinstance(payload, dict):
        raise PayloadTidakValid("control/state harus berupa object JSON.")
    waktu = waktu or timezone.now()
    device, _ = Device.objects.get_or_create(device_id=device_id)
    _perbarui_status(device, payload, waktu)
    catat_status_pompa(device, sedang_menyiram(payload.get("pump"), payload.get("valve")), None, waktu)


@transaction.atomic
def perbarui_dari_telemetry(device, payload, waktu=None):
    waktu = waktu or timezone.now()
    _perbarui_status(device, payload, waktu)
    catat_status_pompa(
        device,
        sedang_menyiram(payload.get("pump"), payload.get("valve")),
        _to_float(payload.get("tot_liter")),
        waktu,
    )


def catat_status_pompa(device, pump, tot_liter=None, waktu=None):
    """Buka event saat air mulai mengalir, tutup saat berhenti. Idempoten.

    `pump` di sini berarti "sedang menyiram" (lihat sedang_menyiram).
    """
    if pump is None:
        return None
    waktu = waktu or timezone.now()
    aktif = (
        EventPenyiraman.objects.select_for_update()
        .filter(device=device, selesai__isnull=True)
        .order_by("-mulai")
        .first()
    )

    if pump and aktif is None:
        manual = PerintahPerangkat.objects.filter(
            device=device,
            jenis=PerintahPerangkat.JENIS_PUMP_ON,
            status=PerintahPerangkat.STATUS_TERKIRIM,
            dibuat_pada__gte=waktu - JENDELA_PERINTAH_MANUAL,
            dibuat_pada__lte=waktu + timedelta(seconds=5),
        ).exists()
        return EventPenyiraman.objects.create(
            device=device,
            mulai=waktu,
            pemicu=EventPenyiraman.PEMICU_MANUAL if manual else EventPenyiraman.PEMICU_AUTO,
            liter_awal=tot_liter,
            liter_akhir=tot_liter,
        )

    if aktif is None:
        return None

    if tot_liter is not None:
        if aktif.liter_awal is None:
            aktif.liter_awal = tot_liter
        aktif.liter_akhir = tot_liter
    if not pump:
        aktif.selesai = waktu
    aktif.save()
    return aktif
