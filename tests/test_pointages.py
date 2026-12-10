from datetime import date, datetime, time, timedelta, timezone

import pytest

from app.models import Pointage
from app.services import parametres as P
from app.services.pointages import (
    ErreurMetier,
    apparier,
    construire_journees,
    etat_courant,
    ids_equipe,
    saisie_manuelle,
    syntheses,
)
from app.services.temps import aujourd_hui, local_vers_utc

DUREE_MAX = timedelta(hours=16)


def pt(type_, jour, h, m=0, **kw):
    return Pointage(type=type_, horodatage=local_vers_utc(jour, time(h, m)), source=kw.pop("source", "badge"),
                    zone_statut=kw.pop("zone", "dans_zone"), statut_validation=kw.pop("statut", "valide"), **kw)


def test_poste_de_nuit_rattache_au_jour_d_arrivee():
    j = date(2026, 3, 2)
    postes = apparier([pt("entree", j, 22), pt("sortie", j + timedelta(days=1), 6)], DUREE_MAX)
    assert len(postes) == 1
    assert postes[0].jour == j
    assert postes[0].duree == timedelta(hours=8)


def test_depart_manquant_et_arrivee_manquante():
    j = date(2026, 3, 2)
    postes = apparier([pt("entree", j, 8), pt("entree", j + timedelta(days=1), 8),
                       pt("sortie", j + timedelta(days=1), 17), pt("sortie", j + timedelta(days=2), 17)],
                      DUREE_MAX, maintenant=datetime(2026, 3, 10, tzinfo=timezone.utc))
    assert [(bool(p.entree), bool(p.sortie)) for p in postes] == [(True, False), (True, True), (False, True)]


def test_saisie_refusee_ignoree():
    j = date(2026, 3, 2)
    postes = apparier([pt("entree", j, 8), pt("sortie", j, 12, statut="refuse"), pt("sortie", j, 17)], DUREE_MAX)
    assert postes[0].duree == timedelta(hours=9)


def test_alertes_repos_et_duree():
    regles = {k.cle: k.defaut for k in P.DEFINITIONS}
    j = date(2026, 3, 2)
    postes = apparier([pt("entree", j, 6), pt("sortie", j, 18),
                       pt("entree", j + timedelta(days=1), 2), pt("sortie", j + timedelta(days=1), 10, zone="hors_zone")],
                      DUREE_MAX)
    journees = construire_journees(postes, regles)
    assert "duree_jour" in journees[j].alertes
    lendemain = journees[j + timedelta(days=1)]
    assert "repos" in lendemain.alertes and "hors_zone" in lendemain.alertes
    assert lendemain.repos_avant == timedelta(hours=8)


def test_perimetre_manager(db, donnees):
    chef, sal, sous = donnees["chef"], donnees["sal"], donnees["sous"]
    assert ids_equipe(db, chef) == {sal.id}
    assert ids_equipe(db, chef, niveaux=2) == {sal.id, sous.id}


def test_etat_et_limite_d_une_paire(db, donnees):
    sal = donnees["sal"]
    assert etat_courant(db, sal).prochain == "entree"
    maintenant = datetime.now(timezone.utc)
    db.add_all([Pointage(utilisateur_id=sal.id, type="entree", horodatage=maintenant - timedelta(minutes=2)),
                Pointage(utilisateur_id=sal.id, type="sortie", horodatage=maintenant - timedelta(minutes=1))])
    db.commit()
    if (maintenant - timedelta(minutes=2)).astimezone().date() == aujourd_hui():
        assert etat_courant(db, sal).prochain is None
        P.ecrire(db, "paires_max_par_jour", 2)
        db.commit()
        assert etat_courant(db, sal).prochain == "entree"


