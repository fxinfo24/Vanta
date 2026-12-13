"""
Database models for the web application
"""

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.orm import deferred
from datetime import datetime
import enum

# Initialize SQLAlchemy - will be initialized by the Flask app
db = SQLAlchemy()


class TaskStatus(enum.Enum):
    """Enum for task status values"""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class Task(db.Model):
    """Analysis task model"""

    id = db.Column(db.Integer, primary_key=True)
    # Owner of this analysis. Nullable so pre-auth rows remain readable;
    # all new tasks are stamped with the authenticated user's id and every
    # query is scoped to it (see routes/api.py). The foreign key stops an
    # orphan owner id ever being stored (migration c9d8e7f6a5b4).
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', name='fk_task_user_id'), nullable=True, index=True)
    platform = db.Column(db.String(50), nullable=False)
    profile_id = db.Column(db.String(255), nullable=False)
    status = db.Column(db.Enum(TaskStatus), default=TaskStatus.PENDING)
    progress = db.Column(db.Integer, default=0)
    message = db.Column(db.String(255))
    result_path = db.Column(db.String(255))
    result_data = deferred(db.Column(db.JSON, nullable=True))
    has_result = db.Column(db.Boolean, nullable=False, default=False, server_default='false')
    error = db.Column(db.Text)
    duration = db.Column(db.Float)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(
        db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )
    started_at = db.Column(db.DateTime)
    completed_at = db.Column(db.DateTime)

    def __init__(self, platform: str, profile_id: str, status=None, **kwargs):
        """Initialize a new task"""
        self.platform = platform.lower()
        self.profile_id = profile_id
        # Accept status= for tests/fixtures; coerce str -> TaskStatus
        if status is not None:
            self.status = status if isinstance(status, TaskStatus) else TaskStatus(str(status).lower())
        else:
            self.status = TaskStatus.PENDING
        self.progress = kwargs.pop('progress', 0)
        for k, v in kwargs.items():
            setattr(self, k, v)

    def start(self):
        """Mark task as started"""
        self.status = TaskStatus.PROCESSING
        self.started_at = datetime.utcnow()
        self.message = "Analysis in progress..."
        db.session.commit()

    def update_progress(self, progress: int, message: str = None):
        """Update task progress"""
        self.progress = min(max(progress, 0), 100)
        if message:
            self.message = message
        db.session.commit()

    def complete(self, result_path: str = None, result_data=None):
        """Mark task as completed"""
        self.status = TaskStatus.COMPLETED
        self.progress = 100
        self.completed_at = datetime.utcnow()
        self.message = "Analysis completed successfully"

        if result_path:
            self.result_path = result_path

        if result_data is not None:
            self.result_data = result_data
            self.has_result = True

        if self.started_at:
            self.duration = (self.completed_at - self.started_at).total_seconds()

        db.session.commit()

    def fail(self, error: str):
        """Mark task as failed"""
        self.status = TaskStatus.FAILED
        self.error = error
        self.message = f"Analysis failed: {error}"
        self.completed_at = datetime.utcnow()

        if self.started_at:
            self.duration = (self.completed_at - self.started_at).total_seconds()

        db.session.commit()

    def to_dict(self):
        """Convert task to dictionary"""
        return {
            "id": self.id,
            "platform": self.platform,
            "profile_id": self.profile_id,
            "status": self.status.value,
            "progress": self.progress,
            "message": self.message,
            "error": self.error,
            "duration": self.duration,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": (
                self.completed_at.isoformat() if self.completed_at else None
            ),
        }

    def __repr__(self):
        return f"<Task {self.id}: {self.platform}/{self.profile_id} - {self.status}>"

# ---------------------------------------------------------------------------
# Enterprise teams (built for real on the live `task` table).
# The archived archive/enterprise/team_management.py pointed its sharing rows
# at a legacy `analyses` table that the live app never uses, and ran on its
# own engine. These models use this app's `db`, and a share attaches a real
# Task row to a team. Roles: owner (creator), admin, member. Only owner/admin
# may invite or remove members; the team owner can never be removed.
# ---------------------------------------------------------------------------
class Team(db.Model):
    __tablename__ = "teams"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    description = db.Column(db.Text, nullable=True)
    created_by = db.Column(db.Integer, db.ForeignKey('users.id', name='fk_team_created_by'), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    def to_dict(self):
        return {"id": self.id, "name": self.name, "description": self.description,
                "created_by": self.created_by,
                "created_at": self.created_at.isoformat() if self.created_at else None}


class TeamMember(db.Model):
    __tablename__ = "team_members"
    __table_args__ = (db.UniqueConstraint('team_id', 'user_id', name='uq_team_member'),)
    id = db.Column(db.Integer, primary_key=True)
    team_id = db.Column(db.Integer, db.ForeignKey('teams.id', name='fk_member_team'), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', name='fk_member_user'), nullable=False, index=True)
    role = db.Column(db.String(20), nullable=False, default='member')  # owner | admin | member
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    def to_dict(self):
        return {"team_id": self.team_id, "user_id": self.user_id, "role": self.role,
                "created_at": self.created_at.isoformat() if self.created_at else None}


class TeamInvitation(db.Model):
    """Invite by email. Only a SHA-256 hash of the token is stored (same rule
    as password resets); the raw token travels only in the emailed link."""
    __tablename__ = "team_invitations"
    id = db.Column(db.Integer, primary_key=True)
    team_id = db.Column(db.Integer, db.ForeignKey('teams.id', name='fk_invite_team'), nullable=False, index=True)
    email = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default='member')
    token_hash = db.Column(db.String(64), unique=True, nullable=False, index=True)
    invited_by = db.Column(db.Integer, db.ForeignKey('users.id', name='fk_invite_by'), nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)
    accepted_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class TeamTask(db.Model):
    """A live Task shared with a team. The task keeps its owner; members of
    the team can read it through the same scoped /tasks endpoints."""
    __tablename__ = "team_tasks"
    __table_args__ = (db.UniqueConstraint('team_id', 'task_id', name='uq_team_task'),)
    id = db.Column(db.Integer, primary_key=True)
    team_id = db.Column(db.Integer, db.ForeignKey('teams.id', name='fk_teamtask_team'), nullable=False, index=True)
    task_id = db.Column(db.Integer, db.ForeignKey('task.id', name='fk_teamtask_task'), nullable=False, index=True)
    shared_by = db.Column(db.Integer, db.ForeignKey('users.id', name='fk_teamtask_by'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


# Import other models to ensure they are registered
from .user import User, UserSettings, PasswordResetToken  # noqa: E402,F401
from .dossier import DossierSnapshot, CrossPlatformProfile
from .verification import SocialMediaPost, Claim, VerificationResult, Platform, MediaType, LanguageCode, ClaimType, VerificationStatus
