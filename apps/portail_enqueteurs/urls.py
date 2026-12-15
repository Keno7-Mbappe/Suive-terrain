from django.urls import path

from . import views

app_name = "portail_enqueteurs"

urlpatterns = [
    path("", views.connexion, name="connexion"),
    path("accueil/", views.accueil, name="accueil"),
    path("fiche/", views.nouvelle_fiche, name="nouvelle_fiche"),
    path("deconnexion/", views.deconnexion, name="deconnexion"),
]
