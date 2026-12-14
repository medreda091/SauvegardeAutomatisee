"""Interface en ligne de commande : sauvegarde, verification, restauration,
rotation et liste.

Codes de sortie : 0 succès, 1 échec (sauvegarde, restauration,
configuration), 2 erreur d'usage (argparse), 3 verrou déjà pris par une
autre sauvegarde, 4 vérification d'intégrité en échec. Ces codes
permettent à cron / systemd de détecter un échec sans lire les journaux.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from . import __version__
from .config import Config, ConfigError
from .lock import LockError
from .postgres import BackupError, create_backup, restore_backup, verify_backup
from .rotation import apply_rotation
from .storage import format_age, format_size, list_backups

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_LOCKED = 3
EXIT_VERIFICATION_FAILED = 4


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sauvegarde",
        description=(
            "Sauvegarde et restauration PostgreSQL automatisées : "
            "pg_dump au format custom, manifeste JSON, empreinte SHA-256, "
            "rotation quotidienne et hebdomadaire."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--dossier",
        help="dossier des sauvegardes (défaut : SAUVEGARDE_DOSSIER ou ./sauvegardes)",
    )
    subparsers = parser.add_subparsers(dest="commande", required=True)

    sauvegarde = subparsers.add_parser(
        "sauvegarde", help="sauvegarder une base (pg_dump + manifeste + SHA-256)"
    )
    sauvegarde.add_argument(
        "--base", help="base à sauvegarder (défaut : PGDATABASE)"
    )

    verification = subparsers.add_parser(
        "verification",
        help="vérifier l'intégrité d'une sauvegarde (empreinte, taille, sommaire)",
    )
    verification.add_argument("fichier", help="fichier .dump à vérifier")

    restauration = subparsers.add_parser(
        "restauration", help="restaurer une sauvegarde dans une base cible"
    )
    restauration.add_argument("fichier", help="fichier .dump à restaurer")
    restauration.add_argument(
        "--cible", required=True, help="base cible (doit déjà exister)"
    )
    restauration.add_argument(
        "--confirmer",
        action="store_true",
        help="confirmation explicite : sans elle, la restauration est refusée",
    )
    restauration.add_argument(
        "--forcer",
        action="store_true",
        help="autoriser la restauration par-dessus la base d'origine",
    )

    rotation = subparsers.add_parser(
        "rotation", help="supprimer les sauvegardes hors rétention"
    )
    rotation.add_argument(
        "--quotidiennes",
        type=int,
        help="sauvegardes quotidiennes conservées (défaut : SAUVEGARDE_QUOTIDIENNES ou 7)",
    )
    rotation.add_argument(
        "--hebdomadaires",
        type=int,
        help="sauvegardes hebdomadaires conservées (défaut : SAUVEGARDE_HEBDOMADAIRES ou 4)",
    )
    rotation.add_argument(
        "--simulation",
        action="store_true",
        help="afficher ce qui serait supprimé, sans rien supprimer",
    )

    liste = subparsers.add_parser(
        "liste", help="inventaire des sauvegardes (âge, taille, état)"
    )
    liste.add_argument(
        "--verifier",
        action="store_true",
        help="recalculer aussi l'empreinte SHA-256 de chaque sauvegarde",
    )
    return parser


def _print_liste(config: Config, verify: bool) -> int:
    backups = list_backups(config.backup_dir)
    if not backups:
        print(f"Aucune sauvegarde dans {config.backup_dir}.")
        return EXIT_OK
    print(f"{'Fichier':<42} {'Base':<16} {'Date':<20} {'Âge':<14} {'Taille':>10}  État")
    for backup in backups:
        state = backup.state
        if verify and backup.manifest is not None:
            result = verify_backup(config, backup.path, check_listing=False)
            state = "ok (SHA-256 vérifiée)" if result.ok else "INVALIDE : " + "; ".join(result.problems)
        print(
            f"{backup.path.name:<42} {backup.database:<16} "
            f"{backup.created_at.strftime('%Y-%m-%d %H:%M'):<20} "
            f"{format_age(backup.created_at):<14} "
            f"{format_size(backup.size_bytes):>10}  {state}"
        )
    total = sum(backup.size_bytes for backup in backups)
    print(f"\n{len(backups)} sauvegarde(s), {format_size(total)} au total dans {config.backup_dir}.")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    args = build_parser().parse_args(argv)
    try:
        config = Config.from_env()
        if args.dossier:
            config.backup_dir = Path(args.dossier)

        if args.commande == "sauvegarde":
            backup = create_backup(config, database=args.base)
            print(f"Sauvegarde créée : {backup.path}")
            print(f"Manifeste : {backup.manifest_path}")
            return EXIT_OK

        if args.commande == "verification":
            result = verify_backup(config, Path(args.fichier))
            if result.ok:
                detail = (
                    f", {result.toc_entries} objet(s) dans l'archive"
                    if result.toc_entries is not None
                    else ""
                )
                print(f"Vérification réussie : {args.fichier}{detail}.")
                return EXIT_OK
            print(
                f"Vérification en échec : {args.fichier} — "
                + "; ".join(result.problems),
                file=sys.stderr,
            )
            return EXIT_VERIFICATION_FAILED

        if args.commande == "restauration":
            manifest = restore_backup(
                config,
                Path(args.fichier),
                target_database=args.cible,
                confirmed=args.confirmer,
                force=args.forcer,
            )
            print(
                f"Restauration terminée : base {manifest.database} du "
                f"{manifest.created_at.strftime('%Y-%m-%d %H:%M')} "
                f"restaurée dans {args.cible}."
            )
            return EXIT_OK

        if args.commande == "rotation":
            keep_daily = (
                args.quotidiennes if args.quotidiennes is not None else config.keep_daily
            )
            keep_weekly = (
                args.hebdomadaires
                if args.hebdomadaires is not None
                else config.keep_weekly
            )
            if keep_daily < 0 or keep_weekly < 0:
                raise ConfigError("La rétention ne peut pas être négative.")
            plan = apply_rotation(
                config.backup_dir, keep_daily, keep_weekly, dry_run=args.simulation
            )
            mode = "Simulation" if args.simulation else "Rotation"
            print(
                f"{mode} : {len(plan.keep)} conservée(s), "
                f"{len(plan.delete)} {'à supprimer' if args.simulation else 'supprimée(s)'}, "
                f"{len(plan.orphan_manifests)} manifeste(s) orphelin(s)."
            )
            for backup in plan.delete:
                print(f"  {'à supprimer' if args.simulation else 'supprimée'} : {backup.path.name}")
            return EXIT_OK

        if args.commande == "liste":
            return _print_liste(config, verify=args.verifier)

        return EXIT_ERROR  # pragma: no cover - argparse garantit la commande
    except LockError as error:
        print(f"Erreur : {error}", file=sys.stderr)
        return EXIT_LOCKED
    except (BackupError, ConfigError) as error:
        print(f"Erreur : {error}", file=sys.stderr)
        return EXIT_ERROR
