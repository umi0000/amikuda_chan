"""AstrBot adapter for the campus-network report console."""

import asyncio
import secrets
import sqlite3
import time
from collections.abc import Callable

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import At, Image, Plain, Reply
from astrbot.api.star import Context, Star, StarTools
from astrbot.api.web import error_response, json_response, request

from .auto_service import AutoService
from .collection import collection_key, group_scopes
from .history_source import HistoryReadError, browse_history, read_history
from .message_management import (
    MESSAGE_PAGE_SIZE,
    cleanup_filters,
    message_cursor,
    message_filters,
)
from .reporting import (
    DEFAULT_PROMPT,
    MAX_PROMPT,
    ReportGenerationError,
    iso,
    resolve_range,
    summarize,
)
from .storage import Store

PLUGIN_NAME = "astrbot_plugin_amikuda_chan"
_HEARTBEAT_SECONDS = 30


def _message_data(event: AstrMessageEvent) -> tuple[int, str, str, str | None]:
    reply_to = None
    text = []
    has_text = False
    for component in event.get_messages():
        if isinstance(component, Plain):
            text.append(component.text)
            has_text |= bool(component.text.strip())
        elif isinstance(component, At):
            target = str(component.qq)
            text.append(f" @{target} " if target != "all" else " @全体成员 ")
        elif isinstance(component, Reply) and component.id:
            reply_to = str(component.id)
    joined = "".join(text).strip() if has_text else ""
    raw = event.message_obj.raw_message
    at = raw.get("time") if isinstance(raw, dict) else None
    if type(at) is not int or at <= 0:
        at = event.message_obj.timestamp or int(time.time())
    return int(at), str(event.get_sender_id()), joined, reply_to


