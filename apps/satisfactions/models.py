from django.db import models

from apps.suivis.models import VAGUES

NOTES = [(i, str(i)) for i in range(1, 6)]

AMELIORATIONS_EMPLOYABILITE = [
    ("tout_a_fait", "Tout à fait"),
    ("plutot", "Plutôt"),
    ("peu", "Peu"),
    ("pas_du_tout", "Pas du tout"),
]

UTILITE_DISPOSITIF = [
    ("pleinement", "Pleinement"),
    ("partiellement", "Partiellement"),
    ("peu", "Peu"),
    ("pas_du_tout", "Pas du tout"),
]

# Modalités du module satisfaction du questionnaire vague 1 (décembre 2026) -
# formulation reprise telle quelle de la demande de modification du questionnaire,
# distincte de NOTES (échelle brute 1-5 de l'ancien formulaire "suivi").
NOTES_SATISFACTION_VAGUE1 = [
    (1, "1 : Pas du tout satisfait(e)"),
    (2, "2 : Peu satisfait(e)"),
    (3, "3 : Moyennement satisfait(e)"),
    (4, "4 : Satisfait(e)"),
    (5, "5 : Très satisfait(e)"),
]


class Satisfaction(models.Model):
    beneficiaire = models.ForeignKey(
        "beneficiaires.Beneficiaire", on_delete=models.CASCADE, related_name="satisfactions",
        verbose_name="Bénéficiaire",
    )
    vague = models.CharField("Vague de suivi", max_length=3, choices=VAGUES)
    note_formation = models.PositiveSmallIntegerField("Note formation", choices=NOTES)
    note_formateurs = models.PositiveSmallIntegerField("Note formateurs", choices=NOTES)
    note_contenus = models.PositiveSmallIntegerField("Note contenus", choices=NOTES)
    note_equipements = models.PositiveSmallIntegerField("Note équipements", choices=NOTES)
    note_accueil = models.PositiveSmallIntegerField("Note conditions d'accueil", choices=NOTES)
    amelioration_employabilite = models.CharField(
        "Amélioration de l'employabilité", max_length=20, choices=AMELIORATIONS_EMPLOYABILITE
    )
    recommande = models.BooleanField("Recommande la formation")
    raison_non_recommande = models.TextField("Raison (si ne recommande pas)", blank=True)
    points_positifs = models.TextField("Points positifs", blank=True)
    points_a_ameliorer = models.TextField("Points à améliorer", blank=True)

    # Cf. Suivi.soumission_kobo : supprimer la soumission supprime aussi cette ligne.
    soumission_kobo = models.ForeignKey(
        "imports.KoboSoumission", on_delete=models.CASCADE, null=True, blank=True,
        related_name="satisfactions_creees", editable=False,
    )

    class Meta:
        unique_together = [("beneficiaire", "vague")]
        ordering = ["-id"]

    def __str__(self):
        return f"{self.beneficiaire_id} - {self.get_vague_display()}"

    @property
    def note_globale(self):
        notes = [self.note_formation, self.note_formateurs, self.note_contenus, self.note_equipements, self.note_accueil]
        return round(sum(notes) / len(notes), 2)


