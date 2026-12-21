import logging

import openpyxl
from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.generic import ListView, TemplateView

from apps.beneficiaires.models import Beneficiaire
from apps.comptes.mixins import RoleRequiredMixin

from .forms import SoumissionCorrectionForm
from .models import STATUTS_TRAITEMENT, TYPES_FORMULAIRE, KoboSoumission, SuppressionSoumission
from .schemas import RAPPEL_SUIVI, lignes_lisibles
from .services import (
    activite_enqueteurs,
    controler_soumission,
    supprimer_soumission_kobo,
    synchroniser_tout,
    traiter_soumission,
)

logger = logging.getLogger(__name__)


class SoumissionScopeeMixin(RoleRequiredMixin):
    """Réservé aux validateurs (et administrateurs) ; un validateur rattaché à une
    institution ne voit que les soumissions de cette institution."""

    allowed_roles = ("validateur",)

    def get_soumission(self, pk):
        return get_object_or_404(self.get_queryset(), pk=pk)

    def get_queryset(self):
        return KoboSoumission.objects.select_related("institution", "traite_par").filter(
            **self._filtre_institution()
        )

    def _filtre_institution(self):
        profile = getattr(self.request.user, "profile", None)
        if profile is None or profile.institution_id is None:
            return {}
        return {"institution_id": profile.institution_id}

    def rediriger_apres_action(self, defaut):
        cible = self.request.POST.get("next")
        if cible and url_has_allowed_host_and_scheme(cible, allowed_hosts={self.request.get_host()}):
            return redirect(cible)
        return redirect(defaut)


class SoumissionListView(SoumissionScopeeMixin, ListView):
    """File d'attente de validation des questionnaires Kobo : tout ce qui arrive de
    Kobo attend ici qu'un validateur le relise avant d'entrer dans la base."""

    template_name = "imports/liste.html"
    context_object_name = "soumissions"
    paginate_by = 25

    def get_queryset(self):
        queryset = super().get_queryset()
        self.filtre_statut = self.request.GET.get("statut", "")
        self.filtre_type = self.request.GET.get("type", "")
        self.filtre_enqueteur = self.request.GET.get("enqueteur", "")
        if self.filtre_statut:
            queryset = queryset.filter(statut=self.filtre_statut)
        if self.filtre_type:
            queryset = queryset.filter(type_formulaire=self.filtre_type)
        if self.filtre_enqueteur:
            queryset = queryset.filter(donnees_brutes__enqueteur=self.filtre_enqueteur)
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        toutes = super().get_queryset()

        # Chiffres clés : reflètent les filtres Formulaire/Enquêteur (mais pas Statut,
        # puisque ces 4 chiffres sont justement une répartition par statut).
        portee = toutes
        if self.filtre_type:
            portee = portee.filter(type_formulaire=self.filtre_type)
        if self.filtre_enqueteur:
            portee = portee.filter(donnees_brutes__enqueteur=self.filtre_enqueteur)

        context["statuts"] = STATUTS_TRAITEMENT
        context["types_formulaire"] = TYPES_FORMULAIRE
        context["filtre_statut"] = self.filtre_statut
        context["filtre_type"] = self.filtre_type
        context["filtre_enqueteur"] = self.filtre_enqueteur
        context["enqueteurs"] = (
            toutes.exclude(donnees_brutes__enqueteur__isnull=True)
            .exclude(donnees_brutes__enqueteur="")
            .order_by("donnees_brutes__enqueteur")
            .values_list("donnees_brutes__enqueteur", flat=True)
            .distinct()
        )
        context["nb_total"] = portee.count()
        context["nb_nouveau"] = portee.filter(statut="nouveau").count()
        context["nb_erreur"] = portee.filter(statut="erreur").count()
        context["nb_integre"] = portee.filter(statut="integre").count()
        return context


