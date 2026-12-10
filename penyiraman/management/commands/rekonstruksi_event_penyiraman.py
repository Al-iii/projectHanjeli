"""Bangun ulang EventPenyiraman dari riwayat Telemetry yang sudah tersimpan.

Contoh:
    python manage.py rekonstruksi_event_penyiraman AGR-MC26-513E38
    python manage.py rekonstruksi_event_penyiraman AGR-MC26-513E38 --sejak 2026-12-07

Event lama pada rentang yang sama dihapus dulu, jadi aman dijalankan ulang.
"""

from datetime import datetime, time

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from admin.models import Device
from mqtt_receiver.models import Telemetry

from ...models import EventPenyiraman
from ...services import catat_status_pompa, sedang_menyiram


class Command(BaseCommand):
    help = "Rekonstruksi riwayat penyiraman dari data Telemetry (status pump/valve)."

    def add_arguments(self, parser):
        parser.add_argument("device_id")
        parser.add_argument("--sejak", help="Tanggal awal YYYY-MM-DD (zona waktu lokal).")

    @transaction.atomic
    def handle(self, device_id, sejak=None, **options):
        try:
            device = Device.objects.get(pk=device_id)
        except Device.DoesNotExist as exc:
            raise CommandError(f"Device {device_id} tidak ditemukan.") from exc

        rows = Telemetry.objects.filter(device_id=device_id).order_by("received_at", "id")
        events = EventPenyiraman.objects.filter(device=device)
        if sejak:
            try:
                tanggal = datetime.strptime(sejak, "%Y-%m-%d").date()
            except ValueError as exc:
                raise CommandError("Format --sejak harus YYYY-MM-DD.") from exc
            awal = timezone.make_aware(datetime.combine(tanggal, time.min))
            rows = rows.filter(received_at__gte=awal)
            events = events.filter(mulai__gte=awal)

        terhapus, _ = events.delete()
        for row in rows.iterator():
            catat_status_pompa(device, sedang_menyiram(row.pump, row.valve), row.total_liter, row.received_at)

        jumlah = EventPenyiraman.objects.filter(device=device).count()
        self.stdout.write(self.style.SUCCESS(
            f"{device_id}: {terhapus} event lama dihapus, {jumlah} event sekarang tercatat."
        ))
