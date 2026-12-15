import hashlib

from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.db.models import Avg, Count, Min, Q
from django.shortcuts import render

from apps.beneficiaires.models import SEXES, Beneficiaire
from apps.certifications.models import Certification
from apps.formations.models import Formation
from apps.imports.models import KoboSoumission
from apps.insertions.models import SITUATIONS_PRO, Insertion
from apps.referentiels.models import REGIONS, CycleEnquete, Institution
from apps.satisfactions.models import Satisfaction, SatisfactionInstitution
from apps.suivis.models import VAGUES, Suivi

ORDRE_TRANCHES_AGE = ["<20", "20-30", "31-40", "41-50", ">50"]
CODES_INSTITUTIONS = ["dgfp", "inap", "anefip"]
# Situations de Suivi.situation_actuelle considérées comme une insertion (cf.
# evolution_insertion ci-dessous) - mêmes situations que Insertion.situation_prof,
# mais sous les codes propres au modèle Suivi (questionnaire vague 1).
SITUATIONS_INSEREES_SUIVI = ["emploi", "auto_emploi"]
DIMENSIONS = ["note_formation", "note_formateurs", "note_contenus", "note_equipements", "note_accueil"]
LIBELLES_DIMENSIONS = ["Formation", "Formateurs", "Contenus", "Équipements", "Accueil"]
DIMENSIONS_INSTITUTION = [
    "note_qualite_donnees", "note_outils_collecte", "note_tableaux_bord", "note_appui_technique", "note_coordination",
]
# Le cache est vidé à chaque écriture faite par l'application (cf. signals.py) : la durée ne
# borne que le retard des imports faits hors du serveur web (commande sync_kobo).
DUREE_CACHE_SECONDES = 300


def _taux(numerateur, denominateur):
    return round(numerateur / denominateur * 100, 1) if denominateur else 0


def _liste_repartition(lignes, cle, total, libelles=None, limite=None, code_field=None, segments_par_cle=None):
    """Transforme des lignes {cle: code, "total": n} en éléments d'affichage
    [{libelle, valeur, pct}] où pct est la part du total (barres de progression).
    `code_field`, s'il est donné, ajoute un champ "code" stable (ex. type
    d'institution) utilisable pour un style qui ne dépend pas de l'ordre
    d'affichage (cf. couleur fixe par institution). `segments_par_cle`, s'il est
    donné, ajoute la répartition par institution de CHAQUE ligne (ex. quelles
    institutions composent telle région), pour des barres empilées en vue
    "toutes institutions" plutôt qu'un aplat orange."""
    libelles = libelles or {}
    lignes = list(lignes)[:limite] if limite else list(lignes)
    return [
        {
            "libelle": libelles.get(ligne[cle], ligne[cle]) or "Non renseigné",
            "valeur": ligne["total"],
            "pct": _taux(ligne["total"], total),
            **({"code": ligne[code_field]} if code_field else {}),
            **(
                {"segments": _segments_institution(segments_par_cle.get(ligne[cle], {}), ligne["total"])}
                if segments_par_cle is not None
                else {}
            ),
        }
        for ligne in lignes
    ]


def _segments_institution(repartition, total):
    """Découpe un total en segments par institution (pour les barres empilées du
    parcours, sur la vue non filtrée) : une couleur par institution, proportionnelle
    à sa part. Vide si une seule institution est représentée (filtre actif) ou
    si le total est nul, pour ne pas superposer un segment inutile sur la couleur
    thématique déjà appliquée par `.dash[data-theme-institution]`."""
    if not total or len(repartition) < 2:
        return []
    return [
        {"code": code, "pct": _taux(repartition[code], total)}
        for code in CODES_INSTITUTIONS
        if repartition.get(code)
    ]


def _moyenne(valeurs):
    valeurs = [v for v in valeurs if v is not None]
    return round(sum(valeurs) / len(valeurs), 2) if valeurs else None


def _compter_anomalies(beneficiaires):
    """Incohérences factuelles détectables automatiquement (pas de simples
    doublons, déjà traités séparément) : âge implausible, ou un événement du
    parcours daté avant même le début de la formation qui l'a permis."""
    nb = 0
    for b in beneficiaires.only("id_beneficiaire", "date_naissance", "date_enregistrement"):
        if b.date_naissance is None:
            continue  # âge incalculable sans date de naissance connue
        age = b.date_enregistrement.year - b.date_naissance.year
        if (b.date_enregistrement.month, b.date_enregistrement.day) < (b.date_naissance.month, b.date_naissance.day):
            age -= 1
        if age < 14 or age > 70:
            nb += 1

    premieres_formations = dict(
        Formation.objects.filter(beneficiaire__in=beneficiaires)
        .values("beneficiaire").annotate(debut=Min("date_debut")).values_list("beneficiaire", "debut")
    )
    for insertion in Insertion.objects.filter(beneficiaire__in=beneficiaires, date_insertion__isnull=False):
        debut_formation = premieres_formations.get(insertion.beneficiaire_id)
        if debut_formation and insertion.date_insertion < debut_formation:
            nb += 1
    for certification in Certification.objects.filter(beneficiaire__in=beneficiaires):
        debut_formation = premieres_formations.get(certification.beneficiaire_id)
        if debut_formation and certification.date_certification < debut_formation:
            nb += 1
    return nb


