"""Halaman kelola penyiraman: parameter aturan firmware dan kendali pompa."""

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from admin.models import Device

from . import publisher
from .forms import KonfigurasiForm, PompaForm
from .models import EventPenyiraman, KonfigurasiPerangkat, PerintahPerangkat
from .tampilan import info_event_aktif, kalimat_aturan, kondisi_tanah, nilai_acuan_tanah, status_siram
from .protocol import (
    DEFAULT_CONFIG,
    KEY_CONFIG,
    TOPIC_CONFIG_GET,
    TOPIC_CONFIG_SET,
    TOPIC_CONTROL_GET,
    TOPIC_CONTROL_SET,
    perintah_pompa_off,
    perintah_pompa_on,
    validasi_config,
)

PESAN_STATUS = {
    PerintahPerangkat.STATUS_TERKIRIM: (messages.SUCCESS, "{jenis} terkirim ke perangkat."),
    PerintahPerangkat.STATUS_DRY_RUN: (
        messages.WARNING,
        "{jenis} hanya dicatat karena halaman dalam mode simulasi. "
        "Isi MQTT_CONTROL_ENABLED=true di file .env untuk mengendalikan perangkat.",
    ),
    PerintahPerangkat.STATUS_GAGAL: (
        messages.ERROR, "{jenis} gagal dikirim ke broker ({error}). Cek koneksi internet, lalu coba lagi."),
}
PER_HALAMAN = 10
DURASI_CEPAT = (15, 30, 60, 120)


def _halaman(request, queryset, param):
    return Paginator(queryset, PER_HALAMAN).get_page(request.GET.get(param))


def _laporkan(request, log):
    level, template = PESAN_STATUS[log.status]
    messages.add_message(request, level, template.format(jenis=log.get_jenis_display(), error=log.pesan_error))


def _konfigurasi(device):
    try:
        return device.konfigurasi
    except KonfigurasiPerangkat.DoesNotExist:
        return None


def _soil_addresses(device, konfig):
    addresses = set(device.soil_data.values_list("address", flat=True))
    if konfig and konfig.target_sensor:
        addresses.add(konfig.target_sensor)
    return addresses


@login_required
def daftar(request):
    devices = (
        Device.objects.select_related("konfigurasi", "status_aktuator")
        .prefetch_related("pots")
        .order_by("device_id")
    )
    baris = []
    for device in devices:
        status = getattr(device, "status_aktuator", None)
        baris.append({
            "device": device,
            "konfig": getattr(device, "konfigurasi", None),
            "status": status,
            "siram": status_siram(status),
            "event": device.event_penyiraman.first(),
        })
    return render(request, "penyiraman/daftar.html", {"baris": baris})


