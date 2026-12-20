"""Task 1 — rebuild people/faces vers des colonnes nullables + nouvelles colonnes.

On construit l'ANCIEN schéma à la main (trip_id/photo_id NOT NULL, sans
famileo_photo_id/confirmed) — car Base.metadata.create_all créerait déjà le
nouveau schéma — puis on vérifie que la migration le transforme sans perdre de
données, et qu'elle est idempotente.
"""

from sqlalchemy import create_engine, text

from app.main import _migrate_identity_globalization


OLD_SCHEMA = [
    "CREATE TABLE trips (id INTEGER NOT NULL PRIMARY KEY, name VARCHAR(255))",
    "CREATE TABLE photos (id INTEGER NOT NULL PRIMARY KEY, trip_id INTEGER)",
    "CREATE TABLE famileo_photos (id INTEGER NOT NULL PRIMARY KEY, sha256 VARCHAR(64))",
    (
        "CREATE TABLE people (id INTEGER NOT NULL PRIMARY KEY, "
        "trip_id INTEGER NOT NULL, name VARCHAR(255), role VARCHAR(255), "
        "description TEXT, created_at DATETIME, "
        "FOREIGN KEY(trip_id) REFERENCES trips(id))"
    ),
    (
        "CREATE TABLE faces (id INTEGER NOT NULL PRIMARY KEY, "
        "photo_id INTEGER NOT NULL, person_id INTEGER, embedding BLOB, "
        "crop_path VARCHAR(500), bbox_x FLOAT, bbox_y FLOAT, bbox_w FLOAT, "
        "bbox_h FLOAT, confidence FLOAT, created_at DATETIME, "
        "FOREIGN KEY(photo_id) REFERENCES photos(id) ON DELETE CASCADE, "
        "FOREIGN KEY(person_id) REFERENCES people(id) ON DELETE SET NULL)"
    ),
    "INSERT INTO trips (id, name) VALUES (1, 'Vietnam')",
    "INSERT INTO photos (id, trip_id) VALUES (1, 1)",
    "INSERT INTO people (id, trip_id, name, role) VALUES (1, 1, 'Linh', 'notre fille')",
    "INSERT INTO faces (id, photo_id, person_id, embedding, confidence) "
    "VALUES (1, 1, 1, X'7878', 0.9)",
]


def _notnull(conn, table, col):
    for row in conn.execute(text(f"PRAGMA table_info({table})")):
        if row[1] == col:
            return row[3]  # notnull flag
    raise AssertionError(f"colonne {col} absente de {table}")


def _cols(conn, table):
    return {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})"))}


def test_migration_makes_columns_nullable_and_preserves_rows(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    with engine.begin() as conn:
        for stmt in OLD_SCHEMA:
            conn.execute(text(stmt))

    with engine.begin() as conn:
        _migrate_identity_globalization(conn)

    with engine.connect() as conn:
        assert _notnull(conn, "people", "trip_id") == 0
        assert _notnull(conn, "faces", "photo_id") == 0
        assert {"famileo_photo_id", "confirmed"} <= _cols(conn, "faces")
        # données préservées
        person = conn.execute(text("SELECT name, role FROM people WHERE id=1")).fetchone()
        assert person == ("Linh", "notre fille")
        face = conn.execute(
            text("SELECT photo_id, person_id, embedding, confirmed FROM faces WHERE id=1")
        ).fetchone()
        assert face[0] == 1 and face[1] == 1
        assert face[2] == b"xx"  # X'7878'
        assert face[3] in (0, False)
        # on peut désormais insérer une personne globale et un visage de gazette
        conn.execute(text("INSERT INTO famileo_photos (id, sha256) VALUES (5, 'z')"))
        conn.execute(text("INSERT INTO people (id, name) VALUES (2, 'Mamie')"))
        conn.execute(
            text("INSERT INTO faces (id, famileo_photo_id, person_id, confirmed) VALUES (2, 5, 2, 1)")
        )
        conn.commit()


def test_migration_is_idempotent(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    with engine.begin() as conn:
        for stmt in OLD_SCHEMA:
            conn.execute(text(stmt))
    with engine.begin() as conn:
        _migrate_identity_globalization(conn)
    with engine.begin() as conn:
        _migrate_identity_globalization(conn)  # 2e passage : ne doit rien casser
    with engine.connect() as conn:
        n = conn.execute(text("SELECT COUNT(*) FROM faces")).scalar()
        assert n == 1
        assert _notnull(conn, "faces", "photo_id") == 0
