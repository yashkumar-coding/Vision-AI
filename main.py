import asyncio
import logging
import mimetypes
import os
import re
import secrets
import tempfile
from collections import deque
from math import ceil
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, URLSafeTimedSerializer
from passlib.context import CryptContext
from passlib.exc import UnknownHashError
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

from database import ChatMessage, Conversation, User, get_db, init_db, utc_now
from services.gemini_service import (
    CONTEXT_MESSAGE_LIMIT,
    DEFAULT_MODEL,
    GeminiService,
    GeminiServiceError,
)
from services.image_validation import MAX_IMAGE_BYTES, ImageValidationError, read_valid_image
from services.markdown_renderer import render_markdown


GEMINI_API_KEY = os.getenv("VISION_API_KEY") or os.getenv("GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
SECRET_KEY = os.getenv("SECRET_KEY")
if not SECRET_KEY:
    SECRET_KEY = secrets.token_urlsafe(32)
    logging.warning("SECRET_KEY is unset; sessions will be invalidated when the app restarts.")
SESSION_COOKIE_SECURE_SETTING = os.getenv("SESSION_COOKIE_SECURE", "auto").strip().lower()
if SESSION_COOKIE_SECURE_SETTING not in {"auto", "true", "false"}:
    raise ValueError("SESSION_COOKIE_SECURE must be 'auto', 'true', or 'false'.")

if os.getenv("VERCEL") == "1":
    VERCEL_DATA_DIR = Path(tempfile.gettempdir()) / "vision-ai"
    PRIVATE_UPLOAD_DIR = VERCEL_DATA_DIR / "uploads"
    LEGACY_UPLOAD_DIR = VERCEL_DATA_DIR / "legacy-uploads"
else:
    PRIVATE_UPLOAD_DIR = BASE_DIR / "data" / "uploads"
    LEGACY_UPLOAD_DIR = BASE_DIR / "static" / "uploads"
PRIVATE_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
LEGACY_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

init_db()

gemini_service = GeminiService(GEMINI_API_KEY, GEMINI_MODEL)
app = FastAPI(title="VISION AI", description="See Beyond. Understand Everything.")
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
password_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
session_serializer = URLSafeTimedSerializer(SECRET_KEY, salt="vision-ai-auth-session")
IMAGE_REFERENCE_PATTERN = re.compile(r"^[0-9a-f]{32}\.(?:jpg|jpeg|png|webp|bmp)$")
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,49}$")
SESSION_MAX_AGE = 12 * 60 * 60
LOGIN_RATE_LIMIT = 5
LOGIN_RATE_WINDOW = 15 * 60
MAX_LOGIN_RATE_KEYS = 10_000
_login_failures: dict[str, deque[float]] = {}
_login_failures_lock = Lock()


class RenameConversationRequest(BaseModel):
    title: str = Field(min_length=1, max_length=120)


def hash_password(password: str) -> str:
    return password_context.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return password_context.verify(password, password_hash)


def registration_page_context(
    error: str | None = None,
    username: str = "",
) -> dict[str, str | None]:
    return {"error": error, "username": username}


def _prune_login_failures(client_ip: str, now: float) -> deque[float]:
    failures = _login_failures.setdefault(client_ip, deque())
    while failures and now - failures[0] >= LOGIN_RATE_WINDOW:
        failures.popleft()
    if not failures:
        _login_failures.pop(client_ip, None)
        failures = _login_failures.setdefault(client_ip, deque())
    return failures


def login_retry_after(client_ip: str) -> int:
    now = monotonic()
    with _login_failures_lock:
        failures = _login_failures.get(client_ip)
        if failures is None:
            return 0
        while failures and now - failures[0] >= LOGIN_RATE_WINDOW:
            failures.popleft()
        if not failures:
            _login_failures.pop(client_ip, None)
            return 0
        if len(failures) < LOGIN_RATE_LIMIT:
            return 0
        return max(1, ceil(LOGIN_RATE_WINDOW - (now - failures[0])))


