from django.contrib import admin

from .models import CompteEnqueteur


@admin.register(CompteEnqueteur)
class CompteEnqueteurAdmin(admin.ModelAdmin):
    list_display = ["identifiant", "actif"]
    list_editable = ["actif"]
    readonly_fields = ["mot_de_passe_hash"]
    search_fields = ["identifiant"]
