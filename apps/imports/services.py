"""Pipeline de synchronisation KoboToolbox -> base centrale.

Étape 1 (sync_form) : récupère les soumissions brutes depuis l'API Kobo et les
dépose telles quelles dans KoboSoumission (zone de staging), sans aucune
transformation - pour ne jamais perdre de donnée brute. Elles y restent
"à valider" : rien n'entre dans la base ni le tableau de bord tant qu'un
validateur ne les a pas relues (et éventuellement corrigées).

Étape 2 (traiter_soumission) : appelée quand un validateur clique « Valider »
(ou, en mode automatique, par process_pending) : intègre la version effective
de la soumission (corrigée si elle l'a été) dans les tables métier.

Le formulaire "suivi" fusionne suivi longitudinal ET satisfaction bénéficiaire
en une seule soumission (question "faire_satisfaction" à l'intérieur du groupe
"bascule") : une même soumission Kobo peut donc créer/mettre à jour à la fois
un `Suivi` et une `Satisfaction`. Les noms de champs ci-dessous, chemins de
groupe inclus ("selection/canal", "module_suivi/situation", ...), correspondent
exactement à ceux du XLSForm généré par `generate_kobo_xlsforms`.
"""

import logging
import uuid
from datetime import date as date_cls
from xml.sax.saxutils import escape

import requests
from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_date

from apps.beneficiaires.models import Beneficiaire
from apps.insertions.models import Insertion
from apps.referentiels.models import Institution
from apps.satisfactions.models import Satisfaction, SatisfactionInstitution, SatisfactionVague1
from apps.suivis.models import ISSUES_CONTACT, SECTEURS, VAGUES, Suivi

from .kobo_beneficiaires import ligne_beneficiaire
from .models import TYPES_FORMULAIRE, KoboSoumission, SuppressionSoumission
from .schemas import TYPE_INSTITUTION_PAR_CODE

logger = logging.getLogger(__name__)

CODES_VAGUES = [code for code, _ in VAGUES]


def _vers_bool_oui_non(valeur):
    return str(valeur or "").strip().lower() == "oui"


def _tri_etat_oui_non(valeur):
    """None si la question n'a pas été posée/répondue (ne pas écraser la base
    avec une absence de réponse) ; sinon le booléen correspondant."""
    valeur = str(valeur or "").strip().lower()
    if valeur == "oui":
        return True
    if valeur == "non":
        return False
    return None


def _resoudre_institution(code):
    """Retrouve l'institution d'après le code du formulaire Kobo (INAP, DGFP, ANEFIP)
    - ou son identifiant numérique, pour les formulaires qui exportent la liste des
    institutions depuis la base. Retourne None si introuvable."""
    code = str(code or "").strip()
    if not code:
        return None
    if code.isdigit():
        return Institution.objects.filter(pk=int(code)).first()
    type_institution = TYPE_INSTITUTION_PAR_CODE.get(code.upper(), code.lower())
    return Institution.objects.filter(type=type_institution).first()


def institution_de_soumission(type_formulaire, donnees):
    """Institution concernée par une soumission (sert au filtrage par institution
    des validateurs rattachés à une seule structure)."""
    if type_formulaire in ("suivi", "vague1"):
        beneficiaire = _get_beneficiaire(donnees.get("selection/id_beneficiaire"))
        return beneficiaire.institution if beneficiaire else None
    return _resoudre_institution(donnees.get("identification/institution"))


KOBO_FIELDS_SUIVI = {
    "id_beneficiaire": "selection/id_beneficiaire",
    "canal": "selection/canal",
    "date_suivi": "selection/date_contact",
    "enqueteur": "enqueteur",
    "issue_contact": "issue_contact",
    "vague": "module_suivi/vague",
    "situation_actuelle": "module_suivi/situation",
    "type_contrat": "module_suivi/type_contrat",
    "type_activite": "module_suivi/type_activite",
    "secteur_activite": "module_suivi/secteur",
    "date_debut_activite": "module_suivi/date_debut_activite",
    "tranche_revenu": "module_suivi/revenu_tranche",
    "lien_formation": "module_suivi/lien_formation",
    "duree_recherche_mois": "module_suivi/duree_recherche_mois",
    "demarches": "module_suivi/demarches",
    "obstacle_principal": "module_suivi/obstacle",
    "structure_accueil": "module_suivi/structure_accueil",
    "nom_encadrant": "module_suivi/nom_encadrant",
    "date_fin_stage": "module_suivi/date_fin_stage",
    "refugie": "module_suivi/refugie",
    "pays_origine": "module_suivi/pays_origine",
    "handicap": "module_suivi/handicap",
    "type_handicap": "module_suivi/type_handicap",
}

# Sous-partie "satisfaction", incluse dans la même soumission que le suivi
# (groupe "bascule", uniquement rempli si faire_satisfaction == "oui").
KOBO_FIELDS_SATISFACTION = {
    "faire_satisfaction": "bascule/faire_satisfaction",
    "note_formation": "bascule/note_formation",
    "note_formateurs": "bascule/note_formateurs",
    "note_contenus": "bascule/note_contenus",
    "note_equipements": "bascule/note_equipements",
    "note_accueil": "bascule/note_conditions",
    "amelioration_employabilite": "bascule/employabilite",
    "recommande": "bascule/recommande",
    "raison_non_recommande": "bascule/raison_non",
    "points_positifs": "bascule/point_fort",
    "points_a_ameliorer": "bascule/point_amelioration",
}