def _calculer_contexte(
    cycle_id, institution_id, domaine="", region="", sexe="", certification="", refugie="", handicap="",
    stagiaire="",
):
    """Toutes les statistiques du tableau de bord. Les requêtes sont regroupées
    (agrégats conditionnels) : la base est distante, chaque aller-retour coûte cher."""
    beneficiaires = Beneficiaire.objects.all()
    if institution_id:
        beneficiaires = beneficiaires.filter(institution_id=institution_id)
    if domaine:
        beneficiaires = beneficiaires.filter(formations__domaine=domaine).distinct()
    if region:
        beneficiaires = beneficiaires.filter(region=region)
    if sexe:
        beneficiaires = beneficiaires.filter(sexe=sexe)
    if certification == "certifie":
        beneficiaires = beneficiaires.filter(certifications__isnull=False).distinct()
    elif certification == "non_certifie":
        beneficiaires = beneficiaires.filter(certifications__isnull=True)
    if refugie == "oui":
        beneficiaires = beneficiaires.filter(est_refugie=True)
    elif refugie == "non":
        beneficiaires = beneficiaires.filter(est_refugie=False)
    if handicap == "oui":
        beneficiaires = beneficiaires.filter(situation_handicap=True)
    elif handicap == "non":
        beneficiaires = beneficiaires.filter(situation_handicap=False)
    if stagiaire == "oui":
        beneficiaires = beneficiaires.filter(est_stagiaire=True)
    elif stagiaire == "non":
        beneficiaires = beneficiaires.filter(est_stagiaire=False)

    profil = beneficiaires.aggregate(
        total=Count("id_beneficiaire"),
        femmes=Count("id_beneficiaire", filter=Q(sexe="F")),
        hommes=Count("id_beneficiaire", filter=Q(sexe="M")),
        avec_telephone=Count("id_beneficiaire", filter=~Q(telephone="")),
        # "Stagiaires" = ceux dont le stage vaut formation (pas de vraie formation
        # du projet), par opposition aux stages qui suivent une formation (cf.
        # situation_prof="stage" côté Insertion, comptés ailleurs comme un résultat
        # d'insertion, pas ici).
        stagiaires=Count("id_beneficiaire", filter=Q(est_stagiaire=True)),
    )
    total_beneficiaires = profil["total"]

    formations = Formation.objects.filter(beneficiaire__in=beneficiaires)
    stats_formations = formations.aggregate(
        total=Count("id"),
        abandons=Count("id", filter=Q(statut_formation="abandonnee")),
        formes=Count("beneficiaire", filter=Q(statut_formation="achevee"), distinct=True),
    )
    total_formes = stats_formations["formes"]

    # total_certifies/total_certificats : calculés plus bas (cf. certifies_par_institution),
    # une fois la répartition par institution disponible - certaines institutions (DGFP,
    # ANEFIP) ne délivrent pas de certificat distinct de la formation elle-même.

    # Le stage a sa propre rubrique : ce n'est ni une formation, ni une insertion
    # professionnelle. "Insérés" ne compte donc que l'emploi salarié et l'auto-emploi
    # (le stage qui suit une vraie formation du projet est un résultat d'insertion
    # à part entière, mais reste exclu de ce chiffre pour ne pas le confondre avec
    # un emploi ; cf. total_stagiaires ci-dessus pour l'autre cas, stage SANS
    # formation du projet).
    insertions = Insertion.objects.filter(beneficiaire__in=beneficiaires)
    situations_insertion = ["emploi_salarie", "auto_emploi"]
    stats_insertions = insertions.aggregate(
        inseres=Count("beneficiaire", filter=Q(situation_prof__in=situations_insertion), distinct=True),
        delai=Avg("delai_insertion_mois", filter=Q(situation_prof__in=situations_insertion)),
        # Stage qui suit une vraie formation du projet (par opposition à total_stagiaires
        # ci-dessous, le stage SANS formation du projet - cf. commentaire ci-dessus).
        stages_avec_formation=Count("beneficiaire", filter=Q(situation_prof="stage"), distinct=True),
    )
    total_inseres = stats_insertions["inseres"]
    delai = stats_insertions["delai"]
    total_stages_avec_formation = stats_insertions["stages_avec_formation"]
    total_stagiaires = profil["stagiaires"]

    satisfactions = Satisfaction.objects.filter(beneficiaire__in=beneficiaires)
    if cycle_id:
        satisfactions = satisfactions.filter(cycle_id=cycle_id)
    # Un bénéficiaire peut répondre à chaque cycle : on compte les personnes, pas les
    # réponses, sinon le taux de réponse dépasserait 100 % sans filtre de cycle.
    notes = satisfactions.aggregate(
        nb_repondants=Count("beneficiaire", distinct=True), **{d: Avg(d) for d in DIMENSIONS}
    )
    nb_repondants = notes["nb_repondants"]
    satisfaction_globale = _moyenne([round(notes[d], 2) if notes[d] is not None else None for d in DIMENSIONS])

    total_suivis = Suivi.objects.filter(beneficiaire__in=beneficiaires).values("beneficiaire").distinct().count()

    # Satisfaction des institutions (DGFP/INAP/ANEFIP) à l'égard du dispositif de
    # suivi lui-même (pilotage interne, pas un résultat bénéficiaire).
    reponses_institution = SatisfactionInstitution.objects.all()
    if institution_id:
        reponses_institution = reponses_institution.filter(institution_id=institution_id)
    if cycle_id:
        reponses_institution = reponses_institution.filter(cycle_id=cycle_id)
    notes_institution = reponses_institution.aggregate(
        nb=Count("id"), **{d: Avg(d) for d in DIMENSIONS_INSTITUTION}
    )
    satisfaction_institution = _moyenne([notes_institution[d] for d in DIMENSIONS_INSTITUTION])

    kobo = KoboSoumission.objects.exclude(statut="doublon").aggregate(
        total=Count("id"),
        integrees=Count("id", filter=Q(statut="integre")),
        a_valider=Count("id", filter=Q(statut="nouveau")),
        en_erreur=Count("id", filter=Q(statut="erreur")),
    )

    # Répartition par institution de chaque indicateur "Qualité des données" (parmi les
    # joignables/suivis/validées, quelles institutions) — mêmes barres empilées que
    # le parcours, inutile si un filtre institution est déjà actif.
    joignables_par_institution, suivis_par_institution, kobo_valides_par_institution = {}, {}, {}
    if not institution_id:
        for r in beneficiaires.exclude(telephone="").values("institution__type").annotate(total=Count("id_beneficiaire")):
            joignables_par_institution[r["institution__type"]] = r["total"]
        for r in (
            Suivi.objects.filter(beneficiaire__in=beneficiaires)
            .values("beneficiaire__institution__type").annotate(total=Count("beneficiaire", distinct=True))
        ):
            suivis_par_institution[r["beneficiaire__institution__type"]] = r["total"]
        for r in (
            KoboSoumission.objects.filter(statut="integre").values("institution__type").annotate(total=Count("id"))
        ):
            kobo_valides_par_institution[r["institution__type"]] = r["total"]

    # --- répartitions --------------------------------------------------------------
    regions = beneficiaires.values("region").annotate(total=Count("id_beneficiaire")).order_by("-total")
    par_institution = (
        beneficiaires.values("institution__libelle", "institution__type")
        .annotate(total=Count("id_beneficiaire")).order_by("-total")
    )
    ages = {
        r["tranche_age"]: r["total"]
        for r in beneficiaires.values("tranche_age").annotate(total=Count("id_beneficiaire"))
    }
    domaines = formations.values("domaine").annotate(total=Count("id")).order_by("-total")
    # Le stage a déjà sa propre carte/KPI : cette répartition ne porte que sur les
    # véritables situations professionnelles (emploi, auto-emploi, recherche).
    situations = list(
        insertions.exclude(situation_prof="stage")
        .values("situation_prof").annotate(total=Count("id")).order_by("-total")
    )

    # Répartition par institution de chaque région/domaine, pour des barres empilées
    # (vue "toutes institutions") — inutile si un filtre institution est déjà actif
    # (une seule institution possible : une requête de plus pour rien).
    regions_par_institution, domaines_par_institution, ages_par_institution = {}, {}, {}
    if not institution_id:
        for r in beneficiaires.values("region", "institution__type").annotate(total=Count("id_beneficiaire")):
            regions_par_institution.setdefault(r["region"], {})[r["institution__type"]] = r["total"]
        for r in formations.values("domaine", "beneficiaire__institution__type").annotate(total=Count("id")):
            domaines_par_institution.setdefault(r["domaine"], {})[r["beneficiaire__institution__type"]] = r["total"]
        for r in beneficiaires.values("tranche_age", "institution__type").annotate(total=Count("id_beneficiaire")):
            ages_par_institution.setdefault(r["tranche_age"], {})[r["institution__type"]] = r["total"]

    liste_ages = [{"libelle": t, "valeur": ages.get(t, 0)} for t in ORDRE_TRANCHES_AGE]
    max_age = max(a["valeur"] for a in liste_ages)
    for a in liste_ages:
        a["hauteur"] = round(a["valeur"] / max_age * 100) if max_age else 0
        a["segments"] = _segments_institution(ages_par_institution.get(a["libelle"], {}), a["valeur"])

    # Cycles d'enquête (filtre + satisfaction par cycle, cf. plus haut - indépendant
    # de l'évolution par vague ci-dessous, qui porte sur un tout autre decoupage temporel).
    cycles = list(CycleEnquete.objects.order_by("date_debut"))

    # --- évolution du taux d'insertion par vague de suivi (M+3/M+6/M+12) : une vague
    # sans aucune réponse n'a pas encore de résultat (distinct d'un résultat à 0 %).
    # Pas de courbe de satisfaction ici : Satisfaction est liée à un cycle d'enquête,
    # pas à une vague de suivi, les deux decoupages temporels sont indépendants. ---
    suivis_vague1_qs = Suivi.objects.filter(beneficiaire__in=beneficiaires)
    repondants_par_vague = dict(
        suivis_vague1_qs.values("vague").annotate(total=Count("beneficiaire", distinct=True))
        .values_list("vague", "total")
    )
    inseres_par_vague = dict(
        suivis_vague1_qs.filter(situation_actuelle__in=SITUATIONS_INSEREES_SUIVI)
        .values("vague").annotate(total=Count("beneficiaire", distinct=True))
        .values_list("vague", "total")
    )
    evolution_insertion = [
        _taux(inseres_par_vague.get(code, 0), total_beneficiaires) if repondants_par_vague.get(code) else None
        for code, _ in VAGUES
    ]

    # --- parcours : taux de passage d'une étape à l'autre (là où se situe la déperdition) ---
    # Répartition par institution de chaque étape, pour colorer les barres en segments
    # (vue "toutes institutions") plutôt qu'en un seul aplat orange.
    inscrits_par_institution = {r["institution__type"]: r["total"] for r in par_institution}
    formations_achevees = formations.filter(statut_formation="achevee")
    formes_par_institution = {
        r["beneficiaire__institution__type"]: r["total"]
        for r in formations_achevees.values("beneficiaire__institution__type")
        .annotate(total=Count("beneficiaire", distinct=True))
    }
    # Nombre de formations achevées (lignes, pas personnes) : sert de repli pour
    # total_certificats ci-dessous, cf. certifies_par_institution.
    formations_achevees_par_institution = {
        r["beneficiaire__institution__type"]: r["total"]
        for r in formations_achevees.values("beneficiaire__institution__type").annotate(total=Count("id"))
    }
    certifications_beneficiaires = Certification.objects.filter(beneficiaire__in=beneficiaires)
    certifies_reels_par_institution = {
        r["beneficiaire__institution__type"]: r["total"]
        for r in certifications_beneficiaires.values("beneficiaire__institution__type")
        .annotate(total=Count("beneficiaire", distinct=True))
    }
    certificats_reels_par_institution = {
        r["beneficiaire__institution__type"]: r["total"]
        for r in certifications_beneficiaires.values("beneficiaire__institution__type").annotate(total=Count("id"))
    }
    # Certifiés : vraie certification quand l'institution en délivre une distincte de la
    # formation (INAP) ; à défaut (DGFP, ANEFIP - rien de distinct d'une formation achevée
    # dans leurs listes), la formation achevée EST la certification, donc "Certifiés" =
    # "Formés" (cf. même règle dans _calculer_vue_ensemble, échange avec l'utilisateur du
    # 2026-12-04, confirmé pour DGFP le 2026-12-15).
    institutions_en_scope = set(formes_par_institution) | set(certifies_reels_par_institution) | set(inscrits_par_institution)
    certifies_par_institution = {
        code: certifies_reels_par_institution.get(code) or formes_par_institution.get(code, 0)
        for code in institutions_en_scope
    }
    certificats_par_institution = {
        code: certificats_reels_par_institution.get(code) or formations_achevees_par_institution.get(code, 0)
        for code in institutions_en_scope
    }
    total_certifies = sum(certifies_par_institution.values())
    total_certificats = sum(certificats_par_institution.values())
    inseres_par_institution = {
        r["beneficiaire__institution__type"]: r["total"]
        for r in insertions.filter(situation_prof__in=situations_insertion)
        .values("beneficiaire__institution__type")
        .annotate(total=Count("beneficiaire", distinct=True))
    }
    etapes = [
        ("Inscrits", total_beneficiaires, None, inscrits_par_institution),
        ("Formés", total_formes, _taux(total_formes, total_beneficiaires), formes_par_institution),
        ("Certifiés", total_certifies, _taux(total_certifies, total_formes), certifies_par_institution),
        ("Insérés", total_inseres, _taux(total_inseres, total_certifies), inseres_par_institution),
    ]
    tunnel = [
        {
            "libelle": libelle,
            "valeur": valeur,
            "conversion": conversion,
            "hauteur": _taux(valeur, total_beneficiaires),
            "segments": _segments_institution(repartition, valeur),
        }
        for libelle, valeur, conversion, repartition in etapes
    ]

    institutions_liste = _liste_repartition(
        par_institution, "institution__libelle", total_beneficiaires, code_field="institution__type"
    )

    return {
        "total_beneficiaires": total_beneficiaires,
        "total_formes": total_formes,
        "total_certifies": total_certifies,
        "total_certificats": total_certificats,
        "total_inseres": total_inseres,
        "total_stages_avec_formation": total_stages_avec_formation,
        "total_stagiaires": total_stagiaires,
        "total_suivis": total_suivis,
        "taux_formes": _taux(total_formes, total_beneficiaires),
        "taux_certifies": _taux(total_certifies, total_beneficiaires),
        "taux_inseres": _taux(total_inseres, total_beneficiaires),
        "taux_stagiaires": _taux(total_stagiaires, total_beneficiaires),
        "taux_suivi": _taux(total_suivis, total_beneficiaires),
        "taux_abandon": _taux(stats_formations["abandons"], stats_formations["total"]),
        "delai_moyen_insertion": round(delai, 1) if delai is not None else None,
        "tunnel": tunnel,
        "satisfaction_globale": satisfaction_globale,
        "satisfaction_pct": round(satisfaction_globale / 5 * 100, 1) if satisfaction_globale else 0,
        "nb_repondants": nb_repondants,
        "taux_reponse": _taux(nb_repondants, total_beneficiaires),
        "dimensions": [
            {
                "libelle": libelle,
                "valeur": round(notes[champ] or 0, 2),
                "pct": round((notes[champ] or 0) / 5 * 100),
            }
            for libelle, champ in zip(LIBELLES_DIMENSIONS, DIMENSIONS)
        ],
        "sexe": {
            "femmes": profil["femmes"],
            "hommes": profil["hommes"],
            "pct_femmes": _taux(profil["femmes"], total_beneficiaires),
            "pct_hommes": _taux(profil["hommes"], total_beneficiaires),
        },
        "ages": liste_ages,
        "regions": _liste_repartition(
            regions, "region", total_beneficiaires, dict(REGIONS), segments_par_cle=regions_par_institution
        ),
        "institutions_liste": institutions_liste,
        "domaines": _liste_repartition(
            domaines, "domaine", stats_formations["total"], limite=5, segments_par_cle=domaines_par_institution
        ),
        "situations": _liste_repartition(
            situations, "situation_prof", sum(s["total"] for s in situations), dict(SITUATIONS_PRO)
        ),
        "nb_doublons_potentiels": Beneficiaire.groupes_doublons(beneficiaires).count(),
        "nb_anomalies": _compter_anomalies(beneficiaires),
        # Le suivi se fait par téléphone : la complétude qui compte est la joignabilité,
        # l'e-mail n'est pas collecté dans les listes sources des institutions.
        "taux_completude": _taux(profil["avec_telephone"], total_beneficiaires),
        "segments_completude": _segments_institution(joignables_par_institution, profil["avec_telephone"]),
        "segments_suivi": _segments_institution(suivis_par_institution, total_suivis),
        "nb_soumissions_kobo": kobo["total"],
        "nb_soumissions_a_valider": kobo["a_valider"],
        "nb_soumissions_erreur": kobo["en_erreur"],
        "nb_soumissions_a_traiter": kobo["a_valider"] + kobo["en_erreur"],
        "taux_validation_kobo": _taux(kobo["integrees"], kobo["total"]),
        "segments_validation_kobo": _segments_institution(kobo_valides_par_institution, kobo["integrees"]),
        "nb_reponses_institution": notes_institution["nb"],
        "satisfaction_institution_globale": satisfaction_institution,
        "satisfaction_institution_pct": round(satisfaction_institution / 5 * 100, 1) if satisfaction_institution else 0,
        "charts": {
            "evolution": {
                "labels": [libelle for _, libelle in VAGUES],
                "insertion": evolution_insertion,
            },
            "institution": {
                "labels": [i["libelle"] for i in institutions_liste],
                "values": [i["valeur"] for i in institutions_liste],
                "codes": [i["code"] for i in institutions_liste],
            },
        },
        "institutions": list(Institution.objects.values("id", "libelle")),
        "cycles": [{"id": c.pk, "libelle": c.libelle} for c in cycles],
        # Liste complète (pas seulement le top 5 affiché dans la carte "Domaines") pour le
        # menu déroulant : avec plusieurs institutions, il y a trop de filières distinctes
        # pour toutes tenir dans la carte elle-même (cf. demande utilisateur).
        "domaines_disponibles": list(
            Formation.objects.exclude(domaine="").order_by("domaine").values_list("domaine", flat=True).distinct()
        ),
        "regions_disponibles": REGIONS,
        "sexes_disponibles": SEXES,
    }


