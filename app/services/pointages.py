"""Logique de badgeage : enregistrement, appariement arrivée/départ,
journées, totaux, comparaison au contrat et alertes."""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import HEURES_DEFAUT, Etablissement, Pointage, Utilisateur, ValidationSemaine
from app.services import parametres as P
from app.services.audit import journaliser, instantane
from app.services.geo import Lieu, evaluer_zone, type_du_lieu
from app.services.temps import (
    ajouter_mois,
    aujourd_hui,
    debut_jour_utc,
    format_date,
    format_heure_fr,
    jours_ouvres,
    lundi_de,
    local_vers_utc,
    maintenant_utc,
    vers_local,
    vers_utc,
)


class ErreurMetier(Exception):
    pass


# ---------------------------------------------------------------------------
# Lieux autorisés et badgeage
# ---------------------------------------------------------------------------

def lieux_autorises(db: Session, u: Utilisateur, regles: dict | None = None) -> list[Lieu]:
    regles = regles or P.tous(db)
    lieux: list[Lieu] = []
    requete = select(Etablissement).where(Etablissement.actif.is_(True))
    if not regles["tous_sites_autorises"]:
        requete = requete.where(Etablissement.id == u.etablissement_id)
    for e in db.scalars(requete):
        if e.localise:
            lieux.append(Lieu(e.latitude, e.longitude, e.rayon_m or regles["rayon_defaut_m"]))
    if u.teletravail_autorise and u.domicile_localise:
        lieux.append(Lieu(u.domicile_lat, u.domicile_lon, u.domicile_rayon_m or regles["rayon_defaut_m"],
                          "domicile"))
    return lieux


def _pointages_valides(db: Session, utilisateur_id: int, depuis: datetime):
    return db.scalars(
        select(Pointage)
        .where(Pointage.utilisateur_id == utilisateur_id, Pointage.horodatage >= depuis,
               Pointage.statut_validation != "refuse")
        .order_by(Pointage.horodatage)
    ).all()


@dataclass
class EtatBadge:
    prochain: str | None  # "entree", "sortie" ou None si la journée est terminée
    dernier: Pointage | None
    arrivees_du_jour: int
    max_arrivees: int


def etat_courant(db: Session, u: Utilisateur, regles: dict | None = None) -> EtatBadge:
    regles = regles or P.tous(db)
    duree_max = timedelta(hours=regles["duree_max_poste_h"])
    maintenant = maintenant_utc()
    recents = _pointages_valides(db, u.id, debut_jour_utc(aujourd_hui() - timedelta(days=2)))
    dernier = recents[-1] if recents else None

    if dernier and dernier.type == "entree" and maintenant - vers_utc(dernier.horodatage) <= duree_max:
        return EtatBadge("sortie", dernier, 0, regles["paires_max_par_jour"])

    jour = aujourd_hui()
    arrivees = sum(1 for p in recents if p.type == "entree" and vers_local(p.horodatage).date() == jour)
    prochain = "entree" if arrivees < regles["paires_max_par_jour"] else None
    return EtatBadge(prochain, dernier, arrivees, regles["paires_max_par_jour"])


def detecter_appareil(indication: str | None, user_agent: str | None) -> str:
    if indication in ("mobile", "ordinateur"):
        return indication
    ua = (user_agent or "").lower()
    return "mobile" if any(m in ua for m in ("mobi", "android", "iphone", "ipad")) else "ordinateur"


def badger(
    db: Session,
    u: Utilisateur,
    type_attendu: str,
    latitude: float | None,
    longitude: float | None,
    precision_m: float | None,
    appareil: str,
) -> Pointage:
    regles = P.tous(db)
    etat = etat_courant(db, u, regles)
    if etat.prochain is None:
        raise ErreurMetier(
            "Vous avez déjà badgé votre arrivée et votre départ aujourd'hui. "
            "En cas d'erreur, utilisez « J'ai oublié de badger » ou contactez votre manager."
        )
    if type_attendu != etat.prochain:
        raise ErreurMetier("L'état de votre badgeage a changé entre-temps. Rechargez la page.")

    seuil = regles["precision_max_mobile_m"] if appareil == "mobile" else regles["precision_max_ordinateur_m"]
    lieux = lieux_autorises(db, u, regles)
    statut = evaluer_zone(latitude, longitude, precision_m, lieux, seuil)
    p = Pointage(
        utilisateur_id=u.id,
        type=type_attendu,
        horodatage=maintenant_utc(),
        source="badge",
        zone_statut=statut,
        lieu=type_du_lieu(latitude, longitude, precision_m, lieux) if statut == "dans_zone" else None,
        appareil=appareil,
        precision_m=round(precision_m) if precision_m is not None and latitude is not None else None,
        statut_validation="valide",
        cree_par_id=u.id,
    )
    db.add(p)
    db.commit()
    return p