class AmikudaChan(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self._platform_types = {
            platform["id"]: platform["type"]
            for platform in context.get_config().get("platform", [])
        }
        self._groups = group_scopes(config.get("collect_groups", []), self._platform_types)
        self._group_names = {}
        self._aliases = {}
        self._next_group_lookup = 0
        self._retention = config.get("retention_days", 30)
        if type(self._retention) is not int or not 1 <= self._retention <= 366:
            raise ValueError("正文保留天数须为 1–366 的整数。")
        self._task: asyncio.Task | None = None
        self._heartbeat_task: asyncio.Task | None = None
        self._closing = False
        self._cleanup_previews: dict[str, dict] = {}
        self._store: Store
        self._auto: AutoService

    async def initialize(self) -> None:
        path = StarTools.get_data_dir(PLUGIN_NAME)
        path.mkdir(parents=True, exist_ok=True)
        try:
            await asyncio.wait_for(self._refresh_names(), timeout=3)
        except (asyncio.TimeoutError, Exception) as exc:
            logger.warning(f"{PLUGIN_NAME}: 群聊名称读取失败，使用群号回退 ({type(exc).__name__})")
        self._store = Store(path / "reports.sqlite3")
        await asyncio.to_thread(self._store.open, self._groups, int(time.time()), self._retention)
        self._auto = AutoService(self, path / "reports.sqlite3")
        await self._auto.open()
        self._heartbeat_task = asyncio.create_task(self._heartbeat())
        routes: tuple[tuple[str, str, Callable], ...] = (
            ("auto", "GET", self._auto_api("get")),
            ("auto/issues", "GET", self._auto_api("issues")),
            ("auto", "POST", self._auto_api("save")),
            ("auto/logs", "POST", self._auto_api("logs")),
            ("auto/live", "POST", self._auto_api("live")),
            ("auto/feedback", "POST", self._auto_api("feedback")),
            ("auto/replay", "POST", self._auto_api("replay")),
            ("settings", "POST", self.save_settings),
            ("preview", "POST", self.preview),
            ("reports", "GET", self.reports),
            ("reports", "POST", self.create_report),
            ("reports/<report_id>", "GET", self.report),
            ("messages/query", "POST", self.query_messages),
            ("messages/export", "POST", self.export_messages),
            ("messages/cleanup/preview", "POST", self.preview_cleanup),
            ("messages/cleanup", "POST", self.cleanup_messages),
        )
        for path, method, handler in routes:
            self.context.register_web_api(f"/{PLUGIN_NAME}/{path}", handler, [method], path)

    def _auto_api(self, action):
        async def handle():
            if self._closing:
                return error_response("插件正在重载。", status_code=503)
            try:
                data = {} if action in ("get", "issues") else await request.json(default={})
                if action == "get" and any(k == v for k, v in self._groups.items()):
                    await self._refresh_names(lookup=True)
                return json_response(await self._auto.api(action, data))
            except ValueError as exc:
                return error_response(str(exc), status_code=400)
            except sqlite3.Error:
                return error_response("读写自动回复数据失败。", status_code=503)
        return handle

    async def terminate(self) -> None:
        self._closing = True
        self._cleanup_previews.clear()
        if hasattr(self, "_auto"):
            async with self._auto.lock:
                await self._auto.stop()
        if self._heartbeat_task:
            self._heartbeat_task.cancel()
            await asyncio.gather(self._heartbeat_task, return_exceptions=True)
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if hasattr(self, "_store"):
            await asyncio.to_thread(self._store.close, int(time.time()))

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(_HEARTBEAT_SECONDS)
            try:
                await asyncio.to_thread(self._store.heartbeat, int(time.time()))
                await self._auto.prune(int(time.time()))
            except sqlite3.Error as exc:
                logger.error(f"{PLUGIN_NAME}: 更新采集状态失败 ({type(exc).__name__})")

    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE)
    async def collect(self, event: AstrMessageEvent) -> None:
        key = collection_key(
            event.get_platform_id(), event.message_obj.session_id, event.get_group_id(), self._groups,
        )
        if self._closing or key is None or event.get_sender_id() == event.get_self_id():
            return
        message_id = event.message_obj.message_id
        if not message_id:
            return
        name = getattr(getattr(event.message_obj, "group", None), "group_name", None)
        if isinstance(name, str) and name.strip():
            self._group_names[key] = name.strip()
            self._groups[key] = self._aliases.get(key) or name.strip()
        at, sender, text, reply_to = _message_data(event)
        if self._auto.enabled(key):
            if self._auto.cfg["mode"] == "live":
                # AstrBot 4.29.4's ProcessStage invokes the default agent when NOT event.call_llm.
                event.should_call_llm(True)
            parts = event.get_messages()
            mention = any(isinstance(c, At) and str(c.qq) == str(event.get_self_id()) for c in parts)
            image = any(isinstance(c, Image) for c in parts)
            if (text or mention or image or reply_to) and not text.startswith("/"):
                try:
                    await self._auto.receive(key, dict(
                        id=str(message_id), at=at, sender=sender, text=text, reply_to=reply_to,
                        mention=mention, image=image, bot=False, self_id=str(event.get_self_id()),
                        umo=event.unified_msg_origin, platform=event.get_platform_name(),
                    ))
                except sqlite3.Error as exc:
                    logger.error(f"{PLUGIN_NAME}: 自动回复队列写入失败 ({type(exc).__name__})")
        if text:
            try:
                await asyncio.to_thread(self._store.record, key, str(message_id), at, sender, text, reply_to)
            except sqlite3.Error as exc:
                logger.error(f"{PLUGIN_NAME}: 群消息写入失败 ({type(exc).__name__})")

    def _models(self) -> dict[str, str]:
        models = {}
        for provider in self.context.get_all_providers():
            meta = provider.meta()
            models[meta.id] = f"{meta.model} · {meta.id}" if meta.model and meta.model != meta.id else meta.id
        return models

    async def _refresh_names(self, *, lookup=False):
        if not self._groups:
            return
        origins = {key.replace(":", ":GroupMessage:", 1): key for key in self._groups}
        stored = {}
        try:
            rows = await self.context.get_db().get_umo_aliases(list(origins))
        except Exception as exc:
            logger.warning(f"读取群会话名称失败：{type(exc).__name__}")
        else:
            self._aliases.clear()
            for row in rows:
                key = origins[row.umo]
                if alias := (row.user_alias or "").strip():
                    self._aliases[key] = alias
                if name := (row.auto_name or "").strip():
                    stored[key] = name

        async def load_onebot(platform):
            try:
                async with asyncio.timeout(3):
                    client = self.context.get_platform_inst(platform).get_client()
                    rooms = await client.get_group_list()
                for room in rooms:
                    key = f"{platform}:{room['group_id']}"
                    if key in self._groups and (name := (room.get("group_name") or "").strip()):
                        self._group_names[key] = name
            except Exception as exc:
                logger.warning(f"读取 {platform} 群列表失败：{type(exc).__name__}")

        if lookup and time.monotonic() >= self._next_group_lookup:
            self._next_group_lookup = time.monotonic() + 60
            platforms = {key.partition(":")[0] for key in self._groups
                         if key not in self._aliases and key not in self._group_names and key not in stored}
            await asyncio.gather(*(load_onebot(p) for p in platforms if self._platform_types.get(p) == "aiocqhttp"))
        for key in self._groups:
            self._groups[key] = self._aliases.get(key) or self._group_names.get(key) or stored.get(key) or key

    async def bootstrap(self):
        await self._refresh_names(lookup=True)
        settings = await asyncio.to_thread(self._store.settings, DEFAULT_PROMPT)
        return json_response({
            "groups": [{"key": key, "label": label} for key, label in self._groups.items()],
            "models": [{"id": ident, "label": label} for ident, label in self._models().items()],
            "settings": settings,
        })

    async def save_settings(self):
        if self._closing:
            return error_response("插件正在重载，请稍后再试。", status_code=503)
        data = await request.json(default={})
        if not isinstance(data, dict):
            return error_response("配置格式无效。", status_code=400)
        provider_id, prompt = data.get("provider_id"), data.get("prompt")
        if not isinstance(provider_id, str) or provider_id not in self._models():
            return error_response("请选择 AstrBot 中已启用的聊天模型。", status_code=400)
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt.strip()) > MAX_PROMPT:
            return error_response(f"请输入总结提示词，最多 {MAX_PROMPT} 字符。", status_code=400)
        prompt = prompt.strip()
        await asyncio.to_thread(self._store.save_settings, provider_id, prompt)
        return json_response({"provider_id": provider_id, "prompt": prompt})

    async def query_messages(self):
        if self._closing:
            return error_response("插件正在重载，请稍后再试。", status_code=503)
        data = await request.json(default={})
        now = int(time.time())
        try:
            source, key, start, end = message_filters(data, self._groups, now)
            cursor = message_cursor(data.get("cursor"), source)
            if source == "plugin":
                page = await asyncio.to_thread(
                    self._store.messages, key, start, end, now, cursor, MESSAGE_PAGE_SIZE,
                )
            else:
                page = await browse_history(
                    self.context.message_history_manager, key, self._groups[key],
                    self._platform_types, start, end, cursor, MESSAGE_PAGE_SIZE,
                )
        except (TypeError, ValueError) as exc:
            return error_response(str(exc), status_code=400)
        except HistoryReadError as exc:
            return error_response(str(exc), status_code=503)
        except sqlite3.Error:
            return error_response("读取插件消息归档失败。", status_code=503)
        return json_response({"source": source, "group": key, "label": self._groups[key], **page})

    async def export_messages(self):
        if self._closing:
            return error_response("插件正在重载，请稍后再试。", status_code=503)
        now = int(time.time())
        try:
            source, key, start, end = message_filters(await request.json(default={}), self._groups, now)
            cursor = None
            messages = []
            while True:
                page = await (
                    asyncio.to_thread(self._store.messages, key, start, end, now, cursor, 500)
                    if source == "plugin" else
                    browse_history(self.context.message_history_manager, key, self._groups[key],
                                   self._platform_types, start, end, cursor, 500)
                )
                messages.extend(page["messages"])
                cursor = page["next_cursor"]
                if cursor is None:
                    break
        except (TypeError, ValueError) as exc:
            return error_response(str(exc), status_code=400)
        except HistoryReadError as exc:
            return error_response(str(exc), status_code=503)
        except sqlite3.Error:
            return error_response("读取插件消息归档失败。", status_code=503)
        return json_response({"source": source, "group": key, "label": self._groups[key],
                              "start": iso(start) if start is not None else None,
                              "end": iso(end) if end is not None else None,
                              "messages": messages})

    async def preview_cleanup(self):
        if self._closing:
            return error_response("插件正在重载，请稍后再试。", status_code=503)
        now = int(time.time())
        try:
            key, start, end = cleanup_filters(await request.json(default={}), self._groups, now)
            count = await asyncio.to_thread(self._store.cleanup_count, key, start, end, now)
        except (TypeError, ValueError) as exc:
            return error_response(str(exc), status_code=400)
        except sqlite3.Error:
            return error_response("无法预览插件归档清理范围。", status_code=503)
        self._cleanup_previews = {
            token: preview for token, preview in self._cleanup_previews.items()
            if preview["expires_at"] > now
        }
        if len(self._cleanup_previews) >= 32:
            self._cleanup_previews.pop(next(iter(self._cleanup_previews)))
        token = secrets.token_urlsafe(24)
        self._cleanup_previews[token] = {
            "group": key, "start": start, "end": end, "count": count,
            "owner": request.username, "expires_at": now + 300,
        }
        return json_response({
            "token": token, "count": count, "group": key, "label": self._groups[key],
            "start": iso(start) if start is not None else None, "end": iso(end),
        })

    async def cleanup_messages(self):
        if self._closing:
            return error_response("插件正在重载，请稍后再试。", status_code=503)
        data = await request.json(default={})
        now = int(time.time())
        if not isinstance(data, dict) or data.get("source") != "plugin":
            return error_response("仅允许清理插件归档，AstrBot 历史为只读。", status_code=400)
        token = data.get("token")
        if not isinstance(token, str) or data.get("confirm") is not True:
            return error_response("请先预览清理范围并确认删除。", status_code=400)
        preview = self._cleanup_previews.get(token)
        if not preview or preview["owner"] != request.username or preview["expires_at"] <= now:
            return error_response("清理预览已失效，请重新预览后确认。", status_code=409)
        self._cleanup_previews.pop(token)
        if preview["group"] not in self._groups:
            return error_response("该群已不在当前监控范围内。", status_code=400)
        try:
            deleted = await self._auto.cleanup(preview, now)
        except ValueError as exc:
            return error_response(str(exc), status_code=409)
        except sqlite3.Error:
            return error_response("清理插件归档失败，请重新预览。", status_code=503)
        return json_response({"deleted": deleted})

    def _selection(self, data: object, now: int) -> tuple[dict[str, str], int, int, str]:
        if not isinstance(data, dict):
            raise TypeError("报告参数无效。")
        source = data.get("source")
        if source not in ("plugin", "astrbot"):
            raise ValueError("请选择消息来源：插件归档或 AstrBot 历史。")
        keys = data.get("groups")
        if not isinstance(keys, list) or not keys or len(keys) > len(self._groups):
            raise ValueError("请至少选择一个已授权采集的群。")
        if any(not isinstance(key, str) or key not in self._groups for key in keys):
            raise ValueError("请只选择当前允许采集的群。")
        groups = {key: self._groups[key] for key in keys}
        start, end = resolve_range(data.get("range"), now)
        return groups, start, end, source

    async def _native_snapshot(self, groups: dict[str, str], start: int, end: int, now: int):
        return await read_history(
            self.context.message_history_manager, groups, self._platform_types, start, end, now,
        )

    async def preview(self):
        now = int(time.time())
        try:
            groups, start, end, source = self._selection(await request.json(default={}), now)
            if source == "astrbot":
                coverage, _ = await self._native_snapshot(groups, start, end, now)
            else:
                coverage = await asyncio.to_thread(self._store.coverage, groups, start, end, now)
        except (TypeError, ValueError) as exc:
            return error_response(str(exc), status_code=400)
        except HistoryReadError as exc:
            return error_response(str(exc), status_code=503)
        return json_response({"source": source, "start": iso(start), "end": iso(end), "count": sum(group["count"] for group in coverage), "coverage": coverage})

    async def reports(self):
        return json_response({"reports": await asyncio.to_thread(self._store.list_reports)})

    async def report(self, report_id: str):
        result = await asyncio.to_thread(self._store.report, report_id)
        if result is None:
            return error_response("找不到这份报告。", status_code=404)
        return json_response(result)

    async def create_report(self):
        now = int(time.time())
        if self._closing:
            return error_response("插件正在重载，请稍后再试。", status_code=503)
        try:
            groups, start, end, source = self._selection(await request.json(default={}), now)
            settings = await asyncio.to_thread(self._store.settings, DEFAULT_PROMPT)
            provider_id = settings["provider_id"]
            provider_label = self._models().get(provider_id)
            if provider_label is None:
                raise ValueError("请先在配置页保存一个可用的总结模型。")
            snapshot = await self._native_snapshot(groups, start, end, now) if source == "astrbot" else None
            report, rows = await asyncio.to_thread(
                self._store.create, groups, start, end, now, provider_id, provider_label, settings["prompt"],
                source=source, snapshot=snapshot,
            )
        except (TypeError, ValueError) as exc:
            return error_response(str(exc), status_code=400)
        except HistoryReadError as exc:
            return error_response(str(exc), status_code=503)
        if self._closing:
            await asyncio.to_thread(self._store.finish, report["id"], "failed", None, "插件重载，生成已中断。")
            return error_response("插件正在重载，请稍后再试。", status_code=503)
        self._task = asyncio.create_task(self._generate(report, rows))
        return json_response({key: value for key, value in report.items() if key not in {"prompt", "body", "error", "coverage"}})

    async def _generate(self, report: dict, rows: list[dict]) -> None:
        async def call_model(system: str, prompt: str, output_limit: int) -> str:
            async with asyncio.timeout(120):
                resp = await self.context.llm_generate(
                    chat_provider_id=report["provider_id"], system_prompt=system, prompt=prompt,
                    max_tokens=output_limit,
                )
            text = resp.completion_text
            if not text or not text.strip():
                raise ReportGenerationError("模型没有返回可读内容。")
            return text.strip()

        ident = report["id"]
        try:
            body = await summarize(call_model, report, rows)
        except asyncio.CancelledError:
            await asyncio.to_thread(self._store.finish, ident, "failed", None, "插件重载，生成已中断。")
            raise
        except TimeoutError:
            await asyncio.to_thread(self._store.finish, ident, "failed", None, "模型请求超时，请重试或缩短统计范围。")
        except ReportGenerationError as exc:
            await asyncio.to_thread(self._store.finish, ident, "failed", None, str(exc))
        except Exception as exc:  # noqa: BLE001 - providers expose different SDK errors
            logger.warning(f"{PLUGIN_NAME}: 报告 {ident} 的模型请求失败 ({type(exc).__name__})")
            await asyncio.to_thread(self._store.finish, ident, "failed", None, "模型调用失败，请检查 AstrBot 的模型配置、额度或上下文上限。")
        else:
            await asyncio.to_thread(self._store.finish, ident, "completed", body, None)
