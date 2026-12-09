"""Ekspor/impor data pengamatan pertumbuhan pot (PertumbuhanPot) ke Excel.

Satu pengamatan = satu pot pada satu tanggal (tinggi cm + jumlah batang).
Impor mencocokkan baris berdasarkan (kode pot, tanggal): baris baru dibuat,
nilai berbeda diperbarui, baris yang sama dilewati. Data di database yang
tidak ada di file TIDAK dihapus.
"""

from dataclasses import dataclass, field
from datetime import date, datetime

from django.db import transaction
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from .models import PertumbuhanPot, Pot

SHEET_PENGAMATAN = "Pengamatan"
SHEET_POT = "Pot"
SHEET_REKAP = "Rekap"
SHEET_PETUNJUK = "Petunjuk"
HEADER_PENGAMATAN = ["Tanggal", "Kode Pot", "Tinggi (cm)", "Jumlah Batang", "Hari ke-", "Cek"]
BARIS_INPUT_KOSONG = 1000
FORMAT_TANGGAL = "dd-mm-yyyy"

FONT = "Arial"
F_BIASA = Font(name=FONT, size=10)
F_TEBAL = Font(name=FONT, size=10, bold=True)
F_HEADER = Font(name=FONT, size=10, bold=True, color="FFFFFF")
F_JUDUL = Font(name=FONT, size=14, bold=True, color="1F4D36")
F_ABU = Font(name=FONT, size=10, color="595959")
F_MERAH = Font(name=FONT, size=10, bold=True, color="C00000")
FILL_HEADER = PatternFill("solid", fgColor="1F4D36")
FILL_INPUT = PatternFill("solid", fgColor="FFF2CC")
FILL_REF = PatternFill("solid", fgColor="F2F2F2")
FILL_PERINGATAN = PatternFill("solid", fgColor="F8CBAD")
GARIS = Side(style="thin", color="D9D9D9")
BORDER = Border(left=GARIS, right=GARIS, top=GARIS, bottom=GARIS)


# ---------------------------------------------------------------- ekspor


def _header(ws, labels, widths):
    for col, (label, width) in enumerate(zip(labels, widths), start=1):
        cell = ws.cell(row=1, column=col, value=label)
        cell.font, cell.fill, cell.border = F_HEADER, FILL_HEADER, BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.row_dimensions[1].height = 28
    ws.freeze_panes = "A2"


def _sheet_pot(wb, pots):
    ws = wb.create_sheet(SHEET_POT)
    _header(ws, ["Kode Pot", "Jenis Tanaman", "Tanggal Tanam", "Fase", "Perangkat", "Keterangan"],
            [12, 16, 15, 12, 20, 24])
    for r, pot in enumerate(pots, start=2):
        values = [pot.kode_pot, pot.jenis_tanaman, pot.tanggal_tanam, pot.fase_pertumbuhan,
                  pot.device_terpasang_id or "-", pot.keterangan or "-"]
        for c, value in enumerate(values, start=1):
            cell = ws.cell(row=r, column=c, value=value)
            cell.font, cell.fill, cell.border = F_BIASA, FILL_REF, BORDER
        ws.cell(row=r, column=3).number_format = FORMAT_TANGGAL
    ws.cell(row=1, column=1).comment = Comment(
        "Daftar pot dari sistem (hanya referensi). Ubah data pot lewat halaman Kelola Pot di web.", "Sistem")
    ws.auto_filter.ref = f"A1:F{max(len(pots) + 1, 2)}"
    return ws


def _formula_hari_ke(r):
    return (f'=IF(OR(A{r}="",B{r}=""),"",IFERROR(A{r}-INDEX(Pot!$C:$C,MATCH(B{r},Pot!$A:$A,0)),""))')


def _formula_cek(r, last):
    return (
        f'=IF(AND(A{r}="",B{r}="",C{r}="",D{r}=""),"",'
        f'IF(OR(A{r}="",B{r}="",C{r}="",D{r}=""),"Belum lengkap",'
        f'IF(ISNA(MATCH(B{r},Pot!$A:$A,0)),"Kode pot tidak dikenal",'
        f'IF(COUNTIFS($A$2:$A${last},A{r},$B$2:$B${last},B{r})>1,"Duplikat pot+tanggal",'
        f'IF(A{r}<INDEX(Pot!$C:$C,MATCH(B{r},Pot!$A:$A,0)),"Sebelum tanggal tanam","OK")))))'
    )


