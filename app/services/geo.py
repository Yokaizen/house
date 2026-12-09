"""Contrôle de périmètre.

La position reçue du navigateur n'est utilisée qu'en mémoire, le temps du
calcul : seule la conclusion (dans_zone, hors_zone, indetermine, indisponible)
est enregistrée.
"""
import math
from dataclasses import dataclass

RAYON_TERRE_M = 6_371_000


@dataclass(frozen=True)
class Lieu:
    latitude: float
    longitude: float
    rayon_m: int
    type: str = "site"  # site (établissement) ou domicile (télétravail)


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distance orthodromique (formule de haversine), en mètres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * RAYON_TERRE_M * math.asin(math.sqrt(a))


def evaluer_zone(
    latitude: float | None,
    longitude: float | None,
    precision_m: float | None,
    lieux: list[Lieu],
    precision_max_m: float,
) -> str:
    """Renvoie le statut de zone d'un badgeage.

    - indisponible : le navigateur n'a pas fourni de position (refus, erreur) ;
    - indetermine  : position trop imprécise pour conclure, ou aucun lieu de
                     référence configuré pour ce salarié ;
    - dans_zone    : à moins de (rayon + précision annoncée) d'un lieu autorisé ;
    - hors_zone    : sinon.
    """
    if latitude is None or longitude is None:
        return "indisponible"
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        return "indisponible"
    if not lieux:
        return "indetermine"

    precision = max(float(precision_m or 0), 0.0)
    ecarts = [distance_m(latitude, longitude, l.latitude, l.longitude) - l.rayon_m for l in lieux]
    plus_proche = min(ecarts)

    if precision > precision_max_m:
        # Même avec une position imprécise, on peut conclure « hors zone »
        # si le cercle d'incertitude ne touche aucun lieu autorisé.
        return "hors_zone" if plus_proche > precision else "indetermine"
    return "dans_zone" if plus_proche <= precision else "hors_zone"


def type_du_lieu(latitude: float, longitude: float, precision_m: float | None, lieux: list[Lieu]) -> str | None:
    """Type (site ou domicile) du lieu où se trouve la personne, pour un badgeage dans la zone.

    Parmi les lieux dont la zone contient la position (même règle que evaluer_zone :
    distance - rayon <= précision), on retient celui dont le centre est le plus proche.
    Ainsi, si un domicile se trouve dans la zone d'une agence, une personne à son domicile
    est bien notée « Domicile », même si la zone de l'agence est plus grande.
    Si aucun lieu ne contient la position (ne devrait pas arriver), le lieu le plus proche
    de sa zone l'emporte. Sans lieu, renvoie None."""
    if not lieux:
        return None
    precision = max(float(precision_m or 0), 0.0)
    distances = [(distance_m(latitude, longitude, l.latitude, l.longitude), l) for l in lieux]
    dedans = [(d, l) for d, l in distances if d - l.rayon_m <= precision]
    if dedans:
        return min(dedans, key=lambda x: x[0])[1].type
    return min(distances, key=lambda x: x[0] - x[1].rayon_m)[1].type