def test_saisie_manuelle_controles(db, donnees):
    sal = donnees["sal"]
    with pytest.raises(ErreurMetier):
        saisie_manuelle(db, sal, "entree", aujourd_hui() - timedelta(days=30), time(8), "oubli")
    with pytest.raises(ErreurMetier):
        saisie_manuelle(db, sal, "entree", aujourd_hui() - timedelta(days=1), time(8), "")
    p = saisie_manuelle(db, sal, "entree", aujourd_hui() - timedelta(days=1), time(8), "Téléphone déchargé")
    assert p.source == "manuel" and p.statut_validation == "valide" and p.zone_statut == "non_applicable"
    P.ecrire(db, "validation_manager", True)
    db.commit()
    p2 = saisie_manuelle(db, sal, "sortie", aujourd_hui() - timedelta(days=1), time(17), "Oubli")
    assert p2.statut_validation == "en_attente"


def test_synthese_contrat(db, donnees):
    sal = donnees["sal"]
    lundi = date(2026, 3, 2)
    for i in range(5):
        j = lundi + timedelta(days=i)
        db.add_all([Pointage(utilisateur_id=sal.id, type="entree", horodatage=local_vers_utc(j, time(9))),
                    Pointage(utilisateur_id=sal.id, type="sortie", horodatage=local_vers_utc(j, time(17)))])
    db.commit()
    s = syntheses(db, [sal], lundi, lundi + timedelta(days=6))[0]
    assert s.duree == timedelta(hours=40)
    assert s.duree_attendue == timedelta(hours=36.75)  # contrat par défaut : 36 h 45
    assert s.ecart == timedelta(hours=3.25)
    assert s.jours_travailles == 5


def test_saisie_oubli_depart_avant_arrivee_refuse(db, donnees):
    sal, j = donnees["sal"], aujourd_hui() - timedelta(days=2)
    saisie_manuelle(db, sal, "entree", j, time(9), "Oubli")
    with pytest.raises(ErreurMetier, match="ne peut pas être avant l'arrivée"):
        saisie_manuelle(db, sal, "sortie", j, time(8), "Oubli")
    assert saisie_manuelle(db, sal, "sortie", j, time(17), "Oubli").type == "sortie"


def test_saisie_oubli_doublon_refuse(db, donnees):
    sal, j = donnees["sal"], aujourd_hui() - timedelta(days=2)
    saisie_manuelle(db, sal, "entree", j, time(9), "Oubli")
    with pytest.raises(ErreurMetier, match="existe déjà"):
        saisie_manuelle(db, sal, "entree", j, time(9), "Oubli")


def test_saisie_oubli_journee_complete_refusee(db, donnees):
    sal, j = donnees["sal"], aujourd_hui() - timedelta(days=2)
    saisie_manuelle(db, sal, "entree", j, time(9), "Oubli")
    saisie_manuelle(db, sal, "sortie", j, time(12), "Oubli")
    with pytest.raises(ErreurMetier, match="déjà complète"):
        saisie_manuelle(db, sal, "entree", j, time(14), "Oubli")
    with pytest.raises(ErreurMetier, match="déjà complète"):
        saisie_manuelle(db, sal, "sortie", j, time(18), "Oubli")
    # Avec deux arrivées autorisées par jour, la pause badgée passe.
    P.ecrire(db, "paires_max_par_jour", 2)
    db.commit()
    saisie_manuelle(db, sal, "entree", j, time(14), "Oubli")
    saisie_manuelle(db, sal, "sortie", j, time(18), "Oubli")


def test_saisie_oubli_poste_de_nuit_accepte(db, donnees):
    sal, j = donnees["sal"], aujourd_hui() - timedelta(days=3)
    saisie_manuelle(db, sal, "entree", j, time(21, 45), "Oubli")
    saisie_manuelle(db, sal, "entree", j + timedelta(days=1), time(21, 45), "Oubli")
    # Le départ de 5 h 30 ferme le poste de la veille : accepté malgré l'arrivée du soir.
    saisie_manuelle(db, sal, "sortie", j + timedelta(days=1), time(5, 30), "Oubli")


def test_saisie_refusee_par_manager_ne_compte_pas(db, donnees):
    sal, j = donnees["sal"], aujourd_hui() - timedelta(days=2)
    p = saisie_manuelle(db, sal, "entree", j, time(9), "Oubli")
    p.statut_validation = "refuse"
    db.commit()
    saisie_manuelle(db, sal, "entree", j, time(9), "Oubli")


