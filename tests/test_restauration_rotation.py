"""Tests des garde-fous de restauration, de la rotation et de la CLI."""

import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from app.cli import main
from app.config import Config
from app.postgres import BackupError, create_backup, restore_backup
from app.rotation import apply_rotation, plan_rotation
from app.storage import format_age, format_size, list_backups, manifest_path_for

MOMENT = datetime(2026, 12, 14, 2, 30, tzinfo=timezone.utc)


def config(tmp_path):
    return Config(database="app_demo", backup_dir=tmp_path, password="secret")


def faux_pg_dump(commande, env):
    sortie = commande[commande.index("-f") + 1]
    with open(sortie, "wb") as handle:
        handle.write(b"archive factice")
    return subprocess.CompletedProcess(commande, 0, stdout="", stderr="")


def creer_sauvegarde(tmp_path, moment=MOMENT):
    return create_backup(config(tmp_path), now=moment, runner=faux_pg_dump)


def runner_restauration_ok(appels):
    def runner(commande, env):
        appels.append(commande)
        return subprocess.CompletedProcess(commande, 0, stdout="", stderr="")

    return runner


def test_restauration_sans_confirmation_refusee(tmp_path):
    sauvegarde = creer_sauvegarde(tmp_path)
    with pytest.raises(BackupError, match="--confirmer"):
        restore_backup(config(tmp_path), sauvegarde.path, "app_restauree")


def test_restauration_sur_base_origine_refusee(tmp_path):
    sauvegarde = creer_sauvegarde(tmp_path)
    with pytest.raises(BackupError, match="base d'origine"):
        restore_backup(
            config(tmp_path), sauvegarde.path, "app_demo", confirmed=True
        )


def test_restauration_forcee_sur_base_origine(tmp_path):
    sauvegarde = creer_sauvegarde(tmp_path)
    appels = []
    manifeste = restore_backup(
        config(tmp_path),
        sauvegarde.path,
        "app_demo",
        confirmed=True,
        force=True,
        runner=runner_restauration_ok(appels),
    )
    assert manifeste.database == "app_demo"
    assert appels and appels[0][0] == "pg_restore"


def test_restauration_vers_autre_base(tmp_path):
    sauvegarde = creer_sauvegarde(tmp_path)
    appels = []
    restore_backup(
        config(tmp_path),
        sauvegarde.path,
        "app_restauree",
        confirmed=True,
        runner=runner_restauration_ok(appels),
    )
    commande = appels[0]
    assert commande[commande.index("-d") + 1] == "app_restauree"
    assert str(sauvegarde.path) in commande


def test_restauration_archive_corrompue_bloquee(tmp_path):
    sauvegarde = creer_sauvegarde(tmp_path)
    sauvegarde.path.write_bytes(b"archive modifiee apres la sauvegarde")
    appels = []
    with pytest.raises(BackupError, match="non intègre"):
        restore_backup(
            config(tmp_path),
            sauvegarde.path,
            "app_restauree",
            confirmed=True,
            runner=runner_restauration_ok(appels),
        )
    assert appels == []  # pg_restore n'a jamais été lancé


def test_restauration_echec_pg_restore(tmp_path):
    sauvegarde = creer_sauvegarde(tmp_path)

    def runner(commande, env):
        return subprocess.CompletedProcess(
            commande, 1, stdout="", stderr="pg_restore: erreur: base cible absente"
        )

    with pytest.raises(BackupError, match="Restauration en échec"):
        restore_backup(
            config(tmp_path),
            sauvegarde.path,
            "app_restauree",
            confirmed=True,
            runner=runner,
        )


def peupler(tmp_path, jours):
    """Crée une sauvegarde par jour, du plus ancien au plus récent."""
    base = datetime(2026, 11, 1, 2, 30, tzinfo=timezone.utc)
    for decalage in jours:
        creer_sauvegarde(tmp_path, base + timedelta(days=decalage))


def test_rotation_quotidienne_et_hebdomadaire(tmp_path):
    # 30 sauvegardes quotidiennes, rétention 7 jours + 4 semaines :
    # les 7 plus récentes plus une par semaine pour les semaines
    # précédentes, le reste part.
    peupler(tmp_path, range(30))
    plan = plan_rotation(list_backups(tmp_path), keep_daily=7, keep_weekly=4)
    noms_gardes = {sauvegarde.path.name for sauvegarde in plan.keep}
    assert len(plan.keep) + len(plan.delete) == 30
    assert len(plan.keep) >= 7
    # La plus récente est toujours conservée, la plus ancienne non.
    assert max(noms_gardes) == "app_demo_20261130-023000.dump"
    assert "app_demo_20261101-023000.dump" not in noms_gardes


