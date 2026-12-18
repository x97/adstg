"""Multi-account orchestration for the channel tool.

Each Telegram account keeps its own ``ChannelToolService`` instance (client,
session file, lock, login state, dialog cache).  ``AccountManager`` connects
them, aggregates account status, syncs per-account channel observations into
SQLite, and routes create/edit/transfer operations to the right account.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import suppress
from typing import Any

import structlog

from app.channel_tool.bot_api import BotApiService
from app.channel_tool.botfather import (
    BotFatherService,
    validate_description_picture,
)
from app.channel_tool.secrets import SecretBox
from app.channel_tool.service import (
    MAX_PHOTO_BYTES,
    ChannelToolService,
    ToolError,
    _image_media_type,
    delete_session_files,
    list_session_names,
    normalize_channel_username,
    normalize_phone,
    session_dir,
    session_path,
    translate_exception,
    validate_session_name,
)
from app.channel_tool.store import ChannelStore, DuplicateAccountError
from app.config import Settings

logger = structlog.get_logger(__name__)

_POSTS_READ_TIMEOUT = 40.0
_THUMB_READ_TIMEOUT = 30.0
_READ_PERMISSION_CODES = frozenset(
    {
        "CHANNEL_PRIVATE",
        "CHANNEL_NOT_FOUND",
        "NOT_A_CHANNEL",
        "CHANNEL_INVALID",
        "ADMIN_REQUIRED",
    }
)


def _channel_read_error(errors: list[ToolError]) -> ToolError:
    for error in errors:
        if error.code in _READ_PERMISSION_CODES:
            return error
    if errors:
        return errors[-1]
    return ToolError(
        "POSTS_UNAVAILABLE", "无法读取频道帖子，请稍后重试", status=502
    )


try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None  # type: ignore[assignment]


class AccountManager:
    """Owns all per-account services and the local metadata store."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        cipher = SecretBox.from_settings(settings)
        if settings.channel_tool_require_secure_transport and cipher is None:
            raise ValueError("配置 TOKEN_ENCRYPTION_KEY 后才能启动生产服务")
        self._store = ChannelStore(
            settings.channel_tool_db_path,
            cipher=cipher,
        )
        self._bot_api = BotApiService(settings)
        self._botfather = BotFatherService()
        self._services: dict[str, ChannelToolService] = {}
        self._mutation_lock = asyncio.Lock()
        self._sync_semaphore = asyncio.Semaphore(
            settings.channel_tool_sync_concurrency
        )
        self._connect_task: asyncio.Task[None] | None = None
        self._errors: dict[str, str] = {}
        self._expired: set[str] = set()
        self._cooldowns: dict[str, float] = {}
        self._connecting: set[str] = set()
        self._missing_credentials: set[str] = set()
        self._instance_handle: Any = None
        self._started = False

    # ---- lifecycle -------------------------------------------------------

    async def initialize(self) -> None:
        if self._started:
            return
        await self._store.init()
        self._acquire_instance_lock()
        await self._cleanup_legacy_sessions()
        await self._discover()
        self._started = True

    async def _cleanup_legacy_sessions(self) -> None:
        """Remove orphaned legacy .session files left by failed old logins.

        Sessions already migrated to the database win; a legacy file is kept
        only for an active account that still has API credentials, so a later
        connect can migrate it.  Inactive/incomplete accounts cannot use a
        session, so their files are removed.
        """
        db_sessions = set(await self._store.list_session_names())
        for name in list_session_names(self._settings):
            if name in db_sessions:
                delete_session_files(self._settings, name)
                continue
            account = await self._store.get_account(name)
            usable = bool(
                account
                and account.get("is_active")
                and account.get("api_id")
                and account.get("api_hash")
                # No Telegram user id means the login never completed; any
                # legacy file is an orphan from a failed attempt.
                and account.get("tg_user_id")
            )
            if not usable:
                delete_session_files(self._settings, name)
                logger.info(
                    "channel_tool_removed_orphan_session_file",
                    session=name,
                )

    async def start(self) -> None:
        if not self._settings.channel_tool_auto_connect:
            return
        if self._connect_task is None or self._connect_task.done():
            self._connect_task = asyncio.create_task(self._auto_connect())

    async def shutdown(self) -> None:
        task = self._connect_task
        self._connect_task = None
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
        for service in list(self._services.values()):
            with suppress(Exception):
                await service.disconnect(delete_session=False)
        self._services.clear()
        with suppress(Exception):
            await self._store.close()
        self._release_instance_lock()

    def _acquire_instance_lock(self) -> None:
        if fcntl is None:
            return
        path = session_dir(self._settings) / "instance.lock"
        handle = path.open("a+")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            handle.close()
            raise RuntimeError(
                "另一个 Telegram 频道工具进程正在使用同一会话目录，请先停止它"
            ) from exc
        with suppress(OSError):
            path.chmod(0o600)
        self._instance_handle = handle

    def _release_instance_lock(self) -> None:
        handle = self._instance_handle
        self._instance_handle = None
        if handle is None:
            return
        if fcntl is not None:
            with suppress(Exception):
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        with suppress(Exception):
            handle.close()

    async def _discover(self) -> None:
        saved = set(list_session_names(self._settings))
        saved.update(await self._store.list_session_names())
        accounts = await self._store.list_accounts(active_only=True)
        names = saved | {str(item["session_name"]) for item in accounts}
        for name in names:
            try:
                self.get_or_create(name)
            except ToolError:
                logger.warning("channel_tool_skip_invalid_session", session=name)

    async def _auto_connect(self) -> None:
        db_sessions = set(await self._store.list_session_names())
        names = [
            name
            for name in list(self._services)
            if session_path(self._settings, name).exists() or name in db_sessions
        ]
        await asyncio.gather(*(self._auto_connect_one(name) for name in names))

    async def _auto_connect_one(self, name: str) -> None:
        async with self._sync_semaphore:
            self._connecting.add(name)
            try:
                service = self.get_or_create(name)
                if not await self._configure_service(
                    name, service, required=False
                ):
                    return
                await self.connect(name)
            except Exception as exc:
                self._errors[name] = self._error_text(exc)
                if isinstance(exc, ToolError) and exc.code == "SESSION_EXPIRED":
                    self._expired.add(name)
                logger.warning(
                    "channel_tool_auto_connect_failed",
                    session=name,
                    error_type=type(exc).__name__,
                )
            finally:
                self._connecting.discard(name)

    # ---- accounts --------------------------------------------------------

    def get_or_create(self, session_name: str) -> ChannelToolService:
        name = validate_session_name(session_name)
        service = self._services.get(name)
        if service is None:
            service = ChannelToolService(self._settings, self._store)
            self._services[name] = service
        return service

    @property
    def store(self) -> ChannelStore:
        """Shared SQLite store, used by integrations such as Telegram Ads."""
        return self._store

    def _service_or_none(self, name: str) -> ChannelToolService | None:
        return self._services.get(name)

    def _error_text(self, exc: Exception) -> str:
        if isinstance(exc, ToolError):
            return exc.message
        return translate_exception(exc).message

    async def _configure_service(
        self,
        name: str,
        service: ChannelToolService,
        *,
        required: bool = True,
    ) -> bool:
        checker = getattr(service, "has_credentials", None)
        if checker is None:
            # Test doubles / older services do not track credentials.
            return True
        if checker():
            self._missing_credentials.discard(name)
            return True
        account = await self._store.get_account(name)
        setter = getattr(service, "set_credentials", None)
        if (
            account is not None
            and account.get("api_id")
            and account.get("api_hash")
            and callable(setter)
        ):
            setter(int(account["api_id"]), str(account["api_hash"]))
            self._missing_credentials.discard(name)
            return True
        self._missing_credentials.add(name)
        if required:
            raise ToolError(
                "API_CREDENTIALS_REQUIRED",
                f"账号 {name} 缺少 API ID / API Hash，请重新登录并填写",
                status=400,
            )
        return False

    def _cooldown_seconds(self, name: str) -> int:
        until = self._cooldowns.get(name)
        if until is None:
            return 0
        remaining = int(round(until - time.time()))
        if remaining <= 0:
            self._cooldowns.pop(name, None)
            return 0
        return remaining

    async def account_statuses(self) -> dict[str, Any]:
        db_accounts = {
            str(item["session_name"]): item
            for item in await self._store.list_accounts(active_only=True)
        }
        saved = set(list_session_names(self._settings))
        saved.update(await self._store.list_session_names())
        for name in saved:
            self.get_or_create(name)
        for name in db_accounts:
            self.get_or_create(name)

        names = saved | set(db_accounts) | set(self._services)
        accounts: list[dict[str, Any]] = []
        for name in sorted(names):
            service = self._services.get(name)
            telegram: dict[str, Any] = {
                "status": "disconnected",
                "session_name": None,
                "account": None,
                "has_2fa": None,
                "phone_masked": None,
            }
            if service is not None:
                try:
                    telegram = service.status()["telegram"]
                except Exception as exc:
                    self._errors[name] = self._error_text(exc)
            raw_status = str(telegram.get("status") or "disconnected")
            db = db_accounts.get(name)
            account = telegram.get("account") if raw_status == "authorized" else None
            has_credentials = bool(
                (db or {}).get("api_id") and (db or {}).get("api_hash")
            )
            checker = getattr(service, "has_credentials", None) if service else None
            if callable(checker) and checker():
                has_credentials = True

            if raw_status in {"authorized", "awaiting_code", "awaiting_password"}:
                status = raw_status
            elif name in self._connecting:
                status = "connecting"
            elif name in self._missing_credentials:
                status = "missing_credentials"
            elif name in self._expired:
                status = "expired"
            elif name in self._errors:
                status = "error"
            elif name in saved:
                status = "saved" if has_credentials else "missing_credentials"
            elif name in db_accounts:
                status = "no_session" if has_credentials else "missing_credentials"
            else:
                status = "disconnected"
            if account:
                display_name = (
                    " ".join(
                        part
                        for part in (
                            account.get("first_name"),
                            account.get("last_name"),
                        )
                        if part
                    )
                    or (f"@{account['username']}" if account.get("username") else name)
                )
            elif db:
                display_name = str(db.get("display_name") or name)
            else:
                display_name = name

            item: dict[str, Any] = {
                "session_name": name,
                "status": status,
                "display_name": display_name,
                "account": account,
                "tg_user_id": (account or {}).get("id") or (db or {}).get("tg_user_id"),
                "username": (account or {}).get("username") or (db or {}).get("username"),
                "phone_masked": (account or {}).get("phone_masked")
                or (db or {}).get("phone_masked"),
                "has_2fa": telegram.get("has_2fa") if raw_status == "authorized" else None,
                "api_id": (db or {}).get("api_id"),
                "has_credentials": has_credentials,
                "is_active": bool(db["is_active"])
                if db
                else (
                    name in saved
                    or raw_status
                    in {"authorized", "awaiting_code", "awaiting_password"}
                ),
                "session_file": name in saved,
                "last_sync_at": (db or {}).get("last_sync_at"),
                "error": self._errors.get(name),
            }
            wait_seconds = self._cooldown_seconds(name)
            if wait_seconds:
                item["wait_seconds"] = wait_seconds
            accounts.append(item)

        return {
            "accounts": accounts,
            "saved_sessions": sorted(saved),
        }

    async def send_code(
        self,
        session_name: str,
        phone: str,
        api_id: int | None = None,
        api_hash: str | None = None,
    ) -> dict[str, Any]:
        name = validate_session_name(session_name)
        clean_phone = normalize_phone(phone)
        account = await self._store.get_account(name)
        effective_id = api_id if api_id is not None else (account or {}).get("api_id")
        effective_hash = (api_hash or "").strip() or (
            (account or {}).get("api_hash") or ""
        ).strip()
        if not effective_id or not effective_hash:
            raise ToolError(
                "API_CREDENTIALS_REQUIRED",
                "请填写该账号的 API ID / API Hash（从 my.telegram.org 获取）",
                status=400,
            )
        service = self.get_or_create(name)
        setter = getattr(service, "set_credentials", None)
        if callable(setter):
            setter(int(effective_id), effective_hash)
        await self._store.upsert_login_account(
            name,
            phone_number=clean_phone,
            api_id=int(effective_id),
            api_hash=effective_hash,
        )
        await service.send_code(clean_phone, name)
        self._errors.pop(name, None)
        self._expired.discard(name)
        self._missing_credentials.discard(name)
        return await self.account_statuses()

    async def verify_code(self, session_name: str, code: str) -> dict[str, Any]:
        name = validate_session_name(session_name)
        service = self._service_or_none(name)
        if service is None:
            raise ToolError("INVALID_STATE", "当前没有待验证的账号登录", status=409)
        status = await service.verify_code(code)
        persisted = await self._register(name, service)
        if status["telegram"]["status"] == "authorized" and persisted:
            self._errors.pop(name, None)
            self._expired.discard(name)
        return await self.account_statuses()

    async def verify_password(
        self, session_name: str, password: str
    ) -> dict[str, Any]:
        name = validate_session_name(session_name)
        service = self._service_or_none(name)
        if service is None:
            raise ToolError("INVALID_STATE", "当前没有待验证的账号登录", status=409)
        status = await service.verify_password(password)
        persisted = await self._register(name, service)
        if status["telegram"]["status"] == "authorized" and persisted:
            self._errors.pop(name, None)
            self._expired.discard(name)
        return await self.account_statuses()

    async def _register(
        self, name: str, service: ChannelToolService
    ) -> bool:
        telegram = service.status()["telegram"]
        account = telegram.get("account")
        if telegram.get("status") != "authorized" or not account:
            return False
        existing = await self._store.get_account_by_tg_user_id(int(account["id"]))
        if existing is not None and str(existing["session_name"]) != name:
            with suppress(Exception):
                await service.disconnect(delete_session=True)
            self._services.pop(name, None)
            message = f"该 Telegram 账号已由会话 {existing['session_name']} 管理"
            self._errors[name] = message
            raise ToolError("DUPLICATE_ACCOUNT", message, status=409)
        try:
            await self._store.upsert_account(name, account, touch_login=True)
        except DuplicateAccountError as exc:
            with suppress(Exception):
                await service.disconnect(delete_session=True)
            self._services.pop(name, None)
            self._errors[name] = str(exc)
            raise ToolError("DUPLICATE_ACCOUNT", str(exc), status=409) from exc
        except Exception as exc:
            logger.warning(
                "channel_tool_account_persist_failed",
                session=name,
                error_type=type(exc).__name__,
            )
            self._errors[name] = "账号已登录，但本地账号记录失败；请稍后同步"
            return False
        self._errors.pop(name, None)
        self._expired.discard(name)
        return True

    async def connect(self, session_name: str) -> dict[str, Any]:
        name = validate_session_name(session_name)
        service = self.get_or_create(name)
        try:
            await self._configure_service(name, service)
            await service.connect_saved(name)
        except ToolError as exc:
            if exc.code == "SESSION_EXPIRED":
                self._expired.add(name)
            if exc.code == "API_CREDENTIALS_REQUIRED":
                self._missing_credentials.add(name)
            self._errors[name] = exc.message
            raise
        except Exception as exc:
            self._errors[name] = self._error_text(exc)
            raise
        persisted = await self._register(name, service)
        if persisted:
            self._errors.pop(name, None)
            self._expired.discard(name)
            self._missing_credentials.discard(name)
        return await self.account_statuses()

    async def disconnect(
        self,
        session_name: str,
        *,
        delete_session: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        name = validate_session_name(session_name)
        if delete_session and not force:
            owned = await self._store.owned_channel_count(name)
            if owned:
                raise ToolError(
                    "ACCOUNT_OWNS_CHANNELS",
                    f"该账号仍是 {owned} 个频道的所有者；请先转让，或使用 force 强制移除",
                    status=409,
                )
        service = self._services.get(name) or self.get_or_create(name)
        await service.disconnect(delete_session=delete_session)
        if delete_session:
            await self._store.set_account_inactive(name)
            self._services.pop(name, None)
        self._errors.pop(name, None)
        self._expired.discard(name)
        self._missing_credentials.discard(name)
        self._cooldowns.pop(name, None)
        return await self.account_statuses()

    # ---- sync / channels --------------------------------------------------

    async def sync_all(self) -> dict[str, Any]:
        async with self._mutation_lock:
            authorized: list[tuple[str, ChannelToolService]] = []
            for name, service in self._services.items():
                try:
                    telegram = service.status()["telegram"]
                except Exception:
                    continue
                if telegram.get("status") == "authorized":
                    authorized.append((name, service))

            async def observe(
                name: str, service: ChannelToolService
            ) -> tuple[str, Any]:
                async with self._sync_semaphore:
                    try:
                        snapshotter = getattr(
                            service, "sync_channel_snapshots", None
                        )
                        if callable(snapshotter):
                            channels = await snapshotter(force=True)
                        else:
                            channels = await service.list_channels(force=True)
                        telegram = service.status()["telegram"]
                        account = telegram.get("account")
                        if not account:
                            return name, None
                        return name, {
                            "session_name": name,
                            "account": account,
                            "channels": channels,
                        }
                    except Exception as exc:
                        return name, exc

            results = await asyncio.gather(
                *(observe(name, service) for name, service in authorized)
            )
            observations: list[dict[str, Any]] = []
            errors: dict[str, str] = {}
            for name, result in results:
                if isinstance(result, Exception):
                    translated = translate_exception(result)
                    errors[name] = translated.message
                    self._errors[name] = translated.message
                    if translated.code == "FLOOD_WAIT":
                        self._cooldowns[name] = time.time() + (
                            translated.wait_seconds or 60
                        )
                    continue
                if result is not None:
                    observations.append(result)

            if observations:
                await self._store.apply_sync(observations)
            for observation in observations:
                name = str(observation["session_name"])
                self._errors.pop(name, None)
                self._expired.discard(name)
            return {
                "accounts": (await self.account_statuses())["accounts"],
                "errors": errors,
                "synced": [str(item["session_name"]) for item in observations],
            }

    async def list_channels(self, account: str | None = None) -> list[dict[str, Any]]:
        clean = validate_session_name(account) if account else None
        return await self._store.list_channels(clean)

    async def channel_detail(self, channel_id: int) -> dict[str, Any]:
        channel = await self._store.get_channel(channel_id)
        if channel is None:
            raise ToolError("CHANNEL_NOT_FOUND", "频道不存在", status=404)
        owner = channel.get("owner")
        owner_connected = False
        owner_has_2fa: bool | None = None
        if owner:
            service = self.get_or_create(str(owner["session_name"]))
            try:
                telegram = service.status()["telegram"]
            except Exception:
                telegram = {}
            owner_connected = telegram.get("status") == "authorized"
            owner_has_2fa = telegram.get("has_2fa")
        return {
            **channel,
            "owner_connected": owner_connected,
            "owner_has_2fa": owner_has_2fa,
            "can_transfer": bool(owner),
            "can_edit": bool(owner),
        }

    async def ensure_authorized(self, session_name: str) -> ChannelToolService:
        """Return a connected service, reconnecting a saved session if needed."""
        name = validate_session_name(session_name)
        service = self.get_or_create(name)
        await self._configure_service(name, service)
        telegram = service.status()["telegram"]
        if telegram.get("status") == "authorized":
            return service
        if name in self._expired:
            raise ToolError(
                "SESSION_EXPIRED",
                f"账号 {name} 的会话已过期，请重新登录",
                status=409,
            )
        if telegram.get("status") in {"awaiting_code", "awaiting_password"}:
            raise ToolError(
                "SESSION_EXPIRED",
                f"账号 {name} 正在等待登录验证",
                status=409,
            )
        try:
            await self.connect(name)
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(
                "ACCOUNT_CONNECT_FAILED",
                f"账号 {name} 连接失败：{self._error_text(exc)}",
                status=502,
            ) from exc
        telegram = service.status()["telegram"]
        if telegram.get("status") != "authorized":
            raise ToolError(
                "SESSION_EXPIRED",
                f"账号 {name} 未授权，请重新登录",
                status=409,
            )
        return service

    async def channel_sender_candidates(self, channel_id: int) -> list[str]:
        """Active creator/admin sessions for a tool channel, creator first."""
        channel = await self._store.get_channel(channel_id)
        if channel is None:
            raise ToolError(
                "CHANNEL_NOT_FOUND",
                "频道不存在或已不在频道工具中",
                status=404,
            )
        members = [
            member
            for member in channel.get("accounts", [])
            if member.get("is_active")
            and (member.get("is_creator") or member.get("is_admin"))
        ]
        members.sort(
            key=lambda member: (
                not bool(member.get("is_creator")),
                str(member["session_name"]),
            )
        )
        candidates: list[str] = []
        for member in members:
            name = str(member["session_name"])
            if name not in candidates:
                candidates.append(name)
        return candidates

    def record_cooldown(self, session_name: str, seconds: float) -> None:
        name = validate_session_name(session_name)
        self._cooldowns[name] = time.time() + max(0.0, float(seconds))

    async def _owner_service(
        self, channel: dict[str, Any]
    ) -> tuple[str, ChannelToolService]:
        owner = channel.get("owner")
        if not owner:
            raise ToolError(
                "OWNER_NOT_MANAGED",
                "当前没有已管理的账号是该频道所有者，无法操作",
                status=409,
            )
        name = str(owner["session_name"])
        service = self.get_or_create(name)
        await self._configure_service(name, service)
        telegram = service.status()["telegram"]
        if telegram.get("status") != "authorized":
            try:
                await self.connect(name)
            except Exception as exc:
                raise ToolError(
                    "OWNER_NOT_CONNECTED",
                    f"所有者账号 {name} 未连接：{self._error_text(exc)}",
                    status=409,
                ) from exc
            telegram = service.status()["telegram"]
        if telegram.get("status") != "authorized":
            raise ToolError(
                "OWNER_NOT_CONNECTED",
                f"所有者账号 {name} 未连接，请先在账号管理中连接",
                status=409,
            )
        return name, service

    async def channel_about(self, channel_id: int) -> dict[str, Any]:
        channel = await self._store.get_channel(channel_id)
        if channel is None:
            raise ToolError("CHANNEL_NOT_FOUND", "频道不存在", status=404)
        if channel.get("about_updated_at"):
            return {"about": channel.get("about") or ""}
        candidates = await self.channel_sender_candidates(channel_id)
        if not candidates:
            raise ToolError(
                "NO_CHANNEL_ACCOUNT",
                "该频道没有在线的创建者或管理员账号，无法读取简介",
                status=409,
            )
        errors: list[ToolError] = []
        for name in candidates:
            try:
                service = await self.ensure_authorized(name)
                about = await service.channel_about(str(channel_id))
                await self._store.update_channel_meta(
                    channel_id, about=about
                )
                return {"about": about}
            except Exception as exc:
                errors.append(translate_exception(exc))
        raise _channel_read_error(errors)

    async def channel_photo(self, channel_id: int) -> bytes:
        channel = await self._store.get_channel(channel_id)
        if channel is None:
            raise ToolError("CHANNEL_NOT_FOUND", "频道不存在", status=404)
        cached = await self._store.get_entity_photo(
            "channel", channel_id, "avatar"
        )
        if cached is not None:
            if cached.get("data") is None:
                raise ToolError("NO_PHOTO", "该频道没有头像", status=404)
            return bytes(cached["data"])
        candidates = await self.channel_sender_candidates(channel_id)
        if not candidates:
            raise ToolError(
                "NO_CHANNEL_ACCOUNT",
                "该频道没有在线的创建者或管理员账号，无法读取头像",
                status=409,
            )
        errors: list[ToolError] = []
        for name in candidates:
            try:
                service = await self.ensure_authorized(name)
                data = await service.channel_photo(str(channel_id))
                await self._store.save_entity_photo(
                    "channel",
                    channel_id,
                    "avatar",
                    data=data,
                    media_type=_image_media_type(data),
                )
                return data
            except ToolError as exc:
                if exc.code == "NO_PHOTO":
                    await self._store.save_entity_photo(
                        "channel",
                        channel_id,
                        "avatar",
                        data=None,
                        media_type=None,
                    )
                    raise
                errors.append(exc)
            except Exception as exc:
                errors.append(translate_exception(exc))
        raise _channel_read_error(errors)

    async def refresh_channel(self, channel_id: int) -> dict[str, Any]:
        channel = await self._store.get_channel(channel_id)
        if channel is None:
            raise ToolError("CHANNEL_NOT_FOUND", "频道不存在", status=404)
        candidates = await self.channel_sender_candidates(channel_id)
        if not candidates:
            raise ToolError(
                "NO_CHANNEL_ACCOUNT",
                "该频道没有在线的创建者或管理员账号，无法刷新资料",
                status=409,
            )
        errors: list[ToolError] = []
        for name in candidates:
            try:
                service = await self.ensure_authorized(name)
                async with self._sync_semaphore:
                    snapshot = await service.channel_snapshot(
                        str(channel_id)
                    )
                await self._store.apply_channel_refresh(snapshot)
                return {
                    "channel": await self.channel_detail(channel_id),
                    "warnings": snapshot.get("warnings", []),
                }
            except Exception as exc:
                errors.append(translate_exception(exc))
        raise _channel_read_error(errors)

    async def channel_posts(
        self, channel_id: int, *, limit: int = 10
    ) -> dict[str, Any]:
        channel = await self._store.get_channel(channel_id)
        if channel is None:
            raise ToolError("CHANNEL_NOT_FOUND", "频道不存在", status=404)
        candidates = await self.channel_sender_candidates(channel_id)
        if not candidates:
            raise ToolError(
                "NO_CHANNEL_ACCOUNT",
                "该频道没有在线的创建者或管理员账号，无法读取帖子",
                status=409,
            )
        errors: list[ToolError] = []
        for name in candidates:
            try:
                service = await self.ensure_authorized(name)
                result = await asyncio.wait_for(
                    service.list_recent_posts(str(channel_id), limit=limit),
                    timeout=_POSTS_READ_TIMEOUT,
                )
                return {
                    "channel": {
                        "id": channel["id"],
                        "title": channel["title"],
                        "username": channel["username"],
                        "kind": channel["kind"],
                    },
                    "posts": result,
                }
            except Exception as exc:
                errors.append(translate_exception(exc))
        raise _channel_read_error(errors)

    async def channel_post_thumb(
        self, channel_id: int, message_id: int
    ) -> bytes:
        candidates = await self.channel_sender_candidates(channel_id)
        if not candidates:
            raise ToolError(
                "NO_CHANNEL_ACCOUNT",
                "该频道没有在线的创建者或管理员账号，无法读取帖子",
                status=409,
            )
        errors: list[ToolError] = []
        for name in candidates:
            try:
                service = await self.ensure_authorized(name)
                return await asyncio.wait_for(
                    service.post_thumbnail(str(channel_id), message_id),
                    timeout=_THUMB_READ_TIMEOUT,
                )
            except ToolError as exc:
                if exc.code in {"POST_NOT_FOUND", "NO_THUMB"}:
                    raise
                errors.append(exc)
            except Exception as exc:
                errors.append(translate_exception(exc))
        raise _channel_read_error(errors)

    async def public_profile(self, ref: str) -> dict[str, Any]:
        """Resolve a promoted public channel or bot from any connected account."""
        statuses = await self.account_statuses()
        candidates = [
            str(item["session_name"])
            for item in statuses["accounts"]
            if item.get("status") == "authorized"
        ]
        if not candidates:
            raise ToolError(
                "ACCOUNT_NOT_CONNECTED",
                "请先在账号管理中连接一个 Telegram 账号，用于解析推广频道/机器人头像",
                status=409,
            )
        last_error: ToolError | None = None
        for name in candidates:
            service = self.get_or_create(name)
            try:
                return await service.public_profile(ref)
            except ToolError as exc:
                last_error = exc
                continue
        if last_error is not None:
            raise last_error
        raise ToolError(
            "PROMOTE_PROFILE_NOT_FOUND",
            "无法解析推广频道或机器人",
            status=404,
        )

    async def check_channel_username(
        self,
        channel_id: int,
        username: str,
    ) -> dict[str, Any]:
        channel = await self._store.get_channel(channel_id)
        if channel is None:
            raise ToolError("CHANNEL_NOT_FOUND", "频道不存在", status=404)
        _, service = await self._owner_service(channel)
        return await service.check_username(str(channel_id), username)

    # ---- managed bots ----------------------------------------------------

    @staticmethod
    def _bot_public(
        bot: dict[str, Any],
        service: ChannelToolService | None,
    ) -> dict[str, Any]:
        data = {key: value for key, value in bot.items() if key != "token"}
        data["token_set"] = bool(bot.get("token"))
        data["transferred"] = bool(bot.get("transferred_at"))
        if service is not None:
            telegram = service.status()["telegram"]
            connected = telegram.get("status") == "authorized"
            data["owner_connected"] = connected
            data["owner_has_2fa"] = (
                telegram.get("has_2fa") if connected else None
            )
        else:
            data["owner_connected"] = False
            data["owner_has_2fa"] = None
        return data

    async def _managed_bot(self, bot_row_id: int) -> dict[str, Any]:
        bot = await self._store.get_managed_bot(bot_row_id)
        if bot is None:
            raise ToolError("BOT_NOT_FOUND", "机器人记录不存在", status=404)
        return bot

    async def _persist_bot_photos(
        self, bot_row_id: int, photos: dict[str, Any]
    ) -> None:
        if photos.get("avatar_fetched"):
            await self._store.save_entity_photo(
                "bot",
                bot_row_id,
                "avatar",
                data=photos.get("avatar"),
                media_type=photos.get("avatar_media_type"),
            )
        if photos.get("description_picture_fetched"):
            media_type = photos.get("description_picture_media_type")
            if photos.get("description_picture_animated"):
                media_type = "animated"
            await self._store.save_entity_photo(
                "bot",
                bot_row_id,
                "description_picture",
                data=photos.get("description_picture"),
                media_type=media_type,
            )

    def _bot_owner_view(self, bot: dict[str, Any]) -> ChannelToolService:
        owner = str(bot["owner_session"])
        service = self._services.get(owner)
        if service is None:
            service = self.get_or_create(owner)
        return service

    async def list_bots(self) -> list[dict[str, Any]]:
        bots = await self._store.list_managed_bots()
        return [
            self._bot_public(bot, self._bot_owner_view(bot))
            for bot in bots
        ]

    async def bot_detail(self, bot_row_id: int) -> dict[str, Any]:
        bot = await self._managed_bot(bot_row_id)
        return self._bot_public(bot, self._bot_owner_view(bot))

    async def sync_bots(self) -> dict[str, Any]:
        """Import/refresh bots from BotFather's paginated /mybots menu."""
        existing = {
            str(bot.get("username") or "").casefold(): bot
            for bot in await self._store.list_managed_bots()
        }
        synced = 0
        skipped = 0
        errors: list[dict[str, Any]] = []
        seen_usernames: set[str] = set()
        accounts = await self._store.list_accounts(active_only=True)
        if not accounts:
            errors.append(
                {
                    "username": "",
                    "message": "没有已启用的 Telegram 账号，无法读取 /mybots",
                }
            )
        for account in accounts:
            session_name = str(account["session_name"])
            try:
                service = await self.ensure_authorized(session_name)
            except ToolError as exc:
                skipped += 1
                errors.append(
                    {"username": session_name, "message": exc.message}
                )
                continue
            try:
                discovered = await self._botfather.list_owned_bots(service)
            except ToolError as exc:
                errors.append(
                    {"username": session_name, "message": exc.message}
                )
                continue
            except Exception as exc:  # noqa: BLE001 - one account must not abort sync
                errors.append(
                    {"username": session_name, "message": str(exc)[:200]}
                )
                continue

            for item in discovered:
                label = str(item.get("label") or "")
                token = str(item.get("token") or "")
                if not token:
                    skipped += 1
                    errors.append(
                        {
                            "username": label,
                            "message": str(
                                item.get("error") or "无法从 BotFather 读取 token"
                            )[:200],
                        }
                    )
                    continue
                profile_getter = getattr(self._bot_api, "get_profile", None)
                try:
                    if callable(profile_getter):
                        profile = await profile_getter(token)
                        info = {
                            "id": profile["id"],
                            "username": profile["username"],
                            "name": profile["name"],
                        }
                    else:
                        profile = {}
                        info = await self._bot_api.get_me(token)
                except ToolError as exc:
                    skipped += 1
                    errors.append(
                        {"username": label, "message": exc.message}
                    )
                    continue
                except Exception as exc:  # noqa: BLE001
                    skipped += 1
                    errors.append(
                        {"username": label, "message": str(exc)[:200]}
                    )
                    continue
                username = str(info.get("username") or "").strip()
                if not username:
                    skipped += 1
                    errors.append(
                        {"username": label, "message": "Bot API 没有返回 username"}
                    )
                    continue
                key = username.casefold()
                if key in seen_usernames:
                    continue
                seen_usernames.add(key)
                current = existing.get(key)
                description = (
                    str(profile.get("description") or "")
                    if profile.get("description_fetched")
                    else str((current or {}).get("description") or "")
                )
                short_description = (
                    str(profile.get("short_description") or "")
                    if profile.get("short_description_fetched")
                    else str((current or {}).get("short_description") or "")
                )
                bot = await self._store.save_managed_bot(
                    bot_id=int(info["id"]),
                    username=username,
                    name=str(info.get("name") or label or username),
                    token=token,
                    owner_session=session_name,
                    description=description,
                    short_description=short_description,
                )
                synced += 1
                photo_getter = getattr(service, "bot_photos", None)
                if callable(photo_getter):
                    try:
                        photos = await photo_getter(username)
                        await self._persist_bot_photos(
                            int(bot["id"]), photos
                        )
                    except Exception as exc:  # noqa: BLE001 - sync continues
                        logger.warning(
                            "channel_tool_bot_photos_failed",
                            bot_username=username,
                            error_type=type(exc).__name__,
                        )
        return {
            "bots": await self.list_bots(),
            "synced": synced,
            "skipped": skipped,
            "errors": errors,
        }

    async def create_bot(
        self,
        owner_session: str,
        name: str,
        username: str,
    ) -> dict[str, Any]:
        service = await self.ensure_authorized(owner_session)
        result = await self._botfather.create_bot(service, name, username)
        token = result["token"]
        warning: str | None = None
        info: dict[str, Any] | None = None
        profile: dict[str, Any] = {}
        try:
            profile_getter = getattr(self._bot_api, "get_profile", None)
            if callable(profile_getter):
                profile = await profile_getter(token)
                info = {
                    "id": profile["id"],
                    "username": profile["username"],
                    "name": profile["name"],
                }
            else:
                info = await self._bot_api.get_me(token)
        except ToolError as exc:
            warning = f"机器人已创建，但暂时无法读取 Bot API 资料：{exc.message}"
            logger.warning(
                "channel_tool_bot_created_but_getme_failed",
                error_type=type(exc).__name__,
            )
        bot = await self._store.save_managed_bot(
            bot_id=info["id"] if info else None,
            username=(info or {}).get("username") or result["username"],
            name=(info or {}).get("name") or name.strip(),
            token=token,
            owner_session=owner_session,
            description=(
                str(profile.get("description") or "")
                if profile.get("description_fetched")
                else ""
            ),
            short_description=(
                str(profile.get("short_description") or "")
                if profile.get("short_description_fetched")
                else ""
            ),
        )
        photo_getter = getattr(service, "bot_photos", None)
        if callable(photo_getter) and bot.get("username"):
            try:
                photos = await photo_getter(str(bot["username"]))
                await self._persist_bot_photos(int(bot["id"]), photos)
            except Exception as exc:  # noqa: BLE001 - creation succeeded
                logger.warning(
                    "channel_tool_bot_photos_failed",
                    bot_username=bot.get("username"),
                    error_type=type(exc).__name__,
                )
        data = self._bot_public(bot, service)
        data["token"] = token
        if warning:
            data["warning"] = warning
        return data

    async def update_bot(
        self,
        bot_row_id: int,
        *,
        name: str | None = None,
        description: str | None = None,
        short_description: str | None = None,
        photo_data: bytes | None = None,
    ) -> dict[str, Any]:
        bot = await self._managed_bot(bot_row_id)
        if bot.get("transferred_at"):
            raise ToolError(
                "BOT_TRANSFERRED",
                "该机器人已经转让，不能再修改",
                status=409,
            )
        token = str(bot["token"])
        changed: list[str] = []
        if name is not None:
            clean_name = name.strip()
            if not clean_name or len(clean_name) > 64:
                raise ToolError(
                    "BOT_NAME_INVALID",
                    "机器人名称长度必须为 1–64 个字符",
                    status=400,
                )
            await self._bot_api.set_name(token, clean_name)
            await self._store.update_managed_bot_profile(
                bot_row_id, name=clean_name
            )
            changed.append("name")
        if description is not None:
            if len(description) > 512:
                raise ToolError(
                    "BOT_DESCRIPTION_TOO_LONG",
                    "落地页简介不能超过 512 个字符",
                    status=400,
                )
            await self._bot_api.set_description(token, description)
            await self._store.update_managed_bot_profile(
                bot_row_id, description=description
            )
            changed.append("description")
        if short_description is not None:
            if len(short_description) > 120:
                raise ToolError(
                    "BOT_ABOUT_TOO_LONG",
                    "机器人关于信息不能超过 120 个字符",
                    status=400,
                )
            await self._bot_api.set_short_description(token, short_description)
            await self._store.update_managed_bot_profile(
                bot_row_id, short_description=short_description
            )
            changed.append("short_description")
        if photo_data is not None:
            await self._bot_api.set_photo(token, photo_data)
            try:
                await self._store.save_entity_photo(
                    "bot",
                    bot_row_id,
                    "avatar",
                    data=photo_data,
                    media_type="image/jpeg",
                )
            except Exception as exc:  # noqa: BLE001 - Telegram already changed
                logger.warning(
                    "channel_tool_bot_photo_persist_failed",
                    bot_id=bot_row_id,
                    error_type=type(exc).__name__,
                )
            changed.append("photo")
        if not changed:
            raise ToolError("NO_CHANGES", "没有需要修改的内容")
        return {
            "bot": await self.bot_detail(bot_row_id),
            "changed": changed,
            "message": "机器人资料已更新",
        }

    async def reveal_bot_token(self, bot_row_id: int) -> str:
        bot = await self._managed_bot(bot_row_id)
        if bot.get("transferred_at"):
            raise ToolError(
                "BOT_TRANSFERRED",
                "该机器人已经转让，不再显示旧 token",
                status=409,
            )
        return str(bot["token"])

    async def regenerate_bot_token(self, bot_row_id: int) -> dict[str, Any]:
        bot = await self._managed_bot(bot_row_id)
        if bot.get("transferred_at"):
            raise ToolError(
                "BOT_TRANSFERRED",
                "该机器人已经转让，不能重新生成 token",
                status=409,
            )
        service = await self.ensure_authorized(str(bot["owner_session"]))
        token = await self._botfather.regenerate_token(
            service,
            str(bot["username"]),
            str(bot["name"]),
        )
        await self._store.update_managed_bot_token(bot_row_id, token)
        return {
            "token": token,
            "bot": await self.bot_detail(bot_row_id),
            "message": "token 已重新生成，旧 token 已失效",
        }

    async def transfer_bot(
        self,
        bot_row_id: int,
        target: str,
        password: str,
    ) -> dict[str, Any]:
        bot = await self._managed_bot(bot_row_id)
        if bot.get("transferred_at"):
            raise ToolError(
                "BOT_TRANSFERRED",
                "该机器人已经转让",
                status=409,
            )
        service = await self.ensure_authorized(str(bot["owner_session"]))
        telegram = service.status()["telegram"]
        if not telegram.get("has_2fa"):
            raise ToolError(
                "TWOFA_REQUIRED",
                "所有者账号未开启两步验证；BotFather 要求所有者开启 2FA 超过 7 天才能转让",
                status=409,
            )
        clean_target = (target or "").strip().lstrip("@")
        if not clean_target:
            raise ToolError("BOT_TARGET_REQUIRED", "请输入目标用户 @username")
        result = await self._botfather.transfer_bot(
            service,
            str(bot["username"]),
            str(bot["name"]),
            clean_target,
            password,
        )
        await self._store.mark_managed_bot_transferred(
            bot_row_id,
            username=clean_target,
            user_id=None,
        )
        return {
            "bot": await self.bot_detail(bot_row_id),
            "message": result or "机器人转让成功",
        }

    async def bot_photo(self, bot_row_id: int) -> bytes:
        bot = await self._managed_bot(bot_row_id)
        if bot.get("transferred_at"):
            raise ToolError(
                "BOT_TRANSFERRED",
                "该机器人已经转让，不再读取头像",
                status=409,
            )
        cached = await self._store.get_entity_photo(
            "bot", bot_row_id, "avatar"
        )
        if cached is not None:
            if cached.get("data") is None:
                raise ToolError("NO_PHOTO", "该机器人没有头像", status=404)
            return bytes(cached["data"])
        service = await self.ensure_authorized(str(bot["owner_session"]))
        try:
            data = await service.bot_photo(str(bot["username"]))
        except ToolError as exc:
            if exc.code == "NO_PHOTO":
                await self._store.save_entity_photo(
                    "bot",
                    bot_row_id,
                    "avatar",
                    data=None,
                    media_type=None,
                )
            raise
        await self._store.save_entity_photo(
            "bot",
            bot_row_id,
            "avatar",
            data=data,
            media_type=_image_media_type(data),
        )
        return data

    async def refresh_bot(self, bot_row_id: int) -> dict[str, Any]:
        bot = await self._managed_bot(bot_row_id)
        if bot.get("transferred_at"):
            raise ToolError(
                "BOT_TRANSFERRED",
                "该机器人已经转让，不再刷新资料",
                status=409,
            )
        token = str(bot["token"])
        photo_username = str(bot["username"])
        warnings: list[str] = []
        first_error: ToolError | None = None
        text_ok = False
        try:
            profile_getter = getattr(self._bot_api, "get_profile", None)
            if callable(profile_getter):
                profile = await profile_getter(token)
                info = {
                    "id": profile["id"],
                    "username": profile["username"],
                    "name": profile["name"],
                }
            else:
                profile = {}
                info = await self._bot_api.get_me(token)
            username = str(info.get("username") or bot["username"])
            name = str(info.get("name") or bot["name"])
            photo_username = username
            if username != bot["username"] or name != bot["name"]:
                try:
                    await self._store.update_managed_bot_identity(
                        bot_row_id, name=name, username=username
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "channel_tool_bot_identity_persist_failed",
                        bot_id=bot_row_id,
                        error_type=type(exc).__name__,
                    )
                    warnings.append("机器人用户名已变化，但本地记录更新失败")
                    with suppress(Exception):
                        await self._store.update_managed_bot_profile(
                            bot_row_id, name=name
                        )
            description = (
                str(profile.get("description") or "")
                if profile.get("description_fetched")
                else None
            )
            short_description = (
                str(profile.get("short_description") or "")
                if profile.get("short_description_fetched")
                else None
            )
            if description is not None or short_description is not None:
                await self._store.update_managed_bot_profile(
                    bot_row_id,
                    description=description,
                    short_description=short_description,
                )
            warnings.extend(profile.get("warnings", []))
            text_ok = True
        except ToolError as exc:
            first_error = exc
        except Exception as exc:  # noqa: BLE001
            first_error = translate_exception(exc)

        photos_ok = False
        try:
            service = await self.ensure_authorized(
                str(bot["owner_session"])
            )
            photo_getter = getattr(service, "bot_photos", None)
            if callable(photo_getter):
                photos = await photo_getter(photo_username)
                await self._persist_bot_photos(bot_row_id, photos)
                warnings.extend(photos.get("warnings", []))
            else:
                avatar = await service.bot_photo(photo_username)
                await self._store.save_entity_photo(
                    "bot",
                    bot_row_id,
                    "avatar",
                    data=avatar,
                    media_type=_image_media_type(avatar),
                )
                picture = await service.bot_description_picture(
                    photo_username
                )
                await self._store.save_entity_photo(
                    "bot",
                    bot_row_id,
                    "description_picture",
                    data=picture,
                    media_type=_image_media_type(picture),
                )
            photos_ok = True
        except Exception as exc:  # noqa: BLE001 - text refresh still counts
            warnings.append(
                f"图片未刷新：{translate_exception(exc).message}"
            )

        if not text_ok and not photos_ok:
            raise first_error or ToolError(
                "BOT_REFRESH_FAILED",
                "机器人资料刷新失败，请检查 token 或所有者账号连接",
                status=502,
            )
        return {
            "bot": await self.bot_detail(bot_row_id),
            "warnings": warnings,
        }

    async def set_bot_description_picture(
        self,
        bot_row_id: int,
        photo_data: bytes,
    ) -> dict[str, Any]:
        bot = await self._managed_bot(bot_row_id)
        if bot.get("transferred_at"):
            raise ToolError(
                "BOT_TRANSFERRED",
                "该机器人已经转让，不能再修改落地页图",
                status=409,
            )
        if len(photo_data) > MAX_PHOTO_BYTES:
            raise ToolError(
                "BOT_DESCRIPTION_PICTURE_TOO_LARGE",
                "落地页图不能超过 10 MB",
                status=400,
            )
        _, _, image_type = validate_description_picture(photo_data)
        service = await self.ensure_authorized(str(bot["owner_session"]))
        message = await self._botfather.set_description_picture(
            service,
            str(bot["username"]),
            str(bot["name"]),
            photo_data,
        )
        try:
            await self._store.save_entity_photo(
                "bot",
                bot_row_id,
                "description_picture",
                data=photo_data,
                media_type=(
                    "image/png" if image_type == "png" else "image/jpeg"
                ),
            )
        except Exception as exc:  # noqa: BLE001 - Telegram already changed
            logger.warning(
                "channel_tool_bot_picture_persist_failed",
                bot_id=bot_row_id,
                error_type=type(exc).__name__,
            )
            message = f"{message}（本地缓存保存失败，请稍后同步）"
        return {
            "bot": await self.bot_detail(bot_row_id),
            "message": message,
        }

    async def clear_bot_description_picture(
        self, bot_row_id: int
    ) -> dict[str, Any]:
        bot = await self._managed_bot(bot_row_id)
        if bot.get("transferred_at"):
            raise ToolError(
                "BOT_TRANSFERRED",
                "该机器人已经转让，不能移除落地页图",
                status=409,
            )
        service = await self.ensure_authorized(str(bot["owner_session"]))
        message = await self._botfather.clear_description_picture(
            service,
            str(bot["username"]),
            str(bot["name"]),
        )
        try:
            await self._store.save_entity_photo(
                "bot",
                bot_row_id,
                "description_picture",
                data=None,
                media_type=None,
            )
        except Exception as exc:  # noqa: BLE001 - Telegram already changed
            logger.warning(
                "channel_tool_bot_picture_persist_failed",
                bot_id=bot_row_id,
                error_type=type(exc).__name__,
            )
            message = f"{message}（本地缓存保存失败，请稍后同步）"
        return {
            "bot": await self.bot_detail(bot_row_id),
            "message": message,
        }

    async def bot_description_picture(self, bot_row_id: int) -> bytes:
        bot = await self._managed_bot(bot_row_id)
        if bot.get("transferred_at"):
            raise ToolError(
                "BOT_TRANSFERRED",
                "该机器人已经转让，不再读取落地页图",
                status=409,
            )
        cached = await self._store.get_entity_photo(
            "bot", bot_row_id, "description_picture"
        )
        if cached is not None:
            if cached.get("data") is not None:
                return bytes(cached["data"])
            if cached.get("media_type") == "animated":
                raise ToolError(
                    "DESCRIPTION_PICTURE_ANIMATED",
                    "当前机器人落地页图是动图/视频，暂不支持预览",
                    status=415,
                )
            raise ToolError(
                "NO_DESCRIPTION_PICTURE",
                "该机器人还没有落地页图",
                status=404,
            )
        service = await self.ensure_authorized(str(bot["owner_session"]))
        try:
            data = await service.bot_description_picture(str(bot["username"]))
        except ToolError as exc:
            if exc.code == "DESCRIPTION_PICTURE_ANIMATED":
                await self._store.save_entity_photo(
                    "bot",
                    bot_row_id,
                    "description_picture",
                    data=None,
                    media_type="animated",
                )
            elif exc.code == "NO_DESCRIPTION_PICTURE":
                await self._store.save_entity_photo(
                    "bot",
                    bot_row_id,
                    "description_picture",
                    data=None,
                    media_type=None,
                )
            raise
        await self._store.save_entity_photo(
            "bot",
            bot_row_id,
            "description_picture",
            data=data,
            media_type=_image_media_type(data),
        )
        return data

    async def create_channel(
        self, account: str, title: str, about: str, kind: str
    ) -> dict[str, Any]:
        name = validate_session_name(account)
        service = self.get_or_create(name)
        await self._configure_service(name, service)
        telegram = service.status()["telegram"]
        if telegram.get("status") != "authorized":
            raise ToolError(
                "ACCOUNT_NOT_AUTHORIZED",
                f"账号 {name} 未登录或未连接",
                status=409,
            )
        async with self._mutation_lock:
            result = await service.create_channel(title, about, kind)
            account_info = service.status()["telegram"].get("account")
            persisted = False
            if account_info:
                try:
                    await self._store.record_created_channel(
                        name,
                        account_info,
                        result,
                        about=(about or "").strip(),
                        avatar_absent=True,
                    )
                    persisted = True
                except Exception as exc:
                    logger.warning(
                        "channel_tool_create_persist_failed",
                        session=name,
                        error_type=type(exc).__name__,
                    )
            message = str(result.get("message") or "")
            if not persisted:
                message += "（本地记录保存失败，请刷新同步）"
            return {
                **result,
                "account": name,
                "persisted": persisted,
                "message": message,
            }

    async def edit_channel(
        self,
        channel_id: int,
        *,
        title: str | None = None,
        about: str | None = None,
        username: str | None = None,
        photo_data: bytes | None = None,
        photo_name: str | None = None,
    ) -> dict[str, Any]:
        async with self._mutation_lock:
            channel = await self._store.get_channel(channel_id)
            if channel is None:
                raise ToolError("CHANNEL_NOT_FOUND", "频道不存在", status=404)
            _, service = await self._owner_service(channel)
            result = await service.edit_channel(
                str(channel_id),
                title=title,
                about=about,
                username=username,
                photo_data=photo_data,
                photo_name=photo_name,
            )
            persisted = True
            clean_title = title.strip() if title and title.strip() else None
            clean_username = (
                normalize_channel_username(username)
                if username and username.strip()
                else None
            )
            clean_about = (
                about.strip() if about and about.strip() else None
            )
            if (
                clean_title is not None
                or clean_username is not None
                or clean_about is not None
                or photo_data is not None
            ):
                try:
                    await self._store.update_channel_meta(
                        channel_id,
                        title=clean_title,
                        username=clean_username,
                        about=clean_about,
                        avatar=photo_data,
                        avatar_media_type=(
                            _image_media_type(photo_data)
                            if photo_data is not None
                            else None
                        ),
                    )
                except Exception as exc:
                    persisted = False
                    logger.warning(
                        "channel_tool_edit_persist_failed",
                        channel_id=channel_id,
                        error_type=type(exc).__name__,
                    )
            return {**result, "persisted": persisted}

    async def transfer_channel(
        self, channel_id: int, target: str, password: str | None = None
    ) -> dict[str, Any]:
        async with self._mutation_lock:
            channel = await self._store.get_channel(channel_id)
            if channel is None:
                raise ToolError("CHANNEL_NOT_FOUND", "频道不存在", status=404)
            owner_name, service = await self._owner_service(channel)
            result = await service.transfer_channel(
                str(channel_id), target, password
            )
            target_info = result["target"]
            to_session: str | None = None
            with suppress(Exception):
                existing = await self._store.get_account_by_tg_user_id(
                    int(target_info["id"])
                )
                if existing is None and target_info.get("username"):
                    existing = await self._store.get_account_by_username(
                        str(target_info["username"])
                    )
                if existing is not None:
                    to_session = str(existing["session_name"])
            persisted = True
            try:
                await self._store.record_transfer(
                    channel_id,
                    from_session=owner_name,
                    to_username=target_info.get("username"),
                    to_user_id=target_info.get("id"),
                    to_session=to_session,
                )
            except Exception as exc:
                persisted = False
                logger.warning(
                    "channel_tool_transfer_persist_failed",
                    channel_id=channel_id,
                    error_type=type(exc).__name__,
                )
            result["persisted"] = persisted
            result["owner_account"] = to_session
            if not persisted:
                result["message"] = (
                    str(result.get("message") or "")
                    + "（本地记录更新失败，请刷新同步）"
                )
            return result
