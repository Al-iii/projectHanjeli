from django.contrib import admin

from .models import EventPenyiraman, KonfigurasiPerangkat, PerintahPerangkat, StatusAktuator


@admin.register(KonfigurasiPerangkat)
class KonfigurasiPerangkatAdmin(admin.ModelAdmin):
    list_display = ("device", "auto_mode", "soil_threshold", "pulse_sec", "rest_sec", "target_sensor", "dilaporkan_pada")


@admin.register(StatusAktuator)
class StatusAktuatorAdmin(admin.ModelAdmin):
    list_display = ("device", "pump", "valve", "state", "flow_lpm", "diperbarui_pada")


@admin.register(PerintahPerangkat)
class PerintahPerangkatAdmin(admin.ModelAdmin):
    list_display = ("dibuat_pada", "device", "jenis", "status", "user", "topic")
    list_filter = ("jenis", "status", "device")
    readonly_fields = ("dibuat_pada",)


@admin.register(EventPenyiraman)
class EventPenyiramanAdmin(admin.ModelAdmin):
    list_display = ("mulai", "selesai", "device", "pemicu", "durasi_detik", "volume_liter")
    list_filter = ("pemicu", "device")
