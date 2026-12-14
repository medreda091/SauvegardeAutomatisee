# Sauvegarde automatisée PostgreSQL

Sauvegarde et restauration PostgreSQL automatisées, en Python avec la
bibliothèque standard uniquement : sauvegarde quotidienne au format
custom de `pg_dump`, manifeste JSON et empreinte SHA-256 pour prouver
l'intégrité de chaque archive, rotation quotidienne et hebdomadaire,
restauration protégée par des garde-fous, planification par cron ou
par timer systemd.

Une sauvegarde n'a de valeur que le jour où on la restaure. L'outil est
donc construit autour de trois questions : l'archive est-elle intègre
(empreinte vérifiable des mois plus tard), peut-on restaurer sans
écraser la mauvaise base (confirmation explicite, refus de restaurer
par-dessus la base d'origine), et la reprise est-elle prouvée (le job
d'intégration de la CI sauvegarde, modifie les données, restaure dans
une autre base et contrôle le résultat).

## Architecture

```mermaid
flowchart LR
    subgraph Planification
        CRON["cron<br/>2 h 30 chaque nuit"]
        TIMER["systemd timer<br/>Persistent=true"]
    end
    CRON --> CLI
    TIMER --> CLI
    CLI["sauvegarde.py<br/>sauvegarde · verification<br/>restauration · rotation · liste"]
    CLI --> LOCK["Verrou anti-chevauchement<br/>une sauvegarde à la fois"]
    CLI --> DUMP["pg_dump -Fc<br/>format custom"]
    DUMP --> PG[("PostgreSQL<br/>base applicative")]
    DUMP --> ARCHIVE["Archive horodatée<br/>app_demo_20261214-023000.dump"]
    ARCHIVE --> MANIFESTE["Manifeste JSON<br/>base, date, taille, SHA-256"]
    CLI --> ROTATION["Rotation<br/>7 quotidiennes + 4 hebdomadaires"]
    CLI --> RESTORE["pg_restore<br/>garde-fous + empreinte vérifiée"]
    RESTORE --> CIBLE[("Base cible<br/>restaurée")]
```

## Fonctionnement

**Sauvegarde.** `pg_dump` écrit l'archive au format custom (`-Fc`,
compressé et restaurable de façon sélective) dans un fichier `.part`,
renommé seulement une fois la commande terminée avec succès : une
coupure ne laisse jamais une archive tronquée qui aurait l'air valide.
Un manifeste JSON est écrit à côté, par exemple :

```json
{
  "database": "app_demo",
  "created_at": "2026-12-14T02:30:00+01:00",
  "file": "app_demo_20261214-023000.dump",
  "size_bytes": 4821,
  "sha256": "9f2c…",
  "tool_version": "1.0.0",
  "format": "custom"
}
```

**Vérification.** L'empreinte SHA-256 est recalculée et comparée au
manifeste, la taille est contrôlée, et si `pg_restore` est disponible
son `--list` prouve que l'archive est lisible et compte les objets
qu'elle contient.

**Restauration.** Trois garde-fous, dans l'ordre : confirmation
explicite obligatoire (`--confirmer`), refus de restaurer par-dessus
la base d'origine sauf `--forcer`, et empreinte SHA-256 vérifiée
avant de toucher à la cible. La restauration utilise
`pg_restore --clean --if-exists` : les objets existants de la cible
sont supprimés puis recréés, au lieu d'échouer sur des objets déjà
présents.

**Rotation.** On conserve la sauvegarde la plus récente de chacun des
7 derniers jours où une sauvegarde existe, plus la plus récente de
chacune des 4 dernières semaines ISO : des points de retour quotidiens
sur une semaine, puis hebdomadaires sur un mois, sans tout garder.
Le reste est supprimé, manifeste compris, ainsi que les manifestes
orphelins. `--simulation` affiche le plan sans rien supprimer.

**Verrou et journaux.** Un fichier verrou créé en `O_EXCL` empêche
deux sauvegardes simultanées (cron qui déborde, lancement manuel
pendant le timer). Les journaux sont horodatés et lisibles, le mot de
passe n'y apparaît jamais : il voyage par la variable `PGPASSWORD`
de l'environnement du processus fils, pas en argument de commande.
Codes de sortie : `0` succès, `1` échec, `2` erreur d'usage, `3`
verrou déjà pris, `4` vérification d'intégrité en échec — cron et
systemd détectent donc un échec sans lire les journaux.

