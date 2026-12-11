"""Postes à cheval sur minuit : arrivée la veille au soir, départ le lendemain matin."""
from datetime import date, datetime, time, timedelta

from app.models import Pointage
from app.services.pointages import syntheses
from app.services.temps import local_vers_utc, vers_local

LUNDI = date(2026, 11, 16)
MARDI = LUNDI + timedelta(days=1)


def _heures(db, u):
    return [(p.type, vers_local(p.horodatage).strftime("%d %H:%M")) for p in
            db.query(Pointage).filter_by(utilisateur_id=u.id).order_by(Pointage.horodatage)]


def test_badgeage_d_un_poste_de_nuit(client_de, db, donnees, horloge):
    sal = donnees["sal"]
    c = client_de("sal")
    horloge(datetime(2026, 11, 16, 22, 0))
    assert c.post("/api/badger", json={"type": "entree"}, headers={"X-CSRF-Token": c.csrf}).status_code == 200
    # Après minuit : le bouton propose le départ et l'accueil montre le poste commencé la veille.
    horloge(datetime(2026, 11, 17, 6, 0))
    page = c.get("/").text
    assert 'data-type="sortie"' in page
    bloc = page.split('id="aujourdhui"')[1]
    assert "Arrivée :" in bloc and "la veille" in bloc
    assert c.post("/api/badger", json={"type": "sortie"}, headers={"X-CSRF-Token": c.csrf}).status_code == 200
    bloc = c.get("/").text.split('id="aujourdhui"')[1]
    assert "Départ :" in bloc and "6 h 00" in bloc and "Durée : 8 h 00" in bloc
    # Le soir même, nouvelle arrivée possible (une seule par jour : celle de mardi).
    horloge(datetime(2026, 11, 17, 22, 0))
    assert 'data-type="entree"' in c.get("/").text
    assert c.post("/api/badger", json={"type": "entree"}, headers={"X-CSRF-Token": c.csrf}).status_code == 200
    s = syntheses(db, [sal], LUNDI, MARDI)[0]
    assert s.journees[LUNDI].duree == timedelta(hours=8)  # rattaché au jour d'arrivée
    assert [p.en_cours for p in s.journees[MARDI].postes] == [True]