def _sheet_pengamatan(wb, records, jumlah_pot):
    ws = wb.create_sheet(SHEET_PENGAMATAN, 0)
    _header(ws, HEADER_PENGAMATAN, [14, 12, 13, 15, 10, 24])
    last = len(records) + 1 + BARIS_INPUT_KOSONG

    for r in range(2, last + 1):
        rec = records[r - 2] if r - 2 < len(records) else None
        values = [rec.tanggal, rec.pot_id, rec.tinggi_cm, rec.jumlah_batang] if rec else [None] * 4
        for c, value in enumerate(values, start=1):
            cell = ws.cell(row=r, column=c, value=value)
            cell.font, cell.fill, cell.border = F_BIASA, FILL_INPUT, BORDER
        ws.cell(row=r, column=1).number_format = FORMAT_TANGGAL
        ws.cell(row=r, column=3).number_format = "0.0"
        ws.cell(row=r, column=4).number_format = "0"
        hari = ws.cell(row=r, column=5, value=_formula_hari_ke(r))
        cek = ws.cell(row=r, column=6, value=_formula_cek(r, last))
        for cell in (hari, cek):
            cell.font, cell.border = F_ABU, BORDER
        hari.number_format = "0"

    dv_tanggal = DataValidation(type="date", operator="between", formula1="DATE(2020,1,1)",
                                formula2="TODAY()", allow_blank=True, showErrorMessage=True,
                                errorTitle="Tanggal tidak valid",
                                error="Isi tanggal pengamatan (dd-mm-yyyy), tidak boleh di masa depan.")
    dv_pot = DataValidation(type="list", formula1=f"=Pot!$A$2:$A${jumlah_pot + 1}", allow_blank=True,
                            showErrorMessage=True, errorTitle="Kode pot tidak dikenal",
                            error="Pilih kode pot dari daftar (lihat sheet Pot).")
    dv_tinggi = DataValidation(type="decimal", operator="greaterThan", formula1="0", allow_blank=True,
                               showErrorMessage=True, errorTitle="Tinggi tidak valid",
                               error="Tinggi dalam cm, angka lebih dari 0 (contoh 45.5).")
    dv_batang = DataValidation(type="whole", operator="greaterThanOrEqual", formula1="1",
                               allow_blank=True, showErrorMessage=True, errorTitle="Jumlah batang tidak valid",
                               error="Jumlah batang bilangan bulat minimal 1.")
    for dv, col in ((dv_tanggal, "A"), (dv_pot, "B"), (dv_tinggi, "C"), (dv_batang, "D")):
        ws.add_data_validation(dv)
        dv.add(f"{col}2:{col}{last}")

    ws.conditional_formatting.add(
        f"F2:F{last}",
        FormulaRule(formula=[f'AND(F2<>"",F2<>"OK")'], fill=FILL_PERINGATAN, font=F_MERAH),
    )
    ws.auto_filter.ref = f"A1:F{last}"
    return ws


def _sheet_rekap(wb, pots):
    ws = wb.create_sheet(SHEET_REKAP)
    _header(ws, ["Kode Pot", "Tanggal Tanam", "Pengamatan Terakhir", "Tinggi Terakhir (cm)",
                 "Batang Terakhir", "Jumlah Pengamatan"], [12, 15, 18, 18, 15, 17])
    src = SHEET_PENGAMATAN
    for r, pot in enumerate(pots, start=2):
        ws.cell(row=r, column=1, value=f"=Pot!A{r}")
        ws.cell(row=r, column=2, value=f"=Pot!C{r}").number_format = FORMAT_TANGGAL
        ws.cell(row=r, column=3, value=f'=IF(F{r}=0,"",_xlfn.MAXIFS({src}!$A:$A,{src}!$B:$B,A{r}))')
        ws.cell(row=r, column=3).number_format = FORMAT_TANGGAL
        ws.cell(row=r, column=4,
                value=f'=IF(F{r}=0,"",SUMIFS({src}!$C:$C,{src}!$B:$B,A{r},{src}!$A:$A,C{r}))').number_format = "0.0"
        ws.cell(row=r, column=5,
                value=f'=IF(F{r}=0,"",SUMIFS({src}!$D:$D,{src}!$B:$B,A{r},{src}!$A:$A,C{r}))').number_format = "0"
        ws.cell(row=r, column=6, value=f"=COUNTIF({src}!$B:$B,A{r})")
        for c in range(1, 7):
            cell = ws.cell(row=r, column=c)
            cell.font, cell.border = F_BIASA, BORDER
    return ws


