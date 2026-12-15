from django.db import models

VAGUES = [("m3", "M+3"), ("m6", "M+6"), ("m12", "M+12")]

OUI_NON = [("oui", "Oui"), ("non", "Non")]

CANAUX_CONTACT = [
    ("telephone", "Appel téléphonique"),
    ("visite", "Visite"),
    ("structure", "Remontée de la structure de formation"),
]

ISSUES_CONTACT = [
    ("joint", "Joint"),
    ("injoignable", "Injoignable après trois tentatives"),
    ("numero_errone", "Numéro erroné"),
    ("refus", "Refus de répondre"),
]

SITUATIONS_ACTUELLES = [
    ("emploi", "En emploi salarié"),
    ("auto_emploi", "En auto-emploi"),
    ("stage", "Stage en emploi, après une formation du projet"),
    # Distinct de "stage" : placement direct en stage, sans formation du projet au
    # préalable (le stage tient lieu de formation) - cf. Beneficiaire.est_stagiaire.
    ("stage_formation", "Stage en formation, placement direct sans formation"),
    # "formation" (ancien code, formulaire "suivi") et "etudes" (nouveau code,
    # questionnaire vague 1 de décembre 2026) désignent la même situation - les
    # deux coexistent pour ne pas invalider les réponses déjà enregistrées sous
    # l'ancien code.
    ("formation", "Reparti en formation"),
    ("etudes", "En études ou en nouvelle formation"),
    ("recherche", "En recherche d'emploi"),
    ("inactif", "Sans emploi et ne cherche pas d'emploi"),
]

TYPES_CONTRAT = [
    ("CDI", "CDI"),
    ("CDD", "CDD"),
    ("journalier", "Travail journalier"),
    ("stage_convention", "Stage conventionné"),
]

TYPES_ACTIVITE = [
    ("commerce", "Commerce"),
    ("artisanat", "Artisanat"),
    ("services", "Services"),
    ("agriculture_peche", "Agriculture ou pêche"),
    ("autre", "Autre"),
]

SECTEURS = [
    ("transport", "Transport, logistique et manutention"),
    ("numerique", "Télécommunications, informatique et numérique"),
    ("hotellerie", "Hôtellerie et restauration"),
    ("btp", "Bâtiment et travaux publics"),
    ("energie", "Électricité, froid et énergie solaire"),
    ("mecanique", "Mécanique et réparation automobile"),
    ("securite", "Sécurité et gardiennage"),
    ("commerce", "Commerce"),
    ("administration", "Administration publique"),
    ("banque", "Banque, assurance et finance"),
    ("sante_education", "Santé ou éducation"),
    ("artisanat", "Artisanat et production"),
    # Anciens codes (formulaire "suivi", avant le questionnaire vague 1 de
    # décembre 2026) : conservés pour ne pas rendre illisibles les réponses déjà
    # enregistrées - "numerique" et "btp" sont leurs remplaçants côté vague 1.
    ("batiment", "Bâtiment et travaux publics (ancien code)"),
    ("telecom", "Télécommunications et numérique (ancien code)"),
    ("autre", "Autre secteur"),
]

TRANCHES_REVENU = [
    ("moins_30k", "< 30 000 DJF"),
    ("30_60k", "30 000 - 60 000 DJF"),
    ("60_100k", "60 000 - 100 000 DJF"),
    ("plus_100k", "> 100 000 DJF"),
    ("refus", "Ne souhaite pas répondre"),
]

LIENS_FORMATION = [
    ("direct", "Direct"),
    ("partiel", "Partiel"),
    ("aucun", "Aucun"),
]

DEMARCHES = [
    ("candidatures", "Envoi de candidatures"),
    ("anefip", "Inscription à l'ANEFIP"),
    ("reseau", "Mobilisation du réseau personnel"),
    ("creation", "Démarches de création d'activité"),
    ("aucune", "Aucune démarche"),
]

# Choix propres au questionnaire vague 1 (décembre 2026).
DELAIS_EMPLOI_VAGUE1 = [
    ("moins_1", "Moins d'un mois après la formation"),
    ("de_1_a_3", "Entre un et trois mois"),
    ("de_4_a_6", "Entre quatre et six mois"),
    ("plus_6", "Plus de six mois"),
    ("avant", "Déjà en emploi avant la formation"),
]
PROPOSITIONS_EMBAUCHE_VAGUE1 = [
    ("oui", "Oui"),
    ("non", "Non"),
    ("pas_encore", "Pas encore"),
]
UTILITES_FORMATION_VAGUE1 = [
    ("beaucoup", "Beaucoup"),
    ("un_peu", "Un peu"),
    ("pas_du_tout", "Pas du tout"),
]


