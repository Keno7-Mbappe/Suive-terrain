from django import forms
from django.db.models import Value
from django.db.models.functions import Concat

from apps.beneficiaires.models import CAMPS_REFUGIES, TYPES_HANDICAP, Beneficiaire
from apps.imports.services import ids_beneficiaires_deja_enquetes
from apps.satisfactions.models import NOTES_SATISFACTION_VAGUE1
from apps.suivis.models import (
    CANAUX_CONTACT,
    DELAIS_EMPLOI_VAGUE1,
    ISSUES_CONTACT,
    LIENS_FORMATION,
    OUI_NON,
    PROPOSITIONS_EMBAUCHE_VAGUE1,
    SECTEURS,
    SITUATIONS_ACTUELLES,
    UTILITES_FORMATION_VAGUE1,
)

SITUATIONS_EMPLOI = ("emploi", "auto_emploi")
SITUATIONS_STAGE = ("stage", "stage_formation")
SITUATIONS_SANS_EMPLOI = ("recherche", "etudes", "inactif")

# Choix proposés par le formulaire vague1 : sans "etudes" ("En études ou en
# nouvelle formation"), retiré de la liste des réponses à la demande du
# 17/12/2026, ni "formation" ("Reparti en formation"), retiré à la demande du
# 19/12/2026 - les deux codes restent dans SITUATIONS_ACTUELLES pour ne pas
# casser l'affichage des réponses déjà enregistrées avec ces codes.
SITUATIONS_VAGUE1 = [choix for choix in SITUATIONS_ACTUELLES if choix[0] not in ("etudes", "formation")]