def _sheet_petunjuk(wb, dibuat):
    ws = wb.create_sheet(SHEET_PETUNJUK, 0)
    ws.column_dimensions["A"].width = 4
    ws.column_dimensions["B"].width = 100
    baris = [
        ("judul", "Pengamatan Pertumbuhan Hanjeli"),
        ("abu", f"Diekspor dari sistem pada {dibuat:%d-%m-%Y %H:%M}."),
        ("", ""),
        ("tebal", "Cara mengisi"),
        ("", "1. Buka sheet Pengamatan. Satu baris = satu pot pada satu tanggal pengamatan."),
        ("", "2. Isi hanya sel KUNING: Tanggal, Kode Pot, Tinggi (cm), Jumlah Batang. Baris kosong di bawah data sudah disiapkan."),
        ("", "3. Kolom Hari ke- dan Cek terisi otomatis. Pastikan kolom Cek berisi OK sebelum diimpor."),
        ("", "4. Data yang sudah ada boleh dikoreksi langsung; saat impor, nilai yang berbeda akan memperbarui database."),
        ("", "5. Simpan file (.xlsx), lalu jalankan: venv\\Scripts\\python.exe manage.py import_pengamatan <file.xlsx>"),
        ("", "   Tambahkan --dry-run untuk melihat hasilnya dulu tanpa mengubah database."),
        ("", ""),
        ("tebal", "Format & contoh"),
        ("", "Tanggal: dd-mm-yyyy, tidak boleh di masa depan. Contoh: 09-12-2026"),
        ("", "Kode Pot: pilih dari daftar, persis seperti di sheet Pot. Contoh: POT-3"),
        ("", "Tinggi (cm): angka > 0, desimal pakai titik atau koma sesuai Excel. Contoh: 45.5"),
        ("", "Jumlah Batang: bilangan bulat >= 1. Contoh: 3"),
        ("", "Baris yang sudah terisi di sheet Pengamatan adalah data yang sudah ada di sistem dan bisa dijadikan contoh."),
        ("", ""),
        ("tebal", "Arti kolom Cek"),
        ("", "OK = siap diimpor.  Belum lengkap = ada kolom kuning yang kosong.  Kode pot tidak dikenal = tidak ada di sheet Pot."),
        ("", "Duplikat pot+tanggal = pot yang sama diisi dua kali di tanggal yang sama (impor akan menolak)."),
        ("", "Sebelum tanggal tanam = tanggal pengamatan lebih awal dari tanggal tanam (impor tetap jalan, hanya peringatan)."),
        ("", ""),
        ("tebal", "Penting"),
        ("", "Menghapus baris di file TIDAK menghapus data di database. Hapus data lewat web / Django Admin."),
        ("", "Sheet Pot dan Rekap hanya referensi; perubahan di sana tidak diimpor."),
    ]
    for r, (gaya, teks) in enumerate(baris, start=1):
        cell = ws.cell(row=r, column=2, value=teks)
        cell.font = {"judul": F_JUDUL, "abu": F_ABU, "tebal": F_TEBAL}.get(gaya, F_BIASA)
        cell.alignment = Alignment(wrap_text=True, vertical="top")
    contoh = ws.cell(row=len(baris) + 2, column=2, value="Sel kuning = diisi")
    contoh.fill, contoh.font, contoh.border = FILL_INPUT, F_BIASA, BORDER
    return ws


def ekspor_workbook(path):
    pots = list(Pot.objects.order_by("kode_pot"))
    pots.sort(key=lambda p: (len(p.kode_pot), p.kode_pot))  # POT-2 sebelum POT-10
    urutan = {p.kode_pot: i for i, p in enumerate(pots)}
    records = sorted(PertumbuhanPot.objects.all(), key=lambda r: (r.tanggal, urutan.get(r.pot_id, 0)))

    wb = Workbook()
    wb.remove(wb.active)
    _sheet_pot(wb, pots)
    _sheet_pengamatan(wb, records, len(pots))
    _sheet_rekap(wb, pots)
    _sheet_petunjuk(wb, timezone.localtime())
    wb.active = wb.sheetnames.index(SHEET_PENGAMATAN)
    for ws in wb.worksheets:
        ws.sheet_view.zoomScale = 110
    wb.save(path)
    return len(pots), len(records)


# ---------------------------------------------------------------- impor


@dataclass
class HasilImpor:
    dibuat: int = 0
    diperbarui: int = 0
    sama: int = 0
    galat: list = field(default_factory=list)
    peringatan: list = field(default_factory=list)


