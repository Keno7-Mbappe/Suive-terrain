/* PDCED Skills - comportements communs de l'interface (menu, tableaux en fiches,
   compteurs animés, apparition en cascade, notifications, intro de connexion...).
   Aucune dépendance. Chargé en "defer" par templates/base.html et par le portail
   enquêteurs : le DOM est donc prêt à l'exécution. */
(function () {
    "use strict";

    var corps = document.body;
    var reduit = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    var chaque = function (sel, fn, racine) { Array.prototype.forEach.call((racine || document).querySelectorAll(sel), fn); };

    function stockage(cle, valeur) {
        try {
            if (valeur === undefined) { return window.sessionStorage.getItem(cle); }
            if (valeur === null) { window.sessionStorage.removeItem(cle); } else { window.sessionStorage.setItem(cle, valeur); }
        } catch (e) { return null; }
        return null;
    }

    /* ---------------------------------------------------------------
       Menu latéral : tiroir sur téléphone/tablette, réduit sur ordinateur
    ---------------------------------------------------------------- */
    var bouton = document.getElementById("menu-bouton");
    function basculer(ouvert) {
        corps.classList.toggle("menu-ouvert", ouvert);
        if (bouton) { bouton.setAttribute("aria-expanded", ouvert ? "true" : "false"); }
    }
    if (bouton) {
        bouton.addEventListener("click", function () { basculer(!corps.classList.contains("menu-ouvert")); });
        chaque("[data-menu-fermer]", function (el) { el.addEventListener("click", function () { basculer(false); }); });
        document.addEventListener("keydown", function (e) {
            if (e.key === "Escape" && corps.classList.contains("menu-ouvert")) { basculer(false); bouton.focus(); }
        });
        window.matchMedia("(min-width: 1101px)").addEventListener("change", function () { basculer(false); });
    }
    chaque("[data-reduire-menu]", function (b) {
        b.addEventListener("click", function () {
            var r = !corps.classList.contains("sidebar-reduite");
            corps.classList.toggle("sidebar-reduite", r);
            b.setAttribute("title", r ? "Agrandir le menu" : "Réduire le menu");
            try { localStorage.setItem("pdced:menu-reduit", r ? "1" : "0"); } catch (e) { /* stockage indisponible */ }
        });
    });
    chaque(".nav-link", function (lien, i) { lien.style.setProperty("--i", i); });

    /* ---------------------------------------------------------------
       Bandeau d'en-tête : descend jusque sous l'en-tête de la page, pour que
       les premières cartes viennent se poser à cheval sur son bord.
    ---------------------------------------------------------------- */
    var banniere = document.querySelector(".banniere");
    var repere = document.querySelector(".page .hero-projet, .page .page-head");
    function ajusterBanniere() {
        if (!banniere || !repere) { return; }
        var base = banniere.parentElement.getBoundingClientRect().top;
        var bas = repere.getBoundingClientRect().bottom - base;
        var marge = repere.classList.contains("hero-projet") ? 64 : (window.innerWidth < 760 ? 56 : 72);
        banniere.style.height = Math.round(bas + marge) + "px";
    }
    if (banniere && !repere) { banniere.classList.add("banniere-courte"); }
    ajusterBanniere();
    window.addEventListener("resize", ajusterBanniere);
    window.addEventListener("load", ajusterBanniere);
    if (document.fonts && document.fonts.ready) { document.fonts.ready.then(ajusterBanniere); }

    /* Halo lumineux qui suit le pointeur sur les cartes */
    if (!reduit && window.matchMedia("(hover: hover)").matches) {
        var cible = null, raf = 0, ev = null;
        document.addEventListener("pointermove", function (e) {
            ev = e;
            if (raf) { return; }
            raf = requestAnimationFrame(function () {
                raf = 0;
                var c = ev.target.closest && ev.target.closest(".card, .kpi, .stat, .inst-carte, .recap-carte, .rapport-carte, .kpibar-item, .filtres-dash, .enq-etape");
                if (cible && cible !== c) { cible.classList.remove("spot"); }
                cible = c;
                if (!c) { return; }
                var r = c.getBoundingClientRect();
                c.style.setProperty("--mx", (ev.clientX - r.left) + "px");
                c.style.setProperty("--my", (ev.clientY - r.top) + "px");
                c.classList.add("spot");
            });
        }, { passive: true });
    }

    /* Ombre de la barre haute dès que l'on fait défiler la page */
    var surDefilement = function () { corps.classList.toggle("defile", window.scrollY > 6); };
    window.addEventListener("scroll", surDefilement, { passive: true });
    surDefilement();

    /* ---------------------------------------------------------------
       Tableaux : chaque cellule reçoit l'intitulé de sa colonne, ce qui
       permet de les afficher en fiches sur téléphone.
    ---------------------------------------------------------------- */
    chaque("table.data-table", function (table) {
        var titres = Array.prototype.map.call(table.querySelectorAll("thead th"), function (th) { return th.textContent.trim(); });
        chaque("tbody tr", function (ligne, i) {
            ligne.style.setProperty("--i", i);
            var col = 0;
            Array.prototype.forEach.call(ligne.children, function (cellule) {
                if (cellule.colSpan > 1) { col += cellule.colSpan; return; }
                var titre = titres[col];
                col += 1;
                var texte = cellule.textContent.trim();
                if ((!texte && !cellule.children.length) || texte === "—" || texte === "-") { cellule.classList.add("cellule-vide"); }
                if (!texte && !cellule.children.length) { return; }
                if (titre) { cellule.setAttribute("data-label", titre); }
                var boite = document.createElement("span");
                boite.className = "cellule-valeur";
                while (cellule.firstChild) { boite.appendChild(cellule.firstChild); }
                cellule.appendChild(boite);
            });
        }, table);
        table.classList.add("table-cartes");
    });

    /* ---------------------------------------------------------------
       Apparition en cascade des blocs de la page
    ---------------------------------------------------------------- */
    var blocs = ".page-head, .stat, .kpi, .card, .panel, .hero-projet, .kpibar-item, .inst-carte, .recap-carte, .rapport-carte, .enq-etape, .filtres-dash, .auth-carte";
    if (!reduit) {
        var n = 0;
        chaque(blocs, function (el) {
            if (el.closest(".intro") || el.closest(".messages")) { return; }
            el.style.setProperty("--i", n++);
            el.classList.add("anime");
        });
    }

    /* ---------------------------------------------------------------
       Chiffres qui comptent jusqu'à leur valeur, quand ils deviennent visibles
    ---------------------------------------------------------------- */
    function animerCompteur(el) {
        var fin = parseFloat(el.getAttribute("data-compte"));
        if (isNaN(fin)) { return; }
        var decimales = parseInt(el.getAttribute("data-decimales") || "0", 10);
        var suffixe = el.getAttribute("data-suffixe") || "";
        var depart = null, duree = 1100;
        function formater(v) {
            var s = decimales ? v.toFixed(decimales).replace(".", ",") : Math.round(v).toLocaleString("fr-FR");
            return s + suffixe;
        }
        function etape(t) {
            if (depart === null) { depart = t; }
            var p = Math.min(1, (t - depart) / duree);
            var ease = 1 - Math.pow(1 - p, 4);
            el.textContent = formater(fin * ease);
            if (p < 1) { requestAnimationFrame(etape); } else { el.textContent = formater(fin); }
        }
        requestAnimationFrame(etape);
    }
    var compteurs = document.querySelectorAll("[data-compte]");
    if (!reduit && compteurs.length) {
        if ("IntersectionObserver" in window) {
            var obs = new IntersectionObserver(function (entrees) {
                entrees.forEach(function (e) { if (e.isIntersecting) { obs.unobserve(e.target); animerCompteur(e.target); } });
            }, { threshold: 0.2 });
            Array.prototype.forEach.call(compteurs, function (c) { obs.observe(c); });
        } else {
            Array.prototype.forEach.call(compteurs, animerCompteur);
        }
    }

    /* Barres et jauges : se remplissent quand elles entrent à l'écran */
    if ("IntersectionObserver" in window && !reduit) {
        var barres = document.querySelectorAll("[data-remplir]");
        var obsB = new IntersectionObserver(function (entrees) {
            entrees.forEach(function (e) { if (e.isIntersecting) { obsB.unobserve(e.target); e.target.classList.add("rempli"); } });
        }, { threshold: 0.15 });
        Array.prototype.forEach.call(barres, function (b) { obsB.observe(b); });
    } else {
        chaque("[data-remplir]", function (b) { b.classList.add("rempli"); });
    }

    /* ---------------------------------------------------------------
       Filtres : met en valeur les listes déroulantes déjà filtrées
    ---------------------------------------------------------------- */
    chaque(".filter-field select", function (s) {
        var maj = function () { s.classList.toggle("filtre-actif", !!s.value); };
        maj();
        s.addEventListener("change", function () {
            maj();
            /* this.form.submit() (attribut onchange) ne déclenche pas l'événement submit */
            if (s.hasAttribute("onchange")) { corps.classList.add("chargement"); }
        });
    });

    /* ---------------------------------------------------------------
       Notifications : bouton de fermeture + disparition automatique
    ---------------------------------------------------------------- */
    chaque(".messages li", function (li, i) {
        var fermer = document.createElement("button");
        fermer.type = "button";
        fermer.className = "message-fermer";
        fermer.setAttribute("aria-label", "Fermer");
        fermer.innerHTML = "&times;";
        li.appendChild(fermer);
        var retirer = function () {
            li.classList.add("sortie");
            setTimeout(function () { if (li.parentNode) { li.parentNode.removeChild(li); } }, 380);
        };
        fermer.addEventListener("click", retirer);
        if (!li.classList.contains("error")) { setTimeout(retirer, 7000 + i * 400); }
    });

    /* ---------------------------------------------------------------
       Barre de chargement à chaque navigation / envoi de formulaire
    ---------------------------------------------------------------- */
    function demarrerChargement() { corps.classList.add("chargement"); }
    document.addEventListener("click", function (e) {
        var a = e.target.closest && e.target.closest("a[href]");
        if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) { return; }
        if (a.target && a.target !== "_self") { return; }
        if (a.hasAttribute("download") || a.origin !== window.location.origin) { return; }
        var href = a.getAttribute("href");
        if (!href || href.charAt(0) === "#" || /\.(xlsx|csv|pdf)(\?|$)/i.test(a.pathname)) { return; }
        if (a.pathname === window.location.pathname && a.search === window.location.search && a.hash) { return; }
        demarrerChargement();
    });
    document.addEventListener("submit", function (e) {
        if (e.defaultPrevented) { return; }
        var form = e.target;
        /* Un seul envoi par formulaire : évite les doublons d'un double clic
           (fiche enquêteur, saisie, validation Kobo...). */
        if (form.getAttribute("data-envoye") === "1") { e.preventDefault(); return; }
        if (form.method && form.method.toLowerCase() === "post") {
            form.setAttribute("data-envoye", "1");
            var soumetteur = e.submitter || form.querySelector('[type="submit"]');
            if (!soumetteur && form.id) { soumetteur = document.querySelector('[type="submit"][form="' + form.id + '"]'); }
            if (soumetteur && soumetteur.classList) { soumetteur.classList.add("bouton-envoi", "envoi"); soumetteur.setAttribute("aria-busy", "true"); }
        }
        demarrerChargement();
    });
    window.addEventListener("pageshow", function (e) {
        corps.classList.remove("chargement");
        if (e.persisted) {
            chaque("form[data-envoye]", function (f) { f.removeAttribute("data-envoye"); });
            chaque(".bouton-envoi.envoi", function (b) { b.classList.remove("envoi"); b.removeAttribute("aria-busy"); });
        }
    });

    /* ---------------------------------------------------------------
       Mot de passe : afficher / masquer
    ---------------------------------------------------------------- */
    chaque("[data-voir-mdp]", function (b) {
        b.addEventListener("click", function () {
            var champ = document.getElementById(b.getAttribute("data-voir-mdp"));
            if (!champ) { return; }
            var visible = champ.type === "text";
            champ.type = visible ? "password" : "text";
            b.classList.toggle("visible", !visible);
            b.setAttribute("aria-label", visible ? "Afficher le mot de passe" : "Masquer le mot de passe");
            champ.focus();
        });
    });

    /* La connexion réussie déclenchera l'animation d'accueil sur la page suivante */
    chaque("form[data-intro-apres]", function (f) {
        f.addEventListener("submit", function () { stockage("pdced:intro", "1"); });
    });

    /* ---------------------------------------------------------------
       Animation d'accueil (première page après la connexion)
    ---------------------------------------------------------------- */
    var intro = document.getElementById("intro");
    if (!intro) { document.documentElement.classList.remove("intro-attendue"); }
    var demandee = /[?&]intro(=|&|$)/.test(window.location.search);
    if (intro && (stockage("pdced:intro") === "1" || demandee)) {
        stockage("pdced:intro", null);
        var termine = false;
        var terminer = function () {
            if (termine) { return; }
            termine = true;
            intro.classList.add("fin");
            corps.classList.remove("intro-en-cours");
            document.documentElement.classList.remove("intro-attendue");
            setTimeout(function () { intro.hidden = true; intro.classList.remove("joue", "fin"); }, 900);
        };
        intro.hidden = false;
        corps.classList.add("intro-en-cours");
        /* double rAF : laisse le navigateur peindre l'état initial avant de lancer la scène */
        requestAnimationFrame(function () { requestAnimationFrame(function () { intro.classList.add("joue"); }); });
        setTimeout(terminer, reduit ? 1400 : 4700);
        intro.addEventListener("click", terminer);
        document.addEventListener("keydown", function (e) { if (e.key === "Escape" || e.key === "Enter") { terminer(); } });
    }
})();