## Installation

Prérequis : Python 3.11 ou plus, et le client PostgreSQL
(`pg_dump` / `pg_restore`, paquet `postgresql-client` sous
Debian/Ubuntu) dans une version au moins aussi récente que le
serveur sauvegardé. Aucune dépendance Python à installer pour
l'outil lui-même.

```bash
git clone https://github.com/medreda091/SauvegardeAutomatisee.git
cd SauvegardeAutomatisee
cp .env.example .env   # adapter, puis : chmod 600 .env
set -a; . ./.env; set +a
python sauvegarde.py sauvegarde
```

### Démonstration Docker

Un `docker-compose.yml` fournit un PostgreSQL 16 et l'outil
conteneurisé (utilisateur non-root, client PostgreSQL inclus) :

```bash
docker compose up -d db
docker compose run --rm sauvegarde sauvegarde
docker compose run --rm sauvegarde liste
```

Les archives arrivent dans `./sauvegardes` sur la machine hôte.
Le mot de passe du compose est celui de la démonstration locale,
à ne jamais réutiliser ailleurs.

## Configuration

Tout passe par des variables d'environnement : les variables
standard des outils PostgreSQL pour la connexion, des variables
`SAUVEGARDE_*` pour l'outil. Voir `.env.example`.

| Variable | Défaut | Rôle |
|----------|--------|------|
| `PGHOST` | `localhost` | Hôte PostgreSQL |
| `PGPORT` | `5432` | Port PostgreSQL |
| `PGUSER` | `postgres` | Utilisateur de connexion |
| `PGPASSWORD` | — | Mot de passe (jamais journalisé, jamais en argument) |
| `PGDATABASE` | — | Base à sauvegarder (ou `--base`) |
| `SAUVEGARDE_DOSSIER` | `./sauvegardes` | Dossier des archives et manifestes |
| `SAUVEGARDE_QUOTIDIENNES` | `7` | Sauvegardes quotidiennes conservées |
| `SAUVEGARDE_HEBDOMADAIRES` | `4` | Sauvegardes hebdomadaires conservées |
| `SAUVEGARDE_PG_DUMP` | `pg_dump` | Chemin du binaire si hors `PATH` |
| `SAUVEGARDE_PG_RESTORE` | `pg_restore` | Chemin du binaire si hors `PATH` |

## Utilisation

```bash
# Sauvegarder la base de PGDATABASE (ou préciser --base)
python sauvegarde.py sauvegarde --base app_demo
# 2026-12-14 02:30:00 [INFO] Sauvegarde de la base app_demo : pg_dump -h localhost -p 5432 -U postgres -Fc --no-owner --no-privileges -f sauvegardes/app_demo_20261214-023000.dump.part app_demo
# Sauvegarde créée : sauvegardes/app_demo_20261214-023000.dump

# Inventaire : âge, taille, état ; --verifier recalcule les empreintes
python sauvegarde.py liste
python sauvegarde.py liste --verifier

# Vérifier une archive précise (empreinte, taille, sommaire pg_restore)
python sauvegarde.py verification sauvegardes/app_demo_20261214-023000.dump

# Restaurer dans une autre base (confirmation explicite obligatoire)
python sauvegarde.py restauration sauvegardes/app_demo_20261214-023000.dump \
    --cible app_restauree --confirmer

# Rotation : d'abord simuler, puis appliquer
python sauvegarde.py rotation --simulation
python sauvegarde.py rotation
```

## Planification

Deux exemples prêts à adapter dans `planification/` :

- **`sauvegarde.cron`** : sauvegarde à 2 h 30, rotation à 2 h 45,
  vérification de l'archive la plus récente le dimanche à 3 h 15.
  Le mot de passe vit dans un fichier d'environnement en `chmod 600`,
  jamais dans la crontab.
- **`sauvegarde.service` + `sauvegarde.timer`** : même rythme côté
  systemd, avec `Persistent=true` (si la machine était éteinte à
  2 h 30, la sauvegarde part au démarrage suivant), utilisateur dédié
  sans privilèges, durcissement de base (`ProtectSystem=strict`,
  écriture limitée au dossier de sauvegardes) et journaux dans
  `journalctl -u sauvegarde.service`.

