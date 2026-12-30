"""
Auth API - Login, Logout, Benutzerverwaltung
"""

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import ipaddress
import os
import time

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from src.rotary_archiv.api.schemas import (
    LoginRequest,
    LoginResponse,
    PasswordReset,
    ProfileUpdate,
    UserCreate,
    UserResponse,
    UserUpdate,
)
from src.rotary_archiv.config import settings
from src.rotary_archiv.core.database import get_db
from src.rotary_archiv.core.models import RevokedToken, User, UserRole
from src.rotary_archiv.core.permissions import Permissions, has_permission
from src.rotary_archiv.services.auth_service import (
    InactiveUserError,
    InvalidCredentialsError,
    UserConflictError,
    UserNotFoundError,
    authenticate_user,
    create_user,
    delete_user,
    get_user,
    hash_password,
    list_users,
    update_user,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["auth"])

# ─── Session Management ──────────────────────────────────────────────────────

SESSION_COOKIE = "rotary_session"
SESSION_EXPIRE_HOURS = 24  # 1 Tag; vorher 7 Tage

# Der im Git repository dokumentierte Standardschluessel wuerde jede
# Anmeldung im Internet wertlos machen: mit ihm kann sich JEDER selbst
# ein Admin-Token signieren, ohne ein Passwort zu kennen. Deshalb gilt:
# ohne eigenen, starken Schluessel gibt es KEINE Anmeldung -- unabhaengig
# von DEBUG. Der Debug-Bypass aus der ersten Haertungsrunde war ein
# vollstaendiger Auth-Bypass.
DEFAULT_SECRET = "rotary-archiv-secret-change-in-production"
MIN_SECRET_LENGTH = 16

# Login-Rate-Limit: pro Benutzername UND pro Client-IP hoechstens
# LOGIN_MAX_ATTEMPTS Fehlversuche innerhalb von LOGIN_WINDOW_SECONDS.
# Danach gibt es 429, bis das Fenster abgelaufen ist. Das stoppt
# Passwort-Raten (bcrypt bremst, stoppt aber nichts) und User-Enumeration
# ueber wiederholte Versuche.
LOGIN_WINDOW_SECONDS = 15 * 60
LOGIN_MAX_ATTEMPTS = 5
# Obergrenze der Eintraege im Rate-Limit-Dict, damit anonyme Requests mit
# Zufalls-Usernamen nicht den Speicher fuellen koennen.
LOGIN_MAX_KEYS = 50_000

# Fehlversuche je Schluessel ("user:...", "ip:...") -> Zeitstempel.
_login_failures: dict[str, list[float]] = {}
# Abgemeldete Tokens (sha256 des Tokens -> Ablaufzeitpunkt, Unix-Zeit).
# Nur ein Lese-Cache; die dauerhafte Sperre steht in `revoked_tokens`.
_revoked_tokens: dict[str, float] = {}


def _secret_key() -> str:
    """Aktueller Session-Schluessel (env ``AUTH_SECRET_KEY``)."""
    return os.getenv("AUTH_SECRET_KEY", "")


def _secret_is_strong() -> bool:
    secret = _secret_key()
    return (
        bool(secret) and secret != DEFAULT_SECRET and len(secret) >= MIN_SECRET_LENGTH
    )


def _session_secret_usable() -> bool:
    """Nur mit eigenem, starkem Schluessel ist eine Session gueltig.

    Bewusst KEIN Debug-Bypass: mit dem oeffentlich bekannten
    Default-Secret konnte sich jeder ein Admin-Token signieren.
    """
    return _secret_is_strong()


def _create_session_token(user_id: int) -> str:
    """Erstelle ein signiertes Session-Token mit Ausstellungszeitpunkt."""
    payload = f"{user_id}:{datetime.now(timezone.utc).isoformat()}"
    signature = hmac.new(
        _secret_key().encode(), payload.encode(), hashlib.sha256
    ).hexdigest()
    token_data = base64.urlsafe_b64encode(f"{payload}:{signature}".encode()).decode()
    return token_data