def _ke_tanggal(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
            try:
                return datetime.strptime(value.strip(), fmt).date()
            except ValueError:
                pass
    raise ValueError("tanggal tidak valid (pakai dd-mm-yyyy)")


def _ke_angka(value):
    if isinstance(value, bool) or value is None or value == "":
        raise ValueError("kosong")
    if isinstance(value, str):
        value = value.strip().replace(",", ".")
    return float(value)


def baca_baris(path):
    """Kembalikan list (nomor_baris, tanggal, kode, tinggi, batang) mentah dari sheet Pengamatan."""
    wb = load_workbook(path, data_only=True, read_only=True)
    if SHEET_PENGAMATAN not in wb.sheetnames:
        raise ValueError(f"Sheet '{SHEET_PENGAMATAN}' tidak ditemukan di file.")
    ws = wb[SHEET_PENGAMATAN]
    rows = ws.iter_rows(values_only=True)
    header = [str(h).strip() if h is not None else "" for h in next(rows, [])]
    try:
        idx = [header.index(name) for name in HEADER_PENGAMATAN[:4]]
    except ValueError as exc:
        raise ValueError(f"Header sheet Pengamatan harus berisi: {', '.join(HEADER_PENGAMATAN[:4])}.") from exc
    hasil = []
    for nomor, row in enumerate(rows, start=2):
        values = [row[i] if i < len(row) else None for i in idx]
        if all(v is None or (isinstance(v, str) and not v.strip()) for v in values):
            continue
        hasil.append((nomor, *values))
    wb.close()
    return hasil


def impor_workbook(path, simpan=True):
    hasil = HasilImpor()
    pots = {p.kode_pot: p for p in Pot.objects.all()}
    hari_ini = timezone.localdate()
    bersih, kunci_terpakai = [], {}

    for nomor, tgl, kode, tinggi, batang in baca_baris(path):
        masalah = []
        try:
            tanggal = _ke_tanggal(tgl)
            if tanggal > hari_ini:
                masalah.append("tanggal di masa depan")
        except ValueError as exc:
            tanggal = None
            masalah.append(str(exc))
        kode = str(kode).strip() if kode is not None else ""
        pot = pots.get(kode)
        if pot is None:
            masalah.append(f"kode pot '{kode}' tidak dikenal" if kode else "kode pot kosong")
        try:
            tinggi = _ke_angka(tinggi)
            if tinggi <= 0:
                raise ValueError
        except (TypeError, ValueError):
            masalah.append("tinggi harus angka > 0")
        try:
            batang_f = _ke_angka(batang)
            if batang_f != int(batang_f) or batang_f < 1:
                raise ValueError
            batang = int(batang_f)
        except (TypeError, ValueError):
            masalah.append("jumlah batang harus bilangan bulat >= 1")
        if pot and tanggal:
            kunci = (kode, tanggal)
            if kunci in kunci_terpakai:
                masalah.append(f"duplikat dengan baris {kunci_terpakai[kunci]}")
            else:
                kunci_terpakai[kunci] = nomor
        if masalah:
            hasil.galat.append(f"Baris {nomor}: " + "; ".join(masalah))
            continue
        if tanggal < pot.tanggal_tanam:
            hasil.peringatan.append(
                f"Baris {nomor}: {kode} {tanggal:%d-%m-%Y} sebelum tanggal tanam {pot.tanggal_tanam:%d-%m-%Y}")
        bersih.append((pot, tanggal, round(tinggi, 2), batang))

    if hasil.galat:
        return hasil  # semua-atau-tidak-sama-sekali: tidak ada yang disimpan

    with transaction.atomic():
        for pot, tanggal, tinggi, batang in bersih:
            ada = list(PertumbuhanPot.objects.filter(pot=pot, tanggal=tanggal).order_by("id"))
            if not ada:
                hasil.dibuat += 1
                if simpan:
                    PertumbuhanPot.objects.create(pot=pot, tanggal=tanggal, tinggi_cm=tinggi, jumlah_batang=batang)
                continue
            utama = ada[-1]
            if round(utama.tinggi_cm, 2) == tinggi and utama.jumlah_batang == batang and len(ada) == 1:
                hasil.sama += 1
                continue
            hasil.diperbarui += 1
            if simpan:
                utama.tinggi_cm, utama.jumlah_batang = tinggi, batang
                utama.save(update_fields=["tinggi_cm", "jumlah_batang"])
                # Satu pengamatan per pot per tanggal: rapikan catatan ganda lama.
                PertumbuhanPot.objects.filter(pk__in=[r.pk for r in ada[:-1]]).delete()
    return hasil
