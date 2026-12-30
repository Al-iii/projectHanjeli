
"""View dashboard Modul Administrasi Smart Agriculture."""

from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from io import BytesIO
import math
import re
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Max, OuterRef, Prefetch, Q, Subquery
from django.http import Http404, JsonResponse, HttpResponse
from django.shortcuts import render, get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.http import content_disposition_header, urlencode
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from .auth import json_login_required, staff_required, staff_required_to_write
from .models import DataSoil, DataWeather, Device, Pot, PertumbuhanPot
from .forms import DeviceForm, PotForm, PertumbuhanPotForm
from .templatetags.format_id import angka_id, tgl_id, waktu_id

from digitaltwin import config as twin_config
from hanjeli import thresholds
from mqtt_receiver.models import Telemetry

ADC_KERING = thresholds.SOIL_ADC_DRY
ADC_BASAH = thresholds.SOIL_ADC_WET

WIB = ZoneInfo("Asia/Jakarta")

HISTORY_PAGE_SIZE = 10
# Filter Kondisi Tanah: dicek pada minimal satu channel 17/18/19.
SOIL_STATUS_FILTER_CHOICES = (
    ("all", "Semua Kondisi"), ("Basah", "Basah"),
    ("Normal", "Normal"), ("Kering", "Kering"),
)
SOIL_CHANNELS = (17, 18, 19)
# Jumlah posisi list raw_payload["soil"]["nodes"] yang diperiksa filter SQL.
# Firmware mengirim 3 node; batas ini memberi ruang untuk node tambahan.
SOIL_NODE_SCAN_LIMIT = 8
# Batas atas "Kering" di SQL agar nilai teks/boolean JSON tidak lolos.
SOIL_ADC_UPPER_GUARD = 1e300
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
            waktu_id(device.last_seen) if device.last_seen else "Belum ada telemetry"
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

FILTER_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _parse_filter_date(value):
    """Tanggal YYYY-MM-DD valid, selain itu None (diabaikan tanpa error)."""
    value = (value or "").strip()
    if not FILTER_DATE_RE.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _wib_day_start(day):
    """Awal hari WIB dalam UTC; None bila di luar rentang datetime (mis. 0001-01-01)."""
    try:
        return datetime.combine(day, time.min, tzinfo=WIB).astimezone(dt_timezone.utc)
    except OverflowError:
        return None


def _soil_condition_q(status):
    """
    Q: minimal satu channel tanah (17/18/19) pada raw_payload memenuhi kondisi.

    Payload menyimpan node sebagai list ({"address", "adc", "online"}) dengan
    urutan bebas, jadi setiap posisi list diperiksa. Node offline diabaikan,
    sama seperti tampilan riwayat. Setiap kondisi memakai batas bawah DAN atas:
    di SQLite nilai teks/boolean JSON selalu "lebih besar" dari angka, sehingga
    batas atas mencegah nilai non-angka ikut lolos.
    """
    bounds = {
        "Basah": {"gte": 0, "lt": ADC_BASAH},
        "Normal": {"gte": ADC_BASAH, "lte": ADC_KERING},
        "Kering": {"gt": ADC_KERING, "lt": SOIL_ADC_UPPER_GUARD},
    }[status]
    condition = Q()
    for index in range(SOIL_NODE_SCAN_LIMIT):
        node = f"raw_payload__soil__nodes__{index}__"
        condition |= (
            Q(**{f"{node}address__in": SOIL_CHANNELS})
            & (Q(**{f"{node}online__isnull": True}) | ~Q(**{f"{node}online": False}))
            & Q(**{f"{node}adc__{lookup}": value for lookup, value in bounds.items()})
        )
    return condition


