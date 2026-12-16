from django.urls import path

from . import views

app_name = "reporting"

urlpatterns = [
    path("", views.RapportsIndexView.as_view(), name="index"),
    path("vague/<str:code>/excel/", views.RapportVagueExcelView.as_view(), name="vague_excel"),
]
