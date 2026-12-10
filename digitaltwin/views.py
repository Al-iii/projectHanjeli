from django.http import JsonResponse
from django.shortcuts import redirect
from django.views.decorators.cache import never_cache

from mqtt_receiver.models import Telemetry

from . import config, services


def index(request):
    """Digital Twin sudah menyatu dengan Dashboard; alamat lama diarahkan ke sana."""
    return redirect("dashboard_main")


@never_cache
def sensor_json(request):
    """Telemetry terbaru (data aktual dari MQTT) beserta status kondisi."""
    telemetry = Telemetry.objects.order_by("-received_at", "-pk").first()
    return JsonResponse(services.build_sensor_payload(telemetry))


@never_cache
def growth_json(request):
    """Model pertumbuhan, data pot aktual, serta status estimasi/prediksi."""
    return JsonResponse(services.build_growth_payload(
        services.list_pots(), request.GET.get("pot")))


@never_cache
def history_json(request):
    """Riwayat telemetry aktual untuk grafik."""
    try:
        limit = int(request.GET.get("n", 60))
    except ValueError:
        limit = 60
    return JsonResponse(services.build_history_payload(limit))
