"""Suivi des badgeages : managers (leur équipe), RH et administrateurs (vue globale)."""
from datetime import date, time, timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Etablissement, Pointage, Utilisateur
from app.security import AccesRefuse, exiger_vue_globale, utilisateur_connecte, verifier_csrf
from app.services import parametres as P
from app.services.export import exporter_excel
from app.services.nuit import exporter_heures_nuit
from app.services.semaines import (
    SEMAINES_A_VALIDER,
    annuler_validation,
    charger_validations,
    etats_semaines,
    peut_valider_semaine,
    semaines_a_valider,
    valider_semaine,
)
from app.services.pointages import (
    ErreurMetier,
    ajout_par_responsable,
    date_min_correction,
    ids_equipe,
    journees_en_liste,
    modifier_pointage,
    peut_corriger,
    peut_valider,
    peut_voir,
    supprimer_pointage,
    syntheses,
    valider_saisie,
)
from app.services.temps import ajouter_mois, aujourd_hui, fin_de_mois, format_date, format_heure_fr
from app.templating import PERIODES, mois_entre, periode, rediriger, rendre

router = APIRouter()

# Affichage du suivi global : totaux de la période, ou une colonne par semaine ou par jour.
VUES = {"totaux": "Totaux", "semaine": "Par semaine", "jour": "Par jour"}
JOURS_MAX_VUE_JOUR = 31


def _perimetre(db: Session, u: Utilisateur, etablissement: int | None, manager: int | None,
               q: str | None, inclure_inactifs: bool = False) -> list[Utilisateur]:
    requete = select(Utilisateur).order_by(Utilisateur.nom, Utilisateur.prenom)
    if not u.vue_globale:
        ids = ids_equipe(db, u)
        if not ids:
            raise AccesRefuse()
        requete = requete.where(Utilisateur.id.in_(ids))
    if not inclure_inactifs:
        requete = requete.where(Utilisateur.actif.is_(True))
    if etablissement:
        requete = requete.where(Utilisateur.etablissement_id == etablissement)
    if manager:
        requete = requete.where(Utilisateur.manager_id == manager)
    if q:
        motif = f"%{q.strip()}%"
        requete = requete.where(Utilisateur.nom.ilike(motif) | Utilisateur.prenom.ilike(motif)
                                | Utilisateur.matricule.ilike(motif))
    return list(db.scalars(requete))


def _filtres(request: Request) -> dict:
    qp = request.query_params

    def entier(cle):
        v = qp.get(cle)
        return int(v) if v and v.isdigit() else None

    code, debut, fin = periode(qp.get("periode"), qp.get("debut"), qp.get("fin"))
    vue = qp.get("vue") if qp.get("vue") in VUES else "totaux"
    return {"periode": code, "debut": debut, "fin": fin, "etablissement": entier("etablissement"),
            "manager": entier("manager"), "q": qp.get("q") or "", "alertes": qp.get("alertes") == "1", "vue": vue}



def _colonnes(f: dict) -> tuple[list, str | None]:
    """Colonnes du détail par semaine ou par jour (jusqu'à aujourd'hui) ; message si la période est trop longue."""
    debut, fin = f["debut"], min(f["fin"], aujourd_hui())
    if f["vue"] == "totaux" or fin < debut:
        return [], None
    if f["vue"] == "jour":
        if (fin - debut).days + 1 > JOURS_MAX_VUE_JOUR:
            return [], (f"L'affichage par jour est limité à {JOURS_MAX_VUE_JOUR} jours : "
                        "choisissez une période plus courte ou l'affichage par semaine.")
        return [debut + timedelta(days=i) for i in range((fin - debut).days + 1)], None
    semaines, j = [], debut
    while j <= fin:
        semaines.append(j.isocalendar()[:2])
        j += timedelta(days=7 - j.weekday())
    return semaines, None


@router.get("/equipe")
def suivi(request: Request, u: Utilisateur = Depends(utilisateur_connecte), db: Session = Depends(get_db)):
    f = _filtres(request)
    utilisateurs = _perimetre(db, u, f["etablissement"], f["manager"], f["q"])
    lignes = syntheses(db, utilisateurs, f["debut"], f["fin"])
    if f["alertes"]:
        lignes = [s for s in lignes if s.nb_alertes_graves]
    mois = mois_entre(f["debut"], f["fin"])
    managers = db.scalars(
        select(Utilisateur).where(Utilisateur.id.in_(select(Utilisateur.manager_id).where(
            Utilisateur.manager_id.is_not(None)))).order_by(Utilisateur.nom)).all() if u.vue_globale else []
    en_attente = _saisies_en_attente(db, u)
    equipe = _equipe_directe(db, u)
    colonnes, message_vue = _colonnes(f)
    precedent = ajouter_mois(aujourd_hui().year, aujourd_hui().month, -1)
    return rendre(request, "equipe/suivi.html", f=f, lignes=lignes, mois_nuit="%d-%02d" % precedent,
                  mois=mois if len(mois) > 1 and f["vue"] == "totaux" else [],
                  VUES=VUES, colonnes=colonnes, message_vue=message_vue,
                  PERIODES=PERIODES, managers=managers, nb_en_attente=len(en_attente),
                  nb_semaines_a_valider=len(semaines_a_valider(db, u, equipe)),
                  etablissements=db.scalars(select(Etablissement).order_by(Etablissement.nom)).all(),
                  requete=request.url.query)