def _verify_session_token(token: str, db: Session | None = None) -> int | None:
    """Verifiziere Session-Token und gib user_id zurück.

    Prueft Signatur, Alter (max. SESSION_EXPIRE_HOURS) und Widerruf.
    Ist ``db`` uebergeben, wird zusaetzlich die persistente
    Widerrufsliste (Tabelle ``revoked_tokens``) befragt.
    """
    if not _session_secret_usable():
        return None
    try:
        decoded = base64.urlsafe_b64decode(token.encode()).decode()
        parts = decoded.rsplit(":", 1)
        if len(parts) != 2:
            return None
        payload, signature = parts
        expected_sig = hmac.new(
            _secret_key().encode(), payload.encode(), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(signature, expected_sig):
            return None
        user_id_str, sep, issued_at = payload.partition(":")
        if not sep:
            return None
        user_id = int(user_id_str)
        # Alter pruefen: ein kopierter Token (Log, Diebstahl, MitM) darf
        # nicht ewig gueltig bleiben.
        issued = datetime.fromisoformat(issued_at)
        if issued.tzinfo is None:
            issued = issued.replace(tzinfo=timezone.utc)
        age_seconds = (datetime.now(timezone.utc) - issued).total_seconds()
        if age_seconds > SESSION_EXPIRE_HOURS * 3600:
            return None
        if age_seconds < -300:  # Token aus der Zukunft: manipuliert
            return None
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        if token_hash in _revoked_tokens:
            return None
        if db is not None:
            now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
            revoked = (
                db.query(RevokedToken)
                .filter(
                    RevokedToken.token_hash == token_hash,
                    RevokedToken.expires_at > now_utc,
                )
                .first()
            )
            if revoked is not None:
                return None
        return user_id
    except Exception:
        return None


def _revoke_session_token(token: str | None, db: Session | None = None) -> None:
    """Abgemeldetes Token serverseitig ungueltig machen (Logout)."""
    if not token:
        return
    now = time.time()
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    _revoked_tokens[token_hash] = now + SESSION_EXPIRE_HOURS * 3600
    # Abgelaufene Eintraege mitziehen, sonst waechst die Liste unbegrenzt.
    for key in [k for k, expiry in _revoked_tokens.items() if expiry < now]:
        del _revoked_tokens[key]

    if db is not None:
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        expires_at = now_utc + timedelta(hours=SESSION_EXPIRE_HOURS)
        try:
            # Abgelaufene Widerrufe aufraeumen und den neuen Eintrag
            # dauerhaft speichern (ueberlebt Container-Neustarts).
            db.query(RevokedToken).filter(RevokedToken.expires_at <= now_utc).delete(
                synchronize_session=False
            )
            if db.get(RevokedToken, token_hash) is None:
                db.add(RevokedToken(token_hash=token_hash, expires_at=expires_at))
            db.commit()
        except Exception:
            db.rollback()


def _trusted_proxy_networks() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    nets = []
    for part in settings.trusted_proxies.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            continue
    return nets


def _is_trusted_proxy(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return any(ip in net for net in _trusted_proxy_networks())


def _client_ip(request: Request) -> str:
    """Client-IP hinter vertrauenswuerdigen Reverse-Proxys.

    X-Forwarded-For wird NUR ausgewertet, wenn die direkte Verbindung von
    einem konfigurierten Proxy kommt (``TRUSTED_PROXIES``, Standard:
    Loopback + Docker-Brueckennetze). Dann wird die Kette von rechts nach
    links gelesen und der erste nicht-vertrauenswuerdige Eintrag genommen:
    der rechte Eintrag stammt vom naechsten Proxy, gespoofte linke
    Eintraege werden ignoriert. Direkte Clients (z. B. LAN auf Port 8085)
    koennen die IP damit nicht faelschen.
    """
    peer = request.client.host if request.client else ""
    if not _is_trusted_proxy(peer):
        return peer

    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        candidates = [c.strip() for c in forwarded.split(",") if c.strip()]
        for candidate in reversed(candidates):
            try:
                ipaddress.ip_address(candidate)
            except ValueError:
                continue
            if not _is_trusted_proxy(candidate):
                return candidate
        if candidates:
            return candidates[0]

    real_ip = request.headers.get("x-real-ip", "").strip()
    if real_ip:
        try:
            ipaddress.ip_address(real_ip)
            return real_ip
        except ValueError:
            pass
    return peer


def _rate_limit_keys(username: str, request: Request) -> list[str]:
    keys = [f"user:{username.strip().lower()}"]
    ip = _client_ip(request)
    if ip:
        keys.append(f"ip:{ip}")
    return keys


def _prune_login_failures(now: float) -> None:
    """Abgelaufene Schluessel entfernen und die Groesse deckeln."""
    expired = [
        key
        for key, stamps in _login_failures.items()
        if not stamps or now - max(stamps) >= LOGIN_WINDOW_SECONDS
    ]
    for key in expired:
        _login_failures.pop(key, None)
    while len(_login_failures) > LOGIN_MAX_KEYS:
        # dict bewahrt Einfuegereihenfolge -> aeltesten Schluessel zuerst.
        _login_failures.pop(next(iter(_login_failures)))


def _retry_after_seconds(keys: list[str]) -> int | None:
    """Sekunden bis zur Freigabe, oder None wenn keine Sperre aktiv."""
    now = time.time()
    _prune_login_failures(now)
    for key in keys:
        attempts = [
            t for t in _login_failures.get(key, []) if now - t < LOGIN_WINDOW_SECONDS
        ]
        if attempts:
            _login_failures[key] = attempts
            if len(attempts) >= LOGIN_MAX_ATTEMPTS:
                return max(int(LOGIN_WINDOW_SECONDS - (now - min(attempts))), 1)
        else:
            _login_failures.pop(key, None)
    return None


def _record_login_failure(keys: list[str]) -> None:
    now = time.time()
    _prune_login_failures(now)
    for key in keys:
        attempts = [
            t for t in _login_failures.get(key, []) if now - t < LOGIN_WINDOW_SECONDS
        ]
        attempts.append(now)
        _login_failures[key] = attempts
    _prune_login_failures(now)


def _clear_login_failures(keys: list[str]) -> None:
    for key in keys:
        _login_failures.pop(key, None)


# ─── Dependencies ──────────────────────────────────────────────────────────


def get_current_user(
    rotary_session: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
) -> User:
    """Aktuellen User aus Session laden."""
    if not rotary_session:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Nicht angemeldet",
        )
    user_id = _verify_session_token(rotary_session, db)
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Ungültige Session",
        )
    user = db.query(User).filter(User.id == user_id, User.is_active.is_(True)).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Benutzer nicht gefunden oder deaktiviert",
        )
    return user


