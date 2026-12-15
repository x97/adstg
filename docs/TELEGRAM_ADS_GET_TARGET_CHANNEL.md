# Telegram 官方 Ads API：`getTargetChannel` 接口文档

> 官方文档入口：<https://ads.telegram.org/docs/api>（需登录 Telegram Ads 账号）
> API 基地址：`https://promoteapi.telegram.org`
> 本项目封装位置：`app/channel_tool/ads_api.py` → `AdsApiClient.get_target_channel()`

## 1. 用途

验证 / 解析一个公开 Telegram 频道，供 Telegram Ads 定向使用，返回该频道的数字 ID、标题、用户名和头像地址。用于“目标频道”或“排除频道受众”前，确认频道存在、公开且满足投放条件。

**Telegram 官方没有批量验证接口**：一次请求只能验证 **1 个** 频道。要一次验证 100 个频道，需要由调用方并发发起 100 次 `getTargetChannel` 请求（本项目服务端用 `asyncio.gather` 并发调用并做了 300 秒缓存）。

## 2. 获取 API Token

1. 登录 <https://ads.telegram.org/account/api>（用 Telegram 账号确认）
2. 创建 API access token
3. 调用时放在请求头：`Authorization: Bearer <token>`

> 这是 Telegram Ads API token，不是 BotFather 的机器人 token。

## 3. 请求

- **方法**：`POST`
- **URL**：`https://promoteapi.telegram.org/getTargetChannel`
- **请求头**：
  - `Authorization: Bearer <token>`
  - `Content-Type: application/json`
  - `Accept: application/json`
- **请求体（JSON）**：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `channel_id` | string | 是 | 公开频道用户名，格式 `@username`（不是数字 ID） |
| `for_excluding` | boolean | 否 | 用于“排除频道受众”校验时传 `true`；普通目标频道不传 |

### curl 示例

```bash
curl -X POST 'https://promoteapi.telegram.org/getTargetChannel' \
  -H 'Authorization: Bearer <你的 Ads API token>' \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json' \
  -d '{"channel_id":"@telegram"}'
```

排除频道场景：

```bash
curl -X POST 'https://promoteapi.telegram.org/getTargetChannel' \
  -H 'Authorization: Bearer <你的 Ads API token>' \
  -H 'Content-Type: application/json' \
  -d '{"channel_id":"@channel_username","for_excluding":true}'
```

## 4. 响应

### 成功

```json
{
  "ok": true,
  "result": {
    "channel_id": -1001005640892,
    "title": "Telegram News",
    "username": "telegram",
    "photo_url": "https://t.me/i/userpic/320/abc.svg"
  }
}
```

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `ok` | boolean | `true` 表示成功 |
| `result.channel_id` | integer | 频道数字 ID（可能带 `-100` 前缀，需用 64 位整数保存） |
| `result.title` | string | 频道标题 |
| `result.username` | string | 频道用户名（不含 `@`） |
| `result.photo_url` | string | 频道头像地址，可能为空 |

### 失败

```json
{
  "ok": false,
  "error": "CHANNEL_TOO_SMALL"
}
```

限流时可能附带 `retry_after`（秒）：

```json
{
  "ok": false,
  "error": "RATE_LIMIT",
  "retry_after": 60
}
```

常见错误码：

| `error` | 含义 |
| --- | --- |
| `CHANNEL_TOO_SMALL` | 频道订阅人数不足 1000，不满足 Telegram Ads 投放频道门槛 |
| `CHANNEL_ID_INVALID` | 频道链接 / 用户名无效，需使用公开频道 `@username` |
| `CHANNEL_ID_UNKNOWN` | 无法识别该频道（先确认能否用 `@username` 解析） |
| `CHANNEL_NOT_FOUND` | 找不到该频道，确认它是公开频道 |
| `CHANNEL_PRIVATE` | 私有频道不能作为投流目标 |
| `CHANNEL_BANNED` | 该频道已被限制，不能作为投流目标 |
| `ACCESS_TOKEN_REQUIRED` / `ACCESS_TOKEN_INVALID` / `AUTH_REQUIRED` | token 缺失、无效或过期 |
| `ACCESS_DENIED` / `FORBIDDEN` / `NOT_ENOUGH_RIGHTS` | token 无权限访问该广告账号 |
| `RATE_LIMIT` / `TOO_MANY_REQUESTS` / `FLOOD_WAIT` | 请求过于频繁，按 `retry_after` 稍后重试 |

## 5. Python 调用示例

```python
import asyncio
import httpx

BASE_URL = "https://promoteapi.telegram.org"
API_TOKEN = "<你的 Ads API token>"


async def get_target_channel(
    client: httpx.AsyncClient, username: str, *, for_excluding: bool = False
) -> dict:
    if not username.startswith("@"):
        username = f"@{username}"
    body = {"channel_id": username}
    if for_excluding:
        body["for_excluding"] = True
    response = await client.post(
        f"{BASE_URL}/getTargetChannel",
        headers={
            "Authorization": f"Bearer {API_TOKEN}",
            "Accept": "application/json",
        },
        json=body,
    )
    payload = response.json()
    if payload.get("ok") is True:
        return payload["result"]
    raise RuntimeError(payload.get("error") or "UNKNOWN")


async def verify_many(usernames: list[str], concurrency: int = 5) -> list[dict]:
    semaphore = asyncio.Semaphore(concurrency)
    async with httpx.AsyncClient(timeout=30.0) as client:
        async def one(name: str) -> dict:
            async with semaphore:
                try:
                    return {
                        "channel": name,
                        "ok": True,
                        "data": await get_target_channel(client, name),
                    }
                except Exception as exc:  # noqa: BLE001
                    return {"channel": name, "ok": False, "error": str(exc)}

        return await asyncio.gather(*(one(name) for name in usernames))
```

## 6. 本项目的调用位置

- `app/channel_tool/ads_api.py`：`get_target_channel()` 负责发送 `POST /getTargetChannel`；认证、错误码映射和代理在该文件的 `call()` 中处理
- `app/channel_tool/ads_service.py`：`resolve_channels()` 解析一批 `@username`，用 `asyncio.gather` 并发调用并缓存成功结果 300 秒；`for_excluding=True` 时把该参数透传给 Telegram
- 机器人解析对应官方方法 `POST /getTargetBot`，请求体 `{"bot_id": "@bot_username"}`
