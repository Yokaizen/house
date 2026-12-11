"""Export Excel (charte Proximy : en-têtes marine, titres Cambria, corps Calibri)."""
from datetime import date, timedelta
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.models import JOURS_FORFAIT_DEFAUT, LIEUX, STATUTS, ZONE_LIBELLES
from app.services.pointages import ALERTES, Synthese
from app.services.semaines import EtatSemaine, resume
from app.services.temps import format_date, format_heure, libelle_mois

MARINE, VIOLET, ROSE, ENCRE = "061E66", "4B4584", "E80A65", "3A3F4B"
CARTE, FILET, GRIS = "F2F4F8", "E2E6EF", "7A8090"

_titre = Font(name="Cambria", size=16, bold=True, color=MARINE)
_sous_titre = Font(name="Calibri", size=10, color=GRIS)
_entete = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
_corps = Font(name="Calibri", size=10, color=ENCRE)
_accent = Font(name="Calibri", size=10, bold=True, color=ROSE)
_fond_entete = PatternFill("solid", fgColor=MARINE)
_fond_alterne = PatternFill("solid", fgColor=CARTE)
_bordure = Border(bottom=Side(style="thin", color=FILET))
_FORMAT_H = '[h]" h "mm'


def _h(td: timedelta | None):
    """Durée en fraction de jour (format Excel), pour permettre les calculs."""
    return td.total_seconds() / 86400 if td is not None else None


def _tableau(ws, ligne: int, entetes: list[str], lignes: list[list], formats: dict[int, str] | None = None,
             largeurs: list[int] | None = None) -> None:
    for c, titre in enumerate(entetes, 1):
        cell = ws.cell(ligne, c, titre)
        cell.font, cell.fill = _entete, _fond_entete
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    ws.row_dimensions[ligne].height = 30
    for i, valeurs in enumerate(lignes, 1):
        for c, v in enumerate(valeurs, 1):
            cell = ws.cell(ligne + i, c, v)
            if cell.data_type == "f":
                # openpyxl fait une formule de tout texte commençant par « = » : les tableaux ne contiennent
                # que des données (motif saisi par un salarié, nom importé...), jamais de formule.
                cell.data_type = "s"
            cell.font, cell.border = _corps, _bordure
            if i % 2 == 0:
                cell.fill = _fond_alterne
            if formats and c in formats:
                cell.number_format = formats[c]
    ws.freeze_panes = ws.cell(ligne + 1, 1)
    if lignes:
        ws.auto_filter.ref = f"A{ligne}:{get_column_letter(len(entetes))}{ligne + len(lignes)}"
    for c, l in enumerate(largeurs or [], 1):
        ws.column_dimensions[get_column_letter(c)].width = l


def _entete_feuille(ws, titre: str, debut: date, fin: date) -> None:
    ws["A1"] = titre
    ws["A1"].font = _titre
    ws["A2"] = f"Période du {format_date(debut)} au {format_date(fin)}"
    ws["A2"].font = _sous_titre
    ws.sheet_view.showGridLines = False


