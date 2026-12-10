from django.test import TestCase
from django.urls import reverse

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

    def test_accueil_affiche_le_lien_kobo_prerempli_avec_lidentifiant(self):
        session = self.client.session
        session[CLE_SESSION] = "dgfp1"
        session.save()
        reponse = self.client.get(reverse("portail_enqueteurs:accueil"))
        self.assertContains(reponse, "d[/data/enqueteur]=dgfp1")

    def test_deconnexion_efface_la_session(self):
        session = self.client.session
        session[CLE_SESSION] = "dgfp1"
        session.save()
        reponse = self.client.post(reverse("portail_enqueteurs:deconnexion"))
        self.assertRedirects(reponse, reverse("portail_enqueteurs:connexion"))
        self.assertNotIn(CLE_SESSION, self.client.session)
