"""Circuit de validation des soumissions Kobo : rien de ce qui vient de Kobo
n'entre dans la base sans relecture humaine (lecture en clair, correction,
suppression, puis validation) - et la liste des bénéficiaires du formulaire
Kobo reste alignée sur la base."""

import tempfile
from datetime import date
from io import StringIO
from pathlib import Path
from unittest import mock

import requests
from django.contrib.auth.models import User
from django.contrib.messages import get_messages
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.beneficiaires.models import Beneficiaire
from apps.comptes.models import Profile
from apps.formations.models import Formation
from apps.insertions.models import Insertion
from apps.referentiels.models import Institution
from apps.satisfactions.models import SatisfactionInstitution
from apps.suivis.models import Suivi

from .models import KoboSoumission
from .services import traiter_soumission


def donnees_suivi(beneficiaire, **surcharges):
    donnees = {
        "selection/id_beneficiaire": beneficiaire.pk,
        "selection/nom_prenom": f"{beneficiaire.prenom} {beneficiaire.nom}",
        "selection/canal": "visite",
        "selection/date_contact": "2026-09-03",
        "issue_contact": "joint",
        "module_suivi/vague": "m3",
        "module_suivi/situation": "stage",
        "module_suivi/secteur": "administration",
        "module_suivi/date_debut_activite": "2026-07-01",
        "module_suivi/lien_formation": "direct",
    }
    donnees.update(surcharges)
    return donnees


