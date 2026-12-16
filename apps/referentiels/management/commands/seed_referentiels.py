from django.core.management.base import BaseCommand

from apps.referentiels.models import Institution

INSTITUTIONS = [
    ("DGFP", "dgfp", "djibouti"),
    ("INAP", "inap", "djibouti"),
    ("ANEFIP", "anefip", "djibouti"),
]


class Command(BaseCommand):
    help = "Initialise les référentiels de base (institutions) décrits dans le cahier des charges."

    def handle(self, *args, **options):
        for libelle, type_institution, region in INSTITUTIONS:
            _, created = Institution.objects.get_or_create(
                libelle=libelle, defaults={"type": type_institution, "region": region}
            )
            self.stdout.write(f"{'Créée' if created else 'Existante'} : institution {libelle}")

        self.stdout.write(self.style.SUCCESS("Référentiels initialisés."))