def record_login_failure(client_ip: str) -> None:
    now = monotonic()
    with _login_failures_lock:
        failures = _prune_login_failures(client_ip, now)
        failures.append(now)
        if len(_login_failures) > MAX_LOGIN_RATE_KEYS:
            oldest_key = min(
                _login_failures,
                key=lambda key: _login_failures[key][0] if _login_failures[key] else now,
            )
            _login_failures.pop(oldest_key, None)


def clear_login_failures(client_ip: str) -> None:
    with _login_failures_lock:
        _login_failures.pop(client_ip, None)


def request_client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def get_current_user(request: Request, db: Session = Depends(get_db)) -> Optional[User]:
    token = request.cookies.get("session")
    if not token:
        return None
    try:
        session_data = session_serializer.loads(token, max_age=SESSION_MAX_AGE)
    except BadSignature:
        return None
    if not isinstance(session_data, dict) or type(session_data.get("user_id")) is not int:
        return None
    user_id = session_data["user_id"]
    if user_id < 1:
        return None
    return db.query(User).filter(User.id == user_id).first()


def render_template(
    request: Request,
    name: str,
    context: dict,
    response_status: int = status.HTTP_200_OK,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name=name,
        context={"request": request, **context},
        status_code=response_status,
    )


def session_cookie_is_secure(request: Request) -> bool:
    if SESSION_COOKIE_SECURE_SETTING == "auto":
        return request.url.scheme == "https"
    return SESSION_COOKIE_SECURE_SETTING == "true"


def set_session_cookie(
    response: RedirectResponse,
    request: Request,
    user_id: int,
) -> None:
    response.set_cookie(
        key="session",
        value=session_serializer.dumps({"user_id": user_id}),
        httponly=True,
        samesite="lax",
        secure=session_cookie_is_secure(request),
        max_age=SESSION_MAX_AGE,
        path="/",
    )


def require_user(request: Request, db: Session) -> User:
    user = get_current_user(request, db)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Please sign in again.")
    return user


def get_user_conversation(db: Session, user_id: int, conversation_id: int) -> Conversation:
    conversation = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.user_id == user_id)
        .first()
    )
    if conversation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
    return conversation


def serialize_message(message: ChatMessage) -> dict:
    return {
        "id": message.id,
        "role": message.role,
        "text": message.message or "",
        "image_url": f"/api/media/{message.image}" if message.image else None,
        "created_at": message.timestamp.isoformat() if message.timestamp else None,
        "html": render_markdown(message.message or "") if message.role in {"model", "assistant"} else None,
    }


def serialize_conversation(conversation: Conversation, include_messages: bool = False) -> dict:
    data = {
        "id": conversation.id,
        "title": conversation.title,
        "created_at": conversation.created_at.isoformat() if conversation.created_at else None,
        "updated_at": conversation.updated_at.isoformat() if conversation.updated_at else None,
    }
    if include_messages:
        data["messages"] = [serialize_message(message) for message in conversation.messages]
    return data


def make_title(text: str) -> str:
    title = " ".join(text.split()).strip()
    if not title:
        return "Image conversation"
    if len(title) > 56:
        return title[:53].rstrip() + "..."
    return title


def resolve_media_path(image_ref: str) -> Path | None:
    if IMAGE_REFERENCE_PATTERN.fullmatch(image_ref):
        base = PRIVATE_UPLOAD_DIR.resolve()
        candidate = (base / image_ref).resolve()
    elif image_ref.startswith("uploads/") and Path(image_ref).name:
        base = LEGACY_UPLOAD_DIR.resolve()
        candidate = (base / Path(image_ref).name).resolve()
    else:
        return None
    return candidate if candidate.parent == base and candidate.is_file() else None


def remove_unreferenced_images(db: Session, image_refs: set[str]) -> None:
    for image_ref in image_refs:
        if db.query(ChatMessage.id).filter(ChatMessage.image == image_ref).first():
            continue
        image_path = resolve_media_path(image_ref)
        if image_path is not None and image_path.parent == PRIVATE_UPLOAD_DIR.resolve():
            image_path.unlink(missing_ok=True)