def _get_filtered_sensor_queryset(request):
    """
    Satu-satunya sumber filter & urutan untuk /sensor/, /sensor/data/, dan
    /sensor/export-csv/. Mengembalikan (filter aktif yang sudah dinormalisasi,
    queryset Telemetry terurut terbaru lebih dulu).
    """
    params = request.GET
    raw_status = (params.get("status") or "").strip().lower()
    status = next(
        (value for value, _ in SOIL_STATUS_FILTER_CHOICES if value.lower() == raw_status),
        "all",
    )
    start = _parse_filter_date(params.get("start_date"))
    end = _parse_filter_date(params.get("end_date"))

    readings = Telemetry.objects.all()
    if status != "all":
        readings = readings.filter(_soil_condition_q(status))
    lower = _wib_day_start(start) if start else None
    if lower:
        readings = readings.filter(received_at__gte=lower)
    # Inklusif hingga 23:59:59.999999 WIB pada tanggal akhir.
    upper = _wib_day_start(end + timedelta(days=1)) if end and end < date.max else None
    if upper:
        readings = readings.filter(received_at__lt=upper)

    filters = {
        "status": status,
        "start_date": start.isoformat() if start else "",
        "end_date": end.isoformat() if end else "",
    }
    return filters, readings.order_by("-received_at", "-pk")


def _filter_query_string(filters):
    """Query string filter aktif (tanpa page) untuk tautan Export Excel."""
    return urlencode({key: value for key, value in filters.items() if value})


def _filter_summary(filters):
    """Ringkasan filter untuk sub-judul laporan Excel."""
    status_label = dict(SOIL_STATUS_FILTER_CHOICES)[filters["status"]]
    start, end = filters["start_date"], filters["end_date"]
    if start and end:
        tanggal = f"{tgl_id(start)} s.d. {tgl_id(end)}"
    elif start:
        tanggal = f"sejak {tgl_id(start)}"
    elif end:
        tanggal = f"s.d. {tgl_id(end)}"
    else:
        tanggal = "Semua Tanggal"
    return f"Filter: Kondisi={status_label} | Tanggal={tanggal}"


def _get_sensor_history(request):
    """Terapkan filter ke seluruh riwayat sebelum mengambil halaman aktif."""
    filters, readings = _get_filtered_sensor_queryset(request)
    paginator = Paginator(readings, HISTORY_PAGE_SIZE)
    history_page = paginator.get_page(request.GET.get("page"))
    history = list(history_page.object_list)
    pots_by_device = {}
    pots = Pot.objects.filter(
        device_terpasang_id__in={item.device_id for item in history}
    ).only("device_terpasang", "kode_pot")
    for pot in sorted(pots, key=natural_pot_sort_key):
        pots_by_device.setdefault(pot.device_terpasang_id, []).append(pot.kode_pot)

    total_count = paginator.count
    return {
        "total_count": total_count,
        "filters": filters,
        "filter_query": _filter_query_string(filters),
        "pagination": {
            "current_page": history_page.number,
            "total_pages": paginator.num_pages,
            "total_items": total_count,
            "start_index": history_page.start_index() if total_count else 0,
            "end_index": history_page.end_index() if total_count else 0,
            "has_previous": history_page.has_previous(),
            "has_next": history_page.has_next(),
            "previous_page_number": history_page.previous_page_number() if history_page.has_previous() else None,
            "next_page_number": history_page.next_page_number() if history_page.has_next() else None,
            "active_status": filters["status"],
            "start_date": filters["start_date"],
            "end_date": filters["end_date"],
        },
        "sensor_history": [
            {
                "id": item.pk,
                "waktu": item.received_at.isoformat(),
                "waktu_label": waktu_id(item.received_at),
                "device_id": item.device_id,
                # Telemetry lama tidak menyimpan relasi pot saat pengukuran.
                "pots": pots_by_device.get(item.device_id, []),
                "temp": item.temperature,
                "rh": item.air_humidity,
                # Kondisi per channel saat telemetry diterima (sama dengan Excel).
                "soil_channels": _historical_soil_channels(item.raw_payload),
            }
            for item in history
        ],
    }