```bash
sudo cp planification/sauvegarde.service planification/sauvegarde.timer /etc/systemd/system/
sudo install -m 600 .env /etc/sauvegarde-postgresql.env
sudo systemctl daemon-reload
sudo systemctl enable --now sauvegarde.timer
systemctl list-timers sauvegarde.timer
```

## Procédure de restauration

1. Choisir l'archive : `python sauvegarde.py liste --verifier`
   (l'empreinte de chaque sauvegarde est recalculée).
2. Vérifier l'archive choisie :
   `python sauvegarde.py verification sauvegardes/<fichier>.dump`
3. Créer la base cible si elle n'existe pas encore
   (`pg_restore` restaure le contenu, pas la base elle-même) :
   `psql -d postgres -c "CREATE DATABASE app_restauree;"`
4. Restaurer avec confirmation explicite :
   `python sauvegarde.py restauration sauvegardes/<fichier>.dump --cible app_restauree --confirmer`
5. Contrôler le résultat (comptages, requêtes métier) avant de
   basculer quoi que ce soit sur la base restaurée.

Restaurer par-dessus la base d'origine est refusé par défaut :
ajouter `--forcer` uniquement quand c'est vraiment l'intention
(par exemple revenir à l'état de la nuit après une mauvaise
migration), et dans ce cas sauvegarder d'abord l'état courant.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

40 tests unitaires, sans aucun serveur PostgreSQL : `pg_dump` et
`pg_restore` sont simulés par un faux exécutant injecté. Ils couvrent
la construction des commandes (format custom, aucun secret en
argument), le manifeste et l'empreinte SHA-256, la détection d'archive
modifiée, les garde-fous de restauration (sans confirmation, base
d'origine, archive corrompue bloquée avant tout appel à
`pg_restore`), la rotation quotidienne/hebdomadaire et son mode
simulation, le verrou anti-chevauchement, le parsing de configuration
et les codes de sortie de la CLI.

Le vrai cycle est prouvé par le job d'intégration de la CI GitHub
Actions (`.github/workflows/ci.yml`) : service PostgreSQL 16,
outils client de l'image `postgres:16` elle-même (même version
majeure que le serveur), création de données, sauvegarde, vérification,
suppression et modification des données dans la base source, refus
de restauration sans `--confirmer`, restauration dans une autre
base, puis contrôle que les 3 lignes et leur total d'origine sont
bien revenus. C'est cette preuve de reprise, pas seulement la
sauvegarde, qui est rejouée à chaque push.

En résumé, honnêtement : la logique de l'outil est testée
localement par les tests unitaires ; la sauvegarde et la restauration
réelles contre PostgreSQL sont testées en CI, pas dans les tests
unitaires.

## Structure

```
SauvegardeAutomatisee/
├── sauvegarde.py                  Point d'entrée CLI
├── app/
│   ├── config.py                  Configuration par l'environnement
│   ├── lock.py                    Verrou anti-chevauchement
│   ├── storage.py                 Manifeste, SHA-256, inventaire
│   ├── postgres.py                pg_dump / pg_restore, garde-fous
│   ├── rotation.py                Rétention quotidienne + hebdomadaire
│   └── cli.py                     Commandes et codes de sortie
├── tests/                         40 tests unitaires (pytest)
├── planification/                 Exemples cron et systemd (service + timer)
├── Dockerfile                     Outil conteneurisé, non-root
├── docker-compose.yml             PostgreSQL 16 + outil, démonstration locale
└── .github/workflows/ci.yml       Tests unitaires + preuve de reprise
```

## Limites

- Sauvegarde logique d'une base à la fois (`pg_dump`), pas de
  sauvegarde physique ni de PITR : pour de la reprise à un instant
  précis, il faudrait l'archivage WAL (pgBackRest, Barman…).
- Les archives restent sur le disque local du dossier configuré :
  la copie vers un stockage externe (autre machine, stockage objet)
  et le chiffrement des archives sont à brancher selon le contexte,
  l'empreinte SHA-256 du manifeste permet de vérifier la copie après
  transfert.
- La base cible d'une restauration doit déjà exister ; les rôles et
  privilèges ne sont pas restaurés (`--no-owner --no-privileges`),
  ce qui simplifie la restauration dans un autre environnement mais
  suppose de gérer les droits séparément.
- La rétention garde une sauvegarde par jour et par semaine :
  plusieurs sauvegardes le même jour ne comptent que pour la plus
  récente du jour.

## Licence

MIT — voir [LICENSE](LICENSE).