KOBO_FIELDS_SATISFACTION_INSTITUTION = {
    "id_institution": "identification/institution",
    "fonction_repondant": "identification/fonction",
    "id_vague": "identification/vague",
    "date_reponse": "identification/date_reponse",
    "note_qualite_donnees": "notes/note_qualite_donnees",
    "note_outils_collecte": "notes/note_outils_collecte",
    "note_tableaux_bord": "notes/note_tableaux_bord",
    "note_appui_technique": "notes/note_appui_technique",
    "note_coordination": "notes/note_coordination",
    "utilite_dispositif": "utilite_dispositif",
    "difficultes": "difficultes",
    "recommandations": "recommandations",
}

# Questionnaire vague 1 (décembre 2026). "stage_paye" sert uniquement à guider
# l'enquêteur pendant l'appel - il n'est pas repris dans Suivi, qui n'a pas de
# colonne correspondante (cf. donnees_brutes pour le retrouver si besoin).
# "camp" remplace "pays_origine" (question du formulaire "suivi") : un réfugié
# à Djibouti est rattaché à un camp, pas à un pays - cf.
# Beneficiaire.camp_refugie et _mettre_a_jour_profil_beneficiaire.
KOBO_FIELDS_VAGUE1 = {
    "id_beneficiaire": "selection/id_beneficiaire",
    "canal": "selection/canal",
    "date_suivi": "selection/date_contact",
    "vague": "selection/vague",
    "enqueteur": "enqueteur",
    "issue_contact": "issue_contact",
    "consentement": "module_suivi/consentement",
    "situation_actuelle": "module_suivi/situation",
    "secteur_activite": "module_suivi/secteur",
    "entreprise": "module_suivi/entreprise",
    "lien_formation": "module_suivi/lien_formation",
    "delai_emploi": "module_suivi/delai_emploi",
    "proposition_embauche": "module_suivi/proposition_embauche",
    "deja_emploi": "module_suivi/deja_emploi",
    "utilite_formation": "module_suivi/utilite_formation",
    "recommande": "module_suivi/recommande",
    "accord_rappel": "module_suivi/accord_rappel",
    "refugie": "module_suivi/refugie",
    "camp": "module_suivi/camp",
    "handicap": "module_suivi/handicap",
    "type_handicap": "module_suivi/type_handicap",
}

# Module satisfaction du questionnaire vague 1 (demande de modification du
# questionnaire, décembre 2026) : 3 questions seulement, posées à tous les
# bénéficiaires joints ayant consenti à répondre, quelle que soit leur situation
# actuelle - contrairement au formulaire "suivi", pas de question d'opt-in
# séparée (bascule/faire_satisfaction) : cf. _integrer_vague1.
KOBO_FIELDS_SATISFACTION_VAGUE1 = {
    "satisf_globale": "bascule/satisf_globale",
    "satisf_contenu_qualite": "bascule/satisf_contenu_qualite",
    "satisf_formateurs": "bascule/satisf_formateurs",
}

VAGUE_KOBO_VERS_MODELE = {"M+3": "m3", "M+6": "m6", "M+12": "m12"}

ASSET_UID_PAR_TYPE = {
    "suivi": lambda: settings.KOBO_ASSET_UID_SUIVI,
    "satisfaction_institution": lambda: settings.KOBO_ASSET_UID_SATISFACTION_INSTITUTION,
    "vague1": lambda: settings.KOBO_ASSET_UID_VAGUE1,
}


def _kobo_headers():
    return {"Authorization": f"Token {settings.KOBO_API_TOKEN}"}


def fetch_kobo_submissions(asset_uid):
    """Génère chaque soumission brute (dict) d'un formulaire Kobo, en paginant."""
    url = f"{settings.KOBO_API_BASE_URL}/api/v2/assets/{asset_uid}/data.json"
    params = {"limit": 1000}
    while url:
        response = requests.get(url, headers=_kobo_headers(), params=params, timeout=30)
        response.raise_for_status()
        payload = response.json()
        yield from payload.get("results", [])
        url = payload.get("next")
        params = None  # l'URL "next" contient déjà les paramètres de pagination


def _calculer_vague(date_fin_formation_iso):
    """Reproduit exactement le calcul fait par le formulaire Kobo (champs
    "calculate" mois_ecoules/vague de kobo_forms/enquete_terrain_vague1.xlsx) :
    pas une question posée à l'enquêteur, un calcul à partir de la fin de la
    dernière formation du bénéficiaire."""
    date_fin = parse_date(date_fin_formation_iso or "")
    if date_fin is None:
        return "", ""
    mois_ecoules = int((date_cls.today() - date_fin).days / 30.4)
    if mois_ecoules >= 12:
        vague = "M+12"
    elif mois_ecoules >= 6:
        vague = "M+6"
    else:
        vague = "M+3"
    return str(mois_ecoules), vague


def _xml_element(nom, valeur):
    return f"<{nom}>{escape(str(valeur or ''))}</{nom}>"