# ---------------------------------------------------------------------------
# Saisies manuelles et corrections
# ---------------------------------------------------------------------------

def _controler_type(type_: str) -> None:
    if type_ not in ("entree", "sortie"):
        raise ErreurMetier("Type de badgeage invalide.")


def _controler_coherence(db: Session, cible: Utilisateur, type_: str, horodatage: datetime, regles: dict,
                         exclure: Pointage | None = None) -> date:
    """Refuse un badgeage ajouté à la main qui rendrait la journée incohérente :
    doublon exact, départ avant l'arrivée du même jour, journée déjà complète
    (même limite d'arrivées par jour que le bouton de badgeage)."""
    duree_max = timedelta(hours=regles["duree_max_poste_h"])
    jour = vers_local(horodatage).date()
    existants = db.scalars(
        select(Pointage).where(Pointage.utilisateur_id == cible.id, Pointage.statut_validation != "refuse",
                               Pointage.horodatage >= debut_jour_utc(jour - timedelta(days=2)),
                               Pointage.horodatage < debut_jour_utc(jour + timedelta(days=3)))
    ).all()
    existants = [p for p in existants if p is not exclure]  # badgeage en cours de correction
    libelle = "arrivée" if type_ == "entree" else "départ"
    minute = vers_local(horodatage).replace(second=0, microsecond=0)
    for p in existants:
        if p.type == type_ and vers_local(p.horodatage).replace(second=0, microsecond=0) == minute:
            raise ErreurMetier(f"Ce badgeage existe déjà : {libelle} le {format_date(jour)} à {format_heure_fr(horodatage)}.")

    for x in apparier(existants, duree_max, maintenant=horodatage + duree_max + timedelta(seconds=1)):
        if x.debut and x.fin and x.debut < horodatage < x.fin:
            raise ErreurMetier(f"Ce badgeage tombe au milieu d'un poste déjà complet ({format_heure_fr(x.debut)} – "
                               f"{format_heure_fr(x.fin)}). Corrigez plutôt l'arrivée ou le départ existant.")

    candidat = Pointage(type=type_, horodatage=horodatage, statut_validation="valide", source="manuel")
    postes = apparier([*existants, candidat], duree_max, maintenant=horodatage + duree_max + timedelta(seconds=1))
    poste = next(x for x in postes if candidat in x.pointages)
    if type_ == "sortie" and poste.entree is None:
        apres = sorted(vers_utc(p.horodatage) for p in existants
                       if p.type == "entree" and vers_local(p.horodatage).date() == jour
                       and vers_utc(p.horodatage) > horodatage)
        if apres:
            raise ErreurMetier(f"Le départ ({format_heure_fr(horodatage)}) ne peut pas être avant l'arrivée "
                               f"du même jour ({format_heure_fr(apres[0])}).")
    maximum = regles["paires_max_par_jour"]
    meme_jour = [x for x in postes if x.jour == poste.jour]
    if sum(1 for x in meme_jour if (x.entree if type_ == "entree" else x.sortie)) > maximum:
        raise ErreurMetier(
            f"La journée du {format_date(poste.jour)} est déjà complète : {maximum} arrivée(s) et "
            f"{maximum} départ(s) au maximum par jour, comme pour le bouton de badgeage. "
            "En cas d'erreur sur un badgeage existant, demandez une correction.")
    return poste.jour


def _jour_du_poste(db: Session, p: Pointage, regles: dict) -> date:
    """Jour auquel est rattaché le poste de ce badgeage (le jour de l'arrivée pour un poste de nuit)."""
    duree_max = timedelta(hours=regles["duree_max_poste_h"])
    jour = vers_local(p.horodatage).date()
    voisins = db.scalars(
        select(Pointage).where(Pointage.utilisateur_id == p.utilisateur_id, Pointage.statut_validation != "refuse",
                               Pointage.horodatage >= debut_jour_utc(jour - timedelta(days=2)),
                               Pointage.horodatage < debut_jour_utc(jour + timedelta(days=3)))
    ).all()
    for x in apparier(voisins, duree_max, maintenant=vers_utc(p.horodatage) + duree_max + timedelta(seconds=1)):
        if p in x.pointages:
            return x.jour
    return jour


def validation_semaine(db: Session, cible: Utilisateur, *jours: date) -> ValidationSemaine | None:
    """Validation (verrou) d'une des semaines contenant ces jours, s'il y en a une."""
    lundis = {lundi_de(j) for j in jours}
    return db.scalar(select(ValidationSemaine).where(ValidationSemaine.utilisateur_id == cible.id,
                                                     ValidationSemaine.lundi.in_(lundis)).limit(1))


