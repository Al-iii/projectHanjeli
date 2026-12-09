
"""View dashboard Modul Administrasi Smart Agriculture."""

import math
import re
from zoneinfo import ZoneInfo

from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, OuterRef, Prefetch, Subquery
from django.http import Http404, JsonResponse
from django.shortcuts import render, get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .models import DataSoil, DataWeather, Device, Pot, PertumbuhanPot
from .forms import DeviceForm, PotForm, PertumbuhanPotForm

from mqtt_receiver.models import Telemetry

ADC_KERING = 2500
ADC_BASAH = 1200
HISTORY_PAGE_SIZE = 10
HISTORY_STATUS_CHOICES = (
    ("all", "Semua"), ("kering", "Kering"),
    ("normal", "Normal"), ("basah", "Basah"),
)
SOIL_CHANNELS = (17, 18, 19)
SOIL_BADGE_CLASSES = {
    "Basah": "soil-wet",
    "Normal": "soil-normal",
    "Kering": "soil-dry",
}


def natural_pot_sort_key(pot):
    """Urutkan angka pada kode pot dengan pemisah spasi, '-' dan '_' setara."""
    code = pot.kode_pot or ""
    normalized = re.sub(r"[\s_-]+", " ", code.strip().lower())
    parts = tuple(
        int(part) if index % 2 else part
        for index, part in enumerate(re.split(r"(\d+)", normalized))
    )
    # Pot memakai kode_pot sebagai primary key; tidak memiliki field id.
    return parts, code.lower(), pot.pk or ""


def klasifikasi_status_tanah(nilai_adc):
    """Klasifikasikan ADC: lebih tinggi berarti tanah lebih kering."""
    if nilai_adc is None or isinstance(nilai_adc, bool):
        return "Tidak Ada Data"

    try:
        nilai_adc = float(nilai_adc)
    except (TypeError, ValueError):
        return "Tidak Ada Data"
    if not math.isfinite(nilai_adc) or nilai_adc < 0:
        return "Tidak Ada Data"

    if nilai_adc > ADC_KERING:
        return "Kering"
    if nilai_adc < ADC_BASAH:
        return "Basah"
    return "Normal"

def _get_soil_channels(soil_nodes):
    """Klasifikasikan setiap channel secara mandiri, termasuk channel kosong."""
    nodes_by_address = {node.address: node for node in soil_nodes}
    channels = []
    for channel in SOIL_CHANNELS:
        node = nodes_by_address.get(channel)
        adc = node.adc if node is not None else None
        status = klasifikasi_status_tanah(adc)
        if status == "Tidak Ada Data":
            adc = None
            status = None
        channels.append({
            "channel": channel,
            "adc": adc,
            "status": status,
            "badge_class": SOIL_BADGE_CLASSES.get(status, "soil-no-data"),
        })
    return channels


def _get_devices_with_latest_data():
    """Load devices and their latest weather and soil snapshots efficiently."""

    devices = list(
        Device.objects.prefetch_related(
            Prefetch(
                "weather_data",
                queryset=DataWeather.objects.order_by("-diperbarui_pada"),
                to_attr="weather_terbaru",
            ),
            Prefetch(
                "soil_data",
                queryset=DataSoil.objects.order_by("address"),
                to_attr="soil_terbaru",
            ),
        )
    )

    latest_telemetry = {
        row["device_id"]: row["last_seen"]
        for row in Telemetry.objects.filter(
            device_id__in=[device.pk for device in devices]
        ).order_by().values("device_id").annotate(last_seen=Max("received_at"))
    }
    for device in devices:
        device.weather = (
            device.weather_terbaru[0]
            if device.weather_terbaru
            else None
        )

        device.soil = device.soil_terbaru
        device.soil_channels = _get_soil_channels(device.soil)
        received_at = latest_telemetry.get(device.pk)
        device.last_seen = (
            timezone.localtime(received_at, ZoneInfo("Asia/Jakarta"))
            if received_at else None
        )
        device.last_seen_label = (
            device.last_seen.strftime("%d/%m/%Y %H:%M:%S WIB")
            if device.last_seen else "Belum ada telemetry"
        )
        device.edit_url = reverse("administrasi:device_update", args=[device.pk])
        device.delete_url = reverse("administrasi:device_delete", args=[device.pk])

    return devices

