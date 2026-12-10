
"""View dashboard Modul Administrasi Smart Agriculture."""

from datetime import date, datetime
from io import BytesIO
import math
import re
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, OuterRef, Prefetch, Subquery
from django.http import Http404, JsonResponse, HttpResponse
from django.shortcuts import render, get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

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

def _filtered_sensor_readings(status="all"):
    """Satu sumber filter/urutan untuk HTML, polling JSON, dan export CSV."""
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
    return active_status, readings.order_by("-received_at", "-pk")


def _get_sensor_history(status="all", page=1):
    """Filter seluruh riwayat ADC valid sebelum mengambil halaman aktif."""
    active_status, readings = _filtered_sensor_readings(status)
    paginator = Paginator(readings, HISTORY_PAGE_SIZE)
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

def _excel_response(filename, sheet_name, title, context, headers, rows):
    """Laporan Excel bertipe angka/tanggal, tanpa menjalankan teks sebagai formula."""
    # Habiskan generator query sebelum formatting. Cursor SQLite yang terbuka
    # selama formatting ribuan sel menahan read lock dan menghambat commit MQTT.
    rows = list(rows)
    workbook = Workbook()
    ws = workbook.active
    ws.title = sheet_name
    ws.sheet_view.showGridLines = False
    last_col = get_column_letter(len(headers))
    ws.merge_cells(f"A1:{last_col}1")
    ws.merge_cells(f"A2:{last_col}2")
    ws["A1"] = title
    ws["A1"].font = Font(name="Calibri", size=13, bold=True, color="1B4332")
    ws["A1"].alignment = Alignment(vertical="center", wrap_text=True)
    now = timezone.localtime(timezone.now(), ZoneInfo("Asia/Jakarta"))
    months = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")
    ws["A2"] = f"Dicetak pada: {now.day} {months[now.month - 1]} {now.year}, {now:%H:%M} WIB | {context}"
    ws["A2"].font = Font(name="Calibri", size=11, color="475569")
    ws["A2"].alignment = Alignment(vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 30
    ws.row_dimensions[2].height = 36
    ws.row_dimensions[3].height = 10
    ws.row_dimensions[4].height = 26
    ws.freeze_panes = "A5"
    edge = Side(style="thin", color="D1D5DB")
    border = Border(left=edge, right=edge, top=edge, bottom=edge)
    fills = {color: PatternFill("solid", fgColor=color) for color in
             ("1B4332", "FFFFFF", "F4F9F6", "DBEAFE", "DCFCE7", "FEE2E2")}
    status_colors = {"Basah": "DBEAFE", "Normal": "DCFCE7", "Kering": "FEE2E2"}
    body_font = Font(name="Calibri", size=11, color="1F2937")
    alignments = {name: Alignment(horizontal=name, vertical="center", wrap_text=True)
                  for name in ("left", "center", "right")}
    widths = [len(header) for header in headers]
    for col, header in enumerate(headers, 1):
        cell = ws.cell(4, col, header)
        cell.font = Font(name="Calibri", bold=True, color="FFFFFF")
        cell.fill = fills["1B4332"]
        cell.border = border
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for row_number, values in enumerate(rows, 5):
        height = 22
        for col, value in enumerate(values, 1):
            header = headers[col - 1]
            if value is None or value == "" or (isinstance(value, float) and not math.isfinite(value)):
                value = "-"
            if isinstance(value, str):
                value = ILLEGAL_CHARACTERS_RE.sub("", value)
            cell = ws.cell(row_number, col, value)
            if isinstance(value, str):
                cell.data_type = "s"  # Termasuk teks '=...', bukan formula Excel.
            cell.font = body_font
            cell.border = border
            cell.fill = fills["FFFFFF" if row_number % 2 else "F4F9F6"]
            alignment = "left"
            display = str(value)
            if isinstance(value, datetime):
                cell.number_format = 'dd/mm/yyyy hh:mm:ss "WIB"'
                display = value.strftime("%d/%m/%Y %H:%M:%S WIB")
                alignment = "center"
            elif isinstance(value, date):
                cell.number_format = "dd/mm/yyyy"
                display = value.strftime("%d/%m/%Y")
                alignment = "center"
            elif isinstance(value, (int, float)):
                cell.number_format = "0.0" if any(term in header for term in ("Tinggi", "Suhu", "Kelembapan")) else "0"
                display = format(value, ".1f") if cell.number_format == "0.0" else str(value)
                alignment = "center" if header == "No" else "right"
            elif header == "Kode Pot" or header.startswith(("Fase", "Kondisi", "Tanggal", "Update")):
                alignment = "center"
            if header.startswith("Kondisi Tanah") and value in status_colors:
                cell.fill = fills[status_colors[value]]
            cell.alignment = alignments[alignment]
            widths[col - 1] = max(widths[col - 1], max(map(len, display.splitlines()), default=0))
            height = max(height, 16 * max(1, len(display.splitlines())))
        ws.row_dimensions[row_number].height = min(height, 409)
    for col, width in enumerate(widths, 1):
        # Excel membatasi lebar kolom hingga 255 karakter; teks panjang tetap wrap.
        ws.column_dimensions[get_column_letter(col)].width = min(max(width + 5, 12), 255)
    ws.auto_filter.ref = f"A4:{last_col}{max(4, ws.max_row)}"
    ws.print_title_rows = "1:4"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A3
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = content_disposition_header(True, filename)
    return response


@never_cache
@require_http_methods(["GET"])
def export_pots_csv(request):
    pots = sorted(_pots_with_growth_summary().select_related("device_terpasang"), key=natural_pot_sort_key)
    rows = (
        [number, pot.pk, pot.jenis_tanaman, pot.tanggal_tanam, _pot_metadata(pot)["umur_hari"],
         pot.get_fase_pertumbuhan_display(), pot.device_terpasang_id, pot.keterangan,
         pot.tanggal_update_terakhir, pot.tinggi_terkini_cm, pot.jumlah_batang_terkini, pot.jumlah_catatan]
        for number, pot in enumerate(pots, start=1)
    )
    return _excel_response(f"rekap_semua_pot_{timezone.localdate():%Y%m%d}.xlsx",
        "Rekap Semua Pot", "REKAP DATA SELURUH POT TANAMAN HANJELI", f"Jumlah pot: {len(pots)}", [
        "No", "Kode Pot", "Jenis Tanaman", "Tanggal Tanam", "Umur (Hari)", "Fase Pertumbuhan",
        "Perangkat Terpasang", "Keterangan", "Update Terakhir", "Tinggi Terkini (cm)",
        "Jumlah Batang", "Total Catatan",
    ], rows)


@never_cache
@require_http_methods(["GET"])
def export_pot_growth_csv(request, kode_pot):
    pot = get_object_or_404(Pot, pk=kode_pot)
    history = pot.riwayat_pertumbuhan.order_by("tanggal", "id")
    rows = (
        [number, pot.pk, pot.jenis_tanaman, pot.tanggal_tanam, pot.get_fase_pertumbuhan_display(),
         row.tanggal, (row.tanggal - pot.tanggal_tanam).days if pot.tanggal_tanam else None,
         row.tinggi_cm, row.jumlah_batang]
        for number, row in enumerate(history.iterator(chunk_size=2000), 1)
    )
    safe_code = re.sub(r"[^A-Za-z0-9_-]+", "_", pot.pk)
    return _excel_response(f"riwayat_pertumbuhan_{safe_code}_{timezone.localdate():%Y%m%d}.xlsx",
        "Riwayat Pertumbuhan", f"RIWAYAT PERTUMBUHAN TANAMAN — {pot.pk.upper()}",
        f"Jenis tanaman: {pot.jenis_tanaman} | Tanggal tanam: {pot.tanggal_tanam:%d/%m/%Y}", [
        "No", "Kode Pot", "Jenis Tanaman", "Tanggal Tanam", "Fase Pertumbuhan", "Tanggal Pengukuran",
        "Hari Ke-", "Tinggi Tanaman (cm)", "Jumlah Batang",
    ], rows)


def _historical_soil_channels(payload):
    """Baca channel pada saat telemetry diterima; jangan campur snapshot saat ini."""
    soil = payload.get("soil") if isinstance(payload, dict) else None
    nodes = soil.get("nodes") if isinstance(soil, dict) else None
    readings = []
    if isinstance(nodes, list):
        for node in nodes:
            if not isinstance(node, dict) or type(node.get("address")) is not int:
                continue
            if node["address"] in SOIL_CHANNELS:
                readings.append(SimpleNamespace(
                    address=node["address"], adc=None if node.get("online") is False else node.get("adc"),
                ))
    return _get_soil_channels(readings)


@never_cache
@require_http_methods(["GET"])
def export_sensor_csv(request):
    active_status, readings = _filtered_sensor_readings(request.GET.get("status"))

    def rows():
        for number, item in enumerate(readings.only(
            "device_id", "received_at", "temperature", "air_humidity", "raw_payload",
        ).iterator(chunk_size=2000), 1):
            row = [number, timezone.localtime(item.received_at, ZoneInfo("Asia/Jakarta")).replace(tzinfo=None),
                   item.device_id, item.temperature, item.air_humidity]
            for channel in _historical_soil_channels(item.raw_payload):
                row.extend([channel["adc"], channel["status"]])
            yield row

    return _excel_response(f"rekap_data_sensor_{timezone.localdate():%Y%m%d}.xlsx",
        "Rekap Data Sensor", "REKAP DATA PEMBACAAN SENSOR IOT",
        f"Filter status riwayat: {dict(HISTORY_STATUS_CHOICES)[active_status]} | Semua halaman | Waktu WIB", [
        "No", "Waktu Pembacaan", "ID Perangkat", "Suhu Udara (°C)", "Kelembapan Udara (%)",
        "Nilai ADC Ch 17", "Kondisi Tanah Ch 17", "Nilai ADC Ch 18", "Kondisi Tanah Ch 18", "Nilai ADC Ch 19", "Kondisi Tanah Ch 19",
    ], rows())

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