def test_coherence_des_ajouts_et_corrections_du_manager(db, donnees):
    from app.services.pointages import ajout_par_responsable, modifier_pointage
    chef, sal, j = donnees["chef"], donnees["sal"], aujourd_hui() - timedelta(days=2)
    arrivee = ajout_par_responsable(db, chef, sal, "entree", j, time(9), "Oubli")
    with pytest.raises(ErreurMetier, match="existe déjà"):
        ajout_par_responsable(db, chef, sal, "entree", j, time(9), "Oubli")
    depart = ajout_par_responsable(db, chef, sal, "sortie", j, time(17), "Oubli")
    # Corriger le départ avant l'arrivée : refusé ; corriger l'heure de l'arrivée : accepté.
    with pytest.raises(ErreurMetier, match="ne peut pas être avant"):
        modifier_pointage(db, chef, depart, None, j, time(8), "Erreur")
    modifier_pointage(db, chef, arrivee, None, j, time(9, 30), "Heure exacte")
    # Avec deux arrivées par jour, un badgeage au milieu d'un poste complet est refusé.
    P.ecrire(db, "paires_max_par_jour", 2)
    db.commit()
    with pytest.raises(ErreurMetier, match="au milieu d'un poste"):
        ajout_par_responsable(db, chef, sal, "entree", j, time(12), "Pause")
    ajout_par_responsable(db, chef, sal, "entree", j, time(18), "Retour")


def test_alertes_rattachees_a_la_ligne_concernee():
    regles = {**{d.cle: d.defaut for d in P.DEFINITIONS}, "paires_max_par_jour": 2}
    j = date(2026, 3, 3)
    veille = [pt("entree", j - timedelta(days=1), 8), pt("sortie", j - timedelta(days=1), 23)]
    jour = [pt("entree", j, 6), pt("sortie", j, 12), pt("entree", j, 13), pt("sortie", j, 21, zone="hors_zone")]
    postes = apparier(veille + jour, DUREE_MAX, maintenant=datetime(2026, 3, 10, tzinfo=timezone.utc))
    journee = construire_journees(postes, regles)[j]
    matin, apres_midi = journee.postes
    assert matin.alertes == ["repos"]  # 7 h de repos avant la première arrivée
    assert apres_midi.alertes == ["hors_zone", "duree_jour", "amplitude"]  # départ hors zone, 14 h de travail
    assert set(journee.alertes) == {"repos", "hors_zone", "duree_jour", "amplitude"}


def test_alerte_repos_sur_la_ligne_de_la_premiere_arrivee():
    regles = {**{d.cle: d.defaut for d in P.DEFINITIONS}, "paires_max_par_jour": 2}
    j = date(2026, 3, 3)
    pts = [pt("entree", j - timedelta(days=1), 8), pt("sortie", j - timedelta(days=1), 22),
           pt("sortie", j, 1), pt("entree", j, 6), pt("sortie", j, 12)]
    postes = apparier(pts, DUREE_MAX, maintenant=datetime(2026, 3, 10, tzinfo=timezone.utc))
    journee = construire_journees(postes, regles)[j]
    depart_seul, matin = journee.postes
    assert depart_seul.entree is None
    assert "repos" not in depart_seul.alertes and "repos" in matin.alertes


def test_semaines_sans_badgeage_affichees(db, donnees):
    from datetime import date as d
    sal = donnees["sal"]
    sal.cree_le = datetime(2026, 9, 1, tzinfo=timezone.utc)
    db.commit()
    s = syntheses(db, [sal], d(2026, 11, 1), d(2026, 11, 30))[0]
    semaines = s.semaines()
    assert [x["numero"] for x in semaines] == [44, 45, 46, 47, 48, 49]
    assert all(x["duree"] == timedelta() for x in semaines)
    assert semaines[2]["contrat"] == timedelta(hours=36.75)


