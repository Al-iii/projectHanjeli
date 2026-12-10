"""Logika murni (tanpa HTTP) untuk Digital Twin."""

import math

from django.utils import timezone

from mqtt_receiver import readings

from . import config

LEVEL_OK, LEVEL_WARN, LEVEL_BAD, LEVEL_NONE = "ok", "warn", "bad", "unknown"
LEVEL_LABEL = {
    LEVEL_OK: "Normal",
    LEVEL_WARN: "Perlu diperhatikan",
    LEVEL_BAD: "Tidak normal",
    LEVEL_NONE: "Tidak ada data",
}


def _valid(value):
    return (
        value is not None
        and not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
    )


def evaluate(value, ranges):
    """Kembalikan level (ok/warn/bad/unknown) untuk satu nilai."""
    if not _valid(value):
        return LEVEL_NONE
    lo, hi = ranges["normal"]
    if lo <= value <= hi:
        return LEVEL_OK
    lo, hi = ranges["warn"]
    if lo <= value <= hi:
        return LEVEL_WARN
    return LEVEL_BAD


def soil_percent(adc):
    """
    Konversi ADC ke persen kelembapan tanah (0-100) memakai kalibrasi.
    Return (persen, di_luar_rentang). Persen None jika ADC tidak valid.
    """
    if not _valid(adc):
        return None, False
    dry, wet = config.SOIL_ADC_DRY, config.SOIL_ADC_WET
    if dry is None or wet is None or dry == wet:
        return None, False
    raw = (dry - adc) / (dry - wet) * 100.0
    out_of_range = raw < 0 or raw > 100
    return round(min(100.0, max(0.0, raw)), 1), out_of_range


def _param(value, unit, ranges, key):
    level = evaluate(value, ranges)
    return {
        "key": key,
        "value": value if _valid(value) else None,
        "unit": unit,
        "level": level,
        "label": LEVEL_LABEL[level],
        "range_normal": list(ranges["normal"]),
        "range_warn": list(ranges["warn"]),
    }


def thresholds_payload():
    """Batas min/max tiap grafik. 'critical_*' = batas luar (kritis)."""
    def env(ranges):
        return {"min": ranges["normal"][0], "max": ranges["normal"][1],
                "critical_min": ranges["warn"][0], "critical_max": ranges["warn"][1],
                "min_label": "Min", "max_label": "Maks"}

    return {
        "temperature": env(config.TEMP_RANGES),
        "air_humidity": env(config.RH_RANGES),
        "soil_adc": {"min": config.SOIL_ADC_WET, "max": config.SOIL_ADC_DRY,
                     "critical_min": None, "critical_max": None,
                     "min_label": "Batas basah", "max_label": "Batas kering"},
    }


def soil_status(adc):
    """(label, level) untuk satu nilai ADC. ADC lebih tinggi = lebih kering."""
    if not _valid(adc):
        return "Tidak ada data", LEVEL_NONE
    if adc > config.SOIL_ADC_DRY:
        return "Kering (di atas batas)", LEVEL_BAD
    if adc < config.SOIL_ADC_WET:
        return "Basah (di bawah batas)", LEVEL_WARN
    return "Normal", LEVEL_OK


def _soil_entry(adc, **extra):
    label, level = soil_status(adc)
    return {"adc": adc, "label": label, "level": level, **extra}


def _onoff(v):
    return "--" if v is None else ("ON" if v else "OFF")


def irrigation_status(telemetry, live):
    """
    Status penyiraman dari telemetry aktual (pompa/katup).
    Jika data tidak real-time, status TIDAK diketahui: air tidak disimulasikan
    seolah-olah sedang menyala.
    """
    if telemetry is None:
        return {"state": "unknown", "active": False, "label": "Belum ada data telemetry",
                "detail": "", "pump": None, "valve": None, "flow_lpm": None, "mode": ""}
    values = {"pump": telemetry.pump, "valve": telemetry.valve}
    known = [values[k] for k in config.IRRIGATION_ACTIVE_WHEN if values.get(k) is not None]
    if not live:
        state, label = "unknown", "Status tidak diketahui (data tidak diperbarui)"
    elif not known:
        state, label = "unknown", "Status pompa/katup tidak tersedia"
    elif any(known):
        on = [n for n, k in (("Pompa menyala", "pump"), ("Katup terbuka", "valve"))
              if k in config.IRRIGATION_ACTIVE_WHEN and values[k]]
        state, label = "on", "Penyiraman berjalan: " + " · ".join(on)
    else:
        state, label = "off", "Tidak sedang menyiram"
    flow = telemetry.flow_lpm
    detail = "Pompa: %s · Katup: %s · Aliran: %s" % (
        _onoff(telemetry.pump), _onoff(telemetry.valve),
        "--" if flow is None else "%.1f L/menit" % flow)
    if telemetry.state:
        detail += " · Mode: %s" % telemetry.state
    return {"state": state, "active": state == "on", "label": label, "detail": detail,
            "pump": telemetry.pump, "valve": telemetry.valve, "flow_lpm": flow,
            "mode": telemetry.state}


