from django import forms

from apps.beneficiaires.models import PAYS_ORIGINE_REFUGIE, TYPES_HANDICAP, Beneficiaire
from apps.suivis.models import CANAUX_CONTACT, ISSUES_CONTACT, LIENS_FORMATION, SITUATIONS_ACTUELLES

from apps.imports.schemas import PARCOURS_VAGUE1, STATUTS_STAGE_VAGUE1

OUI_NON = [("oui", "Oui"), ("non", "Non")]


def _avec_vide(choices):
    """Un <select> HTML sans choix vide affiche et retient silencieusement sa
    première option comme si elle avait été choisie (visible surtout avec la
    saisie "une question à la fois" : passer à la suivante sans toucher au
    champ soumettrait quand même cette première valeur). Chaque question à
    choix unique doit donc démarrer sans réponse pré-sélectionnée, comme sur
    Kobo."""
    return [("", "— Choisir —")] + list(choices)


class FicheSuiviVague1Form(forms.Form):
    """Reprend les questions du formulaire Kobo « vague 1 » (kobo_forms/enquete_terrain_vague1.xlsx)
    posées à l'enquêteur - PAS son champ "enqueteur" : celui-ci ne vient jamais du
    navigateur, uniquement de la session authentifiée du portail
    (cf. apps.imports.services.soumettre_vague1)."""

    beneficiaire = forms.ModelChoiceField(
        queryset=Beneficiaire.objects.none(), label="Bénéficiaire",
        empty_label="— Choisir —",
    )
    canal = forms.ChoiceField(choices=_avec_vide(CANAUX_CONTACT), label="Canal du contact")
    date_contact = forms.DateField(
        label="Date du contact", widget=forms.DateInput(attrs={"type": "date"}),
    )
    issue_contact = forms.ChoiceField(choices=_avec_vide(ISSUES_CONTACT), label="Issue du contact")

    parcours = forms.ChoiceField(
        choices=_avec_vide(PARCOURS_VAGUE1), label="Voie d'entrée dans le projet", required=False,
    )
    situation = forms.ChoiceField(
        choices=_avec_vide(SITUATIONS_ACTUELLES), label="Situation aujourd'hui", required=False,
    )
    lien_formation = forms.ChoiceField(
        choices=_avec_vide(LIENS_FORMATION), label="Lien avec la formation ou le stage suivi", required=False,
    )
    statut_stage = forms.ChoiceField(
        choices=_avec_vide(STATUTS_STAGE_VAGUE1), label="Le stage est-il achevé ou toujours en cours ?",
        required=False,
    )
    stage_paye = forms.ChoiceField(choices=_avec_vide(OUI_NON), label="Le stage est-il payant ?", required=False)

    refugie = forms.ChoiceField(choices=_avec_vide(OUI_NON), label="Réfugié(e) ?", required=False)
    pays_origine = forms.ChoiceField(
        choices=_avec_vide(PAYS_ORIGINE_REFUGIE), label="Pays d'origine", required=False,
    )
    handicap = forms.ChoiceField(choices=_avec_vide(OUI_NON), label="Situation de handicap ?", required=False)
    type_handicap = forms.ChoiceField(
        choices=_avec_vide(TYPES_HANDICAP), label="Type de handicap", required=False,
    )

    observations = forms.CharField(
        label="Observations", required=False, widget=forms.Textarea(attrs={"rows": 3}),
    )

    def __init__(self, *args, identifiant_enqueteur=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._identifiant_enqueteur = identifiant_enqueteur
        self.fields["beneficiaire"].queryset = Beneficiaire.objects.filter(
            enqueteur_vague1=identifiant_enqueteur
        ).order_by("nom", "prenom")

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("issue_contact") == "joint" and not cleaned.get("situation"):
            self.add_error("situation", "Obligatoire quand le contact a été joint.")
        situation = cleaned.get("situation")
        if situation in ("stage", "stage_formation") and not cleaned.get("statut_stage"):
            self.add_error("statut_stage", "Obligatoire pour un stage.")
        if cleaned.get("refugie") == "oui" and not cleaned.get("pays_origine"):
            self.add_error("pays_origine", "Précisez le pays d'origine.")
        if cleaned.get("handicap") == "oui" and not cleaned.get("type_handicap"):
            self.add_error("type_handicap", "Précisez le type de handicap.")
        return cleaned
