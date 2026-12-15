"""Liste des bénéficiaires telle que les formulaires Kobo la consomment : un
identifiant (`name`), un libellé lisible pour l'enquêteur, et les informations
de rappel (nom, institution, région, formation suivie, fin de formation,
téléphone) affichées dès la sélection. Source unique pour l'export CSV
(`export_kobo_choices`) et la publication dans le formulaire déployé
(`publier_beneficiaires_kobo`)."""

from apps.beneficiaires.models import Beneficiaire


def ligne_beneficiaire(b, toutes_formations=None):
    """Rappel d'un seul bénéficiaire, au même format qu'une ligne de `lignes_beneficiaires`
    - réutilisé tel quel par la soumission vague 1 construite côté serveur
    (apps.imports.services.soumettre_vague1), pour ne jamais recalculer ce rappel
    différemment entre la liste Kobo et la saisie du portail enquêteurs."""
    if toutes_formations is None:
        toutes_formations = list(b.formations.all())  # Formation.Meta.ordering = ["-date_debut"]
    derniere_formation = toutes_formations[0] if toutes_formations else None
    date_fin = derniere_formation.date_fin if derniere_formation else None
    # Un même bénéficiaire peut avoir suivi plusieurs formations : on les liste
    # toutes (domaines distincts, du plus récent au plus ancien) plutôt que de
    # n'en garder qu'une et de faire disparaître les autres du rappel enquêteur.
    domaines_distincts = []
    for formation in toutes_formations:
        if formation.domaine and formation.domaine not in domaines_distincts:
            domaines_distincts.append(formation.domaine)
    domaine_formation = ", ".join(domaines_distincts)
    nom_prenom = f"{b.prenom} {b.nom}".strip()
    return {
        "name": b.id_beneficiaire,
        "label": f"{b.id_beneficiaire} – {nom_prenom} ({b.institution.libelle})",
        "nom_prenom": nom_prenom,
        "institution": b.institution.libelle,
        "region": b.get_region_display(),
        "domaine_formation": domaine_formation or "Non renseigné",
        "date_fin_formation": date_fin.isoformat() if date_fin else "",
        "telephone": b.telephone,
        # Repris tels quels par le questionnaire vague 1 (décembre 2026) : les
        # questions réfugié/handicap n'y sont posées que pour confirmer un profil
        # déjà connu, pas pour le découvrir (cf. apps.imports.services).
        "est_refugie": "oui" if b.est_refugie else "non",
        "est_handicape": "oui" if b.situation_handicap else "non",
    }


def lignes_beneficiaires():
    lignes = []
    beneficiaires = (
        Beneficiaire.objects.select_related("institution").prefetch_related("formations").order_by("id_beneficiaire")
    )
    for b in beneficiaires:
        lignes.append(ligne_beneficiaire(b, list(b.formations.all())))
    return lignes
