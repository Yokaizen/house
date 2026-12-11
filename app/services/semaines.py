"""Validation des semaines par le manager.

Le manager valide chaque semaine terminée (du lundi au dimanche) des salariés de son équipe.
Une semaine validée est verrouillée : plus d'oubli, d'ajout ni de correction, sauf par les RH
et les administrateurs, qui peuvent aussi annuler la validation. Les personnes « Pas de manager »
(membres du CODIR) n'ont pas de semaines à valider : « Sans objet ».
"""
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Utilisateur, ValidationSemaine
from app.services.audit import journaliser
from app.services.pointages import ErreurMetier, Synthese, peut_valider, syntheses
from app.services.temps import aujourd_hui, format_date, lundi_de, maintenant_utc

LIBELLES = {
    "validee": "Validée",
    "non_validee": "Non validée",
    "sans_objet": "Sans objet",
    "en_cours": "Semaine en cours",
}
# Nombre de semaines terminées proposées sur la page « Validations ».
SEMAINES_A_VALIDER = 5


@dataclass
class EtatSemaine:
    lundi: date
    statut: str  # validee | non_validee | sans_objet | en_cours
    validation: ValidationSemaine | None = None
    bloquant: str | None = None  # raison qui empêche de valider (saisie à valider, poste en cours)
    badgeages: bool = False  # au moins un badgeage dans la semaine

    @property
    def libelle(self) -> str:
        return LIBELLES[self.statut]

    @property
    def dimanche(self) -> date:
        return self.lundi + timedelta(days=6)

    @property
    def validable(self) -> bool:
        return self.statut == "non_validee" and self.bloquant is None

    def detail(self) -> str:
        """Libellé complet pour les exports : « Validée par X le JJ/MM/AAAA »."""
        if self.statut == "validee" and self.validation:
            par = f" par {self.validation.valide_par.nom_complet}" if self.validation.valide_par else ""
            return f"Validée{par} le {format_date(self.validation.valide_le)}"
        return self.libelle


def charger_validations(db: Session, ids: list[int], debut: date,
                        fin: date) -> dict[tuple[int, date], ValidationSemaine]:
    """Validations des semaines qui touchent la période [debut, fin], par (utilisateur, lundi)."""
    res: dict[tuple[int, date], ValidationSemaine] = {}
    for i in range(0, len(ids), 500):
        for v in db.scalars(select(ValidationSemaine).where(
                ValidationSemaine.utilisateur_id.in_(ids[i:i + 500]),
                ValidationSemaine.lundi >= lundi_de(debut), ValidationSemaine.lundi <= fin)):
            res[(v.utilisateur_id, v.lundi)] = v
    return res


def etats_semaines(s: Synthese, validations: dict[tuple[int, date], ValidationSemaine]) -> dict[date, EtatSemaine]:
    """État de validation de chaque semaine qui touche la période de la synthèse, par lundi."""
    u = s.utilisateur
    lundi, fin = lundi_de(s.debut), lundi_de(s.fin)
    etats: dict[date, EtatSemaine] = {}
    while lundi <= fin:
        jours = [s.journees[j] for j in s.journees if lundi <= j < lundi + timedelta(days=7)]
        v = validations.get((u.id, lundi))
        if v:
            statut = "validee"
        elif u.sans_manager:
            statut = "sans_objet"
        elif lundi + timedelta(days=7) > aujourd_hui():
            statut = "en_cours"
        else:
            statut = "non_validee"
        bloquant = None
        postes = [p for j in jours for p in j.postes]
        if any(x.statut_validation == "en_attente" for p in postes for x in p.pointages):
            bloquant = "Une saisie attend d'être validée"
        elif any(p.en_cours for p in postes):
            bloquant = "Un poste est en cours"
        etats[lundi] = EtatSemaine(lundi, statut, v, bloquant, bool(postes))
        lundi += timedelta(days=7)
    return etats


def peut_valider_semaine(db: Session, acteur: Utilisateur, cible: Utilisateur) -> bool:
    """Le manager (N+1, ou N+2 selon le paramètre), les RH et les administrateurs ; jamais soi-même,
    ni pour une personne « Pas de manager »."""
    return not cible.sans_manager and peut_valider(db, acteur, cible)


