"""
Konfigurasi Digital Twin Hanjeli (Coix lacryma-jobi L.).

Semua nilai bisa ditimpa lewat settings.py dengan prefix DIGITAL_TWIN_,
contoh:  DIGITAL_TWIN_AIR_TEMP_RANGES = {...}

CATATAN: ambang di bawah adalah nilai awal untuk budidaya Hanjeli di
dataran rendah-menengah tropis. Verifikasi dengan referensi agronomi
yang Anda pakai (penyuluh/jurnal), lalu sesuaikan di settings.py.
Ambang hanya menandai kondisi LINGKUNGAN, bukan menyimpulkan tanaman
sehat atau sakit.
"""

from django.conf import settings

from hanjeli import thresholds


def _get(name, default):
    return getattr(settings, f"DIGITAL_TWIN_{name}", default)


# Format: {"normal": (min, max), "warn": (min, max)}
# Di dalam normal -> hijau, di dalam warn (di luar normal) -> kuning,
# di luar warn -> merah.
# Nilai bawaan suhu/RH/ADC ada di hanjeli/thresholds.py.
TEMP_RANGES = _get("TEMP_RANGES", thresholds.TEMPERATURE)
RH_RANGES = _get("RH_RANGES", thresholds.AIR_HUMIDITY)
# Kelembapan tanah dalam persen hasil konversi ADC.
SOIL_PCT_RANGES = _get("SOIL_PCT_RANGES", {"normal": (40.0, 80.0), "warn": (25.0, 90.0)})

# Kalibrasi sensor tanah (ADC lebih tinggi = lebih kering).
# Isi hasil kalibrasi sensor di hanjeli/thresholds.py.
SOIL_ADC_DRY = _get("SOIL_ADC_DRY", thresholds.SOIL_ADC_DRY)
SOIL_ADC_WET = _get("SOIL_ADC_WET", thresholds.SOIL_ADC_WET)

# Data lebih tua dari ini dianggap tidak lagi real-time.
STALE_AFTER_SECONDS = _get("STALE_AFTER_SECONDS", 120)
POLL_INTERVAL_MS = _get("POLL_INTERVAL_MS", 5000)


# ---------------------------------------------------------------------------
# MODEL PERTUMBUHAN (ESTIMASI BERBASIS ATURAN, BUKAN DATA PENGUKURAN)
# ---------------------------------------------------------------------------
# Nama fase sama dengan pilihan Pot.fase_pertumbuhan di admin/models.py.
# Batas hari (HST) adalah ESTIMASI AWAL dan harus diverifikasi dengan
# referensi agronomi Hanjeli yang Anda pakai (umur panen Hanjeli umumnya
# sekitar 4-6 bulan, bergantung varietas dan lokasi).
#   (nama, HST mulai, keterangan visual)
GROWTH_PHASES = _get("GROWTH_PHASES", [
    ("Bibit", 0, "Perkecambahan dan pembentukan daun awal"),
    ("Vegetatif", 21, "Pertambahan tinggi, daun, dan anakan"),
    ("Generatif", 84, "Pembentukan malai dan biji"),
    ("Panen", 126, "Biji matang, daun mulai menua"),
])

# Tinggi tanaman ESTIMASI (cm) per minggu sejak tanam: indeks 0 = minggu 0.
# Nilai ini DATA DUMMY SEMENTARA untuk simulasi, bukan hasil pengukuran.
# Ganti dengan referensi agronomi atau data pengukuran lapangan.
WEEKLY_HEIGHT_CM = _get("WEEKLY_HEIGHT_CM", [
    0, 3, 8, 15, 25, 38, 52, 68, 85, 102,
    120, 138, 155, 168, 178, 186, 192, 196, 198, 200, 200,
])


# Tata letak pot di lahan (visual 3D): jumlah pot per lajur.
# Default mengikuti foto lahan: 25 pot hitam dalam 4 lajur (6, 6, 6, 7).
# Ubah jika jumlah pot di lapangan berubah.
POT_LAYOUT = _get("POT_LAYOUT", [6, 6, 6, 7])

# Nama lahan untuk header (belum ada model Lahan di database). Kosongkan jika tidak dipakai.
LAHAN_NAME = _get("LAHAN_NAME", "")

# Penyiraman dianggap berjalan bila salah satu sinyal ini True pada telemetry terbaru
# (dan data masih real-time). Default mengikuti dashboard utama: pompa ATAU katup.
# Di data MQTT saat ini `pump` belum pernah True, penyiraman terlihat lewat `valve`.
# Ubah ke ("pump",) untuk hanya mengikuti pompa.
IRRIGATION_ACTIVE_WHEN = tuple(_get("IRRIGATION_ACTIVE_WHEN", ("pump", "valve")))