def _get_watering_alerts(devices):
    """Peringatan dari snapshot channel kering, terlepas dari status koneksi."""
    return [
        {
            "device_id": device.device_id,
            "channel": soil["channel"],
            "adc": soil["adc"],
            "status": soil["status"],
        }
        for device in devices
        for soil in device.soil_channels
        if soil["status"] == "Kering"
    ]

def _get_sensor_history(status="all", page=1):
    """Filter seluruh riwayat ADC valid sebelum mengambil halaman aktif."""
    active_status = (status or "all").strip().lower()
    if active_status not in dict(HISTORY_STATUS_CHOICES):
        active_status = "all"
    readings = Telemetry.objects.filter(soil_adc__gte=0)
    if active_status == "basah":
        readings = readings.filter(soil_adc__lt=ADC_BASAH)
    elif active_status == "normal":
        readings = readings.filter(soil_adc__gte=ADC_BASAH, soil_adc__lte=ADC_KERING)
    elif active_status == "kering":
        readings = readings.filter(soil_adc__gt=ADC_KERING)
    paginator = Paginator(readings.order_by("-received_at", "-pk"), HISTORY_PAGE_SIZE)
    history_page = paginator.get_page(page)
    history = list(history_page.object_list)
    pots_by_device = {}
    pots = Pot.objects.filter(
        device_terpasang_id__in={item.device_id for item in history}
    ).only("device_terpasang", "kode_pot")
    for pot in sorted(pots, key=natural_pot_sort_key):
        pots_by_device.setdefault(pot.device_terpasang_id, []).append(pot.kode_pot)

    return {
        "pagination": {
            "current_page": history_page.number,
            "total_pages": paginator.num_pages,
            "total_items": paginator.count,
            "has_previous": history_page.has_previous(),
            "has_next": history_page.has_next(),
            "previous_page_number": history_page.previous_page_number() if history_page.has_previous() else None,
            "next_page_number": history_page.next_page_number() if history_page.has_next() else None,
            "active_status": active_status,
        },
        "sensor_history": [
            {
                "id": item.pk,
                "waktu": item.received_at.isoformat(),
                "waktu_label": timezone.localtime(item.received_at).strftime("%d/%m/%Y %H:%M:%S"),
                "device_id": item.device_id,
                # Telemetry lama tidak menyimpan relasi pot saat pengukuran.
                "pots": pots_by_device.get(item.device_id, []),
                "temp": item.temperature,
                "rh": item.air_humidity,
                "adc": item.soil_adc,
                "status_tanah": klasifikasi_status_tanah(item.soil_adc),
            }
            for item in history
        ],
    }


# ==========================================
# KELOLA SENSOR
# ==========================================

def kelola_sensor(request):
    """Ambil perangkat beserta snapshot weather dan soil terakhirnya."""

    devices = _get_devices_with_latest_data()
    watering_alerts = _get_watering_alerts(devices)

    total = len(devices)

    online = sum(
        device.status_koneksi == Device.STATUS_ONLINE
        for device in devices
    )

    context = {
        "devices": devices,
        "watering_alerts": watering_alerts,
        "needs_watering": bool(watering_alerts),
        "total_sensor": total,
        "total_box": total,
        "total_online": online,
        "total_offline": total - online,
        "judul_halaman": "Kelola Sensor",
        "menu_aktif": "kelola_sensor",
        "history_filters": HISTORY_STATUS_CHOICES,
    }
    context.update(_get_sensor_history(request.GET.get("status"), request.GET.get("page")))

    return render(
        request,
        "administrasi/kelola_sensor.html",
        context,
    )