def _jours_touches(db: Session, cible: Utilisateur, regles: dict, retrait: Pointage | None = None,
                   ajout: tuple[str, datetime] | None = None) -> set[date]:
    """Jours dont un poste change si l'on retire ce badgeage et/ou ajoute celui-ci (type, horodatage).

    Compare les postes avant et après : un ajout ou une suppression peut aussi ré-apparier des
    badgeages voisins (poste de nuit, doublon) et modifier une journée d'une autre semaine."""
    moments = ([vers_utc(retrait.horodatage)] if retrait else []) + ([ajout[1]] if ajout else [])
    jours = [vers_local(m).date() for m in moments]
    existants = db.scalars(
        select(Pointage).where(Pointage.utilisateur_id == cible.id, Pointage.statut_validation != "refuse",
                               Pointage.horodatage >= debut_jour_utc(min(jours) - timedelta(days=2)),
                               Pointage.horodatage < debut_jour_utc(max(jours) + timedelta(days=3)))
    ).all()
    duree_max, maintenant = timedelta(hours=regles["duree_max_poste_h"]), maintenant_utc()

    def postes(pointages):
        return {(x.jour, frozenset(id(y) for y in x.pointages)) for x in apparier(pointages, duree_max, maintenant)}

    apres = [x for x in existants if x is not retrait]
    if ajout:
        apres.append(Pointage(type=ajout[0], horodatage=ajout[1], statut_validation="valide"))
    return {j for j, _ in postes(existants) ^ postes(apres)} | set(jours)


def _controler_verrou(db: Session, acteur: Utilisateur, cible: Utilisateur, *jours: date) -> None:
    """Une semaine validée par le manager est verrouillée, sauf pour les RH et les administrateurs
    qui corrigent les badgeages d'un autre (pas les leurs)."""
    if acteur.vue_globale and acteur.id != cible.id:
        return
    v = validation_semaine(db, cible, *jours)
    if v:
        par = f" par {v.valide_par.nom_complet}" if v.valide_par else ""
        raise ErreurMetier(
            f"La semaine du {format_date(v.lundi)} au {format_date(v.lundi + timedelta(days=6))} a été validée{par} "
            f"le {format_date(v.valide_le)} : elle ne peut plus être modifiée. Pour une correction, contactez les RH.")


def ajuster_poste_de_nuit(db: Session, cible: Utilisateur, type_: str, jour: date, heure: time, regles: dict,
                          reference: Pointage | None = None) -> datetime:
    """Horodatage d'un badgeage saisi à la main, en tenant compte des postes à cheval sur minuit.

    Un salarié qui arrive la veille au soir et part le lendemain matin saisit souvent la date
    du poste (la veille) avec l'heure de départ (6 h) : le départ serait alors avant l'arrivée.
    Dans ce cas, le départ est placé au lendemain. De même, une arrivée saisie le jour d'un
    départ isolé mais à une heure postérieure (22 h) est placée la veille.

    - reference : le badgeage déjà présent du poste à compléter (« Ajouter le départ » ou
      « Ajouter l'arrivée » sur une ligne) ; sinon on cherche le poste ouvert concerné.
    Le changement de jour n'a lieu que si le poste obtenu ne dépasse pas la durée maximale d'un poste."""
    duree_max = timedelta(hours=regles["duree_max_poste_h"])
    horodatage = local_vers_utc(jour, heure)
    lendemain = local_vers_utc(jour + timedelta(days=1), heure)
    veille = local_vers_utc(jour - timedelta(days=1), heure)
    if reference is not None:
        ref = vers_utc(reference.horodatage)
        if type_ == "sortie" and reference.type == "entree" and horodatage <= ref < lendemain <= ref + duree_max:
            return lendemain
        if type_ == "entree" and reference.type == "sortie" and horodatage >= ref > veille >= ref - duree_max:
            return veille
        return horodatage
    existants = db.scalars(
        select(Pointage).where(Pointage.utilisateur_id == cible.id, Pointage.statut_validation != "refuse",
                               Pointage.horodatage >= debut_jour_utc(jour - timedelta(days=2)),
                               Pointage.horodatage < debut_jour_utc(jour + timedelta(days=3)))
    ).all()
    postes = apparier(existants, duree_max, maintenant=maintenant_utc())
    if type_ == "sortie":
        # Le départ complète déjà un poste ouvert (celui de la veille, par exemple) : date respectée.
        candidat = Pointage(type="sortie", horodatage=horodatage, statut_validation="valide")
        poste_candidat = next(x for x in apparier([*existants, candidat], duree_max, maintenant=maintenant_utc())
                              if candidat in x.pointages)
        if poste_candidat.entree is not None:
            return horodatage
        # Sinon, arrivée sans départ ce jour-là, plus tard que l'heure saisie : départ du lendemain matin.
        for x in postes:
            if (x.entree and not x.sortie and vers_local(x.debut).date() == jour
                    and horodatage < x.debut < lendemain <= x.debut + duree_max):
                return lendemain
    elif horodatage > maintenant_utc():
        # Arrivée « ce soir » encore à venir avant un départ isolé de ce matin : arrivée de la veille.
        for x in postes:
            if (x.sortie and not x.entree and vers_local(x.fin).date() == jour
                    and veille < x.fin <= veille + duree_max):
                return veille
    return horodatage