# ==========================================
# KELOLA SENSOR
# ==========================================

@login_required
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
        "status_filter_choices": SOIL_STATUS_FILTER_CHOICES,
    }
    context.update(_get_sensor_history(request))

    return render(
        request,
        "administrasi/kelola_sensor.html",
        context,
    )


@never_cache
@json_login_required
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

    history = _get_sensor_history(request)
    history.pop("filter_query")
    payload.update(history)
    return JsonResponse(payload)


# ==========================================
# KELOLA PERANGKAT
# ==========================================

@staff_required
@require_http_methods(["GET", "POST"])
def device_create(request):
    form = DeviceForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        form.save()
        return redirect("administrasi:kelola_sensor")
    return render(request, "administrasi/device_form.html", {
        "form": form, "judul": "Tambah Perangkat",
    })


@staff_required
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


@staff_required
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
    ws["A2"] = f"Dicetak pada: {tgl_id(now)}, {now:%H:%M} WIB | {context}"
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
@login_required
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
        "Rekap Semua Pot", "REKAP DATA SELURUH POT TANAMAN HANJELI", f"Jumlah pot: {angka_id(len(pots))}", [
        "No", "Kode Pot", "Jenis Tanaman", "Tanggal Tanam", "Umur (Hari)", "Fase Pertumbuhan",
        "Perangkat Terpasang", "Keterangan", "Update Terakhir", "Tinggi Terkini (cm)",
        "Jumlah Batang", "Total Catatan",
    ], rows)