class Suivi(models.Model):
    beneficiaire = models.ForeignKey(
        "beneficiaires.Beneficiaire", on_delete=models.CASCADE, related_name="suivis",
        verbose_name="Bénéficiaire",
    )
    vague = models.CharField("Vague de suivi", max_length=3, choices=VAGUES)
    date_suivi = models.DateField("Date du contact")
    canal = models.CharField("Canal du contact", max_length=20, choices=CANAUX_CONTACT, blank=True)
    enqueteur = models.CharField("Enquêteur", max_length=150, blank=True)

    issue_contact = models.CharField("Issue du contact", max_length=20, choices=ISSUES_CONTACT)

    # Renseigné uniquement si issue_contact == "joint"
    situation_actuelle = models.CharField("Situation actuelle", max_length=20, choices=SITUATIONS_ACTUELLES, blank=True)
    type_contrat = models.CharField("Type de contrat", max_length=20, choices=TYPES_CONTRAT, blank=True)
    type_activite = models.CharField(
        "Type d'activité (auto-emploi)", max_length=20, choices=TYPES_ACTIVITE, blank=True
    )
    secteur_activite = models.CharField("Secteur d'activité", max_length=20, choices=SECTEURS, blank=True)
    date_debut_activite = models.DateField("Date de début d'activité", null=True, blank=True)
    tranche_revenu = models.CharField("Tranche de revenu", max_length=20, choices=TRANCHES_REVENU, blank=True)
    lien_formation = models.CharField("Lien avec la formation", max_length=20, choices=LIENS_FORMATION, blank=True)

    # Renseigné uniquement si situation_actuelle == "recherche"
    duree_recherche_mois = models.PositiveIntegerField(
        "Durée de recherche (mois)", null=True, blank=True
    )
    demarches = models.CharField(
        "Démarches entreprises", max_length=200, blank=True,
        help_text="Codes séparés par un espace, au format brut des questions à choix multiples Kobo.",
    )

    obstacle_principal = models.TextField("Principal obstacle rencontré", blank=True)

    # Questions propres au questionnaire vague 1 (décembre 2026) - absentes du
    # formulaire "suivi", donc toujours vides pour un Suivi créé par celui-ci.
    consentement = models.CharField("Consentement à répondre", max_length=3, choices=OUI_NON, blank=True)
    entreprise = models.CharField(
        "Entreprise, structure d'accueil ou activité", max_length=200, blank=True,
    )
    delai_emploi = models.CharField(
        "Délai entre la fin de formation et l'emploi", max_length=20, choices=DELAIS_EMPLOI_VAGUE1, blank=True,
    )
    proposition_embauche = models.CharField(
        "Proposition d'embauche à la fin du stage", max_length=20, choices=PROPOSITIONS_EMBAUCHE_VAGUE1, blank=True,
    )
    deja_emploi = models.CharField(
        "A déjà occupé un emploi depuis la fin de la formation", max_length=3, choices=OUI_NON, blank=True,
    )
    utilite_formation = models.CharField(
        "La formation a aidé à trouver ou exercer un emploi", max_length=20,
        choices=UTILITES_FORMATION_VAGUE1, blank=True,
    )
    recommande = models.CharField("Recommanderait la formation à un proche", max_length=3, choices=OUI_NON, blank=True)
    accord_rappel = models.CharField(
        "Accord pour être recontacté aux prochaines vagues", max_length=3, choices=OUI_NON, blank=True,
    )

    # Soumission Kobo à l'origine de cette ligne (ou de sa dernière mise à jour) :
    # la supprimer supprime aussi ce qu'elle a créé, plutôt que de laisser une
    # donnée orpheline que plus personne ne peut rattacher à sa source.
    soumission_kobo = models.ForeignKey(
        "imports.KoboSoumission", on_delete=models.CASCADE, null=True, blank=True,
        related_name="suivis_crees", editable=False,
    )

    class Meta:
        ordering = ["-date_suivi"]
        unique_together = [("beneficiaire", "vague")]

    def __str__(self):
        return f"{self.beneficiaire_id} - {self.get_vague_display()}"

    def get_demarches_display_list(self):
        codes = self.demarches.split()
        libelles = dict(DEMARCHES)
        return [libelles.get(code, code) for code in codes]
