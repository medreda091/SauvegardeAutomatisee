"""Fichiers de sauvegarde : nom horodaté, manifeste JSON, empreinte SHA-256.

Chaque sauvegarde est une paire de fichiers dans le dossier de stockage :
``<base>_<AAAAMMJJ-HHMMSS>.dump`` (archive pg_dump au format custom) et
``<base>_<AAAAMMJJ-HHMMSS>.manifeste.json`` (base, date, taille, empreinte
SHA-256, version de l'outil). Le manifeste permet de vérifier l'intégrité
d'une sauvegarde des mois plus tard, sans base de données de suivi.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import __version__

DUMP_SUFFIX = ".dump"
MANIFEST_SUFFIX = ".manifeste.json"
# Exemple : app_demo_20261214-023000.dump
BACKUP_NAME_PATTERN = re.compile(
    r"^(?P<database>[A-Za-z0-9_-]+)_(?P<stamp>\d{8}-\d{6})\.dump$"
)
STAMP_FORMAT = "%Y%m%d-%H%M%S"


def backup_filename(database: str, moment: datetime) -> str:
    """Nom horodaté d'une sauvegarde, triable chronologiquement."""
    return f"{database}_{moment.strftime(STAMP_FORMAT)}{DUMP_SUFFIX}"


def manifest_path_for(dump_path: Path) -> Path:
    """Chemin du manifeste associé à un fichier de sauvegarde."""
    name = dump_path.name
    if name.endswith(DUMP_SUFFIX):
        name = name[: -len(DUMP_SUFFIX)]
    return dump_path.with_name(name + MANIFEST_SUFFIX)


def sha256_file(path: Path) -> str:
    """Empreinte SHA-256 d'un fichier, lue par blocs (gros fichiers OK)."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass
class Manifest:
    """Métadonnées d'une sauvegarde, écrites à côté de l'archive."""

    database: str
    created_at: datetime
    file: str
    size_bytes: int
    sha256: str
    tool_version: str = __version__
    format: str = "custom"

    def to_dict(self) -> dict:
        return {
            "database": self.database,
            "created_at": self.created_at.isoformat(timespec="seconds"),
            "file": self.file,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "tool_version": self.tool_version,
            "format": self.format,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Manifest":
        return cls(
            database=data["database"],
            created_at=datetime.fromisoformat(data["created_at"]),
            file=data["file"],
            size_bytes=int(data["size_bytes"]),
            sha256=data["sha256"],
            tool_version=data.get("tool_version", "inconnue"),
            format=data.get("format", "custom"),
        )

    def write(self, dump_path: Path) -> Path:
        """Écrit le manifeste de façon atomique (fichier temporaire + renommage)."""
        target = manifest_path_for(dump_path)
        temporary = target.with_suffix(target.suffix + ".part")
        temporary.write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        temporary.replace(target)
        return target

    @classmethod
    def read_for(cls, dump_path: Path) -> "Manifest | None":
        """Lit le manifeste d'une sauvegarde, ou None s'il est absent/illisible."""
        path = manifest_path_for(dump_path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return cls.from_dict(data)
        except (OSError, ValueError, KeyError, TypeError):
            return None


@dataclass
class Backup:
    """Une sauvegarde présente dans le dossier de stockage."""

    path: Path
    database: str
    created_at: datetime
    size_bytes: int
    manifest: Manifest | None = None

    @property
    def manifest_path(self) -> Path:
        return manifest_path_for(self.path)

    @property
    def state(self) -> str:
        """État rapide, sans recalculer l'empreinte (voir la commande verification)."""
        if self.manifest is None:
            return "sans manifeste"
        if self.manifest.size_bytes != self.size_bytes:
            return "taille incohérente"
        return "ok"


def parse_backup_name(name: str) -> tuple[str, datetime] | None:
    """Extrait (base, date) d'un nom de fichier de sauvegarde, sinon None."""
    match = BACKUP_NAME_PATTERN.match(name)
    if not match:
        return None
    try:
        moment = datetime.strptime(match.group("stamp"), STAMP_FORMAT)
    except ValueError:
        return None
    # L'horodatage du nom de fichier est en heure locale, comme le manifeste.
    return match.group("database"), moment.replace(
        tzinfo=datetime.now().astimezone().tzinfo
    )


def list_backups(directory: Path) -> list[Backup]:
    """Inventaire des sauvegardes du dossier, de la plus récente à la plus ancienne."""
    directory = Path(directory)
    if not directory.is_dir():
        return []
    backups = []
    for path in directory.iterdir():
        parsed = parse_backup_name(path.name)
        if parsed is None or not path.is_file():
            continue
        database, moment = parsed
        manifest = Manifest.read_for(path)
        if manifest is not None:
            # La date du manifeste fait foi (elle porte le fuseau horaire).
            database, moment = manifest.database, manifest.created_at
        backups.append(
            Backup(
                path=path,
                database=database,
                created_at=moment,
                size_bytes=path.stat().st_size,
                manifest=manifest,
            )
        )
    backups.sort(key=lambda backup: backup.created_at, reverse=True)
    return backups


def orphan_manifests(directory: Path) -> list[Path]:
    """Manifestes dont le fichier de sauvegarde a disparu."""
    directory = Path(directory)
    if not directory.is_dir():
        return []
    orphans = []
    for path in directory.glob(f"*{MANIFEST_SUFFIX}"):
        dump_name = path.name[: -len(MANIFEST_SUFFIX)] + DUMP_SUFFIX
        if not (directory / dump_name).is_file():
            orphans.append(path)
    return sorted(orphans)


def format_size(size_bytes: int) -> str:
    """Taille lisible : 512 o, 3,4 Kio, 12,0 Mio..."""
    size = float(size_bytes)
    for unit in ("o", "Kio", "Mio", "Gio", "Tio"):
        if size < 1024 or unit == "Tio":
            if unit == "o":
                return f"{int(size)} o"
            return f"{size:.1f}".replace(".", ",") + f" {unit}"
        size /= 1024
    return f"{size_bytes} o"  # pragma: no cover - boucle toujours terminée


def format_age(created_at: datetime, now: datetime | None = None) -> str:
    """Âge lisible d'une sauvegarde : « il y a 3 j », « il y a 5 h »..."""
    now = now or datetime.now(created_at.tzinfo)
    seconds = max(0, int((now - created_at).total_seconds()))
    if seconds < 3600:
        minutes = seconds // 60
        return "à l'instant" if minutes == 0 else f"il y a {minutes} min"
    if seconds < 86400:
        return f"il y a {seconds // 3600} h"
    days = seconds // 86400
    return f"il y a {days} j"