def _etats(db: Session, lignes: list, debut: date, fin: date) -> dict:
    """Validation des semaines de chaque ligne d'export, par identifiant puis par lundi."""
    validations = charger_validations(db, [s.utilisateur.id for s in lignes], debut, fin)
    return {s.utilisateur.id: etats_semaines(s, validations) for s in lignes}


@router.get("/equipe/export.xlsx")
def export(request: Request, u: Utilisateur = Depends(utilisateur_connecte), db: Session = Depends(get_db)):
    f = _filtres(request)
    lignes = syntheses(db, _perimetre(db, u, f["etablissement"], f["manager"], f["q"]), f["debut"], f["fin"])
    if f["alertes"]:
        lignes = [s for s in lignes if s.nb_alertes_graves]
    flux = exporter_excel(lignes, f["debut"], f["fin"], mois_entre(f["debut"], f["fin"]),
                          durees_forfait=u.vue_globale, etats=_etats(db, lignes, f["debut"], f["fin"]))
    nom = f"badgeages_{f['debut']:%Y%m%d}_{f['fin']:%Y%m%d}.xlsx"
    return StreamingResponse(flux, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f'attachment; filename="{nom}"'})


@router.get("/equipe/heures-nuit.xlsx")
def export_heures_nuit(request: Request, mois: str = "", u: Utilisateur = Depends(exiger_vue_globale),
                       db: Session = Depends(get_db)):
    """Relevé mensuel des heures de nuit pour la paie (RH et administrateurs)."""
    j = aujourd_hui()
    try:
        annee, m = (int(x) for x in mois.split("-"))
        date(annee, m, 1)
    except (ValueError, OverflowError):  # mois absent ou invalide : le mois précédent (paie)
        annee, m = ajouter_mois(j.year, j.month, -1)
    debut, fin = date(annee, m, 1), fin_de_mois(annee, m)
    f = _filtres(request)
    concernes = [x for x in _perimetre(db, u, f["etablissement"], f["manager"], f["q"], inclure_inactifs=True)
                 if not x.forfait_jours]
    regles = P.tous(db)
    lignes = [s for s in syntheses(db, concernes, debut, fin) if s.utilisateur.actif or s.journees_periode]
    flux = exporter_heures_nuit(lignes, annee, m, fin, regles["heures_nuit_debut"], regles["heures_nuit_fin"],
                                etats=_etats(db, lignes, debut, fin))
    nom = f"heures_de_nuit_{annee}_{m:02d}.xlsx"
    return StreamingResponse(flux, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f'attachment; filename="{nom}"'})


def _cible(db: Session, u: Utilisateur, uid: int) -> Utilisateur:
    cible = db.get(Utilisateur, uid)
    if cible is None:
        raise HTTPException(404)
    if not peut_voir(db, u, cible):
        raise AccesRefuse()
    return cible


@router.get("/equipe/{uid}")
def detail(uid: int, request: Request, u: Utilisateur = Depends(utilisateur_connecte),
           db: Session = Depends(get_db)):
    cible = _cible(db, u, uid)
    f = _filtres(request)
    s = syntheses(db, [cible], f["debut"], f["fin"])[0]
    etats = etats_semaines(s, charger_validations(db, [cible.id], f["debut"], f["fin"]))
    return rendre(request, "equipe/detail.html", cible=cible, s=s, f=f, jours=journees_en_liste(s),
                  etats=etats, valider_semaines=peut_valider_semaine(db, u, cible),
                  durees=(u.vue_globale and u.id != cible.id) or not cible.forfait_jours,
                  PERIODES=PERIODES, corriger=peut_corriger(db, u, cible), valider=peut_valider(db, u, cible),
                  retour=request.url.query, aujourdhui=aujourd_hui().isoformat(),
                  date_min=limite.isoformat() if (limite := date_min_correction(u)) else "")


def _pointage(db: Session, u: Utilisateur, pid: int, droit) -> Pointage:
    p = db.get(Pointage, pid)
    if p is None:
        raise HTTPException(404)
    if not droit(db, u, p.utilisateur):
        raise AccesRefuse()
    return p


def _retour(uid: int, retour: str) -> str:
    return f"/equipe/{uid}" + (f"?{retour}" if retour else "")


@router.post("/equipe/{uid}/ajout", dependencies=[Depends(verifier_csrf)])
def ajout(uid: int, type: str = Form(...), jour: date = Form(...), heure: time = Form(...),
          motif: str = Form(""), retour: str = Form(""), reference: str = Form(""),
          u: Utilisateur = Depends(utilisateur_connecte), db: Session = Depends(get_db)):
    cible = _cible(db, u, uid)
    if not peut_corriger(db, u, cible):
        raise AccesRefuse()
    present = db.get(Pointage, int(reference)) if reference.isdigit() else None
    try:
        p = ajout_par_responsable(db, u, cible, type, jour, heure, motif, present)
    except ErreurMetier as e:
        return rediriger(_retour(uid, retour), str(e), "erreur")
    libelle = "Arrivée" if p.type == "entree" else "Départ"
    return rediriger(_retour(uid, retour), f"{libelle} ajouté{'e' if p.type == 'entree' else ''} le "
                                           f"{format_date(p.horodatage)} à {format_heure_fr(p.horodatage)}.")


