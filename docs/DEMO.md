# Tester l'application avant le déploiement

Le kit de démonstration lance l'application sur votre ordinateur, avec des données fictives déjà chargées : les 5 agences, une équipe et six semaines de badgeages. Il ne touche à aucun serveur et ne doit pas servir en production.

## 1. Installer Docker (une seule fois)

- **Docker Desktop** : https://www.docker.com/products/docker-desktop/
  Attention : Docker Desktop est payant pour les entreprises de plus de 250 salariés ou de plus de 10 M$ de chiffre d'affaires.
- **Rancher Desktop**, gratuit, fait la même chose : https://rancherdesktop.io/ . À l'installation, choisissez le moteur « dockerd (moby) ».

Après l'installation, lancez le logiciel et attendez qu'il indique être prêt.

## 2. Récupérer le projet

Sur la page GitHub du dépôt, cliquez sur **Code › Download ZIP**, puis décompressez le fichier, par exemple dans `Documents\badgeage`.

## 3. Lancer la démonstration

Sous Windows, double-cliquez sur **`demo\demarrer.bat`**.

La première fois, la préparation prend quelques minutes. Le navigateur s'ouvre ensuite sur **http://localhost:8080**.

Sur Mac, lancez `demo/demarrer.sh` depuis le Terminal.

## 4. Identifiants

Le mot de passe est le même pour tous les comptes : **`Proximy2026`**

| Identifiant | Rôle | Ce qu'il permet de voir |
|---|---|---|
| `ADMIN` | Administrateur | Tout, y compris l'administration |
| `RH01` | RH | Vue globale, corrections, fiches salariés et import CSV |
| `M001` | Manager (Sophie Lefèvre), cadre hors forfait, « Pas de manager » (comme le CODIR) | Son équipe : Lucas, Inès, Hugo, Camille |
| `S001` | Salarié (Lucas Bernard) | Journée, télétravail le vendredi (mention « Domicile »), une journée mixte site/domicile, un oubli, des départs hors zone, un week-end travaillé (alertes 6 et 7 jours d'affilée) |
| `S002` | Salariée (Inès Moreau) | Postes de nuit badgés depuis un ordinateur |
| `S003` | Salarié (Hugo Garcia) | Temps partiel, un départ oublié, une journée longue |
| `S004` | Salariée (Chloé Roux) | Agence de Créteil, manager non renseigné, une position refusée |
| `S005` | Salariée (Camille Fontaine) | Cadre au forfait jours : suivi en jours, longues journées sans alerte de durée, quelques repos de moins de 11 h |

Pour tester plusieurs rôles en même temps, ouvrez une fenêtre de navigation privée pour le second compte.

## 5. Ce qu'il faut essayer

**En tant que salarié** (`S001`)

Par défaut, un salarié ne peut badger qu'une arrivée et un départ par jour : faites les deux premiers points dans cet ordre.
- [ ] Badger son arrivée en acceptant la localisation quand le navigateur la demande.
- [ ] Badger son départ en refusant cette fois la localisation : le départ est enregistré avec « Position refusée ». Le navigateur retient le choix précédent et ne redemande pas : avant de badger, bloquez la localisation depuis l'icône à gauche de l'adresse, puis rechargez la page.
- [ ] « J'ai oublié de badger » : saisir un oubli d'hier, puis le retrouver dans « Mes badgeages ».
- [ ] « Mes badgeages » : la durée de chaque journée est affichée, mais aucun total (semaine, mois, écart au contrat) ; ces totaux ne sont visibles que par le manager.
- [ ] Essayer de saisir un oubli datant de plus de 7 jours : la saisie est refusée.

**En tant que manager** (`M001`)
- [ ] « Mon équipe » sur le mois en cours, puis sur 3 mois.
- [ ] Cocher « Avec alertes ».
- [ ] Affichage « Par semaine », puis « Par jour » sur le mois en cours : les heures de chacun, et des coches (✓) pour Camille, au forfait jours.
- [ ] Ouvrir Inès : les postes de nuit sont rattachés au jour d'arrivée.
- [ ] Poste de nuit : sur une ligne d'Inès sans départ (ou avec un autre salarié), « Ajouter le départ » à 6 h avec la date de l'arrivée : le départ est placé au lendemain, sans message d'erreur.
- [ ] Corriger un badgeage de Hugo, avec un motif.
- [ ] « N semaine(s) à valider » : ouvrir la page Validations et valider une semaine de Lucas. Ses trois semaines les plus anciennes sont déjà validées : dans son détail, la ligne « Semaine » indique « Validée par Sophie Lefèvre » et les lignes de ces semaines n'ont plus de bouton de correction.
- [ ] Ouvrir Lucas : le week-end travaillé affiche « 6 jours d'affilée » (orange) le samedi et « 7 jours d'affilée ou plus » (rouge) le dimanche.
- [ ] Vérifier que Chloé (`S004`) n'apparaît pas dans l'équipe.
- [ ] Ouvrir Camille (cadre au forfait jours) : jours travaillés, aucune durée, seules les alertes de repos.

**En tant que RH** (`RH01`)
- [ ] Ouvrir Camille : les jours travaillés et la durée badgée (indicative) sont visibles.
- [ ] Ouvrir Lucas : sur une semaine validée, « Annuler la validation » rend la semaine de nouveau modifiable par le manager.
- [ ] Exporter (Excel) : feuille « Semaines » et colonne « Semaines validées » ; export des heures de nuit : colonnes « Semaines validées » et « Semaine ».
- [ ] Administration › Utilisateurs : changer le statut d'un salarié (le contrat se préremplit : 36h45 ou 218 jours ; il s'affiche en heures et minutes, et se saisit 36h45, 36:45 ou 36,75).
- [ ] Vérifier que les Paramètres et les Établissements ne sont pas accessibles.
- [ ] Suivi global › « Exporter les heures de nuit » sur le mois précédent : les postes de nuit d'Inès y figurent.

