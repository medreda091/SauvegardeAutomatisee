"""Sauvegarde et restauration PostgreSQL automatisées.

Outil en ligne de commande, bibliothèque standard Python uniquement :
sauvegarde au format custom de pg_dump, manifeste JSON et empreinte
SHA-256, vérification d'intégrité, restauration avec garde-fous et
rotation des anciennes sauvegardes.
"""

__version__ = "1.0.0"
