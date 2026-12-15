from django.urls import path

from . import views

app_name = "portail_enqueteurs"

urlpatterns = [
    path("", views.connexion, name="connexion"),
    path("accueil/", views.accueil, name="accueil"),
    path("fiche/", views.nouvelle_fiche, name="nouvelle_fiche"),
    path("fiche/beneficiaire/<str:pk>/", views.rappel_beneficiaire, name="rappel_beneficiaire"),
    path("deconnexion/", views.deconnexion, name="deconnexion"),
]
