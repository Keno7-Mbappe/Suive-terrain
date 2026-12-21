import threading
from unittest import mock

from django.test import TestCase
from django.urls import reverse

from apps.beneficiaires.models import Beneficiaire
from apps.imports.models import KoboSoumission
from apps.referentiels.models import Institution

from .forms import FicheSuiviVague1Form
from .models import CompteEnqueteur
from .views import CLE_SESSION


class ConnexionPortailEnqueteursTests(TestCase):
    def setUp(self):
        self.compte = CompteEnqueteur(identifiant="dgfp1")
        self.compte.definir_mot_de_passe("MotDePasseTest123")
        self.compte.save()

    def test_connexion_avec_bon_mot_de_passe_redirige_vers_accueil(self):
        reponse = self.client.post(reverse("portail_enqueteurs:connexion"), {
            "identifiant": "dgfp1", "mot_de_passe": "MotDePasseTest123",
        })
        self.assertRedirects(reponse, reverse("portail_enqueteurs:accueil"))
        self.assertEqual(self.client.session[CLE_SESSION], "dgfp1")

    def test_connexion_avec_mauvais_mot_de_passe_echoue(self):
        reponse = self.client.post(reverse("portail_enqueteurs:connexion"), {
            "identifiant": "dgfp1", "mot_de_passe": "faux",
        })
        self.assertEqual(reponse.status_code, 200)
        self.assertNotIn(CLE_SESSION, self.client.session)
        self.assertContains(reponse, "incorrect")

    def test_compte_inactif_ne_peut_pas_se_connecter(self):
        self.compte.actif = False
        self.compte.save()
        reponse = self.client.post(reverse("portail_enqueteurs:connexion"), {
            "identifiant": "dgfp1", "mot_de_passe": "MotDePasseTest123",
        })
        self.assertNotIn(CLE_SESSION, self.client.session)

    def test_accueil_redirige_vers_connexion_si_pas_connecte(self):
        reponse = self.client.get(reverse("portail_enqueteurs:accueil"))
        self.assertRedirects(reponse, reverse("portail_enqueteurs:connexion"))

    def test_accueil_renvoie_vers_la_nouvelle_fiche_interne(self):
        session = self.client.session
        session[CLE_SESSION] = "dgfp1"
        session.save()
        reponse = self.client.get(reverse("portail_enqueteurs:accueil"))
        self.assertContains(reponse, reverse("portail_enqueteurs:nouvelle_fiche"))
        # Plus de lien Kobo public avec l'identifiant exposé et modifiable dans l'URL.
        self.assertNotContains(reponse, "d[enqueteur]")

    def test_deconnexion_efface_la_session(self):
        session = self.client.session
        session[CLE_SESSION] = "dgfp1"
        session.save()
        reponse = self.client.post(reverse("portail_enqueteurs:deconnexion"))
        self.assertRedirects(reponse, reverse("portail_enqueteurs:connexion"))
        self.assertNotIn(CLE_SESSION, self.client.session)