def load_context(db: Session, conversation_id: int, latest_message_id: int | None = None) -> list[ChatMessage]:
    query = db.query(ChatMessage).filter(ChatMessage.conversation_id == conversation_id)
    if latest_message_id is not None:
        query = query.filter(ChatMessage.id <= latest_message_id)
    messages = query.order_by(ChatMessage.id.desc()).limit(CONTEXT_MESSAGE_LIMIT).all()
    messages.reverse()
    while messages and messages[0].role in {"model", "assistant"}:
        messages.pop(0)
    return messages


async def generate_for_conversation(
    db: Session,
    conversation: Conversation,
    latest_message_id: int | None = None,
) -> ChatMessage:
    if not gemini_service.configured:
        raise GeminiServiceError(
            "AI is not configured. Add VISION_API_KEY to the server's .env file.",
            status_code=503,
        )
    context = load_context(db, conversation.id, latest_message_id)
    answer = await asyncio.to_thread(
        gemini_service.generate,
        context,
        PRIVATE_UPLOAD_DIR,
        LEGACY_UPLOAD_DIR,
    )

    answer_message = ChatMessage(
        user_id=conversation.user_id,
        conversation_id=conversation.id,
        role="model",
        message=answer,
    )
    db.add(answer_message)
    conversation.updated_at = utc_now()
    db.commit()
    db.refresh(answer_message)
    return answer_message


@app.get("/health")
def health_check() -> dict[str, str | bool]:
    return {
        "status": "online",
        "project": "VISION AI",
        "ai_configured": gemini_service.configured,
    }


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if user is None:
        destination = "/register" if not db.query(User.id).first() else "/login"
        return RedirectResponse(destination, status_code=status.HTTP_303_SEE_OTHER)
    return render_template(
        request,
        "index.html",
        {"user": user, "model": GEMINI_MODEL},
    )


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, db: Session = Depends(get_db)):
    if get_current_user(request, db):
        return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    return render_template(request, "login.html", {"error": None})


