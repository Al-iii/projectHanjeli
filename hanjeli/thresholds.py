"""
Ambang (threshold) monitoring Hanjeli — SATU-SATUNYA tempat untuk mengubahnya.
Dipakai oleh grafik & kartu Dashboard, Digital Twin, dan klasifikasi Kelola Sensor.

PENTING:
- Suhu dan kelembapan udara: nilai awal, BELUM bersumber dari referensi agronomi
  Hanjeli yang resmi. Verifikasi dengan penyuluh/jurnal lalu sesuaikan.
- ADC tanah: memakai acuan lama project (lebih tinggi = lebih kering).
  Kalibrasi sensor lapangan BELUM diverifikasi: ukur ADC di tanah kering dan
  basah, lalu isi di sini.

"normal" = rentang aman; "warn" = di luar rentang ini dianggap kritis.
"""

TEMPERATURE = {"normal": (22.0, 32.0), "warn": (18.0, 36.0)}   # °C
AIR_HUMIDITY = {"normal": (60.0, 90.0), "warn": (45.0, 95.0)}  # %

SOIL_ADC_DRY = 2500  # maksimum: ADC di atas ini = kering
SOIL_ADC_WET = 1200  # minimum: ADC di bawah ini = basah
