from datetime import date, time, timedelta
from io import BytesIO

from openpyxl import load_workbook

from app.models import Pointage
from app.services.nuit import duree_nuit
from app.services.temps import local_vers_utc

J = date(2026, 11, 16)


def h(jour, heure, minute=0):
    return local_vers_utc(jour, time(heure, minute))


def test_plage_par_defaut_22_6(db):
    from app.services import parametres as P
    assert (P.lire(db, "heures_nuit_debut"), P.lire(db, "heures_nuit_fin")) == (22, 6)
    assert duree_nuit(h(J, 21), h(J + timedelta(days=1), 7), 22, 6) == timedelta(hours=8)


def test_plage_0_6():
    assert duree_nuit(h(J, 21, 45), h(J + timedelta(days=1), 5, 30), 0, 6) == timedelta(hours=5, minutes=30)
    assert duree_nuit(h(J, 8), h(J, 17), 0, 6) == timedelta()
    assert duree_nuit(h(J, 4), h(J, 12), 0, 6) == timedelta(hours=2)


def test_plage_passant_minuit():
    assert duree_nuit(h(J, 20), h(J + timedelta(days=1), 7), 21, 6) == timedelta(hours=9)
    assert duree_nuit(h(J, 5), h(J, 22), 21, 6) == timedelta(hours=2)  # 5 h-6 h et 21 h-22 h


def test_poste_a_cheval_sur_deux_nuits_et_plage_vide():
    assert duree_nuit(h(J, 3), h(J + timedelta(days=1), 2), 0, 6) == timedelta(hours=5)
    assert duree_nuit(h(J, 21), h(J + timedelta(days=1), 5), 4, 4) == timedelta()


def test_export_heures_de_nuit(client_de, db, donnees):
    sal, sous = donnees["sal"], donnees["sous"]
    sous.statut = "cadre_forfait"
    for u in (sal, sous):
        db.add(Pointage(utilisateur_id=u.id, type="entree", horodatage=h(J, 21, 45), zone_statut="dans_zone"))
        db.add(Pointage(utilisateur_id=u.id, type="sortie", horodatage=h(J + timedelta(days=1), 5, 30),
                        zone_statut="dans_zone"))
    db.commit()
    assert client_de("chef").get("/equipe/heures-nuit.xlsx?mois=2026-11").status_code == 403
    rh = client_de("rh")
    assert "Relevé des heures de nuit" in rh.get("/equipe").text
    r = rh.get("/equipe/heures-nuit.xlsx?mois=2026-11")
    assert r.status_code == 200
    wb = load_workbook(BytesIO(r.content))
    ws = wb["Heures de nuit"]
    entetes = [c.value for c in ws[4]]
    lignes = {row[0].value: {entetes[i]: c.value for i, c in enumerate(row)} for row in ws.iter_rows(min_row=5)
              if row[0].value}
    assert lignes["SAL01"]["Heures de nuit"] == timedelta(hours=7, minutes=30)  # plage par défaut 22 h – 6 h
    assert lignes["SAL01"]["Jours avec heures de nuit"] == 1
    assert "SAL02" not in lignes  # cadre au forfait jours exclu
    assert lignes["CHEF"]["Heures de nuit"] == timedelta()
    assert wb["Détail"]["A5"].value == "SAL01"


def test_export_heures_de_nuit_mois_invalide_et_acces(client_de, db, donnees):
    from app.services.temps import ajouter_mois, aujourd_hui, libelle_mois
    assert client_de("sal").get("/equipe/heures-nuit.xlsx?mois=2026-11").status_code == 403
    rh = client_de("rh")
    j = aujourd_hui()
    precedent = ajouter_mois(j.year, j.month, -1)
    assert f'value="{precedent[0]}-{precedent[1]:02d}"' in rh.get("/equipe").text
    for mois in ("", "n'importe-quoi", "2026-13", "99999999999999999999-01"):
        r = rh.get(f"/equipe/heures-nuit.xlsx?mois={mois}")
        assert r.status_code == 200, mois
        assert libelle_mois(*precedent) in load_workbook(BytesIO(r.content))["Heures de nuit"]["A1"].value


def test_export_heures_de_nuit_signale_les_saisies_a_verifier(client_de, db, donnees):
    sal = donnees["sal"]
    db.add(Pointage(utilisateur_id=sal.id, type="entree", horodatage=h(J, 22, 0), zone_statut="dans_zone"))
    db.add(Pointage(utilisateur_id=sal.id, type="sortie", horodatage=h(J + timedelta(days=1), 4, 0),
                    source="manuel", zone_statut="non_applicable", statut_validation="en_attente", motif="Oubli"))
    db.commit()
    r = client_de("rh").get("/equipe/heures-nuit.xlsx?mois=2026-11")
    detail = load_workbook(BytesIO(r.content))["Détail"]
    entetes = [c.value for c in detail[4]]
    ligne = {entetes[i]: c.value for i, c in enumerate(detail[5])}
    assert ligne["Remarque"] == "Saisie à valider, Saisie manuelle"
