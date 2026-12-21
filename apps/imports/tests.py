import csv
from datetime import date
from io import BytesIO, StringIO
from pathlib import Path
from unittest import mock

import openpyxl
from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import OperationalError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.beneficiaires.models import Beneficiaire
from apps.certifications.models import Certification
from apps.comptes.models import Profile
from apps.formations.models import Formation
from apps.referentiels.models import Institution

from .models import KoboSoumission, SuppressionSoumission
from .services import (
    activite_enqueteurs,
    detail_soumissions_vague1,
    detail_suppressions_vague1,
    ids_beneficiaires_deja_enquetes,
    traiter_soumission,
)

FICHIERS_KOBO = ["suivi_et_satisfaction.xlsx", "satisfaction_institution.xlsx"]


class ExportKoboChoicesTests(TestCase):
    def setUp(self):
        self.institution = Institution.objects.create(libelle="DGFP", type="dgfp", region="djibouti")
        self.beneficiaire = Beneficiaire.objects.create(
            nom="Ali", prenom="Amina", sexe="F", date_naissance=date(1999, 3, 1),
            region="djibouti", institution=self.institution, telephone="77000000",
        )
        Formation.objects.create(
            beneficiaire=self.beneficiaire, domaine="Informatique",
            date_debut=date(2026, 1, 1), date_fin=date(2026, 6, 30),
        )

    def test_ecrit_les_csv_avec_le_bon_format(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            with override_settings(BASE_DIR=Path(tmp)):
                call_command("export_kobo_choices", stdout=StringIO())
                dossier = Path(tmp) / "kobo_forms" / "media"
                for nom in ("beneficiaires.csv", "institutions.csv"):
                    self.assertTrue((dossier / nom).exists(), f"{nom} devrait exister")

                with open(dossier / "beneficiaires.csv", encoding="utf-8") as f:
                    lignes = list(csv.DictReader(f))
                self.assertEqual(lignes[0]["name"], "B-2026-0001")
                self.assertIn("Ali", lignes[0]["label"])
                self.assertEqual(lignes[0]["nom_prenom"], "Amina Ali")
                self.assertEqual(lignes[0]["institution"], "DGFP")
                self.assertEqual(lignes[0]["date_fin_formation"], "2026-06-30")
                self.assertEqual(lignes[0]["domaine_formation"], "Informatique")
                self.assertEqual(lignes[0]["telephone"], "77000000")

                with open(dossier / "institutions.csv", encoding="utf-8") as f:
                    lignes = list(csv.DictReader(f))
                self.assertEqual(lignes[0]["name"], str(self.institution.pk))
                self.assertEqual(lignes[0]["label"], "DGFP")

    def test_liste_tous_les_domaines_d_un_beneficiaire_ayant_plusieurs_formations(self):
        Formation.objects.create(
            beneficiaire=self.beneficiaire, domaine="Couture",
            date_debut=date(2026, 7, 1), date_fin=date(2026, 9, 30),
        )
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            with override_settings(BASE_DIR=Path(tmp)):
                call_command("export_kobo_choices", stdout=StringIO())
                dossier = Path(tmp) / "kobo_forms" / "media"
                with open(dossier / "beneficiaires.csv", encoding="utf-8") as f:
                    lignes = list(csv.DictReader(f))
                self.assertEqual(lignes[0]["domaine_formation"], "Couture, Informatique")
                self.assertEqual(lignes[0]["date_fin_formation"], "2026-09-30")


class GenerateKoboXlsformsTests(TestCase):
    def test_genere_les_formulaires_valides(self):
        import tempfile
        from openpyxl import load_workbook

        with tempfile.TemporaryDirectory() as tmp:
            with override_settings(BASE_DIR=Path(tmp)):
                call_command("generate_kobo_xlsforms", stdout=StringIO())
                dossier = Path(tmp) / "kobo_forms"
                for nom in FICHIERS_KOBO:
                    chemin = dossier / nom
                    self.assertTrue(chemin.exists(), f"{nom} devrait exister")
                    classeur = load_workbook(chemin)
                    self.assertEqual(set(classeur.sheetnames), {"survey", "choices", "settings"})
                    noms_champs = [row[1].value for row in classeur["survey"].iter_rows(min_row=2) if row[1].value]
                    self.assertIn("id_beneficiaire" if "institution" not in nom else "institution", noms_champs)

    def test_pyxform_accepte_les_formulaires_generes(self):
        """Le meme moteur de validation que celui utilise par KoboToolbox a l'import."""
        import tempfile

        from pyxform.xls2xform import xls2xform_convert

        with tempfile.TemporaryDirectory() as tmp:
            with override_settings(BASE_DIR=Path(tmp)):
                call_command("generate_kobo_xlsforms", stdout=StringIO())
                dossier = Path(tmp) / "kobo_forms"
                for nom in FICHIERS_KOBO:
                    resultat = xls2xform_convert(str(dossier / nom), str(dossier / (nom + ".xml")), validate=False)
                    self.assertEqual(resultat, [], f"{nom} : avertissements pyxform inattendus")


class TraiterSoumissionTests(TestCase):
    """La logique d'intégration/retraitement partagée par la synchro automatique
    et le bouton « Réessayer » de la page de contrôle."""

    def setUp(self):
        institution = Institution.objects.create(libelle="DGFP", type="dgfp", region="djibouti")
        self.beneficiaire = Beneficiaire.objects.create(
            nom="Ali", prenom="Amina", sexe="F", date_naissance=date(1999, 3, 1),
            region="djibouti", institution=institution,
        )

    def test_reessai_reussi_efface_le_message_d_erreur_precedent(self):
        soumission = KoboSoumission.objects.create(
            type_formulaire="suivi", kobo_submission_id="1", statut="erreur",
            erreur="Bénéficiaire introuvable : B-0000",
            donnees_brutes={
                "selection/id_beneficiaire": self.beneficiaire.pk,
                "selection/date_contact": "2026-01-01",
                "issue_contact": "injoignable",
                "module_suivi/vague": "m3",
            },
        )
        reussite = traiter_soumission(soumission)
        soumission.refresh_from_db()
        self.assertTrue(reussite)
        self.assertEqual(soumission.statut, "integre")
        self.assertEqual(soumission.erreur, "")

    def test_echec_enregistre_le_message_d_erreur(self):
        soumission = KoboSoumission.objects.create(
            type_formulaire="suivi", kobo_submission_id="2", statut="nouveau",
            donnees_brutes={
                "selection/id_beneficiaire": "B-INCONNU", "module_suivi/vague": "m3",
                "issue_contact": "injoignable",
            },
        )
        reussite = traiter_soumission(soumission)
        soumission.refresh_from_db()
        self.assertFalse(reussite)
        self.assertEqual(soumission.statut, "erreur")
        self.assertIn("B-INCONNU", soumission.erreur)

    def test_soumission_avec_module_satisfaction_cree_aussi_une_satisfaction(self):
        from apps.satisfactions.models import Satisfaction

        soumission = KoboSoumission.objects.create(
            type_formulaire="suivi", kobo_submission_id="3", statut="nouveau",
            donnees_brutes={
                "selection/id_beneficiaire": self.beneficiaire.pk,
                "selection/date_contact": "2026-12-01",
                "issue_contact": "joint",
                "module_suivi/vague": "m3",
                "module_suivi/situation": "inactif",
                "bascule/faire_satisfaction": "oui",
                "bascule/note_formation": 4, "bascule/note_formateurs": 5, "bascule/note_contenus": 4,
                "bascule/note_equipements": 4, "bascule/note_conditions": 5,
                "bascule/employabilite": "tout_a_fait", "bascule/recommande": "oui",
            },
        )
        reussite = traiter_soumission(soumission)
        self.assertTrue(reussite)
        satisfaction = Satisfaction.objects.get(beneficiaire=self.beneficiaire)
        # Pas de question "cycle"/"vague" separee pour la satisfaction : elle reprend
        # la vague deja repondue dans module_suivi (cf. apps.imports.services._integrer_suivi).
        self.assertEqual(satisfaction.vague, "m3")
        self.assertEqual(satisfaction.note_accueil, 5)
        self.assertTrue(satisfaction.recommande)

    def test_soumission_met_a_jour_le_profil_refugie_et_handicap(self):
        soumission = KoboSoumission.objects.create(
            type_formulaire="suivi", kobo_submission_id="4", statut="nouveau",
            donnees_brutes={
                "selection/id_beneficiaire": self.beneficiaire.pk,
                "selection/date_contact": "2026-12-01",
                "issue_contact": "joint",
                "module_suivi/vague": "m3",
                "module_suivi/situation": "inactif",
                "module_suivi/refugie": "oui",
                "module_suivi/pays_origine": "somalie",
                "module_suivi/handicap": "oui",
                "module_suivi/type_handicap": "moteur",
            },
        )
        reussite = traiter_soumission(soumission)
        self.assertTrue(reussite)
        self.beneficiaire.refresh_from_db()
        self.assertTrue(self.beneficiaire.est_refugie)
        self.assertEqual(self.beneficiaire.pays_origine, "somalie")
        self.assertTrue(self.beneficiaire.situation_handicap)
        self.assertEqual(self.beneficiaire.type_handicap, "moteur")

    def test_soumission_sans_reponse_refugie_handicap_necrase_pas_le_profil(self):
        self.beneficiaire.est_refugie = True
        self.beneficiaire.pays_origine = "yemen"
        self.beneficiaire.save(update_fields=["est_refugie", "pays_origine"])
        soumission = KoboSoumission.objects.create(
            type_formulaire="suivi", kobo_submission_id="5", statut="nouveau",
            donnees_brutes={
                "selection/id_beneficiaire": self.beneficiaire.pk,
                "selection/date_contact": "2026-12-01",
                "issue_contact": "joint",
                "module_suivi/vague": "m3",
                "module_suivi/situation": "inactif",
            },
        )
        reussite = traiter_soumission(soumission)
        self.assertTrue(reussite)
        self.beneficiaire.refresh_from_db()
        self.assertTrue(self.beneficiaire.est_refugie)
        self.assertEqual(self.beneficiaire.pays_origine, "yemen")

    def test_soumission_stage_cree_une_insertion_avec_les_details(self):
        from apps.insertions.models import Insertion

        soumission = KoboSoumission.objects.create(
            type_formulaire="suivi", kobo_submission_id="6", statut="nouveau",
            donnees_brutes={
                "selection/id_beneficiaire": self.beneficiaire.pk,
                "selection/date_contact": "2026-12-01",
                "issue_contact": "joint",
                "module_suivi/vague": "m3",
                "module_suivi/situation": "stage",
                "module_suivi/secteur": "commerce",
                "module_suivi/date_debut_activite": "2026-11-01",
                "module_suivi/lien_formation": "direct",
                "module_suivi/structure_accueil": "Ministère du Travail",
                "module_suivi/nom_encadrant": "Fatouma Ali",
                "module_suivi/date_fin_stage": "2027-02-01",
            },
        )
        reussite = traiter_soumission(soumission)
        self.assertTrue(reussite)
        insertion = Insertion.objects.get(beneficiaire=self.beneficiaire, situation_prof="stage")
        self.assertEqual(insertion.structure_accueil, "Ministère du Travail")
        self.assertEqual(insertion.nom_encadrant, "Fatouma Ali")
        self.assertEqual(insertion.date_fin_stage, date(2027, 2, 1))


class SoumissionListViewTests(TestCase):
    def setUp(self):
        self.validateur = User.objects.create_user(username="validateur_test", password="motdepasse123")
        Profile.objects.filter(user=self.validateur).update(role="validateur")
        self.consultation = User.objects.create_user(username="consultation_test", password="motdepasse123")
        Profile.objects.filter(user=self.consultation).update(role="consultation")
        KoboSoumission.objects.create(
            type_formulaire="suivi", kobo_submission_id="1", statut="erreur",
            erreur="Bénéficiaire introuvable", donnees_brutes={},
        )
        KoboSoumission.objects.create(type_formulaire="suivi", kobo_submission_id="2", statut="integre", donnees_brutes={})

    def test_role_consultation_refuse(self):
        self.client.force_login(self.consultation)
        response = self.client.get(reverse("imports:liste"))
        self.assertEqual(response.status_code, 403)

    def test_role_validateur_voit_la_liste_et_les_compteurs(self):
        self.client.force_login(self.validateur)
        response = self.client.get(reverse("imports:liste"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["nb_total"], 2)
        self.assertEqual(response.context["nb_erreur"], 1)
        self.assertEqual(response.context["nb_integre"], 1)

    def test_filtre_par_statut(self):
        self.client.force_login(self.validateur)
        response = self.client.get(reverse("imports:liste"), {"statut": "erreur"})
        soumissions = list(response.context["soumissions"])
        self.assertEqual(len(soumissions), 1)
        self.assertEqual(soumissions[0].kobo_submission_id, "1")


class SoumissionActionsViewTests(TestCase):
    def setUp(self):
        self.validateur = User.objects.create_user(username="validateur_test2", password="motdepasse123")
        Profile.objects.filter(user=self.validateur).update(role="validateur")
        institution = Institution.objects.create(libelle="DGFP", type="dgfp", region="djibouti")
        self.beneficiaire = Beneficiaire.objects.create(
            nom="Ali", prenom="Amina", sexe="F", date_naissance=date(1999, 3, 1),
            region="djibouti", institution=institution,
        )

    def test_reessayer_integre_une_soumission_desormais_valide(self):
        soumission = KoboSoumission.objects.create(
            type_formulaire="suivi", kobo_submission_id="1", statut="erreur", erreur="Bénéficiaire introuvable",
            donnees_brutes={
                "selection/id_beneficiaire": self.beneficiaire.pk,
                "selection/date_contact": "2026-01-01",
                "issue_contact": "injoignable",
                "module_suivi/vague": "m3",
            },
        )
        self.client.force_login(self.validateur)
        response = self.client.post(reverse("imports:reessayer", args=[soumission.pk]))
        self.assertRedirects(response, reverse("imports:detail", args=[soumission.pk]))
        soumission.refresh_from_db()
        self.assertEqual(soumission.statut, "integre")

    def test_marquer_doublon_ecarte_la_soumission(self):
        soumission = KoboSoumission.objects.create(
            type_formulaire="suivi", kobo_submission_id="1", statut="erreur", donnees_brutes={},
        )
        self.client.force_login(self.validateur)
        response = self.client.post(reverse("imports:marquer_doublon", args=[soumission.pk]))
        self.assertRedirects(response, reverse("imports:liste"))
        soumission.refresh_from_db()
        self.assertEqual(soumission.statut, "doublon")

    @mock.patch("apps.imports.views.supprimer_soumission_kobo")
    def test_supprimer_journalise_la_suppression_pour_l_activite_enqueteur(self, _supprimer_kobo):
        soumission = KoboSoumission.objects.create(
            type_formulaire="vague1", kobo_submission_id="42", statut="nouveau",
            donnees_brutes={"enqueteur": "dgfp1", "selection/id_beneficiaire": self.beneficiaire.pk},
        )
        self.client.force_login(self.validateur)
        response = self.client.post(reverse("imports:supprimer", args=[soumission.pk]))
        self.assertRedirects(response, reverse("imports:liste"))
        self.assertFalse(KoboSoumission.objects.filter(pk=soumission.pk).exists())
        trace = SuppressionSoumission.objects.get(kobo_submission_id="42")
        self.assertEqual(trace.enqueteur, "dgfp1")
        self.assertEqual(trace.type_formulaire, "vague1")
        self.assertEqual(trace.supprime_par, self.validateur)


class ActiviteEnqueteurTests(TestCase):
    """Rubrique "Activité enquêteurs" (tableau, export Excel) et le masquage, côté
    portail enquêteur, des bénéficiaires déjà enquêtés - les deux s'appuient sur
    la même logique (apps.imports.services.ids_beneficiaires_deja_enquetes)."""

    def setUp(self):
        self.validateur = User.objects.create_user(username="validateur_activite", password="motdepasse123")
        Profile.objects.filter(user=self.validateur).update(role="validateur")
        self.institution = Institution.objects.create(libelle="DGFP", type="dgfp", region="djibouti")
        self.benef_fait = Beneficiaire.objects.create(
            nom="Ali", prenom="Amina", region="djibouti", institution=self.institution,
            enqueteur_vague1="dgfp1",
        )
        self.benef_restant = Beneficiaire.objects.create(
            nom="Awaleh", prenom="Houssein", region="djibouti", institution=self.institution,
            enqueteur_vague1="dgfp1",
        )
        KoboSoumission.objects.create(
            type_formulaire="vague1", kobo_submission_id="1", statut="integre",
            donnees_brutes={
                "enqueteur": "dgfp1", "selection/id_beneficiaire": self.benef_fait.pk, "issue_contact": "joint",
            },
            traite_le=timezone.now(), traite_par=self.validateur,
        )
        KoboSoumission.objects.create(
            type_formulaire="vague1", kobo_submission_id="2", statut="erreur",
            donnees_brutes={"enqueteur": "dgfp1", "selection/id_beneficiaire": "B-INCONNU", "issue_contact": "injoignable"},
            donnees_corrigees={"enqueteur": "dgfp1", "selection/id_beneficiaire": "B-INCONNU", "issue_contact": "injoignable"},
        )
        SuppressionSoumission.objects.create(type_formulaire="vague1", enqueteur="dgfp1", kobo_submission_id="99")

    def test_ids_beneficiaires_deja_enquetes(self):
        ids = set(ids_beneficiaires_deja_enquetes("dgfp1"))
        self.assertEqual(ids, {self.benef_fait.pk, "B-INCONNU"})

    def test_activite_enqueteurs_calcule_les_bons_chiffres(self):
        lignes = {ligne["enqueteur"]: ligne for ligne in activite_enqueteurs()}
        ligne = lignes["dgfp1"]
        self.assertEqual(ligne["total_soumis"], 2)
        self.assertEqual(ligne["validees"], 1)
        self.assertEqual(ligne["en_erreur"], 1)
        self.assertEqual(ligne["modifiees"], 1)
        self.assertEqual(ligne["supprimees"], 1)
        self.assertEqual(ligne["joints"], 1)
        self.assertEqual(ligne["injoignables"], 1)
        self.assertEqual(ligne["beneficiaires_assignes"], 2)
        self.assertEqual(ligne["beneficiaires_restants"], 1)

    def test_vue_html_affiche_le_tableau(self):
        self.client.force_login(self.validateur)
        response = self.client.get(reverse("imports:activite_enqueteurs"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "dgfp1")
        self.assertContains(response, "<td>1</td>")  # un des chiffres "restants"/"supprimées"

    def test_export_excel_contient_les_bonnes_colonnes_et_valeurs(self):
        self.client.force_login(self.validateur)
        response = self.client.get(reverse("imports:activite_enqueteurs_export"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        classeur = openpyxl.load_workbook(BytesIO(response.content))
        self.assertEqual(classeur.sheetnames, ["Résumé", "Détail des soumissions", "Suppressions"])

        feuille = classeur["Résumé"]
        entetes = [c.value for c in feuille[1]]
        self.assertEqual(entetes[0], "Enquêteur")
        ligne_dgfp1 = [c.value for c in feuille[2]]
        self.assertEqual(ligne_dgfp1[0], "dgfp1")
        self.assertEqual(ligne_dgfp1[1], 2)  # Soumissions
        self.assertEqual(ligne_dgfp1[-1], 1)  # Bénéficiaires restants

        detail = classeur["Détail des soumissions"]
        self.assertEqual([c.value for c in detail[1]][:3], ["Enquêteur", "Identifiant bénéficiaire", "Nom du bénéficiaire"])
        # Triée par enquêteur puis date décroissante : la plus récente (kobo_submission_id="2") d'abord.
        self.assertEqual(detail.cell(row=2, column=2).value, "B-INCONNU")
        self.assertEqual(detail.cell(row=3, column=2).value, self.benef_fait.pk)
        self.assertEqual(detail.cell(row=3, column=3).value, "Amina Ali")
        # Les dates ne doivent jamais être "aware" (openpyxl/Excel refusent les fuseaux horaires).
        self.assertIsNone(detail.cell(row=3, column=9).value.tzinfo)

        suppressions = classeur["Suppressions"]
        self.assertEqual(suppressions.cell(row=2, column=1).value, "dgfp1")
        self.assertEqual(suppressions.cell(row=2, column=2).value, "99")

    def test_detail_soumissions_vague1(self):
        lignes = detail_soumissions_vague1()
        self.assertEqual(len(lignes), 2)
        par_id_kobo = {l["beneficiaire_id"]: l for l in lignes}
        ligne_fait = par_id_kobo[self.benef_fait.pk]
        self.assertEqual(ligne_fait["beneficiaire_nom"], "Amina Ali")
        self.assertEqual(ligne_fait["statut_code"], "integre")
        self.assertEqual(ligne_fait["corrigee"], "Non")
        self.assertEqual(ligne_fait["traite_par"], "validateur_activite")
        ligne_inconnu = par_id_kobo["B-INCONNU"]
        self.assertEqual(ligne_inconnu["beneficiaire_nom"], "")
        self.assertEqual(ligne_inconnu["corrigee"], "Oui")

    def test_detail_suppressions_vague1(self):
        lignes = detail_suppressions_vague1()
        self.assertEqual(len(lignes), 1)
        self.assertEqual(lignes[0]["enqueteur"], "dgfp1")
        self.assertEqual(lignes[0]["kobo_submission_id"], "99")

    def test_vue_html_filtree_par_enqueteur_affiche_le_detail(self):
        self.client.force_login(self.validateur)
        response = self.client.get(reverse("imports:activite_enqueteurs"), {"enqueteur": "dgfp1"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["detail_soumissions"]), 2)
        self.assertEqual(len(response.context["detail_suppressions"]), 1)
        self.assertContains(response, "Soumissions de dgfp1")
        self.assertContains(response, "Amina Ali")

    def test_vue_html_sans_filtre_ne_montre_pas_le_detail(self):
        self.client.force_login(self.validateur)
        response = self.client.get(reverse("imports:activite_enqueteurs"))
        self.assertNotIn("detail_soumissions", response.context)


def _classeur_liste_brute(tmp_path, lignes_beneficiaires, lignes_formations):
    """Construit un fichier au format institutionnel "brut" (ex. export INAP) :
    "<INSTITUTION>_beneficiaires_et_formations.xlsx" - nom/prénom déjà séparés,
    colonnes Réfugié/Handicapé, statut par formation."""
    classeur = openpyxl.Workbook()
    feuille_b = classeur.active
    feuille_b.title = "beneficiaires"
    feuille_b.append([
        "ID_Beneficaire", "Nom", "Prénom", "Sexe", "Date de naissance", "Âge",
        "Région", "Quartier", "Niveau d'étude", "Institution", "Téléphone", "Statut",
        "Réfugié", "Handicapé",
    ])
    for ligne in lignes_beneficiaires:
        feuille_b.append(ligne)
    feuille_f = classeur.create_sheet("formations")
    feuille_f.append(["ID_Formation", "ID_Beneficaire", "Domaine", "Centre", "Cohorte", "Début", "Fin", "Statut"])
    for ligne in lignes_formations:
        feuille_f.append(ligne)
    chemin = tmp_path / "liste_brute.xlsx"
    classeur.save(chemin)
    return str(chemin)


def _classeur_liste_nominative(tmp_path, lignes_beneficiaires, lignes_formations, lignes_certificats=None):
    """Construit un fichier au format "PDCED-Skills_<INSTITUTION>-liste-nominative.xlsx"
    (mêmes colonnes, mêmes dates en texte que les vraies listes institutionnelles)."""
    classeur = openpyxl.Workbook()
    feuille_b = classeur.active
    feuille_b.title = "beneficiaires"
    feuille_b.append([
        "id_beneficiaire", "nom_complet", "sexe", "date_naissance", "age_declare",
        "quartier", "region", "niveau_etude", "telephone_1", "id_institution", "statut",
    ])
    for ligne in lignes_beneficiaires:
        feuille_b.append(ligne)
    feuille_f = classeur.create_sheet("formations")
    feuille_f.append(["id_formation", "id_beneficiaire", "filiere", "centre", "date_debut", "date_fin"])
    for ligne in lignes_formations:
        feuille_f.append(ligne)
    if lignes_certificats is not None:
        feuille_c = classeur.create_sheet("Certificat")
        feuille_c.append(["id_certificat", "id_beneficiaire", "filiere", "centre", "date_certificat"])
        for ligne in lignes_certificats:
            feuille_c.append(ligne)
    chemin = tmp_path / "liste.xlsx"
    classeur.save(chemin)
    return str(chemin)


class ImportBeneficiairesExcelTests(TestCase):
    """Cette commande a causé un incident réel : l'import de la liste DGFP a réassigné
    un bénéficiaire ANEFIP à cause d'un homonyme (même nom, même date de naissance,
    aucune date de naissance dans d'autres cas). Ces tests couvrent précisément ce qui
    a été corrigé pour que ça ne se reproduise pas."""

    def setUp(self):
        self.anefip = Institution.objects.create(libelle="ANEFIP", type="anefip", region="djibouti")
        self.dgfp = Institution.objects.create(libelle="DGFP", type="dgfp", region="djibouti")

    def test_import_cree_les_beneficiaires_et_formations(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            fichier = _classeur_liste_nominative(
                Path(tmp),
                [("X-0001", "AMINA ALI ROBLEH", "F", "1999-03-01", 27, "Balbala", "Djibouti", "BAC", 77000000, "ANEFIP", "formé")],
                [("F-0001", "X-0001", "Informatique", "Centre A", "2026-01-10", "2026-06-10")],
            )
            call_command("import_beneficiaires_excel", fichier, stdout=StringIO())
        b = Beneficiaire.objects.get(institution=self.anefip)
        self.assertEqual((b.nom, b.prenom), ("ALI ROBLEH", "AMINA"))
        self.assertEqual(b.sexe, "F")
        formation = Formation.objects.get(beneficiaire=b)
        self.assertEqual(formation.statut_formation, "achevee")

    def test_champs_manquants_ne_font_pas_planter_limport(self):
        # Régression : une liste nominative réelle contenait des formations sans filière
        # (colonne "filiere" vide, un centre donné) - Formation.domaine ne peut alors plus
        # être obligatoire, sous peine de faire planter tout l'import en cours de route.
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            fichier = _classeur_liste_nominative(
                Path(tmp),
                [("X-0001", "IDRISS ROBLEH", None, None, None, None, "Djibouti", None, None, "DGFP", "en cours")],
                [("F-0001", "X-0001", None, "Centre B", None, None)],
            )
            call_command("import_beneficiaires_excel", fichier, stdout=StringIO())
        b = Beneficiaire.objects.get(institution=self.dgfp)
        self.assertEqual(b.sexe, "")
        self.assertIsNone(b.date_naissance)
        formation = Formation.objects.get(beneficiaire=b)
        self.assertIsNone(formation.date_debut)
        self.assertEqual(formation.domaine, "")

    def test_un_homonyme_dans_une_autre_institution_nest_pas_confondu(self):
        # Régression exacte de l'incident : un bénéficiaire ANEFIP existant ne doit
        # jamais être réassigné à une autre institution à cause d'un homonyme (même nom,
        # même date de naissance) rencontré dans le fichier importé.
        Beneficiaire.objects.create(
            nom="Ahmed", prenom="Mohamed", sexe="M", date_naissance=date(1996, 11, 17),
            region="djibouti", institution=self.anefip,
        )
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            fichier = _classeur_liste_nominative(
                Path(tmp),
                [("X-0001", "MOHAMED AHMED", "M", "1996-11-17", 30, None, "Djibouti", None, 77000001, "DGFP", "formé")],
                [],
            )
            call_command("import_beneficiaires_excel", fichier, stdout=StringIO())
        self.assertEqual(Beneficiaire.objects.filter(institution=self.anefip).count(), 1)
        self.assertEqual(Beneficiaire.objects.filter(institution=self.dgfp).count(), 1)

    def test_importe_les_certificats_de_la_feuille_optionnelle(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            fichier = _classeur_liste_nominative(
                Path(tmp),
                [("X-0001", "AMINA ALI ROBLEH", "F", "1999-03-01", 27, "Balbala", "Djibouti", "BAC", 77000000, "ANEFIP", "formé")],
                [("F-0001", "X-0001", "Agent de securite", "Centre A", "2025-01-10", "2025-06-10")],
                [("AC-0001", "X-0001", "Agent de securite", "Centre A", "2025-09-17")],
            )
            call_command("import_beneficiaires_excel", fichier, stdout=StringIO())
        b = Beneficiaire.objects.get(institution=self.anefip)
        certificat = Certification.objects.get(beneficiaire=b)
        self.assertEqual(certificat.type_certificat, "Agent de securite")
        self.assertEqual(certificat.date_certification, date(2025, 9, 17))

    def test_fichier_sans_feuille_certificat_nimporte_rien_et_ne_plante_pas(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            fichier = _classeur_liste_nominative(
                Path(tmp),
                [("X-0001", "AMINA ALI ROBLEH", "F", "1999-03-01", 27, "Balbala", "Djibouti", "BAC", 77000000, "ANEFIP", "formé")],
                [("F-0001", "X-0001", "Informatique", "Centre A", "2026-01-10", "2026-06-10")],
            )
            call_command("import_beneficiaires_excel", fichier, stdout=StringIO())
        self.assertEqual(Certification.objects.count(), 0)

    def test_certificat_sans_date_est_ignore_sans_planter(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            fichier = _classeur_liste_nominative(
                Path(tmp),
                [("X-0001", "AMINA ALI ROBLEH", "F", "1999-03-01", 27, "Balbala", "Djibouti", "BAC", 77000000, "ANEFIP", "formé")],
                [("F-0001", "X-0001", "Informatique", "Centre A", "2026-01-10", "2026-06-10")],
                [("AC-0001", "X-0001", "Informatique", "Centre A", None)],
            )
            call_command("import_beneficiaires_excel", fichier, stdout=StringIO())
        self.assertEqual(Certification.objects.count(), 0)

    def test_reimport_du_meme_fichier_ne_duplique_pas_les_certificats(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            fichier = _classeur_liste_nominative(
                Path(tmp),
                [("X-0001", "AMINA ALI ROBLEH", "F", "1999-03-01", 27, "Balbala", "Djibouti", "BAC", 77000000, "ANEFIP", "formé")],
                [("F-0001", "X-0001", "Agent de securite", "Centre A", "2025-01-10", "2025-06-10")],
                [("AC-0001", "X-0001", "Agent de securite", "Centre A", "2025-09-17")],
            )
            call_command("import_beneficiaires_excel", fichier, stdout=StringIO())
            call_command("import_beneficiaires_excel", fichier, stdout=StringIO())
        self.assertEqual(Certification.objects.count(), 1)

    def test_reprise_transparente_apres_une_coupure_reseau(self):
        # Le pooler Supabase coupe parfois une connexion en plein import (flake réseau
        # constaté en conditions réelles) : une seule ligne doit être rejouée, pas tout
        # l'import - et surtout pas en le relançant depuis le début (cf. l'autre incident :
        # ça duplique les bénéficiaires sans date de naissance connue).
        appels = {"n": 0}
        original_save = Beneficiaire.save

        def save_qui_echoue_une_fois(self, *args, **kwargs):
            appels["n"] += 1
            if appels["n"] == 1:
                raise OperationalError("server closed the connection unexpectedly")
            return original_save(self, *args, **kwargs)

        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            fichier = _classeur_liste_nominative(
                Path(tmp),
                [("X-0001", "AMINA ALI", "F", "1999-03-01", 27, None, "Djibouti", None, 77000000, "ANEFIP", "formé")],
                [],
            )
            with mock.patch("apps.beneficiaires.models.Beneficiaire.save", save_qui_echoue_une_fois), \
                 mock.patch("apps.imports.management.commands.import_beneficiaires_excel.time.sleep"), \
                 mock.patch("apps.imports.management.commands.import_beneficiaires_excel.connection.close"):
                # connection.close() n'est pas exercé pour de vrai : les TestCase de Django
                # isolent chaque test dans une transaction non validée, et fermer la vraie
                # connexion casserait ce mécanisme pour les tests suivants - seule la
                # logique de reprise (rejouer la ligne) nous intéresse ici.
                call_command("import_beneficiaires_excel", fichier, stdout=StringIO())
        self.assertEqual(Beneficiaire.objects.filter(institution=self.anefip).count(), 1)
        self.assertEqual(appels["n"], 2)


class ImportListeBruteExcelTests(TestCase):
    """Format institutionnel brut (ex. export INAP) : nom/prénom déjà séparés,
    colonnes Réfugié/Handicapé, et surtout un statut PAR FORMATION (achevee/
    en_cours/abandon/echec) - contrairement au format normalisé qui n'a qu'un
    statut global par bénéficiaire."""

    def setUp(self):
        self.inap = Institution.objects.create(libelle="INAP", type="inap", region="djibouti")
        self.anefip = Institution.objects.create(libelle="ANEFIP", type="anefip", region="djibouti")

    def test_import_separe_nom_prenom_et_renseigne_refugie_handicap(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            fichier = _classeur_liste_brute(
                Path(tmp),
                [("I-0001", "ALI AHMED", "ABADIR", "M", "2001-10-06", 25, "Djibouti", "Balbala",
                  "BAC", "INAP", 77595825, "formé", "Oui", "Non")],
                [("IF-0001", "I-0001", "HOTELLERIE", "Centre A", None, "2024-11-01", "2025-09-30", "achevee")],
            )
            call_command("import_liste_brute_excel", fichier, stdout=StringIO())
        b = Beneficiaire.objects.get(institution=self.inap)
        self.assertEqual((b.nom, b.prenom), ("ALI AHMED", "ABADIR"))
        self.assertTrue(b.est_refugie)
        self.assertFalse(b.situation_handicap)
        formation = Formation.objects.get(beneficiaire=b)
        self.assertEqual(formation.statut_formation, "achevee")

    def test_champs_manquants_ne_font_pas_planter_limport(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            fichier = _classeur_liste_brute(
                Path(tmp),
                [("I-0001", "IDRISS", "ROBLEH", None, None, None, None, None, None, "INAP", None, None, None, None)],
                [("IF-0001", "I-0001", None, "Centre B", None, None, None, "en_cours")],
            )
            call_command("import_liste_brute_excel", fichier, stdout=StringIO())
        b = Beneficiaire.objects.get(institution=self.inap)
        self.assertEqual(b.sexe, "")
        self.assertIsNone(b.date_naissance)
        self.assertFalse(b.est_refugie)
        self.assertFalse(b.situation_handicap)

    def test_statuts_par_formation_sont_normalises(self):
        # "echec" est un statut distinct d'"abandon" (une personne qui a fini la
        # formation mais raté l'évaluation n'a pas "abandonné") - cf. décision prise
        # avec l'utilisateur à l'import du fichier INAP réel (80 cas sur 1240).
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            fichier = _classeur_liste_brute(
                Path(tmp),
                [
                    ("I-0001", "NOM1", "P1", "M", None, None, "Djibouti", None, None, "INAP", None, None, "Non", "Non"),
                    ("I-0002", "NOM2", "P2", "M", None, None, "Djibouti", None, None, "INAP", None, None, "Non", "Non"),
                ],
                [
                    ("IF-0001", "I-0001", "A", "Centre A", None, "2026-01-01", None, "abandon"),
                    ("IF-0002", "I-0002", "B", "Centre B", None, "2026-01-01", None, "echec"),
                ],
            )
            call_command("import_liste_brute_excel", fichier, stdout=StringIO())
        self.assertEqual(Formation.objects.get(domaine="A").statut_formation, "abandonnee")
        self.assertEqual(Formation.objects.get(domaine="B").statut_formation, "echec")

    def test_un_homonyme_dans_une_autre_institution_nest_pas_confondu(self):
        Beneficiaire.objects.create(
            nom="Ahmed", prenom="Mohamed", sexe="M", date_naissance=date(1996, 11, 17),
            region="djibouti", institution=self.anefip,
        )
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            fichier = _classeur_liste_brute(
                Path(tmp),
                [("I-0001", "Ahmed", "Mohamed", "M", "1996-11-17", 30, "Djibouti", None, None,
                  "INAP", None, "formé", "Non", "Non")],
                [],
            )
            call_command("import_liste_brute_excel", fichier, stdout=StringIO())
        self.assertEqual(Beneficiaire.objects.filter(institution=self.anefip).count(), 1)
        self.assertEqual(Beneficiaire.objects.filter(institution=self.inap).count(), 1)