def test_oubli_du_depart_saisi_a_la_date_du_poste(client_de, db, donnees, horloge):
    sal = donnees["sal"]
    db.add(Pointage(utilisateur_id=sal.id, type="entree", horodatage=local_vers_utc(LUNDI, time(22)),
                    zone_statut="dans_zone"))
    db.commit()
    horloge(datetime(2026, 11, 17, 9, 0))
    c = client_de("sal")
    # Le salarié choisit la date du poste (lundi) et l'heure de départ (6 h) : départ placé mardi.
    r = c.post("/oubli", data={"csrf_token": c.csrf, "type": "sortie", "jour": LUNDI.isoformat(), "heure": "06:00",
                               "motif": "Oubli en partant"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert _heures(db, sal) == [("entree", "16 22:00"), ("sortie", "17 06:00")]
    s = syntheses(db, [sal], LUNDI, MARDI)[0]
    assert s.journees[LUNDI].duree == timedelta(hours=8) and MARDI not in s.journees


def test_oubli_du_depart_saisi_le_lendemain(client_de, db, donnees, horloge):
    sal = donnees["sal"]
    db.add(Pointage(utilisateur_id=sal.id, type="entree", horodatage=local_vers_utc(LUNDI, time(22)),
                    zone_statut="dans_zone"))
    db.commit()
    horloge(datetime(2026, 11, 17, 9, 0))
    c = client_de("sal")
    r = c.post("/oubli", data={"csrf_token": c.csrf, "type": "sortie", "jour": MARDI.isoformat(), "heure": "06:00",
                               "motif": "Oubli en partant"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert _heures(db, sal) == [("entree", "16 22:00"), ("sortie", "17 06:00")]


def test_oubli_de_l_arrivee_de_la_veille(client_de, db, donnees, horloge):
    sal = donnees["sal"]
    db.add(Pointage(utilisateur_id=sal.id, type="sortie", horodatage=local_vers_utc(MARDI, time(6)),
                    zone_statut="dans_zone"))
    db.commit()
    horloge(datetime(2026, 11, 17, 9, 0))
    c = client_de("sal")
    # Arrivée « 22 h » saisie à la date du jour : encore à venir, donc celle de la veille.
    r = c.post("/oubli", data={"csrf_token": c.csrf, "type": "entree", "jour": MARDI.isoformat(), "heure": "22:00",
                               "motif": "Oubli en arrivant"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert _heures(db, sal) == [("entree", "16 22:00"), ("sortie", "17 06:00")]


def test_ajout_par_le_manager_sur_la_ligne_du_poste(client_de, db, donnees, horloge):
    sal = donnees["sal"]
    arrivee = Pointage(utilisateur_id=sal.id, type="entree", horodatage=local_vers_utc(LUNDI, time(22)),
                       zone_statut="dans_zone")
    depart_isole = Pointage(utilisateur_id=sal.id, type="sortie", zone_statut="dans_zone",
                            horodatage=local_vers_utc(LUNDI + timedelta(days=3), time(6)))
    db.add_all([arrivee, depart_isole])
    db.commit()
    horloge(datetime(2026, 11, 20, 9, 0))
    chef = client_de("chef")
    page = chef.get(f"/equipe/{sal.id}?periode=perso&debut=2026-11-16&fin=2026-11-20").text
    assert f'name="reference" value="{arrivee.id}"' in page
    r = chef.post(f"/equipe/{sal.id}/ajout", data={
        "csrf_token": chef.csrf, "type": "sortie", "jour": LUNDI.isoformat(), "heure": "06:00", "motif": "Oubli",
        "reference": arrivee.id}, follow_redirects=False)
    assert r.status_code == 303
    # Arrivée du départ isolé de jeudi 6 h, saisie « jeudi 22 h » : placée mercredi 22 h.
    r = chef.post(f"/equipe/{sal.id}/ajout", data={
        "csrf_token": chef.csrf, "type": "entree", "jour": "2026-11-19", "heure": "22:00", "motif": "Oubli",
        "reference": depart_isole.id}, follow_redirects=False)
    assert r.status_code == 303
    assert _heures(db, sal) == [("entree", "16 22:00"), ("sortie", "17 06:00"),
                                ("entree", "18 22:00"), ("sortie", "19 06:00")]


def test_pas_de_changement_de_jour_hors_poste_de_nuit(db, donnees, horloge):
    """Sans arrivée ouverte plus tard dans la journée, la date choisie est respectée."""
    import pytest

    from app.services.pointages import ErreurMetier, saisie_manuelle
    sal = donnees["sal"]
    horloge(datetime(2026, 11, 17, 9, 0))
    p = saisie_manuelle(db, sal, "sortie", LUNDI, time(17), "Oubli")
    assert vers_local(p.horodatage).date() == LUNDI
    # Départ sans arrivée possible au lendemain (au-delà de la durée maximale) : contrôle habituel.
    db.add(Pointage(utilisateur_id=sal.id, type="entree", horodatage=local_vers_utc(MARDI, time(8)),
                    zone_statut="dans_zone"))
    db.commit()
    with pytest.raises(ErreurMetier):
        saisie_manuelle(db, sal, "sortie", MARDI, time(7), "Oubli")


def test_depart_a_la_bonne_date_non_decale(client_de, db, donnees, horloge):
    """Départ de mardi 6 h oublié alors que l'arrivée de mardi 22 h est déjà badgée : il complète
    le poste de lundi soir, sans être déplacé au mercredi (relecture)."""
    sal = donnees["sal"]
    for jour in (LUNDI, MARDI):
        db.add(Pointage(utilisateur_id=sal.id, type="entree", horodatage=local_vers_utc(jour, time(22)),
                        zone_statut="dans_zone"))
    db.commit()
    horloge(datetime(2026, 11, 17, 22, 30))
    c = client_de("sal")
    r = c.post("/oubli", data={"csrf_token": c.csrf, "type": "sortie", "jour": MARDI.isoformat(), "heure": "06:00",
                               "motif": "Oubli en partant"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert _heures(db, sal) == [("entree", "16 22:00"), ("sortie", "17 06:00"), ("entree", "17 22:00")]


def test_pause_badgee_non_decalee(db, donnees, horloge):
    from app.services import parametres as P
    from app.services.pointages import saisie_manuelle
    sal = donnees["sal"]
    P.ecrire(db, "paires_max_par_jour", 2)
    for h in (5, 17):
        db.add(Pointage(utilisateur_id=sal.id, type="entree", horodatage=local_vers_utc(MARDI, time(h)),
                        zone_statut="dans_zone"))
    db.commit()
    horloge(datetime(2026, 11, 17, 18, 0))
    p = saisie_manuelle(db, sal, "sortie", MARDI, time(9), "Oubli")
    assert vers_local(p.horodatage).date() == MARDI