def valider_semaine(db: Session, acteur: Utilisateur, cible: Utilisateur, lundi: date) -> ValidationSemaine:
    if lundi.weekday() != 0:
        raise ErreurMetier("Semaine invalide.")
    if not peut_valider_semaine(db, acteur, cible):
        raise ErreurMetier("Vous ne pouvez pas valider les semaines de cette personne.")
    s = syntheses(db, [cible], lundi, lundi + timedelta(days=6))[0]
    etat = etats_semaines(s, charger_validations(db, [cible.id], lundi, lundi))[lundi]
    if etat.statut == "validee":
        raise ErreurMetier("Cette semaine est déjà validée.")
    if etat.statut == "en_cours":
        raise ErreurMetier("Une semaine se valide une fois terminée, après le dimanche.")
    if etat.bloquant:
        raise ErreurMetier(f"{etat.bloquant} : la semaine ne peut pas encore être validée.")
    v = ValidationSemaine(utilisateur_id=cible.id, lundi=lundi, valide_par_id=acteur.id, valide_le=maintenant_utc())
    db.add(v)
    try:
        db.flush()
    except IntegrityError:  # double clic : la même validation vient d'être enregistrée
        db.rollback()
        raise ErreurMetier("Cette semaine est déjà validée.") from None
    journaliser(db, acteur, "validation_semaine", "utilisateur", cible.id, None,
                {"semaine_du": lundi.isoformat()})
    db.commit()
    return v


def annuler_validation(db: Session, acteur: Utilisateur, cible: Utilisateur, lundi: date) -> None:
    """Réservé aux RH et aux administrateurs : déverrouille la semaine."""
    if not acteur.vue_globale:
        raise ErreurMetier("Seuls les RH et les administrateurs peuvent annuler la validation d'une semaine.")
    v = db.scalar(select(ValidationSemaine).where(ValidationSemaine.utilisateur_id == cible.id,
                                                  ValidationSemaine.lundi == lundi))
    if v is None:
        raise ErreurMetier("Cette semaine n'est pas validée.")
    journaliser(db, acteur, "annulation_validation_semaine", "utilisateur", cible.id,
                {"semaine_du": lundi.isoformat(), "valide_par_id": v.valide_par_id,
                 "valide_le": v.valide_le.isoformat() if v.valide_le else None}, None)
    db.delete(v)
    db.commit()


def semaines_a_valider(db: Session, acteur: Utilisateur,
                       equipe: list[Utilisateur]) -> list[tuple[Utilisateur, EtatSemaine]]:
    """Semaines terminées récentes, avec des badgeages et pas encore validées, des personnes de l'équipe
    (equipe : résultat de ids_equipe pour l'acteur)."""
    # equipe = les salariés de l'acteur (ids_equipe) : il peut valider leurs semaines, sauf « Pas de manager ».
    cibles = [u for u in equipe if u.actif and not u.sans_manager and u.id != acteur.id]
    if not cibles:
        return []
    fin = lundi_de(aujourd_hui()) - timedelta(days=1)  # dernier dimanche
    debut = fin - timedelta(days=7 * SEMAINES_A_VALIDER - 1)
    validations = charger_validations(db, [u.id for u in cibles], debut, fin)
    res = []
    for s in syntheses(db, cibles, debut, fin):
        for e in etats_semaines(s, validations).values():
            if e.statut == "non_validee" and e.badgeages:
                res.append((s.utilisateur, e))
    res.sort(key=lambda x: (x[1].lundi, x[0].nom, x[0].prenom))
    return res


def resume(etats: dict[date, EtatSemaine]) -> str:
    """Résumé pour une ligne d'export : « 3 / 4 », « Sans objet » ou « – »."""
    a_valider = [e for e in etats.values() if e.badgeages and e.statut in ("validee", "non_validee")]
    if any(e.statut == "sans_objet" for e in etats.values()):
        return "Sans objet"
    if not a_valider:
        return "–"
    return f"{sum(e.statut == 'validee' for e in a_valider)} / {len(a_valider)}"
