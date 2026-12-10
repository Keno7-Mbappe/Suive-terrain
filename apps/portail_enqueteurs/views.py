from urllib.parse import quote

from django.conf import settings
from django.shortcuts import redirect, render

from .models import CompteEnqueteur

CLE_SESSION = "identifiant_enqueteur_vague1"


def connexion(request):
    erreur = None
    if request.method == "POST":
        identifiant = request.POST.get("identifiant", "").strip().lower()
        mot_de_passe = request.POST.get("mot_de_passe", "")
        compte = CompteEnqueteur.objects.filter(identifiant=identifiant, actif=True).first()
        if compte and compte.verifier_mot_de_passe(mot_de_passe):
            request.session[CLE_SESSION] = compte.identifiant
            return redirect("portail_enqueteurs:accueil")
        erreur = "Identifiant ou mot de passe incorrect."
    identifiants = CompteEnqueteur.objects.filter(actif=True).values_list("identifiant", flat=True)
    return render(request, "portail_enqueteurs/connexion.html", {"erreur": erreur, "identifiants": identifiants})


def accueil(request):
    identifiant = request.session.get(CLE_SESSION)
    if not identifiant:
        return redirect("portail_enqueteurs:connexion")
    lien_formulaire = f"{settings.KOBO_FORM_URL_VAGUE1}?d[/data/enqueteur]={quote(identifiant)}"
    return render(request, "portail_enqueteurs/accueil.html", {
        "identifiant": identifiant,
        "lien_formulaire": lien_formulaire,
    })


def deconnexion(request):
    request.session.pop(CLE_SESSION, None)
    return redirect("portail_enqueteurs:connexion")