def _construire_xml_vague1(asset_uid, version_id, identifiant_enqueteur, beneficiaire, reponses):
    """Construit la soumission au format XML attendu par Kobo (même structure que
    produirait le formulaire Enketo), avec "enqueteur" fixé depuis la session
    authentifiée du portail - jamais depuis une donnée fournie par le navigateur,
    contrairement à l'ancien lien Kobo public (?d[enqueteur]=...), modifiable par
    quiconque dans la barre d'adresse."""
    rappel = ligne_beneficiaire(beneficiaire)
    mois_ecoules, vague = _calculer_vague(rappel["date_fin_formation"])
    maintenant = timezone.now().isoformat()

    selection = "".join([
        _xml_element("id_beneficiaire", beneficiaire.pk),
        _xml_element("nom_prenom", rappel["nom_prenom"]),
        _xml_element("institution", rappel["institution"]),
        _xml_element("region", rappel["region"]),
        _xml_element("domaine_formation", rappel["domaine_formation"]),
        _xml_element("date_fin_formation", rappel["date_fin_formation"]),
        _xml_element("telephone", rappel["telephone"]),
        _xml_element("est_refugie", rappel["est_refugie"]),
        _xml_element("est_handicape", rappel["est_handicape"]),
        _xml_element("mois_ecoules", mois_ecoules),
        _xml_element("vague", vague),
        _xml_element("canal", reponses.get("canal")),
        _xml_element("date_contact", reponses.get("date_contact")),
    ])
    module_suivi = "".join([
        _xml_element("consentement", reponses.get("consentement")),
        _xml_element("situation", reponses.get("situation")),
        _xml_element("secteur", reponses.get("secteur")),
        _xml_element("entreprise", reponses.get("entreprise")),
        _xml_element("lien_formation", reponses.get("lien_formation")),
        _xml_element("delai_emploi", reponses.get("delai_emploi")),
        _xml_element("stage_paye", reponses.get("stage_paye")),
        _xml_element("proposition_embauche", reponses.get("proposition_embauche")),
        _xml_element("deja_emploi", reponses.get("deja_emploi")),
        _xml_element("utilite_formation", reponses.get("utilite_formation")),
        _xml_element("recommande", reponses.get("recommande")),
        _xml_element("accord_rappel", reponses.get("accord_rappel")),
        _xml_element("refugie", reponses.get("refugie")),
        _xml_element("camp", reponses.get("camp")),
        _xml_element("handicap", reponses.get("handicap")),
        _xml_element("type_handicap", reponses.get("type_handicap")),
    ])
    bascule = "".join([
        _xml_element("satisf_globale", reponses.get("satisf_globale")),
        _xml_element("satisf_contenu_qualite", reponses.get("satisf_contenu_qualite")),
        _xml_element("satisf_formateurs", reponses.get("satisf_formateurs")),
    ])
    return (
        "<?xml version='1.0' encoding='UTF-8' ?>"
        f'<data id="{escape(asset_uid)}" version="{escape(version_id)}">'
        + _xml_element("horodatage_debut", maintenant)
        + _xml_element("horodatage_fin", maintenant)
        + _xml_element("date_du_jour", date_cls.today().isoformat())
        + _xml_element("appareil", "portail-django")
        + _xml_element("enqueteur", identifiant_enqueteur)
        + f"<selection>{selection}</selection>"
        + _xml_element("issue_contact", reponses.get("issue_contact"))
        + f"<module_suivi>{module_suivi}</module_suivi>"
        + f"<bascule>{bascule}</bascule>"
        + _xml_element("observations", reponses.get("observations"))
        + f"<meta><instanceID>uuid:{uuid.uuid4()}</instanceID></meta>"
        + "</data>"
    )


def soumettre_vague1(identifiant_enqueteur, beneficiaire, reponses):
    """Construit et envoie à Kobo (API OpenRosa, exactement comme le ferait le
    formulaire Enketo) une soumission "vague1" pour `beneficiaire`, avec
    `identifiant_enqueteur` pris de la session Django authentifiée du portail
    enquêteurs. Lève une exception explicite si Kobo refuse ou est injoignable
    (apps.portail_enqueteurs.views l'affiche à l'enquêteur sans rien enregistrer)."""
    if not settings.KOBO_API_TOKEN or not settings.KOBO_ASSET_UID_VAGUE1:
        raise RuntimeError("KOBO_API_TOKEN et KOBO_ASSET_UID_VAGUE1 doivent être renseignés.")

    base = settings.KOBO_API_BASE_URL.rstrip("/")
    asset_url = f"{base}/api/v2/assets/{settings.KOBO_ASSET_UID_VAGUE1}/"
    headers = _kobo_headers()
    reponse = requests.get(asset_url, headers=headers, params={"format": "json"}, timeout=30)
    reponse.raise_for_status()
    version_id = reponse.json()["deployed_version_id"]

    xml = _construire_xml_vague1(
        settings.KOBO_ASSET_UID_VAGUE1, version_id, identifiant_enqueteur, beneficiaire, reponses,
    )

    base_kc = base.replace("kf.", "kc.", 1)
    url_soumission = f"{base_kc}/{settings.KOBO_OWNER_USERNAME}/submission"
    reponse = requests.post(
        url_soumission, headers=headers,
        files={"xml_submission_file": ("soumission.xml", xml.encode("utf-8"), "text/xml")},
        timeout=60,
    )
    if reponse.status_code not in (201, 202):
        raise RuntimeError(f"Kobo a refusé la soumission ({reponse.status_code}) : {reponse.text[:500]}")


def sync_form(type_formulaire):
    """Étape 1 : rapatrie les nouvelles soumissions d'un formulaire dans la zone de staging."""
    asset_uid = ASSET_UID_PAR_TYPE[type_formulaire]()
    if not asset_uid:
        logger.warning("Aucun asset UID Kobo configuré pour '%s' - synchronisation ignorée.", type_formulaire)
        return {"recues": 0, "nouvelles": 0}

    recues = 0
    nouvelles = 0
    for soumission in fetch_kobo_submissions(asset_uid):
        recues += 1
        submission_id = str(soumission.get("_id"))
        _, created = KoboSoumission.objects.get_or_create(
            type_formulaire=type_formulaire,
            kobo_submission_id=submission_id,
            defaults={
                "donnees_brutes": soumission,
                "institution": institution_de_soumission(type_formulaire, soumission),
            },
        )
        if created:
            nouvelles += 1
    return {"recues": recues, "nouvelles": nouvelles}


