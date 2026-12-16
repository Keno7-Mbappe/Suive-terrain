from django.db import models

REGIONS = [
    ("djibouti", "Djibouti"),
    ("ali_sabieh", "Ali Sabieh"),
    ("arta", "Arta"),
    ("dikhil", "Dikhil"),
    ("tadjourah", "Tadjourah"),
    ("obock", "Obock"),
    # Région précise non fournie par certaines listes (ex. stagiaires INAP/ANEFIP en
    # entreprise) : le fichier source ne donne que "Régions de l'intérieur" plutôt que
    # l'une des 5 régions ci-dessus - distinct de Djibouti plutôt que d'y être mélangé.
    ("regions_interieur", "Régions de l'intérieur"),
]

TYPES_INSTITUTION = [
    ("dgfp", "DGFP"),
    ("inap", "INAP"),
    ("anefip", "ANEFIP"),
    ("autre", "Autre"),
]


class Institution(models.Model):
    libelle = models.CharField("Libellé", max_length=255)
    type = models.CharField("Type", max_length=30, choices=TYPES_INSTITUTION)
    region = models.CharField("Région", max_length=30, choices=REGIONS)

    class Meta:
        ordering = ["libelle"]
        verbose_name = "Institution"
        verbose_name_plural = "Institutions"

    def __str__(self):
        return self.libelle
