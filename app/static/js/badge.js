// Badgeage : demande la position au moment du clic uniquement, l'envoie au
// serveur qui ne renvoie (et ne conserve) que le résultat du contrôle de zone.
(function () {
  "use strict";
  // Heure affichée dans le fuseau du serveur (celui des badgeages), quel que soit l'appareil.
  var FUSEAU = window.FUSEAU || "Europe/Paris";
  var ZONES = {
    dans_zone: "Vous êtes dans la zone d'un lieu de travail autorisé.",
    hors_zone: "Vous n'êtes pas dans la zone d'un lieu de travail autorisé. Le badgeage est enregistré avec la mention « hors zone ».",
    indetermine: "Votre position est trop imprécise pour être vérifiée. Le badgeage est enregistré avec la mention « indéterminé ».",
    indisponible: "Position non transmise. Le badgeage est enregistré avec la mention « position refusée »."
  };

  var LIEUX = {
    site: "Vous êtes sur un site autorisé (badgeage « Site »).",
    domicile: "Vous êtes à votre domicile (badgeage « Domicile », télétravail)."
  };

  function horloge() {
    var d = new Date();
    var h = document.getElementById("horloge");
    if (!h) return;
    // Format de la charte Proximy : « 7 h 30 ».
    var hm = d.toLocaleTimeString("fr-FR", { timeZone: FUSEAU, hour: "numeric", minute: "2-digit" }).split(":");
    h.textContent = Number(hm[0]) + " h " + hm[1];
    document.getElementById("date-jour").textContent = d.toLocaleDateString("fr-FR",
      { timeZone: FUSEAU, weekday: "long", day: "numeric", month: "long", year: "numeric" });
  }
  horloge();
  setInterval(horloge, 10000);

  var bouton = document.getElementById("bouton-badge");
  var statut = document.getElementById("statut");
  if (!bouton) return;

  function appareil() {
    var ua = navigator.userAgent || "";
    var ipad = /Macintosh/.test(ua) && navigator.maxTouchPoints > 1;
    return (/Mobi|Android|iPhone|iPad/i.test(ua) || ipad) ? "mobile" : "ordinateur";
  }

  // Relit le bloc « Aujourd'hui » depuis le serveur pour afficher tout de suite l'heure
  // badgée. En cas d'échec, on ne fait rien : le rechargement prévu 4 s plus tard suffit,
  // et la confirmation du badgeage reste affichée d'ici là.
  function rafraichirAujourdhui() {
    var bloc = document.getElementById("aujourdhui");
    if (!bloc || !window.fetch || !window.DOMParser) { return; }
    fetch("/", { credentials: "same-origin", headers: { "Accept": "text/html" } })
      .then(function (r) { if (!r.ok) { throw new Error(); } return r.text(); })
      .then(function (html) {
        var neuf = new DOMParser().parseFromString(html, "text/html").getElementById("aujourdhui");
        if (!neuf) { throw new Error(); }
        bloc.innerHTML = neuf.innerHTML;
      })
      .catch(function () { /* le rechargement à 4 s prendra le relais */ });
  }

  function envoyer(position) {
    var corps = { type: bouton.dataset.type, appareil: appareil() };
    if (position) {
      corps.latitude = position.coords.latitude;
      corps.longitude = position.coords.longitude;
      corps.precision = position.coords.accuracy;
    }
    statut.textContent = "Enregistrement…";
    fetch("/api/badger", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF, "Accept": "application/json" },
      body: JSON.stringify(corps)
    }).then(function (r) {
      return r.json().then(function (data) { return { ok: r.ok, statut: r.status, data: data }; });
    }).then(function (res) {
      if (res.statut === 401) { window.location.href = "/connexion"; return; }
      if (!res.ok) { throw new Error(res.data.erreur || "Erreur lors de l'enregistrement."); }
      var libelle = res.data.type === "entree" ? "Arrivée enregistrée" : "Départ enregistré";
      statut.innerHTML = "";
      var titre = document.createElement("strong");
      titre.textContent = libelle + " à " + res.data.heure + ".";
      var detail = document.createElement("div");
      detail.className = "discret";
      detail.textContent = (res.data.zone === "dans_zone" && LIEUX[res.data.lieu]) || ZONES[res.data.zone] || "";
      statut.appendChild(titre);
      statut.appendChild(detail);
      bouton.hidden = true;
      rafraichirAujourdhui();
      setTimeout(function () { window.location.reload(); }, 4000);
    }).catch(function (e) {
      statut.textContent = e.message || "Connexion au serveur impossible. Réessayez.";
      bouton.disabled = false;
    });
  }

  bouton.addEventListener("click", function () {
    bouton.disabled = true;
    if (!navigator.geolocation || !window.isSecureContext) {
      envoyer(null);
      return;
    }
    statut.textContent = "Vérification de votre position…";
    // Si la demande d'autorisation reste sans réponse, le navigateur ne rappelle jamais :
    // au bout de 30 s, le badgeage part sans position plutôt que de rester bloqué.
    var envoye = false;
    function une_fois(pos) {
      if (envoye) return;
      envoye = true;
      clearTimeout(garde);
      envoyer(pos);
    }
    var garde = setTimeout(function () { une_fois(null); }, 30000);
    navigator.geolocation.getCurrentPosition(
      function (pos) { une_fois(pos); },
      function () { une_fois(null); },
      { enableHighAccuracy: true, timeout: 20000, maximumAge: 0 }
    );
  });
})();
