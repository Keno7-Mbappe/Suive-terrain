from datetime import date

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, OuterRef, Q, Subquery
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.views import View
from django.views.generic import CreateView, ListView, UpdateView

from apps.beneficiaires.models import Beneficiaire
from apps.comptes.mixins import InstitutionScopedFormMixin, InstitutionScopedQuerysetMixin, RoleRequiredMixin
from apps.formations.models import Formation
from apps.referentiels.models import Institution

from .forms import InsertionForm
from .models import SITUATIONS_PRO, Insertion


class InsertionListView(RoleRequiredMixin, InstitutionScopedQuerysetMixin, ListView):
    allowed_roles = ("saisie", "validateur", "consultation")
    model = Insertion
    template_name = "insertions/liste.html"
    context_object_name = "insertions"
    paginate_by = 25
    institution_lookup = "beneficiaire__institution"

    def _queryset_filtree(self):
        queryset = super().get_queryset().select_related("beneficiaire", "beneficiaire__institution")
        self.recherche = self.request.GET.get("q", "").strip()
        self.filtre_situation = self.request.GET.get("situation", "")
        self.filtre_secteur = self.request.GET.get("secteur", "")
        self.filtre_institution = self.request.GET.get("institution", "")
        for mot in self.recherche.split():
            queryset = queryset.filter(Q(beneficiaire__nom__icontains=mot) | Q(beneficiaire__prenom__icontains=mot))
        if self.filtre_situation:
            queryset = queryset.filter(situation_prof=self.filtre_situation)
        if self.filtre_secteur:
            queryset = queryset.filter(secteur_activite=self.filtre_secteur)
        if self.filtre_institution:
            queryset = queryset.filter(beneficiaire__institution_id=self.filtre_institution)
        return queryset

    def get_queryset(self):
        # Le stage a sa propre rubrique (cf. StageListView) : il ne doit pas se
        # mélanger ici avec les véritables insertions professionnelles.
        return self._queryset_filtree().exclude(situation_prof="stage")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        toutes = super().get_queryset()
        repartition = dict(self.get_queryset().values_list("situation_prof").annotate(total=Count("id")))
        context["nb_emploi"] = repartition.get("emploi_salarie", 0)
        context["nb_auto_emploi"] = repartition.get("auto_emploi", 0)
        context["nb_recherche"] = repartition.get("en_recherche", 0)
        context["recherche"] = self.recherche
        context["filtre_situation"] = self.filtre_situation
        context["filtre_secteur"] = self.filtre_secteur
        context["filtre_institution"] = self.filtre_institution
        context["situations"] = [(code, libelle) for code, libelle in SITUATIONS_PRO if code != "stage"]
        context["secteurs"] = toutes.exclude(secteur_activite="").order_by("secteur_activite").values_list(
            "secteur_activite", flat=True
        ).distinct()
        context["institutions"] = (
            toutes.order_by("beneficiaire__institution__libelle")
            .values_list("beneficiaire__institution_id", "beneficiaire__institution__libelle").distinct()
        )
        querystring = self.request.GET.copy()
        querystring.pop("page", None)
        context["querystring_filtres"] = querystring.urlencode()
        context["filtres_actifs"] = bool(
            self.recherche or self.filtre_situation or self.filtre_secteur or self.filtre_institution
        )
        return context


class LigneStage:
    """Une ligne du tableau Stages : vient soit d'une Insertion (stage "avec
    formation", cf. ci-dessous), soit directement d'un Beneficiaire (stage "sans
    formation"). Les deux sources n'ayant pas le même modèle, on les normalise ici
    pour que le template n'ait qu'une seule forme de ligne à afficher."""

    def __init__(self, *, beneficiaire, structure_accueil, nom_encadrant, debut, fin, avec_formation, modifier_url):
        self.beneficiaire = beneficiaire
        self.beneficiaire_id = beneficiaire.pk
        self.structure_accueil = structure_accueil
        self.nom_encadrant = nom_encadrant
        self.debut = debut
        self.fin = fin
        self.avec_formation = avec_formation
        self.modifier_url = modifier_url


