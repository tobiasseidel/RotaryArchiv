"""Auth Service - Business-Logic für Authentifizierung und Benutzerverwaltung."""

import logging
import os
import secrets

import bcrypt
from sqlalchemy.orm import Session

from src.rotary_archiv.core.models import User, UserRole

logger = logging.getLogger(__name__)

# bcrypt verarbeitet nur die ersten 72 Byte eines Passworts. Wir kappen
# explizit, damit das Verhalten unabhaengig von der bcrypt-Version ist.
# (Die bisherigen passlib-Hashes sind ebenfalls bcrypt-$2b$-Hashes und
# bleiben damit gueltig.)
_BCRYPT_MAX_BYTES = 72

# Fester Dummy-Hash fuer unbekannte Benutzernamen: Der Login verbraucht
# dann dieselbe Rechenzeit wie bei einem existierenden Konto und verraet
# die Existenz eines Benutzers nicht ueber das Timing.
_DUMMY_HASH = b"$2b$12$C6UzMDM.H6dfI/f/IKcEe.7Y8s7eKx0zj1xW0mJfE6p9yuHthV2Qe"


class AuthServiceError(Exception):
    """Basis-Exception für Auth-Service."""


class UserNotFoundError(AuthServiceError):
    def __init__(self, user_id: int | None = None, username: str | None = None):
        if user_id:
            super().__init__(f"Benutzer {user_id} nicht gefunden")
        else:
            super().__init__(f"Benutzer '{username}' nicht gefunden")


class UserConflictError(AuthServiceError):
    def __init__(self, username: str):
        super().__init__(f"Benutzername '{username}' bereits vergeben")


class InvalidCredentialsError(AuthServiceError):
    def __init__(self):
        super().__init__("Ungültige Anmeldedaten")


class InactiveUserError(AuthServiceError):
    def __init__(self, username: str):
        super().__init__(f"Benutzer '{username}' ist deaktiviert")


# ─── Service Functions ──────────────────────────────────────────────────────


def hash_password(password: str) -> str:
    """Passwort hashen (bcrypt, direkt ohne passlib)."""
    raw = password.encode("utf-8")[:_BCRYPT_MAX_BYTES]
    return bcrypt.hashpw(raw, bcrypt.gensalt(rounds=12)).decode("ascii")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Passwort verifizieren."""
    try:
        raw = plain_password.encode("utf-8")[:_BCRYPT_MAX_BYTES]
        return bcrypt.checkpw(raw, hashed_password.encode("ascii"))
    except (ValueError, TypeError):
        return False


def authenticate_user(db: Session, username: str, password: str) -> User:
    """Benutzer authentifizieren. Wirft Exception bei Fehler."""
    user = db.query(User).filter(User.username == username).first()
    if not user:
        # Timing-Angleichung: auch ohne Konto einen bcrypt-Vergleich rechnen.
        verify_password(password, _DUMMY_HASH.decode("ascii"))
        raise InvalidCredentialsError()
    if not user.is_active:
        raise InactiveUserError(username)
    if not verify_password(password, user.password_hash):
        raise InvalidCredentialsError()
    return user


def create_user(
    db: Session,
    username: str,
    display_name: str,
    password: str,
    role: UserRole = UserRole.VIEWER,
) -> User:
    """Neuen Benutzer erstellen."""
    existing = db.query(User).filter(User.username == username).first()
    if existing:
        raise UserConflictError(username)

    user = User(
        username=username,
        display_name=display_name,
        password_hash=hash_password(password),
        role=role,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def update_user(
    db: Session,
    user_id: int,
    display_name: str | None = None,
    role: UserRole | None = None,
    is_active: bool | None = None,
    password: str | None = None,
) -> User:
    """Benutzer aktualisieren."""
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise UserNotFoundError(user_id=user_id)

    if display_name is not None:
        user.display_name = display_name
    if role is not None:
        user.role = role
    if is_active is not None:
        user.is_active = is_active
    if password is not None:
        user.password_hash = hash_password(password)

    db.commit()
    db.refresh(user)
    return user


def delete_user(db: Session, user_id: int) -> None:
    """Benutzer löschen."""
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise UserNotFoundError(user_id=user_id)
    db.delete(user)
    db.commit()


def list_users(db: Session, include_inactive: bool = False) -> list[User]:
    """Alle Benutzer auflisten."""
    query = db.query(User)
    if not include_inactive:
        query = query.filter(User.is_active.is_(True))
    return query.order_by(User.username).all()


def get_user(db: Session, user_id: int) -> User:
    """Einzelnen Benutzer laden."""
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise UserNotFoundError(user_id=user_id)
    return user


def get_user_by_username(db: Session, username: str) -> User | None:
    """Benutzer nach Username laden."""
    return db.query(User).filter(User.username == username).first()


def ensure_admin_exists(db: Session) -> User:
    """Stellt sicher, dass ein Admin-Benutzer existiert.

    Legt nur dann einen Admin an, wenn keiner vorhanden ist. Das Passwort
    kommt aus ``ADMIN_INITIAL_PASSWORD`` oder wird zufaellig erzeugt und
    einmalig ins Log geschrieben -- ein festes ``admin/admin`` gibt es
    nicht mehr. Nach dem ersten Login muss es geaendert werden.
    """
    admin = db.query(User).filter(User.role == UserRole.ADMIN).first()
    if admin:
        return admin

    initial_password = os.getenv("ADMIN_INITIAL_PASSWORD")
    generated = not initial_password
    if generated:
        initial_password = secrets.token_urlsafe(18)

    admin = create_user(
        db,
        username="admin",
        display_name="Administrator",
        password=initial_password,
        role=UserRole.ADMIN,
    )
    if generated:
        logger.warning(
            "Kein Admin-Konto vorhanden: Benutzer 'admin' mit zufaelligem "
            "Initialpasswort angelegt: %s -- bitte sofort nach dem ersten "
            "Login aendern.",
            initial_password,
        )
    return admin
