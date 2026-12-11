from datetime import date, time

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Utilisateur
from app.security import utilisateur_connecte, verifier_csrf
from app.services import parametres as P
from app.services.pointages import (
    ErreurMetier,
    badger,
    detecter_appareil,
    etat_courant,
    journees_en_liste,
    lieux_autorises,
    peut_corriger,
    saisie_a_valider,
    saisie_manuelle,
    syntheses,
)
from app.services.semaines import charger_validations, etats_semaines
from app.services.temps import ajouter_mois, aujourd_hui, fin_de_mois, format_date, format_heure_fr, vers_local
from app.templating import rediriger, rendre

router = APIRouter()


@router.get("/")
def accueil(request: Request, u: Utilisateur = Depends(utilisateur_connecte), db: Session = Depends(get_db)):
    regles = P.tous(db)
    etat = etat_courant(db, u, regles)
    j = aujourd_hui()
    s = syntheses(db, [u], j, j)[0]
    # Postes du jour, y compris un poste de nuit commencé la veille et terminé (ou en cours) aujourd'hui.
    postes = [p for jour in sorted(s.journees) for p in s.journees[jour].postes
              if any(vers_local(x.horodatage).date() == j for x in p.pointages) or p.en_cours]
    return rendre(request, "salarie/badger.html", etat=etat, postes=postes,
                  sans_lieu=not lieux_autorises(db, u, regles))


class DemandeBadge(BaseModel):
    type: str = Field(pattern="^(entree|sortie)$")
    latitude: float | None = None
    longitude: float | None = None
    precision: float | None = Field(default=None, ge=0)
    appareil: str | None = None


@router.post("/api/badger", dependencies=[Depends(verifier_csrf)])
def api_badger(
    demande: DemandeBadge,
    request: Request,
    u: Utilisateur = Depends(utilisateur_connecte),
    db: Session = Depends(get_db),
):
    appareil = detecter_appareil(demande.appareil, request.headers.get("user-agent"))
    try:
        p = badger(db, u, demande.type, demande.latitude, demande.longitude, demande.precision, appareil)
    except ErreurMetier as e:
        return JSONResponse({"erreur": str(e)}, status_code=409)
    # La position reçue n'est ni stockée ni renvoyée : seul le résultat l'est.
    return {"type": p.type, "heure": format_heure_fr(p.horodatage), "zone": p.zone_statut, "lieu": p.lieu}


@router.get("/mes-badgeages")
def mes_badgeages(request: Request, mois: str | None = None, u: Utilisateur = Depends(utilisateur_connecte),
                  db: Session = Depends(get_db)):
    j = aujourd_hui()
    try:
        annee, m = (int(x) for x in (mois or "").split("-"))
        date(annee, m, 1)
    except ValueError:
        annee, m = j.year, j.month
    debut, fin = date(annee, m, 1), fin_de_mois(annee, m)
    s = syntheses(db, [u], debut, fin)[0]
    prec, suiv = ajouter_mois(annee, m, -1), ajouter_mois(annee, m, 1)
    return rendre(request, "salarie/historique.html", s=s, jours=journees_en_liste(s), annee=annee, mois=m,
                  etats=etats_semaines(s, charger_validations(db, [u.id], debut, fin)),
                  corriger_soi=peut_corriger(db, u, u), durees=not u.forfait_jours,
                  prec=f"{prec[0]}-{prec[1]:02d}",
                  suiv=f"{suiv[0]}-{suiv[1]:02d}" if date(*suiv, 1) <= j else None)


def _validation(db: Session, u: Utilisateur) -> bool:
    return saisie_a_valider(u, P.tous(db))


@router.get("/oubli")
def page_oubli(request: Request, u: Utilisateur = Depends(utilisateur_connecte), db: Session = Depends(get_db)):
    return rendre(request, "salarie/oubli.html", jours_max=P.lire(db, "saisie_manuelle_jours_max"),
                  validation=_validation(db, u), aujourdhui=aujourd_hui().isoformat())


@router.post("/oubli", dependencies=[Depends(verifier_csrf)])
def oubli(
    request: Request,
    type: str = Form(...),
    jour: date = Form(...),
    heure: time = Form(...),
    motif: str = Form(""),
    u: Utilisateur = Depends(utilisateur_connecte),
    db: Session = Depends(get_db),
):
    try:
        p = saisie_manuelle(db, u, type, jour, heure, motif)
    except ErreurMetier as e:
        return rendre(request, "salarie/oubli.html", statut=400, erreur=str(e),
                      jours_max=P.lire(db, "saisie_manuelle_jours_max"), validation=_validation(db, u),
                      aujourdhui=aujourd_hui().isoformat(), valeurs={"type": type, "jour": jour, "heure": heure,
                                                                     "motif": motif})
    libelle = "Arrivée" if p.type == "entree" else "Départ"
    quand = f"{libelle} du {format_date(p.horodatage)} à {format_heure_fr(p.horodatage)}"
    msg = f"Saisie enregistrée ({quand})" + (" : elle sera visible après validation par votre manager."
                                             if p.statut_validation == "en_attente" else ".")
    jour = vers_local(p.horodatage).date()
    return rediriger(f"/mes-badgeages?mois={jour:%Y-%m}", msg)


@router.get("/confidentialite")
def confidentialite(request: Request, db: Session = Depends(get_db),
                    u: Utilisateur = Depends(utilisateur_connecte)):
    return rendre(request, "salarie/confidentialite.html", regles=P.tous(db))
