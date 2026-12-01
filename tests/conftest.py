"""Pytest fixtures: each test gets a private copy of the legacy sample DB."""
from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

SAMPLE_DB = Path(__file__).resolve().parents[1] / "sample" / "legacy_devices.db"


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    target = tmp_path / "legacy.db"
    shutil.copy(SAMPLE_DB, target)
    return target


@pytest.fixture()
def settings(db_path: Path) -> Settings:
    return Settings(db_path=str(db_path), default_batch_limit=3, max_batch_limit=10_000)


@pytest.fixture()
def client(settings: Settings) -> TestClient:
    app = create_app(settings)
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def raw_conn(db_path: Path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    yield conn
    conn.close()


@pytest.fixture()
def fresh_client(tmp_path: Path) -> TestClient:
    """App starting on an empty (non-existent) database."""
    app = create_app(Settings(db_path=str(tmp_path / "fresh.db")))
    with TestClient(app) as c:
        yield c
