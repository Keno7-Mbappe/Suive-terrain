from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.views import View

from apps.comptes.mixins import RoleRequiredMixin
from apps.suivis.models import VAGUES

from .services import generer_rapport_vague


class RapportsIndexView(RoleRequiredMixin, View):
    allowed_roles = ("validateur", "consultation")

    def get(self, request):
        return render(request, "reporting/index.html", {"vagues": VAGUES})


class RapportVagueExcelView(RoleRequiredMixin, View):
    allowed_roles = ("validateur",)

    def get(self, request, code):
        libelles = dict(VAGUES)
        if code not in libelles:
            raise Http404("Vague de suivi inconnue.")
        profile = getattr(request.user, "profile", None)
        institution_id = profile.institution_id if profile else None

        classeur = generer_rapport_vague(code, institution_id=institution_id)
        response = HttpResponse(
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        nom_fichier = f"rapport_vague_{code}.xlsx"
        response["Content-Disposition"] = f'attachment; filename="{nom_fichier}"'
        classeur.save(response)
        return response
