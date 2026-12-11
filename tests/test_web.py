from datetime import date, time, timedelta
from decimal import Decimal

from openpyxl import load_workbook
from io import BytesIO

from app.models import Audit, Pointage, Utilisateur
from app.services.temps import aujourd_hui, format_heure
from tests.conftest import SITE


def test_connexion_obligatoire(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/connexion"


def test_connexion_mauvais_mdp(client, donnees):
    r = client.post("/connexion", data={"identifiant": "SAL01", "mot_de_passe": "faux"})
    assert r.status_code == 400 and "incorrect" in r.text


def test_badger_ne_stocke_pas_la_position(client_de, db, donnees):
    c = client_de("sal")
    r = c.post("/api/badger", json={"type": "entree", "latitude": SITE[0] + 0.0003, "longitude": SITE[1],
                                    "precision": 12, "appareil": "mobile"},
               headers={"X-CSRF-Token": c.csrf})
    assert r.status_code == 200, r.text
    assert r.json()["zone"] == "dans_zone"
    assert "latitude" not in r.json()
    assert r.json()["lieu"] == "site"
    p = db.query(Pointage).one()
    assert p.zone_statut == "dans_zone" and p.appareil == "mobile" and p.precision_m == 12 and p.lieu == "site"
    colonnes = {c.key for c in Pointage.__table__.columns}
    assert not colonnes & {"latitude", "longitude", "lat", "lon"}

    # Le départ depuis le domicile est aussi dans la zone, avec la mention « Domicile » (journée mixte).
    r = c.post("/api/badger", json={"type": "sortie", "latitude": 48.80, "longitude": 2.20, "precision": 30},
               headers={"X-CSRF-Token": c.csrf, "User-Agent": "Mozilla/5.0 (Windows NT 10.0)"})
    assert r.json()["zone"] == "dans_zone" and r.json()["lieu"] == "domicile"
    page = c.get("/mes-badgeages").text
    assert "Dans la zone · Site" in page and "Dans la zone · Domicile" in page
    export = client_de("chef").get("/equipe/export.xlsx?periode=semaine")
    detail = load_workbook(BytesIO(export.content))["Détail"]
    entetes = [x.value for x in detail[4]]
    ligne = {entetes[i]: x.value for i, x in enumerate(detail[5])}
    assert ligne["Lieu arrivée"] == "Site" and ligne["Lieu départ"] == "Domicile"
    # Journée terminée (une seule paire par défaut).
    r = c.post("/api/badger", json={"type": "entree"}, headers={"X-CSRF-Token": c.csrf})
    assert r.status_code == 409


def test_badger_sans_position_et_sans_csrf(client_de, db, donnees):
    c = client_de("autre")
    assert c.post("/api/badger", json={"type": "entree"}).status_code == 403
    r = c.post("/api/badger", json={"type": "entree"}, headers={"X-CSRF-Token": c.csrf})
    assert r.json()["zone"] == "indisponible" and r.json()["lieu"] is None


def test_badgeage_hors_zone_sans_mention_de_lieu(client_de, db, donnees):
    c = client_de("sal")
    r = c.post("/api/badger", json={"type": "entree", "latitude": 45.0, "longitude": 5.0, "precision": 10},
               headers={"X-CSRF-Token": c.csrf})
    assert r.json()["zone"] == "hors_zone" and r.json()["lieu"] is None
    assert db.query(Pointage).one().lieu is None


def test_oubli(client_de, db, donnees):
    c = client_de("sal")
    hier = (date.today() - timedelta(days=1)).isoformat()
    r = c.post("/oubli", data={"csrf_token": c.csrf, "type": "entree", "jour": hier, "heure": "08:15",
                               "motif": "Batterie vide"}, follow_redirects=False)
    assert r.status_code == 303
    p = db.query(Pointage).one()
    assert p.source == "manuel" and p.motif == "Batterie vide"
    assert db.query(Audit).filter_by(action="saisie_manuelle").count() == 1
    page = c.get(f"/mes-badgeages?mois={hier[:7]}").text
    assert "Saisie manuelle" in page


def test_droits_de_visibilite(client_de, donnees):
    sal, autre = donnees["sal"], donnees["autre"]
    chef = client_de("chef")
    assert chef.get("/equipe").status_code == 200
    assert chef.get(f"/equipe/{sal.id}").status_code == 200
    assert chef.get(f"/equipe/{autre.id}").status_code == 403
    assert chef.get("/admin/utilisateurs").status_code == 403
    assert client_de("autre").get("/equipe").status_code == 403
    rh = client_de("rh")
    assert rh.get(f"/equipe/{autre.id}").status_code == 200
    assert "Ajouter un badgeage" in rh.get(f"/equipe/{autre.id}?periode=mois").text


def test_correction_par_manager_tracee(client_de, db, donnees):
    sal = donnees["sal"]
    chef = client_de("chef")
    hier = (date.today() - timedelta(days=1)).isoformat()
    r = chef.post(f"/equipe/{sal.id}/ajout", data={"csrf_token": chef.csrf, "type": "entree", "jour": hier,
                                                   "heure": "07:00", "motif": "Badge oublié"}, follow_redirects=False)
    assert r.status_code == 303
    p = db.query(Pointage).one()
    assert p.source == "correction" and p.cree_par_id == donnees["chef"].id
    r = chef.post(f"/pointages/{p.id}/modifier", data={"csrf_token": chef.csrf, "type": "entree", "jour": hier,
                                                        "heure": "07:30", "motif": "Erreur d'heure"},
                  follow_redirects=False)
    assert r.status_code == 303
    r = chef.post(f"/pointages/{p.id}/supprimer", data={"csrf_token": chef.csrf, "motif": "Doublon"},
                  follow_redirects=False)
    assert r.status_code == 303
    actions = [a.action for a in db.query(Audit).order_by(Audit.id)]
    assert actions == ["ajout_pointage", "modification_pointage", "suppression_pointage"]
    # Un salarié ne peut pas corriger ses propres badgeages.
    soi = client_de("sal")
    assert soi.post(f"/equipe/{sal.id}/ajout", data={"csrf_token": soi.csrf, "type": "entree", "jour": hier,
                                                     "heure": "07:00", "motif": "x" * 5}).status_code == 403


def test_import_csv(client_de, db, donnees):
    admin = client_de("admin")
    csv = ("matricule;nom;prenom;email;etablissement;matricule_manager;role;heures_hebdo;teletravail;"
           "adresse_numero;adresse_voie;adresse_complement;code_postal;ville;date_sortie\n"
           "B0002;Petit;Léa;lea@proximy.net;STAINS;B0001;salarie;24,5;oui;3;rue Haute;;93240;Stains;\n"
           "B0001;Grand;Paul;paul@proximy.net;Stains;;manager;35;non;;;;;;\n"
           "B0003;Sans;;x@proximy.net;STAINS;;salarie;35;oui;;;;;;\n"
           "B0004;Inconnu;Ana;;NANTES;;salarie;35;oui;;;;;;\n").encode("cp1252")
    r = admin.post("/admin/import", data={"csrf_token": admin.csrf},
                   files={"fichier": ("u.csv", csv, "text/csv")})
    assert r.status_code == 200
    assert "Mots de passe provisoires" in r.text
    lea = db.query(Utilisateur).filter_by(matricule="B0002").one()
    paul = db.query(Utilisateur).filter_by(matricule="B0001").one()
    assert lea.manager_id == paul.id and float(lea.heures_hebdo) == 24.5 and lea.prenom == "Léa"
    assert paul.role == "manager" and not paul.teletravail_autorise
    assert db.query(Utilisateur).filter_by(matricule="B0003").count() == 0
    assert "NANTES" in r.text

    # Réimport : mise à jour sans doublon.
    r = admin.post("/admin/import", data={"csrf_token": admin.csrf},
                   files={"fichier": ("u.csv", b"matricule;nom;prenom;heures_hebdo\nB0002;Petit;Lea;28\n", "text/csv")})
    db.expire_all()
    assert float(db.query(Utilisateur).filter_by(matricule="B0002").one().heures_hebdo) == 28
    assert lea.manager_id == paul.id


def test_export_excel(client_de, donnees):
    admin = client_de("admin")
    r = admin.get("/equipe/export.xlsx?periode=3mois")
    assert r.status_code == 200
    wb = load_workbook(BytesIO(r.content))
    assert wb.sheetnames == ["Synthèse", "Détail", "Semaines", "Légende"]
    entetes = [c.value for c in wb["Synthèse"][4]]
    assert "Jours complets" in entetes and "Jours avec hors zone" in entetes
    assert "Jours travaillés" not in entetes and "Hors zone" not in entetes


def test_export_excel_sans_formule(client_de):
    # Un motif saisi par un salarié ne doit pas devenir une formule dans le fichier ouvert par les RH.
    sal = client_de("sal")
    motif = '=HYPERLINK("https://exemple.invalid","Voir le justificatif")'
    hier = date.today() - timedelta(days=1)
    r = sal.post("/oubli", data={"type": "entree", "jour": hier.isoformat(), "heure": "08:00", "motif": motif,
                                 "csrf_token": sal.csrf})
    assert r.status_code == 200, r.text
    r = client_de("admin").get("/equipe/export.xlsx?periode=3mois")
    detail = load_workbook(BytesIO(r.content))["Détail"]
    cellules = [c for ligne in detail.iter_rows() for c in ligne if c.value == motif]
    assert cellules and all(c.data_type == "s" for c in cellules)


def test_pages_admin(client_de, donnees):
    admin = client_de("admin")
    for url in ["/admin/utilisateurs", "/admin/utilisateurs/nouveau", f"/admin/utilisateurs/{donnees['sal'].id}",
                "/admin/import", "/admin/etablissements", "/admin/etablissements/nouveau",
                f"/admin/etablissements/{donnees['etab'].id}", "/admin/parametres", "/admin/audit",
                "/equipe?periode=12mois", "/validations", "/confidentialite", "/oubli", "/",
                "/admin/import/modele.csv"]:
        assert admin.get(url).status_code == 200, url


def test_creation_utilisateur_et_premier_mot_de_passe(client_de, client, db, donnees):
    admin = client_de("admin")
    r = admin.post("/admin/utilisateurs/enregistrer", data={
        "csrf_token": admin.csrf, "matricule": "N001", "nom": "Neuf", "prenom": "Nina", "role": "salarie",
        "heures_hebdo": "35", "actif": "on", "teletravail_autorise": "on"})
    assert r.status_code == 200
    mdp = r.text.split('class="mdp-provisoire">')[1].split("<")[0]
    r = client.post("/connexion", data={"identifiant": "N001", "mot_de_passe": mdp}, follow_redirects=False)
    assert r.headers["location"] == "/mot-de-passe"
    assert client.get("/", follow_redirects=False).headers["location"] == "/mot-de-passe"


def test_parametres(client_de, db, donnees):
    admin = client_de("admin")
    from app.services import parametres as P
    data = {d.cle: str(d.defaut) for d in P.DEFINITIONS if d.type is not bool}
    data.update({"csrf_token": admin.csrf, "tous_sites_autorises": "on", "paires_max_par_jour": "2"})
    r = admin.post("/admin/parametres", data=data, follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    assert P.lire(db, "paires_max_par_jour") == 2
    assert P.lire(db, "validation_manager") is False


def test_purge_compte_sorti(db, donnees):
    from app.jobs import purger
    autre = donnees["autre"]
    autre.date_sortie = date.today() - timedelta(days=120)
    db.add(Pointage(utilisateur_id=autre.id, type="entree", horodatage=__import__("datetime").datetime.now()))
    db.commit()
    purger(db)
    assert db.get(Utilisateur, autre.id) is None
    assert db.query(Pointage).count() == 0


def test_ajout_du_depart_oublie_conserve_l_arrivee(client_de, db, donnees):
    """Anomalie 12 : le manager ajoute le départ oublié ; l'arrivée du jour doit rester."""
    sal = donnees["sal"]
    hier = (date.today() - timedelta(days=1)).isoformat()
    s = client_de("sal")
    s.post("/oubli", data={"csrf_token": s.csrf, "type": "entree", "jour": hier, "heure": "08:00",
                           "motif": "Oubli"})
    chef = client_de("chef")
    page = chef.get(f"/equipe/{sal.id}?periode=perso&debut={hier}&fin={hier}").text
    assert "Ajouter le départ" in page
    r = chef.post(f"/equipe/{sal.id}/ajout", data={"csrf_token": chef.csrf, "type": "sortie", "jour": hier,
                                                   "heure": "17:00", "motif": "Départ oublié"},
                  follow_redirects=False)
    assert r.status_code == 303
    types = sorted(p.type for p in db.query(Pointage).filter_by(utilisateur_id=sal.id))
    assert types == ["entree", "sortie"]
    page = chef.get(f"/equipe/{sal.id}?periode=perso&debut={hier}&fin={hier}").text
    assert "8 h 00" in page and "17 h 00" in page and "9 h 00" in page
    assert "Ajouter le départ" not in page


def test_correction_ne_change_pas_le_type(client_de, db, donnees):
    """Anomalie 12 : « corriger » l'arrivée en départ la faisait disparaître ; c'est désormais refusé."""
    sal = donnees["sal"]
    hier = (date.today() - timedelta(days=1)).isoformat()
    chef = client_de("chef")
    chef.post(f"/equipe/{sal.id}/ajout", data={"csrf_token": chef.csrf, "type": "entree", "jour": hier,
                                               "heure": "08:00", "motif": "Arrivée oubliée"})
    p = db.query(Pointage).one()
    r = chef.post(f"/pointages/{p.id}/modifier", data={"csrf_token": chef.csrf, "type": "sortie", "jour": hier,
                                                        "heure": "17:00", "motif": "Ajout du départ"},
                  follow_redirects=False)
    assert r.status_code == 303 and "erreur" in r.cookies.get("flash", "")
    db.expire_all()
    assert db.get(Pointage, p.id).type == "entree"
    # Sans type, la correction de l'heure fonctionne.
    r = chef.post(f"/pointages/{p.id}/modifier", data={"csrf_token": chef.csrf, "jour": hier, "heure": "08:30",
                                                        "motif": "Heure exacte"}, follow_redirects=False)
    db.expire_all()
    assert db.get(Pointage, p.id).type == "entree"
    assert format_heure(db.get(Pointage, p.id).horodatage) == "08:30"


def test_oubli_incoherent_message_clair(client_de, db, donnees):
    c = client_de("sal")
    j = (date.today() - timedelta(days=2)).isoformat()
    c.post("/oubli", data={"csrf_token": c.csrf, "type": "entree", "jour": j, "heure": "09:00", "motif": "Oubli"})
    r = c.post("/oubli", data={"csrf_token": c.csrf, "type": "sortie", "jour": j, "heure": "08:00", "motif": "Oubli"})
    assert r.status_code == 400 and "ne peut pas être avant l&#39;arrivée du même jour (9 h 00)" in r.text
    assert db.query(Pointage).count() == 1


def test_encadrant_avec_manager_fait_valider_ses_corrections(client_de, db, donnees):
    admin, chef = donnees["admin"], donnees["chef"]
    admin.manager_id = chef.id
    db.commit()
    hier = (date.today() - timedelta(days=1)).isoformat()
    a = client_de("admin")
    # Plus de correction directe de ses propres badgeages…
    r = a.post(f"/equipe/{admin.id}/ajout", data={"csrf_token": a.csrf, "type": "entree", "jour": hier,
                                                  "heure": "08:00", "motif": "Oubli"})
    assert r.status_code == 403
    assert "Corriger mes badgeages" not in a.get("/mes-badgeages").text
    # … la saisie d'oubli part en validation chez son manager (même si le paramètre est désactivé).
    a.post("/oubli", data={"csrf_token": a.csrf, "type": "entree", "jour": hier, "heure": "08:00", "motif": "Oubli"})
    p = db.query(Pointage).one()
    assert p.statut_validation == "en_attente"
    assert a.post(f"/pointages/{p.id}/valider", data={"csrf_token": a.csrf, "decision": "valider"}).status_code == 403
    assert "Oubli" not in a.get("/validations").text
    c = client_de("chef")
    assert "Oubli" in c.get("/validations").text
    r = c.post(f"/pointages/{p.id}/valider", data={"csrf_token": c.csrf, "decision": "valider"},
               follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    assert db.get(Pointage, p.id).statut_validation == "valide"
    assert db.query(Audit).filter_by(action="validation_saisie", acteur_id=chef.id).count() == 1


def test_encadrant_sans_manager_corrige_directement(client_de, db, donnees):
    admin = donnees["admin"]
    hier = (date.today() - timedelta(days=1)).isoformat()
    a = client_de("admin")
    assert "Corriger mes badgeages" in a.get("/mes-badgeages").text
    r = a.post(f"/equipe/{admin.id}/ajout", data={"csrf_token": a.csrf, "type": "entree", "jour": hier,
                                                  "heure": "08:00", "motif": "Oubli"}, follow_redirects=False)
    assert r.status_code == 303
    p = db.query(Pointage).one()
    assert p.statut_validation == "valide" and p.source == "correction"
    assert db.query(Audit).filter_by(action="ajout_pointage", acteur_id=admin.id).count() == 1
    # Sa saisie d'oubli est aussi prise en compte directement.
    a.post("/oubli", data={"csrf_token": a.csrf, "type": "sortie", "jour": hier, "heure": "17:00", "motif": "Oubli"})
    assert db.query(Pointage).filter_by(type="sortie").one().statut_validation == "valide"


def test_manager_sans_manager_et_correction_desactivee(client_de, db, donnees):
    from app.services import parametres as P
    chef = donnees["chef"]
    P.ecrire(db, "manager_peut_corriger", False)
    db.commit()
    c = client_de("chef")
    hier = (date.today() - timedelta(days=1)).isoformat()
    r = c.post(f"/equipe/{chef.id}/ajout", data={"csrf_token": c.csrf, "type": "entree", "jour": hier,
                                                 "heure": "08:00", "motif": "Oubli"})
    assert r.status_code == 403


def test_manager_inactif_saisie_directe(client_de, db, donnees):
    admin, chef = donnees["admin"], donnees["chef"]
    admin.manager_id, chef.actif = chef.id, False
    db.commit()
    a = client_de("admin")
    hier = (date.today() - timedelta(days=1)).isoformat()
    a.post("/oubli", data={"csrf_token": a.csrf, "type": "entree", "jour": hier, "heure": "08:00", "motif": "Oubli"})
    assert db.query(Pointage).one().statut_validation == "valide"


def test_limite_de_date_des_corrections_manager(client_de, db, donnees):
    from app.services.temps import ajouter_mois, aujourd_hui
    sal = donnees["sal"]
    j = aujourd_hui()
    a, m = ajouter_mois(j.year, j.month, -1)
    debut_mois_prec = date(a, m, 1)
    trop_vieux = (debut_mois_prec - timedelta(days=1)).isoformat()
    chef = client_de("chef")
    page = chef.get(f"/equipe/{sal.id}").text
    assert f'min="{debut_mois_prec.isoformat()}"' in page
    r = chef.post(f"/equipe/{sal.id}/ajout", data={"csrf_token": chef.csrf, "type": "entree", "jour": trop_vieux,
                                                   "heure": "08:00", "motif": "Oubli"}, follow_redirects=False)
    assert "erreur" in r.cookies.get("flash", "") and db.query(Pointage).count() == 0
    r = chef.post(f"/equipe/{sal.id}/ajout", data={"csrf_token": chef.csrf, "type": "entree",
                                                   "jour": debut_mois_prec.isoformat(), "heure": "08:00",
                                                   "motif": "Oubli"}, follow_redirects=False)
    assert "ok" in r.cookies.get("flash", "")
    p = db.query(Pointage).one()
    # Déplacer ce badgeage avant la limite, ou supprimer un badgeage ancien : refusé.
    chef.post(f"/pointages/{p.id}/modifier", data={"csrf_token": chef.csrf, "jour": trop_vieux, "heure": "08:00",
                                                   "motif": "Erreur"})
    db.expire_all()
    from app.services.temps import vers_local
    assert vers_local(db.get(Pointage, p.id).horodatage).date() == debut_mois_prec
    # L'administrateur n'a pas de limite.
    adm = client_de("admin")
    r = adm.post(f"/equipe/{sal.id}/ajout", data={"csrf_token": adm.csrf, "type": "entree", "jour": (debut_mois_prec - timedelta(days=40)).isoformat(),
                                                  "heure": "08:00", "motif": "Régularisation"}, follow_redirects=False)
    assert "ok" in r.cookies.get("flash", "")
    ancien = db.query(Pointage).filter(Pointage.id != p.id).one()
    r = chef.post(f"/pointages/{ancien.id}/supprimer", data={"csrf_token": chef.csrf, "motif": "Doublon"},
                  follow_redirects=False)
    assert "erreur" in r.cookies.get("flash", "") and db.query(Pointage).count() == 2


def test_droits_du_profil_rh(client_de, db, donnees):
    rh, sal, admin = client_de("rh"), donnees["sal"], donnees["admin"]
    # Fiches salariés et import : oui. Paramètres, établissements, journal, suppression : non.
    for url in ["/admin/utilisateurs", "/admin/utilisateurs/nouveau", f"/admin/utilisateurs/{sal.id}",
                "/admin/import", "/admin/import/modele.csv"]:
        assert rh.get(url).status_code == 200, url
    for url in ["/admin/parametres", "/admin/etablissements", f"/admin/etablissements/{donnees['etab'].id}",
                "/admin/audit", f"/admin/utilisateurs/{admin.id}"]:
        assert rh.get(url).status_code == 403, url
    assert rh.post(f"/admin/utilisateurs/{sal.id}/supprimer",
                   data={"csrf_token": rh.csrf, "confirmation": sal.matricule}).status_code == 403
    page = rh.get("/admin/utilisateurs").text
    assert "Paramètres" not in page and "Import CSV" in page

    # Modification d'une fiche (télétravail, adresse), tracée.
    r = rh.post("/admin/utilisateurs/enregistrer", data={
        "csrf_token": rh.csrf, "id": sal.id, "matricule": sal.matricule, "nom": sal.nom, "prenom": sal.prenom,
        "role": "salarie", "heures_hebdo": "35", "actif": "on", "ville": "Stains", "manager_id": donnees["chef"].id},
        follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    assert db.get(Utilisateur, sal.id).teletravail_autorise is False and db.get(Utilisateur, sal.id).ville == "Stains"
    assert db.query(Audit).filter_by(action="modification_utilisateur", acteur_id=donnees["rh"].id).count() == 1

    # Pas de rôle administrateur, ni par la fiche, ni par l'import.
    r = rh.post("/admin/utilisateurs/enregistrer", data={
        "csrf_token": rh.csrf, "matricule": "N002", "nom": "Neuf", "prenom": "Noé", "role": "admin",
        "heures_hebdo": "35", "actif": "on"})
    assert r.status_code == 400 and db.query(Utilisateur).filter_by(matricule="N002").count() == 0
    r = rh.post("/admin/import", data={"csrf_token": rh.csrf}, files={"fichier": (
        "u.csv", b"matricule;nom;prenom;role\nN003;Neuf;Lou;admin\nADMIN;Admin;Pirate;salarie\nN004;Neuf;Max;salarie\n",
        "text/csv")})
    assert r.status_code == 200
    assert db.query(Utilisateur).filter_by(matricule="N003").count() == 0
    db.expire_all()
    assert db.get(Utilisateur, admin.id).role == "admin"
    assert db.query(Utilisateur).filter_by(matricule="N004").count() == 1

    # Correction des badgeages de tous, sans limite de date, tracée.
    autre = donnees["autre"]
    r = rh.post(f"/equipe/{autre.id}/ajout", data={"csrf_token": rh.csrf, "type": "entree", "jour": "2026-01-15",
                                                   "heure": "08:00", "motif": "Régularisation paie"},
                follow_redirects=False)
    assert "ok" in r.cookies.get("flash", "")
    assert db.query(Audit).filter_by(action="ajout_pointage", acteur_id=donnees["rh"].id).count() == 1


def test_rh_ne_gere_ni_son_compte_ni_les_autres_rh(client_de, db, donnees):
    rh_u, sal = donnees["rh"], donnees["sal"]
    autre_rh = donnees["autre"]
    autre_rh.role = "rh"
    db.commit()
    rh = client_de("rh")
    for url in [f"/admin/utilisateurs/{rh_u.id}", f"/admin/utilisateurs/{autre_rh.id}"]:
        assert rh.get(url).status_code == 403, url
    assert rh.post(f"/admin/utilisateurs/{autre_rh.id}/reinitialiser", data={"csrf_token": rh.csrf}).status_code == 403
    r = rh.post("/admin/utilisateurs/enregistrer", data={
        "csrf_token": rh.csrf, "id": rh_u.id, "matricule": rh_u.matricule, "nom": rh_u.nom, "prenom": rh_u.prenom,
        "role": "rh", "heures_hebdo": "35", "actif": "on", "teletravail_autorise": "on"})
    assert r.status_code == 403
    r = rh.post("/admin/utilisateurs/enregistrer", data={
        "csrf_token": rh.csrf, "id": sal.id, "matricule": sal.matricule, "nom": sal.nom, "prenom": sal.prenom,
        "role": "rh", "heures_hebdo": "35", "actif": "on"})
    assert r.status_code == 400
    db.expire_all()
    assert db.get(Utilisateur, sal.id).role == "salarie"
    assert rh.get("/admin/api/geocoder?adresse=x").status_code == 200
    assert "Supprimer définitivement" not in rh.get(f"/admin/utilisateurs/{sal.id}").text


def test_rh_valide_les_saisies(client_de, db, donnees):
    from app.services import parametres as P
    P.ecrire(db, "validation_manager", True)
    db.commit()
    s = client_de("sal")
    hier = (date.today() - timedelta(days=1)).isoformat()
    s.post("/oubli", data={"csrf_token": s.csrf, "type": "entree", "jour": hier, "heure": "08:00", "motif": "Oubli"})
    p = db.query(Pointage).one()
    rh = client_de("rh")
    assert "Oubli" in rh.get("/validations").text
    rh.post(f"/pointages/{p.id}/valider", data={"csrf_token": rh.csrf, "decision": "valider"})
    db.expire_all()
    assert db.get(Pointage, p.id).statut_validation == "valide"


def test_libelles_du_suivi_global(client_de, db, donnees):
    from app.services.temps import local_vers_utc
    sal = donnees["sal"]
    j = date.today() - timedelta(days=1)
    db.add(Pointage(utilisateur_id=sal.id, type="entree", horodatage=local_vers_utc(j, time(8)),
                    zone_statut="hors_zone"))
    db.commit()
    page = client_de("chef").get("/equipe?periode=12mois").text
    assert "Jours complets" in page and "Jours avec hors zone : 1" in page


def test_bloc_aujourdhui_toujours_present(client_de, donnees):
    """Le bloc existe même vide : badge.js le remplit juste après le badgeage (anomalie 9)."""
    c = client_de("sal")
    assert 'id="aujourdhui"' in c.get("/").text
    c.post("/api/badger", json={"type": "entree"}, headers={"X-CSRF-Token": c.csrf})
    page = c.get("/").text
    bloc = page.split('id="aujourdhui"')[1]
    assert "Arrivée :" in bloc and "Aujourd" in bloc


def test_mes_badgeages_affiche_les_semaines_vides(client_de, donnees, db):
    from datetime import datetime, timezone
    donnees["sal"].cree_le = datetime(2026, 9, 1, tzinfo=timezone.utc)
    db.commit()
    page = client_de("sal").get("/mes-badgeages?mois=2026-11").text
    assert page.count('class="semaine"') == 6
    ligne = page.split("Semaine 46</td>")[1].split("</tr>")[0]
    assert " h " not in ligne  # pas de cumul pour le salarié lui-même
    page = client_de("chef").get(f"/equipe/{donnees['sal'].id}?periode=perso&debut=2026-11-01&fin=2026-11-30").text
    ligne = page.split("Semaine 46</td>")[1].split("</tr>")[0]
    assert "0 h 00" in ligne and "Contrat 36 h 45" in ligne


def test_statut_du_salarie_fiche_et_import(client_de, db, donnees):
    admin, sal = client_de("admin"), donnees["sal"]
    assert db.get(Utilisateur, sal.id).statut == "employe"  # valeur par défaut des comptes existants
    page = admin.get(f"/admin/utilisateurs/{sal.id}").text
    assert "Cadre au forfait jours" in page and "Nombre de jours du forfait" in page
    r = admin.post("/admin/utilisateurs/enregistrer", data={
        "csrf_token": admin.csrf, "id": sal.id, "matricule": sal.matricule, "nom": sal.nom, "prenom": sal.prenom,
        "role": "salarie", "statut": "cadre_forfait", "heures_hebdo": "", "jours_forfait": "", "actif": "on",
        "manager_id": donnees["chef"].id}, follow_redirects=False)
    assert r.status_code == 303, r.text
    db.expire_all()
    u = db.get(Utilisateur, sal.id)
    assert u.forfait_jours and u.jours_forfait == 218
    assert db.query(Audit).filter_by(action="modification_utilisateur").count() == 1

    csv = ("matricule;nom;prenom;statut;heures_hebdo;jours_forfait\n"
           "C001;Agent;Ali;Agent de maîtrise;;\n"
           "C002;Cadre;Cléo;cadre_forfait;;210\n"
           "C003;Partiel;Paul;employe;28;\n"
           "C004;Faux;Fred;directeur;;\n").encode()
    r = admin.post("/admin/import", data={"csrf_token": admin.csrf}, files={"fichier": ("u.csv", csv, "text/csv")})
    assert "directeur" in r.text
    par = {x.matricule: x for x in db.query(Utilisateur).filter(Utilisateur.matricule.like("C00%"))}
    assert par["C001"].statut == "agent_maitrise" and float(par["C001"].heures_hebdo) == 36.75
    assert par["C002"].forfait_jours and par["C002"].jours_forfait == 210
    assert par["C003"].statut == "employe" and float(par["C003"].heures_hebdo) == 28
    assert "C004" not in par
    # Réimport sans la colonne statut : rien ne change.
    admin.post("/admin/import", data={"csrf_token": admin.csrf},
               files={"fichier": ("u.csv", b"matricule;nom;prenom\nC002;Cadre;Cleo\n", "text/csv")})
    db.expire_all()
    assert db.query(Utilisateur).filter_by(matricule="C002").one().forfait_jours


def test_forfait_jours_sans_duree_pour_le_manager(client_de, db, donnees):
    from app.services.temps import local_vers_utc
    sal = donnees["sal"]
    sal.statut, sal.jours_forfait = "cadre_forfait", 218
    j = aujourd_hui() - timedelta(days=2)
    for jour, h1, h2 in [(j - timedelta(days=1), 8, 23), (j, 7, 20)]:  # 15 h puis 8 h de repos, 13 h
        db.add(Pointage(utilisateur_id=sal.id, type="entree", horodatage=local_vers_utc(jour, time(h1)),
                        zone_statut="dans_zone"))
        db.add(Pointage(utilisateur_id=sal.id, type="sortie", horodatage=local_vers_utc(jour, time(h2)),
                        zone_statut="dans_zone"))
    db.commit()
    periode = f"periode=perso&debut={(j - timedelta(days=1)).isoformat()}&fin={j.isoformat()}"
    chef = client_de("chef")
    suivi = chef.get(f"/equipe?{periode}").text
    assert "Forfait jours : <strong>2 j travaillé(s)</strong>" in suivi and "28 h 00" not in suivi
    detail = chef.get(f"/equipe/{sal.id}?{periode}").text
    assert "Jours travaillés" in detail and "15 h 00" not in detail and "28 h 00" not in detail
    assert "Repos insuffisant" in detail
    assert "Durée journalière élevée" not in detail and "Amplitude élevée" not in detail
    # Les RH voient la durée.
    rh = client_de("rh").get(f"/equipe/{sal.id}?{periode}").text
    assert "28 h 00" in rh and "15 h 00" in rh
    # Le salarié lui-même ne voit pas de durée.
    soi = client_de("sal").get(f"/mes-badgeages?mois={j:%Y-%m}").text
    assert "Jours travaillés" in soi and "13 h 00" not in soi
    # Export : sans durée pour le manager, avec durée pour les RH.
    for qui, attendu in (("chef", None), ("rh", timedelta(hours=28))):
        wb = load_workbook(BytesIO(client_de(qui).get(f"/equipe/export.xlsx?{periode}").content))
        ws = wb["Synthèse"]
        entetes = [c.value for c in ws[4]]
        lignes = [{entetes[i]: c.value for i, c in enumerate(r)} for r in ws.iter_rows(min_row=5)]
        ligne = next(x for x in lignes if x["Matricule"] == "SAL01")
        assert ligne["Statut"] == "Cadre au forfait jours" and ligne["Jours travaillés (forfait jours)"] == 2
        assert ligne["Durée théorique"] is None and ligne["Durée badgée"] == attendu


def _fiche(admin, u, **champs):
    data = {"csrf_token": admin.csrf, "id": u.id, "matricule": u.matricule, "nom": u.nom, "prenom": u.prenom,
            "role": u.role, "actif": "on", "heures_hebdo": str(u.heures_hebdo).replace(".", ",")}
    data.update(champs)
    return admin.post("/admin/utilisateurs/enregistrer", data=data, follow_redirects=False)


def test_statut_conserve_et_contrat_personnalise_protege(client_de, db, donnees):
    admin, sal = client_de("admin"), donnees["sal"]
    # Statut absent du formulaire : le statut du compte est conservé.
    sal.statut = "agent_maitrise"
    sal.heures_hebdo = Decimal("36.75")
    db.commit()
    assert _fiche(admin, sal).status_code == 303
    db.expire_all()
    assert db.get(Utilisateur, sal.id).statut == "agent_maitrise"
    # Changement de statut sans toucher au contrat par défaut : il suit le statut.
    assert _fiche(admin, sal, statut="employe").status_code == 303
    db.expire_all()
    assert float(db.get(Utilisateur, sal.id).heures_hebdo) == 36.75
    # Temps partiel : le contrat de 28 h n'est pas écrasé par un changement de statut.
    assert _fiche(admin, sal, statut="employe", heures_hebdo="28").status_code == 303
    assert _fiche(admin, sal, statut="agent_maitrise", heures_hebdo="28").status_code == 303
    db.expire_all()
    u = db.get(Utilisateur, sal.id)
    assert u.statut == "agent_maitrise" and float(u.heures_hebdo) == 28
    # Chiffres non ASCII refusés pour le forfait.
    r = _fiche(admin, u, statut="cadre_forfait", jours_forfait="²¹⁸")
    assert r.status_code == 400 and "compris entre 1 et 366" in r.text


def test_import_jours_forfait_hors_forfait_signale(client_de, db, donnees):
    admin = client_de("admin")
    csv = ("matricule;nom;prenom;statut;jours_forfait\n"
           "D001;Dupont;Dan;employee;200\n"
           "D002;Durand;Dora;Cadre forfait jours;\n").encode()
    r = admin.post("/admin/import", data={"csrf_token": admin.csrf}, files={"fichier": ("u.csv", csv, "text/csv")})
    assert "jours_forfait ignoré pour D001" in r.text
    par = {x.matricule: x for x in db.query(Utilisateur).filter(Utilisateur.matricule.like("D00%"))}
    assert par["D001"].statut == "employe" and par["D001"].jours_forfait is None
    assert par["D002"].forfait_jours and par["D002"].jours_forfait == 218


def test_rh_au_forfait_ne_voit_pas_ses_propres_durees(client_de, db, donnees):
    from app.services.temps import local_vers_utc
    rh = donnees["rh"]
    rh.statut, rh.jours_forfait = "cadre_forfait", 218
    j = aujourd_hui() - timedelta(days=2)
    db.add(Pointage(utilisateur_id=rh.id, type="entree", horodatage=local_vers_utc(j, time(8)), zone_statut="dans_zone"))
    db.add(Pointage(utilisateur_id=rh.id, type="sortie", horodatage=local_vers_utc(j, time(19)), zone_statut="dans_zone"))
    db.commit()
    c = client_de("rh")
    periode = f"periode=perso&debut={j.isoformat()}&fin={j.isoformat()}"
    detail, suivi = c.get(f"/equipe/{rh.id}?{periode}"), c.get(f"/equipe?{periode}")
    assert detail.status_code == suivi.status_code == 200
    assert "Jours travaillés" in detail.text and "11 h 00" not in detail.text
    assert rh.nom in suivi.text and "11 h 00" not in suivi.text


def test_suivi_heures_par_semaine_et_par_jour(client_de, db, donnees):
    from app.services.temps import local_vers_utc
    sal, sous = donnees["sal"], donnees["sous"]
    j = date(2026, 11, 18)  # mercredi, semaine 47
    for u in (sal, sous):
        for type_, h in (("entree", time(8)), ("sortie", time(15, 30))):
            db.add(Pointage(utilisateur_id=u.id, type=type_, horodatage=local_vers_utc(j, h), zone_statut="dans_zone"))
    sous.statut = "cadre_forfait"
    sal.manager_id = sous.manager_id = donnees["chef"].id
    db.commit()
    chef = client_de("chef")
    page = chef.get("/equipe?periode=perso&debut=2026-11-01&fin=2026-11-30&vue=semaine").text
    assert "<th class=\"num\" title=\"Semaine 47 de 2026\">S47</th>" in page
    assert page.count("7 h 30") == 2  # total et semaine 47 de SAL01 ; aucune durée pour le forfait jours
    assert ">1 j<" in page
    page = chef.get("/equipe?periode=perso&debut=2026-11-16&fin=2026-11-22&vue=jour").text
    assert "mer. 18/11/2026" in page and "✓" in page
    page = chef.get("/equipe?periode=3mois&vue=jour").text
    assert "limité à 31 jours" in page


def test_pas_de_manager_fiche_et_import(client_de, db, donnees):
    admin, chef = client_de("admin"), donnees["chef"]
    base = {"csrf_token": admin.csrf, "id": chef.id, "matricule": chef.matricule, "nom": chef.nom,
            "prenom": chef.prenom, "role": "manager", "statut": "cadre", "heures_hebdo": "", "actif": "on"}
    page = admin.get(f"/admin/utilisateurs/{chef.id}").text
    assert '<option value="aucun" >Pas de manager</option>' in page
    r = admin.post("/admin/utilisateurs/enregistrer", data={**base, "manager_id": "aucun"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    db.expire_all()
    assert db.get(Utilisateur, chef.id).sans_manager and db.get(Utilisateur, chef.id).manager_id is None
    assert '<option value="aucun" selected>Pas de manager</option>' in admin.get(f"/admin/utilisateurs/{chef.id}").text
    assert "Pas de manager" in admin.get("/admin/utilisateurs").text
    # Choisir un manager retire « Pas de manager ».
    admin.post("/admin/utilisateurs/enregistrer", data={**base, "manager_id": donnees["rh"].id})
    db.expire_all()
    assert not db.get(Utilisateur, chef.id).sans_manager and db.get(Utilisateur, chef.id).manager_id == donnees["rh"].id
    # « – » : manager non renseigné.
    admin.post("/admin/utilisateurs/enregistrer", data={**base, "manager_id": ""})
    db.expire_all()
    assert not db.get(Utilisateur, chef.id).sans_manager and db.get(Utilisateur, chef.id).manager_id is None

    csv = ("matricule;nom;prenom;matricule_manager\n"
           "D001;Dir;Dora;aucun\n"
           "D002;Equipe;Eli;D001\n"
           "D003;Vide;Val;\n").encode()
    admin.post("/admin/import", data={"csrf_token": admin.csrf}, files={"fichier": ("u.csv", csv, "text/csv")})
    par = {x.matricule: x for x in db.query(Utilisateur).filter(Utilisateur.matricule.like("D00%"))}
    assert par["D001"].sans_manager and par["D001"].manager_id is None
    assert par["D002"].manager_id == par["D001"].id and not par["D002"].sans_manager
    assert not par["D003"].sans_manager and par["D003"].manager_id is None
    # Réimport avec la colonne vide : « Pas de manager » est conservé.
    admin.post("/admin/import", data={"csrf_token": admin.csrf},
               files={"fichier": ("u.csv", b"matricule;nom;prenom;matricule_manager\nD001;Dir;Dora;\n", "text/csv")})
    db.expire_all()
    assert db.query(Utilisateur).filter_by(matricule="D001").one().sans_manager
    # Un manager donné ensuite retire « Pas de manager ».
    admin.post("/admin/import", data={"csrf_token": admin.csrf},
               files={"fichier": ("u.csv", b"matricule;nom;prenom;matricule_manager\nD001;Dir;Dora;D003\n", "text/csv")})
    db.expire_all()
    d1 = db.query(Utilisateur).filter_by(matricule="D001").one()
    assert not d1.sans_manager and d1.manager_id == par["D003"].id


def test_cumuls_reserves_a_l_encadrement(client_de, db, donnees):
    """Personne ne voit ses propres cumuls d'heures ; le manager, les RH et les admins voient ceux des autres."""
    from app.services.temps import local_vers_utc
    sal, chef = donnees["sal"], donnees["chef"]
    j = aujourd_hui() - timedelta(days=1)
    for qui in (sal, chef, donnees["rh"]):
        db.add(Pointage(utilisateur_id=qui.id, type="entree", horodatage=local_vers_utc(j, time(8)), zone_statut="dans_zone"))
        db.add(Pointage(utilisateur_id=qui.id, type="sortie", horodatage=local_vers_utc(j, time(15, 13)),
                        zone_statut="dans_zone"))
    db.commit()
    periode = f"periode=perso&debut={j.isoformat()}&fin={j.isoformat()}"
    # Le salarié : la durée du jour, mais ni total, ni théorique, ni écart.
    page = client_de("sal").get(f"/mes-badgeages?mois={j:%Y-%m}").text
    assert "7 h 13" in page and page.count("7 h 13") == 1
    assert "Durée badgée" not in page and "Durée théorique" not in page and "Écart" not in page
    assert "Jours travaillés" in page
    # Son manager voit tout.
    detail = client_de("chef").get(f"/equipe/{sal.id}?{periode}").text
    assert "Durée badgée" in detail and "Écart" in detail and detail.count("7 h 13") >= 3
    # Le manager sur ses propres badgeages : pas de cumul non plus.
    soi = client_de("chef").get(f"/equipe/{chef.id}?{periode}").text
    assert "Durée badgée" not in soi and "Durée théorique" not in soi
    # Suivi global des RH : leur propre ligne sans cumul, celles des autres avec.
    suivi = client_de("rh").get(f"/equipe?{periode}").text
    ligne_rh = suivi.split("RH01")[1].split("</tr>")[0]
    ligne_sal = suivi.split("SAL01")[1].split("</tr>")[0]
    assert "7 h 13" not in ligne_rh and "7 h 13" in ligne_sal


def test_contrat_36h45_saisie_et_affichage(client_de, db, donnees):
    admin, sal = client_de("admin"), donnees["sal"]
    assert float(db.get(Utilisateur, sal.id).heures_hebdo) == 36.75  # nouvelle valeur par défaut
    page = admin.get(f"/admin/utilisateurs/{sal.id}").text
    assert 'value="36h45"' in page
    base = {"csrf_token": admin.csrf, "id": sal.id, "matricule": sal.matricule, "nom": sal.nom, "prenom": sal.prenom,
            "role": "salarie", "statut": "employe", "actif": "on", "manager_id": donnees["chef"].id}
    r = admin.post("/admin/utilisateurs/enregistrer", data={**base, "heures_hebdo": "24h30"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    db.expire_all()
    assert float(db.get(Utilisateur, sal.id).heures_hebdo) == 24.5
    assert "24 h 30" in admin.get("/admin/utilisateurs").text
    # Contrat qui ne tombe pas sur une minute ronde : inchangé si le champ n'est pas modifié.
    sal.heures_hebdo = Decimal("20.01")
    db.commit()
    admin.post("/admin/utilisateurs/enregistrer", data={**base, "heures_hebdo": "20h01"})
    db.expire_all()
    assert db.get(Utilisateur, sal.id).heures_hebdo == Decimal("20.01")
    r = admin.post("/admin/utilisateurs/enregistrer", data={**base, "heures_hebdo": "36h75"})
    assert r.status_code == 400 and "36h45 ou 24h30" in r.text
    # Nouvelle fiche sans contrat saisi : 36 h 45.
    r = admin.post("/admin/utilisateurs/enregistrer", data={
        "csrf_token": admin.csrf, "matricule": "E001", "nom": "Neuf", "prenom": "Noé", "role": "salarie",
        "statut": "employe", "heures_hebdo": "", "actif": "on"}, follow_redirects=False)
    assert r.status_code in (200, 303), r.text
    assert float(db.query(Utilisateur).filter_by(matricule="E001").one().heures_hebdo) == 36.75
    # Import CSV au format heures et minutes.
    csv = "matricule;nom;prenom;statut;heures_hebdo\nE002;Imp;Ivy;employe;28h45\nE003;Imp;Ian;employe;\n".encode()
    admin.post("/admin/import", data={"csrf_token": admin.csrf}, files={"fichier": ("u.csv", csv, "text/csv")})
    par = {x.matricule: x for x in db.query(Utilisateur).filter(Utilisateur.matricule.in_(["E002", "E003"]))}
    assert float(par["E002"].heures_hebdo) == 28.75 and float(par["E003"].heures_hebdo) == 36.75


def test_pastilles_jours_d_affilee_orange_et_rouge(client_de, db, donnees):
    from app.services.temps import local_vers_utc
    sal = donnees["sal"]
    debut = aujourd_hui() - timedelta(days=10)
    for i in range(7):
        j = debut + timedelta(days=i)
        db.add(Pointage(utilisateur_id=sal.id, type="entree", horodatage=local_vers_utc(j, time(9)), zone_statut="dans_zone"))
        db.add(Pointage(utilisateur_id=sal.id, type="sortie", horodatage=local_vers_utc(j, time(12)), zone_statut="dans_zone"))
    db.commit()
    page = client_de("chef").get(f"/equipe/{sal.id}?periode=perso&debut={debut.isoformat()}&fin={aujourd_hui().isoformat()}").text
    assert '<span class="pastille vigilance">6 jours d&#39;affilée</span>' in page
    assert '<span class="pastille grave">7 jours d&#39;affilée ou plus</span>' in page
    assert '<span class="pastille grave">Repos insuffisant</span>' not in page
