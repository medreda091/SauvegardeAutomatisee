"""Configuration de l'outil, lue depuis les variables d'environnement.

Les variables de connexion sont celles, standard, des outils PostgreSQL
(PGHOST, PGPORT, PGUSER, PGPASSWORD, PGDATABASE) : le même environnement
sert donc à psql, pg_dump et à cet outil. Le mot de passe n'est jamais
écrit dans les journaux ni passé en argument de commande, uniquement
transmis à pg_dump / pg_restore par l'environnement du processus fils.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

# Nom de base accepté : lettres, chiffres, tiret bas et tiret.
DATABASE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")


class ConfigError(ValueError):
    """Configuration invalide ou incomplète."""


def validate_database_name(name: str) -> str:
    """Valide un nom de base avant de le passer à pg_dump / pg_restore."""
    if not name or not DATABASE_NAME_PATTERN.match(name):
        raise ConfigError(
            f"Nom de base invalide : {name!r} "
            "(lettres, chiffres, tiret bas et tiret uniquement)."
        )
    return name


def _read_int(env: dict, key: str, default: int, minimum: int, maximum: int) -> int:
    raw = env.get(key)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{key} doit être un entier, reçu : {raw!r}.") from None
    if not minimum <= value <= maximum:
        raise ConfigError(
            f"{key} doit être entre {minimum} et {maximum}, reçu : {value}."
        )
    return value


@dataclass
class Config:
    """Paramètres de connexion, de stockage et de rétention."""

    host: str = "localhost"
    port: int = 5432
    user: str = "postgres"
    # repr=False : le mot de passe ne doit apparaître dans aucun affichage.
    password: str | None = field(default=None, repr=False)
    database: str | None = None
    backup_dir: Path = Path("./sauvegardes")
    keep_daily: int = 7
    keep_weekly: int = 4
    pg_dump_bin: str = "pg_dump"
    pg_restore_bin: str = "pg_restore"

    @classmethod
    def from_env(cls, env: dict | None = None) -> "Config":
        """Construit la configuration depuis l'environnement (ou un dict de test)."""
        env = os.environ if env is None else env
        database = env.get("PGDATABASE") or None
        if database is not None:
            validate_database_name(database)
        return cls(
            host=env.get("PGHOST") or "localhost",
            port=_read_int(env, "PGPORT", 5432, 1, 65535),
            user=env.get("PGUSER") or "postgres",
            password=env.get("PGPASSWORD") or None,
            database=database,
            backup_dir=Path(env.get("SAUVEGARDE_DOSSIER") or "./sauvegardes"),
            keep_daily=_read_int(env, "SAUVEGARDE_QUOTIDIENNES", 7, 0, 3650),
            keep_weekly=_read_int(env, "SAUVEGARDE_HEBDOMADAIRES", 4, 0, 520),
            pg_dump_bin=env.get("SAUVEGARDE_PG_DUMP") or "pg_dump",
            pg_restore_bin=env.get("SAUVEGARDE_PG_RESTORE") or "pg_restore",
        )

    def require_database(self) -> str:
        """Renvoie la base à sauvegarder, ou lève une erreur explicite."""
        if not self.database:
            raise ConfigError(
                "Aucune base précisée : définir PGDATABASE ou passer --base."
            )
        return self.database

    def subprocess_env(self) -> dict:
        """Environnement des processus pg_dump / pg_restore.

        Le mot de passe voyage par PGPASSWORD, jamais en argument : il
        n'apparaît donc ni dans la liste des processus, ni dans les journaux.
        """
        env = dict(os.environ)
        env["PGHOST"] = self.host
        env["PGPORT"] = str(self.port)
        env["PGUSER"] = self.user
        if self.password:
            env["PGPASSWORD"] = self.password
        else:
            env.pop("PGPASSWORD", None)
        return env