class NouvelleFicheVague1Tests(TestCase):
    def setUp(self):
        self.institution = Institution.objects.create(libelle="DGFP", type="dgfp", region="djibouti")
        self.benef_dgfp1 = Beneficiaire.objects.create(
            nom="Ali", prenom="Amina", region="djibouti", institution=self.institution,
            enqueteur_vague1="dgfp1",
        )
        self.benef_inap1 = Beneficiaire.objects.create(
            nom="Awaleh", prenom="Houssein", region="djibouti", institution=self.institution,
            enqueteur_vague1="inap1",
        )

    def _connecter(self, identifiant):
        session = self.client.session
        session[CLE_SESSION] = identifiant
        session.save()

    def test_redirige_vers_connexion_si_pas_connecte(self):
        reponse = self.client.get(reverse("portail_enqueteurs:nouvelle_fiche"))
        self.assertRedirects(reponse, reverse("portail_enqueteurs:connexion"))

    def test_le_formulaire_ne_propose_que_les_beneficiaires_assignes_a_cet_enqueteur(self):
        self._connecter("dgfp1")
        reponse = self.client.get(reverse("portail_enqueteurs:nouvelle_fiche"))
        self.assertContains(reponse, "Amina")
        self.assertNotContains(reponse, "Houssein")

    def test_un_beneficiaire_deja_enquete_disparait_de_la_liste(self):
        KoboSoumission.objects.create(
            type_formulaire="vague1", kobo_submission_id="1", statut="nouveau",
            donnees_brutes={"enqueteur": "dgfp1", "selection/id_beneficiaire": self.benef_dgfp1.pk},
        )
        self._connecter("dgfp1")
        reponse = self.client.get(reverse("portail_enqueteurs:nouvelle_fiche"))
        self.assertNotContains(reponse, "Amina")

    def test_un_beneficiaire_revient_dans_la_liste_si_sa_soumission_est_supprimee(self):
        soumission = KoboSoumission.objects.create(
            type_formulaire="vague1", kobo_submission_id="1", statut="nouveau",
            donnees_brutes={"enqueteur": "dgfp1", "selection/id_beneficiaire": self.benef_dgfp1.pk},
        )
        soumission.delete()
        self._connecter("dgfp1")
        reponse = self.client.get(reverse("portail_enqueteurs:nouvelle_fiche"))
        self.assertContains(reponse, "Amina")

    def _attendre_sync_arriere_plan(self):
        """La synchronisation Kobo est lancée dans un fil nommé en arrière-plan
        (pour ne pas ralentir la réponse) : on l'attend ici pour pouvoir
        vérifier son appel de façon déterministe."""
        for t in threading.enumerate():
            if t.name == "sync-vague1-arriere-plan":
                t.join(timeout=5)

    def test_la_soumission_est_envoyee_avec_lidentifiant_de_la_session_pas_celui_du_formulaire(self):
        self._connecter("dgfp1")
        with mock.patch("apps.portail_enqueteurs.views.soumettre_vague1") as soumettre, \
                mock.patch("apps.portail_enqueteurs.views.sync_form") as sync:
            reponse = self.client.post(reverse("portail_enqueteurs:nouvelle_fiche"), {
                "beneficiaire": self.benef_dgfp1.pk,
                "canal": "telephone", "date_contact": "2026-12-15", "issue_contact": "joint",
                "consentement": "oui", "situation": "emploi", "secteur": "commerce",
                "entreprise": "Boutique Ali", "lien_formation": "direct", "delai_emploi": "moins_1",
                "utilite_formation": "beaucoup", "recommande": "oui", "accord_rappel": "oui",
                "satisf_globale": "5", "satisf_contenu_qualite": "5", "satisf_formateurs": "5",
                # Tentative d'injection : ce champ n'existe pas dans le formulaire,
                # il ne doit avoir strictement aucun effet sur l'appel à Kobo.
                "enqueteur": "inap1",
            })
            self._attendre_sync_arriere_plan()
        self.assertRedirects(reponse, reverse("portail_enqueteurs:nouvelle_fiche"))
        soumettre.assert_called_once()
        identifiant_envoye = soumettre.call_args.args[0]
        self.assertEqual(identifiant_envoye, "dgfp1")
        # La fiche doit apparaître dans l'écran de validation sans attendre un
        # clic manuel sur "Actualiser depuis Kobo".
        sync.assert_called_once_with("vague1")

    def test_echec_de_la_synchronisation_immediate_n_empeche_pas_le_succes(self):
        self._connecter("dgfp1")
        with mock.patch("apps.portail_enqueteurs.views.soumettre_vague1"), \
                mock.patch("apps.portail_enqueteurs.views.sync_form", side_effect=RuntimeError("Kobo indisponible")):
            reponse = self.client.post(reverse("portail_enqueteurs:nouvelle_fiche"), {
                "beneficiaire": self.benef_dgfp1.pk,
                "canal": "telephone", "date_contact": "2026-12-15", "issue_contact": "injoignable",
            })
            self._attendre_sync_arriere_plan()
        self.assertRedirects(reponse, reverse("portail_enqueteurs:nouvelle_fiche"))

    def test_impossible_de_soumettre_pour_un_beneficiaire_dun_autre_enqueteur(self):
        self._connecter("dgfp1")
        with mock.patch("apps.portail_enqueteurs.views.soumettre_vague1") as soumettre:
            reponse = self.client.post(reverse("portail_enqueteurs:nouvelle_fiche"), {
                "beneficiaire": self.benef_inap1.pk,  # pas le sien
                "canal": "telephone", "date_contact": "2026-12-15", "issue_contact": "injoignable",
            })
        self.assertEqual(reponse.status_code, 200)  # ré-affiche le formulaire, erreur de validation
        soumettre.assert_not_called()


class RappelBeneficiaireTests(TestCase):
    """Le panneau de rappel (infos du bénéficiaire affichées à la sélection,
    comme dans Kobo) passe par ce point JSON - doit rester aussi strictement
    scopé par enquêteur que le formulaire lui-même."""

    def setUp(self):
        self.institution = Institution.objects.create(libelle="DGFP", type="dgfp", region="djibouti")
        self.benef_dgfp1 = Beneficiaire.objects.create(
            nom="Ali", prenom="Amina", region="djibouti", institution=self.institution,
            telephone="77000000", enqueteur_vague1="dgfp1",
        )
        self.benef_inap1 = Beneficiaire.objects.create(
            nom="Awaleh", prenom="Houssein", region="djibouti", institution=self.institution,
            enqueteur_vague1="inap1",
        )

    def _connecter(self, identifiant):
        session = self.client.session
        session[CLE_SESSION] = identifiant
        session.save()

    def test_rappel_pour_son_propre_beneficiaire(self):
        self._connecter("dgfp1")
        reponse = self.client.get(reverse("portail_enqueteurs:rappel_beneficiaire", args=[self.benef_dgfp1.pk]))
        self.assertEqual(reponse.status_code, 200)
        donnees = reponse.json()
        self.assertEqual(donnees["institution"], "DGFP")
        self.assertEqual(donnees["telephone"], "77000000")

    def test_rappel_refuse_pour_le_beneficiaire_dun_autre_enqueteur(self):
        self._connecter("dgfp1")
        reponse = self.client.get(reverse("portail_enqueteurs:rappel_beneficiaire", args=[self.benef_inap1.pk]))
        self.assertEqual(reponse.status_code, 404)

    def test_rappel_refuse_si_pas_connecte(self):
        reponse = self.client.get(reverse("portail_enqueteurs:rappel_beneficiaire", args=[self.benef_dgfp1.pk]))
        self.assertEqual(reponse.status_code, 401)