def session_ist_gueltig(request: Request, db: Session) -> bool:
    """Nur das Session-Cookie pruefen -- ohne Exception.

    ``get_current_user`` antwortet mit 401, das ist fuer einen
    StaticFiles-Mount (``/scans``) unbrauchbar: dort entscheidet die
    Route selbst, was sie zurueckgibt. Gleiche Pruefung wie oben
    (Cookie, Ablauf/Widerruf, aktiver User), nur als Rueckgabewert.
    """
    rotary_session = request.cookies.get("rotary_session")
    if not rotary_session:
        return False
    user_id = _verify_session_token(rotary_session, db)
    if not user_id:
        return False
    user = db.query(User).filter(User.id == user_id, User.is_active.is_(True)).first()
    return user is not None


def require_admin(user: User = Depends(get_current_user)) -> User:
    """Erfordert Admin-Rechte."""
    if user.role != UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin-Rechte erforderlich",
        )
    return user


def require_editor(user: User = Depends(get_current_user)) -> User:
    """Erfordert Editor- oder Admin-Rechte."""
    if user.role not in (UserRole.ADMIN, UserRole.EDITOR):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Editor-Rechte erforderlich",
        )
    return user


def require_permission(allowed_roles: list[str]):
    """
    Factory für rollenbasierte Berechtigung.
    usage: Depends(require_permission(Permissions.USER_LIST))
    """

    def _check(user: User = Depends(get_current_user)) -> User:
        if not has_permission(user.role.value, allowed_roles):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Keine Berechtigung",
            )
        return user

    return _check


# ─── Auth Endpoints ──────────────────────────────────────────────────────────


@router.post("/login", response_model=LoginResponse)
def login(
    login_data: LoginRequest,
    http_request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    """Benutzer anmelden.

    Geschaerft: keine Anmeldung ohne gueltigen Session-Schluessel
    (Produktivbetrieb), Rate-Limit pro Benutzer/Ip, Cookie mit
    ``secure`` sobald ``HTTPS_ONLY`` gesetzt ist.
    """
    if not _session_secret_usable():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Server nicht richtig konfiguriert: AUTH_SECRET_KEY fehlt "
                "oder ist noch der Standardwert. Einen starken Zufallswert "
                "(mind. 16 Zeichen, z. B. aus 'openssl rand -hex 32') in der "
                "Portainer-Umgebung bzw. .env.docker setzen und den Container "
                "neu starten."
            ),
        )

    keys = _rate_limit_keys(login_data.username, http_request)
    retry_after = _retry_after_seconds(keys)
    if retry_after is not None:
        minutes = max(retry_after // 60, 1)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Zu viele Anmeldeversuche. Bitte in etwa {minutes} Minuten "
                "erneut versuchen."
            ),
            headers={"Retry-After": str(retry_after)},
        )

    try:
        user = authenticate_user(db, login_data.username, login_data.password)
    except InvalidCredentialsError as err:
        _record_login_failure(keys)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Ungültige Anmeldedaten",
        ) from err
    except InactiveUserError as err:
        _record_login_failure(keys)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Benutzer deaktiviert",
        ) from err

    _clear_login_failures(keys)
    token = _create_session_token(user.id)
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        httponly=True,
        samesite="lax",
        secure=_secure_cookies(),
        max_age=SESSION_EXPIRE_HOURS * 3600,
    )

    return LoginResponse(
        access_token=token,
        user=UserResponse.model_validate(user),
    )