def build_sensor_payload(telemetry, now=None):
    """Susun payload JSON dari satu baris Telemetry (atau None)."""
    now = now or timezone.now()
    if telemetry is None:
        return {
            "available": False,
            "connection": {"state": "none", "label": "Belum ada data telemetry"},
            "irrigation": irrigation_status(None, False),
            "poll_interval_ms": config.POLL_INTERVAL_MS,
        }

    age = max(0, int((now - telemetry.received_at).total_seconds()))
    live = age <= config.STALE_AFTER_SECONDS

    sensors = readings.soil_readings(telemetry)
    average = readings.soil_average(sensors)
    valid_count = sum(v is not None for v in sensors.values())
    # Payload tanpa daftar node (data lama/manual): pakai ADC tunggal yang tersimpan.
    has_nodes = readings.has_soil_nodes(telemetry)
    soil_adc = average if has_nodes else telemetry.soil_adc

    pct, out_of_range = soil_percent(soil_adc)
    # ADC di luar kalibrasi: persen tidak ditampilkan karena tidak bisa dipercaya.
    soil = _param(None if out_of_range else pct, "%", config.SOIL_PCT_RANGES, "soil_moisture")
    soil["adc"] = soil_adc
    soil["out_of_calibration"] = out_of_range
    soil["calibration"] = {"dry": config.SOIL_ADC_DRY, "wet": config.SOIL_ADC_WET}
    if out_of_range:
        soil["level"] = LEVEL_BAD
        soil["label"] = "ADC di luar rentang kalibrasi"
    elif has_nodes and average is None:
        soil["label"] = "Sensor tidak lengkap (%d/3)" % valid_count

    average_entry = _soil_entry(average, valid_count=valid_count)
    if average is None:
        average_entry["label"] = "Tidak lengkap (%d/3 sensor)" % valid_count

    return {
        "available": True,
        "device_id": telemetry.device_id,
        "received_at": timezone.localtime(telemetry.received_at).isoformat(),
        "received_at_label": timezone.localtime(telemetry.received_at).strftime(
            "%d/%m/%Y %H:%M:%S"
        ),
        "age_seconds": age,
        "connection": {
            "state": "live" if live else "stale",
            "label": "Terhubung (real-time)" if live else "Data tidak diperbarui",
        },
        "irrigation": irrigation_status(telemetry, live),
        "device_status": telemetry.status,
        "soil_sensors": [
            _soil_entry(sensors[number], number=number, address=address)
            for number, address in readings.SOIL_SENSORS
        ],
        "soil_average": average_entry,
        "thresholds": thresholds_payload(),
        "poll_interval_ms": config.POLL_INTERVAL_MS,
        "stale_after_seconds": config.STALE_AFTER_SECONDS,
        "parameters": {
            "temperature": _param(telemetry.temperature, "°C", config.TEMP_RANGES, "temperature"),
            "air_humidity": _param(telemetry.air_humidity, "%", config.RH_RANGES, "air_humidity"),
            "soil_moisture": soil,
        },
    }


# ---------------------------------------------------------------------------
# Model pertumbuhan (estimasi berbasis aturan)
# ---------------------------------------------------------------------------

def max_day():
    return (len(config.WEEKLY_HEIGHT_CM) - 1) * 7


def height_at(day):
    """Tinggi ESTIMASI (cm) pada HST tertentu: interpolasi linear antar-minggu."""
    table = config.WEEKLY_HEIGHT_CM
    if day is None or not table:
        return None
    day = max(0.0, float(day))
    pos = day / 7.0
    i = int(pos)
    if i >= len(table) - 1:
        return float(table[-1])
    frac = pos - i
    return round(table[i] + (table[i + 1] - table[i]) * frac, 1)


def phase_at(day):
    """Nama fase berdasarkan HST."""
    current = None
    for name, start, _ in config.GROWTH_PHASES:
        if day is not None and day >= start:
            current = name
    return current


def list_pots():
    """Semua pot dari database (data aktual tanggal tanam dan fase tercatat)."""
    from admin.models import Pot

    return list(Pot.objects.select_related("device_terpasang").order_by("kode_pot"))


def latest_measurements(pots):
    """{kode_pot: PertumbuhanPot terbaru} dari data pengamatan aktual."""
    from admin.models import PertumbuhanPot

    latest = {}
    rows = PertumbuhanPot.objects.filter(pot__in=pots).order_by("tanggal", "id")
    for row in rows:
        latest[row.pot_id] = row          # urut naik: yang terakhir adalah terbaru
    return latest


