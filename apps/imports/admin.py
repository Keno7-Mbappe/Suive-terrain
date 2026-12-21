from django.contrib import admin

from .models import KoboSoumission, SuppressionSoumission


class EnqueteurListFilter(admin.SimpleListFilter):
    """Filtre par enquêteur, à partir du champ "enqueteur" du JSON de soumission
    (pas une colonne à part - cf. KoboSoumission.donnees_brutes)."""

    title = "enquêteur"
    parameter_name = "enqueteur"

    def lookups(self, request, model_admin):
        valeurs = (
            KoboSoumission.objects.exclude(donnees_brutes__enqueteur__isnull=True)
            .exclude(donnees_brutes__enqueteur="")
            .order_by("donnees_brutes__enqueteur")
            .values_list("donnees_brutes__enqueteur", flat=True)
            .distinct()
        )
        return [(valeur, valeur) for valeur in valeurs]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(donnees_brutes__enqueteur=self.value())
        return queryset


@admin.register(KoboSoumission)
class KoboSoumissionAdmin(admin.ModelAdmin):
    list_display = ["type_formulaire", "kobo_submission_id", "enqueteur", "statut", "recu_le", "traite_le"]
    list_filter = ["type_formulaire", "statut", EnqueteurListFilter]
    search_fields = ["kobo_submission_id"]
    readonly_fields = ["donnees_brutes", "recu_le"]

    @admin.display(description="Enquêteur")
    def enqueteur(self, obj):
        return obj.donnees_effectives.get("enqueteur", "") or "—"


@admin.register(SuppressionSoumission)
class SuppressionSoumissionAdmin(admin.ModelAdmin):
    list_display = ["type_formulaire", "kobo_submission_id", "enqueteur", "institution", "supprime_le", "supprime_par"]
    list_filter = ["type_formulaire"]
    search_fields = ["kobo_submission_id", "enqueteur"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