def supprimer_soumission_kobo(type_formulaire, kobo_submission_id):
    """Supprime une soumission côté Kobo, pas seulement dans KoboSoumission : sans
    ça, la prochaine synchronisation la retélécharge (toujours présente sur Kobo)
    et la recrée en local comme si elle était nouvelle - elle "réapparaît" dans la
    file de validation après suppression. Idempotent (404 = déjà absente)."""
    asset_uid = ASSET_UID_PAR_TYPE[type_formulaire]()
    if not asset_uid:
        return
    url = f"{settings.KOBO_API_BASE_URL}/api/v2/assets/{asset_uid}/data/{kobo_submission_id}/"
    reponse = requests.delete(url, headers=_kobo_headers(), timeout=30)
    if reponse.status_code not in (204, 404):
        raise RuntimeError(f"Kobo a refusé la suppression ({reponse.status_code}) : {reponse.text[:500]}")


def _message_erreur_kobo(exc):
    reponse = getattr(exc, "response", None)
    if reponse is not None and reponse.status_code in (401, 403):
        return "accès refusé par Kobo (jeton d'API invalide ou sans droit sur ce formulaire)"
    if reponse is not None and reponse.status_code == 404:
        return "formulaire introuvable ou non déployé sur Kobo"
    return f"Kobo injoignable ou en erreur ({exc.__class__.__name__})"


def synchroniser_tout():
    """Rapatrie les nouvelles soumissions de chaque formulaire Kobo dans la zone de
    validation. Un formulaire indisponible (non déployé, jeton refusé, réseau) est
    signalé sans empêcher la synchronisation des autres.
    Retourne [{"libelle", "recues", "nouvelles", "erreur"}]."""
    resultats = []
    for type_formulaire, libelle in TYPES_FORMULAIRE:
        try:
            resultat = sync_form(type_formulaire)
            resultats.append({"libelle": libelle, "erreur": None, **resultat})
        except requests.RequestException as exc:
            logger.warning("Synchronisation Kobo '%s' impossible : %s", type_formulaire, exc)
            resultats.append({"libelle": libelle, "recues": 0, "nouvelles": 0, "erreur": _message_erreur_kobo(exc)})
    return resultats


def _get_beneficiaire(id_beneficiaire):
    try:
        return Beneficiaire.objects.get(pk=id_beneficiaire)
    except Beneficiaire.DoesNotExist:
        return None


def _mettre_a_jour_profil_beneficiaire(beneficiaire, donnees, champs):
    """Le module suivi repropose les questions réfugié/handicap (utile si
    l'information n'était pas connue à l'inscription) : met à jour la fiche
    du bénéficiaire si la question a été répondue, sans écraser une valeur
    déjà en base quand le champ est laissé vide (question optionnelle).

    "pays_origine" (formulaire "suivi") et "camp" (formulaire "vague1") sont
    deux questions différentes d'un même profil réfugié : `champs` ne contient
    jamais les deux à la fois, selon le formulaire d'où vient la soumission."""
    champs_modifies = []
    refugie = _tri_etat_oui_non(donnees.get(champs["refugie"]))
    if refugie is not None:
        beneficiaire.est_refugie = refugie
        champs_modifies.append("est_refugie")
        if "pays_origine" in champs:
            beneficiaire.pays_origine = (donnees.get(champs["pays_origine"], "") or "") if refugie else ""
            champs_modifies.append("pays_origine")
        if "camp" in champs:
            beneficiaire.camp_refugie = (donnees.get(champs["camp"], "") or "") if refugie else ""
            champs_modifies.append("camp_refugie")
    handicap = _tri_etat_oui_non(donnees.get(champs["handicap"]))
    if handicap is not None:
        beneficiaire.situation_handicap = handicap
        beneficiaire.type_handicap = donnees.get(champs["type_handicap"], "") or "" if handicap else ""
        champs_modifies += ["situation_handicap", "type_handicap"]
    if champs_modifies:
        beneficiaire.save(update_fields=champs_modifies)


