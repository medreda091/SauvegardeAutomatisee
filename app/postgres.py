"""Appels à pg_dump / pg_restore : sauvegarde, vérification, restauration.

Le format custom (-Fc) est le format à privilégier pour une sauvegarde
PostgreSQL : compressé, restaurable de façon sélective avec pg_restore,
et lisible par ``pg_restore --list`` pour contrôler son contenu sans
toucher à une base.

Chaque fonction accepte un ``runner`` injectable (par défaut
subprocess.run) : les tests unitaires simulent pg_dump / pg_restore
sans serveur PostgreSQL, et le vrai cycle sauvegarde -> restauration
est prouvé en intégration continue contre un service PostgreSQL 16.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .config import Config, validate_database_name
from .lock import FileLock
from .storage import Backup, Manifest, backup_filename, sha256_file

logger = logging.getLogger("sauvegarde")


class BackupError(RuntimeError):
    """Échec d'une sauvegarde, d'une vérification ou d'une restauration."""


def run_command(command: list[str], env: dict) -> subprocess.CompletedProcess:
    """Exécute une commande externe en capturant sa sortie."""
    return subprocess.run(command, env=env, capture_output=True, text=True)


def _connection_args(config: Config) -> list[str]:
    return ["-h", config.host, "-p", str(config.port), "-U", config.user]


def build_pg_dump_command(config: Config, database: str, output: Path) -> list[str]:
    """Commande pg_dump au format custom, sans mot de passe en argument."""
    return [
        config.pg_dump_bin,
        *_connection_args(config),
        "-Fc",  # format custom : compressé, restaurable sélectivement
        "--no-owner",
        "--no-privileges",
        "-f",
        str(output),
        database,
    ]


def build_pg_restore_command(
    config: Config, dump_path: Path, target_database: str
) -> list[str]:
    """Commande pg_restore vers la base cible.

    --clean --if-exists supprime les objets existants avant de les
    recréer : la restauration écrase proprement le contenu de la cible
    au lieu d'échouer sur des objets déjà présents.
    """
    return [
        config.pg_restore_bin,
        *_connection_args(config),
        "-d",
        target_database,
        "--clean",
        "--if-exists",
        "--no-owner",
        "--no-privileges",
        "--exit-on-error",
        str(dump_path),
    ]


def build_pg_restore_list_command(config: Config, dump_path: Path) -> list[str]:
    """Commande de lecture du sommaire d'une archive, sans restauration."""
    return [config.pg_restore_bin, "--list", str(dump_path)]


def _describe_command(command: list[str]) -> str:
    """Commande affichable dans les journaux (aucun secret dedans)."""
    return " ".join(command)


def _fail(action: str, result: subprocess.CompletedProcess) -> BackupError:
    detail = (result.stderr or result.stdout or "").strip()
    message = f"{action} en échec (code {result.returncode})."
    if detail:
        # Dernières lignes seulement : pg_dump peut être très bavard.
        message += " " + " | ".join(detail.splitlines()[-3:])
    return BackupError(message)


def create_backup(
    config: Config,
    database: str | None = None,
    now: datetime | None = None,
    runner=run_command,
) -> Backup:
    """Sauvegarde une base : pg_dump, empreinte SHA-256, manifeste JSON.

    L'archive est d'abord écrite dans un fichier ``.part`` puis renommée
    une fois pg_dump terminé avec succès : un échec ou une coupure ne
    laisse jamais une sauvegarde tronquée qui aurait l'air valide.
    """
    database = validate_database_name(database or config.require_database())
    now = now or datetime.now().astimezone()
    config.backup_dir.mkdir(parents=True, exist_ok=True)
    final_path = config.backup_dir / backup_filename(database, now)
    if final_path.exists():
        raise BackupError(
            f"Une sauvegarde existe déjà pour cette seconde : {final_path.name}. "
            "Attendre une seconde et relancer."
        )
    partial_path = final_path.with_suffix(final_path.suffix + ".part")

    with FileLock(config.backup_dir):
        command = build_pg_dump_command(config, database, partial_path)
        logger.info("Sauvegarde de la base %s : %s", database, _describe_command(command))
        try:
            result = runner(command, config.subprocess_env())
        except FileNotFoundError:
            raise BackupError(
                f"Binaire introuvable : {config.pg_dump_bin}. "
                "Installer le client PostgreSQL (paquet postgresql-client) "
                "ou définir SAUVEGARDE_PG_DUMP."
            ) from None
        if result.returncode != 0:
            partial_path.unlink(missing_ok=True)
            raise _fail("Sauvegarde", result)
        if not partial_path.is_file() or partial_path.stat().st_size == 0:
            partial_path.unlink(missing_ok=True)
            raise BackupError("pg_dump a réussi mais n'a produit aucun fichier.")

        partial_path.replace(final_path)
        manifest = Manifest(
            database=database,
            created_at=now,
            file=final_path.name,
            size_bytes=final_path.stat().st_size,
            sha256=sha256_file(final_path),
        )
        manifest.write(final_path)
        logger.info(
            "Sauvegarde terminée : %s (%s octets, SHA-256 %s…)",
            final_path.name,
            manifest.size_bytes,
            manifest.sha256[:12],
        )
        return Backup(
            path=final_path,
            database=database,
            created_at=now,
            size_bytes=manifest.size_bytes,
            manifest=manifest,
        )


