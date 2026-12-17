from django.contrib import admin

from .models import Satisfaction, SatisfactionInstitution, SatisfactionVague1


@admin.register(Satisfaction)
class SatisfactionAdmin(admin.ModelAdmin):
    list_display = ["beneficiaire", "vague", "note_globale", "recommande"]
    list_filter = ["vague", "amelioration_employabilite", "recommande"]
    search_fields = ["beneficiaire__id_beneficiaire", "beneficiaire__nom", "beneficiaire__prenom"]
    autocomplete_fields = ["beneficiaire"]


@admin.register(SatisfactionVague1)
class SatisfactionVague1Admin(admin.ModelAdmin):
    list_display = ["beneficiaire", "vague", "satisf_globale", "satisf_contenu_qualite", "satisf_formateurs"]
    list_filter = ["vague"]
    search_fields = ["beneficiaire__id_beneficiaire", "beneficiaire__nom", "beneficiaire__prenom"]
    autocomplete_fields = ["beneficiaire"]


@admin.register(SatisfactionInstitution)
class SatisfactionInstitutionAdmin(admin.ModelAdmin):
    list_display = ["institution", "vague", "note_globale"]
    list_filter = ["vague", "institution"]
