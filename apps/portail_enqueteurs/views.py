import logging
import threading

from django.contrib import messages
from django.db import connections
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse

from apps.beneficiaires.models import Beneficiaire
from apps.imports.kobo_beneficiaires import ligne_beneficiaire
from apps.imports.services import soumettre_vague1, sync_form

from .forms import FicheSuiviVague1Form
from .models import CompteEnqueteur

logger = logging.getLogger(__name__)

CLE_SESSION = "identifiant_enqueteur_vague1"


def _synchroniser_vague1_en_arriere_plan():
    """sync_form("vague1") fait plusieurs allers-retours réseau vers Kobo (plusieurs
    secondes) : lancé dans un fil séparé pour que l'enquêteur voie "Fiche envoyée"
    tout de suite, sans attendre que la fiche apparaisse dans l'écran de validation.
    Un échec ici n'est pas grave - la synchronisation manuelle ("Actualiser depuis
    Kobo") la rattrapera de toute façon."""
    try:
        sync_form("vague1")
    except Exception:
        logger.exception("Échec de la synchronisation immédiate après soumission vague1")
    finally:
        connections.close_all()


def connexion(request):
    erreur = None
    if request.method == "POST":
        identifiant = request.POST.get("identifiant", "").strip()
        mot_de_passe = request.POST.get("mot_de_passe", "")
        compte = CompteEnqueteur.objects.filter(identifiant__iexact=identifiant, actif=True).first()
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
    return render(request, "portail_enqueteurs/accueil.html", {"identifiant": identifiant})


def nouvelle_fiche(request):
    """Remplace l'ancien lien Kobo public pré-rempli par URL (?d[enqueteur]=...,
    modifiable par quiconque dans la barre d'adresse) : la fiche est saisie ici,
    et c'est le serveur qui construit et envoie la soumission à Kobo avec
    l'identifiant de CETTE session authentifiée - jamais une valeur fournie par
    le formulaire ou l'URL."""
    identifiant = request.session.get(CLE_SESSION)
    if not identifiant:
        return redirect("portail_enqueteurs:connexion")

    if request.method == "POST":
        form = FicheSuiviVague1Form(request.POST, identifiant_enqueteur=identifiant)
        if form.is_valid():
            try:
                soumettre_vague1(identifiant, form.cleaned_data.pop("beneficiaire"), form.cleaned_data)
            except Exception:
                logger.exception("Échec d'envoi d'une soumission vague1 (enquêteur %s)", identifiant)
                messages.error(
                    request,
                    "Impossible d'envoyer la fiche à Kobo pour le moment (connexion ou serveur Kobo "
                    "indisponible). Rien n'a été perdu : réessayez dans quelques instants.",
                )
            else:
                threading.Thread(
                    target=_synchroniser_vague1_en_arriere_plan,
                    name="sync-vague1-arriere-plan", daemon=True,
                ).start()
                messages.success(request, "Fiche envoyée.")
                return redirect("portail_enqueteurs:nouvelle_fiche")
    else:
        form = FicheSuiviVague1Form(identifiant_enqueteur=identifiant)

    return render(request, "portail_enqueteurs/fiche.html", {
        "form": form, "identifiant": identifiant,
        "titre": "Nouvelle fiche bénéficiaire", "retour_url": reverse("portail_enqueteurs:accueil"),
    })


def rappel_beneficiaire(request, pk):
    """Rappel des informations connues du bénéficiaire (comme les champs en
    lecture seule du formulaire Kobo), affiché quand l'enquêteur le choisit
    dans la fiche - scopé au même enquêteur que la fiche elle-même, jamais
    accessible pour un bénéficiaire affecté à quelqu'un d'autre."""
    identifiant = request.session.get(CLE_SESSION)
    if not identifiant:
        return JsonResponse({"erreur": "Non authentifié."}, status=401)
    beneficiaire = (
        Beneficiaire.objects.filter(pk=pk, enqueteur_vague1=identifiant)
        .select_related("institution").prefetch_related("formations")
        .first()
    )
    if beneficiaire is None:
        raise Http404
    return JsonResponse(ligne_beneficiaire(beneficiaire))


def deconnexion(request):
    request.session.pop(CLE_SESSION, None)
    return redirect("portail_enqueteurs:connexion")
