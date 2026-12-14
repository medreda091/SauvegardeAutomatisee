"""Verrou anti-chevauchement : une seule sauvegarde à la fois.

Deux lancements simultanés (cron qui déborde sur le suivant, lancement
manuel pendant le timer systemd...) écriraient dans le même dossier et
pourraient se marcher dessus. Le verrou est un fichier créé avec
O_CREAT | O_EXCL : si le fichier existe déjà, une autre sauvegarde est
en cours et on s'arrête proprement au lieu de forcer.
"""

from __future__ import annotations

import os
import secrets
from datetime import datetime
from pathlib import Path

LOCK_FILENAME = ".verrou-sauvegarde"


class LockError(RuntimeError):
    """Une autre sauvegarde est déjà en cours."""


class FileLock:
    """Verrou par fichier, à utiliser comme gestionnaire de contexte."""

    def __init__(self, directory: Path):
        self.path = Path(directory) / LOCK_FILENAME
        self._token = secrets.token_hex(8)

    def acquire(self) -> "FileLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            holder = ""
            try:
                holder = self.path.read_text(encoding="utf-8").strip()
            except OSError:
                pass
            raise LockError(
                "Une autre sauvegarde semble déjà en cours "
                f"(verrou : {self.path}"
                + (f", contenu : {holder}" if holder else "")
                + "). Si ce n'est pas le cas, supprimer le fichier verrou."
            ) from None
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(
                f"pid={os.getpid()} debut={datetime.now().isoformat(timespec='seconds')} "
                f"jeton={self._token}\n"
            )
        return self

    def release(self) -> None:
        # Ne supprimer que notre propre verrou : si le fichier a été
        # remplacé entre-temps, il appartient à un autre processus.
        try:
            content = self.path.read_text(encoding="utf-8")
        except OSError:
            return
        if f"jeton={self._token}" in content:
            self.path.unlink(missing_ok=True)

    def __enter__(self) -> "FileLock":
        return self.acquire()

    def __exit__(self, *exc_info) -> None:
        self.release()