**En tant qu'administrateur** (`ADMIN`)
- [ ] « Suivi global » filtré par établissement, puis « Exporter (Excel) ».
- [ ] Administration › Journal d'audit : la correction du manager y figure, avec l'avant et l'après.
- [ ] Administration › Import CSV : télécharger le modèle, ajouter une ligne, l'importer.
- [ ] Administration › Paramètres : activer « Les saisies manuelles doivent être validées par le manager », puis refaire un oubli avec `S001` et le valider avec `M001`.
- [ ] Passer « Nombre maximal d'arrivées par jour » à 2 et badger une pause.

**Contrôle de zone depuis votre bureau**

Les agences de démonstration sont placées au centre de chaque commune, pas à leur adresse réelle. Pour voir « Dans la zone » depuis votre ordinateur :

1. Connectez-vous en `ADMIN`, puis ouvrez Administration › Établissements › **Agence test**.
2. Saisissez l'adresse de votre bureau et cliquez sur « Localiser l'adresse », ou cliquez directement sur la carte. Enregistrez.
3. Connectez-vous avec un salarié qui n'a pas encore badgé aujourd'hui (`S003` par exemple : `S001` a déjà terminé sa journée) et badgez.

Sur un ordinateur, la position est souvent approximative (Wi-Fi ou adresse internet). Un résultat « Indéterminé » est donc normal : c'est précisément ce cas que le seuil de précision « ordinateur » sert à repérer. Sous Windows, la localisation doit être activée dans Paramètres › Confidentialité › Localisation.

## 6. Tester sur un smartphone

Les téléphones n'acceptent de donner leur position qu'à un site en HTTPS. Pour un test rapide, un tunnel Cloudflare fournit une adresse HTTPS temporaire vers votre PC :

1. Installez `cloudflared` : https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/
2. Démonstration lancée, ouvrez une invite de commandes et tapez :
   ```
   cloudflared tunnel --url http://localhost:8080
   ```
3. Une adresse du type `https://xxxx.trycloudflare.com` s'affiche. Ouvrez-la sur le téléphone et connectez-vous avec un salarié qui n'a pas encore badgé aujourd'hui (`S004` par exemple).
4. Pour fermer l'accès, faites Ctrl+C dans l'invite de commandes.

Pendant ce test, l'application est joignable depuis Internet par quiconque connaît l'adresse : n'y saisissez que des données fictives.

Pour une répétition générale complète, le mieux est d'installer une copie de test sur le serveur de l'entreprise, avec une adresse du type `badgeage-test.proximy.net` (voir [DEPLOIEMENT.md](DEPLOIEMENT.md)).

## 7. Arrêter, remettre à zéro, supprimer

| Action | Windows | Mac / Linux |
|---|---|---|
| Arrêter (données conservées) | `demo\arreter.bat` | `docker compose -f docker-compose.demo.yml down` |
| Recharger les données de départ | `demo\reinitialiser.bat` | `docker compose -f docker-compose.demo.yml exec app python -m app.demo --forcer` |
| Tout supprimer | `docker compose -f docker-compose.demo.yml down -v` | idem |

Les badgeages de démonstration couvrent les six semaines précédant le premier lancement. Sur une vue de 3 mois ou plus, les semaines antérieures sont vides : l'écart au contrat y paraît donc très négatif, ce qui est normal. Si vous reprenez le test quelques semaines plus tard, rechargez les données pour qu'elles retombent sur le mois en cours.