@never_cache
def data_sensor_json(request):
    """Return the latest device and sensor readings for dashboard polling."""

    devices = _get_devices_with_latest_data()
    watering_alerts = _get_watering_alerts(devices)

    payload = {
        "watering_alerts": watering_alerts,
        "needs_watering": bool(watering_alerts),
        "devices": [
            {
                "device_id": device.device_id,
                "status_koneksi": device.status_koneksi,
                "last_seen": device.last_seen.isoformat() if device.last_seen else None,
                "last_seen_label": device.last_seen_label,
                "edit_url": device.edit_url,
                "delete_url": device.delete_url,
                "weather": (
                    {
                        "temp": device.weather.temp,
                        "rh": device.weather.rh,
                        "lux": device.weather.lux,
                    }
                    if device.weather
                    else None
                ),
                "soil": [
                    {
                        "address": node.address,
                        "adc": node.adc,
                    }
                    for node in device.soil
                ],
                "soil_channels": device.soil_channels,
            }
            for device in devices
        ],
        "summary": {
            "total": len(devices),
            "online": sum(
                device.status_koneksi == Device.STATUS_ONLINE
                for device in devices
            ),
            "offline": sum(
                device.status_koneksi == Device.STATUS_OFFLINE
                for device in devices
            ),
        },
    }

    payload.update(_get_sensor_history(request.GET.get("status"), request.GET.get("page")))
    return JsonResponse(payload)


# ==========================================
# KELOLA PERANGKAT
# ==========================================

@require_http_methods(["GET", "POST"])
def device_create(request):
    form = DeviceForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        form.save()
        return redirect("administrasi:kelola_sensor")
    return render(request, "administrasi/device_form.html", {
        "form": form, "judul": "Tambah Perangkat",
    })


@require_http_methods(["GET", "POST"])
def device_update(request, device_id):
    device = get_object_or_404(Device, pk=device_id)
    form = DeviceForm(
        request.POST if request.method == "POST" else None, instance=device,
    )
    if request.method == "POST" and form.is_valid():
        form.save()
        return redirect("administrasi:kelola_sensor")
    return render(request, "administrasi/device_form.html", {
        "form": form, "judul": "Edit Perangkat",
    })


@require_http_methods(["GET", "POST"])
def device_delete(request, device_id):
    device = get_object_or_404(Device, pk=device_id)
    if request.method == "POST":
        # ORM melepas pot (SET_NULL) dan menghapus snapshot (CASCADE).
        # Telemetry memakai identifier teks, sehingga riwayat tetap tersimpan.
        device.delete()
        return redirect("administrasi:kelola_sensor")
    return render(request, "administrasi/device_confirm_delete.html", {
        "device": device,
        "pot_count": device.pots.count(),
        "weather_count": device.weather_data.count(),
        "soil_count": device.soil_data.count(),
    })

# ==========================================
# KELOLA POT
# ==========================================

def pot_list(request):
    """Tampilkan seluruh pot dengan perangkat terkait."""

    pots = sorted(
        _pots_with_growth_summary().select_related("device_terpasang"),
        key=natural_pot_sort_key,
    )

    return render(
        request,
        "administrasi/kelola_pot.html",
        {"pots": pots},
    )


def _pots_with_growth_summary():
    latest = PertumbuhanPot.objects.filter(pot_id=OuterRef("pk")).order_by("-tanggal", "-id")
    return Pot.objects.annotate(
        tinggi_terkini_cm=Subquery(latest.values("tinggi_cm")[:1]),
        jumlah_batang_terkini=Subquery(latest.values("jumlah_batang")[:1]),
        tanggal_update_terakhir=Subquery(latest.values("tanggal")[:1]),
        jumlah_catatan=Count("riwayat_pertumbuhan"),
    )


def _pot_metadata(pot):
    return {
        "kode_pot": pot.pk, "jenis_tanaman": pot.jenis_tanaman,
        "tanggal_tanam": pot.tanggal_tanam.isoformat() if pot.tanggal_tanam else None,
        "umur_hari": max(0, (timezone.localdate() - pot.tanggal_tanam).days) if pot.tanggal_tanam else 0,
        "fase_pertumbuhan": pot.fase_pertumbuhan, "keterangan": pot.keterangan,
    }


