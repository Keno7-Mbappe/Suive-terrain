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
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from apps.beneficiaires.models import Beneficiaire
from apps.comptes.mixins import RoleRequiredMixin

from .forms import SoumissionCorrectionForm
from .models import STATUTS_TRAITEMENT, TYPES_FORMULAIRE, KoboSoumission, SuppressionSoumission
from .schemas import RAPPEL_SUIVI, lignes_lisibles
from .services import (
    activite_enqueteurs,
    controler_soumission,
    detail_soumissions_vague1,
    detail_suppressions_vague1,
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
    liste de bénéficiaires assignés. Un enquêteur choisi (filtre ou clic sur son
    nom) affiche en plus le détail soumission par soumission."""

    template_name = "imports/activite_enqueteurs.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        filtre_institution = self._filtre_institution()
        filtre_enqueteur = self.request.GET.get("enqueteur", "")
        lignes = activite_enqueteurs(filtre_institution)
        context["lignes"] = lignes
        context["enqueteurs"] = [ligne["enqueteur"] for ligne in lignes]
        context["filtre_enqueteur"] = filtre_enqueteur
        if filtre_enqueteur:
            context["detail_soumissions"] = detail_soumissions_vague1(filtre_institution, filtre_enqueteur)
            context["detail_suppressions"] = detail_suppressions_vague1(filtre_institution, filtre_enqueteur)
        return context


# Couleurs de l'export Excel - mêmes tons que l'habillage de l'application (bandeau bleu
# marine), et un code couleur par statut repris des badges de imports/liste.html.
_BLEU_MARINE = "1F3864"
_GRIS_ZEBRE = "F2F2F2"
_COULEURS_STATUT = {
    "integre": "C6EFCE",  # vert clair
    "erreur": "FFC7CE",  # rouge clair
    "nouveau": "FFEB9C",  # jaune clair
    "doublon": "D9D9D9",  # gris clair
}


def _sans_fuseau(moment):
    """openpyxl refuse d'écrire un datetime "aware" (avec fuseau) : Excel ne connaît
    que des dates/heures naïves. On convertit à l'heure locale avant d'écrire."""
    return timezone.localtime(moment).replace(tzinfo=None) if moment else None


def _styliser_entete(feuille, entetes):
    police = Font(name="Arial", bold=True, color="FFFFFF", size=11)
    fond = PatternFill("solid", fgColor=_BLEU_MARINE)
    for colonne, texte in enumerate(entetes, start=1):
        cellule = feuille.cell(row=1, column=colonne, value=texte)
        cellule.font = police
        cellule.fill = fond
        cellule.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    feuille.freeze_panes = "A2"
    feuille.row_dimensions[1].height = 22


def _styliser_corps(feuille, nb_colonnes, nb_lignes):
    """Filtre, zébrage et largeur de colonnes automatique - appliqué après avoir
    rempli toutes les lignes, pour pouvoir mesurer le contenu réel de chaque colonne."""
    feuille.auto_filter.ref = f"A1:{get_column_letter(nb_colonnes)}{nb_lignes + 1}"
    police = Font(name="Arial", size=10)
    bordure = Border(
        top=Side(style="thin", color="E2E2E2"), bottom=Side(style="thin", color="E2E2E2"),
        left=Side(style="thin", color="E2E2E2"), right=Side(style="thin", color="E2E2E2"),
    )
    for ligne in range(2, nb_lignes + 2):
        fond = PatternFill("solid", fgColor=_GRIS_ZEBRE) if ligne % 2 == 0 else PatternFill(fill_type=None)
        for colonne in range(1, nb_colonnes + 1):
            cellule = feuille.cell(row=ligne, column=colonne)
            cellule.font = police
            cellule.border = bordure
            cellule.fill = fond
            cellule.alignment = Alignment(vertical="center")
    for colonne in feuille.columns:
        valeurs = [str(cellule.value) for cellule in colonne if cellule.value is not None]
        largeur = max((len(v) for v in valeurs), default=10)
        feuille.column_dimensions[colonne[0].column_letter].width = min(largeur + 2, 45)


class ActiviteEnqueteurExportView(SoumissionScopeeMixin, View):
    """Export Excel complet de l'activité enquêteurs : une feuille récapitulative
    (mêmes chiffres que la page), une feuille de détail - une ligne par soumission
    vague1, avec son statut, sa correction éventuelle et à qui elle appartient -
    et une feuille listant les soumissions supprimées (qui n'ont plus d'autre détail
    à montrer que ce que SuppressionSoumission a gardé)."""

    ENTETES_RESUME = [
        "Enquêteur", "Soumissions", "Validées", "En erreur", "Modifiées", "Supprimées",
        "Joints", "Injoignables", "Numéros erronés", "Refus",
        "Bénéficiaires assignés", "Bénéficiaires restants",
    ]
    CLES_RESUME = [
        "enqueteur", "total_soumis", "validees", "en_erreur", "modifiees", "supprimees",
        "joints", "injoignables", "numeros_errones", "refus",
        "beneficiaires_assignes", "beneficiaires_restants",
    ]
    ENTETES_DETAIL = [
        "Enquêteur", "Identifiant bénéficiaire", "Nom du bénéficiaire", "Institution",
        "Statut", "Corrigée", "Issue du contact", "Reçue le", "Traitée le", "Traitée par",
    ]
    ENTETES_SUPPRESSIONS = [
        "Enquêteur", "Identifiant Kobo", "Institution", "Supprimée le", "Supprimée par",
    ]

    def get(self, request):
        filtre_institution = self._filtre_institution()
        classeur = openpyxl.Workbook()

        feuille_resume = classeur.active
        feuille_resume.title = "Résumé"
        feuille_resume.append(self.ENTETES_RESUME)
        lignes_resume = activite_enqueteurs(filtre_institution)
        for ligne in lignes_resume:
            feuille_resume.append([ligne[cle] for cle in self.CLES_RESUME])
        _styliser_entete(feuille_resume, self.ENTETES_RESUME)
        _styliser_corps(feuille_resume, len(self.ENTETES_RESUME), len(lignes_resume))

        feuille_detail = classeur.create_sheet("Détail des soumissions")
        feuille_detail.append(self.ENTETES_DETAIL)
        details = detail_soumissions_vague1(filtre_institution)
        for ligne in details:
            feuille_detail.append([
                ligne["enqueteur"], ligne["beneficiaire_id"], ligne["beneficiaire_nom"], ligne["institution"],
                ligne["statut"], ligne["corrigee"], ligne["issue_contact"],
                _sans_fuseau(ligne["recu_le"]), _sans_fuseau(ligne["traite_le"]), ligne["traite_par"],
            ])
        _styliser_entete(feuille_detail, self.ENTETES_DETAIL)
        _styliser_corps(feuille_detail, len(self.ENTETES_DETAIL), len(details))
        for indice, ligne in enumerate(details, start=2):
            couleur = _COULEURS_STATUT.get(ligne["statut_code"])
            if couleur:
                feuille_detail.cell(row=indice, column=5).fill = PatternFill("solid", fgColor=couleur)
        for lettre_colonne in ("H", "I"):
            for cellule in feuille_detail[lettre_colonne][1:]:
                cellule.number_format = "DD/MM/YYYY HH:MM"

        feuille_suppr = classeur.create_sheet("Suppressions")
        feuille_suppr.append(self.ENTETES_SUPPRESSIONS)
        suppressions = detail_suppressions_vague1(filtre_institution)
        for ligne in suppressions:
            feuille_suppr.append([
                ligne["enqueteur"], ligne["kobo_submission_id"], ligne["institution"],
                _sans_fuseau(ligne["supprime_le"]), ligne["supprime_par"],
            ])
        _styliser_entete(feuille_suppr, self.ENTETES_SUPPRESSIONS)
        _styliser_corps(feuille_suppr, len(self.ENTETES_SUPPRESSIONS), len(suppressions))
        for cellule in feuille_suppr["D"][1:]:
            cellule.number_format = "DD/MM/YYYY HH:MM"

        reponse = HttpResponse(
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        horodatage = timezone.now().strftime("%Y-%m-%d_%Hh%M")
        reponse["Content-Disposition"] = f'attachment; filename="activite_enqueteurs_{horodatage}.xlsx"'
        classeur.save(reponse)
        return reponse


# Conservé sous ce nom : « Réessayer » est le même geste que « Valider » pour une soumission en erreur.
SoumissionReessayerView = SoumissionValiderView
