# 频道验证（批量解析）接口文档

## 1. 概述

频道验证接口用于批量校验 Telegram 公开频道 / 公开机器人链接，并返回可用的频道信息（名称、数字 ID、用户名、头像）以及逐条的失败原因。底层由服务端调用 Telegram 官方 Ads API：

- 频道：`getTargetChannel`（`for_excluding=true` 时用于排除受众频道校验）
- 机器人：`getTargetBot`

一次请求最多可验证 **100 个频道**（`kind=channels`）或 **20 个机器人**（`kind=bots`）。验证失败不会中断整批请求：合法且解析成功的放在 `channels`，失败的放在 `errors`，由调用方按条目展示。

> 对应的管理后台接口为 `POST /api/ads/channels/resolve`，见文末附录。

## 2. 接口地址

| 项目 | 说明 |
| --- | --- |
| 方法 | `POST` |
| 路径 | `/portal/api/targets/resolve` |
| 线上示例 | `https://www.adstg.org/portal/api/targets/resolve` |
| 请求格式 | `Content-Type: application/json` |
| 响应格式 | `application/json` |

## 3. 认证方式

用户中心接口使用登录会话 Cookie：

- Cookie 名称：`tg_portal_session`（`HttpOnly`，`SameSite=Lax`，HTTPS 下带 `Secure`）
- 获取方式：在用户中心 `/portal` 通过 Telegram 授权登录，或在 Telegram Mini App 中用 `initData` 自动登录；登录成功后由服务端写入 Cookie
- 未携带 Cookie 或会话过期：返回 HTTP `401`，错误码 `PORTAL_UNAUTHORIZED`
- 账号被停用：返回 HTTP `403`，错误码 `PORTAL_USER_BLOCKED`

浏览器端使用 `fetch` 时需带 `credentials: "same-origin"`（同源调用默认已携带 Cookie）。

## 4. 请求参数（Request Body）

| 字段 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `targets` | string | 是 | — | 待验证的频道 / 机器人链接，多个链接用换行、空格、逗号（`,` / `，`）或分号（`;` / `；`）分隔。长度 1–20000 字符 |
| `kind` | string | 否 | `channels` | 验证对象类型：`channels`（频道）或 `bots`（机器人） |
| `for_excluding` | boolean | 否 | `false` | 仅对 `kind=channels` 生效。`true` 表示该频道用于“排除频道受众”，调用 Ads API 时传 `for_excluding=true` |

### 4.1 `targets` 支持的链接格式

每个链接会被规范化成 `@username`：

- `@username`
- `https://t.me/username`、`t.me/username`
- `https://telegram.me/username`、`https://telegram.dog/username`
- 帖子链接，如 `https://t.me/username/123`（自动取用户名部分，忽略帖子 ID、查询参数 `?` 和锚点 `#`）

限制与规则：

- 仅支持公开用户名：以字母开头，后跟字母/数字/下划线，总长度 4–32 位（正则 `^[A-Za-z][A-Za-z0-9_]{3,31}$`）
- 不支持私有邀请链接：`t.me/+...`、`t.me/joinchat/...`、`t.me/c/...` 等
- 重复链接按用户名大小写不敏感去重，`requested` 为去重后的数量
- 数量上限：`kind=channels` 单次最多 **100** 个；`kind=bots` 单次最多 **20** 个

### 4.2 请求示例

频道验证：

```bash
curl -X POST 'https://www.adstg.org/portal/api/targets/resolve' \
  -H 'Content-Type: application/json' \
  -b 'tg_portal_session=<你的会话 Cookie>' \
  -d '{
    "targets": "https://t.me/channel_one\n@channel_two\nhttps://t.me/channel_three/123",
    "kind": "channels",
    "for_excluding": false
  }'
```

排除频道受众验证：

```json
{
  "targets": "@excluded_channel_a\n@excluded_channel_b",
  "kind": "channels",
  "for_excluding": true
}
```

机器人验证：

```json
{
  "targets": "https://t.me/BotFather",
  "kind": "bots"
}
```

批量 100 个频道示例（换行分隔）：

```json
{
  "targets": "@channel_000\n@channel_001\n...\n@channel_099",
  "kind": "channels"
}
```

## 5. 响应说明

### 5.1 通用响应包裹

成功：

```json
{
  "ok": true,
  "data": { ... }
}
```

失败（整体请求错误）：

```json
{
  "ok": false,
  "error": {
    "code": "ADS_CHANNEL_LIMIT",
    "message": "目标频道最多 100 个",
    "details": {}
  }
}
```

`details` 仅部分错误返回，可能不存在。

### 5.2 频道验证响应（`kind=channels`）

