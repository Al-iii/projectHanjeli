
"""View dashboard Modul Administrasi Smart Agriculture."""

import math
from zoneinfo import ZoneInfo

from django.core.paginator import Paginator
from django.db.models import Max, Prefetch
from django.http import JsonResponse
from django.shortcuts import render, get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .models import DataSoil, DataWeather, Device, Pot
from .forms import DeviceForm, PotForm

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
    for device_id, kode_pot in Pot.objects.filter(
        device_terpasang_id__in={item.device_id for item in history}
    ).values_list("device_terpasang_id", "kode_pot"):
        pots_by_device.setdefault(device_id, []).append(kode_pot)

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

    pots = Pot.objects.select_related(
        "device_terpasang"
    ).all()

    return render(
        request,
        "administrasi/kelola_pot.html",
        {"pots": pots},
    )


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

    if request.method == "POST" and form.is_valid():
        form.save()
        return redirect("administrasi:pot_list")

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
