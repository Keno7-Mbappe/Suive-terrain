"""
Django settings for the PDCED - Skills project.
"""

import os
import sys
from pathlib import Path

import dj_database_url
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.environ.get("SECRET_KEY", "django-insecure-dev-key-change-in-production")

DEBUG = os.environ.get("DEBUG", "True") == "True"

ALLOWED_HOSTS = [h.strip() for h in os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]

# Render (et la plupart des PaaS) terminent le TLS au niveau de leur proxy et
# relaient en HTTP simple vers l'application, avec cet en-tête pour indiquer
# que la requête d'origine était bien en HTTPS. Sans ça, `request.is_secure()`
# renvoie toujours False derriere le proxy (cookies de session non securises,
# CSRF qui echoue sur les formulaires).
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

CSRF_TRUSTED_ORIGINS = [
    o.strip() for o in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()
]

# En local (DEBUG=True), pas de HTTPS -> ces reglages casseraient le login.
# En production, on force les cookies "Secure" et la redirection HTTPS.
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_SSL_REDIRECT = not DEBUG


INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "corsheaders",
    "apps.referentiels",
    "apps.comptes",
    "apps.beneficiaires",
    "apps.formations",
    "apps.certifications",
    "apps.insertions",
    "apps.suivis",
    "apps.satisfactions",
    "apps.imports",
    "apps.dashboard",
    "apps.reporting",
    "apps.journal",
    "apps.portail_enqueteurs",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "apps.journal.middleware.JournalMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.imports.context_processors.soumissions_a_traiter",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# Cache en mémoire du processus (tableau de bord, badge du menu) : suffisant pour un
# seul processus gunicorn, et sans effet pendant les tests (chaque test doit voir la
# base telle qu'il l'a préparée).
if sys.argv[1:2] == ["test"]:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}}
else:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "pdced"}}


# Database
# By default falls back to local SQLite so `runserver` works before Supabase
# credentials are configured. Set DATABASE_URL in .env to point to Supabase
# Postgres, e.g.:
# DATABASE_URL=postgresql://postgres:<password>@<host>.supabase.co:5432/postgres
DATABASE_URL = os.environ.get("DATABASE_URL")

if DATABASE_URL:
    DATABASES = {
        # conn_health_checks : le pooler Supabase (Supavisor) ferme parfois une
        # connexion persistante cote serveur sans prevenir Django - sans ce
        # controle, la requete suivante echoue avec "server closed the
        # connection unexpectedly". Django verifie la connexion avant reutilisation
        # et en ouvre une nouvelle si necessaire, au lieu de planter.
        "default": dj_database_url.parse(
            DATABASE_URL, conn_max_age=600, conn_health_checks=True, ssl_require=True
        )
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }


AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "fr-fr"

TIME_ZONE = "Africa/Djibouti"

USE_I18N = True

USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
# Le stockage "manifest" (cache-busting par hash) exige un `collectstatic` préalable :
# on ne l'active qu'en production, sinon `runserver`/les tests cassent tant qu'il n'a
# pas été exécuté.
STORAGES = {
    "staticfiles": {
        "BACKEND": (
            "whitenoise.storage.CompressedManifestStaticFilesStorage"
            if not DEBUG
            else "django.contrib.staticfiles.storage.StaticFilesStorage"
        ),
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard:vue_ensemble"
LOGOUT_REDIRECT_URL = "login"

# --- KoboToolbox integration ---
KOBO_API_BASE_URL = os.environ.get("KOBO_API_BASE_URL", "https://kf.kobotoolbox.org")
KOBO_API_TOKEN = os.environ.get("KOBO_API_TOKEN", "")

# "suivi" couvre aussi la satisfaction bénéficiaire (module optionnel de la
# même soumission Kobo, cf. apps/imports/services.py) : pas d'asset séparé.
# Désactivé sur Kobo depuis la vague 1 (09/12/2026), remplacé par KOBO_ASSET_UID_VAGUE1 -
# conservé pour l'historique des soumissions déjà reçues, non pour de nouvelles réponses.
KOBO_ASSET_UID_SUIVI = os.environ.get("KOBO_ASSET_UID_SUIVI", "")
KOBO_ASSET_UID_SATISFACTION_INSTITUTION = os.environ.get("KOBO_ASSET_UID_SATISFACTION_INSTITUTION", "")
# Questionnaire simplifié (14 questions) de la vague 1 de suivi de l'insertion,
# décembre 2026 (kobo_forms/enquete_terrain_vague1.xlsx) - liste des 1694
# bénéficiaires filtrée par enquêteur via choice_filter sur la colonne "enqueteur".
KOBO_ASSET_UID_VAGUE1 = os.environ.get("KOBO_ASSET_UID_VAGUE1", "")
# Lien public Enketo du formulaire vague 1 - conservé pour mémoire/secours
# uniquement : la saisie passe désormais par apps.portail_enqueteurs, qui
# soumet directement à Kobo depuis le serveur (cf. services.soumettre_vague1).
# Le paramètre d'URL ?d[enqueteur]=... de ce lien public n'authentifie rien
# (modifiable par quiconque dans la barre d'adresse) : ne plus s'y fier pour
# attribuer une soumission à un enquêteur.
KOBO_FORM_URL_VAGUE1 = os.environ.get("KOBO_FORM_URL_VAGUE1", "https://ee.kobotoolbox.org/63MJ3mxt")
# Nom d'utilisateur du compte Kobo propriétaire du projet (visible, pas un
# secret) : sert à construire l'URL OpenRosa de soumission directe
# (https://kc.kobotoolbox.org/<owner>/submission), déduite de KOBO_API_BASE_URL.
KOBO_OWNER_USERNAME = os.environ.get("KOBO_OWNER_USERNAME", "raliya")

REST_FRAMEWORK = {
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
}

CORS_ALLOWED_ORIGINS = [o.strip() for o in os.environ.get("CORS_ALLOWED_ORIGINS", "").split(",") if o.strip()]
