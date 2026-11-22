from django.urls import path

from . import views

app_name = "dashboard"

urlpatterns = [
    path("", views.vue_ensemble, name="vue_ensemble"),
    path("tableau-de-bord/", views.index, name="index"),
    path("public/", views.public, name="public"),
]
# Remarque : "" (racine) appartenait auparavant à `index` (le tableau de bord
# détaillé) ; il est déplacé sur /tableau-de-bord/ pour laisser la racine à la
# nouvelle page d'accueil "Vue d'ensemble" (cf. demande utilisateur).