def a_un_manager_actif(u: Utilisateur) -> bool:
    return u.manager is not None and u.manager.actif


def saisie_a_valider(u: Utilisateur, regles: dict) -> bool:
    """Un manager, un RH ou un admin qui a un manager (actif) fait toujours valider ses saisies par lui ;
    sans manager, il corrige directement. Pour les salariés, le paramètre décide."""
    if u.encadrant:
        return a_un_manager_actif(u)
    return regles["validation_manager"]


def saisie_manuelle(db: Session, u: Utilisateur, type_: str, jour: date, heure: time, motif: str) -> Pointage:
    """« J'ai oublié de badger » : saisie par le salarié lui-même."""
    _controler_type(type_)
    motif = (motif or "").strip()
    if len(motif) < 3:
        raise ErreurMetier("Le motif est obligatoire.")
    regles = P.tous(db)
    horodatage = ajuster_poste_de_nuit(db, u, type_, jour, heure, regles)
    jour = vers_local(horodatage).date()
    if horodatage > maintenant_utc():
        raise ErreurMetier("Impossible de saisir un badgeage dans le futur.")
    limite = aujourd_hui() - timedelta(days=regles["saisie_manuelle_jours_max"])
    if jour < limite:
        raise ErreurMetier(
            f"La saisie manuelle est limitée aux {regles['saisie_manuelle_jours_max']} derniers jours. "
            "Contactez votre manager pour une date plus ancienne."
        )
    _controler_coherence(db, u, type_, horodatage, regles)
    _controler_verrou(db, u, u, *_jours_touches(db, u, regles, ajout=(type_, horodatage)))
    p = Pointage(
        utilisateur_id=u.id,
        type=type_,
        horodatage=horodatage,
        source="manuel",
        zone_statut="non_applicable",
        motif=motif[:1000],
        statut_validation="en_attente" if saisie_a_valider(u, regles) else "valide",
        cree_par_id=u.id,
    )
    db.add(p)
    db.flush()
    journaliser(db, u, "saisie_manuelle", "pointage", p.id, None, instantane(p))
    db.commit()
    return p


def date_min_correction(acteur: Utilisateur) -> date | None:
    """Un manager corrige le mois en cours et le mois précédent ; RH et admins sans limite."""
    if acteur.vue_globale:
        return None
    j = aujourd_hui()
    annee, mois = ajouter_mois(j.year, j.month, -1)
    return date(annee, mois, 1)


def _controler_date_correction(acteur: Utilisateur, *jours: date) -> None:
    limite = date_min_correction(acteur)
    if limite and any(j < limite for j in jours):
        raise ErreurMetier("Vous pouvez corriger uniquement les badgeages du mois en cours et du mois précédent "
                           f"(depuis le {format_date(limite)}). Pour une date plus ancienne, contactez les RH.")


def ajout_par_responsable(db: Session, acteur: Utilisateur, cible: Utilisateur, type_: str,
                          jour: date, heure: time, motif: str, reference: Pointage | None = None) -> Pointage:
    """Ajout d'un badgeage par un responsable. reference : badgeage présent du poste à compléter."""
    _controler_type(type_)
    motif = (motif or "").strip()
    if len(motif) < 3:
        raise ErreurMetier("Le motif est obligatoire.")
    if reference is not None and reference.utilisateur_id != cible.id:
        reference = None
    regles = P.tous(db)
    horodatage = ajuster_poste_de_nuit(db, cible, type_, jour, heure, regles, reference)
    _controler_date_correction(acteur, vers_local(horodatage).date())
    if horodatage > maintenant_utc():
        raise ErreurMetier("Impossible de saisir un badgeage dans le futur.")
    _controler_coherence(db, cible, type_, horodatage, regles)
    _controler_verrou(db, acteur, cible, *_jours_touches(db, cible, regles, ajout=(type_, horodatage)))
    p = Pointage(
        utilisateur_id=cible.id, type=type_, horodatage=horodatage, source="correction",
        zone_statut="non_applicable", motif=motif[:1000], statut_validation="valide",
        cree_par_id=acteur.id, valide_par_id=acteur.id, valide_le=maintenant_utc(),
    )
    db.add(p)
    db.flush()
    journaliser(db, acteur, "ajout_pointage", "pointage", p.id, None, instantane(p))
    db.commit()
    return p