@router.post("/pointages/{pid}/modifier", dependencies=[Depends(verifier_csrf)])
def modifier(pid: int, type: str = Form(""), jour: date = Form(...), heure: time = Form(...),
             motif: str = Form(""), retour: str = Form(""), u: Utilisateur = Depends(utilisateur_connecte),
             db: Session = Depends(get_db)):
    p = _pointage(db, u, pid, peut_corriger)
    try:
        modifier_pointage(db, u, p, type, jour, heure, motif)
    except ErreurMetier as e:
        return rediriger(_retour(p.utilisateur_id, retour), str(e), "erreur")
    return rediriger(_retour(p.utilisateur_id, retour), "Badgeage corrigé.")


@router.post("/pointages/{pid}/supprimer", dependencies=[Depends(verifier_csrf)])
def supprimer(pid: int, motif: str = Form(""), retour: str = Form(""),
              u: Utilisateur = Depends(utilisateur_connecte), db: Session = Depends(get_db)):
    p = _pointage(db, u, pid, peut_corriger)
    uid = p.utilisateur_id
    try:
        supprimer_pointage(db, u, p, motif)
    except ErreurMetier as e:
        return rediriger(_retour(uid, retour), str(e), "erreur")
    return rediriger(_retour(uid, retour), "Badgeage supprimé.")


def _saisies_en_attente(db: Session, u: Utilisateur) -> list[Pointage]:
    requete = (select(Pointage).where(Pointage.statut_validation == "en_attente", Pointage.utilisateur_id != u.id)
               .order_by(Pointage.horodatage))
    if not u.vue_globale:
        ids = ids_equipe(db, u)
        if not ids:
            return []
        requete = requete.where(Pointage.utilisateur_id.in_(ids))
    return list(db.scalars(requete))


def _equipe_directe(db: Session, u: Utilisateur) -> list[Utilisateur]:
    """Salariés dont u valide les semaines (son équipe, selon le paramètre de visibilité)."""
    ids = ids_equipe(db, u)
    return list(db.scalars(select(Utilisateur).where(Utilisateur.id.in_(ids)))) if ids else []


@router.get("/validations")
def validations(request: Request, u: Utilisateur = Depends(utilisateur_connecte), db: Session = Depends(get_db)):
    equipe = _equipe_directe(db, u)
    return rendre(request, "equipe/validations.html", saisies=_saisies_en_attente(db, u),
                  actif=P.lire(db, "validation_manager"), semaines=semaines_a_valider(db, u, equipe),
                  nb_semaines=SEMAINES_A_VALIDER)


@router.post("/equipe/{uid}/semaines/{lundi}/valider", dependencies=[Depends(verifier_csrf)])
def valider_une_semaine(uid: int, lundi: date, retour: str = Form(""), u: Utilisateur = Depends(utilisateur_connecte),
                        db: Session = Depends(get_db)):
    cible = _cible(db, u, uid)
    url = retour if retour.startswith("/") and not retour.startswith("//") else _retour(uid, retour)
    try:
        valider_semaine(db, u, cible, lundi)
    except ErreurMetier as e:
        return rediriger(url, str(e), "erreur")
    return rediriger(url, f"Semaine du {format_date(lundi)} de {cible.nom_complet} validée.")


@router.post("/equipe/{uid}/semaines/{lundi}/annuler", dependencies=[Depends(verifier_csrf)])
def annuler_une_semaine(uid: int, lundi: date, retour: str = Form(""), u: Utilisateur = Depends(exiger_vue_globale),
                        db: Session = Depends(get_db)):
    cible = _cible(db, u, uid)
    try:
        annuler_validation(db, u, cible, lundi)
    except ErreurMetier as e:
        return rediriger(_retour(uid, retour), str(e), "erreur")
    return rediriger(_retour(uid, retour), f"Validation de la semaine du {format_date(lundi)} annulée : "
                                           "la semaine peut de nouveau être corrigée.")


@router.post("/pointages/{pid}/valider", dependencies=[Depends(verifier_csrf)])
def valider(pid: int, decision: str = Form(...), commentaire: str = Form(""), retour: str = Form("/validations"),
            u: Utilisateur = Depends(utilisateur_connecte), db: Session = Depends(get_db)):
    p = _pointage(db, u, pid, peut_valider)
    cible = retour if retour.startswith("/") and not retour.startswith("//") else "/validations"
    try:
        valider_saisie(db, u, p, decision == "valider", commentaire)
    except ErreurMetier as e:
        return rediriger(cible, str(e), "erreur")
    return rediriger(cible, "Saisie validée." if decision == "valider" else "Saisie refusée.")