def _pot_environment(pot):
    devices = Device.objects.prefetch_related(
        Prefetch("weather_data", to_attr="growth_weather"),
        Prefetch("soil_data", to_attr="growth_soil"),
    )
    if pot.device_terpasang_id:
        device = devices.filter(pk=pot.device_terpasang_id).first()
    else:
        def priority(item):
            snapshots = item.growth_weather + item.growth_soil
            latest = max((row.diperbarui_pada.timestamp() for row in snapshots), default=0)
            return bool(snapshots), item.status_koneksi == Device.STATUS_ONLINE, latest, item.pk
        device = max(devices, key=priority, default=None)
    weather = max(device.growth_weather, key=lambda row: row.diperbarui_pada, default=None) if device else None
    channels = _get_soil_channels(device.growth_soil if device else [])
    statuses = [channel["status"] for channel in channels if channel["status"]]
    dominant = max(("Kering", "Basah", "Normal"), key=statuses.count) if statuses else "Belum ada data"
    def finite(value):
        return value if value is not None and math.isfinite(value) else None
    return {
        "device_id": device.pk if device else None,
        "status_koneksi": device.status_koneksi if device else None,
        "fallback": bool(device and not pot.device_terpasang_id),
        "suhu_c": finite(weather.temp) if weather else None,
        "kelembapan_udara_persen": finite(weather.rh) if weather else None,
        "soil_channels": channels, "status_tanah_dominan": dominant,
    }


@require_http_methods(["GET", "POST"])
def pot_detail(request, kode_pot):
    pot = get_object_or_404(Pot.objects.select_related("device_terpasang"), pk=kode_pot)
    form = PertumbuhanPotForm(request.POST if request.method == "POST" else None, pot=pot)
    if request.method == "POST" and form.is_valid():
        entry = form.save(commit=False)
        entry.pot = pot
        entry.save()
        return redirect("administrasi:pot_detail", kode_pot=pot.pk)
    history = pot.riwayat_pertumbuhan.order_by("-tanggal", "-id")
    return render(request, "administrasi/pot_detail.html", {
        "pot": pot, "umur_hari": _pot_metadata(pot)["umur_hari"],
        "form": form, "riwayat": history, "terkini": history.first(),
    })


@require_http_methods(["GET", "POST"])
def pertumbuhan_update(request, kode_pot, log_id):
    entry = get_object_or_404(PertumbuhanPot.objects.select_related("pot"), pk=log_id, pot_id=kode_pot)
    form = PertumbuhanPotForm(request.POST if request.method == "POST" else None, instance=entry, pot=entry.pot)
    if request.method == "POST" and form.is_valid():
        form.save()
        return redirect("administrasi:pot_detail", kode_pot=kode_pot)
    return render(request, "administrasi/pertumbuhan_form.html", {"form": form, "pot": entry.pot})


@require_http_methods(["GET", "POST"])
def pertumbuhan_delete(request, kode_pot, log_id):
    entry = get_object_or_404(PertumbuhanPot.objects.select_related("pot"), pk=log_id, pot_id=kode_pot)
    if request.method == "POST":
        entry.delete()
        return redirect("administrasi:pot_detail", kode_pot=kode_pot)
    return render(request, "administrasi/pertumbuhan_confirm_delete.html", {"catatan": entry, "pot": entry.pot})


@never_cache
@require_http_methods(["GET"])
def api_pots(request):
    return JsonResponse({"pots": [
        {**_pot_metadata(pot), "tinggi_terkini_cm": pot.tinggi_terkini_cm,
         "jumlah_batang_terkini": pot.jumlah_batang_terkini,
         "tanggal_update_terakhir": pot.tanggal_update_terakhir,
         "jumlah_catatan": pot.jumlah_catatan}
        for pot in sorted(_pots_with_growth_summary(), key=natural_pot_sort_key)
    ]})


@never_cache
@require_http_methods(["GET"])
def api_pot_growth(request, kode_pot):
    pot = Pot.objects.filter(pk=kode_pot).first()
    if pot is None:
        return JsonResponse({"error": "Pot tidak ditemukan."}, status=404)
    history = list(pot.riwayat_pertumbuhan.order_by("tanggal", "id"))
    latest = history[-1] if history else None
    return JsonResponse({
        "pot": _pot_metadata(pot),
        "terkini": {"tinggi_cm": latest.tinggi_cm, "jumlah_batang": latest.jumlah_batang, "tanggal": latest.tanggal} if latest else None,
        "riwayat_pertumbuhan": [
            {"id": row.pk, "tanggal": row.tanggal,
             "hari_ke": (row.tanggal - pot.tanggal_tanam).days if pot.tanggal_tanam else None,
             "tinggi_cm": row.tinggi_cm, "jumlah_batang": row.jumlah_batang}
            for row in history
        ],
        "lingkungan": _pot_environment(pot),
    })