def modifier_pointage(db: Session, acteur: Utilisateur, p: Pointage, type_: str | None, jour: date,
                      heure: time, motif: str) -> None:
    """Corrige la date ou l'heure d'un badgeage. Le type (arrivée ou départ) ne change jamais :
    transformer une arrivée en départ faisait disparaître l'arrivée du jour (anomalie 12)."""
    if type_:
        _controler_type(type_)
    if type_ and type_ != p.type:
        manque = "le départ" if type_ == "sortie" else "l'arrivée"
        raise ErreurMetier(
            "Une correction ne change pas une arrivée en départ (ni l'inverse). "
            f"Pour un oubli, utilisez « Ajouter {manque} » sur la ligne du jour ; "
            "pour un badgeage du mauvais type, supprimez-le puis ajoutez le bon.")
    motif = (motif or "").strip()
    if len(motif) < 3:
        raise ErreurMetier("Le motif de la correction est obligatoire.")
    _controler_date_correction(acteur, vers_local(p.horodatage).date(), jour)
    horodatage = local_vers_utc(jour, heure)
    if horodatage > maintenant_utc():
        raise ErreurMetier("Impossible de placer un badgeage dans le futur.")
    regles = P.tous(db)
    _controler_coherence(db, p.utilisateur, p.type, horodatage, regles, exclure=p)
    _controler_verrou(db, acteur, p.utilisateur,
                      *_jours_touches(db, p.utilisateur, regles, retrait=p, ajout=(p.type, horodatage)))
    avant = instantane(p)
    p.horodatage = horodatage
    p.modifie_par_id = acteur.id
    p.modifie_le = maintenant_utc()
    p.commentaire_validation = motif[:1000]
    journaliser(db, acteur, "modification_pointage", "pointage", p.id, avant, instantane(p))
    db.commit()


def supprimer_pointage(db: Session, acteur: Utilisateur, p: Pointage, motif: str) -> None:
    motif = (motif or "").strip()
    if len(motif) < 3:
        raise ErreurMetier("Le motif de la suppression est obligatoire.")
    _controler_date_correction(acteur, vers_local(p.horodatage).date())
    _controler_verrou(db, acteur, p.utilisateur, *_jours_touches(db, p.utilisateur, P.tous(db), retrait=p))
    avant = instantane(p)
    avant["motif_suppression"] = motif[:1000]
    journaliser(db, acteur, "suppression_pointage", "pointage", p.id, avant, None)
    db.delete(p)
    db.commit()


def valider_saisie(db: Session, acteur: Utilisateur, p: Pointage, accepter: bool, commentaire: str = "") -> None:
    if p.statut_validation != "en_attente":
        raise ErreurMetier("Cette saisie a déjà été traitée.")
    regles = P.tous(db)
    _controler_verrou(db, acteur, p.utilisateur, _jour_du_poste(db, p, regles),
                      *(_jours_touches(db, p.utilisateur, regles, retrait=p) if not accepter else ()))
    avant = instantane(p)
    p.statut_validation = "valide" if accepter else "refuse"
    p.valide_par_id = acteur.id
    p.valide_le = maintenant_utc()
    p.commentaire_validation = (commentaire or "").strip()[:1000] or None
    journaliser(db, acteur, "validation_saisie" if accepter else "refus_saisie", "pointage", p.id,
                avant, instantane(p))
    db.commit()


# ---------------------------------------------------------------------------
# Périmètre de visibilité
# ---------------------------------------------------------------------------

def ids_equipe(db: Session, manager: Utilisateur, niveaux: int | None = None) -> set[int]:
    niveaux = niveaux or P.lire(db, "perimetre_manager_niveaux")
    ids: set[int] = set()
    frontiere = {manager.id}
    for _ in range(niveaux):
        if not frontiere:
            break
        suivants = set(db.scalars(select(Utilisateur.id).where(Utilisateur.manager_id.in_(frontiere))))
        suivants -= ids | {manager.id}
        ids |= suivants
        frontiere = suivants
    return ids


