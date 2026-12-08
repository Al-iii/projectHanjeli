from django.urls import path

from . import views

app_name = "digitaltwin"

urlpatterns = [
    path("", views.index, name="index"),
    path("api/sensor/", views.sensor_json, name="sensor_json"),
    path("api/growth/", views.growth_json, name="growth_json"),
    path("api/history/", views.history_json, name="history_json"),
]