def pot_create(request):
    """Buat pot baru dari form yang valid."""

    form = PotForm(
        request.POST if request.method == "POST" else None
    )

    if request.method == "POST" and form.is_valid():
        form.save()
        return redirect("administrasi:pot_list")

    return render(
        request,
        "administrasi/pot_form.html",
        {
            "form": form,
            "judul": "Tambah Pot",
        },
    )


def pot_update(request, kode_pot):
    """Edit data pot berdasarkan primary key kode_pot."""

    pot = get_object_or_404(
        Pot,
        pk=kode_pot,
    )

    form = PotForm(
        request.POST if request.method == "POST" else None,
        instance=pot,
    )

    if request.method == "POST":
        try:
            with transaction.atomic():
                # SQLite: ambil write lock sebelum validasi agar rename paralel
                # tidak melewati pengecekan duplikasi pada snapshot berbeda.
                if not Pot.objects.filter(pk=kode_pot).update(kode_pot=kode_pot):
                    raise Http404("Pot tidak ditemukan.")
                if form.is_valid():
                    new_code = form.cleaned_data["kode_pot"]
                    # Jangan ModelForm.save(): mengganti PK dapat INSERT pot baru
                    # atau menimpa pot lain. FK SQLite ditunda hingga commit.
                    Pot.objects.filter(pk=kode_pot).update(**{
                        name: form.cleaned_data[name] for name in form.Meta.fields
                    })
                    if new_code != kode_pot:
                        PertumbuhanPot.objects.filter(pot_id=kode_pot).update(pot_id=new_code)
                    return redirect("administrasi:pot_list")
        except IntegrityError:
            form.add_error(None, "Perubahan gagal disimpan karena data terkait berubah. Muat ulang halaman dan coba lagi.")

    return render(
        request,
        "administrasi/pot_form.html",
        {
            "form": form,
            "judul": "Edit Pot",
            "pot": pot,
        },
    )


def pot_delete(request, kode_pot):
    """Hapus pot hanya setelah konfirmasi dikirim dengan POST."""

    pot = get_object_or_404(
        Pot,
        pk=kode_pot,
    )

    if request.method == "POST":
        pot.delete()
        return redirect("administrasi:pot_list")

    return render(
        request,
        "administrasi/pot_confirm_delete.html",
        {"pot": pot},
    )


# ==========================================
# DASHBOARD UTAMA - DATA MQTT
# ==========================================

def dashboard_main(request):
    """Render dashboard utama dengan data telemetry MQTT."""

    # Mengambil data telemetry paling baru
    telemetry = Telemetry.objects.order_by(
        "-received_at"
    ).first()

    # Mengambil 10 data terbaru untuk histori
    latest_history = list(
        Telemetry.objects.order_by("-received_at")[:10]
    )

    # Data untuk tabel histori
    history = latest_history

    # Data untuk grafik (lama ke baru)
    chart_history = [
        {
            "time": timezone.localtime(item.received_at).strftime("%H:%M:%S"),
            "temperature": item.temperature,
            "air_humidity": item.air_humidity,
            "soil_adc": item.soil_adc,
        }
        for item in reversed(latest_history)
    ]

    context = {
        "telemetry": telemetry,
        "history": history,
        "chart_history": chart_history,
    }

    # Debug untuk mengecek data sebelum dikirim ke template
    print("=" * 50)
    print("JUMLAH CHART:", len(chart_history))
    print("ISI CHART:", chart_history)
    print("=" * 50)

    return render(
        request,
        "dashboard/index.html",
        context,
    )


# ==========================================
# API DATA TELEMETRY TERBARU
# ==========================================

def telemetry_latest_json(request):
    """Mengirim data telemetry terbaru dalam format JSON."""

    telemetry = Telemetry.objects.order_by(
        "-received_at"
    ).first()

    if telemetry is None:
        return JsonResponse({
            "available": False,
            "message": "Belum ada data telemetry.",
        })

    return JsonResponse({
        "available": True,
        "device_id": telemetry.device_id,
        "temperature": telemetry.temperature,
        "air_humidity": telemetry.air_humidity,
        "soil_adc": telemetry.soil_adc,
        "pump": telemetry.pump,
        "valve": telemetry.valve,
        "state": telemetry.state,
        "status": telemetry.status,
        "flow_lpm": telemetry.flow_lpm,
        "received_at": telemetry.received_at.isoformat(),
    })