class FicheSuiviVague1FormTests(TestCase):
    """Les questions réfugié/handicap du questionnaire vague 1 (décembre 2026) ne
    confirment un profil déjà connu que pour les personnes concernées : `clean()`
    doit reproduire exactement les conditions `relevant`/`required` du XLSForm
    (Dernier kobo+repartionenqueteur/PDCED-Skills_kobo-enquete-terrain_14-12-26.xlsx)."""

    def setUp(self):
        self.institution = Institution.objects.create(libelle="DGFP", type="dgfp", region="djibouti")
        self.beneficiaire = Beneficiaire.objects.create(
            nom="Ali", prenom="Amina", region="djibouti", institution=self.institution,
            enqueteur_vague1="dgfp1",
        )
        self.base = {
            "beneficiaire": self.beneficiaire.pk,
            "canal": "telephone", "date_contact": "2026-12-15", "issue_contact": "joint",
            "consentement": "oui", "situation": "inactif", "deja_emploi": "non",
            "utilite_formation": "beaucoup", "recommande": "oui", "accord_rappel": "oui",
            "satisf_globale": "5", "satisf_contenu_qualite": "5", "satisf_formateurs": "5",
        }

    def _form(self, **overrides):
        donnees = {**self.base, **overrides}
        return FicheSuiviVague1Form(donnees, identifiant_enqueteur="dgfp1")

    def test_consentement_obligatoire_si_joint(self):
        form = self._form(consentement="")
        self.assertFalse(form.is_valid())
        self.assertIn("consentement", form.errors)

    def test_refus_de_consentement_rend_les_questions_suivantes_sans_objet(self):
        form = self._form(
            consentement="non", situation="", deja_emploi="",
            utilite_formation="", recommande="", accord_rappel="",
        )
        self.assertTrue(form.is_valid(), form.errors)

    def test_secteur_et_entreprise_obligatoires_si_en_emploi(self):
        form = self._form(situation="emploi")
        self.assertFalse(form.is_valid())
        self.assertIn("secteur", form.errors)
        self.assertIn("entreprise", form.errors)
        self.assertIn("lien_formation", form.errors)
        self.assertIn("delai_emploi", form.errors)

    def test_formulaire_valide_si_toutes_les_questions_pertinentes_repondues(self):
        form = self._form(
            situation="emploi", secteur="commerce", entreprise="Boutique Ali",
            lien_formation="direct", delai_emploi="moins_1",
        )
        self.assertTrue(form.is_valid(), form.errors)

    def test_deja_emploi_obligatoire_si_en_recherche(self):
        form = self._form(situation="recherche", deja_emploi="")
        self.assertFalse(form.is_valid())
        self.assertIn("deja_emploi", form.errors)

    def test_refugie_non_exige_si_le_profil_ne_lindique_pas(self):
        form = self._form()
        self.assertTrue(form.is_valid(), form.errors)

    def test_refugie_exige_si_le_profil_lindique(self):
        self.beneficiaire.est_refugie = True
        self.beneficiaire.save(update_fields=["est_refugie"])
        form = self._form()
        self.assertFalse(form.is_valid())
        self.assertIn("refugie", form.errors)

    def test_camp_obligatoire_si_refugie_confirme(self):
        self.beneficiaire.est_refugie = True
        self.beneficiaire.save(update_fields=["est_refugie"])
        form = self._form(refugie="oui")
        self.assertFalse(form.is_valid())
        self.assertIn("camp", form.errors)

    def test_type_handicap_obligatoire_si_handicap_confirme(self):
        self.beneficiaire.situation_handicap = True
        self.beneficiaire.save(update_fields=["situation_handicap"])
        form = self._form(handicap="oui")
        self.assertFalse(form.is_valid())
        self.assertIn("type_handicap", form.errors)

    def test_module_satisfaction_obligatoire_si_joint_et_consentement(self):
        form = self._form(satisf_globale="", satisf_contenu_qualite="", satisf_formateurs="")
        self.assertFalse(form.is_valid())
        self.assertIn("satisf_globale", form.errors)
        self.assertIn("satisf_contenu_qualite", form.errors)
        self.assertIn("satisf_formateurs", form.errors)

    def test_module_satisfaction_pose_quelle_que_soit_la_situation(self):
        # "inactif" (situation de self.base) n'est pas une situation d'emploi :
        # le module satisfaction doit tout de même être exigé.
        form = self._form()
        self.assertTrue(form.is_valid(), form.errors)

    def test_etudes_nest_plus_une_option_de_situation(self):
        form = self._form(situation="etudes")
        self.assertFalse(form.is_valid())
        self.assertIn("situation", form.errors)