# Objectifs officiels du projet (affiche fournie par l'utilisateur le 2026-12-04) :
# chiffres fixes, independants du nombre de beneficiaires reellement enregistres.
OBJECTIFS_INSTITUTION = {
    "dgfp":   {"total": 2300, "femmes": 500, "refugies": 300, "handicap": 30},
    "inap":   {"total": 1000, "femmes": 500, "refugies": 50,  "handicap": 30},
    "anefip": {"total": 1000, "femmes": 500, "refugies": 80,  "handicap": 20},
}


def _calculer_vue_ensemble():
    """Page d'accueil interne : avancement par rapport aux objectifs officiels du
    projet, global puis par institution. Contrairement au tableau de bord detaille,
    cette page n'a pas de filtre : une poignee de requetes groupees suffit."""
    profil_par_institution = {
        r["institution__type"]: r
        for r in Beneficiaire.objects.values("institution__type").annotate(
            total=Count("id_beneficiaire"),
            femmes=Count("id_beneficiaire", filter=Q(sexe="F")),
            hommes=Count("id_beneficiaire", filter=Q(sexe="M")),
            non_renseigne=Count("id_beneficiaire", filter=Q(sexe="")),
            refugies=Count("id_beneficiaire", filter=Q(est_refugie=True)),
            handicap=Count("id_beneficiaire", filter=Q(situation_handicap=True)),
        )
    }
    # "Certifies" : vraies certifications quand l'institution en delivre (INAP) ;
    # a defaut (DGFP, ANEFIP - rien de distinct d'une formation achevee dans leurs
    # listes), on retombe sur le nombre de formations achevees - cf. echange avec
    # l'utilisateur du 2026-12-04.
    certifies_reels_par_institution = {
        r["beneficiaire__institution__type"]: r["n"]
        for r in Certification.objects.values("beneficiaire__institution__type")
        .annotate(n=Count("beneficiaire", distinct=True))
    }
    formes_par_institution = {
        r["beneficiaire__institution__type"]: r["formes"]
        for r in Formation.objects.filter(statut_formation="achevee")
        .values("beneficiaire__institution__type")
        .annotate(formes=Count("beneficiaire", distinct=True))
    }
    # Un meme beneficiaire peut suivre plusieurs formations : "en cours" ne doit
    # compter que ceux qui n'ont PAS deja ete comptes comme "certifies" plus haut
    # (via une AUTRE formation, deja achevee/certifiee) - sinon la meme personne
    # apparait a la fois dans "Certifies" et dans "encore en cours de formation".
    ids_encours_par_institution = {}
    for r in Formation.objects.filter(statut_formation="en_cours").values("beneficiaire_id", "beneficiaire__institution__type"):
        ids_encours_par_institution.setdefault(r["beneficiaire__institution__type"], set()).add(r["beneficiaire_id"])
    ids_certifies_reels = set(Certification.objects.values_list("beneficiaire_id", flat=True))
    ids_formes_achevee = set(Formation.objects.filter(statut_formation="achevee").values_list("beneficiaire_id", flat=True))
    stages_par_institution = {
        r["beneficiaire__institution__type"]: r["n"]
        for r in Insertion.objects.filter(situation_prof="stage")
        .values("beneficiaire__institution__type")
        .annotate(n=Count("id"))
    }
    # Detail des stages ANEFIP (seule institution concernee) pour la phrase
    # "X stages termines et Y en cours" : parmi les est_stagiaire=True (le stage
    # vaut formation, cf. logique "Stage en formation" / "Stage en emploi").
    stagiaires_formation = Formation.objects.filter(
        beneficiaire__est_stagiaire=True, domaine="STAGE EN ENTREPRISE",
    )
    stages_detail_par_institution = {
        r["beneficiaire__institution__type"]: r
        for r in stagiaires_formation.values("beneficiaire__institution__type").annotate(
            termines=Count("id", filter=Q(statut_formation="achevee")),
            en_cours=Count("id", filter=Q(statut_formation="en_cours")),
        )
    }
    stagiaires_total_par_institution = {
        r["institution__type"]: r["n"]
        for r in Beneficiaire.objects.filter(est_stagiaire=True)
        .values("institution__type").annotate(n=Count("id_beneficiaire"))
    }

    profil_vide = {"total": 0, "femmes": 0, "hommes": 0, "non_renseigne": 0, "refugies": 0, "handicap": 0}
    institutions = []
    for code, libelle in (("dgfp", "DGFP"), ("inap", "INAP"), ("anefip", "ANEFIP")):
        profil = profil_par_institution.get(code, profil_vide)
        total = profil["total"]
        obj = OBJECTIFS_INSTITUTION[code]
        objectif = obj["total"]

        formes = formes_par_institution.get(code, 0)
        certifies = certifies_reels_par_institution.get(code) or formes
        stages = stages_par_institution.get(code, 0)
        atteint = certifies + stages
        femmes_v, refugies_v, handicap_v = profil["femmes"], profil["refugies"], profil["handicap"]

        deja_compte = ids_certifies_reels if certifies_reels_par_institution.get(code) else ids_formes_achevee
        en_cours = len(ids_encours_par_institution.get(code, set()) - deja_compte)

        institutions.append({
            "code": code,
            "libelle": libelle,
            "total": total,
            "objectif": objectif,
            "certifies": certifies,
            "stages": stages,
            "reste": max(objectif - atteint, 0),
            "en_cours": en_cours,
            "stagiaires_total": stagiaires_total_par_institution.get(code, 0),
            "stagiaires_termines": stages_detail_par_institution.get(code, {}).get("termines", 0),
            "stagiaires_en_cours": stages_detail_par_institution.get(code, {}).get("en_cours", 0),
            "taux": _taux(atteint, objectif),
            "femmes_cible": obj["femmes"],
            "refugies_cible": obj["refugies"],
            "handicap_cible": obj["handicap"],
            # % par rapport a la cible du public prioritaire (peut depasser 100 %).
            "femmes": {"valeur": femmes_v, "pct": _taux(femmes_v, obj["femmes"])},
            # % de repartition dans la population de l'institution, pour la legende du donut
            # (distinct du % ci-dessus, qui est rapporte a la cible).
            "hommes": {"valeur": profil["hommes"], "pct": _taux(profil["hommes"], total)},
            "femmes_part": _taux(femmes_v, total),
            # Bornes cumulées du donut (en % du cercle) : calculées ici plutôt qu'en CSS
            # (calc() sur des custom properties dans un conic-gradient se révèle peu fiable
            # selon les moteurs de rendu - mieux vaut des pourcentages littéraux). Le
            # template les affiche avec |stringformat:".1f" (jamais |floatformat) pour
            # garder un point décimal valide en CSS, la virgule française cassant la
            # syntaxe du conic-gradient.
            "donut_fin_femmes": _taux(femmes_v, total),
            "donut_fin_hommes": _taux(femmes_v, total) + _taux(profil["hommes"], total),
            "non_renseigne": {"valeur": profil["non_renseigne"], "pct": _taux(profil["non_renseigne"], total)},
            "refugies": {"valeur": refugies_v, "pct": _taux(refugies_v, obj["refugies"])},
            "handicap": {"valeur": handicap_v, "pct": _taux(handicap_v, obj["handicap"])},
        })

    objectif_global = sum(i["objectif"] for i in institutions)
    certifies_global = sum(i["certifies"] for i in institutions)
    stages_global = sum(i["stages"] for i in institutions)
    # Les stages se comptent en 2 types bien distincts (cf. demande utilisateur) : ceux qui
    # suivent une vraie formation du projet (Insertion.situation_prof="stage", déjà dans
    # "stages"/stages_global) et ceux qui en tiennent lieu - placement direct, sans formation
    # du projet au préalable (Beneficiaire.est_stagiaire=True, cf. stagiaires_total ci-dessus).
    stages_sans_formation_global = sum(i["stagiaires_total"] for i in institutions)
    beneficiaires_global = sum(profil_par_institution.get(c["code"], profil_vide)["total"] for c in institutions)

    def _recap(cle_obj, cle_valeur):
        total = sum(i[cle_valeur]["valeur"] if isinstance(i[cle_valeur], dict) else i[cle_valeur] for i in institutions)
        cible = sum(OBJECTIFS_INSTITUTION[i["code"]][cle_obj] for i in institutions)
        return {
            "total": total, "cible": cible, "taux": _taux(total, cible),
            "detail": [
                {"libelle": i["libelle"], "valeur": i[cle_valeur]["valeur"] if isinstance(i[cle_valeur], dict) else i[cle_valeur]}
                for i in institutions
            ],
        }

    return {
        "objectif_global": objectif_global,
        "beneficiaires_global": beneficiaires_global,
        "certifies_global": certifies_global,
        "stages_global": stages_global,
        "stages_sans_formation_global": stages_sans_formation_global,
        "taux_global": _taux(certifies_global + stages_global, objectif_global),
        "institutions": institutions,
        "recap_femmes": _recap("femmes", "femmes"),
        "recap_refugies": _recap("refugies", "refugies"),
        "recap_handicap": _recap("handicap", "handicap"),
    }