def peut_voir(db: Session, acteur: Utilisateur, cible: Utilisateur) -> bool:
    return acteur.vue_globale or acteur.id == cible.id or cible.id in ids_equipe(db, acteur)


def peut_corriger(db: Session, acteur: Utilisateur, cible: Utilisateur) -> bool:
    if acteur.id == cible.id:
        # Ses propres badgeages : seulement sans manager pour valider (sinon, demande à son manager),
        # et pour un manager, si les managers ont le droit de corriger.
        if not acteur.encadrant or a_un_manager_actif(acteur):
            return False
        return acteur.role != "manager" or P.lire(db, "manager_peut_corriger")
    if acteur.vue_globale:  # administrateurs et RH : tous les salariés, sans limite de date
        return True
    return P.lire(db, "manager_peut_corriger") and cible.id in ids_equipe(db, acteur)


def peut_valider(db: Session, acteur: Utilisateur, cible: Utilisateur) -> bool:
    if acteur.id == cible.id:
        return False  # personne ne valide ses propres saisies
    if acteur.vue_globale:
        return True
    return cible.id in ids_equipe(db, acteur)


# ---------------------------------------------------------------------------
# Postes, journées, synthèses
# ---------------------------------------------------------------------------

ALERTES = {
    "sortie_manquante": "Départ non badgé",
    "entree_manquante": "Arrivée non badgée",
    "duree_jour": "Durée journalière élevée",
    "amplitude": "Amplitude élevée",
    "repos": "Repos insuffisant",
    "hors_zone": "Badgeage hors zone",
    "indetermine": "Zone indéterminée",
    "indisponible": "Position refusée",
    "manuel": "Saisie manuelle",
    "en_attente": "Saisie à valider",
    "duree_semaine": "Durée hebdomadaire élevée",
    "jours_6": "6 jours d'affilée",
    "jours_7": "7 jours d'affilée ou plus",
}
# Repos hebdomadaire : alerte orange au 6e jour travaillé d'affilée, rouge à partir du 7e.
JOURS_AFFILEE_ORANGE, JOURS_AFFILEE_ROUGE = 6, 7
# Libellés des compteurs du suivi global (nombre de jours concernés).
COMPTEURS = {"hors_zone": "Jours avec hors zone"}
# Alertes signalant un point de vigilance (les autres sont informatives).
ALERTES_GRAVES = {"sortie_manquante", "entree_manquante", "duree_jour", "amplitude", "repos", "hors_zone",
                  "duree_semaine", "jours_6", "jours_7"}
# Parmi elles, celles affichées en orange (à surveiller) plutôt qu'en rouge.
ALERTES_ORANGE = {"jours_6"}


@dataclass
class Poste:
    entree: Pointage | None
    sortie: Pointage | None
    en_cours: bool = False
    alertes: list[str] = field(default_factory=list)  # alertes affichées sur la ligne de ce poste

    @property
    def debut(self) -> datetime | None:
        return vers_utc(self.entree.horodatage) if self.entree else None

    @property
    def fin(self) -> datetime | None:
        return vers_utc(self.sortie.horodatage) if self.sortie else None

    @property
    def duree(self) -> timedelta | None:
        if self.debut and self.fin:
            return self.fin - self.debut
        return None

    @property
    def jour(self) -> date:
        """Un poste de nuit est rattaché au jour de son arrivée."""
        return vers_local(self.debut or self.fin).date()

    @property
    def pointages(self) -> list[Pointage]:
        return [p for p in (self.entree, self.sortie) if p]


def apparier(pointages: list[Pointage], duree_max: timedelta, maintenant: datetime | None = None) -> list[Poste]:
    """Associe chaque arrivée au départ qui la suit (y compris après minuit)."""
    maintenant = maintenant or maintenant_utc()
    postes: list[Poste] = []
    ouvert: Pointage | None = None
    for p in sorted(pointages, key=lambda x: vers_utc(x.horodatage)):
        if p.statut_validation == "refuse":
            continue
        if p.type == "entree":
            if ouvert:
                postes.append(Poste(ouvert, None))
            ouvert = p
        else:
            if ouvert and vers_utc(p.horodatage) - vers_utc(ouvert.horodatage) <= duree_max:
                postes.append(Poste(ouvert, p))
            else:
                if ouvert:
                    postes.append(Poste(ouvert, None))
                postes.append(Poste(None, p))
            ouvert = None
    if ouvert:
        postes.append(Poste(ouvert, None, en_cours=maintenant - vers_utc(ouvert.horodatage) <= duree_max))
    return postes