def test_rotation_plusieurs_sauvegardes_meme_jour(tmp_path):
    # Trois sauvegardes le même jour : seule la plus récente du jour
    # compte pour la rétention quotidienne.
    for heure in (2, 8, 14):
        creer_sauvegarde(
            tmp_path, datetime(2026, 12, 14, heure, 30, tzinfo=timezone.utc)
        )
    plan = plan_rotation(list_backups(tmp_path), keep_daily=7, keep_weekly=4)
    assert [s.path.name for s in plan.keep] == ["app_demo_20261214-143000.dump"]
    assert len(plan.delete) == 2


def test_rotation_simulation_ne_supprime_rien(tmp_path):
    peupler(tmp_path, range(10))
    plan = apply_rotation(tmp_path, keep_daily=3, keep_weekly=1, dry_run=True)
    assert plan.delete
    assert len(list_backups(tmp_path)) == 10


def test_rotation_supprime_archive_et_manifeste(tmp_path):
    peupler(tmp_path, range(10))
    plan = apply_rotation(tmp_path, keep_daily=3, keep_weekly=1)
    for sauvegarde in plan.delete:
        assert not sauvegarde.path.exists()
        assert not manifest_path_for(sauvegarde.path).exists()
    assert len(list_backups(tmp_path)) == len(plan.keep)


def test_rotation_nettoie_les_manifestes_orphelins(tmp_path):
    creer_sauvegarde(tmp_path)
    orphelin = tmp_path / "app_demo_20260101-023000.manifeste.json"
    orphelin.write_text("{}")
    plan = apply_rotation(tmp_path, keep_daily=7, keep_weekly=4)
    assert plan.orphan_manifests == [orphelin]
    assert not orphelin.exists()


def test_liste_inventaire_et_etat(tmp_path):
    peupler(tmp_path, range(3))
    sauvegardes = list_backups(tmp_path)
    assert len(sauvegardes) == 3
    assert sauvegardes[0].created_at > sauvegardes[-1].created_at
    assert all(sauvegarde.state == "ok" for sauvegarde in sauvegardes)


def test_formatage_taille_et_age():
    assert format_size(512) == "512 o"
    assert format_size(2048) == "2,0 Kio"
    assert format_size(5 * 1024 * 1024) == "5,0 Mio"
    maintenant = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    assert format_age(maintenant - timedelta(minutes=5), maintenant) == "il y a 5 min"
    assert format_age(maintenant - timedelta(hours=3), maintenant) == "il y a 3 h"
    assert format_age(maintenant - timedelta(days=9), maintenant) == "il y a 9 j"


def test_cli_liste_et_rotation_simulation(tmp_path, monkeypatch, capsys):
    peupler(tmp_path, range(10))
    monkeypatch.setenv("SAUVEGARDE_DOSSIER", str(tmp_path))
    assert main(["liste"]) == 0
    sortie = capsys.readouterr().out
    assert "10 sauvegarde(s)" in sortie
    assert main(["rotation", "--simulation", "--quotidiennes", "3",
                 "--hebdomadaires", "1"]) == 0
    assert "Simulation" in capsys.readouterr().out
    assert len(list_backups(tmp_path)) == 10  # rien n'a été supprimé


def test_cli_restauration_sans_confirmer_code_erreur(tmp_path, monkeypatch):
    sauvegarde = creer_sauvegarde(tmp_path)
    monkeypatch.setenv("SAUVEGARDE_DOSSIER", str(tmp_path))
    code = main(["restauration", str(sauvegarde.path), "--cible", "app_restauree"])
    assert code == 1


def test_cli_verification_archive_modifiee_code_4(tmp_path, monkeypatch):
    sauvegarde = creer_sauvegarde(tmp_path)
    sauvegarde.path.write_bytes(b"contenu modifie")
    monkeypatch.setenv("SAUVEGARDE_DOSSIER", str(tmp_path))
    assert main(["verification", str(sauvegarde.path)]) == 4
