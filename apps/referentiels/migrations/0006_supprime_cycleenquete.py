# Generated manually: le cycle d'enquete est remplace par la vague de suivi
# (cf. apps.satisfactions.migrations.0006_cycle_vers_vague) - plus aucune
# reference ne pointe vers ce modele.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('referentiels', '0005_alter_institution_region'),
        ('satisfactions', '0006_cycle_vers_vague'),
    ]

    operations = [
        migrations.DeleteModel(
            name='CycleEnquete',
        ),
    ]