@dataclass
class Journee:
    jour: date
    postes: list[Poste] = field(default_factory=list)
    alertes: list[str] = field(default_factory=list)
    repos_avant: timedelta | None = None
    jours_affilee: int = 1  # rang de ce jour dans une suite de jours travaillés consécutifs

    @property
    def duree(self) -> timedelta:
        return sum((p.duree for p in self.postes if p.duree), timedelta())

    @property
    def amplitude(self) -> timedelta | None:
        debuts = [p.debut for p in self.postes if p.debut]
        fins = [p.fin for p in self.postes if p.fin]
        if debuts and fins and max(fins) > min(debuts):
            return max(fins) - min(debuts)
        return None

    @property
    def pointages(self) -> list[Pointage]:
        return [x for p in self.postes for x in p.pointages]

    @property
    def alertes_graves(self) -> list[str]:
        return [a for a in self.alertes if a in ALERTES_GRAVES]


def construire_journees(postes: list[Poste], regles: dict, forfait_jours: bool = False) -> dict[date, Journee]:
    """Regroupe les postes par jour et calcule les alertes. Pour un cadre au forfait jours,
    la seule alerte de durée est le repos quotidien insuffisant."""
    journees: dict[date, Journee] = {}
    for poste in postes:
        journees.setdefault(poste.jour, Journee(poste.jour)).postes.append(poste)

    fin_precedente: datetime | None = None
    jour_precedent: date | None = None
    for jour in sorted(journees):
        j = journees[jour]
        if jour_precedent is not None and jour == jour_precedent + timedelta(days=1):
            j.jours_affilee = journees[jour_precedent].jours_affilee + 1
        jour_precedent = jour
        # Chaque alerte est rattachée au poste (à la ligne) qu'elle concerne.
        for poste in j.postes:
            poste.alertes = []
            if poste.entree and not poste.sortie and not poste.en_cours:
                poste.alertes.append("sortie_manquante")
            if poste.sortie and not poste.entree:
                poste.alertes.append("entree_manquante")
            for p in poste.pointages:
                if p.zone_statut in ("hors_zone", "indetermine", "indisponible"):
                    poste.alertes.append(p.zone_statut)
                if p.est_manuel:
                    poste.alertes.append("manuel")
                if p.statut_validation == "en_attente":
                    poste.alertes.append("en_attente")
        # Alertes de la journée : le repos précède la première arrivée, la durée et
        # l'amplitude se constatent en fin de journée.
        dernier = j.postes[-1]
        premier_debut = min((p.debut for p in j.postes if p.debut), default=None)
        premier = next((p for p in j.postes if p.debut == premier_debut), j.postes[0])  # ligne de la 1re arrivée
        if fin_precedente and premier_debut and premier_debut > fin_precedente:
            j.repos_avant = premier_debut - fin_precedente
            if j.repos_avant < timedelta(hours=regles["alerte_repos_quotidien_h"]):
                premier.alertes.insert(0, "repos")
        # Repos hebdomadaire (tous statuts, forfait jours compris), sur la ligne de la 1re arrivée.
        if j.jours_affilee >= JOURS_AFFILEE_ROUGE:
            premier.alertes.insert(0, "jours_7")
        elif j.jours_affilee == JOURS_AFFILEE_ORANGE:
            premier.alertes.insert(0, "jours_6")
        if not forfait_jours and j.duree > timedelta(hours=regles["alerte_duree_jour_h"]):
            dernier.alertes.append("duree_jour")
        if not forfait_jours and j.amplitude and j.amplitude > timedelta(hours=regles["alerte_amplitude_h"]):
            dernier.alertes.append("amplitude")
        for poste in j.postes:
            poste.alertes = list(dict.fromkeys(poste.alertes))
        j.alertes = list(dict.fromkeys(a for poste in j.postes for a in poste.alertes))
        fins = [p.fin for p in j.postes if p.fin]
        if fins:
            fin_precedente = max(fins)
    return journees