@dataclass
class VerificationResult:
    """Résultat du contrôle d'intégrité d'une sauvegarde."""

    path: Path
    ok: bool
    problems: list[str]
    manifest: Manifest | None = None
    toc_entries: int | None = None  # objets listés par pg_restore --list


def verify_backup(
    config: Config,
    dump_path: Path,
    runner=run_command,
    check_listing: bool = True,
) -> VerificationResult:
    """Contrôle une sauvegarde : manifeste, taille, empreinte, sommaire.

    L'empreinte SHA-256 est recalculée et comparée au manifeste : c'est
    elle qui détecte une archive tronquée ou modifiée. Si pg_restore
    est disponible, son ``--list`` prouve en plus que l'archive est
    lisible et compte les objets qu'elle contient.
    """
    dump_path = Path(dump_path)
    problems: list[str] = []
    if not dump_path.is_file():
        return VerificationResult(dump_path, False, ["fichier de sauvegarde introuvable"])

    manifest = Manifest.read_for(dump_path)
    if manifest is None:
        problems.append("manifeste absent ou illisible")
    else:
        actual_size = dump_path.stat().st_size
        if actual_size != manifest.size_bytes:
            problems.append(
                f"taille incohérente : {actual_size} octets contre "
                f"{manifest.size_bytes} dans le manifeste"
            )
        actual_sha256 = sha256_file(dump_path)
        if actual_sha256 != manifest.sha256:
            problems.append("empreinte SHA-256 différente du manifeste")

    toc_entries = None
    if check_listing:
        if shutil.which(config.pg_restore_bin) is None:
            logger.info(
                "pg_restore introuvable : sommaire de l'archive non contrôlé."
            )
        else:
            result = runner(
                build_pg_restore_list_command(config, dump_path),
                config.subprocess_env(),
            )
            if result.returncode != 0:
                problems.append("pg_restore --list refuse de lire l'archive")
            else:
                toc_entries = sum(
                    1
                    for line in result.stdout.splitlines()
                    if line.strip() and not line.startswith(";")
                )

    return VerificationResult(
        path=dump_path,
        ok=not problems,
        problems=problems,
        manifest=manifest,
        toc_entries=toc_entries,
    )


def restore_backup(
    config: Config,
    dump_path: Path,
    target_database: str,
    confirmed: bool = False,
    force: bool = False,
    runner=run_command,
) -> Manifest:
    """Restaure une sauvegarde dans une base cible, avec garde-fous.

    Trois protections, dans l'ordre :
    1. confirmation explicite obligatoire (``--confirmer`` en CLI) ;
    2. refus de restaurer par-dessus la base d'origine, sauf ``--forcer``
       (le cas classique : on voulait une base de test et on écrase la prod) ;
    3. empreinte SHA-256 vérifiée avant de toucher à la cible.
    La base cible doit déjà exister (CREATE DATABASE) : pg_restore
    restaure le contenu, pas la base elle-même.
    """
    target_database = validate_database_name(target_database)
    dump_path = Path(dump_path)
    if not confirmed:
        raise BackupError(
            "Restauration refusée : confirmation explicite manquante. "
            "Relancer avec --confirmer si la cible est bien la bonne."
        )
    manifest = Manifest.read_for(dump_path)
    if manifest is None:
        raise BackupError(
            f"Manifeste absent ou illisible pour {dump_path.name} : "
            "impossible de vérifier l'intégrité avant restauration."
        )
    if target_database == manifest.database and not force:
        raise BackupError(
            f"Restauration refusée : la cible ({target_database}) est la base "
            "d'origine de la sauvegarde. Choisir une autre base cible, ou "
            "ajouter --forcer pour écraser volontairement la base d'origine."
        )
    verification = verify_backup(config, dump_path, runner=runner, check_listing=False)
    if not verification.ok:
        raise BackupError(
            "Restauration refusée : sauvegarde non intègre ("
            + "; ".join(verification.problems)
            + ")."
        )

    command = build_pg_restore_command(config, dump_path, target_database)
    logger.info(
        "Restauration de %s (base %s du %s) vers %s : %s",
        dump_path.name,
        manifest.database,
        manifest.created_at.isoformat(timespec="seconds"),
        target_database,
        _describe_command(command),
    )
    try:
        result = runner(command, config.subprocess_env())
    except FileNotFoundError:
        raise BackupError(
            f"Binaire introuvable : {config.pg_restore_bin}. "
            "Installer le client PostgreSQL (paquet postgresql-client) "
            "ou définir SAUVEGARDE_PG_RESTORE."
        ) from None
    if result.returncode != 0:
        raise _fail("Restauration", result)
    logger.info("Restauration terminée dans la base %s.", target_database)
    return manifest
