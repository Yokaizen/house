"""Validation des semaines par le manager, verrouillage et exports RH."""
from datetime import date, datetime, time, timedelta
from io import BytesIO

import pytest
from openpyxl import load_workbook

from app.models import Audit, Pointage, ValidationSemaine
from app.services.pointages import ErreurMetier
from app.services.semaines import annuler_validation, valider_semaine
from app.services.temps import local_vers_utc

LUNDI = date(2026, 11, 16)  # semaine 47
MAINTENANT = datetime(2026, 11, 25, 10, 0)  # mercredi de la semaine suivante


def _poste(db, u, jour, h1=9, h2=17, **kw):
    db.add(Pointage(utilisateur_id=u.id, type="entree", horodatage=local_vers_utc(jour, time(h1)),
                    zone_statut="dans_zone", **kw))
    db.add(Pointage(utilisateur_id=u.id, type="sortie", horodatage=local_vers_utc(jour, time(h2)),
                    zone_statut="dans_zone"))


@pytest.fixture
def semaine(db, donnees, horloge):
    horloge(MAINTENANT)
    for i in range(4):
        _poste(db, donnees["sal"], LUNDI + timedelta(days=i))
    db.commit()
    return donnees


def test_manager_valide_et_la_semaine_est_verrouillee(client_de, db, semaine):
    sal = semaine["sal"]
    chef = client_de("chef")
    url = f"/equipe/{sal.id}?periode=perso&debut=2026-11-16&fin=2026-11-22"
    assert "Valider la semaine" in chef.get(url).text
    r = chef.post(f"/equipe/{sal.id}/semaines/2026-11-16/valider", data={"csrf_token": chef.csrf, "retour": url[1:].split("?")[1]},
                  follow_redirects=False)
    assert r.status_code == 303
    v = db.query(ValidationSemaine).one()
    assert v.lundi == LUNDI and v.valide_par_id == semaine["chef"].id
    page = chef.get(url).text
    assert "Validée par Test Chef" in page and "Valider la semaine" not in page
    assert "Semaine validée" in page  # plus de bouton de correction sur les lignes
    assert db.query(Audit).filter_by(action="validation_semaine").count() == 1
    # Le salarié voit que la semaine est validée et ne peut plus y saisir d'oubli.
    sal_c = client_de("sal")
    assert "Validée par Test Chef" in sal_c.get("/mes-badgeages?mois=2026-11").text
    r = sal_c.post("/oubli", data={"csrf_token": sal_c.csrf, "type": "entree", "jour": "2026-11-20", "heure": "09:00",
                                   "motif": "Oubli"})
    assert r.status_code == 400 and "a été validée par Test Chef" in r.text
    # Le manager non plus.
    r = chef.post(f"/equipe/{sal.id}/ajout", data={"csrf_token": chef.csrf, "type": "entree", "jour": "2026-11-20",
                                                    "heure": "09:00", "motif": "Oubli"}, follow_redirects=False)
    assert db.query(Pointage).count() == 8
    p = db.query(Pointage).order_by(Pointage.horodatage).first()
    origine = p.horodatage
    chef.post(f"/pointages/{p.id}/modifier", data={"csrf_token": chef.csrf, "type": "entree", "jour": "2026-11-16",
                                                   "heure": "08:00", "motif": "Erreur"})
    chef.post(f"/pointages/{p.id}/supprimer", data={"csrf_token": chef.csrf, "motif": "Doublon"})
    db.expire_all()
    assert db.query(Pointage).count() == 8 and db.get(Pointage, p.id).horodatage == origine
    # Les RH peuvent corriger, puis annuler la validation pour rendre la main au manager.
    rh = client_de("rh")
    rh.post(f"/equipe/{sal.id}/ajout", data={"csrf_token": rh.csrf, "type": "entree", "jour": "2026-11-20",
                                              "heure": "09:00", "motif": "Oubli"})
    assert db.query(Pointage).count() == 9
    assert "Annuler la validation" in rh.get(url).text
    r = rh.post(f"/equipe/{sal.id}/semaines/2026-11-16/annuler", data={"csrf_token": rh.csrf}, follow_redirects=False)
    assert r.status_code == 303 and db.query(ValidationSemaine).count() == 0
    assert db.query(Audit).filter_by(action="annulation_validation_semaine").count() == 1
    chef.post(f"/equipe/{sal.id}/ajout", data={"csrf_token": chef.csrf, "type": "sortie", "jour": "2026-11-20",
                                                "heure": "17:00", "motif": "Oubli"})
    assert db.query(Pointage).count() == 10


def test_semaines_qui_ne_peuvent_pas_etre_validees(db, semaine):
    sal, chef, autre = semaine["sal"], semaine["chef"], semaine["autre"]
    with pytest.raises(ErreurMetier, match="une fois terminée"):
        valider_semaine(db, chef, sal, LUNDI + timedelta(days=7))  # semaine en cours
    with pytest.raises(ErreurMetier, match="Semaine invalide"):
        valider_semaine(db, chef, sal, LUNDI + timedelta(days=1))
    with pytest.raises(ErreurMetier, match="ne pouvez pas"):
        valider_semaine(db, sal, sal, LUNDI)  # soi-même
    with pytest.raises(ErreurMetier, match="ne pouvez pas"):
        valider_semaine(db, chef, autre, LUNDI)  # hors de son équipe
    with pytest.raises(ErreurMetier, match="Seuls les RH"):
        annuler_validation(db, chef, sal, LUNDI)
    # Une saisie en attente bloque la validation.
    db.add(Pointage(utilisateur_id=sal.id, type="entree", horodatage=local_vers_utc(LUNDI + timedelta(days=4), time(9)),
                    source="manuel", statut_validation="en_attente", motif="Oubli"))
    db.commit()
    with pytest.raises(ErreurMetier, match="Une saisie attend d'être validée"):
        valider_semaine(db, chef, sal, LUNDI)
    # « Pas de manager » : sans objet, personne ne valide.
    chef.sans_manager = True
    db.commit()
    with pytest.raises(ErreurMetier, match="ne pouvez pas"):
        valider_semaine(db, semaine["rh"], chef, LUNDI)
    # Les RH peuvent valider une semaine terminée et sans saisie en attente.
    _poste(db, autre, LUNDI)
    db.commit()
    assert valider_semaine(db, semaine["rh"], autre, LUNDI).valide_par_id == semaine["rh"].id
    with pytest.raises(ErreurMetier, match="déjà validée"):
        valider_semaine(db, semaine["rh"], autre, LUNDI)