@dataclass
class Synthese:
    utilisateur: Utilisateur
    debut: date
    fin: date
    journees: dict[date, Journee]
    heures_contrat: Decimal
    regles: dict = field(default_factory=dict)

    @property
    def journees_periode(self) -> list[Journee]:
        return [self.journees[j] for j in sorted(self.journees) if self.debut <= j <= self.fin]

    @property
    def duree(self) -> timedelta:
        return sum((j.duree for j in self.journees_periode), timedelta())

    @property
    def forfait(self) -> bool:
        return self.utilisateur.forfait_jours

    @property
    def jours_travailles(self) -> int:
        """Jours complets : avec au moins une arrivée et un départ."""
        return sum(1 for j in self.journees_periode if j.duree > timedelta())

    @property
    def jours_badges(self) -> int:
        """Forfait jours : une journée comportant un badgeage compte pour 1."""
        return len(self.journees_periode)

    @property
    def duree_attendue(self) -> timedelta:
        """Durée théorique : contrat hebdomadaire / 5 par jour ouvré (hors fériés),
        jusqu'à aujourd'hui inclus. Les absences (congés, maladie) ne sont pas connues."""
        fin = min(self.fin, aujourd_hui())
        if fin < self.debut:
            return timedelta()
        par_jour = float(self.heures_contrat) / 5
        return timedelta(hours=par_jour * jours_ouvres(self.debut, fin))

    @property
    def ecart(self) -> timedelta:
        return self.duree - self.duree_attendue

    def compte_alertes(self) -> dict[str, int]:
        c: dict[str, int] = defaultdict(int)
        for j in self.journees_periode:
            for a in j.alertes:
                c[a] += 1
        for s in self.semaines():
            if "duree_semaine" in s["alertes"]:
                c["duree_semaine"] += 1
        return dict(c)

    @property
    def nb_alertes_graves(self) -> int:
        return sum(n for a, n in self.compte_alertes().items() if a in ALERTES_GRAVES)

    def semaines(self) -> list[dict]:
        """Toutes les semaines de la période jusqu'à aujourd'hui, y compris celles sans badgeage (0 h).

        Les semaines vides ne sont ajoutées que pendant la présence du salarié dans l'outil :
        à partir de la création du compte et jusqu'à sa date de sortie. Les semaines où il y a
        des badgeages sont toujours affichées."""
        seuil = timedelta(hours=self.regles["alerte_duree_semaine_h"])
        par_semaine: dict[tuple[int, int], list[Journee]] = defaultdict(list)
        u = self.utilisateur
        jour, fin = self.debut, min(self.fin, aujourd_hui())
        if u.cree_le:
            jour = max(jour, vers_local(u.cree_le).date())
        if u.date_sortie:
            fin = min(fin, u.date_sortie)
        while jour <= fin:
            par_semaine[jour.isocalendar()[:2]]
            jour += timedelta(days=7 - jour.weekday())
        for j in self.journees_periode:
            par_semaine[j.jour.isocalendar()[:2]].append(j)
        resultat = []
        for (annee, num), js in sorted(par_semaine.items()):
            duree = sum((x.duree for x in js), timedelta())
            resultat.append({
                "annee": annee, "numero": num, "lundi": date.fromisocalendar(annee, num, 1), "duree": duree,
                "jours": len(js),
                "contrat": None if self.forfait else timedelta(hours=float(self.heures_contrat)),
                "alertes": ["duree_semaine"] if duree > seuil and not self.forfait else [],
            })
        return resultat

    def par_mois(self) -> dict[tuple[int, int], timedelta]:
        d: dict[tuple[int, int], timedelta] = defaultdict(timedelta)
        for j in self.journees_periode:
            d[(j.jour.year, j.jour.month)] += j.duree
        return dict(d)


def syntheses(db: Session, utilisateurs: list[Utilisateur], debut: date, fin: date) -> list[Synthese]:
    """Calcule les journées de chaque utilisateur sur [debut, fin] (dates locales)."""
    if not utilisateurs:
        return []
    regles = P.tous(db)
    duree_max = timedelta(hours=regles["duree_max_poste_h"])
    # Marge avant (poste de nuit, repos, jours travaillés d'affilée) et après (départ le lendemain).
    borne_inf = debut_jour_utc(debut - timedelta(days=JOURS_AFFILEE_ROUGE))
    borne_sup = debut_jour_utc(fin + timedelta(days=2))
    ids = [u.id for u in utilisateurs]
    par_utilisateur: dict[int, list[Pointage]] = defaultdict(list)
    for i in range(0, len(ids), 500):
        for p in db.scalars(
            select(Pointage).where(Pointage.utilisateur_id.in_(ids[i:i + 500]),
                                   Pointage.horodatage >= borne_inf, Pointage.horodatage < borne_sup)
        ):
            par_utilisateur[p.utilisateur_id].append(p)

    resultat = []
    for u in utilisateurs:
        postes = apparier(par_utilisateur[u.id], duree_max)
        resultat.append(Synthese(u, debut, fin, construire_journees(postes, regles, u.forfait_jours),
                                 u.heures_hebdo or HEURES_DEFAUT, regles))
    return resultat


def journees_en_liste(s: Synthese) -> list[tuple[date, Journee | None]]:
    """Tous les jours de la période, travaillés ou non, du plus récent au plus ancien."""
    jours = []
    j = min(s.fin, aujourd_hui())
    while j >= s.debut:
        jours.append((j, s.journees.get(j)))
        j -= timedelta(days=1)
    return jours