def _integrer_suivi(soumission):
    donnees = soumission.donnees_effectives
    champs = KOBO_FIELDS_SUIVI
    beneficiaire = _get_beneficiaire(donnees.get(champs["id_beneficiaire"]))
    if beneficiaire is None:
        raise ValueError(f"Bénéficiaire introuvable : {donnees.get(champs['id_beneficiaire'])}")
    _mettre_a_jour_profil_beneficiaire(beneficiaire, donnees, champs)

    vague = donnees.get(champs["vague"])
    if not vague:
        # Le formulaire ne pose pas la vague quand le contact échoue : on refuse
        # l'intégration plutôt que d'écraser au hasard la ligne d'une autre vague,
        # le validateur précise la vague dans l'écran de correction.
        raise ValueError(
            "Vague de suivi manquante (M+3, M+6 ou M+12) : corrigez la soumission avant de la valider."
        )

    duree_recherche = donnees.get(champs["duree_recherche_mois"])
    Suivi.objects.update_or_create(
        beneficiaire=beneficiaire,
        vague=vague,
        defaults={
            "date_suivi": parse_date(donnees.get(champs["date_suivi"]) or "") or timezone.now().date(),
            "canal": donnees.get(champs["canal"], "") or "",
            "enqueteur": donnees.get(champs["enqueteur"], "") or "",
            "issue_contact": donnees.get(champs["issue_contact"], ""),
            "situation_actuelle": donnees.get(champs["situation_actuelle"], "") or "",
            "type_contrat": donnees.get(champs["type_contrat"], "") or "",
            "type_activite": donnees.get(champs["type_activite"], "") or "",
            "secteur_activite": donnees.get(champs["secteur_activite"], "") or "",
            "date_debut_activite": parse_date(donnees.get(champs["date_debut_activite"]) or "") or None,
            "tranche_revenu": donnees.get(champs["tranche_revenu"], "") or "",
            "lien_formation": donnees.get(champs["lien_formation"], "") or "",
            "duree_recherche_mois": int(duree_recherche) if duree_recherche not in (None, "") else None,
            "demarches": donnees.get(champs["demarches"], "") or "",
            "obstacle_principal": donnees.get(champs["obstacle_principal"], "") or "",
            "soumission_kobo": soumission,
        },
    )

    # Le module satisfaction est optionnel et fait partie de la même soumission
    # (bascule/faire_satisfaction) : pas de deuxième formulaire Kobo à synchroniser.
    # Pas de question "cycle"/"vague" séparée pour la satisfaction : elle reprend
    # la vague déjà répondue dans le module suivi de la même soumission.
    if _vers_bool_oui_non(donnees.get(KOBO_FIELDS_SATISFACTION["faire_satisfaction"])):
        _integrer_satisfaction(beneficiaire, vague, donnees, soumission)

    # La situation professionnelle ("module_suivi/situation") renseigne aussi
    # l'insertion du bénéficiaire - pas de question séparée dans le formulaire,
    # cf. _integrer_insertion.
    situation = donnees.get(champs["situation_actuelle"])
    if situation in SITUATION_VERS_INSERTION:
        _integrer_insertion(beneficiaire, donnees, soumission)


def _integrer_satisfaction(beneficiaire, vague, donnees, soumission):
    champs = KOBO_FIELDS_SATISFACTION
    Satisfaction.objects.update_or_create(
        beneficiaire=beneficiaire,
        vague=vague,
        defaults={
            "note_formation": donnees.get(champs["note_formation"]),
            "note_formateurs": donnees.get(champs["note_formateurs"]),
            "note_contenus": donnees.get(champs["note_contenus"]),
            "note_equipements": donnees.get(champs["note_equipements"]),
            "note_accueil": donnees.get(champs["note_accueil"]),
            "amelioration_employabilite": donnees.get(champs["amelioration_employabilite"], "") or "",
            "recommande": _vers_bool_oui_non(donnees.get(champs["recommande"])),
            "raison_non_recommande": donnees.get(champs["raison_non_recommande"], "") or "",
            "points_positifs": donnees.get(champs["points_positifs"], "") or "",
            "points_a_ameliorer": donnees.get(champs["points_a_ameliorer"], "") or "",
            "soumission_kobo": soumission,
        },
    )


# Le formulaire ne pose pas une question "insertion" séparée : la situation
# professionnelle du module suivi ("module_suivi/situation") sert aux deux -
# "formation" (reparti en formation) et "inactif" ne sont pas une insertion.
SITUATION_VERS_INSERTION = {
    "emploi": "emploi_salarie",
    "auto_emploi": "auto_emploi",
    "stage": "stage",
    "recherche": "en_recherche",
}


def _integrer_insertion(beneficiaire, donnees, soumission):
    champs = KOBO_FIELDS_SUIVI
    situation = donnees.get(champs["situation_actuelle"])
    situation_prof = SITUATION_VERS_INSERTION[situation]
    secteur_code = donnees.get(champs["secteur_activite"]) or ""
    date_insertion = parse_date(donnees.get(champs["date_debut_activite"]) or "") or None

    delai_insertion_mois = None
    if date_insertion is not None:
        derniere_formation = (
            beneficiaire.formations.exclude(date_fin__isnull=True).order_by("-date_fin").first()
        )
        if derniere_formation is not None:
            delta_mois = (
                (date_insertion.year - derniere_formation.date_fin.year) * 12
                + (date_insertion.month - derniere_formation.date_fin.month)
            )
            if delta_mois >= 0:
                delai_insertion_mois = delta_mois

    defaults = {
        "secteur_activite": dict(SECTEURS).get(secteur_code, secteur_code),
        "date_insertion": date_insertion,
        "delai_insertion_mois": delai_insertion_mois,
        "soumission_kobo": soumission,
    }
    if situation_prof == "stage":
        defaults["structure_accueil"] = donnees.get(champs["structure_accueil"], "") or ""
        defaults["nom_encadrant"] = donnees.get(champs["nom_encadrant"], "") or ""
        defaults["date_fin_stage"] = parse_date(donnees.get(champs["date_fin_stage"]) or "") or None

    Insertion.objects.update_or_create(
        beneficiaire=beneficiaire, situation_prof=situation_prof,
        defaults=defaults,
    )


