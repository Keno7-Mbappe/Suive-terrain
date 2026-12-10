from django.contrib.auth.hashers import check_password, make_password
from django.db import models


class CompteEnqueteur(models.Model):
    """Identifiant/mot de passe propres au portail enquêteurs vague 1.

    Volontairement séparé du système d'authentification interne (apps.comptes) :
    ces comptes ne doivent donner accès qu'au lien du formulaire Kobo, jamais
    au tableau de bord ni à l'admin.
    """

    identifiant = models.CharField("Identifiant", max_length=30, unique=True)
    mot_de_passe_hash = models.CharField("Mot de passe (haché)", max_length=255)
    actif = models.BooleanField("Actif", default=True)

    class Meta:
        verbose_name = "Compte enquêteur (vague 1)"
        verbose_name_plural = "Comptes enquêteurs (vague 1)"
        ordering = ["identifiant"]

    def __str__(self):
        return self.identifiant

    def definir_mot_de_passe(self, mot_de_passe_clair):
        self.mot_de_passe_hash = make_password(mot_de_passe_clair)

    def verifier_mot_de_passe(self, mot_de_passe_clair):
        return check_password(mot_de_passe_clair, self.mot_de_passe_hash)