def test_semaines_vides_limitees_a_la_presence_du_salarie(db, donnees):
    """Pas de semaine à 0 h avant la création du compte ni après la date de sortie."""
    from datetime import date as d
    sal = donnees["sal"]
    sal.cree_le = datetime(2026, 11, 10, 9, tzinfo=timezone.utc)  # semaine 46
    sal.date_sortie = d(2026, 11, 20)                              # semaine 47
    db.commit()
    s = syntheses(db, [sal], d(2026, 11, 1), d(2026, 11, 30))[0]
    assert [x["numero"] for x in s.semaines()] == [46, 47]


def test_lecture_et_affichage_des_heures_de_contrat():
    from decimal import Decimal
    from app.services.temps import format_contrat, lire_heures
    for texte in ("36h45", "36 h 45", "36H45", "36:45", "36,75", "36.75"):
        assert lire_heures(texte) == Decimal("36.75"), texte
    assert lire_heures("35") == Decimal("35") and lire_heures("24h30") == Decimal("24.50") and lire_heures("35h") == 35
    for texte in ("", "  ", "abc", "36h75", "nan", "inf", "1e1", "1_0", "36,755"):
        assert lire_heures(texte) is None, texte
    assert format_contrat(Decimal("36.75")) == "36 h 45" and format_contrat(Decimal("35")) == "35 h 00"
    assert format_contrat(Decimal("24.5"), saisie=True) == "24h30"


def test_alertes_jours_travailles_d_affilee(db, donnees):
    """6e jour d'affilée : orange ; 7e et suivants : rouge. Le décompte ne s'arrête pas au dimanche
    et tient compte des jours qui précèdent la période affichée."""
    from app.services.pointages import ALERTES_GRAVES, ALERTES_ORANGE
    sal = donnees["sal"]
    mercredi = date(2026, 3, 4)
    for i in range(8):  # du mercredi au mercredi suivant
        j = mercredi + timedelta(days=i)
        db.add_all([Pointage(utilisateur_id=sal.id, type="entree", horodatage=local_vers_utc(j, time(9))),
                    Pointage(utilisateur_id=sal.id, type="sortie", horodatage=local_vers_utc(j, time(12)))])
    # Après un jour de repos, le décompte repart à 1.
    j = mercredi + timedelta(days=9)
    db.add_all([Pointage(utilisateur_id=sal.id, type="entree", horodatage=local_vers_utc(j, time(9))),
                Pointage(utilisateur_id=sal.id, type="sortie", horodatage=local_vers_utc(j, time(12)))])
    db.commit()
    # Période qui commence le lundi : les jours d'avant (mercredi → dimanche) comptent quand même.
    lundi = date(2026, 3, 9)
    s = syntheses(db, [sal], lundi, lundi + timedelta(days=6))[0]
    rangs = {j: s.journees[j].jours_affilee for j in sorted(s.journees) if j >= mercredi}
    assert list(rangs.values()) == [1, 2, 3, 4, 5, 6, 7, 8, 1]
    alertes = {j: [a for a in s.journees[j].alertes if a.startswith("jours_")] for j in s.journees}
    assert alertes[date(2026, 3, 9)] == ["jours_6"]
    assert alertes[date(2026, 3, 10)] == ["jours_7"] and alertes[date(2026, 3, 11)] == ["jours_7"]
    assert alertes[date(2026, 3, 13)] == []
    assert "jours_6" in ALERTES_ORANGE and {"jours_6", "jours_7", "repos"} <= ALERTES_GRAVES
    assert s.compte_alertes()["jours_7"] == 2


def test_jours_d_affilee_aussi_pour_le_forfait_jours(db, donnees):
    sal = donnees["sal"]
    sal.statut = "cadre_forfait"
    lundi = date(2026, 3, 2)
    for i in range(7):
        j = lundi + timedelta(days=i)
        db.add_all([Pointage(utilisateur_id=sal.id, type="entree", horodatage=local_vers_utc(j, time(9))),
                    Pointage(utilisateur_id=sal.id, type="sortie", horodatage=local_vers_utc(j, time(12)))])
    db.commit()
    s = syntheses(db, [sal], lundi, lundi + timedelta(days=6))[0]
    assert "jours_7" in s.journees[lundi + timedelta(days=6)].alertes