class SoumissionActualiserView(SoumissionScopeeMixin, View):
    """Va chercher sur Kobo les questionnaires soumis depuis la dernière actualisation
    et les dépose « à valider » (rien n'est intégré à la base à ce stade)."""

    def post(self, request):
        nouvelles = 0
        for resultat in synchroniser_tout():
            if resultat["erreur"]:
                messages.warning(request, f"{resultat['libelle']} : {resultat['erreur']}.")
            nouvelles += resultat["nouvelles"]
        if nouvelles:
            messages.success(request, f"{nouvelles} nouvelle(s) soumission(s) reçue(s) de Kobo, à valider.")
        else:
            messages.info(request, "Aucune nouvelle soumission sur Kobo.")
        return redirect("imports:liste")


class SoumissionDetailView(SoumissionScopeeMixin, View):
    """Lecture complète d'une soumission : le formulaire rempli, en clair, avec les
    points d'attention et les actions possibles (valider, corriger, supprimer)."""

    def get(self, request, pk):
        soumission = self.get_soumission(pk)
        donnees = soumission.donnees_effectives
        beneficiaire = None
        if soumission.type_formulaire in ("suivi", "vague1"):
            beneficiaire = Beneficiaire.objects.select_related("institution").filter(
                pk=donnees.get("selection/id_beneficiaire")
            ).first()
        rappel = [
            (libelle, donnees.get(cle)) for cle, libelle in RAPPEL_SUIVI if donnees.get(cle) not in (None, "")
        ] if soumission.type_formulaire in ("suivi", "vague1") else []
        return render(request, "imports/detail.html", {
            "soumission": soumission,
            "sections": lignes_lisibles(soumission.type_formulaire, donnees),
            "rappel": rappel,
            "beneficiaire": beneficiaire,
            "alertes": controler_soumission(soumission),
            "peut_valider": soumission.statut in ("nouveau", "erreur"),
            "peut_ecarter": soumission.statut != "integre",
        })


class SoumissionCorrigerView(SoumissionScopeeMixin, View):
    template_name = "imports/corriger.html"

    def _rendu(self, request, soumission, form):
        return render(request, self.template_name, {"soumission": soumission, "form": form})

    def get(self, request, pk):
        soumission = self.get_soumission(pk)
        return self._rendu(request, soumission, SoumissionCorrectionForm(soumission=soumission))

    def post(self, request, pk):
        soumission = self.get_soumission(pk)
        form = SoumissionCorrectionForm(request.POST, soumission=soumission)
        if not form.is_valid():
            return self._rendu(request, soumission, form)
        form.enregistrer()
        messages.success(
            request, "Correction enregistrée. Les données reçues de Kobo sont conservées telles quelles ; "
                     "la soumission est à valider avec vos corrections."
        )
        return redirect("imports:detail", pk=soumission.pk)


class SoumissionValiderView(SoumissionScopeeMixin, View):
    """Intègre la version effective de la soumission dans la base (et donc le tableau de bord)."""

    def post(self, request, pk):
        soumission = self.get_soumission(pk)
        if traiter_soumission(soumission, utilisateur=request.user):
            messages.success(request, "Soumission validée : les données sont maintenant dans la base et le tableau de bord.")
        else:
            messages.error(request, f"Validation impossible : {soumission.erreur}")
        return self.rediriger_apres_action(reverse("imports:detail", args=[soumission.pk]))