def exporter_excel(lignes: list[Synthese], debut: date, fin: date, mois: list[tuple[int, int]],
                   durees_forfait: bool = True, etats: dict[int, dict[date, EtatSemaine]] | None = None) -> BytesIO:
    """durees_forfait : inclure les durées des cadres au forfait jours (export RH et admin) ;
    faux pour l'export d'un manager, qui ne voit pas leurs durées.
    etats : validation des semaines de chaque salarié (par identifiant, puis par lundi)."""
    etats = etats or {}
    wb = Workbook()

    # --- Synthèse -----------------------------------------------------------
    ws = wb.active
    ws.title = "Synthèse"
    _entete_feuille(ws, "Badgeages : synthèse", debut, fin)
    entetes = ["Matricule", "Nom", "Prénom", "Établissement", "Manager", "Statut", "Contrat hebdo",
               "Forfait annuel (jours)", "Jours complets", "Jours travaillés (forfait jours)", "Durée badgée",
               "Durée théorique", "Écart", "Alertes", "Saisies manuelles", "Jours avec hors zone"]
    multi_mois = len(mois) > 1
    if multi_mois:
        entetes += [libelle_mois(a, m).capitalize() for a, m in mois]
    entetes.append("Semaines validées")
    donnees = []
    for s in lignes:
        u, c = s.utilisateur, s.compte_alertes()
        durees = durees_forfait or not s.forfait
        ligne = [u.matricule, u.nom, u.prenom, u.etablissement.nom if u.etablissement else "",
                 u.manager.nom_complet if u.manager else "", STATUTS.get(u.statut, ""),
                 None if s.forfait else _h(timedelta(hours=float(s.heures_contrat))), (u.jours_forfait or JOURS_FORFAIT_DEFAUT) if s.forfait else None,
                 s.jours_travailles, s.jours_badges if s.forfait else None, _h(s.duree) if durees else None,
                 None if s.forfait else _h(s.duree_attendue), None if s.forfait else _h(s.ecart),
                 s.nb_alertes_graves, c.get("manuel", 0), c.get("hors_zone", 0)]
        if multi_mois:
            pm = s.par_mois()
            ligne += [_h(pm.get(m, timedelta())) if durees else None for m in mois]
        ligne.append(resume(etats.get(u.id, {})))
        donnees.append(ligne)
    formats = {7: _FORMAT_H, 11: _FORMAT_H, 12: _FORMAT_H, 13: _FORMAT_H}
    formats.update({17 + i: _FORMAT_H for i in range(len(mois) if multi_mois else 0)})
    _tableau(ws, 4, entetes, donnees, formats,
             [12, 18, 16, 18, 22, 18, 10, 10, 10, 12, 12, 12, 12, 9, 10, 10] + [12] * len(mois) + [12])
    note = ws.cell(len(donnees) + 6, 1,
                   "Durée théorique : contrat hebdomadaire ÷ 5 par jour ouvré (hors jours fériés) jusqu'à "
                   "aujourd'hui. Les absences (congés, maladie) ne sont pas prises en compte. Cadres au forfait "
                   "jours : suivi en jours travaillés (une journée badgée compte pour 1), sans durée théorique.")
    note.font = _sous_titre

    # --- Détail par journée -------------------------------------------------
    wd = wb.create_sheet("Détail")
    _entete_feuille(wd, "Badgeages : détail par journée", debut, fin)
    detail = []
    for s in lignes:
        u = s.utilisateur
        for j in s.journees_periode:
            for poste in j.postes:
                e, so = poste.entree, poste.sortie
                detail.append([
                    u.matricule, u.nom, u.prenom, j.jour, format_heure(poste.debut), format_heure(poste.fin),
                    _h(poste.duree) if durees_forfait or not s.forfait else None,
                    _origine(e), ZONE_LIBELLES.get(e.zone_statut, "") if e else "", _lieu(e),
                    _origine(so), ZONE_LIBELLES.get(so.zone_statut, "") if so else "", _lieu(so),
                    "; ".join(x.motif for x in poste.pointages if x.motif) or "",
                    ", ".join(ALERTES[a] for a in j.alertes),
                ])
    _tableau(wd, 4, ["Matricule", "Nom", "Prénom", "Jour", "Arrivée", "Départ", "Durée", "Origine arrivée",
                     "Zone arrivée", "Lieu arrivée", "Origine départ", "Zone départ", "Lieu départ", "Motif",
                     "Alertes de la journée"],
             detail, {4: "DD/MM/YYYY", 7: _FORMAT_H}, [12, 18, 16, 12, 9, 9, 10, 16, 16, 11, 16, 16, 11, 30, 40])

    # --- Semaines (validation par le manager) -------------------------------
    wsem = wb.create_sheet("Semaines")
    _entete_feuille(wsem, "Badgeages : semaines et validation par le manager", debut, fin)
    semaines = []
    for s in lignes:
        u = s.utilisateur
        durees = durees_forfait or not s.forfait
        par_lundi = {x["lundi"]: x for x in s.semaines()}
        for lundi, e in sorted(etats.get(u.id, {}).items()):
            x = par_lundi.get(lundi)
            validation = e.detail() if e.badgeages or e.statut in ("validee", "sans_objet") else "Sans badgeage"
            # Semaine coupée par le début ou la fin de la période : dates et durée de la partie exportée.
            semaines.append([
                u.matricule, u.nom, u.prenom, lundi.isocalendar()[1], max(lundi, debut), min(e.dimanche, fin),
                _h(x["duree"]) if x and durees else None,
                None if s.forfait else _h(timedelta(hours=float(s.heures_contrat))),
                x["jours"] if x else 0, validation,
            ])
    _tableau(wsem, 4, ["Matricule", "Nom", "Prénom", "Semaine", "Du", "Au", "Durée badgée", "Contrat hebdo",
                       "Jours badgés", "Validation"],
             semaines, {5: "DD/MM/YYYY", 6: "DD/MM/YYYY", 7: _FORMAT_H, 8: _FORMAT_H},
             [12, 18, 16, 9, 12, 12, 12, 12, 10, 40])

    # --- Légende ------------------------------------------------------------
    wl = wb.create_sheet("Légende")
    wl["A1"] = "Légende"
    wl["A1"].font = _titre
    lignes_legende = [
        ("Jours complets", "Jours comportant au moins une arrivée et son départ."),
        ("Jours avec hors zone", "Nombre de jours comportant au moins un badgeage hors zone."),
        ("Badge", "Badgeage réalisé en temps réel depuis l'application."),
        ("Saisie manuelle", "Déclaré a posteriori par le salarié (« J'ai oublié de badger »), avec motif."),
        ("Correction", "Ajouté ou modifié par un manager, un RH ou un administrateur (tracé dans le journal d'audit)."),
        ("Dans la zone", "Badgeage réalisé dans le périmètre d'un lieu autorisé (site ou domicile)."),
        ("Site / Domicile", "Lieu d'un badgeage dans la zone : un établissement (Site) ou le domicile déclaré "
                            "(Domicile, télétravail). Vide pour un badgeage hors zone, sans position, saisi "
                            "à la main ou fait avant la mise à jour qui a ajouté cette mention."),
        ("Hors zone", "Badgeage réalisé en dehors de tout lieu autorisé."),
        ("Indéterminé", "Position trop imprécise pour conclure (fréquent sur ordinateur)."),
        ("Position refusée", "Le navigateur n'a pas transmis de position."),
        ("6 / 7 jours d'affilée", "Repos hebdomadaire : 6e jour travaillé d'affilée (à surveiller), puis 7e jour et "
                                  "suivants (non respect). Un jour travaillé est un jour avec au moins un badgeage."),
        ("Semaines validées", "Semaines (avec badgeages) validées par le manager / semaines terminées. Une "
                              "semaine validée est verrouillée. « Sans objet » : personne sans manager (CODIR). "
                              "Feuille Semaines : une semaine coupée par le début ou la fin de la période n'en "
                              "montre que la partie exportée (dates Du / Au)."),
        ("Confidentialité", "Aucune position GPS n'est enregistrée : seul le résultat du contrôle l'est."),
    ]
    for i, (k, v) in enumerate(lignes_legende, 3):
        wl.cell(i, 1, k).font = _accent
        wl.cell(i, 2, v).font = _corps
    wl.column_dimensions["A"].width = 20
    wl.column_dimensions["B"].width = 95
    wl.sheet_view.showGridLines = False

    flux = BytesIO()
    wb.save(flux)
    flux.seek(0)
    return flux


def _lieu(p) -> str:
    return LIEUX.get(p.lieu, "") if p is not None and p.lieu else ""


def _origine(p) -> str:
    if p is None:
        return "Non badgé"
    libelle = {"badge": "Badge", "manuel": "Saisie manuelle", "correction": "Correction"}[p.source]
    if p.source == "badge" and p.appareil:
        libelle += " (smartphone)" if p.appareil == "mobile" else " (ordinateur)"
    if p.modifie_le:
        libelle += ", corrigé"
    if p.statut_validation == "en_attente":
        libelle += ", à valider"
    return libelle
