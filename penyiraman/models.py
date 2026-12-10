"""Model penyiraman: parameter aturan perangkat, status aktuator, log, event."""

from django.conf import settings
from django.db import models

from admin.models import Device


class KonfigurasiPerangkat(models.Model):
    """Parameter aturan penyiraman terakhir yang dilaporkan perangkat (topik config)."""

    device = models.OneToOneField(Device, on_delete=models.CASCADE, related_name="konfigurasi")
    target_sensor = models.PositiveSmallIntegerField(default=0)
    soil_threshold = models.PositiveSmallIntegerField(default=520)
    pulse_sec = models.PositiveSmallIntegerField(default=60)
    rest_sec = models.PositiveSmallIntegerField(default=180)
    auto_mode = models.BooleanField(default=True)
    mqtt_interval_sec = models.PositiveSmallIntegerField(default=5)
    raw_payload = models.JSONField(default=dict, blank=True)
    dilaporkan_pada = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Konfigurasi Perangkat"
        verbose_name_plural = "Konfigurasi Perangkat"

    def __str__(self):
        return f"Konfigurasi {self.device_id}"


class StatusAktuator(models.Model):
    """Status pompa/valve terbaru dari control/state atau telemetry."""

    device = models.OneToOneField(Device, on_delete=models.CASCADE, related_name="status_aktuator")
    pump = models.BooleanField(null=True, blank=True)
    valve = models.BooleanField(null=True, blank=True)
    state = models.CharField(max_length=50, blank=True)
    flow_lpm = models.FloatField(null=True, blank=True)
    diperbarui_pada = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Status Aktuator"
        verbose_name_plural = "Status Aktuator"

    def __str__(self):
        return f"Aktuator {self.device_id}"


class PerintahPerangkat(models.Model):
    """Log setiap perintah yang dikirim (atau disimulasikan) ke perangkat."""

    JENIS_CONFIG_SET = "config_set"
    JENIS_CONFIG_GET = "config_get"
    JENIS_PUMP_ON = "pump_on"
    JENIS_PUMP_OFF = "pump_off"
    JENIS_CONTROL_GET = "control_get"
    JENIS_CHOICES = (
        (JENIS_CONFIG_SET, "Ubah parameter"),
        (JENIS_CONFIG_GET, "Minta parameter"),
        (JENIS_PUMP_ON, "Pompa ON"),
        (JENIS_PUMP_OFF, "Pompa OFF"),
        (JENIS_CONTROL_GET, "Minta status aktuator"),
    )

    STATUS_TERKIRIM = "terkirim"
    STATUS_DRY_RUN = "dry_run"
    STATUS_GAGAL = "gagal"
    STATUS_CHOICES = (
        (STATUS_TERKIRIM, "Terkirim"),
        (STATUS_DRY_RUN, "Dry-run (tidak dikirim)"),
        (STATUS_GAGAL, "Gagal"),
    )

    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name="perintah")
    topic = models.CharField(max_length=200)
    payload = models.JSONField(default=dict, blank=True)
    jenis = models.CharField(max_length=20, choices=JENIS_CHOICES)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES)
    pesan_error = models.TextField(blank=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )
    dibuat_pada = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-dibuat_pada", "-id"]
        verbose_name = "Perintah Perangkat"
        verbose_name_plural = "Perintah Perangkat"

    def __str__(self):
        return f"{self.get_jenis_display()} {self.device_id} ({self.status})"


class EventPenyiraman(models.Model):
    """Satu sesi pompa menyala, diturunkan dari transisi status pump."""

    PEMICU_AUTO = "auto"
    PEMICU_MANUAL = "manual"
    PEMICU_CHOICES = ((PEMICU_AUTO, "Otomatis (firmware)"), (PEMICU_MANUAL, "Manual (web)"))

    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name="event_penyiraman")
    mulai = models.DateTimeField()
    selesai = models.DateTimeField(null=True, blank=True)
    pemicu = models.CharField(max_length=10, choices=PEMICU_CHOICES, default=PEMICU_AUTO)
    liter_awal = models.FloatField(null=True, blank=True)
    liter_akhir = models.FloatField(null=True, blank=True)

    class Meta:
        ordering = ["-mulai"]
        verbose_name = "Event Penyiraman"
        verbose_name_plural = "Event Penyiraman"

    def __str__(self):
        return f"Penyiraman {self.device_id} {self.mulai:%Y-%m-%d %H:%M}"

    @property
    def durasi_detik(self):
        if self.selesai is None:
            return None
        return round((self.selesai - self.mulai).total_seconds())

    @property
    def volume_liter(self):
        if self.liter_awal is None or self.liter_akhir is None:
            return None
        return round(max(self.liter_akhir - self.liter_awal, 0.0), 3)