def _integrer_vague1(soumission):
    donnees = soumission.donnees_effectives
    champs = KOBO_FIELDS_VAGUE1
    beneficiaire = _get_beneficiaire(donnees.get(champs["id_beneficiaire"]))
    if beneficiaire is None:
        raise ValueError(f"Bénéficiaire introuvable : {donnees.get(champs['id_beneficiaire'])}")
    _mettre_a_jour_profil_beneficiaire(beneficiaire, donnees, champs)

    vague_kobo = donnees.get(champs["vague"])
    vague = VAGUE_KOBO_VERS_MODELE.get(vague_kobo)
    if not vague:
        raise ValueError(
            "Vague de suivi manquante ou non reconnue (M+3, M+6 ou M+12) : "
            "corrigez la soumission avant de la valider."
        )

    situation = donnees.get(champs["situation_actuelle"])
    Suivi.objects.update_or_create(
        beneficiaire=beneficiaire,
        vague=vague,
        defaults={
            "date_suivi": parse_date(donnees.get(champs["date_suivi"]) or "") or timezone.now().date(),
            "canal": donnees.get(champs["canal"], "") or "",
            "enqueteur": donnees.get(champs["enqueteur"], "") or "",
            "issue_contact": donnees.get(champs["issue_contact"], ""),
            "consentement": donnees.get(champs["consentement"], "") or "",
            # "stage_formation" n'existe pas cote Insertion (cf. _integrer_insertion_vague1) :
            # on y stocke tout de meme la situation telle que repondue, pour l'historique.
            "situation_actuelle": situation or "",
            "secteur_activite": donnees.get(champs["secteur_activite"], "") or "",
            "entreprise": donnees.get(champs["entreprise"], "") or "",
            "lien_formation": donnees.get(champs["lien_formation"], "") or "",
            "delai_emploi": donnees.get(champs["delai_emploi"], "") or "",
            "proposition_embauche": donnees.get(champs["proposition_embauche"], "") or "",
            "deja_emploi": donnees.get(champs["deja_emploi"], "") or "",
            "utilite_formation": donnees.get(champs["utilite_formation"], "") or "",
            "recommande": donnees.get(champs["recommande"], "") or "",
            "accord_rappel": donnees.get(champs["accord_rappel"], "") or "",
            "soumission_kobo": soumission,
        },
    )

    if situation in SITUATION_VERS_INSERTION:
        _integrer_insertion_vague1(beneficiaire, situation, soumission)
    elif situation == "stage_formation" and not beneficiaire.est_stagiaire:
        beneficiaire.est_stagiaire = True
        beneficiaire.save(update_fields=["est_stagiaire"])

    # Module satisfaction : posé à tous les bénéficiaires joints ayant consenti à
    # répondre, quelle que soit leur situation actuelle (contrairement au reste du
    # module suivi, pas de dépendance à `situation`) - pas de question d'opt-in
    # séparée, contrairement à bascule/faire_satisfaction du formulaire "suivi".
    if donnees.get(champs["consentement"]) == "oui":
        _integrer_satisfaction_vague1(beneficiaire, vague, donnees, soumission)


def _valeur_note(valeur):
    return int(valeur) if valeur not in (None, "") else None


def _integrer_satisfaction_vague1(beneficiaire, vague, donnees, soumission):
    champs = KOBO_FIELDS_SATISFACTION_VAGUE1
    SatisfactionVague1.objects.update_or_create(
        beneficiaire=beneficiaire,
        vague=vague,
        defaults={
            "satisf_globale": _valeur_note(donnees.get(champs["satisf_globale"])),
            "satisf_contenu_qualite": _valeur_note(donnees.get(champs["satisf_contenu_qualite"])),
            "satisf_formateurs": _valeur_note(donnees.get(champs["satisf_formateurs"])),
            "soumission_kobo": soumission,
        },
    )


def _integrer_insertion_vague1(beneficiaire, situation, soumission):
    """Version allégée de `_integrer_insertion` : le questionnaire vague 1 ne
    demande ni date de début d'activité, ni secteur, ni structure d'accueil -
    seule la situation professionnelle est donc mise à jour (pas de délai
    d'insertion calculable sans date)."""
    situation_prof = SITUATION_VERS_INSERTION[situation]
    Insertion.objects.update_or_create(
        beneficiaire=beneficiaire, situation_prof=situation_prof,
        defaults={"soumission_kobo": soumission},
    )


def _integrer_satisfaction_institution(soumission):
    donnees = soumission.donnees_effectives
    champs = KOBO_FIELDS_SATISFACTION_INSTITUTION
    institution = _resoudre_institution(donnees.get(champs["id_institution"]))
    if institution is None:
        raise ValueError(f"Institution introuvable : {donnees.get(champs['id_institution'])}")
    vague = donnees.get(champs["id_vague"])
    if vague not in CODES_VAGUES:
        raise ValueError(f"Vague de suivi introuvable ou non reconnue (M+3, M+6 ou M+12) : {vague}")

    SatisfactionInstitution.objects.update_or_create(
        institution=institution,
        vague=vague,
        defaults={
            "fonction_repondant": donnees.get(champs["fonction_repondant"], "") or "",
            "date_reponse": parse_date(donnees.get(champs["date_reponse"]) or "") or None,
            "note_qualite_donnees": donnees.get(champs["note_qualite_donnees"]),
            "note_outils_collecte": donnees.get(champs["note_outils_collecte"]),
            "note_tableaux_bord": donnees.get(champs["note_tableaux_bord"]),
            "note_appui_technique": donnees.get(champs["note_appui_technique"]),
            "note_coordination": donnees.get(champs["note_coordination"]),
            "utilite_dispositif": donnees.get(champs["utilite_dispositif"], "") or "",
            "difficultes": donnees.get(champs["difficultes"], "") or "",
            "recommandations": donnees.get(champs["recommandations"], "") or "",
            "soumission_kobo": soumission,
        },
    )


INTEGRATEURS = {
    "suivi": _integrer_suivi,
    "satisfaction_institution": _integrer_satisfaction_institution,
    "vague1": _integrer_vague1,
}


