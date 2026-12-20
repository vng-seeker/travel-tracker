from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import FamileoPhoto


def test_famileo_post_columns_exist(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        p = FamileoPhoto(
            sha256="a" * 64,
            filename="x.jpg",
            original_name="x.jpg",
            famileo_post_id="9001",
            famileo_published_at=datetime(2026, 12, 20, 12, 0, 0),
        )
        db.add(p)
        db.commit()
        pid = p.id
    with Session(engine) as db:
        got = db.get(FamileoPhoto, pid)
        assert got.famileo_post_id == "9001"
        assert got.famileo_published_at == datetime(2026, 12, 20, 12, 0, 0)