class FluxDeValidationTests(TestCase):
    def setUp(self):
        self.eftp = Institution.objects.create(libelle="DGFP", type="dgfp", region="djibouti")
        self.inap = Institution.objects.create(libelle="INAP", type="inap", region="djibouti")
        self.beneficiaire = Beneficiaire.objects.create(
            nom="Ali Ahmed", prenom="Amina", sexe="F", date_naissance=date(1999, 3, 1),
            region="djibouti", institution=self.eftp,
        )
        self.validateur = User.objects.create_user(username="valid_global", password="motdepasse123")
        Profile.objects.filter(user=self.validateur).update(role="validateur")
        self.validateur_inap = User.objects.create_user(username="valid_inap", password="motdepasse123")
        Profile.objects.filter(user=self.validateur_inap).update(role="validateur", institution=self.inap)

    def _soumission(self, donnees=None, **champs):
        return KoboSoumission.objects.create(
            type_formulaire=champs.pop("type_formulaire", "suivi"),
            kobo_submission_id=champs.pop("kobo_submission_id", "1"),
            donnees_brutes=donnees if donnees is not None else donnees_suivi(self.beneficiaire),
            institution=champs.pop("institution", self.eftp),
            **champs,
        )

    # --- synchronisation : tout arrive "à valider" ---------------------------------

    @override_settings(
        KOBO_ASSET_UID_SUIVI="aTEST", KOBO_ASSET_UID_SATISFACTION_INSTITUTION="", KOBO_ASSET_UID_VAGUE1=""
    )
    def test_la_synchro_depose_les_soumissions_a_valider_sans_les_integrer(self):
        recues = [{"_id": 501, **donnees_suivi(self.beneficiaire)}]
        with mock.patch("apps.imports.services.fetch_kobo_submissions", return_value=recues):
            call_command("sync_kobo", stdout=StringIO())
        soumission = KoboSoumission.objects.get(kobo_submission_id="501")
        self.assertEqual(soumission.statut, "nouveau")
        self.assertEqual(soumission.institution, self.eftp)
        self.assertEqual(Suivi.objects.count(), 0)

    @override_settings(
        KOBO_ASSET_UID_SUIVI="aTEST", KOBO_ASSET_UID_SATISFACTION_INSTITUTION="", KOBO_ASSET_UID_VAGUE1=""
    )
    def test_option_integrer_conserve_l_ancien_comportement_automatique(self):
        recues = [{"_id": 502, **donnees_suivi(self.beneficiaire)}]
        with mock.patch("apps.imports.services.fetch_kobo_submissions", return_value=recues):
            call_command("sync_kobo", "--integrer", stdout=StringIO())
        self.assertEqual(KoboSoumission.objects.get(kobo_submission_id="502").statut, "integre")
        self.assertEqual(Suivi.objects.count(), 1)

    # --- actualisation depuis Kobo -------------------------------------------------

    @override_settings(
        KOBO_ASSET_UID_SUIVI="aTEST", KOBO_ASSET_UID_SATISFACTION_INSTITUTION="", KOBO_ASSET_UID_VAGUE1=""
    )
    def test_le_bouton_actualiser_depose_les_nouvelles_soumissions_a_valider(self):
        recues = [{"_id": 601, **donnees_suivi(self.beneficiaire)}]
        self.client.force_login(self.validateur)
        with mock.patch("apps.imports.services.fetch_kobo_submissions", return_value=recues):
            response = self.client.post(reverse("imports:actualiser"))
        self.assertRedirects(response, reverse("imports:liste"))
        self.assertEqual(KoboSoumission.objects.get(kobo_submission_id="601").statut, "nouveau")
        self.assertEqual(Suivi.objects.count(), 0)
        self.assertTrue(any("1 nouvelle" in str(m) for m in get_messages(response.wsgi_request)))

    def test_un_formulaire_kobo_indisponible_n_empeche_pas_les_autres(self):
        def sync_factice(type_formulaire):
            if type_formulaire == "satisfaction_institution":
                raise requests.HTTPError(response=mock.Mock(status_code=404))
            return {"recues": 2, "nouvelles": 2}

        self.client.force_login(self.validateur)
        with mock.patch("apps.imports.services.sync_form", side_effect=sync_factice):
            response = self.client.post(reverse("imports:actualiser"))
        textes = [str(m) for m in get_messages(response.wsgi_request)]
        # 2 formulaires sur 3 répondent (satisfaction_institution échoue) : 2+2 = 4.
        self.assertTrue(any("4 nouvelle" in t for t in textes))
        self.assertTrue(any("non déployé" in t for t in textes))

    def test_seul_un_validateur_peut_actualiser(self):
        simple = User.objects.create_user(username="saisie_y", password="motdepasse123")
        Profile.objects.filter(user=simple).update(role="saisie")
        self.client.force_login(simple)
        self.assertEqual(self.client.post(reverse("imports:actualiser")).status_code, 403)

    # --- lecture -------------------------------------------------------------------

    def test_la_fiche_affiche_le_formulaire_en_clair(self):
        soumission = self._soumission()
        self.client.force_login(self.validateur)
        response = self.client.get(reverse("imports:detail", args=[soumission.pk]))
        self.assertEqual(response.status_code, 200)
        for attendu in ("Canal du contact", "Visite", "Stage", "Administration publique", "Amina Ali Ahmed"):
            self.assertContains(response, attendu)

    def test_la_fiche_signale_un_nom_different_de_celui_de_la_base(self):
        donnees = donnees_suivi(self.beneficiaire, **{"selection/nom_prenom": "Quelqu'un d'autre"})
        soumission = self._soumission(donnees)
        self.client.force_login(self.validateur)
        response = self.client.get(reverse("imports:detail", args=[soumission.pk]))
        messages = [m for niveau, m in response.context["alertes"] if niveau == "attention"]
        self.assertTrue(any("désynchronisée" in m for m in messages))

    def test_un_validateur_ne_voit_que_les_soumissions_de_son_institution(self):
        soumission = self._soumission()
        self.client.force_login(self.validateur_inap)
        self.assertEqual(self.client.get(reverse("imports:detail", args=[soumission.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("imports:liste")).context["nb_total"], 0)

    # --- correction ----------------------------------------------------------------

    def _post_correction(self, soumission, **surcharges):
        donnees = {
            "selection__id_beneficiaire": self.beneficiaire.pk,
            "selection__canal": "telephone",
            "selection__date_contact": "2026-09-03",
            "issue_contact": "joint",
            "module_suivi__vague": "m6",
            "module_suivi__situation": "stage",
            "module_suivi__secteur": "banque",
        }
        donnees.update(surcharges)
        return self.client.post(reverse("imports:corriger", args=[soumission.pk]), donnees)

    def test_la_correction_ne_touche_pas_aux_donnees_brutes_et_c_est_elle_qui_est_integree(self):
        soumission = self._soumission()
        self.client.force_login(self.validateur)
        response = self._post_correction(soumission)
        self.assertRedirects(response, reverse("imports:detail", args=[soumission.pk]))
        soumission.refresh_from_db()
        self.assertEqual(soumission.donnees_brutes["module_suivi/vague"], "m3")
        self.assertEqual(soumission.donnees_corrigees["module_suivi/vague"], "m6")
        self.assertNotIn("module_suivi/lien_formation", soumission.donnees_corrigees)  # champ vidé
        self.assertEqual(soumission.statut, "nouveau")

        self.client.post(reverse("imports:valider", args=[soumission.pk]))
        suivi = Suivi.objects.get(beneficiaire=self.beneficiaire)
        self.assertEqual(suivi.vague, "m6")
        self.assertEqual(suivi.secteur_activite, "banque")
        self.assertEqual(suivi.canal, "telephone")
        soumission.refresh_from_db()
        self.assertEqual(soumission.traite_par, self.validateur)

    def test_la_correction_refuse_un_beneficiaire_inconnu(self):
        soumission = self._soumission()
        self.client.force_login(self.validateur)
        response = self._post_correction(soumission, selection__id_beneficiaire="B-INCONNU")
        self.assertEqual(response.status_code, 200)
        self.assertIn("selection__id_beneficiaire", response.context["form"].errors)
        soumission.refresh_from_db()
        self.assertIsNone(soumission.donnees_corrigees)

    def test_corriger_une_soumission_integree_la_remet_a_valider(self):
        soumission = self._soumission(statut="integre")
        self.client.force_login(self.validateur)
        self._post_correction(soumission)
        soumission.refresh_from_db()
        self.assertEqual(soumission.statut, "nouveau")

    # --- validation ----------------------------------------------------------------

    def test_vague_manquante_bloque_la_validation_avec_un_message_clair(self):
        donnees = donnees_suivi(self.beneficiaire, issue_contact="injoignable")
        del donnees["module_suivi/vague"]
        soumission = self._soumission(donnees)
        self.client.force_login(self.validateur)
        self.client.post(reverse("imports:valider", args=[soumission.pk]))
        soumission.refresh_from_db()
        self.assertEqual(soumission.statut, "erreur")
        self.assertIn("Vague de suivi manquante", soumission.erreur)
        self.assertEqual(Suivi.objects.count(), 0)

        # Le formulaire de correction propose la vague la plus proche des mois écoulés.
        soumission.donnees_brutes["selection/mois_ecoules"] = "5"
        soumission.save()
        response = self.client.get(reverse("imports:corriger", args=[soumission.pk]))
        self.assertEqual(response.context["form"].initial["module_suivi__vague"], "m6")

    def test_satisfaction_institution_reconnait_le_code_de_l_institution_kobo(self):
        soumission = self._soumission(
            {
                "identification/institution": "DGFP", "identification/vague": "m3",
                "identification/fonction": "Directeur",
                "notes/note_qualite_donnees": "4", "notes/note_outils_collecte": "4",
                "notes/note_tableaux_bord": "5", "notes/note_appui_technique": "3",
                "notes/note_coordination": "4", "utilite_dispositif": "pleinement",
            },
            type_formulaire="satisfaction_institution",
        )
        self.assertTrue(traiter_soumission(soumission))
        reponse = SatisfactionInstitution.objects.get(institution=self.eftp)
        self.assertEqual(reponse.fonction_repondant, "Directeur")
        self.assertEqual(reponse.note_globale, 4.0)

    # --- insertion (dérivée de la situation du module suivi) -----------------------

    def test_valider_un_suivi_en_emploi_cree_aussi_une_insertion(self):
        Formation.objects.create(
            beneficiaire=self.beneficiaire, domaine="Informatique",
            date_debut=date(2026, 1, 1), date_fin=date(2026, 6, 1),
        )
        soumission = self._soumission(donnees_suivi(
            self.beneficiaire, **{
                "module_suivi/situation": "emploi", "module_suivi/secteur": "banque",
                "module_suivi/date_debut_activite": "2026-07-01",
            },
        ))
        self.assertTrue(traiter_soumission(soumission))
        insertion = Insertion.objects.get(beneficiaire=self.beneficiaire)
        self.assertEqual(insertion.situation_prof, "emploi_salarie")
        self.assertEqual(insertion.secteur_activite, "Banque, assurance et finance")
        self.assertEqual(insertion.date_insertion, date(2026, 7, 1))
        self.assertEqual(insertion.delai_insertion_mois, 1)

    def test_situation_en_recherche_cree_une_insertion_non_comptee_comme_insere(self):
        soumission = self._soumission(donnees_suivi(self.beneficiaire, **{"module_suivi/situation": "recherche"}))
        self.assertTrue(traiter_soumission(soumission))
        insertion = Insertion.objects.get(beneficiaire=self.beneficiaire)
        self.assertEqual(insertion.situation_prof, "en_recherche")

    def test_situation_formation_ou_inactif_ne_cree_pas_dinsertion(self):
        for i, situation in enumerate(("formation", "inactif")):
            with self.subTest(situation=situation):
                beneficiaire = Beneficiaire.objects.create(
                    nom=f"Test{situation}", prenom="X", sexe="F", date_naissance=date(2000, 1, 1),
                    region="djibouti", institution=self.eftp,
                )
                soumission = self._soumission(
                    donnees_suivi(beneficiaire, **{"module_suivi/situation": situation}),
                    kobo_submission_id=f"formation-ou-inactif-{i}",
                )
                self.assertTrue(traiter_soumission(soumission))
                self.assertFalse(Insertion.objects.filter(beneficiaire=beneficiaire).exists())

    def test_un_changement_de_situation_garde_lhistorique_des_insertions(self):
        # D'abord en recherche (M+3), puis en emploi (M+6) : deux fiches distinctes,
        # pas un simple ecrasement, pour garder la trace du parcours.
        soumission1 = self._soumission(donnees_suivi(
            self.beneficiaire, **{"module_suivi/vague": "m3", "module_suivi/situation": "recherche"}
        ))
        self.assertTrue(traiter_soumission(soumission1))
        soumission2 = self._soumission(
            donnees_suivi(self.beneficiaire, **{"module_suivi/vague": "m6", "module_suivi/situation": "emploi"}),
            kobo_submission_id="2",
        )
        self.assertTrue(traiter_soumission(soumission2))
        self.assertEqual(
            set(Insertion.objects.filter(beneficiaire=self.beneficiaire).values_list("situation_prof", flat=True)),
            {"en_recherche", "emploi_salarie"},
        )

    # --- suppression ---------------------------------------------------------------

    def test_supprimer_une_soumission_a_valider(self):
        soumission = self._soumission()
        self.client.force_login(self.validateur)
        response = self.client.post(reverse("imports:supprimer", args=[soumission.pk]))
        self.assertRedirects(response, reverse("imports:liste"))
        self.assertFalse(KoboSoumission.objects.filter(pk=soumission.pk).exists())

    def test_supprimer_demande_aussi_la_suppression_cote_kobo(self):
        # Sans ça, la soumission reste sur Kobo et la prochaine synchronisation la
        # retélécharge : elle "réapparaît" dans la file de validation.
        soumission = self._soumission(kobo_submission_id="789")
        self.client.force_login(self.validateur)
        with mock.patch("apps.imports.views.supprimer_soumission_kobo") as appel:
            self.client.post(reverse("imports:supprimer", args=[soumission.pk]))
        appel.assert_called_once_with("suivi", "789")

    def test_supprimer_avertit_mais_supprime_quand_meme_si_kobo_echoue(self):
        soumission = self._soumission()
        self.client.force_login(self.validateur)
        with mock.patch("apps.imports.views.supprimer_soumission_kobo", side_effect=RuntimeError("Kobo indisponible")):
            response = self.client.post(reverse("imports:supprimer", args=[soumission.pk]), follow=True)
        self.assertFalse(KoboSoumission.objects.filter(pk=soumission.pk).exists())
        messages = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(any("réapparaître" in m for m in messages))

    def test_une_soumission_integree_peut_etre_supprimee_avec_ce_quelle_a_cree(self):
        # Supprimer une soumission déjà intégrée doit aussi supprimer ce qu'elle a
        # créé dans la base (suivi, satisfaction, insertion) : rien ne doit rester
        # sans trace de sa source.
        from apps.satisfactions.models import Satisfaction

        soumission = self._soumission(donnees={
            "selection/id_beneficiaire": self.beneficiaire.pk,
            "selection/date_contact": "2026-12-01",
            "issue_contact": "joint",
            "module_suivi/vague": "m3",
            "module_suivi/situation": "emploi",
            "bascule/faire_satisfaction": "oui",
            "bascule/note_formation": 4, "bascule/note_formateurs": 5, "bascule/note_contenus": 4,
            "bascule/note_equipements": 4, "bascule/note_conditions": 5,
            "bascule/employabilite": "tout_a_fait", "bascule/recommande": "oui",
        })
        self.assertTrue(traiter_soumission(soumission))
        self.assertTrue(Suivi.objects.filter(beneficiaire=self.beneficiaire).exists())
        self.assertTrue(Satisfaction.objects.filter(beneficiaire=self.beneficiaire).exists())
        self.assertTrue(Insertion.objects.filter(beneficiaire=self.beneficiaire).exists())

        self.client.force_login(self.validateur)
        response = self.client.post(reverse("imports:supprimer", args=[soumission.pk]))
        self.assertRedirects(response, reverse("imports:liste"))
        self.assertFalse(KoboSoumission.objects.filter(pk=soumission.pk).exists())
        self.assertFalse(Suivi.objects.filter(beneficiaire=self.beneficiaire).exists())
        self.assertFalse(Satisfaction.objects.filter(beneficiaire=self.beneficiaire).exists())
        self.assertFalse(Insertion.objects.filter(beneficiaire=self.beneficiaire).exists())

    def test_supprimer_une_soumission_ne_touche_pas_ce_quune_autre_a_cree(self):
        # Deux soumissions distinctes (deux vagues de suivi) pour le même
        # bénéficiaire : supprimer l'une ne doit emporter que ses propres données.
        soumission1 = self._soumission(
            donnees_suivi(self.beneficiaire, **{"module_suivi/vague": "m3"}), kobo_submission_id="1",
        )
        soumission2 = self._soumission(
            donnees_suivi(self.beneficiaire, **{"module_suivi/vague": "m6"}), kobo_submission_id="2",
        )
        self.assertTrue(traiter_soumission(soumission1))
        self.assertTrue(traiter_soumission(soumission2))
        self.assertEqual(Suivi.objects.filter(beneficiaire=self.beneficiaire).count(), 2)

        self.client.force_login(self.validateur)
        self.client.post(reverse("imports:supprimer", args=[soumission1.pk]))
        self.assertFalse(Suivi.objects.filter(beneficiaire=self.beneficiaire, vague="m3").exists())
        self.assertTrue(Suivi.objects.filter(beneficiaire=self.beneficiaire, vague="m6").exists())

    def test_seul_un_validateur_peut_agir(self):
        soumission = self._soumission()
        simple = User.objects.create_user(username="saisie_x", password="motdepasse123")
        Profile.objects.filter(user=simple).update(role="saisie")
        self.client.force_login(simple)
        for nom in ("detail", "corriger"):
            self.assertEqual(self.client.get(reverse(f"imports:{nom}", args=[soumission.pk])).status_code, 403)
        for nom in ("valider", "supprimer", "marquer_doublon"):
            self.assertEqual(self.client.post(reverse(f"imports:{nom}", args=[soumission.pk])).status_code, 403)
        self.assertTrue(KoboSoumission.objects.filter(pk=soumission.pk, statut="nouveau").exists())

    # --- tableau de bord -----------------------------------------------------------

    def test_le_tableau_de_bord_signale_les_soumissions_a_traiter_aux_validateurs_seulement(self):
        self._soumission()
        self.client.force_login(self.validateur)
        interne = self.client.get(reverse("dashboard:index"))
        self.assertEqual(interne.context["nb_soumissions_a_valider"], 1)
        self.assertContains(interne, 'class="nav-count"')  # pastille du menu latéral
        self.client.logout()
        publique = self.client.get(reverse("dashboard:public"))
        self.assertNotContains(publique, 'class="nav-count"')


class PublierBeneficiairesKoboTests(TestCase):
    def setUp(self):
        self.institution = Institution.objects.create(libelle="ANEFIP", type="anefip", region="djibouti")
        self.beneficiaire = Beneficiaire.objects.create(
            nom="ABDILLAHI GUELLEH", prenom="ABAS", sexe="M", date_naissance=date(1999, 5, 3),
            region="djibouti", institution=self.institution, telephone="77427720",
        )
        Formation.objects.create(
            beneficiaire=self.beneficiaire, domaine="AGENT DE SECURITE",
            date_debut=date(2025, 9, 10), date_fin=date(2025, 9, 17),
        )

    def test_remplace_uniquement_la_liste_des_beneficiaires_et_redeploie(self):
        asset = {
            "uid": "aTEST",
            "content": {"choices": [
                {"list_name": "cycle", "name": "cycle_1", "label": ["Cycle 1"]},
                {"list_name": "beneficiaire", "name": "B-2026-0001", "label": ["ancien"]},
            ]},
        }
        with tempfile.TemporaryDirectory() as tmp, override_settings(
            BASE_DIR=Path(tmp), KOBO_API_TOKEN="jeton", KOBO_ASSET_UID_SUIVI="aTEST"
        ), mock.patch("apps.imports.management.commands.publier_beneficiaires_kobo.requests") as requests:
            requests.get.return_value.json.return_value = asset
            requests.patch.return_value.ok = True
            requests.patch.return_value.json.return_value = {"version_id": "v2"}
            call_command("publier_beneficiaires_kobo", stdout=StringIO())

            envoye = requests.patch.call_args_list[0].kwargs["json"]["content"]["choices"]
            self.assertIn({"list_name": "cycle", "name": "cycle_1", "label": ["Cycle 1"]}, envoye)
            beneficiaires = [c for c in envoye if c["list_name"] == "beneficiaire"]
            self.assertEqual(len(beneficiaires), 1)
            self.assertEqual(beneficiaires[0]["name"], "B-2026-0001")
            self.assertEqual(beneficiaires[0]["nom_prenom"], "ABAS ABDILLAHI GUELLEH")
            self.assertEqual(beneficiaires[0]["date_fin_formation"], "2025-09-17")
            self.assertEqual(beneficiaires[0]["domaine_formation"], "AGENT DE SECURITE")
            self.assertEqual(beneficiaires[0]["institution"], "ANEFIP")
            self.assertNotIn("ancien", str(beneficiaires))

            redeploiement = requests.patch.call_args_list[1]
            self.assertTrue(redeploiement.args[0].endswith("/aTEST/deployment/"))
            self.assertEqual(redeploiement.kwargs["json"]["version_id"], "v2")
            self.assertEqual(len(list((Path(tmp) / "kobo_forms" / "sauvegardes").glob("aTEST_*.json"))), 1)

    def test_dry_run_ne_modifie_rien(self):
        with override_settings(KOBO_API_TOKEN="jeton", KOBO_ASSET_UID_SUIVI="aTEST"), mock.patch(
            "apps.imports.management.commands.publier_beneficiaires_kobo.requests"
        ) as requests:
            requests.get.return_value.json.return_value = {"uid": "aTEST", "content": {"choices": []}}
            call_command("publier_beneficiaires_kobo", "--dry-run", stdout=StringIO())
            requests.patch.assert_not_called()


class AppliquerModificationsQuestionnaireVague1Tests(TestCase):
    """Commande de redéploiement du formulaire vague1 (retrait de 'etudes' +
    ajout du module satisfaction, demande de modification du 17/12/2026)."""

    def _asset(self):
        return {
            "uid": "aTEST",
            "content": {
                "survey": [
                    {"name": "issue_contact", "type": "select_one", "label": ["Issue du contact"]},
                    {"name": "module_suivi", "type": "begin_group", "label": ["Situation de la personne"]},
                    {"name": "consentement", "type": "select_one", "label": ["Consentement"]},
                    {"name": "situation", "type": "select_one", "label": ["Quelle est votre situation aujourd'hui ?"]},
                    {"name": "module_suivi", "type": "end_group"},
                    {"name": "observations", "type": "text", "label": ["Observations de l'enquêteur"]},
                ],
                "choices": [
                    {"list_name": "situation", "name": "emploi", "label": ["En emploi salarié"]},
                    {"list_name": "situation", "name": "etudes", "label": ["En études ou en nouvelle formation"]},
                    {"list_name": "situation", "name": "inactif", "label": ["Sans emploi et ne cherche pas d'emploi"]},
                ],
            },
        }

    def test_apercu_sans_appliquer_ne_modifie_rien(self):
        with override_settings(KOBO_API_TOKEN="jeton", KOBO_ASSET_UID_VAGUE1="aTEST"), mock.patch(
            "apps.imports.management.commands.appliquer_modifications_questionnaire_vague1.requests"
        ) as requests_mock:
            requests_mock.get.return_value.json.return_value = self._asset()
            call_command("appliquer_modifications_questionnaire_vague1", stdout=StringIO())
            requests_mock.patch.assert_not_called()

    def test_appliquer_retire_etudes_ajoute_le_module_satisfaction_et_redeploie(self):
        with tempfile.TemporaryDirectory() as tmp, override_settings(
            BASE_DIR=Path(tmp), KOBO_API_TOKEN="jeton", KOBO_ASSET_UID_VAGUE1="aTEST"
        ), mock.patch(
            "apps.imports.management.commands.appliquer_modifications_questionnaire_vague1.requests"
        ) as requests_mock:
            requests_mock.get.return_value.json.return_value = self._asset()
            requests_mock.patch.return_value.ok = True
            requests_mock.patch.return_value.json.return_value = {"version_id": "v2"}

            call_command("appliquer_modifications_questionnaire_vague1", "--appliquer", stdout=StringIO())

            envoye = requests_mock.patch.call_args_list[0].kwargs["json"]["content"]
            situation = [c for c in envoye["choices"] if c["list_name"] == "situation"]
            self.assertEqual({c["name"] for c in situation}, {"emploi", "inactif"})

            echelle = [c for c in envoye["choices"] if c["list_name"] == "echelle_satisfaction"]
            self.assertEqual([c["name"] for c in echelle], ["1", "2", "3", "4", "5"])
            self.assertEqual(echelle[0]["label"], ["1 : Pas du tout satisfait(e)"])

            noms_survey = [row["name"] for row in envoye["survey"]]
            self.assertEqual(
                noms_survey[noms_survey.index("module_suivi") + 1:noms_survey.index("observations")],
                ["consentement", "situation", "module_suivi", "bascule", "satisf_globale",
                 "satisf_contenu_qualite", "satisf_formateurs", "bascule"],
            )
            bascule_debut = next(row for row in envoye["survey"] if row["name"] == "bascule" and row["type"] == "begin_group")
            self.assertEqual(
                bascule_debut["relevant"],
                "selected(${issue_contact}, 'joint') and selected(${consentement}, 'oui')",
            )
            questions = [row for row in envoye["survey"] if row["name"].startswith("satisf_")]
            self.assertTrue(all(q["select_from_list_name"] == "echelle_satisfaction" for q in questions))
            self.assertTrue(all(q["required"] is True for q in questions))

            redeploiement = requests_mock.patch.call_args_list[1]
            self.assertTrue(redeploiement.args[0].endswith("/aTEST/deployment/"))
            self.assertEqual(redeploiement.kwargs["json"]["version_id"], "v2")
            self.assertEqual(len(list((Path(tmp) / "kobo_forms" / "sauvegardes").glob("aTEST_*.json"))), 1)

    def test_deja_applique_ne_fait_rien_de_plus(self):
        asset = self._asset()
        asset["content"]["choices"].append(
            {"list_name": "echelle_satisfaction", "name": "1", "label": ["1 : Pas du tout satisfait(e)"]}
        )
        with override_settings(KOBO_API_TOKEN="jeton", KOBO_ASSET_UID_VAGUE1="aTEST"), mock.patch(
            "apps.imports.management.commands.appliquer_modifications_questionnaire_vague1.requests"
        ) as requests_mock:
            requests_mock.get.return_value.json.return_value = asset
            call_command("appliquer_modifications_questionnaire_vague1", "--appliquer", stdout=StringIO())
            requests_mock.patch.assert_not_called()


class ImporterAssignationVague1Tests(TestCase):
    def setUp(self):
        self.institution = Institution.objects.create(libelle="DGFP", type="dgfp", region="djibouti")
        self.beneficiaire = Beneficiaire.objects.create(
            nom="Ali", prenom="Amina", region="djibouti", institution=self.institution,
        )

    def test_affecte_lenqueteur_depuis_la_liste_de_choix_deployee(self):
        asset = {"content": {"choices": [
            {"list_name": "beneficiaire", "name": self.beneficiaire.pk, "enqueteur": "dgfp1"},
            {"list_name": "beneficiaire", "name": "B-INCONNU", "enqueteur": "dgfp2"},
            {"list_name": "cycle", "name": "cycle_1", "enqueteur": "ignore-moi"},
        ]}}
        with override_settings(KOBO_API_TOKEN="jeton", KOBO_ASSET_UID_VAGUE1="aTEST"), mock.patch(
            "apps.imports.management.commands.importer_assignation_vague1.requests"
        ) as requests:
            requests.get.return_value.json.return_value = asset
            call_command("importer_assignation_vague1", stdout=StringIO())

        self.beneficiaire.refresh_from_db()
        self.assertEqual(self.beneficiaire.enqueteur_vague1, "dgfp1")


class SoumettreVague1Tests(TestCase):
    """Le cœur du correctif de sécurité : "enqueteur" ne doit jamais pouvoir venir
    d'autre chose que du paramètre passé par la vue (session authentifiée du
    portail), quoi que contienne le dictionnaire de réponses du formulaire."""

    def setUp(self):
        self.institution = Institution.objects.create(libelle="DGFP", type="dgfp", region="djibouti")
        self.beneficiaire = Beneficiaire.objects.create(
            nom="Ali", prenom="Amina", region="djibouti", institution=self.institution, telephone="77000000",
        )
        Formation.objects.create(
            beneficiaire=self.beneficiaire, domaine="Informatique",
            date_debut=date(2025, 1, 1), date_fin=date(2025, 6, 30),
        )

    def test_enqueteur_vient_du_parametre_jamais_des_reponses(self):
        from .services import soumettre_vague1

        with override_settings(
            KOBO_API_TOKEN="jeton", KOBO_ASSET_UID_VAGUE1="aTEST", KOBO_OWNER_USERNAME="raliya",
        ), mock.patch("apps.imports.services.requests") as requests:
            requests.get.return_value.json.return_value = {"deployed_version_id": "v1"}
            requests.post.return_value.status_code = 201

            # Une valeur "enqueteur" glissée dans les réponses (tentative de triche)
            # ne doit avoir strictement aucun effet : seul le 1er argument compte.
            reponses = {
                "canal": "telephone", "date_contact": "2026-12-15", "issue_contact": "joint",
                "situation": "emploi", "lien_formation": "direct", "enqueteur": "inap1",
            }
            soumettre_vague1("dgfp1", self.beneficiaire, reponses)

            xml_envoye = requests.post.call_args.kwargs["files"]["xml_submission_file"][1].decode("utf-8")
            self.assertIn("<enqueteur>dgfp1</enqueteur>", xml_envoye)
            self.assertNotIn("inap1", xml_envoye)
            self.assertIn(f"<id_beneficiaire>{self.beneficiaire.pk}</id_beneficiaire>", xml_envoye)
            self.assertIn('<data id="aTEST" version="v1">', xml_envoye)

            url_appelee = requests.post.call_args.args[0]
            self.assertEqual(url_appelee, "https://kc.kobotoolbox.org/raliya/submission")

    def test_vague_calculee_depuis_la_fin_de_formation(self):
        from .services import _calculer_vague

        _, vague_recente = _calculer_vague(date.today().isoformat())
        self.assertEqual(vague_recente, "M+3")
        _, vague_ancienne = _calculer_vague("2020-01-01")
        self.assertEqual(vague_ancienne, "M+12")
        _, vague_absente = _calculer_vague("")
        self.assertEqual(vague_absente, "")

    def test_echec_kobo_leve_une_exception_explicite(self):
        from .services import soumettre_vague1

        with override_settings(KOBO_API_TOKEN="jeton", KOBO_ASSET_UID_VAGUE1="aTEST"), mock.patch(
            "apps.imports.services.requests"
        ) as requests:
            requests.get.return_value.json.return_value = {"deployed_version_id": "v1"}
            requests.post.return_value.status_code = 500
            requests.post.return_value.text = "erreur serveur"
            with self.assertRaises(RuntimeError):
                soumettre_vague1("dgfp1", self.beneficiaire, {"canal": "telephone"})
