# app/web/routes/api.py
"""
Vanta API Routes
Handles API endpoints for tasks and analysis results
"""
from flask import Blueprint, jsonify, request, current_app, send_file, g, abort
from pathlib import Path
from datetime import datetime, timezone
import base64
import hashlib
import hmac
import json
import threading
import re
import os
import time
import logging

from app.core.analyzer import SocialMediaAnalyzer
from ..models import db, Task, TaskStatus, Team, TeamMember, TeamInvitation, TeamTask
from ..models.user import User, UserSettings
from ..auth import (auth_session, authenticate_user, create_access_token,
                    create_user, get_or_create_settings, load_user_context,
                    user_to_dict, verify_password, hash_password,
                    AuthenticationError, throttle, client_key)

logger = logging.getLogger("api")

# Initialize analyzer
analyzer = SocialMediaAnalyzer()

api_bp = Blueprint("api", __name__)

# ---------------------------------------------------------------------------
# Authentication + per-user scoping
# ---------------------------------------------------------------------------
# Every /api route requires a Bearer JWT except /health, its self-test probe
# (which carries its own token) and /auth/*.
# g.current_user is set by the guard; handlers scope all queries to
# g.current_user.id so one user can never see another's analyses.

_PUBLIC_ENDPOINTS = {
    "api.health_check", "api.monitoring_self_test", "api.auth_register",
    "api.auth_login", "api.auth_forgot_password", "api.auth_reset_password",
    # Server-to-server only: the Upstash-Signature header is its credential.
    "api.verification_job",
}


@api_bp.before_request
def _require_auth():
    if request.method == "OPTIONS":
        return None
    if request.endpoint in _PUBLIC_ENDPOINTS:
        return None
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return jsonify({"error": "Authentication required (Bearer token)"}), 401
    session = auth_session()
    try:
        from ..auth import get_current_user
        g.current_user = get_current_user(header[len("Bearer "):].strip(), session)
    except AuthenticationError as e:
        return jsonify({"error": str(e)}), 401
    finally:
        session.close()
    # Install the user's BYOK keys + preferences so every client used by
    # this (synchronous) request resolves them first. Background threads
    # and Celery set their own context from the task's user_id.
    from app.utils.config import set_user_context
    g._ctx_token = set_user_context(load_user_context(g.current_user.id))
    return None


@api_bp.teardown_request
def _reset_user_context(exc=None):
    """Reset the per-user execution context after each request."""
    token = g.pop("_ctx_token", None)
    if token is not None:
        from app.utils.config import reset_user_context
        reset_user_context(token)


def _uid():
    """Authenticated user's id for query scoping."""
    return g.current_user.id


def _own_task(task_id):
    """Fetch a task the current user may read (404 otherwise, so task
    existence doesn't leak across users). A task is readable by its owner,
    or by any member of a team it was shared with (enterprise)."""
    task = Task.query.get(task_id)
    if task is None:
        return None
    if task.user_id == _uid():
        return task
    from ..models import TeamMember, TeamTask
    shared = (TeamTask.query.join(TeamMember, TeamMember.team_id == TeamTask.team_id)
              .filter(TeamTask.task_id == task_id, TeamMember.user_id == _uid()).first())
    return task if shared else None


def _own_task_owner(task_id):
    """Owner-only fetch for mutating actions (retry/cancel/delete/share-source)."""
    task = Task.query.get(task_id)
    if task is None or task.user_id != _uid():
        return None
    return task


_RETENTION_LAST_RUN = [0.0]


def _recover_and_retain():
    """Mark interrupted runs failed, then purge retention once a day.

    Runs on task reads and at analysis start. The purge is throttled in
    process to one run per 24 hours, so the free deployment (which has no
    Celery beat) still enforces its retention windows when traffic flows.
    Celery's daily purge remains the path when a worker is deployed.
    """
    try:
        from app.web.models.dossier import recover_stale_tasks
        recover_stale_tasks(db.session)
    except Exception:
        db.session.rollback()
        logger.warning("Stale-task recovery failed", exc_info=True)
    now = time.time()
    if now - _RETENTION_LAST_RUN[0] < 24 * 3600:
        return
    _RETENTION_LAST_RUN[0] = now
    try:
        from app.utils.config import retention_days
        from app.web.models.dossier import purge_expired_results, purge_expired_cache
        windows = retention_days()
        purge_expired_results(
            db.session,
            raw_days=windows["raw_content_days"],
            quote_days=windows["quote_receipt_days"],
        )
        purge_expired_cache(db.session)
        logger.info(f"Retention purge done: {windows}")
    except Exception:
        db.session.rollback()
        logger.warning("Retention purge failed", exc_info=True)


class _TaskCancelled(Exception):
    """Raised by the progress writer when the user cancelled this run."""


def _safe_task_error(exc):
    """User-facing run failure text. Known-safe messages pass; the rest stays generic.

    Provider exceptions embed raw response bodies, so the client never sees
    str(exc) verbatim. The full exception still lands in the server log.
    """
    from app.core.analyzer import CollectionEmptyError
    from app.core.scrape_client import RateLimitError, ScrapeCreatorsError

    if isinstance(exc, CollectionEmptyError):
        return str(exc)[:300]
    if isinstance(exc, RateLimitError):
        return "Data provider rate limit. Try again shortly."
    if isinstance(exc, ScrapeCreatorsError):
        text = str(exc)
        if text.startswith("CREDITS_EXHAUSTED"):
            return "Data provider credits exhausted. Top up the provider and retry."
        if "Profile not found" in text:
            return "Profile not found on this platform."
        if "Invalid API key" in text or "API key not configured" in text:
            return "Data provider is not configured correctly. Check server logs."
    return "Analysis failed. Check server logs for details."


def _task_was_cancelled(task_id):
    """True when the row was cancelled (or interrupted) under a live worker."""
    row_status = Task.query.with_entities(Task.status, Task.error).filter_by(id=task_id).first()
    if row_status is None:
        return True
    status, error = row_status
    return status != TaskStatus.PROCESSING


def _own_post(post_id):
    """Fetch a verification post only if it belongs to the current user."""
    from app.web.models.verification import SocialMediaPost
    post = db.session.query(SocialMediaPost).filter_by(id=post_id).first()
    if post is None or post.user_id != _uid():
        return None
    return post


@api_bp.route("/auth/register", methods=["POST"])
def auth_register():
    retry_after = throttle(f"register:{client_key()}", 5, 3600)
    if retry_after:
        return (jsonify({"error": "Too many sign-up attempts. Try again later."}),
                429, {"Retry-After": str(retry_after)})
    data = request.get_json() or {}
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return jsonify({"error": "Valid email is required"}), 400
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters"}), 400
    session = auth_session()
    try:
        user = create_user(
            email=email, password=password,
            username=str(data.get("username") or "").strip() or None,
            first_name=str(data.get("first_name") or "").strip() or None,
            last_name=str(data.get("last_name") or "").strip() or None,
            db=session,
        )
        token = create_access_token({"sub": user.id}, user=user)
        return jsonify({"user": user_to_dict(user), "token": token}), 201
    except AuthenticationError as e:
        return jsonify({"error": str(e)}), 409
    finally:
        session.close()


@api_bp.route("/auth/login", methods=["POST"])
def auth_login():
    # Brute-force guard. A wrong password and a wrong address get the same
    # generic 401 above; this only caps how many guesses one caller can make.
    retry_after = throttle(f"login:{client_key()}", 10, 300)
    if retry_after:
        return (jsonify({"error": "Too many sign-in attempts. Try again shortly."}),
                429, {"Retry-After": str(retry_after)})
    data = request.get_json() or {}
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    session = auth_session()
    try:
        user = authenticate_user(email, password, session)
        if user is None:
            # Generic message: don't reveal whether email or password was wrong
            return jsonify({"error": "Invalid email or password"}), 401
        token = create_access_token({"sub": user.id}, user=user)
        return jsonify({"user": user_to_dict(user), "token": token}), 200
    finally:
        session.close()


@api_bp.route("/auth/forgot-password", methods=["POST"])
def auth_forgot_password():
    """Email a one-time reset link.

    The response is identical whether or not the address has an account, so this
    endpoint cannot be used to enumerate users. When no email provider is
    configured the API says so (503) instead of reporting a send that never
    happened.
    """
    from ..auth import (EmailNotConfigured, EmailDeliveryError, issue_reset_token,
                        recent_reset_requests, revoke_reset_token,
                        send_password_reset_email)

    data = request.get_json() or {}
    email = str(data.get("email", "")).strip().lower()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return jsonify({"error": "Valid email is required"}), 400

    generic = {"message": "If that address has an account, a reset link has been sent."}
    # Per-caller cap, answered exactly like a real request: neither the status
    # nor the body may hint that this address does or does not exist.
    if throttle(f"forgot:{client_key()}", 10, 900):
        return jsonify(generic), 202
    session = auth_session()
    try:
        user = session.query(User).filter(User.email == email).first()
        if user is None or not user.is_active:
            return jsonify(generic), 202
        if recent_reset_requests(session, user.id) >= 3:
            # Silent no-op: rate limiting must not reveal that the account exists.
            logger.info(f"Reset request throttled for user {user.id}")
            return jsonify(generic), 202

        raw = issue_reset_token(session, user)
        base = (os.getenv("FRONTEND_URL") or request.host_url).rstrip("/")
        reset_url = f"{base}/reset-password?token={raw}"
        try:
            send_password_reset_email(email, reset_url)
        except EmailNotConfigured as e:
            # Nothing was sent, so the token must not survive and must not
            # consume this caller's hourly allowance.
            revoke_reset_token(session, raw)
            return jsonify({"error": str(e)}), 503
        except EmailDeliveryError as e:
            revoke_reset_token(session, raw)
            logger.error(f"Reset email failed for user {user.id}: {e}")
            return jsonify({"error": "The email provider rejected the message. Try again later."}), 502
        logger.info(f"Password reset link issued for user {user.id}")
        return jsonify(generic), 202
    finally:
        session.close()


@api_bp.route("/auth/reset-password", methods=["POST"])
def auth_reset_password():
    """Redeem a one-time token and set a new password."""
    from ..auth import consume_reset_token

    data = request.get_json() or {}
    token = str(data.get("token", "")).strip()
    new = str(data.get("new_password", ""))
    if len(new) < 8:
        return jsonify({"error": "New password must be at least 8 characters"}), 400

    session = auth_session()
    try:
        user = consume_reset_token(session, token)
        if user is None:
            return jsonify({"error": "This reset link is invalid, expired, or already used"}), 400
        user.hashed_password = hash_password(new)
        session.commit()
        return jsonify({"message": "Password updated. You can sign in now."}), 200
    finally:
        session.close()


@api_bp.route("/auth/me", methods=["GET"])
def auth_me():
    return jsonify({"user": user_to_dict(g.current_user)})


@api_bp.route("/auth/change-password", methods=["POST"])
def auth_change_password():
    data = request.get_json() or {}
    current = str(data.get("current_password") or "")
    new = str(data.get("new_password") or "")
    if len(new) < 8:
        return jsonify({"error": "New password must be at least 8 characters"}), 400
    session = auth_session()
    try:
        user = session.query(User).filter_by(id=g.current_user.id).first()
        if user is None or not verify_password(current, user.hashed_password):
            return jsonify({"error": "Current password is incorrect"}), 401
        user.hashed_password = hash_password(new)
        session.commit()
        return jsonify({"message": "Password updated"}), 200
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Settings + BYOK (bring your own key)
# ---------------------------------------------------------------------------
# Keys are stored Fernet-encrypted and are NEVER returned in plaintext:
# responses only report per-provider status (configured / source / hint).