class FicheSuiviVague1Form(forms.Form):
    """Reprend les questions du questionnaire Kobo « vague 1 » de décembre 2026
    (Dernier kobo+repartionenqueteur/PDCED-Skills_kobo-enquete-terrain_14-12-26.xlsx)
    posées à l'enquêteur - PAS son champ "enqueteur" : celui-ci ne vient jamais du
    navigateur, uniquement de la session authentifiée du portail
    (cf. apps.imports.services.soumettre_vague1).

    Tous les champs à choix unique utilisent RadioSelect (boutons à cliquer,
    comme sur Kobo) plutôt qu'un <select> : contrairement à un <select>, un
    groupe de boutons radio ne présélectionne jamais une réponse que
    l'enquêteur n'a pas choisie - seul le bénéficiaire reste une liste
    déroulante (avec recherche), trop longue pour des boutons.

    Les questions réfugié/handicap ("refugie", "handicap") ne servent qu'à
    confirmer un profil déjà connu en base (cf. gabarit fiche.html, qui ne les
    affiche que si `beneficiaire.est_refugie`/`situation_handicap` l'indique) -
    `clean()` applique la même règle côté serveur."""

    beneficiaire = forms.ModelChoiceField(
        queryset=Beneficiaire.objects.none(), label="Bénéficiaire",
        empty_label="— Choisir —",
    )
    canal = forms.ChoiceField(choices=CANAUX_CONTACT, label="Canal du contact", widget=forms.RadioSelect)
    date_contact = forms.DateField(
        label="Date du contact", widget=forms.DateInput(attrs={"type": "date"}),
    )
    issue_contact = forms.ChoiceField(choices=ISSUES_CONTACT, label="Issue du contact", widget=forms.RadioSelect)

    consentement = forms.ChoiceField(
        choices=OUI_NON, label="Acceptez-vous de répondre à quelques questions ?",
        required=False, widget=forms.RadioSelect,
    )
    situation = forms.ChoiceField(
        choices=SITUATIONS_VAGUE1, label="Quelle est votre situation aujourd'hui ?",
        required=False, widget=forms.RadioSelect,
    )
    secteur = forms.ChoiceField(
        choices=SECTEURS, label="Dans quel secteur travaillez-vous ?", required=False, widget=forms.RadioSelect,
    )
    entreprise = forms.CharField(
        label="Dans quelle entreprise travaillez-vous ou faites-vous votre stage ?", required=False,
    )
    lien_formation = forms.ChoiceField(
        choices=LIENS_FORMATION, label="Votre activité est-elle en lien avec la formation que vous avez suivie ?",
        required=False, widget=forms.RadioSelect,
    )
    delai_emploi = forms.ChoiceField(
        choices=DELAIS_EMPLOI_VAGUE1, label="Combien de temps après la fin de votre formation avez-vous trouvé ce travail ?",
        required=False, widget=forms.RadioSelect,
    )
    stage_paye = forms.ChoiceField(
        choices=OUI_NON, label="Votre stage est-il rémunéré ?", required=False, widget=forms.RadioSelect,
    )
    proposition_embauche = forms.ChoiceField(
        choices=PROPOSITIONS_EMBAUCHE_VAGUE1,
        label="La structure d'accueil vous a-t-elle proposé un emploi à la fin du stage ?",
        required=False, widget=forms.RadioSelect,
    )
    deja_emploi = forms.ChoiceField(
        choices=OUI_NON,
        label="Depuis la fin de votre formation, avez-vous déjà occupé un emploi, même de courte durée ?",
        required=False, widget=forms.RadioSelect,
    )

    utilite_formation = forms.ChoiceField(
        choices=UTILITES_FORMATION_VAGUE1, label="La formation vous a-t-elle aidé à trouver ou à exercer un emploi ?",
        required=False, widget=forms.RadioSelect,
    )
    recommande = forms.ChoiceField(
        choices=OUI_NON, label="Recommanderiez-vous cette formation à un proche ?",
        required=False, widget=forms.RadioSelect,
    )
    accord_rappel = forms.ChoiceField(
        choices=OUI_NON, label="Acceptez-vous d'être recontacté pour les prochaines vagues de l'enquête ?",
        required=False, widget=forms.RadioSelect,
    )

    # Module satisfaction : posé à tous les bénéficiaires joints ayant consenti à
    # répondre, quelle que soit leur situation actuelle (pas de dépendance à
    # "situation", contrairement à secteur/entreprise/lien_formation...).
    satisf_globale = forms.ChoiceField(
        choices=NOTES_SATISFACTION_VAGUE1, label="Globalement, êtes-vous satisfait(e) de la formation reçue ?",
        required=False, widget=forms.RadioSelect,
    )
    satisf_contenu_qualite = forms.ChoiceField(
        choices=NOTES_SATISFACTION_VAGUE1,
        label="Êtes-vous satisfait(e) du contenu et de la qualité de la formation reçue ?",
        required=False, widget=forms.RadioSelect,
    )
    satisf_formateurs = forms.ChoiceField(
        choices=NOTES_SATISFACTION_VAGUE1,
        label="Êtes-vous satisfait(e) de la qualité des formateurs et de leur manière de dispenser la formation ?",
        required=False, widget=forms.RadioSelect,
    )

    refugie = forms.ChoiceField(
        choices=OUI_NON, label="Êtes-vous bien réfugié(e) ?", required=False, widget=forms.RadioSelect,
    )
    camp = forms.ChoiceField(
        choices=CAMPS_REFUGIES, label="Dans quel camp vivez-vous ?", required=False, widget=forms.RadioSelect,
    )
    handicap = forms.ChoiceField(
        choices=OUI_NON, label="Êtes-vous bien en situation de handicap ?", required=False, widget=forms.RadioSelect,
    )
    type_handicap = forms.ChoiceField(
        choices=TYPES_HANDICAP, label="De quel type de handicap s'agit-il ?", required=False, widget=forms.RadioSelect,
    )

    observations = forms.CharField(
        label="Observations", required=False, widget=forms.Textarea(attrs={"rows": 3}),
    )

    def __init__(self, *args, identifiant_enqueteur=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._identifiant_enqueteur = identifiant_enqueteur
        # Trié sur "prénom nom" reconstitué (et non sur nom/prénom séparément) : c'est
        # l'ordre de la colonne unique "Nom et prénom" du fichier de répartition remis
        # aux enquêteurs - prenom contient toujours le 1er mot de cette colonne, nom le
        # reste. Trier par nom/prénom séparés donnerait un ordre alphabétique différent
        # de celui de la liste papier/Excel que l'enquêteur a sous les yeux.
        self.fields["beneficiaire"].queryset = Beneficiaire.objects.filter(
            enqueteur_vague1=identifiant_enqueteur
        ).exclude(
            # Déjà enquêté par ce même enquêteur : masqué tant que la soumission existe,
            # réapparaît automatiquement si elle est supprimée (cf. SoumissionSupprimerView).
            pk__in=ids_beneficiaires_deja_enquetes(identifiant_enqueteur)
        ).annotate(
            nom_complet=Concat("prenom", Value(" "), "nom"),
        ).order_by("nom_complet")

    def _obligatoire(self, cleaned, champ, message="Obligatoire pour cette situation."):
        if not cleaned.get(champ):
            self.add_error(champ, message)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("issue_contact") != "joint":
            return cleaned

        self._obligatoire(cleaned, "consentement", "Obligatoire quand le contact a été joint.")
        if cleaned.get("consentement") != "oui":
            # Refus de répondre : aucune des questions suivantes n'a de sens, cf. fiche.html
            # (data-depend="...;consentement:oui") qui les masque côté enquêteur.
            return cleaned

        for champ in (
            "situation", "utilite_formation", "recommande", "accord_rappel",
            "satisf_globale", "satisf_contenu_qualite", "satisf_formateurs",
        ):
            self._obligatoire(cleaned, champ, "Obligatoire quand le contact a été joint.")

        situation = cleaned.get("situation")
        if situation in SITUATIONS_EMPLOI + SITUATIONS_STAGE:
            self._obligatoire(cleaned, "secteur")
            self._obligatoire(cleaned, "entreprise")
        if situation in SITUATIONS_EMPLOI:
            self._obligatoire(cleaned, "lien_formation")
            self._obligatoire(cleaned, "delai_emploi")
        if situation in SITUATIONS_STAGE:
            self._obligatoire(cleaned, "stage_paye")
            self._obligatoire(cleaned, "proposition_embauche")
        if situation in SITUATIONS_SANS_EMPLOI:
            self._obligatoire(cleaned, "deja_emploi")

        beneficiaire = cleaned.get("beneficiaire")
        if beneficiaire is not None and beneficiaire.est_refugie:
            self._obligatoire(cleaned, "refugie", "Confirmez le statut de réfugié(e).")
        if cleaned.get("refugie") == "oui":
            self._obligatoire(cleaned, "camp", "Précisez le camp de résidence.")
        if beneficiaire is not None and beneficiaire.situation_handicap:
            self._obligatoire(cleaned, "handicap", "Confirmez la situation de handicap.")
        if cleaned.get("handicap") == "oui":
            self._obligatoire(cleaned, "type_handicap", "Précisez le type de handicap.")
        return cleaned