def test_page_validations(client_de, db, semaine):
    sal = semaine["sal"]
    chef = client_de("chef")
    assert "1 semaine(s) à valider" in chef.get("/equipe").text
    page = chef.get("/validations").text
    assert "Semaine 47, du 16/11/2026 au 22/11/2026" in page
    r = chef.post(f"/equipe/{sal.id}/semaines/2026-11-16/valider",
                  data={"csrf_token": chef.csrf, "retour": "/validations"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/validations")
    assert "Aucune semaine à valider." in chef.get("/validations").text


def test_exports_indiquent_la_validation(client_de, db, semaine):
    sal, chef = semaine["sal"], semaine["chef"]
    # Poste de nuit la semaine suivante (non validée) et un la semaine validée.
    db.add(Pointage(utilisateur_id=sal.id, type="entree", horodatage=local_vers_utc(LUNDI + timedelta(days=4), time(22)),
                    zone_statut="dans_zone"))
    db.add(Pointage(utilisateur_id=sal.id, type="sortie", horodatage=local_vers_utc(LUNDI + timedelta(days=5), time(6)),
                    zone_statut="dans_zone"))
    _poste(db, sal, LUNDI - timedelta(days=7))
    chef.sans_manager = True
    db.commit()
    valider_semaine(db, chef, sal, LUNDI)
    rh = client_de("rh")
    wb = load_workbook(BytesIO(rh.get("/equipe/export.xlsx?periode=perso&debut=2026-11-09&fin=2026-11-22").content))
    entetes = [c.value for c in wb["Synthèse"][4]]
    lignes = {r[0].value: {entetes[i]: c.value for i, c in enumerate(r)} for r in wb["Synthèse"].iter_rows(min_row=5)
              if r[0].value}
    assert lignes["SAL01"]["Semaines validées"] == "1 / 2"
    assert lignes["CHEF"]["Semaines validées"] == "Sans objet"
    sem = {(r[0].value, r[3].value): r[9].value for r in wb["Semaines"].iter_rows(min_row=5) if r[0].value}
    assert sem[("SAL01", 47)].startswith("Validée par Test Chef le")
    assert sem[("SAL01", 46)] == "Non validée"
    assert sem[("AUTRE", 47)] == "Sans badgeage"
    wb = load_workbook(BytesIO(rh.get("/equipe/heures-nuit.xlsx?mois=2026-11").content))
    entetes = [c.value for c in wb["Heures de nuit"][4]]
    lignes = {r[0].value: {entetes[i]: c.value for i, c in enumerate(r)} for r in wb["Heures de nuit"].iter_rows(min_row=5)
              if r[0].value}
    assert lignes["SAL01"]["Semaines validées"] == "1 / 1"
    detail = [r for r in wb["Détail"].iter_rows(min_row=5, values_only=True) if r[0] == "SAL01"]
    assert detail[0][8].startswith("Validée par Test Chef")


def test_verrou_sur_ses_propres_badgeages_et_reappariement(client_de, db, semaine, horloge):
    """Un RH ne modifie pas sa propre semaine validée ; une suppression qui ré-apparie un poste
    d'une semaine validée est refusée au manager (relecture)."""
    from app.services.pointages import saisie_manuelle, supprimer_pointage
    rh, chef, sal = semaine["rh"], semaine["chef"], semaine["sal"]
    rh.manager_id = chef.id
    _poste(db, rh, LUNDI)
    db.commit()
    valider_semaine(db, chef, rh, LUNDI)
    with pytest.raises(ErreurMetier, match="a été validée"):
        saisie_manuelle(db, rh, "entree", LUNDI + timedelta(days=2), time(9), "Oubli")
    # Dimanche 22 h (semaine 47) sans départ ; lundi 1 h (arrivée en double) et 6 h (semaine 48).
    dimanche = LUNDI + timedelta(days=6)
    db.add(Pointage(utilisateur_id=sal.id, type="entree", horodatage=local_vers_utc(dimanche, time(22)),
                    zone_statut="dans_zone"))
    double = Pointage(utilisateur_id=sal.id, type="entree", zone_statut="dans_zone",
                      horodatage=local_vers_utc(dimanche + timedelta(days=1), time(1)))
    db.add(double)
    db.add(Pointage(utilisateur_id=sal.id, type="sortie", zone_statut="dans_zone",
                    horodatage=local_vers_utc(dimanche + timedelta(days=1), time(6))))
    db.commit()
    valider_semaine(db, chef, sal, LUNDI)
    with pytest.raises(ErreurMetier, match="a été validée"):
        supprimer_pointage(db, chef, double, "Doublon")
    supprimer_pointage(db, semaine["rh"], double, "Doublon")  # les RH le peuvent
