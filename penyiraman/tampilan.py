"""Helper tampilan halaman penyiraman: status siram, kondisi tanah, kalimat aturan.

Warna mengikuti arti yang konsisten di seluruh halaman:
  biru (primary)    = air sedang mengalir
  hijau (success)   = normal / berhasil
  amber (warning)   = perlu perhatian, bukan error
  merah (danger)    = gagal / tindakan berisiko
  abu (secondary)   = netral / tidak aktif
"""

from django.utils import timezone

from .protocol import RENTANG_CONFIG
from .services import sedang_menyiram

ADC_MAKS = RENTANG_CONFIG["soil_threshold"][1]


def status_siram(status):
    """Ringkas StatusAktuator menjadi kunci, label, warna, ikon, dan keterangan."""
    if status is None or (status.pump is None and status.valve is None):
        return {"kunci": "tidak_ada", "label": "Belum ada data", "warna": "secondary",
                "ikon": "bi-question-circle", "keterangan": "Status pompa/valve belum diterima dari perangkat."}
    if sedang_menyiram(status.pump, status.valve):
        debit = f" · {status.flow_lpm:g} L/menit" if status.flow_lpm else ""
        return {"kunci": "menyiram", "label": "Sedang menyiram", "warna": "primary",
                "ikon": "bi-droplet-fill", "keterangan": f"Air mengalir{debit}"}
    if (status.state or "").lower() == "rest":
        return {"kunci": "jeda", "label": "Jeda antarsiklus", "warna": "warning",
                "ikon": "bi-hourglass-split",
                "keterangan": "Menunggu air meresap sebelum siklus berikutnya."}
    return {"kunci": "siaga", "label": "Siaga", "warna": "secondary",
            "ikon": "bi-pause-circle", "keterangan": "Pompa dan valve mati."}


def nilai_acuan_tanah(device, konfig):
    """Nilai ADC acuan sesuai target_sensor (0 = rata-rata semua node)."""
    nodes = {s.address: s.adc for s in device.soil_data.all() if s.adc is not None}
    if not nodes:
        return None, "Belum ada data sensor tanah"
    target = konfig.target_sensor if konfig else 0
    if target and target in nodes:
        return nodes[target], f"Sensor {target}"
    if target and target not in nodes:
        return None, f"Sensor {target} belum mengirim data"
    return round(sum(nodes.values()) / len(nodes)), f"Rata-rata {len(nodes)} sensor"


def kondisi_tanah(nilai, konfig):
    """Bandingkan nilai acuan dengan ambang. Makin besar ADC = makin kering."""
    if nilai is None or konfig is None:
        return None
    ambang = konfig.soil_threshold
    persen = max(0, min(100, round(nilai / ADC_MAKS * 100)))
    persen_ambang = max(0, min(100, round(ambang / ADC_MAKS * 100)))
    if nilai > ambang:
        if konfig.auto_mode:
            pesan = ("Tanah melewati ambang. Firmware akan terus menyiram sampai nilainya turun; "
                     "kalau tanah sebenarnya sudah basah, naikkan ambangnya.")
        else:
            pesan = "Tanah melewati ambang (kering), tapi mode otomatis mati, jadi tidak disiram otomatis."
        return {"label": "Kering, melewati ambang", "warna": "warning", "persen": persen,
                "persen_ambang": persen_ambang, "pesan": pesan}
    selisih = ambang - nilai
    return {"label": "Lembap, di bawah ambang", "warna": "success", "persen": persen,
            "persen_ambang": persen_ambang,
            "pesan": f"Belum perlu disiram ({selisih} poin di bawah ambang)."}


def kalimat_aturan(konfig):
    if konfig is None:
        return "Aturan belum diterima dari perangkat."
    acuan = "rata-rata semua sensor tanah" if not konfig.target_sensor else f"sensor tanah {konfig.target_sensor}"
    return (f"Siram {konfig.pulse_sec} detik jika {acuan} di atas {konfig.soil_threshold}, "
            f"lalu jeda {konfig.rest_sec} detik sebelum dicek lagi.")


def info_event_aktif(event, perintah_terakhir_on, konfig):
    """Waktu berjalan dan target durasi sesi yang sedang berlangsung (untuk hitung mundur)."""
    if event is None:
        return None
    target = None
    if event.pemicu == event.PEMICU_MANUAL and perintah_terakhir_on:
        target = (perintah_terakhir_on.payload or {}).get("duration")
    elif konfig:
        target = konfig.pulse_sec
    berjalan = max(0, round((timezone.now() - event.mulai).total_seconds()))
    return {"mulai": event.mulai, "berjalan": berjalan, "target": target,
            "pemicu": event.get_pemicu_display()}
