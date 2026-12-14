"""Rotation des anciennes sauvegardes : rétention quotidienne + hebdomadaire.

Politique, inspirée du schéma grand-père / père / fils simplifié :
- on garde la sauvegarde la plus récente de chacun des N derniers jours
  où une sauvegarde existe (rétention quotidienne) ;
- on garde en plus la plus récente de chacune des M dernières semaines
  ISO où une sauvegarde existe (rétention hebdomadaire), ce qui donne
  des points de retour plus anciens sans tout conserver ;
- tout le reste est supprimé, manifeste compris, ainsi que les
  manifestes orphelins dont l'archive a déjà disparu.

Le mode simulation calcule et affiche le plan sans rien supprimer :
à lancer avant de brancher la rotation dans cron.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from .storage import Backup, list_backups, orphan_manifests

logger = logging.getLogger("sauvegarde")


@dataclass
class RotationPlan:
    """Ce que la rotation garderait et supprimerait."""

    keep: list[Backup] = field(default_factory=list)
    delete: list[Backup] = field(default_factory=list)
    orphan_manifests: list[Path] = field(default_factory=list)


def plan_rotation(
    backups: list[Backup], keep_daily: int, keep_weekly: int
) -> RotationPlan:
    """Calcule les sauvegardes à garder et à supprimer, sans toucher au disque.

    ``backups`` est attendu de la plus récente à la plus ancienne
    (l'ordre renvoyé par list_backups).
    """
    ordered = sorted(backups, key=lambda backup: backup.created_at, reverse=True)
    keepers: set[Path] = set()

    seen_days: set = set()
    for backup in ordered:
        day = backup.created_at.date()
        if day in seen_days:
            continue
        seen_days.add(day)
        if len(seen_days) <= keep_daily:
            keepers.add(backup.path)

    seen_weeks: set = set()
    for backup in ordered:
        iso = backup.created_at.isocalendar()
        week = (iso.year, iso.week)
        if week in seen_weeks:
            continue
        seen_weeks.add(week)
        if len(seen_weeks) <= keep_weekly:
            keepers.add(backup.path)

    return RotationPlan(
        keep=[backup for backup in ordered if backup.path in keepers],
        delete=[backup for backup in ordered if backup.path not in keepers],
    )


def apply_rotation(
    directory: Path,
    keep_daily: int,
    keep_weekly: int,
    dry_run: bool = False,
) -> RotationPlan:
    """Applique la rotation dans un dossier, ou simule si dry_run."""
    directory = Path(directory)
    plan = plan_rotation(list_backups(directory), keep_daily, keep_weekly)
    plan.orphan_manifests = orphan_manifests(directory)

    verb = "serait supprimée" if dry_run else "supprimée"
    for backup in plan.delete:
        logger.info("Rotation : %s %s.", backup.path.name, verb)
        if not dry_run:
            backup.path.unlink(missing_ok=True)
            backup.manifest_path.unlink(missing_ok=True)
    for orphan in plan.orphan_manifests:
        logger.info("Rotation : manifeste orphelin %s %s.", orphan.name, verb)
        if not dry_run:
            orphan.unlink(missing_ok=True)
    logger.info(
        "Rotation %s : %d sauvegarde(s) conservée(s), %d %s, %d manifeste(s) orphelin(s).",
        "simulée" if dry_run else "terminée",
        len(plan.keep),
        len(plan.delete),
        "à supprimer" if dry_run else "supprimée(s)",
        len(plan.orphan_manifests),
    )
    return plan
