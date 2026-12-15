"""Importe, depuis le formulaire Kobo « vague 1 » déjà déployé, la répartition
nominative bénéficiaire -> enquêteur (`Beneficiaire.enqueteur_vague1`).

Cette répartition n'est pas recalculable en base : elle vient d'un fichier de
répartition fourni hors application, et n'existait jusqu'ici que dans la liste
de choix embarquée dans le formulaire Kobo (colonne "enqueteur" de la liste
"beneficiaire"). Sert une fois à la bascule vers la saisie côté serveur
(apps.portail_enqueteurs), et peut être relancée sans risque si la répartition
est un jour republiée sur Kobo (idempotent).
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

import requests

from apps.beneficiaires.models import Beneficiaire

TIMEOUT = 60


class Command(BaseCommand):
    help = "Importe la répartition bénéficiaire -> enquêteur depuis le formulaire Kobo vague 1 déployé."

    def handle(self, *args, **options):
        if not settings.KOBO_API_TOKEN or not settings.KOBO_ASSET_UID_VAGUE1:
            raise CommandError("KOBO_API_TOKEN et KOBO_ASSET_UID_VAGUE1 doivent être renseignés.")

        base = settings.KOBO_API_BASE_URL.rstrip("/")
        asset_url = f"{base}/api/v2/assets/{settings.KOBO_ASSET_UID_VAGUE1}/"
        headers = {"Authorization": f"Token {settings.KOBO_API_TOKEN}"}

        reponse = requests.get(asset_url, headers=headers, params={"format": "json"}, timeout=TIMEOUT)
        reponse.raise_for_status()
        contenu = reponse.json()["content"]

        affectations = {
            c["name"]: (c.get("enqueteur") or "").strip()
            for c in contenu["choices"]
            if c.get("list_name") == "beneficiaire"
        }
        if not affectations:
            raise CommandError("Aucune liste de choix 'beneficiaire' trouvée dans le formulaire déployé.")

        trouves = 0
        introuvables = []
        for id_beneficiaire, enqueteur in affectations.items():
            maj = Beneficiaire.objects.filter(pk=id_beneficiaire).update(enqueteur_vague1=enqueteur)
            if maj:
                trouves += 1
            else:
                introuvables.append(id_beneficiaire)

        self.stdout.write(self.style.SUCCESS(
            f"{trouves}/{len(affectations)} bénéficiaire(s) mis à jour avec leur enquêteur vague 1."
        ))
        if introuvables:
            self.stdout.write(self.style.WARNING(
                f"{len(introuvables)} identifiant(s) du formulaire Kobo introuvable(s) en base : "
                + ", ".join(introuvables[:10]) + (" ..." if len(introuvables) > 10 else "")
            ))