def traiter_soumission(soumission, utilisateur=None):
    """Tente d'intégrer une soumission unique dans les tables métier et
    enregistre le résultat sur l'objet. Utilisée par le bouton « Valider » (ou
    « Réessayer ») de l'écran de validation, et par process_pending en mode
    automatique. C'est la version effective qui est intégrée : les données
    corrigées par un validateur si elles existent, sinon les données brutes de Kobo."""
    integrateur = INTEGRATEURS[soumission.type_formulaire]
    donnees = soumission.donnees_effectives
    try:
        integrateur(soumission)
    except Exception as exc:  # noqa: BLE001 - on veut journaliser puis continuer
        soumission.statut = "erreur"
        soumission.erreur = str(exc)
        reussite = False
        logger.exception("Échec d'intégration de la soumission %s", soumission.pk)
    else:
        soumission.statut = "integre"
        soumission.erreur = ""
        reussite = True
    soumission.institution = institution_de_soumission(soumission.type_formulaire, donnees)
    soumission.traite_le = timezone.now()
    soumission.traite_par = utilisateur
    soumission.save(update_fields=["statut", "erreur", "institution", "traite_le", "traite_par"])
    return reussite


def process_pending():
    """Étape 2 : intègre les soumissions en attente dans les tables métier."""
    resultats = {"integre": 0, "erreur": 0}
    for soumission in KoboSoumission.objects.filter(statut="nouveau"):
        if traiter_soumission(soumission):
            resultats["integre"] += 1
        else:
            resultats["erreur"] += 1
    return resultats


def controler_soumission(soumission):
    """Points d'attention à montrer au validateur AVANT de valider : incohérences
    entre la soumission et la base (bénéficiaire inconnu, nom différent de celui de
    la liste Kobo, vague manquante, écrasement d'une ligne existante...).
    Retourne [(niveau, message)] avec niveau in {"erreur", "attention", "info"}."""
    donnees = soumission.donnees_effectives
    alertes = []

    if soumission.type_formulaire in ("suivi", "vague1"):
        # "suivi" demande la vague dans module_suivi (question posée) ; "vague1" la
        # calcule dans selection (à partir de la fin de formation) - seul le chemin
        # change, pas le reste du contrôle.
        chemin_vague = "module_suivi/vague" if soumission.type_formulaire == "suivi" else "selection/vague"
        vague_brute = donnees.get(chemin_vague)
        vague = VAGUE_KOBO_VERS_MODELE.get(vague_brute, vague_brute) if soumission.type_formulaire == "vague1" else vague_brute

        identifiant = donnees.get("selection/id_beneficiaire")
        beneficiaire = _get_beneficiaire(identifiant)
        if beneficiaire is None:
            alertes.append(("erreur", f"Aucun bénéficiaire ne porte l'identifiant « {identifiant} » dans la base."))
        else:
            nom_kobo = " ".join(str(donnees.get("selection/nom_prenom") or "").casefold().split())
            nom_base = " ".join(f"{beneficiaire.prenom} {beneficiaire.nom}".casefold().split())
            if nom_kobo and nom_kobo != nom_base:
                alertes.append((
                    "attention",
                    f"Le nom affiché par Kobo (« {donnees.get('selection/nom_prenom')} ») ne correspond pas au nom "
                    f"en base pour cet identifiant (« {beneficiaire.prenom} {beneficiaire.nom} »). "
                    "La liste de bénéficiaires du formulaire Kobo est peut-être désynchronisée.",
                ))
            if vague and Suivi.objects.filter(beneficiaire=beneficiaire, vague=vague).exists():
                alertes.append(("info", "Un suivi existe déjà pour cette vague : la validation le remplacera."))
        if not vague_brute:
            alertes.append((
                "attention",
                "Vague de suivi manquante (le formulaire ne la demande/calcule pas quand le contact échoue) : "
                "précisez-la en corrigeant la soumission.",
            ))
        if donnees.get("issue_contact") == "joint" and not donnees.get("module_suivi/situation"):
            alertes.append(("attention", "Contact joint mais aucune situation actuelle n'est renseignée."))
    else:
        institution = _resoudre_institution(donnees.get("identification/institution"))
        if institution is None:
            alertes.append(("erreur", "Institution introuvable dans la base."))
        vague = donnees.get("identification/vague")
        if vague not in CODES_VAGUES:
            alertes.append(("erreur", "Vague de suivi absente ou inconnue."))
        elif institution and SatisfactionInstitution.objects.filter(institution=institution, vague=vague).exists():
            alertes.append(("info", "Cette institution a déjà répondu pour cette vague : la validation remplacera sa réponse."))

    if soumission.est_corrigee:
        alertes.append(("info", "Cette soumission a été corrigée : c'est la version corrigée qui sera intégrée."))
    if soumission.erreur:
        alertes.append(("erreur", f"Dernière tentative d'intégration : {soumission.erreur}"))
    return alertes


def ids_beneficiaires_deja_enquetes(identifiant_enqueteur):
    """PK des bénéficiaires pour lesquels `identifiant_enqueteur` a déjà soumis une
    fiche "vague1" (quel que soit son statut de validation) - sert à les masquer du
    formulaire du portail enquêteurs (apps.portail_enqueteurs.forms) une fois
    enquêtés, et à calculer le nombre restant dans `activite_enqueteurs`.

    Une vraie liste Python, pas un queryset paresseux : utilisée telle quelle dans un
    `pk__in=...`, PostgreSQL refuse de comparer le varchar `id_beneficiaire` au jsonb
    que `values_list` sur une clé JSON renvoie par défaut (`varchar = jsonb`)."""
    return list(KoboSoumission.objects.filter(
        type_formulaire="vague1", donnees_brutes__enqueteur=identifiant_enqueteur,
    ).values_list("donnees_brutes__selection/id_beneficiaire", flat=True))


