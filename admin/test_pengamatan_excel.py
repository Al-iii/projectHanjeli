import tempfile
from datetime import date, timedelta
from pathlib import Path

from django.test import TestCase
from django.utils import timezone
from openpyxl import load_workbook

from .models import PertumbuhanPot, Pot
from .pengamatan_excel import SHEET_PENGAMATAN, ekspor_workbook, impor_workbook


class PengamatanExcelTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "pengamatan.xlsx"
        Pot.objects.all().delete()  # buang data seed migrasi 0007/0008
        for no in (1, 2, 10):
            Pot.objects.create(kode_pot=f"POT-{no}", jenis_tanaman="Hanjeli",
                               tanggal_tanam=date(2026, 10, 28), fase_pertumbuhan="Bibit")
        PertumbuhanPot.objects.create(pot_id="POT-1", tanggal=date(2026, 11, 4), tinggi_cm=20.5, jumlah_batang=2)

    def tearDown(self):
        self.tmp.cleanup()

    def isi(self, rows, start=3):
        wb = load_workbook(self.path)
        ws = wb[SHEET_PENGAMATAN]
        for offset, values in enumerate(rows):
            for col, value in enumerate(values, start=1):
                ws.cell(row=start + offset, column=col, value=value)
        wb.save(self.path)

    def test_ekspor_isi_dan_struktur(self):
        jumlah_pot, jumlah_data = ekspor_workbook(self.path)
        self.assertEqual((jumlah_pot, jumlah_data), (3, 1))
        wb = load_workbook(self.path)
        self.assertEqual(wb.sheetnames, ["Petunjuk", "Pengamatan", "Pot", "Rekap"])
        ws = wb[SHEET_PENGAMATAN]
        self.assertEqual(ws["B2"].value, "POT-1")
        self.assertEqual(ws["C2"].value, 20.5)
        self.assertTrue(str(ws["E2"].value).startswith("=IF("))
        self.assertEqual([wb["Pot"].cell(row=r, column=1).value for r in (2, 3, 4)], ["POT-1", "POT-2", "POT-10"])

    def test_impor_ulang_tanpa_perubahan(self):
        ekspor_workbook(self.path)
        hasil = impor_workbook(self.path)
        self.assertEqual((hasil.dibuat, hasil.diperbarui, hasil.sama), (0, 0, 1))
        self.assertEqual(hasil.galat, [])

    def test_impor_data_baru_dan_koreksi(self):
        ekspor_workbook(self.path)
        self.isi([[date(2026, 11, 11), "POT-1", 25, 3], [date(2026, 11, 11), "POT-2", "18,5", 2.0]])
        self.isi([[date(2026, 11, 4), "POT-1", 21.0, 2]], start=2)  # koreksi data lama
        hasil = impor_workbook(self.path)
        self.assertEqual((hasil.dibuat, hasil.diperbarui, hasil.sama), (2, 1, 0))
        self.assertEqual(PertumbuhanPot.objects.get(pot_id="POT-2").tinggi_cm, 18.5)
        self.assertEqual(PertumbuhanPot.objects.get(pot_id="POT-1", tanggal=date(2026, 11, 4)).tinggi_cm, 21.0)

    def test_dry_run_tidak_menyimpan(self):
        ekspor_workbook(self.path)
        self.isi([[date(2026, 11, 11), "POT-1", 25, 3]])
        hasil = impor_workbook(self.path, simpan=False)
        self.assertEqual(hasil.dibuat, 1)
        self.assertEqual(PertumbuhanPot.objects.count(), 1)

    def test_satu_baris_salah_membatalkan_semua(self):
        ekspor_workbook(self.path)
        besok = timezone.localdate() + timedelta(days=1)
        self.isi([
            [date(2026, 11, 11), "POT-1", 25, 3],
            [date(2026, 11, 11), "POT-99", 25, 3],
            [date(2026, 11, 12), "POT-2", 0, 3],
            [date(2026, 11, 12), "POT-10", 10, 1.5],
            [besok, "POT-10", 10, 1],
            [date(2026, 11, 11), "POT-1", 26, 3],
            [None, "POT-2", 10, 2],
        ])
        hasil = impor_workbook(self.path)
        teks = "\n".join(hasil.galat)
        for kata in ("POT-99", "tinggi", "batang", "masa depan", "duplikat dengan baris 3", "tanggal tidak valid"):
            self.assertIn(kata, teks)
        self.assertEqual(PertumbuhanPot.objects.count(), 1)

    def test_peringatan_sebelum_tanggal_tanam(self):
        ekspor_workbook(self.path)
        self.isi([[date(2026, 10, 20), "POT-2", 5, 1]])
        hasil = impor_workbook(self.path)
        self.assertEqual(hasil.dibuat, 1)
        self.assertEqual(len(hasil.peringatan), 1)

    def test_command(self):
        from io import StringIO

        from django.core.management import call_command
        from django.core.management.base import CommandError

        out = StringIO()
        call_command("export_pengamatan", str(self.path), stdout=out)
        self.isi([[date(2026, 11, 11), "POT-1", 25, 3]])
        call_command("import_pengamatan", str(self.path), stdout=out)
        self.assertIn("1 baru", out.getvalue())
        self.isi([[date(2026, 11, 12), "POT-77", 25, 3]], start=4)
        with self.assertRaises(CommandError):
            call_command("import_pengamatan", str(self.path), stdout=out)
