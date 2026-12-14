"""Tests de la sauvegarde et de la vérification, pg_dump simulé.

Aucun serveur PostgreSQL n'est requis : un faux runner joue le rôle de
pg_dump / pg_restore en écrivant un fichier d'archive factice. Le vrai
cycle contre PostgreSQL 16 est prouvé par le job d'intégration de la CI.
"""

import hashlib
import json
import subprocess
from datetime import datetime, timezone

import pytest

from app.config import Config
from app.postgres import (
    BackupError,
    build_pg_dump_command,
    build_pg_restore_command,
    build_pg_restore_list_command,
    create_backup,
    verify_backup,
)
from app.storage import Manifest, manifest_path_for, sha256_file

MOMENT = datetime(2026, 12, 14, 2, 30, tzinfo=timezone.utc)
CONTENU = b"archive pg_dump factice pour les tests"


def config(tmp_path):
    return Config(
        host="db.interne",
        port=5433,
        user="sauvegarde",
        password="secret-de-test",
        database="app_demo",
        backup_dir=tmp_path,
    )


def faux_pg_dump(commande, env):
    """Simule pg_dump : écrit l'archive à l'endroit demandé par -f."""
    sortie = commande[commande.index("-f") + 1]
    with open(sortie, "wb") as handle:
        handle.write(CONTENU)
    return subprocess.CompletedProcess(commande, 0, stdout="", stderr="")


def test_commande_pg_dump_format_custom_sans_secret(tmp_path):
    commande = build_pg_dump_command(config(tmp_path), "app_demo", tmp_path / "x.dump")
    assert commande[0] == "pg_dump"
    assert "-Fc" in commande
    assert commande[-1] == "app_demo"
    assert "secret-de-test" not in " ".join(commande)


def test_commande_pg_restore_cible_et_nettoyage(tmp_path):
    commande = build_pg_restore_command(
        config(tmp_path), tmp_path / "x.dump", "app_restauree"
    )
    assert commande[0] == "pg_restore"
    assert commande[commande.index("-d") + 1] == "app_restauree"
    assert "--clean" in commande and "--if-exists" in commande
    assert "secret-de-test" not in " ".join(commande)


def test_commande_pg_restore_list(tmp_path):
    commande = build_pg_restore_list_command(config(tmp_path), tmp_path / "x.dump")
    assert commande == ["pg_restore", "--list", str(tmp_path / "x.dump")]


def test_sauvegarde_cree_archive_manifeste_et_empreinte(tmp_path):
    sauvegarde = create_backup(config(tmp_path), now=MOMENT, runner=faux_pg_dump)
    assert sauvegarde.path.name == "app_demo_20261214-023000.dump"
    assert sauvegarde.path.read_bytes() == CONTENU
    manifeste = json.loads(manifest_path_for(sauvegarde.path).read_text())
    assert manifeste["database"] == "app_demo"
    assert manifeste["size_bytes"] == len(CONTENU)
    assert manifeste["sha256"] == hashlib.sha256(CONTENU).hexdigest()
    assert manifeste["format"] == "custom"
    assert manifeste["tool_version"]
    # Aucun fichier temporaire ne doit rester derrière.
    assert not list(tmp_path.glob("*.part"))


def test_sauvegarde_mot_de_passe_transmis_par_environnement(tmp_path):
    environnements = []

    def runner(commande, env):
        environnements.append(env)
        return faux_pg_dump(commande, env)

    create_backup(config(tmp_path), now=MOMENT, runner=runner)
    assert environnements[0]["PGPASSWORD"] == "secret-de-test"
    assert environnements[0]["PGHOST"] == "db.interne"


def test_sauvegarde_en_echec_ne_laisse_rien(tmp_path):
    def runner(commande, env):
        sortie = commande[commande.index("-f") + 1]
        with open(sortie, "wb") as handle:
            handle.write(b"debut d'archive tronquee")
        return subprocess.CompletedProcess(
            commande, 1, stdout="", stderr="pg_dump: erreur: connexion refusee"
        )

    with pytest.raises(BackupError):
        create_backup(config(tmp_path), now=MOMENT, runner=runner)
    assert list(tmp_path.iterdir()) == []


def test_sauvegarde_pg_dump_introuvable(tmp_path):
    def runner(commande, env):
        raise FileNotFoundError(commande[0])

    with pytest.raises(BackupError, match="postgresql-client"):
        create_backup(config(tmp_path), now=MOMENT, runner=runner)


def test_sauvegarde_doublon_meme_seconde_refusee(tmp_path):
    create_backup(config(tmp_path), now=MOMENT, runner=faux_pg_dump)
    with pytest.raises(BackupError):
        create_backup(config(tmp_path), now=MOMENT, runner=faux_pg_dump)


def test_empreinte_sha256_connue(tmp_path):
    fichier = tmp_path / "donnees.bin"
    fichier.write_bytes(b"abc")
    # Valeur de référence bien connue pour "abc".
    assert sha256_file(fichier) == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


def test_verification_reussie_sans_pg_restore(tmp_path, monkeypatch):
    sauvegarde = create_backup(config(tmp_path), now=MOMENT, runner=faux_pg_dump)
    monkeypatch.setattr("app.postgres.shutil.which", lambda _: None)
    resultat = verify_backup(config(tmp_path), sauvegarde.path)
    assert resultat.ok
    assert resultat.problems == []
    assert resultat.toc_entries is None  # sommaire non contrôlé, pas une erreur


def test_verification_detecte_archive_modifiee(tmp_path):
    sauvegarde = create_backup(config(tmp_path), now=MOMENT, runner=faux_pg_dump)
    sauvegarde.path.write_bytes(b"contenu remplace apres coup, meme taille a peu pres")
    resultat = verify_backup(config(tmp_path), sauvegarde.path, check_listing=False)
    assert not resultat.ok
    assert any("SHA-256" in probleme for probleme in resultat.problems)


def test_verification_sans_manifeste(tmp_path):
    orpheline = tmp_path / "app_demo_20261214-023000.dump"
    orpheline.write_bytes(CONTENU)
    resultat = verify_backup(config(tmp_path), orpheline, check_listing=False)
    assert not resultat.ok
    assert any("manifeste" in probleme for probleme in resultat.problems)


def test_verification_fichier_introuvable(tmp_path):
    resultat = verify_backup(config(tmp_path), tmp_path / "absent.dump")
    assert not resultat.ok


def test_verification_sommaire_pg_restore(tmp_path, monkeypatch):
    sauvegarde = create_backup(config(tmp_path), now=MOMENT, runner=faux_pg_dump)
    monkeypatch.setattr("app.postgres.shutil.which", lambda _: "/usr/bin/pg_restore")

    def runner(commande, env):
        assert "--list" in commande
        sortie = "; sommaire\n123; TABLE public clients\n124; TABLE DATA public clients\n"
        return subprocess.CompletedProcess(commande, 0, stdout=sortie, stderr="")

    resultat = verify_backup(config(tmp_path), sauvegarde.path, runner=runner)
    assert resultat.ok
    assert resultat.toc_entries == 2


def test_manifeste_aller_retour(tmp_path):
    sauvegarde = create_backup(config(tmp_path), now=MOMENT, runner=faux_pg_dump)
    relu = Manifest.read_for(sauvegarde.path)
    assert relu.database == "app_demo"
    assert relu.created_at == MOMENT
    assert relu.sha256 == sauvegarde.manifest.sha256
