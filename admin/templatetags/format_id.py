"""
Format tampilan Indonesia (tanggal, waktu WIB, angka) untuk modul administrasi.

Hanya untuk TEKS tampilan. Jangan dipakai pada value input HTML, JSON, atau sel
Excel; ketiganya harus tetap memakai format mesin. Semua fungsi juga dapat
diimpor langsung dari kode Python dan tidak bergantung pada LANGUAGE_CODE.
"""

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django import template
from django.utils import timezone

register = template.Library()

WIB = ZoneInfo("Asia/Jakarta")
KOSONG = "—"
BULAN_SINGKAT = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")
BULAN_PANJANG = (
    "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
)


def _temporal(value):
    """date/datetime (atau teks ISO) siap tampil; datetime aware menjadi WIB."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value) if len(value) > 10 else date.fromisoformat(value)
        except ValueError:
            return None
    if isinstance(value, datetime):
        return timezone.localtime(value, WIB) if timezone.is_aware(value) else value
    return value if isinstance(value, date) else None


def _tanggal(value, bulan):
    value = _temporal(value)
    if value is None:
        return KOSONG
    return f"{value.day:02d} {bulan[value.month - 1]} {value.year}"


@register.filter
def tgl_id(value):
    """10 Des 2026"""
    return _tanggal(value, BULAN_SINGKAT)


@register.filter
def tgl_id_panjang(value):
    """10 Desember 2026"""
    return _tanggal(value, BULAN_PANJANG)


@register.filter
def waktu_id(value):
    """10 Des 2026 14:05:09 WIB"""
    value = _temporal(value)
    if not isinstance(value, datetime):
        return tgl_id(value)
    return f"{tgl_id(value)} {value:%H:%M:%S} WIB"


def _decimal(value):
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        # str() memakai representasi terpendek, sama dengan pembulatan Intl di JS.
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _format(number, digits):
    number = number.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    if number == 0:
        number = abs(number)  # -0.0 -> 0,0
    return f"{number:,.{digits}f}".translate(str.maketrans(",.", ".,"))


@register.filter
def desimal_id(value, digits=1):
    """Jumlah desimal tetap: 28.44 -> 28,4; 13166 -> 13.166,0"""
    number = _decimal(value)
    return KOSONG if number is None else _format(number, int(digits))


@register.filter
def angka_id(value):
    """Ribuan titik, desimal koma seperlunya (maks. 3): 13166 -> 13.166; 12.5 -> 12,5"""
    number = _decimal(value)
    if number is None:
        return KOSONG
    text = _format(number, 3).rstrip("0").rstrip(",")
    return "0" if text == "-0" else text


@register.filter
def delta_id(value, digits=None):
    """Selisih bertanda. Tanpa digits: float memakai 1 desimal, int tanpa desimal."""
    number = _decimal(value)
    if number is None:
        return KOSONG
    if digits is None:
        digits = 0 if isinstance(value, int) else 1
    text = _format(number, int(digits))
    is_zero = not text.strip("-0,.")
    return f"+{text}" if number > 0 and not is_zero else text