```json
{
  "ok": true,
  "data": {
    "requested": 3,
    "channels": [
      {
        "channel": "@channel_one",
        "channel_id": 1234567890,
        "title": "Channel One",
        "username": "channel_one",
        "photo_url": "https://t.me/i/userpic/320/xxx.jpg",
        "ok": true
      },
      {
        "channel": "@channel_three",
        "channel_id": 1234567891,
        "title": "Channel Three",
        "username": "channel_three",
        "photo_url": "",
        "ok": true
      }
    ],
    "errors": [
      {
        "channel": "@channel_two",
        "code": "CHANNEL_TOO_SMALL",
        "message": "目标频道订阅人数不足 1000；Telegram Ads 要求投放频道至少有 1000 订阅者",
        "ok": false
      }
    ]
  }
}
```

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `requested` | integer | 解析并去重后的待验证数量 |
| `channels` | array | 验证成功的频道列表 |
| `channels[].channel` | string | 规范化后的 `@username` |
| `channels[].channel_id` | integer | Telegram 频道数字 ID（来自 Ads API） |
| `channels[].title` | string | 频道标题；Ads API 未返回时回退为 `@username` |
| `channels[].username` | string | 频道用户名，不含 `@` |
| `channels[].photo_url` | string | 频道头像地址，可能为空字符串 |
| `channels[].ok` | boolean | 恒为 `true` |
| `errors` | array | 验证失败的频道列表，逐条给出原因 |
| `errors[].channel` | string | 规范化后的 `@username` |
| `errors[].code` | string | 失败错误码（见 5.4 / 5.5） |
| `errors[].message` | string | 面向用户的中文失败原因 |
| `errors[].ok` | boolean | 恒为 `false` |

### 5.3 机器人验证响应（`kind=bots`）

```json
{
  "ok": true,
  "data": {
    "requested": 1,
    "channels": [
      {
        "channel": "@BotFather",
        "bot": "@BotFather",
        "bot_id": 93372553,
        "title": "BotFather",
        "username": "BotFather",
        "photo_url": "",
        "kind": "bot",
        "ok": true
      }
    ],
    "errors": [
      {
        "channel": "@missing_bot",
        "code": "BOT_NOT_FOUND",
        "message": "找不到该机器人，请确认它是公开机器人",
        "ok": false
      }
    ],
    "kind": "bots"
  }
}
```

机器人响应与频道响应结构一致，额外字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `channels[].bot` | string | 与 `channel` 相同，机器人 `@username` |
| `channels[].bot_id` | integer | 机器人数字 ID |
| `channels[].kind` | string | 固定为 `"bot"` |
| `data.kind` | string | 固定为 `"bots"`（频道响应没有该字段） |

## 6. 错误码

### 6.1 整体请求错误（HTTP 非 200，`ok=false`）

| HTTP | `code` | 说明 |
| --- | --- | --- |
| 401 | `PORTAL_UNAUTHORIZED` | 未登录或会话已过期，请重新登录用户中心 |
| 403 | `PORTAL_USER_BLOCKED` | 用户账号已被停用 |
| 400 | `PORTAL_TARGET_TYPE_INVALID` | `kind` 不是 `channels` 或 `bots` |
| 400 | `ADS_CHANNELS_REQUIRED` | `targets` 中没有可解析的频道链接 |
| 400 | `ADS_CHANNEL_INVALID` | 存在格式非法或不支持的频道链接（如私有邀请链接、用户名不合法） |
| 400 | `ADS_CHANNEL_LIMIT` | `kind=channels` 时单次超过 100 个频道 |
| 400 | `ADS_BOTS_REQUIRED` | `kind=bots` 时 `targets` 为空 |
| 400 | `ADS_BOT_INVALID` | 存在格式非法或不支持的机器人链接 |
| 400 | `ADS_BOT_LIMIT` | `kind=bots` 时单次超过 20 个机器人 |
| 409 | `PORTAL_NO_ADS_ACCOUNT` | 服务端暂无可用的投流账号 |
| 503 | `PORTAL_ADS_UNAVAILABLE` | 投流服务不可用，请稍后重试 |
| 503 | `PORTAL_UNAVAILABLE` | 用户中心服务或数据库未初始化 |
| 422 | `INVALID_REQUEST` | 请求参数不合法（如 `targets` 为空、超过 20000 字符、字段类型错误） |
| 500 | `INTERNAL` | 服务内部错误 |

> 注意：格式非法或超过上限属于**整批错误**，此时不会返回部分成功结果。调用方应先在本地校验链接格式 / 数量，或对错误逐条降级处理。

### 6.2 单条频道验证失败（在 `data.errors[].code` 中返回，HTTP 仍为 200）

