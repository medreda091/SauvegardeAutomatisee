#!/usr/bin/env python3
"""Point d'entrée de l'outil de sauvegarde PostgreSQL.

Exemples :
    python sauvegarde.py sauvegarde --base app_demo
    python sauvegarde.py liste
    python sauvegarde.py verification sauvegardes/app_demo_20261214-023000.dump
    python sauvegarde.py restauration sauvegardes/app_demo_20261214-023000.dump \\
        --cible app_restauree --confirmer
    python sauvegarde.py rotation --simulation
"""

import sys

from app.cli import main

if __name__ == "__main__":
    sys.exit(main())
