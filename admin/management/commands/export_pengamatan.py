"""Ekspor data pot + pengamatan pertumbuhan ke file Excel untuk diisi.

    python manage.py export_pengamatan                      # -> pengamatan_hanjeli.xlsx
    python manage.py export_pengamatan data/pengamatan.xlsx
"""

from django.core.management.base import BaseCommand

from admin.pengamatan_excel import ekspor_workbook


class Command(BaseCommand):
    help = "Ekspor data pot dan pengamatan pertumbuhan (tinggi, batang) ke Excel."

    def add_arguments(self, parser):
        parser.add_argument("path", nargs="?", default="pengamatan_hanjeli.xlsx")

    def handle(self, path, **options):
        jumlah_pot, jumlah_data = ekspor_workbook(path)
        self.stdout.write(self.style.SUCCESS(
            f"{path}: {jumlah_pot} pot, {jumlah_data} pengamatan diekspor."))