# Canonical OpenRouter model catalog (label -> full id). Preferred-model
# validation checks against these ids plus the server-configured model.
def _model_options():
    from app.core.openrouter_client import OpenRouterClient
    catalog = [{"label": k, "id": v} for k, v in OpenRouterClient(None).models.items()]
    from app.utils.config import DEFAULT_OPENROUTER_MODEL
    ids = {m["id"] for m in catalog}
    env_model = os.getenv("OPENROUTER_MODEL")
    extra = {DEFAULT_OPENROUTER_MODEL} | ({env_model} if env_model else set())
    for mid in sorted(extra - ids):
        catalog.append({"label": mid, "id": mid})
    return catalog


def _byok_status(user_keys: dict) -> dict:
    from app.utils.config import BYOK_PROVIDERS, mask_key
    out = {}
    for provider, meta in BYOK_PROVIDERS.items():
        env_var = meta["env_var"]
        key = user_keys.get(env_var)
        out[provider] = {
            "label": meta["label"],
            "configured": bool(key),
            # source is informational only; resolution order is user -> env
            "source": "user" if key else ("server" if os.getenv(env_var) else "none"),
            "hint": mask_key(key),
        }
    return out


def _settings_payload(user, settings, user_keys: dict):
    return {
        "profile": {
            "email": user.email,
            "username": user.username,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "role": user.role.value if hasattr(user.role, "value") else str(user.role),
            "created_at": user.created_at.isoformat() if user.created_at else None,
        },
        "preferences": {
            "default_mode": settings.default_mode or "deep",
            "preferred_model": settings.preferred_model,
        },
        "available_models": _model_options(),
        "byok": _byok_status(user_keys),
    }


def _settings_row():
    session = auth_session()
    try:
        row = session.query(UserSettings).filter_by(user_id=g.current_user.id).first()
        if row is None:
            row = UserSettings(user_id=g.current_user.id, default_mode="deep")
            session.add(row)
            session.commit()
        # Snapshot plain values while the session is open
        return {
            "default_mode": row.default_mode or "deep",
            "preferred_model": row.preferred_model,
            "byok_keys_enc": row.byok_keys_enc,
        }
    finally:
        session.close()


@api_bp.route("/settings", methods=["GET"])
def get_settings():
    from app.utils.config import decrypt_api_keys
    row = _settings_row()
    user_keys = decrypt_api_keys(row["byok_keys_enc"])
    fake_settings = type("S", (), row)()
    return jsonify(_settings_payload(g.current_user, fake_settings, user_keys))


@api_bp.route("/settings", methods=["PUT"])
def update_settings():
    data = request.get_json() or {}
    from app.utils.config import BYOK_PROVIDERS, encrypt_api_keys, decrypt_api_keys

    session = auth_session()
    try:
        user = session.query(User).filter_by(id=g.current_user.id).first()
        settings = session.query(UserSettings).filter_by(user_id=g.current_user.id).first()
        if settings is None:
            settings = UserSettings(user_id=g.current_user.id, default_mode="deep")
            session.add(settings)

        # --- profile fields (setattr: dict writes bypass SQLAlchemy
        # change-tracking and would silently not persist) ---
        for field in ("first_name", "last_name"):
            if field in data:
                setattr(user, field, str(data[field] or "").strip()[:100] or None)
        if "username" in data:
            username = str(data["username"] or "").strip()
            if username:
                taken = session.query(User).filter(
                    User.username == username, User.id != user.id
                ).first()
                if taken:
                    return jsonify({"error": "Username already taken"}), 409
                user.username = username
            else:
                user.username = None

        # --- preferences ---
        if "default_mode" in data:
            mode = str(data["default_mode"] or "").strip().lower()
            if mode not in ("quick", "deep"):
                return jsonify({"error": "default_mode must be 'quick' or 'deep'"}), 400
            settings.default_mode = mode
        if "preferred_model" in data:
            model = data["preferred_model"]
            if model is None or (isinstance(model, str) and not model.strip()):
                settings.preferred_model = None
            else:
                allowed = {m["id"] for m in _model_options()}
                if not isinstance(model, str) or model not in allowed:
                    return jsonify({"error": "Unknown preferred_model"}), 400
                settings.preferred_model = model

        # --- BYOK keys: {provider: key} sets, {provider: ""} (or null) removes ---
        if "byok" in data:
            byok = data.get("byok") or {}
            unknown = set(byok.keys()) - set(BYOK_PROVIDERS.keys())
            if unknown:
                return jsonify({"error": f"Unknown BYOK providers: {', '.join(sorted(unknown))}"}), 400
            user_keys = decrypt_api_keys(settings.byok_keys_enc)
            for provider, key in byok.items():
                env_var = BYOK_PROVIDERS[provider]["env_var"]
                if key is None or str(key).strip() == "":
                    user_keys.pop(env_var, None)
                else:
                    user_keys[env_var] = str(key).strip()
            settings.byok_keys_enc = encrypt_api_keys(user_keys) if user_keys else None

        session.commit()
        snapshot = {
            "default_mode": settings.default_mode or "deep",
            "preferred_model": settings.preferred_model,
            "byok_keys_enc": settings.byok_keys_enc,
        }
        user_snapshot = (user.email, user.username, user.first_name, user.last_name,
                         user.role, user.created_at)
        user_keys = decrypt_api_keys(snapshot["byok_keys_enc"])
        fake_user = type("U", (), {
            "email": user_snapshot[0], "username": user_snapshot[1],
            "first_name": user_snapshot[2], "last_name": user_snapshot[3],
            "role": user_snapshot[4], "created_at": user_snapshot[5],
        })()
    finally:
        session.close()
    fake_settings = type("S", (), snapshot)()
    return jsonify(_settings_payload(fake_user, fake_settings, user_keys))


def _task_progress(task_id: int):
    """Persist real stage progress for a run that takes minutes.

    The status endpoint is polled, so progress has to survive in the task row.
    The percentage only moves when the analyzer reports a completed step; a
    stalled run holds its number instead of creeping forward. A failed write is
    logging noise, never a reason to abandon an analysis already paid for.
    """
    state = {"percent": 10, "message": "", "last": 0.0, "beat": 0.0}

    def report(message, percent=None):
        # A cancel lands in the row while this worker runs. Stop at the next
        # stage instead of spending more credits, and say so by raising.
        if _task_was_cancelled(task_id):
            raise _TaskCancelled()
        text = str(message)[:250]
        target = state["percent"]
        if percent is not None:
            target = max(target, min(97, int(percent)))
        if target == state["percent"] and text == state["message"]:
            return
        now = time.time()
        # A new step is worth a write; a reworded message alone is throttled.
        if target == state["percent"] and now - state["last"] < 3.0:
            # Same stage can run long and silent. Refresh the heartbeat at
            # most once a minute so the stale sweep can tell a slow run from
            # a dead one.
            if now - state["beat"] >= 60:
                state["beat"] = now
                try:
                    Task.query.filter_by(id=task_id).update(
                        {"updated_at": datetime.utcnow()}, synchronize_session=False
                    )
                    db.session.commit()
                except Exception:
                    db.session.rollback()
            return
        state.update(percent=target, message=text, last=now)
        try:
            Task.query.filter_by(id=task_id).update(
                {"progress": target, "message": text,
                 "updated_at": datetime.utcnow()}, synchronize_session=False
            )
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            logger.warning(f"Could not persist progress for task {task_id}: {exc}")

    return report


def run_analysis(task_id: int, platform: str, profile_id: str, app=None, mode: str = "deep"):
    """Run analysis in background thread
    
    Args:
        task_id: ID of the task to process
        platform: Social media platform
        profile_id: Profile identifier
        app: Flask app instance (required for thread context)
    """
    if app is None:
        app = current_app._get_current_object()
    
    with app.app_context():
        # Force new database connection for this thread
        # SQLAlchemy connections are not thread-safe
        db.session.remove()  # Remove any existing session
        
        task = Task.query.get(task_id)
        if not task:
            logger.error(f"Task {task_id} not found")
            return

        # Install the owning user's BYOK keys + preferences for this run.
        # The task row carries the owner, so this works for the threaded
        # executor and for celery workers (separate process).
        from app.utils.config import set_user_context, reset_user_context
        _ctx_token = set_user_context(load_user_context(task.user_id))

        try:
            # Update task status
            task.status = TaskStatus.PROCESSING
            task.started_at = datetime.utcnow()
            task.progress = 10
            task.message = "Processing"
            db.session.commit()

            if _task_was_cancelled(task_id):
                raise _TaskCancelled()
            # Run the actual analysis, publishing each completed stage
            result = analyzer.analyze_profile(
                platform, profile_id, mode=mode, progress=_task_progress(task_id)
            )
            if _task_was_cancelled(task_id):
                raise _TaskCancelled()

            # Canonical: persist in DB; file is best-effort fallback for debugging.
            # Committed immediately: the snapshot step below rolls back on
            # failure, and an uncommitted result used to die with that rollback
            # (a completed task with no result and no error).
            try:
                task.result_data = json.loads(json.dumps(result, default=str))
                task.has_result = True
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                logger.error(f"Failed to serialize result_data for task {task_id}: {e}", exc_info=True)
                task.result_data = None
                task.has_result = False
                db.session.commit()

            # Optional: also write a file in development environments
            result_path = Path(current_app.config["RESULTS_FOLDER"]) / f"{task_id}.json"
            try:
                result_path.parent.mkdir(parents=True, exist_ok=True)
                with open(result_path, "w") as f:
                    json.dump(result, f, indent=2)
                task.result_path = str(result_path)
            except Exception:
                # File persistence is best-effort; DB persistence is canonical
                task.result_path = None

            # Record a comparable point-in-time snapshot. Runs that collected
            # nothing are skipped so a failed scrape never bends the trend line.
            try:
                from app.web.models.dossier import DossierSnapshot

                exists = DossierSnapshot.query.filter_by(task_id=task.id).first()
                if not exists:
                    snapshot = DossierSnapshot.build(
                        task_id=task.id,
                        platform=task.platform,
                        username=result.get("profile_info", {}).get("username") or task.profile_id,
                        result=result,
                        collection_mode=mode,
                    )
                    if snapshot is not None:
                        db.session.add(snapshot)
                        db.session.commit()
                        logger.info(
                            f"Stored snapshot {snapshot.id} for task {task.id} "
                            f"({task.platform}/{snapshot.username})"
                        )
            except Exception as snap_err:
                # History is additive: never fail a completed analysis over it.
                db.session.rollback()
                logger.error(f"Snapshot capture failed for task {task.id}: {snap_err}", exc_info=True)

            if _task_was_cancelled(task_id):
                raise _TaskCancelled()
            # Conditional completion: a cancel or sweep that landed while this
            # worker ran must not be overwritten with COMPLETED. The snapshot
            # row added above is dropped in that case by the except path.
            db.session.refresh(task)
            if task.status != TaskStatus.PROCESSING:
                raise _TaskCancelled()
            _completed_at = datetime.utcnow()
            _updated = Task.query.filter_by(id=task.id, status=TaskStatus.PROCESSING).update({
                "status": TaskStatus.COMPLETED,
                "completed_at": _completed_at,
                "progress": 100,
                "message": "Completed",
                "duration": (_completed_at - task.started_at).total_seconds() if task.started_at else None,
            }, synchronize_session=False)
            db.session.commit()
            if not _updated:
                raise _TaskCancelled()

        except _TaskCancelled:
            db.session.rollback()
            # Drop any snapshot this cancelled run just wrote; the row stays
            # in its cancelled/interrupted terminal state.
            try:
                from app.web.models.dossier import DossierSnapshot
                DossierSnapshot.query.filter_by(task_id=task_id).delete(synchronize_session=False)
                db.session.commit()
            except Exception:
                db.session.rollback()
            logger.info(f"Task {task_id} stopped after user cancel or interruption")
        except Exception as e:
            db.session.rollback()
            _row = Task.query.get(task_id)
            if _row is None or _row.status != TaskStatus.PROCESSING:
                logger.info(f"Task {task_id} failure not recorded; row already terminal")
                return
            task = _row
            logger.error(f"Analysis failed for task {task_id}: {e}", exc_info=True)
            task.status = TaskStatus.FAILED
            task.error = _safe_task_error(e)
            task.completed_at = datetime.utcnow()
            if task.started_at:
                task.duration = (task.completed_at - task.started_at).total_seconds()
            db.session.commit()
        finally:
            reset_user_context(_ctx_token)


