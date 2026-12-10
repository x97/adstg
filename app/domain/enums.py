from __future__ import annotations

from enum import StrEnum


class ChannelStatus(StrEnum):
    CONNECTED = "connected"
    PERMISSION_MISSING = "permission_missing"
    PAUSED = "paused"
    REMOVED = "removed"
    BLOCKED = "blocked"
    UNKNOWN = "unknown"


class TopicStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    ARCHIVED = "archived"


class VersionStatus(StrEnum):
    DRAFT = "draft"
    GENERATING = "generating"
    REVIEW = "review"
    READY = "ready"
    ACTIVE = "active"
    ARCHIVED = "archived"


class ReviewMode(StrEnum):
    AUTO = "auto"
    MANUAL = "manual"


class ItemStatus(StrEnum):
    DRAFT = "draft"
    QUEUED = "queued"
    GENERATING = "generating"
    PENDING_REVIEW = "pending_review"
    APPROVED = "approved"
    DISABLED = "disabled"
    QUARANTINED = "quarantined"
    FAILED = "failed"
    ARCHIVED = "archived"


class ImageSourceType(StrEnum):
    AI = "ai"
    STOCK = "stock"
    TEMPLATE = "template"
    UPLOAD = "upload"


class ImageStatus(StrEnum):
    PENDING = "pending"
    FETCHING = "fetching"
    READY = "ready"
    FAILED = "failed"
    QUARANTINED = "quarantined"


class FrequencyType(StrEnum):
    INTERVAL_DAYS = "interval_days"
    WEEKLY = "weekly"
    MONTHLY = "monthly"


class CampaignStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    PAUSED = "paused"
    BLOCKED = "blocked"
    ARCHIVED = "archived"


class PlanStatus(StrEnum):
    PLANNED = "planned"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    MISSED = "missed"
    UNKNOWN = "unknown"
    SKIPPED = "skipped"


class DeliveryStatus(StrEnum):
    SENT = "sent"
    FAILED = "failed"


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    BLOCKED = "blocked"


class AdminRole(StrEnum):
    SUPER_ADMIN = "super_admin"
    ADMIN = "admin"


class CloneStatus(StrEnum):
    RUNNING = "running"
    STOPPED = "stopped"
    CONFLICT = "conflict"
    INVALID = "invalid"