def activite_enqueteurs(filtre_institution=None):
    """Statistiques d'activité par enquêteur sur le questionnaire "vague1" : combien
    de fiches soumises/validées/en erreur/corrigées/supprimées, la répartition des
    contacts (joint, injoignable...), et où en est sa liste de bénéficiaires assignés.

    `filtre_institution` restreint comme `SoumissionScopeeMixin` (ex. {} pour tout
    voir, ou {"institution_id": 3} pour un validateur rattaché à une institution)."""
    filtre_institution = filtre_institution or {}
    soumissions = KoboSoumission.objects.filter(type_formulaire="vague1", **filtre_institution)
    suppressions = SuppressionSoumission.objects.filter(type_formulaire="vague1", **filtre_institution)
    assignations = Beneficiaire.objects.filter(**filtre_institution).exclude(enqueteur_vague1="")

    noms = sorted(
        set(
            soumissions.exclude(donnees_brutes__enqueteur__isnull=True)
            .exclude(donnees_brutes__enqueteur="")
            .values_list("donnees_brutes__enqueteur", flat=True)
        )
        | set(suppressions.exclude(enqueteur="").values_list("enqueteur", flat=True))
        | set(assignations.values_list("enqueteur_vague1", flat=True))
    )

    lignes = []
    for nom in noms:
        siennes = soumissions.filter(donnees_brutes__enqueteur=nom)
        # Liste Python, pas un queryset paresseux (cf. ids_beneficiaires_deja_enquetes :
        # PostgreSQL refuse `varchar = jsonb` dans un pk__in=...).
        faites = list(siennes.values_list("donnees_brutes__selection/id_beneficiaire", flat=True))
        siens = assignations.filter(enqueteur_vague1=nom)
        lignes.append({
            "enqueteur": nom,
            "total_soumis": siennes.count(),
            "validees": siennes.filter(statut="integre").count(),
            "en_erreur": siennes.filter(statut="erreur").count(),
            "modifiees": siennes.exclude(donnees_corrigees__isnull=True).count(),
            "supprimees": suppressions.filter(enqueteur=nom).count(),
            "joints": siennes.filter(donnees_brutes__issue_contact="joint").count(),
            "injoignables": siennes.filter(donnees_brutes__issue_contact="injoignable").count(),
            "numeros_errones": siennes.filter(donnees_brutes__issue_contact="numero_errone").count(),
            "refus": siennes.filter(donnees_brutes__issue_contact="refus").count(),
            "beneficiaires_assignes": siens.count(),
            "beneficiaires_restants": siens.exclude(pk__in=faites).count(),
        })
    return lignes


def detail_soumissions_vague1(filtre_institution=None, filtre_enqueteur=None):
    """Détail ligne à ligne des soumissions "vague1" (une ligne = une soumission),
    pour le tableau de détail et l'export Excel de la rubrique Activité enquêteurs."""
    filtre_institution = filtre_institution or {}
    soumissions = (
        KoboSoumission.objects.filter(type_formulaire="vague1", **filtre_institution)
        .select_related("institution", "traite_par")
        .order_by("donnees_brutes__enqueteur", "-recu_le")
    )
    if filtre_enqueteur:
        soumissions = soumissions.filter(donnees_brutes__enqueteur=filtre_enqueteur)
    soumissions = list(soumissions)

    ids_beneficiaires = {
        s.donnees_effectives.get("selection/id_beneficiaire") for s in soumissions
    } - {None, ""}
    noms_beneficiaires = {
        b.pk: f"{b.prenom} {b.nom}" for b in Beneficiaire.objects.filter(pk__in=ids_beneficiaires)
    }
    libelles_issue = dict(ISSUES_CONTACT)

    lignes = []
    for s in soumissions:
        donnees = s.donnees_effectives
        beneficiaire_id = donnees.get("selection/id_beneficiaire") or ""
        lignes.append({
            "pk": s.pk,
            "enqueteur": s.enqueteur,
            "beneficiaire_id": beneficiaire_id,
            "beneficiaire_nom": noms_beneficiaires.get(beneficiaire_id, ""),
            "institution": str(s.institution) if s.institution else "",
            "statut": s.get_statut_display(),
            "statut_code": s.statut,
            "corrigee": "Oui" if s.est_corrigee else "Non",
            "issue_contact": libelles_issue.get(donnees.get("issue_contact"), donnees.get("issue_contact") or ""),
            "recu_le": s.recu_le,
            "traite_le": s.traite_le,
            "traite_par": s.traite_par.get_username() if s.traite_par else "",
        })
    return lignes


def detail_suppressions_vague1(filtre_institution=None, filtre_enqueteur=None):
    """Détail ligne à ligne des soumissions "vague1" supprimées (cf. SuppressionSoumission :
    plus aucune autre donnée que celle-ci n'existe pour elles une fois supprimées)."""
    filtre_institution = filtre_institution or {}
    suppressions = (
        SuppressionSoumission.objects.filter(type_formulaire="vague1", **filtre_institution)
        .select_related("institution", "supprime_par")
        .order_by("-supprime_le")
    )
    if filtre_enqueteur:
        suppressions = suppressions.filter(enqueteur=filtre_enqueteur)
    return [
        {
            "enqueteur": s.enqueteur,
            "kobo_submission_id": s.kobo_submission_id,
            "institution": str(s.institution) if s.institution else "",
            "supprime_le": s.supprime_le,
            "supprime_par": s.supprime_par.get_username() if s.supprime_par else "",
        }
        for s in suppressions
    ]