@app.post("/login", response_class=HTMLResponse)
def login(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    client_ip = request_client_ip(request)
    retry_after = login_retry_after(client_ip)
    if retry_after:
        response = render_template(
            request,
            "login.html",
            {"error": "Too many unsuccessful attempts. Try again later."},
            status.HTTP_429_TOO_MANY_REQUESTS,
        )
        response.headers["Retry-After"] = str(retry_after)
        return response

    identifier = username.strip().lower()
    user = (
        db.query(User)
        .filter(func.lower(User.username) == identifier)
        .first()
    )
    if not user:
        record_login_failure(client_ip)
        return render_template(
            request, "login.html", {"error": "Invalid username or password."}, status.HTTP_400_BAD_REQUEST
        )
    try:
        valid_password = verify_password(password, user.password_hash)
    except (ValueError, TypeError, UnknownHashError):
        valid_password = False
    if not valid_password:
        record_login_failure(client_ip)
        return render_template(
            request, "login.html", {"error": "Invalid username or password."}, status.HTTP_400_BAD_REQUEST
        )

    clear_login_failures(client_ip)
    response = RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    set_session_cookie(response, request, user.id)
    return response


@app.get("/register", response_class=HTMLResponse)
def register_page(request: Request, db: Session = Depends(get_db)):
    if get_current_user(request, db):
        return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    return render_template(request, "register.html", registration_page_context())


@app.post("/register", response_class=HTMLResponse)
def register(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    confirm_password: str = Form(...),
    db: Session = Depends(get_db),
):
    username = username.strip()
    if not username or not password or not confirm_password:
        return render_template(
            request,
            "register.html",
            registration_page_context("Complete every field.", username),
            status.HTTP_400_BAD_REQUEST,
        )
    if not USERNAME_PATTERN.fullmatch(username):
        return render_template(
            request,
            "register.html",
            registration_page_context(
                "Use 3–50 characters: letters, numbers, dots, underscores, or hyphens.",
                username,
            ),
            status.HTTP_400_BAD_REQUEST,
        )
    if password != confirm_password:
        return render_template(
            request,
            "register.html",
            registration_page_context("Passwords do not match.", username),
            status.HTTP_400_BAD_REQUEST,
        )
    if len(password) < 8:
        return render_template(
            request,
            "register.html",
            registration_page_context("Password must be at least 8 characters.", username),
            status.HTTP_400_BAD_REQUEST,
        )
    if len(password.encode("utf-8")) > 72:
        return render_template(
            request,
            "register.html",
            registration_page_context("Password must be 72 bytes or fewer.", username),
            status.HTTP_400_BAD_REQUEST,
        )
    if db.query(User.id).filter(func.lower(User.username) == username.lower()).first():
        return render_template(
            request,
            "register.html",
            registration_page_context("That username is already taken.", username),
            status.HTTP_400_BAD_REQUEST,
        )

    hashed_password = hash_password(password)
    user = User(
        username=username,
        password_hash=hashed_password,
    )
    db.add(user)
    try:
        db.commit()
        db.refresh(user)
    except IntegrityError:
        db.rollback()
        return render_template(
            request,
            "register.html",
            registration_page_context("That username is already taken.", username),
            status.HTTP_400_BAD_REQUEST,
        )

    response = RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    set_session_cookie(response, request, user.id)
    return response


@app.post("/logout")
def logout(request: Request):
    response = RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(
        key="session",
        path="/",
        secure=session_cookie_is_secure(request),
        httponly=True,
        samesite="lax",
    )
    return response


@app.get("/api/settings")
def get_settings(request: Request, db: Session = Depends(get_db)) -> dict:
    require_user(request, db)
    return {
        "model": GEMINI_MODEL,
        "ai_configured": gemini_service.configured,
        "max_image_bytes": MAX_IMAGE_BYTES,
        "context_messages": CONTEXT_MESSAGE_LIMIT,
    }


@app.get("/api/conversations")
def list_conversations(request: Request, db: Session = Depends(get_db)) -> list[dict]:
    user = require_user(request, db)
    conversations = (
        db.query(Conversation)
        .filter(Conversation.user_id == user.id)
        .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
        .all()
    )
    return [serialize_conversation(conversation) for conversation in conversations]


@app.post("/api/conversations", status_code=status.HTTP_201_CREATED)
def create_conversation(request: Request, db: Session = Depends(get_db)) -> dict:
    user = require_user(request, db)
    conversation = Conversation(user_id=user.id, title="New chat")
    db.add(conversation)
    db.commit()
    db.refresh(conversation)
    return serialize_conversation(conversation, include_messages=True)


@app.get("/api/conversations/{conversation_id}")
def get_conversation(conversation_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    user = require_user(request, db)
    conversation = get_user_conversation(db, user.id, conversation_id)
    return serialize_conversation(conversation, include_messages=True)


@app.patch("/api/conversations/{conversation_id}")
def rename_conversation(
    conversation_id: int,
    payload: RenameConversationRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    user = require_user(request, db)
    conversation = get_user_conversation(db, user.id, conversation_id)
    title = " ".join(payload.title.split()).strip()
    if not title:
        raise HTTPException(status_code=400, detail="Enter a conversation title.")
    conversation.title = title[:120]
    conversation.updated_at = utc_now()
    db.commit()
    db.refresh(conversation)
    return serialize_conversation(conversation)


@app.delete("/api/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_conversation(conversation_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    conversation = get_user_conversation(db, user.id, conversation_id)
    image_refs = {
        image_ref
        for (image_ref,) in db.query(ChatMessage.image)
        .filter(ChatMessage.conversation_id == conversation.id, ChatMessage.image.isnot(None))
        .all()
    }
    db.query(ChatMessage).filter(ChatMessage.conversation_id == conversation.id).delete(
        synchronize_session=False
    )
    db.delete(conversation)
    db.commit()
    remove_unreferenced_images(db, image_refs)


@app.delete("/api/conversations", status_code=status.HTTP_204_NO_CONTENT)
def delete_all_conversations(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    image_refs = {
        image_ref
        for (image_ref,) in db.query(ChatMessage.image)
        .filter(ChatMessage.user_id == user.id, ChatMessage.image.isnot(None))
        .all()
    }
    db.query(ChatMessage).filter(ChatMessage.user_id == user.id).delete(synchronize_session=False)
    db.query(Conversation).filter(Conversation.user_id == user.id).delete(synchronize_session=False)
    db.commit()
    remove_unreferenced_images(db, image_refs)


@app.post("/api/conversations/{conversation_id}/messages")
async def send_message(
    conversation_id: int,
    request: Request,
    message: Optional[str] = Form(None),
    image: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
) -> dict:
    user = require_user(request, db)
    conversation = get_user_conversation(db, user.id, conversation_id)
    text = (message or "").strip()
    if len(text) > 20_000:
        raise HTTPException(status_code=413, detail="Messages must be 20,000 characters or fewer.")

    image_ref = None
    if image and image.filename:
        try:
            content, extension, _ = await read_valid_image(image)
        except ImageValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        image_ref = f"{secrets.token_hex(16)}{extension}"
        (PRIVATE_UPLOAD_DIR / image_ref).write_bytes(content)

    if not text and image_ref is None:
        raise HTTPException(status_code=400, detail="Enter a message or attach an image.")

    user_message = ChatMessage(
        user_id=user.id,
        conversation_id=conversation.id,
        role="user",
        message=text,
        image=image_ref,
    )
    db.add(user_message)
    if conversation.title == "New chat":
        conversation.title = make_title(text)
    conversation.updated_at = utc_now()
    db.commit()
    db.refresh(user_message)

    try:
        assistant_message = await generate_for_conversation(db, conversation)
    except GeminiServiceError as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message, "message_saved": True},
        )
    except Exception as exc:
        logging.exception("Could not save the assistant response")
        return JSONResponse(
            status_code=500,
            content={
                "detail": "Your message was saved, but Vision AI couldn't save its response.",
                "message_saved": True,
            },
        )

    db.refresh(conversation)
    return {
        "conversation": serialize_conversation(conversation),
        "user_message": serialize_message(user_message),
        "assistant_message": serialize_message(assistant_message),
    }


@app.post("/api/conversations/{conversation_id}/regenerate")
async def regenerate_response(
    conversation_id: int,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    user = require_user(request, db)
    conversation = get_user_conversation(db, user.id, conversation_id)
    latest_user_message = (
        db.query(ChatMessage)
        .filter(
            ChatMessage.conversation_id == conversation.id,
            ChatMessage.role == "user",
        )
        .order_by(ChatMessage.id.desc())
        .first()
    )
    if latest_user_message is None:
        raise HTTPException(status_code=400, detail="There is no user message to regenerate.")

    db.query(ChatMessage).filter(
        ChatMessage.conversation_id == conversation.id,
        ChatMessage.id > latest_user_message.id,
        ChatMessage.role.in_(("model", "assistant")),
    ).delete(synchronize_session=False)
    db.commit()
    try:
        assistant_message = await generate_for_conversation(
            db,
            conversation,
            latest_message_id=latest_user_message.id,
        )
    except GeminiServiceError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})
    return {
        "conversation": serialize_conversation(conversation),
        "assistant_message": serialize_message(assistant_message),
    }


@app.get("/api/media/{image_ref:path}")
def get_private_image(image_ref: str, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    owns_image = (
        db.query(ChatMessage.id)
        .filter(ChatMessage.user_id == user.id, ChatMessage.image == image_ref)
        .first()
    )
    if owns_image is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found.")
    image_path = resolve_media_path(image_ref)
    if image_path is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found.")
    return FileResponse(
        image_path,
        media_type=mimetypes.guess_type(image_path.name)[0] or "application/octet-stream",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api/"):
        detail = exc.detail if isinstance(exc.detail, str) else "The request could not be completed."
        return JSONResponse(status_code=exc.status_code, content={"detail": detail}, headers=exc.headers)
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail}, headers=exc.headers)