class SatisfactionVague1(models.Model):
    """Module satisfaction du questionnaire vague 1 (décembre 2026) : seulement 3
    questions (note globale, contenu/qualité, formateurs), posées à tous les
    bénéficiaires joints ayant consenti à répondre, quelle que soit leur situation
    actuelle. Modèle distinct de `Satisfaction` (5 notes, propre à l'ancien
    formulaire "suivi") plutôt que de lui ajouter des champs qu'il ne renseigne
    pas."""

    beneficiaire = models.ForeignKey(
        "beneficiaires.Beneficiaire", on_delete=models.CASCADE, related_name="satisfactions_vague1",
        verbose_name="Bénéficiaire",
    )
    vague = models.CharField("Vague de suivi", max_length=3, choices=VAGUES)
    satisf_globale = models.PositiveSmallIntegerField(
        "Satisfaction globale de la formation reçue", choices=NOTES_SATISFACTION_VAGUE1,
        null=True, blank=True,
    )
    satisf_contenu_qualite = models.PositiveSmallIntegerField(
        "Satisfaction du contenu et de la qualité de la formation", choices=NOTES_SATISFACTION_VAGUE1,
        null=True, blank=True,
    )
    satisf_formateurs = models.PositiveSmallIntegerField(
        "Satisfaction de la qualité des formateurs", choices=NOTES_SATISFACTION_VAGUE1,
        null=True, blank=True,
    )

    # Cf. Suivi.soumission_kobo : supprimer la soumission supprime aussi cette ligne.
    soumission_kobo = models.ForeignKey(
        "imports.KoboSoumission", on_delete=models.CASCADE, null=True, blank=True,
        related_name="satisfactions_vague1_creees", editable=False,
    )

    class Meta:
        unique_together = [("beneficiaire", "vague")]
        ordering = ["-id"]
        verbose_name = "Satisfaction (vague 1)"
        verbose_name_plural = "Satisfactions (vague 1)"

    def __str__(self):
        return f"{self.beneficiaire_id} - {self.get_vague_display()}"


class SatisfactionInstitution(models.Model):
    """Satisfaction des institutions partenaires (DGFP/INAP/ANEFIP) à l'égard du
    DISPOSITIF DE SUIVI lui-même (qualité des données, outils
    de collecte, tableaux de bord, appui technique, coordination) - pas une simple
    reprise du questionnaire de satisfaction des bénéficiaires, qui n'aurait pas de
    sens pour une institution (elle ne suit pas la formation)."""

    institution = models.ForeignKey(
        "referentiels.Institution", on_delete=models.CASCADE, related_name="satisfactions_institution",
        verbose_name="Institution",
    )
    vague = models.CharField("Vague de suivi", max_length=3, choices=VAGUES)
    fonction_repondant = models.CharField("Fonction du répondant", max_length=150, blank=True)
    date_reponse = models.DateField("Date de la réponse", null=True, blank=True)

    note_qualite_donnees = models.PositiveSmallIntegerField("Qualité et fiabilité des données", choices=NOTES)
    note_outils_collecte = models.PositiveSmallIntegerField("Outils de collecte mis à disposition", choices=NOTES)
    note_tableaux_bord = models.PositiveSmallIntegerField("Utilité des tableaux de bord", choices=NOTES)
    note_appui_technique = models.PositiveSmallIntegerField("Appui technique reçu", choices=NOTES)
    note_coordination = models.PositiveSmallIntegerField("Coordination entre les structures", choices=NOTES)

    utilite_dispositif = models.CharField(
        "Le dispositif répond-il aux besoins de la structure ?", max_length=20, choices=UTILITE_DISPOSITIF
    )
    difficultes = models.TextField("Difficultés rencontrées", blank=True)
    recommandations = models.TextField("Recommandations d'amélioration", blank=True)

    # Cf. Suivi.soumission_kobo : supprimer la soumission supprime aussi cette ligne.
    soumission_kobo = models.ForeignKey(
        "imports.KoboSoumission", on_delete=models.CASCADE, null=True, blank=True,
        related_name="satisfactions_institution_creees", editable=False,
    )

    class Meta:
        unique_together = [("institution", "vague")]
        ordering = ["-id"]
        verbose_name = "Satisfaction institutionnelle"
        verbose_name_plural = "Satisfactions institutionnelles"

    def __str__(self):
        return f"{self.institution} - {self.get_vague_display()}"

    @property
    def note_globale(self):
        notes = [
            self.note_qualite_donnees, self.note_outils_collecte, self.note_tableaux_bord,
            self.note_appui_technique, self.note_coordination,
        ]
        return round(sum(notes) / len(notes), 2)