| `code` | 说明 |
| --- | --- |
| `CHANNEL_TOO_SMALL` | 频道订阅人数不足 1000，不满足 Telegram Ads 投放频道门槛 |
| `CHANNEL_ID_INVALID` | 频道链接无效，请使用公开频道 `@username` |
| `CHANNEL_ID_UNKNOWN` | 无法识别该频道，请先确认频道链接 |
| `CHANNEL_NOT_FOUND` | 找不到该频道，请确认它是公开频道 |
| `CHANNEL_PRIVATE` | 私有频道不能作为投流目标 |
| `CHANNEL_BANNED` | 该频道已被限制，不能作为投流目标 |
| `ADS_TOKEN_INVALID` / `ADS_NETWORK_ERROR` 等 | 上游 Ads API 或网络错误；整批条目都会以相应错误码失败 |

### 6.3 单条机器人验证失败（在 `data.errors[].code` 中返回，HTTP 仍为 200）

| `code` | 说明 |
| --- | --- |
| `BOT_ID_INVALID` | 机器人链接无效，请使用 `@username` 或 `t.me` 机器人链接 |
| `BOT_ID_UNKNOWN` | 无法识别该机器人，请先确认机器人用户名 |
| `BOT_NOT_FOUND` | 找不到该机器人，请确认它是公开机器人 |
| `BOT_PRIVATE` | 私有机器人不能作为投流目标 |
| `BOT_BANNED` | 该机器人已被限制，不能作为投流目标 |

## 7. 接口说明（实现行为）

1. **单账号解析**：接口从已配置的投流账号中取第一个可用 Ads 账号发起 `getTargetChannel` / `getTargetBot` 查询。
2. **并发处理**：同一批次内的链接通过 `asyncio.gather` 并发解析，结果保持输入顺序分别归入成功 / 失败列表。
3. **缓存**：解析成功的频道 / 机器人按 `(Ads 账号 ID, 小写 @username, for_excluding)` 在内存缓存 **300 秒**；失败结果不缓存。重复调用相同链接不会重复请求 Ads API。
4. **返回语义**：
   - `channels` 与 `errors` 互斥，同一个规范化 `@username` 只会出现在其中一处。
   - `requested` 等于去重后的链接数；`channels.length + errors.length` 应与 `requested` 一致。
   - 频道验证使用官方 `getTargetChannel`；`for_excluding=true` 时会带上 `for_excluding` 参数，用于排除受众场景。
5. **用户中心使用位置**：
   - `Channels` 投放目标：解析目标频道，前端仍限制最多选择 20 个（`create_order` 服务端也校验最多 20 个）
   - `Users` 投放目标：解析“目标频道受众”和“排除频道受众”，两类合计最多 20 个；单次解析调用最多可提交 100 个链接。
6. **推荐前端接入方式**：
   - 用户粘贴一批链接后调用一次本接口，按 `channels` 渲染可删除的频道气泡，按 `errors` 在输入框下方逐条展示失败原因，并把失败链接保留在输入框中供用户修改；
   - 新增单个链接时可只提交新增部分，已解析频道由调用方本地维护并去重；
   - 校验成功后，创建订单时将频道的 `@username` 列表（目标频道受众 / 排除频道受众）写入 `target_config.channel_ids` / `target_config.exclude_channel_ids`。
7. **安全注意**：接口不返回 Ads token、Ads 账号信息或上游原始响应，只返回面向用户的频道基础信息与错误原因。

## 8. 附录：管理后台接口 `POST /api/ads/channels/resolve`

管理后台（`/tgadmin`）使用同一套底层解析能力，用于投流创建页的推广链接 + 目标频道解析。

- 认证：管理后台登录会话 Cookie `channel_tool_session`（通过 `/api/auth/login` 密码登录或 Telegram 授权登录获得）；未登录返回 `401 UNAUTHORIZED`
- 请求体：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `account_id` | string | 是 | 广告账号 ID |
| `promote_url` | string | 否 | 推广链接（频道 / 机器人 / 普通网址），用于解析名称和头像 |
| `channels` | string | 否 | 目标频道链接，分隔规则同 4.1；当前离线上限 20 个 |

- 响应 `data`：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `promote` | object \| null | 推广对象信息（`channel` / `kind` / `title` / `username` / `photo_url`，机器人还包含 `bot_id`） |
| `promote_error` | object \| null | 推广对象解析失败时的 `{code, message}` |
| `targets` | array | 解析成功的目标频道（字段同 5.2 的 `channel` / `kind` / `channel_id` / `title` / `username` / `photo_url`） |
| `target_errors` | array | 解析失败的目标频道（`{channel, code, message}`） |
| `resolved_at` | string | ISO 8601 解析时间 |