class SoumissionSupprimerView(SoumissionScopeeMixin, View):
    def post(self, request, pk):
        soumission = self.get_soumission(pk)
        reference = str(soumission)
        creees = {
            "suivi": soumission.suivis_crees.count(),
            "satisfaction": soumission.satisfactions_creees.count(),
            "insertion": soumission.insertions_creees.count(),
            "satisfaction institutionnelle": soumission.satisfactions_institution_creees.count(),
        }
        # Capturé avant le delete() : sert uniquement à la rubrique "Activité enquêteurs"
        # (combien de ses soumissions ont été supprimées) - un DELETE ne laisse sinon
        # aucune trace, cf. SuppressionSoumission.
        trace = SuppressionSoumission(
            type_formulaire=soumission.type_formulaire, kobo_submission_id=soumission.kobo_submission_id,
            enqueteur=soumission.enqueteur, institution=soumission.institution, supprime_par=request.user,
        )
        try:
            supprimer_soumission_kobo(soumission.type_formulaire, soumission.kobo_submission_id)
        except Exception:
            logger.exception(
                "Échec de la suppression Kobo de la soumission %s (#%s)",
                soumission.pk, soumission.kobo_submission_id,
            )
            messages.warning(
                request,
                "Supprimée ici, mais Kobo n'a pas confirmé la suppression côté serveur : "
                "elle pourrait réapparaître à la prochaine synchronisation.",
            )
        soumission.delete()
        trace.save()
        libelles = [nom for nom, n in creees.items() if n]
        if libelles:
            messages.success(
                request,
                f"{reference} supprimée, ainsi que ce qu'elle avait créé dans la base ({', '.join(libelles)}).",
            )
        else:
            messages.success(request, f"{reference} supprimée.")
        return redirect("imports:liste")


class SoumissionMarquerDoublonView(SoumissionScopeeMixin, View):
    """Écarte une soumission (doublon, test...) sans la supprimer : elle reste
    consultable et, surtout, n'est pas re-téléchargée depuis Kobo à la prochaine synchro."""

    def post(self, request, pk):
        soumission = self.get_soumission(pk)
        if soumission.statut == "integre":
            messages.error(request, "Une soumission déjà intégrée ne peut pas être écartée.")
            return redirect("imports:detail", pk=soumission.pk)
        soumission.statut = "doublon"
        soumission.erreur = ""
        soumission.traite_le = timezone.now()
        soumission.traite_par = request.user
        soumission.save(update_fields=["statut", "erreur", "traite_le", "traite_par"])
        messages.success(request, f"Soumission {soumission.kobo_submission_id} écartée.")
        return self.rediriger_apres_action(reverse("imports:liste"))


class ActiviteEnqueteurView(SoumissionScopeeMixin, TemplateView):
    """Pour chaque enquêteur (vague1) : combien de fiches soumises/validées/en
    erreur/corrigées/supprimées, la répartition des contacts, et où en est sa
    liste de bénéficiaires assignés."""

    template_name = "imports/activite_enqueteurs.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["lignes"] = activite_enqueteurs(self._filtre_institution())
        return context


class ActiviteEnqueteurExportView(SoumissionScopeeMixin, View):
    """Même tableau que ActiviteEnqueteurView, en téléchargement Excel."""

    ENTETES = [
        "Enquêteur", "Soumissions", "Validées", "En erreur", "Modifiées", "Supprimées",
        "Joints", "Injoignables", "Numéros erronés", "Refus",
        "Bénéficiaires assignés", "Bénéficiaires restants",
    ]
    CLES = [
        "enqueteur", "total_soumis", "validees", "en_erreur", "modifiees", "supprimees",
        "joints", "injoignables", "numeros_errones", "refus",
        "beneficiaires_assignes", "beneficiaires_restants",
    ]

    def get(self, request):
        classeur = openpyxl.Workbook()
        feuille = classeur.active
        feuille.title = "Activité enquêteurs"
        feuille.append(self.ENTETES)
        for ligne in activite_enqueteurs(self._filtre_institution()):
            feuille.append([ligne[cle] for cle in self.CLES])
        for colonne in feuille.columns:
            largeur = max(len(str(cellule.value)) for cellule in colonne)
            feuille.column_dimensions[colonne[0].column_letter].width = largeur + 2

        reponse = HttpResponse(
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        horodatage = timezone.now().strftime("%Y-%m-%d_%Hh%M")
        reponse["Content-Disposition"] = f'attachment; filename="activite_enqueteurs_{horodatage}.xlsx"'
        classeur.save(reponse)
        return reponse


# Conservé sous ce nom : « Réessayer » est le même geste que « Valider » pour une soumission en erreur.
SoumissionReessayerView = SoumissionValiderView
