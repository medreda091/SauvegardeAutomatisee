"""Tests de la configuration par l'environnement et du verrou."""

import pytest

from app.config import Config, ConfigError, validate_database_name
from app.lock import FileLock, LockError


def test_config_par_defaut():
    config = Config.from_env({})
    assert config.host == "localhost"
    assert config.port == 5432
    assert config.user == "postgres"
    assert config.keep_daily == 7
    assert config.keep_weekly == 4


def test_config_depuis_environnement(tmp_path):
    config = Config.from_env(
        {
            "PGHOST": "db.interne",
            "PGPORT": "5433",
            "PGUSER": "sauvegarde",
            "PGDATABASE": "app_demo",
            "SAUVEGARDE_DOSSIER": str(tmp_path),
            "SAUVEGARDE_QUOTIDIENNES": "14",
            "SAUVEGARDE_HEBDOMADAIRES": "8",
        }
    )
    assert config.host == "db.interne"
    assert config.port == 5433
    assert config.database == "app_demo"
    assert config.backup_dir == tmp_path
    assert config.keep_daily == 14
    assert config.keep_weekly == 8


def test_config_port_invalide():
    with pytest.raises(ConfigError):
        Config.from_env({"PGPORT": "pas-un-nombre"})
    with pytest.raises(ConfigError):
        Config.from_env({"PGPORT": "70000"})


def test_config_retention_negative_refusee():
    with pytest.raises(ConfigError):
        Config.from_env({"SAUVEGARDE_QUOTIDIENNES": "-1"})


def test_mot_de_passe_jamais_affiche():
    config = Config.from_env({"PGPASSWORD": "secret-de-test"})
    assert "secret-de-test" not in repr(config)
    # En revanche il est bien transmis aux processus fils par l'environnement.
    assert config.subprocess_env()["PGPASSWORD"] == "secret-de-test"


def test_nom_de_base_valide_ou_refuse():
    assert validate_database_name("app_demo-2") == "app_demo-2"
    for invalide in ("", "base; DROP TABLE", "base avec espaces", "base/x"):
        with pytest.raises(ConfigError):
            validate_database_name(invalide)


def test_base_manquante_erreur_explicite():
    with pytest.raises(ConfigError):
        Config.from_env({}).require_database()


def test_verrou_empeche_le_chevauchement(tmp_path):
    with FileLock(tmp_path):
        with pytest.raises(LockError):
            FileLock(tmp_path).acquire()
    # Une fois libéré, le verrou peut être repris.
    with FileLock(tmp_path):
        pass


def test_verrou_libere_meme_en_cas_d_erreur(tmp_path):
    with pytest.raises(RuntimeError):
        with FileLock(tmp_path):
            raise RuntimeError("panne simulée")
    assert not (tmp_path / ".verrou-sauvegarde").exists()