def _secure_cookies() -> bool:
    """True wenn das Session-Cookie nur noch ueber HTTPS laufen darf."""
    return settings.https_only


@router.post("/logout")
def logout(
    http_request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    """Benutzer abmelden.

    Das Cookie wird geloescht UND das Token serverseitig widerrufen --
    persistent in der DB, damit es auch einen Neustart ueberlebt.
    """
    _revoke_session_token(http_request.cookies.get(SESSION_COOKIE), db)
    response.delete_cookie(
        key=SESSION_COOKIE,
        httponly=True,
        samesite="lax",
        secure=_secure_cookies(),
    )
    return {"message": "Erfolgreich abgemeldet"}


@router.get("/me", response_model=UserResponse)
def get_me(user: User = Depends(get_current_user)):
    """Aktuellen Benutzer abrufen."""
    return UserResponse.model_validate(user)


@router.put("/me", response_model=UserResponse)
def update_me(
    request: ProfileUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Eigenes Profil aktualisieren (Display-Name und/oder Passwort)."""
    if request.display_name is not None:
        user.display_name = request.display_name

    if request.new_password is not None:
        if not request.current_password:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Aktuelles Passwort erforderlich",
            )
        if not verify_password(request.current_password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Aktuelles Passwort ist falsch",
            )
        user.password_hash = hash_password(request.new_password)

    db.commit()
    db.refresh(user)
    return UserResponse.model_validate(user)


# ─── User Management ──────────────────────────────────────────────────────


@router.get("/users", response_model=list[UserResponse])
def list_all_users(
    include_inactive: bool = False,
    db: Session = Depends(get_db),
    _user: User = Depends(require_permission(Permissions.USER_LIST)),
):
    """Alle Benutzer auflisten."""
    users = list_users(db, include_inactive=include_inactive)
    return [UserResponse.model_validate(u) for u in users]


@router.post("/users", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
def create_new_user(
    request: UserCreate,
    db: Session = Depends(get_db),
    _user: User = Depends(require_permission(Permissions.USER_CREATE)),
):
    """Neuen Benutzer erstellen."""
    try:
        role = UserRole(request.role)
        user = create_user(
            db,
            username=request.username,
            display_name=request.display_name,
            password=request.password,
            role=role,
        )
        return UserResponse.model_validate(user)
    except UserConflictError as err:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(err),
        ) from err


@router.get("/users/{user_id}", response_model=UserResponse)
def get_user_detail(
    user_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(require_permission(Permissions.USER_LIST)),
):
    """Benutzer-Details abrufen."""
    try:
        user = get_user(db, user_id)
        return UserResponse.model_validate(user)
    except UserNotFoundError as err:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(err),
        ) from err


@router.put("/users/{user_id}", response_model=UserResponse)
def update_user_detail(
    user_id: int,
    request: UserUpdate,
    db: Session = Depends(get_db),
    _user: User = Depends(require_permission(Permissions.USER_UPDATE)),
):
    """Benutzer aktualisieren."""
    try:
        role = UserRole(request.role) if request.role else None
        user = update_user(
            db,
            user_id,
            display_name=request.display_name,
            role=role,
            is_active=request.is_active,
            password=request.password,
        )
        return UserResponse.model_validate(user)
    except UserNotFoundError as err:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(err),
        ) from err


@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user_detail(
    user_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(require_permission(Permissions.USER_DELETE)),
):
    """Benutzer löschen."""
    try:
        delete_user(db, user_id)
    except UserNotFoundError as err:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(err),
        ) from err


@router.post("/users/{user_id}/reset-password")
def reset_password(
    user_id: int,
    data: PasswordReset,
    db: Session = Depends(get_db),
    _user: User = Depends(require_permission(Permissions.USER_RESET_PASSWORD)),
):
    """Passwort zurücksetzen."""
    try:
        update_user(db, user_id, password=data.password)
        return {"message": "Passwort erfolgreich zurückgesetzt"}
    except UserNotFoundError as err:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(err),
        ) from err