def _measurement_entry(row, pot, today):
    if row is None:
        return None
    return {
        "tanggal": row.tanggal.isoformat(),
        "tanggal_label": row.tanggal.strftime("%d/%m/%Y"),
        "tinggi_cm": row.tinggi_cm,
        "jumlah_batang": row.jumlah_batang,
        "hari_ke": (row.tanggal - pot.tanggal_tanam).days,   # HST saat diukur
        "umur_hari": (today - row.tanggal).days,             # berapa hari lalu diukur
    }


def _pot_entry(pot, today, measurement=None):
    hst = (today - pot.tanggal_tanam).days
    known = hst >= 0
    return {
        "kode_pot": pot.kode_pot,
        "jenis_tanaman": pot.jenis_tanaman,
        "tanggal_tanam": pot.tanggal_tanam.isoformat(),
        "tanggal_tanam_label": pot.tanggal_tanam.strftime("%d/%m/%Y"),
        "hst": hst if known else None,                  # aktual (dari tanggal tanam di database)
        "fase_tercatat": pot.fase_pertumbuhan,          # aktual (diisi manual di Kelola Pot)
        "fase_estimasi": phase_at(hst) if known else None,          # estimasi (aturan HST)
        "tinggi_estimasi_cm": height_at(hst) if known else None,    # estimasi (bukan pengukuran)
        "pengukuran_terakhir": _measurement_entry(measurement, pot, today),  # aktual (pengamatan)
        "device_id": pot.device_terpasang_id,
        "keterangan": pot.keterangan,
    }


def build_growth_payload(pots=None, selected=None, today=None):
    """
    Payload pertumbuhan, dipisah tegas menjadi:
      - aktual    : tanggal tanam, HST, fase tercatat, jumlah pot (database)
      - estimasi  : tinggi dan fase berdasarkan aturan umur (bukan pengukuran)
      - prediksi  : model ML (belum tersedia tanpa data pengukuran)
    Tidak ada nilai yang dikarang: yang tidak ada bernilai None.
    """
    today = today or timezone.localdate()
    pots = list(pots or [])
    latest = latest_measurements(pots) if pots else {}
    entries = [_pot_entry(p, today, latest.get(p.pk)) for p in pots]
    chosen = next((e for e in entries if e["kode_pot"] == selected), entries[0] if entries else None)
    measured = chosen["pengukuran_terakhir"] if chosen else None
    phases = [
        {"name": n, "start_day": s, "description": d}
        for n, s, d in config.GROWTH_PHASES
    ]
    return {
        "model": {
            "kind": "estimation",
            "label": "Estimasi visualisasi berbasis aturan umur (HST), bukan data pertumbuhan aktual",
            "max_day": max_day(),
            "weekly_height_cm": list(config.WEEKLY_HEIGHT_CM),
            "phases": phases,
        },
        "layout": {"pot_columns": list(config.POT_LAYOUT), "pot_total": sum(config.POT_LAYOUT)},
        "lahan_name": config.LAHAN_NAME or None,
        "pots": entries,
        "selected": chosen["kode_pot"] if chosen else None,
        "current": chosen,
        "summary": {
            "pot_count": len(entries),
            "layout_total": sum(config.POT_LAYOUT),
            # Pengukuran terakhir pot terpilih (PertumbuhanPot); None bila belum diukur.
            "tinggi_aktual_cm": measured["tinggi_cm"] if measured else None,
            "tinggi_aktual_status": (
                f"Pengukuran terakhir {measured['tanggal_label']}" if measured
                else "Belum ada data pengukuran tinggi"
            ),
            "pot_terukur": sum(1 for e in entries if e["pengukuran_terakhir"]),
        },
        "prediction": {
            "available": False,
            "reason": "Prediksi ML memerlukan minimal 3 tanggal pengukuran tinggi dari satu bibit; belum ada data pengukuran.",
        },
    }


def build_history_payload(limit=60):
    """Riwayat telemetry aktual (lama -> baru) untuk grafik."""
    from mqtt_receiver.models import Telemetry

    limit = max(1, min(int(limit), 300))
    rows = list(Telemetry.objects.order_by("-received_at", "-pk")[:limit])[::-1]
    points = []
    for t in rows:
        sensors = readings.soil_readings(t)
        points.append({
            "soil_1": sensors[1],
            "soil_2": sensors[2],
            "soil_3": sensors[3],
            "soil_avg": readings.soil_average(sensors),
            "time": timezone.localtime(t.received_at).strftime("%d/%m %H:%M:%S"),
            "temperature": t.temperature,
            "air_humidity": t.air_humidity,
            "soil_adc": t.soil_adc,
        })
    return {"count": len(points), "points": points, "thresholds": thresholds_payload()}
