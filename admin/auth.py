"""
Aturan akses modul administrasi (/sensor/*), mengikuti pola modul penyiraman:
login_required (redirect ke settings.LOGIN_URL) dan PermissionDenied (HTTP 403)
untuk pengguna login yang bukan staf.

Endpoint /sensor/api/* sengaja TIDAK memakai decorator ini karena dipakai lintas
modul (Digital Twin) sampai skema token/auth disepakati tim.
"""

from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse

PESAN_BUKAN_STAF = "Hanya staf yang boleh mengubah data administrasi."
PESAN_BELUM_LOGIN = "Sesi berakhir atau belum login. Silakan login kembali."

METODE_BACA = ("GET", "HEAD", "OPTIONS")


def staff_required(view):
    """Wajib login dan staf untuk semua metode (halaman khusus tulis/hapus)."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_staff:
            raise PermissionDenied(PESAN_BUKAN_STAF)
        return view(request, *args, **kwargs)

    return login_required(wrapper)


def staff_required_to_write(view):
    """Wajib login untuk membaca; metode selain GET/HEAD/OPTIONS wajib staf."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if request.method not in METODE_BACA and not request.user.is_staff:
            raise PermissionDenied(PESAN_BUKAN_STAF)
        return view(request, *args, **kwargs)

    return login_required(wrapper)


def json_login_required(view=None, *, staff=False):
    """Untuk endpoint AJAX: balas JSON 401/403, bukan redirect ke HTML login."""

    def decorator(func):
        @wraps(func)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return JsonResponse({"error": PESAN_BELUM_LOGIN}, status=401)
            if staff and not request.user.is_staff:
                return JsonResponse({"error": PESAN_BUKAN_STAF}, status=403)
            return func(request, *args, **kwargs)

        return wrapper

    return decorator(view) if view is not None else decorator
