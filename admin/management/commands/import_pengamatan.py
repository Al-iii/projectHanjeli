"""Impor pengamatan pertumbuhan dari file Excel hasil export_pengamatan.

    python manage.py import_pengamatan pengamatan_hanjeli.xlsx --dry-run
    python manage.py import_pengamatan pengamatan_hanjeli.xlsx

Jika ada satu baris yang salah, tidak ada data yang disimpan.
"""

from django.core.management.base import BaseCommand, CommandError

from admin.pengamatan_excel import impor_workbook


class Command(BaseCommand):
    help = "Impor pengamatan pertumbuhan (tinggi, batang) dari Excel ke database."

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--dry-run", action="store_true", help="Cek saja, jangan simpan.")

    def handle(self, path, dry_run=False, **options):
        try:
            hasil = impor_workbook(path, simpan=not dry_run)
        except (OSError, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        for pesan in hasil.peringatan:
            self.stdout.write(self.style.WARNING(f"Peringatan - {pesan}"))
        if hasil.galat:
            for pesan in hasil.galat:
                self.stdout.write(self.style.ERROR(pesan))
            raise CommandError(f"{len(hasil.galat)} baris bermasalah. Tidak ada data yang disimpan.")

        mode = "DRY-RUN (tidak disimpan)" if dry_run else "Tersimpan"
        self.stdout.write(self.style.SUCCESS(
            f"{mode}: {hasil.dibuat} baru, {hasil.diperbarui} diperbarui, {hasil.sama} sama."))