class StageListView(RoleRequiredMixin, View):
    """Rubrique dédiée aux stagiaires. Un "stage" recouvre en réalité deux
    populations bien distinctes dans ce projet (cf. apps/dashboard/views.py) :
    - "avec formation" : un bénéficiaire a suivi une vraie formation du projet
      puis a été inséré en stage (Insertion.situation_prof == "stage") ;
    - "sans formation" : un bénéficiaire a été placé directement en stage, sans
      formation du projet au préalable, le stage tenant lieu de formation
      (Beneficiaire.est_stagiaire == True, jamais présent côté Insertion).
    Cette vue fusionne les deux pour donner une vue d'ensemble unique, filtrable
    par type (cf. filtre "formation")."""

    allowed_roles = ("saisie", "validateur", "consultation")
    template_name = "insertions/stages.html"

    def _institution_utilisateur(self):
        profile = getattr(self.request.user, "profile", None)
        return profile.institution_id if profile is not None else None

    def _lignes_avec_formation(self, institution_utilisateur):
        queryset = Insertion.objects.filter(situation_prof="stage").select_related(
            "beneficiaire", "beneficiaire__institution"
        )
        if institution_utilisateur is not None:
            queryset = queryset.filter(beneficiaire__institution_id=institution_utilisateur)
        for mot in self.recherche.split():
            queryset = queryset.filter(Q(beneficiaire__nom__icontains=mot) | Q(beneficiaire__prenom__icontains=mot))
        if self.filtre_secteur:
            queryset = queryset.filter(secteur_activite=self.filtre_secteur)
        if self.filtre_institution:
            queryset = queryset.filter(beneficiaire__institution_id=self.filtre_institution)
        return [
            LigneStage(
                beneficiaire=i.beneficiaire, structure_accueil=i.structure_accueil, nom_encadrant=i.nom_encadrant,
                debut=i.date_insertion, fin=i.date_fin_stage, avec_formation=True,
                modifier_url=reverse("insertions:modifier", args=[i.pk]),
            )
            for i in queryset
        ]

    def _lignes_sans_formation(self, institution_utilisateur):
        if self.filtre_secteur:
            # Ces stagiaires n'ont pas de secteur d'activité renseigné (ce champ
            # n'existe que côté Insertion) : un filtre secteur actif ne peut donc
            # correspondre à aucun d'entre eux.
            return []
        formation_du_stage = Formation.objects.filter(
            beneficiaire_id=OuterRef("pk"), domaine="STAGE EN ENTREPRISE"
        ).order_by("-date_debut")
        queryset = Beneficiaire.objects.filter(est_stagiaire=True).select_related("institution").annotate(
            structure_stage=Subquery(formation_du_stage.values("centre")[:1]),
            debut_stage=Subquery(formation_du_stage.values("date_debut")[:1]),
            fin_stage=Subquery(formation_du_stage.values("date_fin")[:1]),
        )
        if institution_utilisateur is not None:
            queryset = queryset.filter(institution_id=institution_utilisateur)
        for mot in self.recherche.split():
            queryset = queryset.filter(Q(nom__icontains=mot) | Q(prenom__icontains=mot))
        if self.filtre_institution:
            queryset = queryset.filter(institution_id=self.filtre_institution)
        return [
            LigneStage(
                beneficiaire=b, structure_accueil=b.structure_stage or "", nom_encadrant="",
                debut=b.debut_stage, fin=b.fin_stage, avec_formation=False,
                modifier_url=reverse("beneficiaires:modifier", args=[b.pk]),
            )
            for b in queryset
        ]

    def get(self, request):
        self.recherche = request.GET.get("q", "").strip()
        self.filtre_secteur = request.GET.get("secteur", "")
        self.filtre_institution = request.GET.get("institution", "")
        self.filtre_formation = request.GET.get("formation", "")

        institution_utilisateur = self._institution_utilisateur()
        lignes_avec = self._lignes_avec_formation(institution_utilisateur)
        lignes_sans = self._lignes_sans_formation(institution_utilisateur)

        if self.filtre_formation == "avec":
            lignes = lignes_avec
        elif self.filtre_formation == "sans":
            lignes = lignes_sans
        else:
            lignes = lignes_avec + lignes_sans
        lignes.sort(key=lambda ligne: ligne.debut or date.min, reverse=True)

        paginator = Paginator(lignes, 25)
        page_obj = paginator.get_page(request.GET.get("page"))

        secteurs = (
            Insertion.objects.filter(situation_prof="stage").exclude(secteur_activite="")
            .order_by("secteur_activite").values_list("secteur_activite", flat=True).distinct()
        )
        institutions = Institution.objects.order_by("libelle").values_list("pk", "libelle")
        if institution_utilisateur is not None:
            institutions = institutions.filter(pk=institution_utilisateur)

        querystring = request.GET.copy()
        querystring.pop("page", None)

        contexte = {
            "page_obj": page_obj,
            "is_paginated": page_obj.has_other_pages(),
            "insertions": page_obj.object_list,
            "nb_avec_formation": len(lignes_avec),
            "nb_sans_formation": len(lignes_sans),
            "recherche": self.recherche,
            "filtre_secteur": self.filtre_secteur,
            "filtre_institution": self.filtre_institution,
            "filtre_formation": self.filtre_formation,
            "secteurs": secteurs,
            "institutions": institutions,
            "querystring_filtres": querystring.urlencode(),
            "filtres_actifs": bool(
                self.recherche or self.filtre_secteur or self.filtre_institution or self.filtre_formation
            ),
        }
        return render(request, self.template_name, contexte)


class InsertionCreateView(RoleRequiredMixin, InstitutionScopedFormMixin, CreateView):
    allowed_roles = ("saisie",)
    model = Insertion
    form_class = InsertionForm
    template_name = "crud/form.html"
    success_url = reverse_lazy("insertions:liste")

    def form_valid(self, form):
        messages.success(self.request, "Insertion enregistrée.")
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["titre"] = "Nouvelle insertion"
        context["retour_url"] = self.success_url
        return context


class InsertionUpdateView(RoleRequiredMixin, InstitutionScopedFormMixin, InstitutionScopedQuerysetMixin, UpdateView):
    allowed_roles = ("saisie", "validateur")
    model = Insertion
    form_class = InsertionForm
    template_name = "crud/form.html"
    success_url = reverse_lazy("insertions:liste")
    institution_lookup = "beneficiaire__institution"

    def form_valid(self, form):
        messages.success(self.request, "Insertion mise à jour.")
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["titre"] = f"Modifier {self.object}"
        context["retour_url"] = self.success_url
        context["supprimer_url"] = reverse("insertions:supprimer", args=[self.object.pk])
        context["supprimer_confirmation"] = f"Supprimer définitivement cette insertion ({self.object}) ?"
        return context


class InsertionSupprimerView(RoleRequiredMixin, View):
    allowed_roles = ("saisie", "validateur")

    def post(self, request, pk):
        queryset = Insertion.objects.all()
        profile = getattr(request.user, "profile", None)
        if profile is not None and profile.institution_id is not None:
            queryset = queryset.filter(beneficiaire__institution_id=profile.institution_id)
        insertion = get_object_or_404(queryset, pk=pk)
        reference = str(insertion)
        insertion.delete()
        messages.success(request, f"Insertion « {reference} » supprimée.")
        return redirect("insertions:liste")
