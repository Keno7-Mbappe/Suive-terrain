"""Applique sur le formulaire Kobo « vague 1 » déjà déployé les deux changements
structurels de la demande de modification du questionnaire du 17/12/2026 :

  - retire la modalité "etudes" ("En études ou en nouvelle formation",
    équivalent le plus proche de "En reprise de formation") de la liste de
    réponses de la question "Quelle est votre situation aujourd'hui ?" ;
  - ajoute le module satisfaction (3 questions, groupe "bascule"), posé à tous
    les bénéficiaires joints ayant consenti à répondre.

Rien d'autre n'est modifié : même liste de bénéficiaires, mêmes libellés des
questions existantes (déjà conformes au formulaire Kobo, cf. point 1 de la
demande). Le lien/UID du formulaire ne change jamais - seule sa version est
redéployée, comme le fait déjà `publier_beneficiaires_kobo`.

Par défaut (sans --appliquer), affiche ce qui serait fait sans rien modifier.
Avant toute modification réelle, la définition actuelle est sauvegardée dans
kobo_forms/sauvegardes/ (dossier ignoré par Git) pour pouvoir revenir en arrière.
"""

import json
import random
import string
from datetime import datetime
from pathlib import Path

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

TIMEOUT = 60

NOTES_SATISFACTION_VAGUE1 = [
    ("1", "1 : Pas du tout satisfait(e)"),
    ("2", "2 : Peu satisfait(e)"),
    ("3", "3 : Moyennement satisfait(e)"),
    ("4", "4 : Satisfait(e)"),
    ("5", "5 : Très satisfait(e)"),
]

NOUVELLES_QUESTIONS_SATISFACTION = [
    ("satisf_globale", "Globalement, êtes-vous satisfait(e) de la formation reçue ?"),
    ("satisf_contenu_qualite", "Êtes-vous satisfait(e) du contenu et de la qualité de la formation reçue ?"),
    ("satisf_formateurs",
     "Êtes-vous satisfait(e) de la qualité des formateurs et de leur manière de dispenser la formation ?"),
]

RELEVANCE_BASCULE = "selected(${issue_contact}, 'joint') and selected(${consentement}, 'oui')"


def _kuid():
    """Identifiant interne Kobo pour une ligne de survey/choices - même format
    (9 caractères alphanumériques) que ceux déjà attribués par Kobo."""
    alphabet = string.ascii_letters + string.digits
    return "".join(random.choices(alphabet, k=9))


class Command(BaseCommand):
    help = "Retire 'etudes' de la liste 'situation' et ajoute le module satisfaction au formulaire vague1 déployé."

    def add_arguments(self, parser):
        parser.add_argument(
            "--appliquer", action="store_true",
            help="Applique réellement la modification sur Kobo (sinon, affiche seulement ce qui serait fait).",
        )

    def handle(self, *args, **options):
        if not settings.KOBO_API_TOKEN or not settings.KOBO_ASSET_UID_VAGUE1:
            raise CommandError("KOBO_API_TOKEN et KOBO_ASSET_UID_VAGUE1 doivent être renseignés dans .env.")

        base = settings.KOBO_API_BASE_URL.rstrip("/")
        asset_url = f"{base}/api/v2/assets/{settings.KOBO_ASSET_UID_VAGUE1}/"
        headers = {"Authorization": f"Token {settings.KOBO_API_TOKEN}"}

        reponse = requests.get(asset_url, headers=headers, params={"format": "json"}, timeout=TIMEOUT)
        reponse.raise_for_status()
        asset = reponse.json()
        contenu = asset["content"]

        if any(c.get("list_name") == "echelle_satisfaction" for c in contenu["choices"]):
            self.stdout.write(self.style.WARNING(
                "Le module satisfaction (liste 'echelle_satisfaction') est déjà présent - rien à faire."
            ))
            return

        # --- 1) Retirer "etudes" de la liste "situation" ---------------------
        choices = [
            c for c in contenu["choices"]
            if not (c.get("list_name") == "situation" and c.get("name") == "etudes")
        ]
        if len(choices) == len(contenu["choices"]):
            raise CommandError("Choix 'situation'/'etudes' introuvable dans le formulaire déployé - vérifier à la main.")
        self.stdout.write("Choix 'etudes' retiré de la liste 'situation'.")

        # --- 2) Ajouter la liste de choix de l'échelle de satisfaction -------
        for code, label in NOTES_SATISFACTION_VAGUE1:
            choices.append({
                "list_name": "echelle_satisfaction", "name": code, "$autovalue": code,
                "label": [label], "$kuid": _kuid(),
            })
        self.stdout.write(f"{len(NOTES_SATISFACTION_VAGUE1)} modalités ajoutées pour 'echelle_satisfaction'.")

        # --- 3) Insérer le groupe "bascule" juste avant "observations" -------
        survey = list(contenu["survey"])
        index_observations = next(
            (i for i, row in enumerate(survey) if row.get("name") == "observations"), None
        )
        if index_observations is None:
            raise CommandError("Ligne 'observations' introuvable dans le formulaire déployé - vérifier à la main.")

        nouvelles_lignes = [{
            "name": "bascule", "type": "begin_group", "$kuid": _kuid(),
            "label": ["Module satisfaction"], "relevant": RELEVANCE_BASCULE,
        }]
        for name, label in NOUVELLES_QUESTIONS_SATISFACTION:
            nouvelles_lignes.append({
                "name": name, "type": "select_one", "$kuid": _kuid(),
                "label": [label], "required": True, "select_from_list_name": "echelle_satisfaction",
            })
        nouvelles_lignes.append({"name": "bascule", "type": "end_group", "$kuid": _kuid()})

        survey = survey[:index_observations] + nouvelles_lignes + survey[index_observations:]
        self.stdout.write(
            f"Groupe 'bascule' ({len(NOUVELLES_QUESTIONS_SATISFACTION)} questions satisfaction) "
            f"inséré avant 'observations'."
        )

        nouveau_contenu = dict(contenu)
        nouveau_contenu["survey"] = survey
        nouveau_contenu["choices"] = choices

        if not options["appliquer"]:
            self.stdout.write(self.style.WARNING(
                "Mode aperçu (--appliquer non précisé) : rien n'a été envoyé à Kobo."
            ))
            return

        sauvegarde = self._sauvegarder(asset)
        self.stdout.write(f"Définition actuelle sauvegardée : {sauvegarde}")

        reponse = requests.patch(asset_url, headers=headers, json={"content": nouveau_contenu}, timeout=TIMEOUT)
        if not reponse.ok:
            raise CommandError(f"Kobo a refusé la mise à jour ({reponse.status_code}) : {reponse.text[:500]}")
        version_id = reponse.json()["version_id"]

        reponse = requests.patch(
            f"{asset_url}deployment/", headers=headers, json={"active": True, "version_id": version_id},
            timeout=TIMEOUT,
        )
        if not reponse.ok:
            raise CommandError(
                f"Contenu enregistré (brouillon) mais redéploiement refusé ({reponse.status_code}) : "
                f"{reponse.text[:500]}"
            )
        self.stdout.write(self.style.SUCCESS(f"Formulaire vague1 redéployé (version {version_id})."))

    def _sauvegarder(self, asset):
        dossier = Path(settings.BASE_DIR) / "kobo_forms" / "sauvegardes"
        dossier.mkdir(parents=True, exist_ok=True)
        chemin = dossier / f"{asset['uid']}_{datetime.now():%Y%m%d_%H%M%S}.json"
        chemin.write_text(json.dumps(asset, ensure_ascii=False, indent=1), encoding="utf-8")
        return chemin
