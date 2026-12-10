import secrets
import string

from django.core.management.base import BaseCommand

from apps.portail_enqueteurs.models import CompteEnqueteur

IDENTIFIANTS = [
    "dgfp1", "dgfp2", "dgfp3",
    "inap1", "inap2", "inap3", "inap4",
    "anefip1", "anefip2",
]

ALPHABET_SANS_AMBIGUS = "ABCDEFGHJKMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789"


def generer_mot_de_passe(longueur=12):
    return "".join(secrets.choice(ALPHABET_SANS_AMBIGUS) for _ in range(longueur))


class Command(BaseCommand):
    help = (
        "Cree (ou reinitialise avec --reinitialiser) les comptes du portail enqueteurs "
        "vague 1, avec un mot de passe aleatoire affiche une seule fois a l'ecran. "
        "Ces mots de passe ne sont jamais ecrits dans un fichier versionne."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--reinitialiser",
            action="store_true",
            help="Regenere aussi le mot de passe des comptes qui existent deja.",
        )

    def handle(self, *args, **options):
        reinitialiser = options["reinitialiser"]
        lignes = []
        for identifiant in IDENTIFIANTS:
            compte, cree = CompteEnqueteur.objects.get_or_create(identifiant=identifiant)
            if cree or reinitialiser:
                mot_de_passe = generer_mot_de_passe()
                compte.definir_mot_de_passe(mot_de_passe)
                compte.actif = True
                compte.save()
                lignes.append((identifiant, mot_de_passe, "cree" if cree else "reinitialise"))
            else:
                lignes.append((identifiant, None, "existant - inchange"))

        self.stdout.write("")
        self.stdout.write(self.style.WARNING(
            "Mots de passe generes - a copier MAINTENANT, ils ne seront plus jamais affiches :"
        ))
        for identifiant, mot_de_passe, statut in lignes:
            if mot_de_passe:
                self.stdout.write(f"  {identifiant:10s} {mot_de_passe:14s} ({statut})")
            else:
                self.stdout.write(f"  {identifiant:10s} {'':14s} ({statut})")
        self.stdout.write("")
