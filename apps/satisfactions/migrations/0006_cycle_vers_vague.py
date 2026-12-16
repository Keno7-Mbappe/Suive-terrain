# Generated manually: remplace le cycle d'enquete (periode calendaire commune a
# tous les repondants) par la vague de suivi M+3/M+6/M+12, deja utilisee cote
# Suivi - aucune donnee de production a migrer (0 ligne Satisfaction/
# SatisfactionInstitution au moment de ce changement).

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('satisfactions', '0005_satisfaction_soumission_kobo_and_more'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='satisfaction',
            options={'ordering': ['-id']},
        ),
        migrations.AlterModelOptions(
            name='satisfactioninstitution',
            options={'ordering': ['-id'], 'verbose_name': 'Satisfaction institutionnelle', 'verbose_name_plural': 'Satisfactions institutionnelles'},
        ),
        migrations.AlterUniqueTogether(
            name='satisfaction',
            unique_together=set(),
        ),
        migrations.AlterUniqueTogether(
            name='satisfactioninstitution',
            unique_together=set(),
        ),
        migrations.RemoveField(
            model_name='satisfaction',
            name='cycle',
        ),
        migrations.RemoveField(
            model_name='satisfactioninstitution',
            name='cycle',
        ),
        migrations.AddField(
            model_name='satisfaction',
            name='vague',
            field=models.CharField(choices=[('m3', 'M+3'), ('m6', 'M+6'), ('m12', 'M+12')], default='m3', max_length=3, verbose_name='Vague de suivi'),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name='satisfactioninstitution',
            name='vague',
            field=models.CharField(choices=[('m3', 'M+3'), ('m6', 'M+6'), ('m12', 'M+12')], default='m3', max_length=3, verbose_name='Vague de suivi'),
            preserve_default=False,
        ),
        migrations.AlterUniqueTogether(
            name='satisfaction',
            unique_together={('beneficiaire', 'vague')},
        ),
        migrations.AlterUniqueTogether(
            name='satisfactioninstitution',
            unique_together={('institution', 'vague')},
        ),
    ]