@login_required
def vue_ensemble(request):
    contexte = cache.get("dashboard:vue_ensemble")
    if contexte is None:
        contexte = _calculer_vue_ensemble()
        cache.set("dashboard:vue_ensemble", contexte, DUREE_CACHE_SECONDES)
    return render(request, "dashboard/vue_ensemble.html", contexte)


def _contexte_dashboard(request):
    # Ces valeurs viennent de l'URL : on n'accepte que des identifiants numériques,
    # sauf le domaine (texte libre saisi dans les listes nominatives importées).
    cycle_id = request.GET.get("cycle", "")
    institution_id = request.GET.get("institution", "")
    cycle_id = cycle_id if cycle_id.isdigit() else ""
    institution_id = institution_id if institution_id.isdigit() else ""
    domaine = request.GET.get("domaine", "").strip()[:150]
    region = request.GET.get("region", "") if request.GET.get("region", "") in dict(REGIONS) else ""
    sexe = request.GET.get("sexe", "") if request.GET.get("sexe", "") in dict(SEXES) else ""
    certification = request.GET.get("certification", "")
    certification = certification if certification in ("certifie", "non_certifie") else ""
    refugie = request.GET.get("refugie", "")
    refugie = refugie if refugie in ("oui", "non") else ""
    handicap = request.GET.get("handicap", "")
    handicap = handicap if handicap in ("oui", "non") else ""
    stagiaire = request.GET.get("stagiaire", "")
    stagiaire = stagiaire if stagiaire in ("oui", "non") else ""

    # md5 : le nom d'un domaine peut contenir des espaces ou accents, invalides dans une
    # clé de cache memcached (LocMemCache s'en moque, mais autant rester portable).
    cle_domaine = hashlib.md5(domaine.encode()).hexdigest()[:12] if domaine else ""
    cle_cache = (
        f"dashboard:{cycle_id}:{institution_id}:{cle_domaine}:{region}:{sexe}:"
        f"{certification}:{refugie}:{handicap}:{stagiaire}"
    )
    contexte = cache.get(cle_cache)
    if contexte is None:
        contexte = _calculer_contexte(
            cycle_id, institution_id, domaine, region, sexe, certification, refugie, handicap, stagiaire,
        )
        cache.set(cle_cache, contexte, DUREE_CACHE_SECONDES)
    # Code d'institution (dgfp/inap/anefip) de l'institution filtrée, pour recolorer tout
    # le tableau de bord à sa couleur dédiée quand une seule institution est affichée
    # (cf. les couleurs fixes par institution des badges/légendes).
    theme_institution = (
        Institution.objects.filter(pk=institution_id).values_list("type", flat=True).first() if institution_id else ""
    )
    return {
        **contexte, "filtre_cycle": cycle_id, "filtre_institution": institution_id, "filtre_domaine": domaine,
        "filtre_region": region, "filtre_sexe": sexe, "filtre_certification": certification,
        "filtre_refugie": refugie, "filtre_handicap": handicap, "filtre_stagiaire": stagiaire,
        "theme_institution": theme_institution or "",
    }


@login_required
def index(request):
    return render(request, "dashboard/index.html", _contexte_dashboard(request))


def public(request):
    """Vitrine publique : uniquement des statistiques agrégées (aucune donnée
    nominative), accessible sans connexion. Les métriques d'exploitation interne
    (soumissions Kobo, doublons) restent réservées à la vue interne."""
    context = _contexte_dashboard(request)
    context["est_public"] = True
    return render(request, "dashboard/public.html", context)
