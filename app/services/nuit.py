"""Heures de nuit pour la paie : durée des postes comprise dans la plage de nuit paramétrée.

Concernés : employés, agents de maîtrise et cadres hors forfait (pas les cadres au forfait jours).
"""
from datetime import date, datetime, time, timedelta
from io import BytesIO

from openpyxl import Workbook

from app.models import STATUTS
from app.services.export import _FORMAT_H, _entete_feuille, _h, _sous_titre, _tableau
from app.services.pointages import Synthese
from app.services.semaines import EtatSemaine, resume
from app.services.temps import format_heure, libelle_mois, local_vers_utc, lundi_de, vers_local, vers_utc


def duree_nuit(debut: datetime, fin: datetime, heure_debut: int, heure_fin: int) -> timedelta:
    """Part de [debut, fin] comprise dans la plage de nuit (heures locales), passage de minuit compris."""
    debut, fin = vers_utc(debut), vers_utc(fin)
    if heure_debut == heure_fin or fin <= debut:
        return timedelta()
    total = timedelta()
    jour = vers_local(debut).date() - timedelta(days=1)
    while local_vers_utc(jour, time(0)) < fin:
        lendemain = jour + timedelta(days=1) if heure_debut > heure_fin else jour
        plage_debut = local_vers_utc(jour, time(heure_debut))
        plage_fin = local_vers_utc(lendemain, time(heure_fin))
        chevauchement = min(fin, plage_fin) - max(debut, plage_debut)
        if chevauchement > timedelta():
            total += chevauchement
        jour += timedelta(days=1)
    return total


def lignes_nuit(s: Synthese, heure_debut: int, heure_fin: int) -> list[tuple[date, object, timedelta]]:
    """(jour, poste, heures de nuit) des postes complets de la période ayant des heures de nuit."""
    res = []
    for j in s.journees_periode:
        for poste in j.postes:
            if poste.debut and poste.fin:
                d = duree_nuit(poste.debut, poste.fin, heure_debut, heure_fin)
                if d > timedelta():
                    res.append((j.jour, poste, d))
    return res


def _remarque(poste) -> str:
    """Signale les badgeages à vérifier avant la paie : saisis à la main, corrigés ou en attente."""
    pointages = [p for p in (poste.entree, poste.sortie) if p is not None]
    notes = []
    if any(p.statut_validation == "en_attente" for p in pointages):
        notes.append("Saisie à valider")
    if any(p.source == "manuel" for p in pointages):
        notes.append("Saisie manuelle")
    if any(p.source == "correction" for p in pointages):
        notes.append("Correction")
    return ", ".join(notes)


def exporter_heures_nuit(lignes: list[Synthese], annee: int, mois: int, fin: date,
                         heure_debut: int, heure_fin: int,
                         etats: dict[int, dict[date, EtatSemaine]] | None = None) -> BytesIO:
    """etats : validation des semaines de chaque salarié (par identifiant, puis par lundi)."""
    etats = etats or {}
    wb = Workbook()
    ws = wb.active
    ws.title = "Heures de nuit"
    debut = date(annee, mois, 1)
    _entete_feuille(ws, f"Heures de nuit : {libelle_mois(annee, mois)}", debut, fin)
    synthese, detail = [], []
    for s in lignes:
        u = s.utilisateur
        nuits = lignes_nuit(s, heure_debut, heure_fin)
        total = sum((d for _, _, d in nuits), timedelta())
        etats_u = etats.get(u.id, {})
        # Validation : seulement les semaines où il y a des heures de nuit à payer.
        semaines_nuit = {lundi_de(jour) for jour, _, _ in nuits}
        synthese.append([u.matricule, u.nom, u.prenom, STATUTS.get(u.statut, ""),
                         u.etablissement.nom if u.etablissement else "", u.manager.nom_complet if u.manager else "",
                         _h(total), len({jour for jour, _, _ in nuits}),
                         resume({k: e for k, e in etats_u.items() if k in semaines_nuit})])
        for jour, poste, d in nuits:
            e = etats_u.get(lundi_de(jour))
            detail.append([u.matricule, u.nom, u.prenom, jour, format_heure(poste.debut), format_heure(poste.fin),
                           _h(poste.duree), _h(d), e.detail() if e else "", _remarque(poste)])
    _tableau(ws, 4, ["Matricule", "Nom", "Prénom", "Statut", "Établissement", "Manager", "Heures de nuit",
                     "Jours avec heures de nuit", "Semaines validées"], synthese, {7: _FORMAT_H},
             [12, 18, 16, 20, 18, 22, 12, 12, 12])
    note = ws.cell(len(synthese) + 6, 1,
                   f"Plage de nuit : de {heure_debut} h à {heure_fin} h. Postes complets (arrivée et départ) "
                   "rattachés au jour de l'arrivée. Cadres au forfait jours exclus. Semaines validées : semaines "
                   "avec des heures de nuit validées par le manager / semaines terminées (« Sans objet » : sans "
                   "manager).")
    note.font = _sous_titre

    wd = wb.create_sheet("Détail")
    _entete_feuille(wd, f"Heures de nuit : détail, {libelle_mois(annee, mois)}", debut, fin)
    _tableau(wd, 4, ["Matricule", "Nom", "Prénom", "Jour", "Arrivée", "Départ", "Durée du poste", "Heures de nuit",
                     "Semaine", "Remarque"],
             detail, {4: "DD/MM/YYYY", 7: _FORMAT_H, 8: _FORMAT_H}, [12, 18, 16, 12, 9, 9, 12, 12, 34, 22])
    flux = BytesIO()
    wb.save(flux)
    flux.seek(0)
    return flux