@never_cache
@login_required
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
        f"Jenis tanaman: {pot.jenis_tanaman} | Tanggal tanam: {tgl_id(pot.tanggal_tanam)}", [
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
                adc = node.get("adc")
                # Hanya angka JSON yang dianggap ADC (sama dengan filter SQL);
                # teks seperti "3000" atau boolean dianggap tidak ada data.
                if node.get("online") is False or not isinstance(adc, (int, float)):
                    adc = None
                readings.append(SimpleNamespace(address=node["address"], adc=adc))
    return _get_soil_channels(readings)


@never_cache
@login_required
@require_http_methods(["GET"])
def export_sensor_csv(request):
    # Queryset identik dengan tabel web (helper yang sama), tanpa paginasi.
    filters, readings = _get_filtered_sensor_queryset(request)
    readings = list(readings.only(
        "device_id", "received_at", "temperature", "air_humidity", "raw_payload",
    ).iterator(chunk_size=2000))

    def rows():
        for number, item in enumerate(readings, 1):
            row = [number, timezone.localtime(item.received_at, WIB).replace(tzinfo=None),
                   item.device_id, item.temperature, item.air_humidity]
            for channel in _historical_soil_channels(item.raw_payload):
                row.extend([channel["adc"], channel["status"]])
            yield row

    return _excel_response(f"rekap_data_sensor_{timezone.localdate():%Y%m%d}.xlsx",
        "Rekap Data Sensor", "REKAP DATA PEMBACAAN SENSOR IOT",
        f"{_filter_summary(filters)} | Total {angka_id(len(readings))} pembacaan | Semua halaman | Waktu WIB", [
        "No", "Waktu Pembacaan", "ID Perangkat", "Suhu Udara (°C)", "Kelembapan Udara (%)",
        "Nilai ADC Ch 17", "Kondisi Tanah Ch 17", "Nilai ADC Ch 18", "Kondisi Tanah Ch 18", "Nilai ADC Ch 19", "Kondisi Tanah Ch 19",
    ], rows())

@login_required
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


@staff_required_to_write
@require_http_methods(["GET", "POST"])
def pot_detail(request, kode_pot):
    pot = get_object_or_404(Pot.objects.select_related("device_terpasang"), pk=kode_pot)
    form = PertumbuhanPotForm(request.POST if request.method == "POST" else None, pot=pot)
    if request.method == "POST" and form.is_valid():
        entry = form.save(commit=False)
        entry.pot = pot
        entry.save()
        return redirect("administrasi:pot_detail", kode_pot=pot.pk)
    # Satu query, kronologis naik: dasar delta, KPI, dan grafik.
    chronological = _with_growth_deltas(pot.riwayat_pertumbuhan.order_by("tanggal", "id"))
    # Tabel: terbaru di atas, delta tetap hasil perhitungan kronologis naik.
    newest_first = chronological[::-1]
    riwayat = Paginator(newest_first, GROWTH_HISTORY_PAGE_SIZE).get_page(request.GET.get("page"))
    return render(request, "administrasi/pot_detail.html", {
        "pot": pot, "umur_hari": _pot_metadata(pot)["umur_hari"],
        "form": form, "riwayat": riwayat, "terkini": newest_first[0] if newest_first else None,
        "progres": _growth_progress(chronological),
        "grafik_pertumbuhan": [
            {
                "tanggal": row.tanggal.isoformat(),
                "label": tgl_id(row.tanggal),
                "hari_ke": (row.tanggal - pot.tanggal_tanam).days if pot.tanggal_tanam else None,
                "tinggi_cm": row.tinggi_cm,
                "jumlah_batang": row.jumlah_batang,
                "delta_tinggi": row.delta_tinggi,
                "delta_batang": row.delta_batang,
                "delta_hari": row.delta_hari,
            }
            for row in chronological
        ],
    })


GROWTH_HISTORY_PAGE_SIZE = 10


def _round_delta(value):
    """Bulatkan ke 1 desimal (presisi tampilan tinggi) tanpa menghasilkan -0.0."""
    return round(value, 1) + 0.0


def _with_growth_deltas(history):
    """
    Lampirkan selisih terhadap pengukuran TEPAT sebelumnya (urutan tanggal, id naik).
    Pengukuran pertama: delta None. Mengembalikan list kronologis naik.
    """
    rows = list(history)
    previous = None
    for row in rows:
        row.delta_tinggi = _round_delta(row.tinggi_cm - previous.tinggi_cm) if previous else None
        row.delta_batang = row.jumlah_batang - previous.jumlah_batang if previous else None
        row.delta_hari = (row.tanggal - previous.tanggal).days if previous else None
        previous = row
    return rows


def _growth_progress(chronological):
    """KPI singkat dari riwayat kronologis naik (None bila tidak ada pembanding)."""
    if not chronological:
        return None
    first, last = chronological[0], chronological[-1]
    multiple = len(chronological) > 1
    return {
        "total_pengukuran": len(chronological),
        "tinggi_awal": first.tinggi_cm,
        "tinggi_terakhir": last.tinggi_cm,
        "kenaikan_tinggi_total": _round_delta(last.tinggi_cm - first.tinggi_cm) if multiple else None,
        "kenaikan_tinggi_terakhir": last.delta_tinggi,
        "batang_awal": first.jumlah_batang,
        "batang_terakhir": last.jumlah_batang,
        "selisih_batang_total": last.jumlah_batang - first.jumlah_batang if multiple else None,
        "selisih_batang_terakhir": last.delta_batang,
        "tanggal_awal": first.tanggal,
        "tanggal_terakhir": last.tanggal,
        "rentang_hari": (last.tanggal - first.tanggal).days,
        "selisih_hari_terakhir": last.delta_hari,
    }


@staff_required
@require_http_methods(["GET", "POST"])
def pertumbuhan_update(request, kode_pot, log_id):
    entry = get_object_or_404(PertumbuhanPot.objects.select_related("pot"), pk=log_id, pot_id=kode_pot)
    form = PertumbuhanPotForm(request.POST if request.method == "POST" else None, instance=entry, pot=entry.pot)
    if request.method == "POST" and form.is_valid():
        form.save()
        return redirect("administrasi:pot_detail", kode_pot=kode_pot)
    return render(request, "administrasi/pertumbuhan_form.html", {"form": form, "pot": entry.pot})


@staff_required
@require_http_methods(["GET", "POST"])
def pertumbuhan_delete(request, kode_pot, log_id):
    entry = get_object_or_404(PertumbuhanPot.objects.select_related("pot"), pk=log_id, pot_id=kode_pot)
    if request.method == "POST":
        entry.delete()
        return redirect("administrasi:pot_detail", kode_pot=kode_pot)
    return render(request, "administrasi/pertumbuhan_confirm_delete.html", {"catatan": entry, "pot": entry.pot})


# ==========================================
# INPUT MASSAL PERTUMBUHAN POT
# ==========================================

BULK_TINGGI_PREFIX = "tinggi_cm::"
BULK_BATANG_PREFIX = "jumlah_batang::"


class _BulkInputError(Exception):
    """Batalkan transaksi input massal saat pemeriksaan ulang menemukan duplikat."""


def _bulk_rows(pots, data=None):
    """Satu baris per pot (urutan alami) beserta nilai isian & ringkasan terakhir."""
    data = data or {}
    return [
        {
            "pot": pot,
            "index": index,
            "tinggi_name": f"{BULK_TINGGI_PREFIX}{pot.pk}",
            "batang_name": f"{BULK_BATANG_PREFIX}{pot.pk}",
            "tinggi": (data.get(f"{BULK_TINGGI_PREFIX}{pot.pk}") or "").strip(),
            "batang": (data.get(f"{BULK_BATANG_PREFIX}{pot.pk}") or "").strip(),
            "errors": [],
            "duplicate": False,
        }
        for index, pot in enumerate(pots, 1)
    ]


def _duplicate_error(pot, tanggal):
    return (
        f"Pengukuran {pot.pk} untuk tanggal {tgl_id(tanggal)} sudah ada. "
        "Ubah data tersebut lewat halaman detail pot."
    )


@staff_required
@require_http_methods(["GET", "POST"])
def input_massal_pertumbuhan(request):
    """Catat pertumbuhan banyak pot sekaligus dalam satu transaksi (semua atau tidak sama sekali)."""
    # Satu query: pot + ringkasan pengukuran terakhir (Subquery), lalu urutan alami.
    pots = sorted(_pots_with_growth_summary(), key=natural_pot_sort_key)
    today = timezone.localdate(timezone.now(), WIB)
    context = {
        "judul": "Input Massal Pertumbuhan Pot",
        "tanggal": today.isoformat(),
        "tanggal_error": "",
        "global_errors": [],
        "warning": "",
    }

    if request.method == "GET":
        context["rows"] = _bulk_rows(pots)
        return render(request, "administrasi/input_massal_pertumbuhan.html", context)

    rows = _bulk_rows(pots, request.POST)
    context["rows"] = rows
    raw_tanggal = (request.POST.get("tanggal") or "").strip()
    context["tanggal"] = raw_tanggal
    tanggal = _parse_filter_date(raw_tanggal)
    if tanggal is None:
        context["tanggal_error"] = (
            "Tanggal pengukuran wajib diisi dengan format YYYY-MM-DD yang valid."
        )

    # Isian untuk pot yang sudah tidak ada (dihapus/di-rename setelah halaman dibuka)
    # tidak boleh hilang diam-diam.
    known = {pot.pk for pot in pots}
    for key, value in request.POST.items():
        for prefix in (BULK_TINGGI_PREFIX, BULK_BATANG_PREFIX):
            code = key[len(prefix):] if key.startswith(prefix) else None
            if code is not None and code not in known and value.strip():
                message = f"Pot {code} tidak ditemukan lagi. Muat ulang halaman lalu isi kembali."
                if message not in context["global_errors"]:
                    context["global_errors"].append(message)

    filled = []
    for row in rows:
        if not row["tinggi"] and not row["batang"]:
            continue  # Baris kosong dilewati.
        if not row["tinggi"] or not row["batang"]:
            row["errors"].append(
                "Isi tinggi tanaman dan jumlah batang sekaligus, atau kosongkan keduanya."
            )
            continue
        # Aturan validasi sama persis dengan form tambah pengukuran di detail pot.
        form = PertumbuhanPotForm({
            "tanggal": tanggal.isoformat() if tanggal else today.isoformat(),
            "tinggi_cm": row["tinggi"],
            "jumlah_batang": row["batang"],
        }, pot=row["pot"])
        if form.is_valid():
            if tanggal:
                filled.append((row, form.cleaned_data))
        else:
            for field in ("tinggi_cm", "jumlah_batang", "tanggal"):
                if field == "tanggal" and tanggal is None:
                    continue  # Kesalahan tanggal global sudah ditampilkan di atas.
                row["errors"].extend(form.errors.get(field, []))

    if tanggal and filled:
        existing = set(PertumbuhanPot.objects.filter(
            tanggal=tanggal, pot_id__in=[row["pot"].pk for row, _ in filled],
        ).values_list("pot_id", flat=True))
        for row, _ in filled:
            if row["pot"].pk in existing:
                row["errors"].append(_duplicate_error(row["pot"], tanggal))
                row["duplicate"] = True

    has_errors = bool(context["tanggal_error"] or context["global_errors"] or any(row["errors"] for row in rows))
    if not has_errors and not filled:
        context["warning"] = "Belum ada pot yang diisi. Isi tinggi tanaman dan jumlah batang minimal untuk satu pot."
        return render(request, "administrasi/input_massal_pertumbuhan.html", context)

    if not has_errors:
        try:
            with transaction.atomic():
                codes = [row["pot"].pk for row, _ in filled]
                # SQLite: ambil write lock lebih dulu (UPDATE tanpa perubahan nilai),
                # lalu periksa ulang agar input bersamaan tidak membuat duplikat.
                Pot.objects.filter(pk__in=codes).update(jenis_tanaman=F("jenis_tanaman"))
                duplicates = set(PertumbuhanPot.objects.select_for_update().filter(
                    tanggal=tanggal, pot_id__in=codes,
                ).values_list("pot_id", flat=True))
                if duplicates:
                    for row, _ in filled:
                        if row["pot"].pk in duplicates:
                            row["errors"].append(_duplicate_error(row["pot"], tanggal))
                            row["duplicate"] = True
                    raise _BulkInputError
                PertumbuhanPot.objects.bulk_create([
                    PertumbuhanPot(
                        pot=row["pot"], tanggal=tanggal,
                        tinggi_cm=data["tinggi_cm"], jumlah_batang=data["jumlah_batang"],
                    )
                    for row, data in filled
                ])
        except (_BulkInputError, IntegrityError):
            if not any(row["errors"] for row in rows):
                context["global_errors"].append(
                    "Penyimpanan dibatalkan karena data berubah saat disimpan. Periksa kembali lalu simpan ulang."
                )
        else:
            messages.success(
                request,
                f"Berhasil menyimpan pengukuran {len(filled)} pot untuk tanggal {tgl_id(tanggal)}.",
            )
            return redirect("administrasi:pot_list")

    # Ada kesalahan: tidak ada yang tersimpan, seluruh isian dikembalikan utuh.
    context["error_count"] = sum(bool(row["errors"]) for row in rows)
    return render(request, "administrasi/input_massal_pertumbuhan.html", context)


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


@staff_required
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


@staff_required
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


@staff_required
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
    """Dashboard sekaligus Digital Twin; data diisi lewat API digitaltwin."""
    return render(request, "dashboard/index.html", {
        "telemetry": Telemetry.objects.order_by("-received_at", "-pk").first(),
        "poll_interval_ms": twin_config.POLL_INTERVAL_MS,
    })


# ==========================================
# API DATA TELEMETRY TERBARU
# ==========================================

@never_cache
@json_login_required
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