@login_required
def detail(request, device_id):
    device = get_object_or_404(Device, pk=device_id)
    konfig = _konfigurasi(device)
    addresses = _soil_addresses(device, konfig)
    initial = {key: getattr(konfig, key) for key in KEY_CONFIG} if konfig else dict(DEFAULT_CONFIG)
    form_config = KonfigurasiForm(initial=initial, soil_addresses=addresses)
    form_pompa = PompaForm()

    if request.method == "POST":
        if not request.user.is_staff:
            raise PermissionDenied("Hanya staf yang boleh mengirim perintah ke perangkat.")
        aksi = request.POST.get("aksi")

        if aksi == "config":
            form_config = KonfigurasiForm(request.POST, initial=initial, soil_addresses=addresses)
            if form_config.is_valid():
                data = form_config.cleaned_data
                perubahan = {
                    key: data[key] for key in KEY_CONFIG
                    if konfig is None or getattr(konfig, key) != data[key]
                }
                if not perubahan:
                    messages.info(request, "Tidak ada parameter yang berubah.")
                    return redirect("penyiraman:detail", device_id=device.pk)
                log = publisher.kirim(
                    device, TOPIC_CONFIG_SET, validasi_config(perubahan),
                    PerintahPerangkat.JENIS_CONFIG_SET, request.user,
                )
                _laporkan(request, log)
                return redirect("penyiraman:detail", device_id=device.pk)

        elif aksi == "pump_on":
            form_pompa = PompaForm(request.POST)
            if form_pompa.is_valid():
                log = publisher.kirim(
                    device, TOPIC_CONTROL_SET, perintah_pompa_on(form_pompa.cleaned_data["duration"]),
                    PerintahPerangkat.JENIS_PUMP_ON, request.user,
                )
                _laporkan(request, log)
                return redirect("penyiraman:detail", device_id=device.pk)

        elif aksi == "pump_off":
            log = publisher.kirim(
                device, TOPIC_CONTROL_SET, perintah_pompa_off(),
                PerintahPerangkat.JENIS_PUMP_OFF, request.user,
            )
            _laporkan(request, log)
            return redirect("penyiraman:detail", device_id=device.pk)

        elif aksi == "refresh":
            for suffix, jenis in (
                (TOPIC_CONFIG_GET, PerintahPerangkat.JENIS_CONFIG_GET),
                (TOPIC_CONTROL_GET, PerintahPerangkat.JENIS_CONTROL_GET),
            ):
                _laporkan(request, publisher.kirim(device, suffix, None, jenis, request.user))
            return redirect("penyiraman:detail", device_id=device.pk)

        else:
            messages.error(request, "Aksi tidak dikenal.")

    status = getattr(device, "status_aktuator", None)
    nilai_tanah, sumber_tanah = nilai_acuan_tanah(device, konfig)
    context = {
        "device": device,
        "konfig": konfig,
        "status": status,
        "siram": status_siram(status),
        "aktif": _event_aktif(device, konfig),
        "nilai_tanah": nilai_tanah,
        "sumber_tanah": sumber_tanah,
        "tanah": kondisi_tanah(nilai_tanah, konfig),
        "aturan": kalimat_aturan(konfig),
        "pots": device.pots.all(),
        "form_config": form_config,
        "form_pompa": form_pompa,
        "buka_form_aturan": form_config.is_bound and not form_config.is_valid(),
        "durasi_cepat": DURASI_CEPAT,
        "events": _halaman(request, device.event_penyiraman.all(), "hal_siram"),
        "perintah": _halaman(request, device.perintah.select_related("user"), "hal_perintah"),
        "kendali_aktif": getattr(settings, "MQTT_CONTROL_ENABLED", False),
    }
    return render(request, "penyiraman/detail.html", context)


def _event_aktif(device, konfig):
    event = device.event_penyiraman.filter(selesai__isnull=True).first()
    perintah_on = device.perintah.filter(jenis=PerintahPerangkat.JENIS_PUMP_ON).first()
    return info_event_aktif(event, perintah_on, konfig)


def _iso(value):
    return timezone.localtime(value).isoformat() if value else None


@login_required
def status_json(request, device_id):
    device = get_object_or_404(Device, pk=device_id)
    konfig = _konfigurasi(device)
    status = getattr(device, "status_aktuator", None)
    event = device.event_penyiraman.filter(selesai__isnull=True).first()
    aktif = _event_aktif(device, konfig)
    nilai_tanah, sumber_tanah = nilai_acuan_tanah(device, konfig)
    return JsonResponse({
        "device_id": device.pk,
        "status_koneksi": device.status_koneksi,
        "status_siram": status_siram(status),
        "tanah": {"nilai": nilai_tanah, "sumber": sumber_tanah, **(kondisi_tanah(nilai_tanah, konfig) or {})},
        "sesi": (
            {"berjalan": aktif["berjalan"], "target": aktif["target"], "pemicu": aktif["pemicu"]}
            if aktif else None
        ),
        "konfigurasi": (
            {**{key: getattr(konfig, key) for key in KEY_CONFIG}, "dilaporkan_pada": _iso(konfig.dilaporkan_pada)}
            if konfig else None
        ),
        "aktuator": (
            {"pump": status.pump, "valve": status.valve, "state": status.state,
             "flow_lpm": status.flow_lpm, "diperbarui_pada": _iso(status.diperbarui_pada)}
            if status else None
        ),
        "event_aktif": (
            {"mulai": _iso(event.mulai), "pemicu": event.get_pemicu_display()} if event else None
        ),
    })