def _provider_budget(mode: str) -> dict:
    """Describe whether the provider balance can cover one run of ``mode``.

    The number is the last value the provider reported, so it can be stale by
    one run; the check is deliberately conservative (block only below cost).
    """
    from app.core.scrape_client import RUN_CREDIT_ESTIMATES, read_credits

    observed = read_credits(current_app.config.get("PROVIDER_USAGE_PATH")) or {}
    remaining = observed.get("credits_remaining")
    needed = RUN_CREDIT_ESTIMATES.get(mode, RUN_CREDIT_ESTIMATES["deep"])
    if observed.get("stale_key"):
        # Recorded against a different provider key (new account or rotation):
        # the number says nothing about the key in use now, so it is reported
        # but not allowed to block. The next collection refreshes it.
        return {
            "known": False,
            "remaining": None,
            "needed": needed,
            "enough": True,
            "observed_at": observed.get("observed_at"),
            "message": (
                "Balance was recorded with a different provider API key, so it no longer "
                "applies. It will refresh on the next collection."
            ),
        }
    if remaining is None:
        return {
            "known": False,
            "remaining": None,
            "needed": needed,
            "enough": True,  # unknown balance must not block a legitimate run
            "observed_at": None,
            "message": "Provider balance has not been reported yet in this install.",
        }
    enough = remaining >= needed
    return {
        "known": True,
        "remaining": remaining,
        "needed": needed,
        "enough": enough,
        "runs_left": int(remaining // needed),
        "observed_at": observed.get("observed_at"),
        "message": (
            f"{remaining} credit(s) remaining; this run needs about {needed}."
            if enough else
            f"Only {remaining} credit(s) remaining but this run needs about {needed}. "
            "Top up the data provider before starting it."
        ),
    }


@api_bp.route("/provider/usage", methods=["GET"])
def provider_usage():
    """Provider balance and what the next runs would cost.

    ?refresh=1 asks the provider for the live balance (1 credit) instead of
    echoing the last value a collection reported. Without it the response
    carries observed_at so the UI can say how old the number is.
    """
    from app.core.scrape_client import RUN_CREDIT_ESTIMATES, fetch_credit_balance

    refreshed = str(request.args.get("refresh", "")).lower() in ("1", "true", "yes")
    live = fetch_credit_balance() if refreshed else None
    budget = _provider_budget("deep")
    if refreshed:
        budget["source"] = "provider" if live is not None else "stored"
        if live is None:
            budget["refresh_error"] = "Live balance unavailable; showing the last observed value."
    else:
        budget["source"] = "stored"

    return jsonify({
        "scrapecreators": budget,
        "estimated_cost_per_run": RUN_CREDIT_ESTIMATES,
    })


@api_bp.route("/analyze", methods=["POST"])
def start_analysis():
    """Start a new profile analysis task"""
    data = request.get_json()

    if not data or "platform" not in data or "profile_id" not in data:
        return (
            jsonify({"error": "Missing required fields: platform and profile_id"}),
            400,
        )

    platform = str(data["platform"] or "").strip().lower()
    profile_id = str(data["profile_id"] or "").strip()
    if not profile_id or len(profile_id) > 255:
        return jsonify({"error": "profile_id must be 1-255 characters"}), 400
    if platform not in _SUPPORTED_PLATFORMS:
        return jsonify({"error": f"Unsupported platform: {platform}"}), 400

    _recover_and_retain()

    # Mode: explicit request value wins, else the user's saved default.
    mode = data.get("mode")
    if mode is None:
        mode = load_user_context(_uid())["default_mode"]
    if mode not in ("quick", "deep"):
        return jsonify({"error": "mode must be 'quick' or 'deep'"}), 400

    # Pre-flight: never start a run the provider balance cannot cover. The
    # failure mode this prevents is a half-collected dossier that looks like an
    # account with almost no content.
    # Each run spends real provider credits (24 for a deep dossier); an
    # accidental retry loop in a client should not be able to drain them.
    retry_after = throttle(f"analyze:{_uid()}", 10, 600)
    if retry_after:
        return (jsonify({"error": "Too many analyses started. Wait a moment."}),
                429, {"Retry-After": str(retry_after)})

    budget = _provider_budget(mode)
    if not budget["enough"]:
        return jsonify({
            "error": "Insufficient data-provider credits",
            "detail": budget["message"],
            "budget": budget,
        }), 402

    # Create new task (Task.__init__ only accepts platform and profile_id)
    # user_id is passed through kwargs and stamped as the owner.
    task = Task(
        platform=platform,
        profile_id=profile_id,
        user_id=_uid(),
    )
    # Status is set to PENDING by default in __init__

    db.session.add(task)
    db.session.commit()

    # Start analysis
    # FIXED: Use threading by default for Railway single-service deployment.
    # Celery requires a separate worker service which adds complexity and cost.
    # Threading is sufficient for current scale and works immediately.
    # 
    # To enable Celery in future: set FORCE_CELERY=true environment variable
    # and deploy a separate Railway worker service.
    force_celery = os.getenv("FORCE_CELERY", "").lower() == "true"
    redis_url = os.getenv("REDIS_URL")
    task_started = False
    
    if force_celery and redis_url:
        logger.info(f"FORCE_CELERY enabled, attempting Celery enqueue for task {task.id}")
        try:
            from app.core.tasks import run_task_analysis
            run_task_analysis.delay(task.id)
            task_started = True
            logger.info(f"Task {task.id} enqueued to Celery successfully")
        except Exception as e:
            logger.error(f"Failed to enqueue Celery task {task.id}: {e}", exc_info=True)
            logger.info(f"Falling back to threading for task {task.id}")
    
    if not task_started:
        # Use threading (default for Railway deployment without worker service)
        logger.info(f"Starting task {task.id} in background thread")
        try:
            # Pass app instance to thread for context
            app_instance = current_app._get_current_object()
            thread = threading.Thread(
                target=run_analysis, 
                args=(task.id, task.platform, task.profile_id, app_instance, mode)
            )
            thread.daemon = True
            thread.start()
            task_started = True
            logger.info(f"Task {task.id} started in background thread successfully")
        except Exception as e:
            logger.error(f"Failed to start background thread for task {task.id}: {e}", exc_info=True)
            # Update task as failed
            task.status = TaskStatus.FAILED
            task.error = "Failed to start analysis. Check server logs for details."
            db.session.commit()
            return (jsonify({
                "error": "Failed to start analysis task",
                "task": task.to_dict()
            }), 500)

    return (jsonify({"message": "Analysis task created", "task": task.to_dict()}), 202)


@api_bp.route("/tasks/<int:task_id>", methods=["GET"])
def get_task(task_id):
    """Get task status and details"""
    _recover_and_retain()
    task = _own_task(task_id)
    if task is None:
        return jsonify({"error": "Task not found"}), 404
    return jsonify(task.to_dict())


@api_bp.route("/tasks/<int:task_id>", methods=["DELETE"])
def delete_task(task_id):
    """Erase a run and everything derived from it, including snapshots.

    Erasure has to be real to mean anything: the collected posts, the cached raw
    dossier and the subject's history entries all go, because a retained snapshot
    still contains the subject's engagement data. Only finished work can be deleted;
    a run in flight must be cancelled first so the worker cannot rewrite it.
    """
    task = _own_task_owner(task_id)
    if task is None:
        return jsonify({"error": "Task not found"}), 404
    if task.status in (TaskStatus.PENDING, TaskStatus.PROCESSING):
        return jsonify({"error": "Cancel the run before deleting it"}), 409

    from app.web.models import DossierSnapshot
    from app.web.models.dossier import DossierCache

    snapshots = DossierSnapshot.query.filter_by(task_id=task.id).delete()
    # The dossier cache holds the raw posts for up to 12h; leaving it behind
    # would mean "deleted" still had the subject's content on disk.
    cached = DossierCache.query.filter_by(
        user_id=task.user_id, platform=task.platform, profile_id=task.profile_id
    ).delete(synchronize_session=False)
    result_path = task.result_path
    db.session.delete(task)
    db.session.commit()

    file_removed = False
    if result_path:
        try:
            path = Path(result_path).resolve()
            results_root = Path(current_app.config.get("RESULTS_FOLDER") or ".").resolve()
            if results_root in path.parents and path.is_file():
                path.unlink()
                file_removed = True
        except OSError as e:  # a missing file must not fail the erasure
            logger.warning(f"Could not remove result file for task {task_id}: {e}")

    return jsonify({"message": "Task deleted", "task_id": task_id,
                    "snapshots_deleted": snapshots, "dossiers_deleted": cached,
                    "file_removed": file_removed})


@api_bp.route("/tasks", methods=["GET"])
def list_tasks():
    """List all tasks with optional filtering"""
    _recover_and_retain()
    # Get query parameters
    platform = request.args.get("platform")
    status = request.args.get("status")
    limit = request.args.get("limit", type=int, default=10)
    offset = request.args.get("offset", type=int, default=0)

    # Build query (scoped to the authenticated user)
    query = Task.query.filter_by(user_id=_uid())

    if platform:
        query = query.filter_by(platform=platform.lower())
    if status:
        try:
            # TaskStatus values are lowercase ("pending", "processing", ...)
            task_status = TaskStatus(status.lower())
            query = query.filter_by(status=task_status)
        except ValueError:
            return jsonify({"error": f"Invalid status: {status}"}), 400

    # Get total count
    total = query.count()

    # Apply pagination
    tasks = query.order_by(Task.created_at.desc()).offset(offset).limit(limit).all()

    try:
        freshness = _subject_freshness(tasks)
    except Exception as e:  # a stale label must never break the list
        logger.error(f"Subject freshness lookup failed: {e}", exc_info=True)
        freshness = {}

    listed = []
    for task in tasks:
        row = task.to_dict()
        row.update(freshness.get(task.id)
                   or {"history_depth": 0, "last_collected_at": None})
        listed.append(row)

    return jsonify(
        {
            "tasks": listed,
            "total": total,
            "offset": offset,
            "limit": limit,
        }
    )


@api_bp.route("/tasks/<int:task_id>/status", methods=["GET"])
def get_task_status(task_id):
    """Get task status only - for polling"""
    _recover_and_retain()
    task = _own_task(task_id)
    if task is None:
        return jsonify({"error": "Task not found"}), 404
    return jsonify(
        {
            "id": task.id,
            "status": task.status.value,
            "progress": task.progress,
            "message": task.message,
            "error": task.error,
        }
    )


@api_bp.route("/tasks/<int:task_id>/cancel", methods=["POST"])
def cancel_task(task_id):
    """Cancel a pending or processing task"""
    task = _own_task_owner(task_id)
    if task is None:
        return jsonify({"error": "Task not found"}), 404

    if task.status not in [TaskStatus.PENDING, TaskStatus.PROCESSING]:
        msg = "Can only cancel pending or processing tasks"
        return jsonify({"error": msg}), 400

    task.status = TaskStatus.FAILED
    task.error = "Task cancelled by user"
    task.completed_at = datetime.utcnow()
    if task.started_at:
        task.duration = (task.completed_at - task.started_at).total_seconds()
    db.session.commit()

    return jsonify({"message": "Task cancelled", "task": task.to_dict()})


@api_bp.route("/tasks/<int:task_id>/retry", methods=["POST"])
def retry_task(task_id):
    """Retry a stuck or failed task using threading (bypass Celery)"""
    task = _own_task_owner(task_id)
    if task is None:
        return jsonify({"error": "Task not found"}), 404

    _recover_and_retain()
    db.session.refresh(task)
    # A run still PROCESSING with a fresh heartbeat has a live worker.
    # Retrying it would start a second writer on the same row and spend
    # credits twice, so refuse until the run is interrupted or finished.
    if task.status == TaskStatus.PROCESSING:
        return jsonify({"error": "Run is still in progress. Wait for it to finish or cancel it first."}), 409
    if task.status not in [TaskStatus.PENDING, TaskStatus.FAILED]:
        msg = "Can only retry pending or failed tasks"
        return jsonify({"error": msg}), 400

    # Mode: caller value wins, then the user's saved default, then deep.
    req = request.get_json(silent=True) or {}
    mode = req.get("mode") or load_user_context(_uid())["default_mode"]
    if mode not in ("quick", "deep"):
        return jsonify({"error": "mode must be 'quick' or 'deep'"}), 400

    logger.info(f"Retrying task {task.id} (status: {task.status.value})")
    
    # Reset task to pending state
    task.status = TaskStatus.PENDING
    task.error = None
    task.started_at = None
    task.completed_at = None
    task.progress = 0
    task.message = "Retrying"
    db.session.commit()

    # Start task using threading (force bypass Celery)
    try:
        # Pass app instance to thread for context
        app_instance = current_app._get_current_object()
        thread = threading.Thread(
            target=run_analysis,
            args=(task.id, task.platform, task.profile_id, app_instance, mode)
        )
        thread.daemon = True
        thread.start()
        logger.info(f"Task {task.id} retry started in background thread")
        return jsonify({"message": "Task retry started", "task": task.to_dict()}), 200
    except Exception as e:
        logger.error(f"Failed to retry task {task.id}: {e}", exc_info=True)
        task.status = TaskStatus.FAILED
        task.error = "Failed to retry. Check server logs for details."
        db.session.commit()
        return jsonify({"error": "Failed to retry task"}), 500


def _subject_snapshots(task, limit=12):
    """Snapshots of the same subject (owner + platform + resolved identity).

    Matching only on the requested identifier split a single account into two
    timelines whenever it was looked up by handle in one run and by numeric id
    in another. Identity is therefore the resolved username (or the requested
    id, for runs whose username could not be resolved). Owner scoping lives in
    the join, so one tenant never sees another's timeline.
    """
    from app.web.models.dossier import DossierSnapshot
    from sqlalchemy import func, or_

    requested = (task.profile_id or "").lower()
    query = (
        db.session.query(DossierSnapshot.snapshot_data, DossierSnapshot.created_at,
                         DossierSnapshot.task_id, DossierSnapshot.collection_mode,
                         DossierSnapshot.id, DossierSnapshot.username)
        .join(Task, Task.id == DossierSnapshot.task_id)
        .filter(Task.platform == task.platform)
        .filter(or_(
            func.lower(DossierSnapshot.username) == requested,
            func.lower(Task.profile_id) == requested,
        ))
    )
    query = (query.filter(Task.user_id.is_(None)) if task.user_id is None
             else query.filter(Task.user_id == task.user_id))
    # Newest-first with a SQL-side window: a deep snapshot is a few hundred KB
    # of JSON, so reading a subject's whole history to keep the last 12 shipped
    # megabytes over the pool for a 12-point trend.
    rows = query.order_by(DossierSnapshot.created_at.desc()).limit(limit).all()
    rows.reverse()
    if not rows and task.profile_id:
        # Nothing matched on identity: fall back to the resolved username of
        # this task's own snapshot so a rename still yields its own timeline.
        own = DossierSnapshot.query.filter_by(task_id=task.id).first()
        if own is not None:
            query = (db.session.query(DossierSnapshot.snapshot_data, DossierSnapshot.created_at,
                                      DossierSnapshot.task_id, DossierSnapshot.collection_mode,
                                      DossierSnapshot.id, DossierSnapshot.username)
                     .join(Task, Task.id == DossierSnapshot.task_id)
                     .filter(Task.platform == task.platform)
                     .filter(func.lower(DossierSnapshot.username) == (own.username or "").lower()))
            query = (query.filter(Task.user_id.is_(None)) if task.user_id is None
                     else query.filter(Task.user_id == task.user_id))
            rows = query.order_by(DossierSnapshot.created_at.desc()).limit(limit).all()
            rows.reverse()
    return rows


def _subject_freshness(tasks):
    """Collection age and history depth for each run on this page.

    The list previously showed only when a run was *requested*, so a report
    whose numbers were collected weeks ago looked identical to a fresh one, and
    a subject with a single snapshot looked like a trend. Both facts are shown
    on the list itself. Two grouped queries, not one per row.
    """
    from app.web.models.dossier import DossierSnapshot
    from sqlalchemy import and_, func, or_

    if not tasks:
        return {}
    ids = [t.id for t in tasks]
    resolved = dict(
        db.session.query(DossierSnapshot.task_id, DossierSnapshot.username)
        .filter(DossierSnapshot.task_id.in_(ids)).all()
    )
    # Same identity rule as the timeline: the resolved username, or the
    # requested id when the run could not resolve one.
    keyed = {
        t.id: (t.platform, ((resolved.get(t.id) or t.profile_id or "")).lower())
        for t in tasks
    }
    conditions = [
        and_(Task.platform == platform, func.lower(DossierSnapshot.username) == username)
        for platform, username in set(keyed.values())
    ]
    query = (
        db.session.query(Task.platform, func.lower(DossierSnapshot.username),
                         func.count(DossierSnapshot.id),
                         func.max(DossierSnapshot.created_at))
        .join(Task, Task.id == DossierSnapshot.task_id)
        .filter(or_(*conditions))
        .group_by(Task.platform, func.lower(DossierSnapshot.username))
    )
    user_id = _uid()
    query = (query.filter(Task.user_id.is_(None)) if user_id is None
             else query.filter(Task.user_id == user_id))
    grouped = {(platform, username): (count, last)
               for platform, username, count, last in query.all()}

    fresh = {}
    for task in tasks:
        count, last = grouped.get(keyed[task.id], (0, None))
        fresh[task.id] = {
            "history_depth": count,
            "last_collected_at": last.isoformat() if last else None,
        }
    return fresh


def _slim_dossier(payload: dict) -> dict:
    """Serve the dossier slice the report renders, not the raw collection.

    The stored dossier is ~95% of a results response (506 KB of 529 KB on a real
    deep run) and the report only reads its social graph, so the full copy was
    shipped over the network and parsed in the browser for nothing. The full
    object stays in the database and in the download endpoint.
    """
    out = dict(payload)
    dossier = out.get("raw_dossier")
    if isinstance(dossier, dict):
        out["raw_dossier"] = {
            "social_graph": dossier.get("social_graph") or {},
            "statistics": dossier.get("statistics") or {},
        }
        out["raw_dossier_trimmed"] = True
    return out


def _scrub_gated_notices(value):
    """Rewrite stored policy-gated sections to the current payload shape.

    Reports generated before Nov 2026 recorded the internal config key in their
    user-visible reason. Rewriting on read fixes every stored report (and the
    exports made from it) without editing rows in place.
    """
    from app.core.behavioral_analyzer import gated_notice

    if isinstance(value, dict):
        if value.get("gated") is True:
            return gated_notice()
        return {k: _scrub_gated_notices(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_gated_notices(v) for v in value]
    return value


def _with_history(task, payload, include_raw: bool = False):
    """Attach this subject's timeline and the change since the previous run."""
    from app.web.models.dossier import DossierSnapshot

    if not isinstance(payload, dict):
        return payload
    payload = _scrub_gated_notices(payload)
    if not include_raw:
        payload = _slim_dossier(payload)
    try:
        rows = _subject_snapshots(task)
    except Exception as e:  # history must never break result delivery
        logger.error(f"History lookup failed for task {task.id}: {e}", exc_info=True)
        return payload
    if not rows:
        return payload

    history = [
        {
            "snapshot_id": row.id,
            "task_id": row.task_id,
            "collected_at": row.created_at.isoformat() if row.created_at else None,
            "mode": row.collection_mode,
            "followers": (row.snapshot_data or {}).get("followers"),
            "engagement_rate_percent": (row.snapshot_data or {}).get("engagement_rate_percent"),
            "posts_measured": (row.snapshot_data or {}).get("posts_measured"),
            "bot_likelihood": (row.snapshot_data or {}).get("bot_likelihood"),
            "trust_score": (row.snapshot_data or {}).get("trust_score"),
            "risk_assessment": (row.snapshot_data or {}).get("risk_assessment"),
            "political_label": (row.snapshot_data or {}).get("political_label"),
        }
        for row in rows
    ]

    out = dict(payload)
    out["history"] = {
        "count": len(history),
        "snapshots": history,
        "first_collected_at": history[0]["collected_at"],
        "latest_collected_at": history[-1]["collected_at"],
    }
    if len(history) >= 2:
        previous, current = rows[-2], rows[-1]
        delta = DossierSnapshot.compute_delta(current.snapshot_data, previous.snapshot_data)
        delta["from_task_id"] = previous.task_id
        delta["to_task_id"] = current.task_id
        try:
            times = [r.created_at for r in rows[-2:] if r.created_at]
            delta["elapsed_hours"] = round((times[-1] - times[-2]).total_seconds() / 3600, 1) if len(times) == 2 else None
        except Exception:
            delta["elapsed_hours"] = None
        out["changes"] = delta

        # Threshold alerts are computed from the same two snapshots, so they can
        # always be reproduced by hand from the stored numbers.
        try:
            out["alerts"] = DossierSnapshot.compute_alerts(
                current.snapshot_data, previous.snapshot_data,
                elapsed_hours=delta.get("elapsed_hours"),
            )
        except Exception as e:
            logger.error(f"Alert evaluation failed for task {task.id}: {e}", exc_info=True)
            out["alerts"] = {"alerts": [], "not_evaluated": [
                {"rule": "all", "reason": "alert evaluation failed; see server logs"}]}
    else:
        # One snapshot is not a quiet subject, it is an unanswerable comparison.
        # Saying so keeps "no alerts" from being read as "nothing changed".
        out["alerts"] = {
            "alerts": [],
            "not_evaluated": [{
                "rule": "all",
                "reason": "only one snapshot stored for this subject; run it again to compare",
            }],
            "elapsed_hours": None,
        }
    return out


@api_bp.route("/tasks/<int:task_id>/results", methods=["GET"])
def get_results(task_id):
    """Get analysis results for a completed task"""
    task = _own_task(task_id)
    if task is None:
        return jsonify({"error": "Task not found"}), 404

    if task.status != TaskStatus.COMPLETED:
        msg = "Results only available for completed tasks"
        return jsonify({"error": msg}), 400

    include_raw = str(request.args.get("include_raw", "")).lower() in ("1", "true", "yes")

    # Canonical source: DB
    # Canonical source: DB - Only check if attribute exists (compatibility)
    if hasattr(task, 'result_data') and task.result_data is not None:
        return jsonify(_with_history(task, task.result_data, include_raw=include_raw))

    # Backward-compatible fallback: file
    if task.result_path and Path(task.result_path).exists():
        try:
            with open(task.result_path, "r") as f:
                results = json.load(f)
            return jsonify(_with_history(task, results, include_raw=include_raw))
        except Exception as e:
            logger.error(f"Error reading results for task {task_id}: {e}")

    # No stored data: say so honestly instead of fabricating neutral numbers.
    return jsonify({"error": "No result data available for this task"}), 404


@api_bp.route("/tasks/<int:task_id>/download", methods=["GET"])
def download_results(task_id):
    """Download task results as a file (JSON or HTML Dossier)"""
    task = _own_task(task_id)
    if task is None:
        return jsonify({"error": "Task not found"}), 404
    output_format = request.args.get('format', 'json').lower()

    if task.status != TaskStatus.COMPLETED:
        msg = "Can only download results for completed tasks"
        return jsonify({"error": msg}), 400

    # Get data (canonical: DB; fallback: file)
    data = task.result_data if getattr(task, 'result_data', None) is not None else None

    if data is None and task.result_path and Path(task.result_path).exists():
        with open(task.result_path, "r") as f:
            data = json.load(f)

    if not data:
        logger.warning(f"Download requested for task {task_id} with no stored results")
        return jsonify({"error": "Results not found"}), 404

    data = _scrub_gated_notices(data)

    if output_format in ['html', 'pdf']:
        try:
            from app.core.report_generator import DossierReportGenerator
            generator = DossierReportGenerator()
            # Pass dictionary directly
            html_content = generator.generate_html_report(data)
            
            return current_app.response_class(
                html_content,
                mimetype="text/html",
                headers={
                    "Content-Disposition": (
                        "attachment; filename=dossier_"
                        + _safe_download_name(task.profile_id, "profile") + ".html"
                    )
                }
            )
        except Exception as e:
            # Internal exception text can carry file paths and library internals;
            # log it and answer with a message that is safe to show a user.
            logger.error(f"HTML generation failed for task {task_id}: {e}", exc_info=True)
            return jsonify({"error": "Report generation failed"}), 500

    # Default JSON Export
    try:
        payload = json.dumps(data, indent=2, default=str)
    except Exception as e:
        logger.error(f"JSON serialization failed for task {task_id}: {e}", exc_info=True)
        return jsonify({"error": "Serialization failed"}), 500

    return current_app.response_class(
        payload,
        mimetype="application/json",
        headers={
            "Content-Disposition": (
                "attachment; filename=analysis_"
                + _safe_download_name(task.platform, "platform") + "_"
                + _safe_download_name(task.profile_id, "profile") + ".json"
            )
        },
    )


@api_bp.route("/stats/platform-distribution", methods=["GET"])
def platform_distribution():
    """Get platform distribution statistics"""
    platform_stats = (
        db.session.query(Task.platform, db.func.count(Task.id).label("count"))
        .filter(Task.user_id == _uid())
        .group_by(Task.platform)
        .all()
    )

    return jsonify(
        [{"platform": platform, "count": count} for platform, count in platform_stats]
    )


@api_bp.route("/stats/completion-rate", methods=["GET"])
def completion_rate():
    """Get task completion rate statistics"""
    total = Task.query.filter_by(user_id=_uid()).count()
    completed = Task.query.filter_by(user_id=_uid(), status=TaskStatus.COMPLETED).count()
    failed = Task.query.filter_by(user_id=_uid(), status=TaskStatus.FAILED).count()

    return jsonify(
        {
            "total": total,
            "completed": completed,
            "failed": failed,
            "completion_rate": (completed / total if total > 0 else 0) * 100,
        }
    )


@api_bp.route("/health", methods=["GET"])
def health_check():
    """Health check endpoint for Docker/Kubernetes"""
    try:
        # Check database connection
        db.session.execute(db.text("SELECT 1"))
        db_status = "healthy"
    except Exception as e:
        logger.warning(f"Health check database probe failed: {e}")
        db_status = "unhealthy"
    
    return jsonify({
        "status": "healthy" if db_status == "healthy" else "degraded",
        "database": db_status,
        "version": "1.0.0",
        "timestamp": datetime.utcnow().isoformat() + "Z"
    })


@api_bp.route("/health/self-test", methods=["GET"])
def monitoring_self_test():
    """Emit one deliberate exception so error reporting can be proven live.

    Answers only when MONITORING_TEST_TOKEN is set and matches the
    X-Monitoring-Token header; anyone else gets a 404, so the route does not
    advertise itself. The event carries this request's id, which is what makes a
    user's report traceable to a stack trace. The exception is caught here, so
    the endpoint is safe to hit from a monitor.
    """
    expected = (os.environ.get("MONITORING_TEST_TOKEN") or "").strip()
    supplied = request.headers.get("X-Monitoring-Token") or ""
    if not expected or not hmac.compare_digest(supplied, expected):
        abort(404)

    sdk = current_app.extensions.get("sentry")
    if sdk is None:
        return jsonify({
            "captured": False,
            "reason": "error reporting is not configured in this deployment",
            "request_id": getattr(g, "request_id", None),
        }), 503

    try:
        raise RuntimeError("Vanta monitoring self-test: expected error, not a real failure")
    except RuntimeError:
        event_id = sdk.capture_exception()

    return jsonify({
        "captured": bool(event_id),
        "event_id": event_id,
        "request_id": getattr(g, "request_id", None),
    })


# =============================================================================
# Verification (Product B) — consolidated into Product A Flask app (no new files)
# =============================================================================
# Reuses existing CLIs/engines: ingestor, claim_extractor, fact_check, temporal,
# rag, confidence. No Product A behaviour is removed.

def _verification_payload(post=None, claim=None, vr=None, with_chain=False):
    out = {}
    if post is not None:
        out["post"] = {
            "id": post.id,
            "platform": str(getattr(post, "platform", "")),
            "profile_id": getattr(post, "profile_id", None),
            "text": (getattr(post, "text", None) or getattr(post, "content", None) or "")[:500],
            "language": getattr(getattr(post, "detected_language", None), "value", str(getattr(post, "detected_language", None))),
            "created_at": post.created_at.isoformat() if getattr(post, "created_at", None) else None,
        }
    if claim is not None:
        out["claim"] = {
            "id": claim.id,
            "post_id": claim.post_id,
            "text": (claim.claim_text or "")[:500],
            "type": getattr(getattr(claim, "claim_type", None), "value", str(getattr(claim, "claim_type", None))),
            "checkworthiness": getattr(claim, "check_worthiness_score", None),
            "entities": getattr(claim, "entities", None),
        }
    if vr is not None:
        status_val = None
        if getattr(vr, "verification_status", None) is not None:
            status_val = getattr(vr.verification_status, "value", str(vr.verification_status))
        out["verification"] = {
            "id": vr.id,
            "claim_id": vr.claim_id,
            "status": status_val or vr.status,
            "confidence": vr.confidence_score,
            "composite": vr.composite_verification_score,
            "fact_check_verdict": vr.fact_check_verdict,
            "completed_at": vr.completed_at.isoformat() if getattr(vr, "completed_at", None) else None,
            "evidence_chain_layers": list((vr.evidence_chain or {}).keys()),
        }
        if with_chain:
            # The reasoning Layer 6 produced was stored but never returned, so a
            # verdict arrived with no way to see why. Detail view only: the list
            # endpoints stay small.
            chain = vr.evidence_chain or {}
            layer6 = chain.get("layer_6") or {}
            out["verification"]["layer_6"] = {
                "verdict": layer6.get("verdict"),
                "confidence": layer6.get("confidence"),
                "reasoning": layer6.get("reasoning"),
                "citations": layer6.get("citations") or [],
                "grounding_score": layer6.get("grounding_score"),
                "evidence_count": layer6.get("evidence_count"),
                "model_used": layer6.get("model_used"),
            }
            out["verification"]["layer_4"] = chain.get("layer_4") or {}
            out["verification"]["layer_5"] = chain.get("layer_5") or {}
    return out


def _run_claim_pipeline(claim):
    """Run Layers 4->5->6->7 for one claim; returns dict of stage outcomes."""
    summary = {"claim_id": claim.id, "layers": {}}
    # Layer 4: Fact-check
    try:
        from app.core.fact_check.engine import FactCheckEngine
        engine = FactCheckEngine()
        vr = engine.process_claim(claim)
        summary["layers"]["fact_check"] = bool(vr)
    except Exception as e:
        logger.error(f"Layer4 failed claim {claim.id}: {e}", exc_info=True)
        summary["layers"]["fact_check_error"] = "Fact-check layer failed"
    # Layer 5: Temporal
    try:
        from app.core.temporal_verification.verifier import TemporalVerifier
        verifier = TemporalVerifier()
        res5 = verifier.process_claim(claim)
        summary["layers"]["temporal"] = bool(res5)
    except Exception as e:
        logger.error(f"Layer5 failed claim {claim.id}: {e}", exc_info=True)
        summary["layers"]["temporal_error"] = "Temporal layer failed"
    # Layer 6: RAG (LLM) — best effort, skips cleanly without evidence/key
    try:
        from app.core.rag_analysis.rag_engine import RAGEngine
        rag = RAGEngine()
        res6 = rag.process_claim(claim)
        summary["layers"]["rag"] = bool(res6)
    except Exception as e:
        logger.error(f"Layer6 failed claim {claim.id}: {e}", exc_info=True)
        summary["layers"]["rag_error"] = "RAG layer failed"
    # Layer 7: Confidence scoring — writes composite + human-review flag into chain
    try:
        from app.web.models.verification import VerificationResult as VR
        from app.core.evidence.confidence_scorer import ConfidenceScorer
        vr = db.session.query(VR).filter_by(claim_id=claim.id).first()
        if vr:
            scorer = ConfidenceScorer()
            scored = scorer.score_verification(vr)
            vr.composite_verification_score = scored["confidence_score"]
            # Same number, written where readers look for "confidence":
            # nothing populated this column before, so every verdict reported
            # confidence 0.0 while carrying a real composite beside it.
            vr.confidence_score = scored["confidence_score"]
            if not vr.evidence_chain:
                vr.evidence_chain = {}
            # Reassign (not in-place mutate): SQLAlchemy JSON columns don't detect
            # in-place dict mutation, so layer_7 would be lost on commit.
            vr.evidence_chain = {
                **vr.evidence_chain,
                "layer_7": {
                    "verdict": scored["verdict"],
                    "needs_human_review": scored["needs_human_review"],
                    "breakdown": scored["breakdown"],
                    "scored_at": scored["scored_at"],
                }
            }
            db.session.commit()
            summary["layers"]["confidence"] = scored["verdict"]
    except Exception as e:
        logger.error(f"Layer7 failed claim {claim.id}: {e}", exc_info=True)
        summary["layers"]["confidence_error"] = "Confidence layer failed"
    return summary


@api_bp.route("/verification/post", methods=["POST"])
def create_verification_post():
    """Manual ingest: create a SocialMediaPost (Product B Layer 0-2 entry)."""
    data = request.get_json() or {}
    text = (data.get("text") or data.get("content") or "").strip()
    platform = (data.get("platform") or "facebook").lower()
    profile_id = data.get("profile_id") or data.get("author_id") or "unknown"
    if not text:
        return jsonify({"error": "Missing 'text' (claim source)"}), 400
    from app.web.models.verification import SocialMediaPost, LanguageCode, MediaType
    from app.core.ingestion.lang_detect import detect_language
    import hashlib
    lang_code, lang_conf = detect_language(text)
    lang = LanguageCode.EN if lang_code == "en" else (LanguageCode.BN if lang_code == "bn" else LanguageCode.UNKNOWN)
    post_id = data.get("id") or f"{platform}_{hashlib.md5(text.encode()).hexdigest()[:12]}"
    post = db.session.query(SocialMediaPost).filter_by(id=post_id).first()
    if post and post.user_id != _uid():
        # Post id already belongs to another user: don't leak or overwrite it
        return jsonify({"error": "Post not found"}), 404
    if not post:
        post = SocialMediaPost(
            id=post_id,
            user_id=_uid(),
            platform=platform,
            profile_id=profile_id,
            text=text,
            content=text,
            text_hash=hashlib.md5(text.encode()).hexdigest()[:32],  # stable; hash() is per-process salted
            detected_language=lang,
            detected_language_confidence=lang_conf,
            author_id=data.get("author_id", profile_id),
            author_name=data.get("author_name", ""),
            author_profile_url=data.get("author_profile_url", ""),
            media_type=MediaType.TEXT,
            post_url=data.get("post_url", ""),
            created_at_platform=datetime.utcnow(),
            raw_data={"source": "manual", "submitted": datetime.utcnow().isoformat()},
        )
        db.session.add(post)
    else:
        # upsert text if new content
        if text and (post.text or post.content) != text:
            post.text = text
            post.content = text
    db.session.commit()
    return jsonify({"message": "Post created", **_verification_payload(post=post)}), 201


@api_bp.route("/verification/post/from-task/<int:task_id>", methods=["POST"])
def create_post_from_task(task_id):
    """Bridge: Product A Task -> Product B SocialMediaPost (consolidation)."""
    task = _own_task(task_id)
    if task is None:
        return jsonify({"error": "Task not found"}), 404
    if not getattr(task, "has_result", False) or not getattr(task, "result_data", None):
        # try file fallback
        data = None
        if task.result_path and Path(task.result_path).exists():
            try:
                with open(task.result_path) as f:
                    data = json.load(f)
            except Exception:
                data = None
        if not data:
            return jsonify({"error": "Task has no result_data yet (run /analyze first)"}), 400
        result = data
    else:
        result = task.result_data
    from app.web.models.verification import SocialMediaPost, LanguageCode, MediaType
    import hashlib
    profile_info = result.get("profile_info", {}) if isinstance(result, dict) else {}
    display = profile_info.get("display_name", "") if isinstance(profile_info, dict) else ""

    # Ingest what the subject actually published. The dossier's `content` list
    # holds the collected posts (text, url, timestamp); the earlier version of
    # this bridge skipped it and built a blob out of display name + bio +
    # executive summary, so every "claim" it verified was Vanta's own prose
    # about the account rather than anything the account said.
    from app.core.ingestion.lang_detect import detect_language

    def _post_time(entry):
        raw = entry.get("creation_time") or entry.get("publishTime") or entry.get("timestamp")
        if isinstance(raw, (int, float)):
            return datetime.fromtimestamp(raw / 1000 if raw > 1e11 else raw, tz=timezone.utc).replace(tzinfo=None)
        if isinstance(raw, str) and raw.strip():
            try:
                return datetime.fromisoformat(raw.replace("Z", "+00:00")).replace(tzinfo=None)
            except ValueError:
                pass
        return task.completed_at or datetime.utcnow()

    dossier_content = ((result.get("raw_dossier") or {}).get("content") or []) if isinstance(result, dict) else []
    subject_posts = []
    seen = set()
    for entry in dossier_content:
        if not isinstance(entry, dict):
            continue
        text = (entry.get("text") or entry.get("message") or entry.get("description") or "").strip()
        if len(text) < 12:
            continue  # link-only or empty cards carry no claim
        digest = hashlib.md5(text.encode()).hexdigest()[:10]
        if digest in seen:
            continue
        seen.add(digest)
        subject_posts.append({"text": text, "digest": digest, "url": entry.get("url") or entry.get("post_url"),
                              "created": _post_time(entry)})

    # Bound the batch: every post becomes claims and each claim runs four
    # verification layers, so a 46-post dossier is not a single request's work.
    max_posts = int(request.args.get("max_posts", 20))
    subject_posts = subject_posts[:max_posts]

    created, existing_posts = [], []
    if subject_posts:
        for item in subject_posts:
            post_id = f"{task.platform}_{task.profile_id}_{item['digest']}"
            existing = db.session.query(SocialMediaPost).filter_by(id=post_id).first()
            if existing:
                existing_posts.append(_verification_payload(post=existing)["post"])
                continue
            lang_code, _conf = detect_language(item["text"])
            lang = LanguageCode.EN if lang_code == "en" else (LanguageCode.BN if lang_code == "bn" else LanguageCode.UNKNOWN)
            post = SocialMediaPost(
                id=post_id,
                user_id=_uid(),
                platform=task.platform,
                profile_id=task.profile_id,
                text=item["text"][:5000],
                content=item["text"][:5000],
                author_id=task.profile_id,
                author_name=display,
                detected_language=lang,
                media_type=MediaType.TEXT,
                post_url=item["url"],
                created_at_platform=item["created"],
                raw_data={"product": "A", "task_id": task_id, "source": "subject_post"},
            )
            db.session.add(post)
            created.append(post)
        db.session.commit()
        return jsonify({
            "message": "Posts created from the subject's own content",
            "source": "subject_posts",
            "posts": [_verification_payload(post=p)["post"] for p in created] + existing_posts,
            "created": len(created),
            "already_present": len(existing_posts),
        }), 201

    # Fallback only when the dossier carries no post text at all (e.g. a
    # profile-only run). Flagged in the response so nobody mistakes the result
    # for verification of the subject's statements.
    executive = result.get("executive_summary", "") if isinstance(result, dict) else ""
    bio = profile_info.get("bio", "") if isinstance(profile_info, dict) else ""
    text_parts = []
    if display:
        text_parts.append(f"{display} is a creator on {task.platform}.")
    if bio:
        text_parts.append(bio)
    if executive:
        text_parts.append(str(executive)[:800])
    text = " ".join(text_parts).strip() or f"Profile {task.profile_id} on {task.platform}."
    post_id = f"{task.platform}_{task.profile_id}_{hashlib.md5(text.encode()).hexdigest()[:10]}"
    existing = db.session.query(SocialMediaPost).filter_by(id=post_id).first()
    if existing:
        return jsonify({"message": "Post already exists", "source": "dossier_summary",
                        **_verification_payload(post=existing)}), 200
    post = SocialMediaPost(
        id=post_id,
        user_id=_uid(),
        platform=task.platform,
        profile_id=task.profile_id,
        text=text,
        content=text,
        author_id=task.profile_id,
        author_name=display,
        detected_language=LanguageCode.EN,
        media_type=MediaType.TEXT,
        created_at_platform=task.completed_at or datetime.utcnow(),
        raw_data={"product": "A", "task_id": task_id, "source": "dossier_summary"},
    )
    db.session.add(post)
    db.session.commit()
    return jsonify({"message": "Task carried no post text; used the analysis summary instead",
                    "source": "dossier_summary", **_verification_payload(post=post)}), 201


@api_bp.route("/verification/posts", methods=["GET"])
def list_verification_posts():
    from app.web.models.verification import SocialMediaPost
    limit = request.args.get("limit", type=int, default=20)
    posts = db.session.query(SocialMediaPost).filter_by(user_id=_uid()).order_by(SocialMediaPost.created_at.desc()).limit(limit).all()
    return jsonify({"posts": [_verification_payload(post=p) for p in posts], "total": len(posts)})


@api_bp.route("/verification/claims", methods=["GET"])
def list_verification_claims():
    from app.web.models.verification import Claim, SocialMediaPost
    limit = request.args.get("limit", type=int, default=20)
    claims = (db.session.query(Claim).join(SocialMediaPost, Claim.post_id == SocialMediaPost.id)
              .filter(SocialMediaPost.user_id == _uid())
              .order_by(Claim.extracted_at.desc()).limit(limit).all())
    return jsonify({"claims": [_verification_payload(claim=c)["claim"] for c in claims], "total": len(claims)})


@api_bp.route("/verification/claim/<claim_id>", methods=["GET"])
def get_verification_claim(claim_id):
    from app.web.models.verification import Claim, VerificationResult
    claim = db.session.query(Claim).filter_by(id=claim_id).first()
    if not claim:
        return jsonify({"error": "Claim not found"}), 404
    from app.web.models.verification import SocialMediaPost as _SMP
    post = db.session.query(_SMP).filter_by(id=claim.post_id).first()
    if post is None or post.user_id != _uid():
        return jsonify({"error": "Claim not found"}), 404
    vr = db.session.query(VerificationResult).filter_by(claim_id=claim.id).first()
    return jsonify(_verification_payload(claim=claim, vr=vr, with_chain=True))


@api_bp.route("/verification/claim/<claim_id>/review", methods=["POST"])
def review_verification_claim(claim_id):
    """Human review: approve or override a claim's verdict.
    Body: { "verdict": "VERIFIED_TRUE|VERIFIED_FALSE|MISLEADING|UNVERIFIABLE",
            "action": "approve|override" (default override),
            "reviewer": str, "note": str }
    Closes the gap where needs_human_review was set but human_override
    could never be written (always None).
    """
    from app.web.models.verification import Claim, VerificationResult, VerificationStatus
    claim = db.session.query(Claim).filter_by(id=claim_id).first()
    if not claim:
        return jsonify({"error": "Claim not found"}), 404
    from app.web.models.verification import SocialMediaPost as _SMP2
    _post = db.session.query(_SMP2).filter_by(id=claim.post_id).first()
    if _post is None or _post.user_id != _uid():
        return jsonify({"error": "Claim not found"}), 404
    vr = db.session.query(VerificationResult).filter_by(claim_id=claim.id).first()
    if not vr:
        return jsonify({"error": "No verification result yet for this claim (run the pipeline first)"}), 404
    data = request.get_json() or {}
    verdict = str(data.get("verdict", "")).upper()
    from app.web.models.verification import _coerce_status
    target = _coerce_status(verdict)
    if target is None:
        return jsonify({"error": f"Invalid verdict '{verdict}'. Use VERIFIED_TRUE, VERIFIED_FALSE, MISLEADING or UNVERIFIABLE"}), 400
    action = str(data.get("action", "override")).lower()
    if action not in ("approve", "override"):
        return jsonify({"error": "action must be 'approve' or 'override'"}), 400
    review = {
        "verdict": target.value,
        "action": action,
        "reviewer": data.get("reviewer", ""),
        "note": data.get("note", ""),
        "reviewed_at": datetime.utcnow().isoformat(),
    }
    chain = vr.evidence_chain or {}
    layer7 = dict(chain.get("layer_7", {}))
    layer7["human_override"] = review
    layer7["needs_human_review"] = False
    vr.evidence_chain = {**chain, "layer_7": layer7}  # reassign: JSON mutation isn't tracked
    if action == "override":
        vr.verification_status = target
        vr.status = target.value
        vr.fact_check_verdict = target.value
    db.session.commit()
    return jsonify({"message": f"Human review recorded ({action})", "claim_id": claim.id,
                    "human_override": review, "verification_status": vr.status,
                    "needs_human_review": False})


@api_bp.route("/verification/results", methods=["GET"])
def list_verification_results():
    from app.web.models.verification import VerificationResult, Claim, SocialMediaPost
    limit = request.args.get("limit", type=int, default=20)
    rows = (db.session.query(VerificationResult)
            .join(Claim, VerificationResult.claim_id == Claim.id)
            .join(SocialMediaPost, Claim.post_id == SocialMediaPost.id)
            .filter(SocialMediaPost.user_id == _uid())
            .order_by(VerificationResult.created_at.desc()).limit(limit).all())
    return jsonify({"results": [_verification_payload(vr=r)["verification"] for r in rows], "total": len(rows)})


@api_bp.route("/verification/pipeline", methods=["POST"])
def run_verification_pipeline():
    """Run full 7-layer pipeline for a post or batch of unprocessed posts.
    Body (optional): { "post_id": str, "limit": int, "max_claims": int }
    """
    data = request.get_json() or {}
    limit = int(data.get("limit", 50))
    summaries = []
    # 1) Claim extraction for unprocessed posts (or a specific post)
    from app.core.claim_extraction.extractor import ClaimExtractor
    from app.web.models.verification import SocialMediaPost, Claim
    extractor = ClaimExtractor()
    if data.get("post_id"):
        post = _own_post(data["post_id"])
        if not post:
            return jsonify({"error": "Post not found"}), 404
        claims = extractor.extract_claims_from_post(post)
        summaries.append({"stage": "extract", "post_id": post.id, "claims": len(claims)})
    else:
        # Batch mode scoped to the caller's own unprocessed posts only
        # (extractor.process_unprocessed_posts would process everyone's).
        own_posts = (db.session.query(SocialMediaPost)
                     .filter_by(user_id=_uid(), processed_for_claims=False)
                     .limit(limit).all())
        extracted = 0
        for p in own_posts:
            extracted += len(extractor.extract_claims_from_post(p))
        summaries.append({"stage": "extract", "processed_posts": len(own_posts), "claims_extracted": extracted})
    # 2-4) A worker runs fact-check -> temporal -> RAG -> confidence, which is
    # per-claim CPU and network time rather than something a request can hold.
    from app.core.tasks import run_verification_for_posts
    claims = (db.session.query(Claim).join(SocialMediaPost, Claim.post_id == SocialMediaPost.id)
              .filter(SocialMediaPost.user_id == _uid()).limit(limit).all())
    post_ids = sorted({c.post_id for c in claims}) if claims else []
    if not post_ids:
        return jsonify({"message": "Nothing to verify", "summaries": summaries}), 200

    max_claims = int(data.get("max_claims", limit))
    if request.args.get("wait") == "1":
        summaries.extend(run_verification_for_posts(post_ids, max_claims))
        return jsonify({"message": "Verification pipeline complete", "mode": "inline",
                        "posts": len(post_ids), "summaries": summaries}), 200

    dispatch = _dispatch_verification(post_ids, max_claims)
    return jsonify({"message": "Verification queued", "posts": len(post_ids),
                    "max_claims": max_claims, "poll": "/api/verification/results",
                    "summaries": summaries, **dispatch}), 202


@api_bp.route("/verification/task/<int:task_id>/run", methods=["POST"])
def verify_task(task_id):
    """One-call bridge: Task -> Post -> Pipeline (Product A result verified by Product B)."""
    # reuse from-task bridge then pipeline
    create_resp = create_post_from_task(task_id)
    # create_post_from_task returns (response, status) — handle both
    if isinstance(create_resp, tuple):
        resp, code = create_resp
        if code >= 400:
            return resp
        # parse post ids
        payload = resp.get_json()
    else:
        payload = create_resp.get_json()

    # A task now yields one post per collected item, so verification has to walk
    # all of them. Claims are the expensive unit (four layers each), so the work
    # is capped and the remainder is reported rather than silently dropped.
    post_ids = [p["id"] for p in (payload.get("posts") or []) if p.get("id")]
    single = (payload.get("post") or {}).get("id")
    if single and single not in post_ids:
        post_ids.append(single)
    if not post_ids:
        return jsonify({"error": "Task produced no post to verify"}), 400

    max_claims = int(request.args.get("max_claims", 20))

    # ?wait=1 keeps the old synchronous behaviour for small, scripted runs.
    if request.args.get("wait") == "1":
        from app.core.tasks import run_verification_for_posts
        summaries = run_verification_for_posts(post_ids, max_claims)
        return jsonify({
            "message": "Task verification complete",
            "mode": "inline",
            "source": payload.get("source"),
            "posts": len(post_ids),
            "claims_processed": len(summaries),
            "max_claims": max_claims,
            "summaries": summaries,
        }), 200

    dispatch = _dispatch_verification(post_ids, max_claims)
    return jsonify({
        "message": "Verification queued",
        "source": payload.get("source"),
        "posts": len(post_ids),
        "max_claims": max_claims,
        "poll": "/api/verification/results",
        **dispatch,
    }), 202


# ---------------------------------------------------------------------------
# Upstash QStash: durable delivery without a worker process
# ---------------------------------------------------------------------------
# A Redis broker is only the mailbox; draining it needs a process that stays
# alive, and Render has no free background-worker tier. QStash is an HTTP
# queue instead: one signed delivery per post to /api/verification/job, retried
# on failure, and a delivery also wakes the free service when it has spun down.
# Inert unless QSTASH_TOKEN + a signing key are configured.

def _qstash_publish_url():
    """Publish endpoint for this instance.

    QStash instances are regional; the global host routes, but pointing at the
    instance's own region avoids an extra hop from the API's region.
    """
    base = (os.getenv("QSTASH_URL") or "https://qstash.upstash.io").rstrip("/")
    return base + "/v2/publish"


def _qstash_config():
    """(publish token, [signing keys]) -- empty when QStash is not set up."""
    token = (os.getenv("QSTASH_TOKEN") or "").strip()
    keys = [k.strip() for k in (os.getenv("QSTASH_CURRENT_SIGNING_KEY"),
                                os.getenv("QSTASH_NEXT_SIGNING_KEY")) if k and k.strip()]
    if not token or not keys:
        return None, []
    return token, keys


def _public_base_url():
    """Externally reachable base for signed destinations.

    QStash signs the exact destination URL, so it has to be the URL the outside
    world uses; behind Render's proxy request.url_root can be the internal one.
    """
    return (os.getenv("PUBLIC_API_BASE_URL") or request.url_root).rstrip("/")


def _qstash_publish(token, destination, payloads):
    """Publish one message per payload. Returns (published, errors).

    Deliveries are bounded by QStash flow control rather than fired at once.
    A whole-task run publishes one message per collected post; on this host
    that meant 20 jobs arriving together, and the free instance (512 MB, one
    gunicorn worker, 4 threads) was recycled mid-run - the jobs got 502, then
    retried against a service that was still booting. Flow control makes the
    queue hold the backlog so the instance never runs more than two jobs at a
    time, which is what one free instance can actually carry.
    """
    import urllib.error
    import urllib.request
    published, errors = 0, []
    for payload in payloads:
        req = urllib.request.Request(f"{_qstash_publish_url()}/{destination}",
                                     data=json.dumps(payload).encode(), method="POST")
        req.add_header("Authorization", f"Bearer {token}")
        req.add_header("Content-Type", "application/json")
        req.add_header("Upstash-Retries", "5")
        req.add_header("Upstash-Flow-Control-Key", "vanta-verification")
        req.add_header("Upstash-Flow-Control-Value", "parallelism=2")
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                resp.read()
            published += 1
        except (OSError, ValueError) as exc:
            logger.error(f"QStash publish failed: {exc}", exc_info=True)
            errors.append("publish failed")
    return published, errors


def _b64_normalize(value):
    """One form for base64 digests: no padding, url-safe alphabet.

    QStash sends the body digest padded base64url; producing the comparison
    value any other way (standard alphabet, no padding) would reject a valid
    signature, so normalise both sides rather than enumerate variants.
    """
    return str(value or "").strip().replace("+", "-").replace("/", "_").rstrip("=")


def _qstash_signature_ok(raw_body, signature, destination):
    """Verify Upstash-Signature: an HS256 JWT binding the body hash to the URL.

    Returns (ok, reason) so a rejection can be logged; the reason is a short
    code, never key material.
    """
    import jwt
    _, keys = _qstash_config()
    if not keys:
        return False, "not-configured"
    if not signature:
        return False, "missing"
    expected = _b64_normalize(base64.urlsafe_b64encode(hashlib.sha256(raw_body).digest()).decode())
    decoded = False
    for key in keys:
        try:
            claims = jwt.decode(signature, key, algorithms=["HS256"],
                                options={"verify_aud": False}, leeway=5)
        except jwt.InvalidTokenError:
            continue
        decoded = True
        if _b64_normalize(claims.get("body")) != expected:
            continue
        sub = str(claims.get("sub") or "").rstrip("/")
        if sub and destination and sub != destination.rstrip("/"):
            continue
        return True, "ok"
    return False, ("body" if decoded else "decode")


@api_bp.route("/verification/job", methods=["POST"])
def verification_job():
    """QStash destination: verify one post's claims, server to server.

    No user JWT here -- the signature is the credential, so this must never
    read or return per-user data. One post per delivery keeps the request
    inside gunicorn's 300s timeout; a QStash retry resumes because claims that
    already have Layers 4 and 7 are skipped.
    """
    raw = request.get_data() or b""
    destination = _public_base_url() + "/api/verification/job"
    sig_ok, sig_reason = _qstash_signature_ok(
        raw, request.headers.get("Upstash-Signature", ""), destination)
    if not sig_ok:
        # The reason stays in the log: telling the caller which part failed
        # would help someone probing the endpoint.
        logger.warning(f"QStash job rejected ({sig_reason}) for {destination}")
        return jsonify({"error": "Invalid or missing Upstash-Signature"}), 401
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        return jsonify({"error": "Body must be JSON"}), 400
    post_id = data.get("post_id")
    if not post_id:
        return jsonify({"error": "post_id is required"}), 400

    from app.core.tasks import run_verification_for_posts
    try:
        summaries = run_verification_for_posts([post_id], int(data.get("max_claims", 20)))
    except Exception as exc:
        # 500 is deliberate: QStash retries it, and the retry picks up where
        # this attempt stopped because completed claims are skipped.
        logger.error(f"QStash verification job failed for post {post_id}: {exc}", exc_info=True)
        return jsonify({"error": "Verification job failed"}), 500
    return jsonify({"post_id": post_id, "claims_processed": len(summaries)}), 200


def _verification_worker(flask_app, post_ids, max_claims):
    """Background-thread body: same loop the Celery task runs."""
    with flask_app.app_context():
        try:
            from app.core.tasks import run_verification_for_posts
            summaries = run_verification_for_posts(post_ids, max_claims)
            logger.info(f"Verification finished: {len(post_ids)} post(s), {len(summaries)} claim(s)")
        except Exception as exc:
            logger.error(f"Verification worker failed: {exc}", exc_info=True)


def _dispatch_verification(post_ids, max_claims):
    """Hand layers 3-7 to a worker instead of the request that asked for them.

    Four layers per claim at tens of seconds each does not fit a request; the
    caller gets the mode back and polls /verification/results. Preference order:
    QStash (survives restarts, no extra process), Celery (needs a live worker),
    then a thread in this process (works, but dies with it).
    """
    token, _ = _qstash_config()
    if token:
        destination = _public_base_url() + "/api/verification/job"
        published, errors = _qstash_publish(
            token, destination,
            [{"post_id": pid, "max_claims": max_claims} for pid in post_ids],
        )
        if published:
            result = {"mode": "qstash", "queued": published, "destination": destination}
            if errors:
                result["publish_errors"] = errors
            return result
        logger.error(f"QStash publish failed for all {len(post_ids)} job(s): {errors}")

    if os.getenv("FORCE_CELERY", "").lower() == "true" and os.getenv("REDIS_URL"):
        try:
            from app.core.tasks import run_verification_task
            job = run_verification_task.delay(post_ids, max_claims)
            return {"mode": "celery", "job_id": job.id}
        except Exception as exc:
            logger.error(f"Celery enqueue failed, using a thread: {exc}", exc_info=True)

    thread = threading.Thread(
        target=_verification_worker,
        args=(current_app._get_current_object(), post_ids, max_claims),
        daemon=True,
    )
    thread.start()
    return {"mode": "thread"}


def run_verification_pipeline_scoped(post_id=None, max_claims=None):
    from app.core.claim_extraction.extractor import ClaimExtractor
    from app.web.models.verification import SocialMediaPost, Claim
    extractor = ClaimExtractor()
    post = _own_post(post_id)
    if not post:
        return jsonify({"error": "Post not found"}), 404
    claims = extractor.extract_claims_from_post(post)
    if max_claims is not None:
        claims = claims[:max(0, int(max_claims))]
    summaries = []
    for claim in claims:
        summaries.append(_run_claim_pipeline(claim))
    return jsonify({"message": "Task verification complete", "post_id": post_id, "claims": len(claims), "summaries": summaries}), 200


@api_bp.route("/apify/health", methods=["GET"])
def apify_health():
    """Check Apify token validity without running an Actor (no cost)."""
    from app.core.scrape_client import get_apify_client
    return jsonify(get_apify_client().check_token())


@api_bp.route("/apify/run", methods=["POST"])
def apify_run():
    """Run an Apify Actor synchronously and return dataset items.
    Body: {"actor": "clockworks/tiktok-scraper", "input": {...}}  OR
          {"platform": "tiktok", "username": "xxx"}  (uses mapped actor)
    NOTE: this spends Apify credits per run."""
    data = request.get_json() or {}
    # Every run spends the operator's Apify balance. Cap calls per user the
    # same way analysis starts are capped, and allow only the actors this
    # app itself uses. An arbitrary-actor proxy would hand any signed-in
    # user a paid scraping budget with no limit.
    retry_after = throttle(f"apify:{_uid()}", 10, 600)
    if retry_after:
        return (jsonify({"error": "Too many Apify runs. Wait a moment."}),
                429, {"Retry-After": str(retry_after)})
    if data.get("actor") and not _actor_allowed(str(data["actor"])):
        return jsonify({"error": "Actor not allowed"}), 403
    from app.core.scrape_client import get_apify_client, ApifyError
    client = get_apify_client()
    if not client.is_configured:
        return jsonify({"error": "APIFY_API_TOKEN not configured", "configured": False}), 503
    try:
        if data.get("actor"):
            items = client.run_actor(data["actor"], data.get("input") or {})
            return jsonify({"actor": data["actor"], "count": len(items) if isinstance(items, list) else 0, "items": items})
        if data.get("platform") and data.get("username"):
            return jsonify(client.scrape_profile(data["platform"], data["username"], int(data.get("max_results", 20))))
        return jsonify({"error": "Provide {'actor','input'} or {'platform','username'}"}), 400
    except Exception as e:
        # Provider errors can carry account and request details. Log them,
        # answer with a plain message.
        logger.warning(f"Apify run failed for user {_uid()}: {e}")
        return jsonify({"error": "Apify run failed; see server log"}), 502


def _safe_download_name(raw, fallback):
    """Keep only filename-safe characters so a crafted profile id cannot
    break the Content-Disposition header."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", str(raw or ""))[:120].strip("._")
    return cleaned or fallback


def _actor_allowed(actor_id):
    """True when a requested Apify actor is one this app itself uses."""
    from app.core.scrape_client import APIFY_ACTORS
    allowed = set(APIFY_ACTORS.values())
    for platform in APIFY_ACTORS:
        env_actor = os.getenv(f"APIFY_ACTOR_{platform.upper()}")
        if env_actor:
            allowed.add(env_actor)
    return bool(actor_id) and str(actor_id) in allowed


_SUPPORTED_PLATFORMS = {
    "twitter", "instagram", "tiktok", "youtube", "linkedin", "facebook",
    "reddit", "pinterest", "snapchat", "threads", "bluesky", "twitch",
    "kick", "github", "linktree", "komi", "pillar", "linkbio", "google",
    "tiktok_shop", "amazon_shop",
    # Common aliases the collectors already accept.
    "x", "fb", "ig", "yt",
}


# ---------------------------------------------------------------------------
# Enterprise teams
# ---------------------------------------------------------------------------
# Every handler resolves membership for the signed-in user first; a non-member
# always gets 404 (existence never leaks). Writes that mutate a task (retry,
# cancel, delete) stay owner-only in their handlers; sharing is read access.

def _team_membership(team_id):
    return TeamMember.query.filter_by(team_id=team_id, user_id=_uid()).first()


def _team_or_none(team_id):
    team = Team.query.get(team_id)
    if team is None or _team_membership(team_id) is None:
        return None, None
    return team, _team_membership(team_id)


@api_bp.route("/enterprise/teams", methods=["GET", "POST"])
def enterprise_teams():
    if request.method == "POST":
        data = request.get_json() or {}
        name = str(data.get("name") or "").strip()[:100]
        if not name:
            return jsonify({"error": "Team name is required"}), 400
        team = Team(name=name, description=str(data.get("description") or "").strip() or None,
                    created_by=_uid())
        db.session.add(team); db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=_uid(), role="owner"))
        db.session.commit()
        return jsonify({"team": team.to_dict(), "role": "owner"}), 201
    mine = (Team.query.join(TeamMember, TeamMember.team_id == Team.id)
            .filter(TeamMember.user_id == _uid()).order_by(Team.id.desc()).all())
    out = []
    for team in mine:
        entry = team.to_dict()
        entry["role"] = _team_membership(team.id).role
        entry["member_count"] = TeamMember.query.filter_by(team_id=team.id).count()
        out.append(entry)
    return jsonify({"teams": out})


@api_bp.route("/enterprise/teams/<int:team_id>", methods=["GET"])
def enterprise_get_team(team_id):
    team, membership = _team_or_none(team_id)
    if team is None:
        return jsonify({"error": "Team not found"}), 404
    members = TeamMember.query.filter_by(team_id=team.id).all()
    tasks = (Task.query.join(TeamTask, TeamTask.task_id == Task.id)
             .filter(TeamTask.team_id == team.id).order_by(Task.id.desc()).all())
    return jsonify({
        "team": team.to_dict(), "my_role": membership.role,
        "members": [dict(m.to_dict(), email=(User.query.filter_by(id=m.user_id).first().email
                                             if User.query.filter_by(id=m.user_id).first() else None))
                    for m in members],
        "tasks": [task.to_dict() for task in tasks],
    })


@api_bp.route("/enterprise/teams/<int:team_id>/invitations", methods=["POST"])
def enterprise_invite(team_id):
    team, membership = _team_or_none(team_id)
    if team is None:
        return jsonify({"error": "Team not found"}), 404
    if membership.role not in ("owner", "admin"):
        return jsonify({"error": "Only the team owner or an admin can invite members"}), 403
    data = request.get_json() or {}
    email = str(data.get("email") or "").strip().lower()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return jsonify({"error": "Valid email is required"}), 400
    role = str(data.get("role") or "member").strip().lower()
    if role not in ("admin", "member"):
        return jsonify({"error": "role must be 'admin' or 'member'"}), 400
    from datetime import timedelta as _td
    import secrets as _secrets
    raw = _secrets.token_urlsafe(32)
    from ..auth import EmailNotConfigured, EmailDeliveryError, send_team_invitation_email
    inv = TeamInvitation(team_id=team.id, email=email, role=role,
                         token_hash=hashlib.sha256(raw.encode()).hexdigest(),
                         invited_by=_uid(), expires_at=datetime.utcnow() + _td(days=7))
    db.session.add(inv); db.session.commit()
    base = (os.getenv("FRONTEND_URL") or request.host_url).rstrip("/")
    try:
        send_team_invitation_email(email, f"{base}/teams?accept={raw}", team.name)
    except EmailNotConfigured as e:
        db.session.delete(inv); db.session.commit()
        return jsonify({"error": str(e)}), 503
    except Exception:
        db.session.delete(inv); db.session.commit()
        logger.warning("Team invitation email failed for team %s", team.id, exc_info=True)
        return jsonify({"error": "The email provider rejected the message. Try again later."}), 502
    return jsonify({"message": f"Invitation sent to {email}", "expires_at": inv.expires_at.isoformat()}), 201


@api_bp.route("/enterprise/invitations/accept", methods=["POST"])
def enterprise_accept_invitation():
    data = request.get_json() or {}
    raw = str(data.get("token") or "").strip()
    if not raw:
        return jsonify({"error": "token is required"}), 400
    inv = TeamInvitation.query.filter_by(
        token_hash=hashlib.sha256(raw.encode()).hexdigest()).first()
    if inv is None or inv.accepted_at is not None or inv.expires_at < datetime.utcnow():
        return jsonify({"error": "This invitation is invalid, expired, or already used"}), 400
    me = User.query.filter_by(id=_uid()).first()
    if me is None or (me.email or "").lower() != inv.email:
        return jsonify({"error": "This invitation was sent to a different email address"}), 403
    existing = TeamMember.query.filter_by(team_id=inv.team_id, user_id=_uid()).first()
    if existing is None:
        db.session.add(TeamMember(team_id=inv.team_id, user_id=_uid(), role=inv.role))
    inv.accepted_at = datetime.utcnow()
    db.session.commit()
    return jsonify({"message": "Invitation accepted", "team_id": inv.team_id})


@api_bp.route("/enterprise/teams/<int:team_id>/members/<int:user_id>", methods=["DELETE"])
def enterprise_remove_member(team_id, user_id):
    team, membership = _team_or_none(team_id)
    if team is None:
        return jsonify({"error": "Team not found"}), 404
    if membership.role not in ("owner", "admin"):
        return jsonify({"error": "Only the team owner or an admin can remove members"}), 403
    target = TeamMember.query.filter_by(team_id=team.id, user_id=user_id).first()
    if target is None:
        return jsonify({"error": "Member not found"}), 404
    if target.role == "owner":
        return jsonify({"error": "The team owner cannot be removed"}), 400
    if target.role == "admin" and membership.role != "owner":
        return jsonify({"error": "Only the team owner can remove an admin"}), 403
    db.session.delete(target); db.session.commit()
    return jsonify({"message": "Member removed"})


@api_bp.route("/enterprise/teams/<int:team_id>/tasks", methods=["POST"])
def enterprise_share_task(team_id):
    team, membership = _team_or_none(team_id)
    if team is None:
        return jsonify({"error": "Team not found"}), 404
    data = request.get_json() or {}
    try:
        task_id = int(data.get("task_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "task_id is required"}), 400
    task = Task.query.get(task_id)
    if task is None or task.user_id != _uid():
        return jsonify({"error": "Task not found"}), 404  # only your own runs can be shared
    link = TeamTask.query.filter_by(team_id=team.id, task_id=task.id).first()
    if link is None:
        db.session.add(TeamTask(team_id=team.id, task_id=task.id, shared_by=_uid()))
        db.session.commit()
    return jsonify({"message": "Task shared with team", "task_id": task.id}), 201


@api_bp.route("/platforms", methods=["GET"])
def list_platforms():
    """List all supported social media platforms"""
    # All platforms supported by ScrapeCreators (except Truth Social)
    platforms = [
        {"id": "twitter", "name": "Twitter/X", "category": "social"},
        {"id": "instagram", "name": "Instagram", "category": "social"},
        {"id": "tiktok", "name": "TikTok", "category": "social"},
        {"id": "youtube", "name": "YouTube", "category": "video"},
        {"id": "linkedin", "name": "LinkedIn", "category": "professional"},
        {"id": "facebook", "name": "Facebook", "category": "social"},
        {"id": "reddit", "name": "Reddit", "category": "social"},
        {"id": "pinterest", "name": "Pinterest", "category": "social"},
        {"id": "snapchat", "name": "Snapchat", "category": "social"},
        {"id": "threads", "name": "Threads", "category": "social"},
        {"id": "bluesky", "name": "Bluesky", "category": "social"},
        {"id": "twitch", "name": "Twitch", "category": "streaming"},
        {"id": "kick", "name": "Kick", "category": "streaming"},
        {"id": "github", "name": "GitHub", "category": "developer"},
        {"id": "linktree", "name": "Linktree", "category": "links"},
        {"id": "komi", "name": "Komi", "category": "links"},
        {"id": "pillar", "name": "Pillar", "category": "links"},
        {"id": "linkbio", "name": "Linkbio", "category": "links"},
        {"id": "google", "name": "Google", "category": "search"},
        {"id": "tiktok_shop", "name": "TikTok Shop", "category": "commerce"},
        {"id": "amazon_shop", "name": "Amazon Shop", "category": "commerce"},
    ]
    
    return jsonify({
        "platforms": platforms,
        "total": len(platforms),
        "categories": list(set(p["category"] for p in platforms))
    })
