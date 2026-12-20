"""CLI to manage Gazette Famileo ingest tokens.

Run inside the backend container:

    docker compose exec backend python -m app.famileo_tokens list
    docker compose exec backend python -m app.famileo_tokens create "iphone-vincent"
    docker compose exec backend python -m app.famileo_tokens revoke 3

`create` prints the plaintext token ONCE — copy it into the iOS Shortcut's
Authorization header. Only its scrypt hash is stored; it cannot be recovered.
`revoke` takes an id (from `list`) or an exact label.
"""
import sys

from .auth import hash_password
from .database import SessionLocal
from .models import FamileoToken
from .services.famileo import generate_token_plaintext


def _list(db):
    tokens = db.query(FamileoToken).order_by(FamileoToken.id).all()
    if not tokens:
        print("Aucun token.")
        return
    print(f"{'ID':>3}  {'ÉTAT':<8} {'PRÉFIXE':<10} {'DERNIER USAGE':<20} LABEL")
    for t in tokens:
        state = "révoqué" if t.revoked else "actif"
        last = t.last_used_at.strftime("%Y-%m-%d %H:%M") if t.last_used_at else "jamais"
        print(f"{t.id:>3}  {state:<8} {t.prefix + '…':<10} {last:<20} {t.label}")


def _create(db, label: str):
    plaintext = generate_token_plaintext()
    tok = FamileoToken(
        label=label,
        token_hash=hash_password(plaintext),
        prefix=plaintext[:8],
    )
    db.add(tok)
    db.commit()
    db.refresh(tok)
    print(f"Token #{tok.id} créé pour « {label} ».")
    print("Copie-le maintenant, il ne sera plus affiché :\n")
    print(f"    {plaintext}\n")
    print("En-tête HTTP à utiliser :")
    print(f"    Authorization: Bearer {plaintext}")


def _revoke(db, ident: str):
    q = db.query(FamileoToken)
    tok = None
    if ident.isdigit():
        tok = q.filter(FamileoToken.id == int(ident)).first()
    if tok is None:
        tok = q.filter(FamileoToken.label == ident).first()
    if tok is None:
        print(f"Token introuvable : {ident}")
        sys.exit(1)
    tok.revoked = True
    db.commit()
    print(f"Token #{tok.id} (« {tok.label} ») révoqué.")


def main(argv: list[str]) -> None:
    if not argv or argv[0] not in ("list", "create", "revoke"):
        print(__doc__)
        sys.exit(2)
    cmd = argv[0]
    with SessionLocal() as db:
        if cmd == "list":
            _list(db)
        elif cmd == "create":
            if len(argv) < 2:
                print("Usage: create \"<label>\"")
                sys.exit(2)
            _create(db, argv[1])
        elif cmd == "revoke":
            if len(argv) < 2:
                print("Usage: revoke <id|label>")
                sys.exit(2)
            _revoke(db, argv[1])


if __name__ == "__main__":
    main(sys.argv[1:])
