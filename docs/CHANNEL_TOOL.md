# adstg（Telegram 增长工作台）

一个独立的本地网页工具，用 **Telethon 用户账号**完成：

- **同时登录多个已有 Telegram 账号**，账号之间独立连接、独立数据库会话、独立操作锁
- 汇总列出所有账号的**可管理频道**（账号是创建者或管理员），按 channel_id 去重
- 创建频道时**选择由哪个账号创建**
- 本地 SQLite 数据库记录频道的**创建者账号**、管理账号和最后转让信息
- 频道列表 → 详情页 → 修改名称/简介/头像
- 在详情页把频道转让给指定 `@username`；**目标必须已经在频道里**，工具不自动邀请非成员
- 转让时如所有者账号开启两步验证，需要输入该账号的 2FA 密码
- **机器人管理**：通过所有者账号驱动 BotFather 创建机器人，管理名称/落地页简介/关于/头像/落地页图，查看/复制/重新生成 token，并转让机器人
- **Telegram Ads 投流**：通过官方 Ads API 接入一个或多个广告账号，汇总广告状态、投放数据、花费/余额和审核拒审原因，支持创建投流、暂停/恢复/提交审核
- **定时内容**：复用 PostgreSQL 中的主题/内容，创建间隔/每周/每月计划，用频道所有者/管理员账号自动发帖，支持预览、立即发送、暂停/恢复和发送历史
- **克隆机器人**：在网页创建、启停、删除克隆机器人并选择主题，运行在网页进程内
- **左侧菜单 + 懒加载**：页面打开时只加载账号和频道列表；定时内容、机器人、克隆、投流、账号配置在首次切换对应 Tab 时加载，避免打开页面就请求全部接口

> 不在范围内：自动注册 Telegram 用户账号。注册需要手机号和短信验证码，批量自动注册通常违反 Telegram 服务条款。请先在官方客户端注册好账号，再用本工具登录管理。（自动注册的是 my.telegram.org 的 **API 应用**，见 1.2。）

## 前置条件

1. Python 3.12+，使用项目 venv。
2. 在 <https://my.telegram.org> 创建应用，拿到 `api_id` 和 `api_hash`；也可以在「账号 → Telegram 账号 → Telegram API 应用」里自动注册（见 1.2）。
3. 已注册好的多个 Telegram 账号；每个账号第一次都需要单独输入手机号、验证码和（如有）两步验证密码。
4. 要转让频道时，目标用户必须**已经是频道成员**；可让目标先加入频道，或由你手动邀请。

## 配置

在项目根目录的 `.env` 中增加：

```env
TG_API_ID=123456
TG_API_HASH=0123456789abcdef0123456789abcdef

# 留空则每次启动随机生成一个网页访问密码并打印到终端
CHANNEL_TOOL_PASSWORD=
CHANNEL_TOOL_HOST=127.0.0.1
CHANNEL_TOOL_PORT=8090
# Telegram 授权登录使用；必须与 BotFather /setdomain 一致
CHANNEL_TOOL_PUBLIC_URL=https://adstg.example.com
# 已启用 Telegram 登录后仍保留密码登录（应急用）
CHANNEL_TOOL_PASSWORD_LOGIN_ALWAYS=false
CHANNEL_TOOL_SESSION_DIR=data/channel_tool
CHANNEL_TOOL_DB_PATH=data/channel_tool/channel_tool.db
CHANNEL_TOOL_AUTH_TTL_HOURS=168
CHANNEL_TOOL_SYNC_CONCURRENCY=3
CHANNEL_TOOL_AUTO_CONNECT=true
# 自动注册 my.telegram.org 应用时使用的代理（可选；留空回退 TELEGRAM_PROXY）
TELEGRAM_APP_PROXY=

# 定时内容（复用原 Bot 的 PostgreSQL）
DATABASE_URL=postgresql+asyncpg://autotg:autotg@localhost:5432/autotg
IMAGE_STORAGE_DIR=data/images
SCHEDULER_INTERVAL_SECONDS=15
ADMIN_ENABLE_SCHEDULER=true

# SQLite 凭据加密；留空回退到 CLONE_TOKEN_KEY，设置后必须长期稳定
TOKEN_ENCRYPTION_KEY=
CLONE_TOKEN_KEY=

# Telegram Ads（可选；默认直连官方 API）
# TELEGRAM_ADS_PROXY=http://127.0.0.1:7897
```

说明：

- `TG_API_ID` / `TG_API_HASH` 是**应用凭据**，不是 bot token；不要提交到仓库。
- `TELEGRAM_PROXY` 复用现有配置，例如 `http://127.0.0.1:7897`；支持 `http://`、`socks5://`、`socks4://`。
- `CHANNEL_TOOL_PASSWORD` 是**网页访问密码**，和 Telegram 两步验证密码不是一回事。
- `CHANNEL_TOOL_SESSION_DIR` 存放进程实例锁，并兼容迁移旧的 `.session` 文件；新的登录会话保存在 SQLite 的 `telegram_sessions` 表里。
- `CHANNEL_TOOL_DB_PATH` 存放本地 SQLite 元数据（账号显示信息、频道、创建者、成员关系、最后转让记录）、Telethon 登录会话、机器人记录和 token、Telegram Ads token，以及智谱 AI token。**数据库包含账号凭据、机器人 token、广告投放权限和 AI 额度**；请保持文件 `0600` 并纳入备份，不要复制到不受信任的位置。
- 上述 SQLite 敏感字段（会话字符串、手机号、API Hash、Bot/Ads/AI/引流 Token）使用 AES-SIV 加密，密钥来自 `TOKEN_ENCRYPTION_KEY`，留空时回退到 `CLONE_TOKEN_KEY`。更换密钥会导致旧数据无法解密。
- 登录会话只在验证码和两步验证都成功后写入数据库；取消登录、验证码错误、登录失败都不会留下 `.session` 文件或数据库会话。
- 旧版本留下的 `.session` 文件会在下一次成功连接时自动迁移到数据库并删除；已失效的会话会自动清理。
- `CHANNEL_TOOL_AUTO_CONNECT=true` 时启动后会在后台自动连接已保存账号；连接失败的账号会在页面上标记，可重新登录。
- 默认只监听 `127.0.0.1`。监听非本机地址必须显式设置至少 8 位 `CHANNEL_TOOL_PASSWORD`，否则拒绝启动。
- 工具带**进程实例锁**；同一个会话目录同时只能运行一个工具进程，避免两个进程操作同一批账号。
- `DATABASE_URL` 指向已有 PostgreSQL；主题、版本、内容、计划、发送历史都在这里。频道/账号仍以 SQLite 为准。
- `ADMIN_ENABLE_SCHEDULER=true` 时启动后自动发送；设为 `false` 只管理账号和频道，不跑调度器。
- 首次使用定时内容前必须运行 `python scripts/apply_migrations.py`，新增 `channels.posting_transport` 列。

## 安装与启动

```bash
cd /Users/aa/Documents/AutoTgPost
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m app.channel_tool
```

启动后终端输出：

```text
Telegram 频道工具已启动
  地址：http://127.0.0.1:8090
  网页访问密码（本次运行随机生成）：...
```

打开浏览器地址，输入访问密码。可临时改地址/端口：

```bash
.venv/bin/python -m app.channel_tool --host 127.0.0.1 --port 8090
```

> 只运行一个 worker、一个进程。多账号连接、待验证状态、操作锁和进程实例锁都是进程内状态。

## 使用流程

### 1. 添加账号（可添加多个）

1. 在“账号”区点“添加账号”。
2. 填会话名（例如 `acc1`、`acc2`，只能包含字母、数字、`_`、`-`，最多 32 位）和手机号（国际格式，例如 `+8613800138000`）。
3. 发送验证码，输入 Telegram 收到的验证码。
4. 如账号开启了两步验证，再输入 Telegram 两步验证密码。
5. 登录成功后账号会保持连接；会话写入 SQLite 数据库（只有登录成功才写入）。
6. 重复以上步骤添加其他账号。

账号列表会显示：

- 已连接 / 待验证码 / 待两步验证 / 连接中 / 已保存 / 缺少登录会话 / 会话失效 / 异常
- Telegram 名称、`@username`、数字 ID、手机号掩码、是否开启 2FA、上次同步时间
- 操作：连接、断开、继续验证、重新登录、删除会话

账号可以同时在线；同一 `tg_user_id` 不允许重复添加。

### 1.1 Telegram 授权登录（可选）

网页密码登录之外，可以启用 Telegram 授权登录：

1. 准备一个 BotFather 机器人；
2. 在 BotFather 对该机器人执行 `/setdomain`，填写网页域名（不带 `https://`）；
3. `.env` 设置 `CHANNEL_TOOL_PUBLIC_URL=https://你的域名` 并重启；
4. 左侧进入「授权登录」，直接粘贴 Bot Token，填写允许登录的 Telegram 用户 ID（可用 `@userinfobot` 查询），保存；
5. 退出登录后访问首页，默认进入 Telegram 授权登录；密码登录只保留在 `/tgadmin/passwd_login`，不会出现在默认登录页。

Token 会先通过 Bot API `getMe` 校验，再加密保存到 SQLite。只有允许列表中的用户 ID 能登录；未配置 Token 或允许列表为空时，Telegram 按钮不会显示，密码登录可用。两者都配置后，登录页只显示 Telegram 授权登录，密码登录自动关闭；清除 Token 或临时设置 `CHANNEL_TOOL_PASSWORD_LOGIN_ALWAYS=true` 可恢复密码登录。OAuth 返回的签名数据位于 URL fragment，由 `telegram-callback.js` 读取后提交到服务端做 HMAC-SHA256 校验。

这个机器人同时负责用户端 `/start`：私聊收到 `/start` 后回复「你好：昵称 / 账户余额」，并提供「启动小程序」「电脑访问」「联系客服」按钮；「电脑访问」是回调按钮，点击后由机器人发送提示，让用户在电脑端浏览器打开网址，不会直接弹出链接。小程序地址由 `PORTAL_MINIAPP_URL` 配置（默认 `https://t.me/adstgorgbot/miniapp`），电脑端地址由 `PORTAL_WEBSITE_URL` 配置（默认 `https://www.adstg.org`），客服地址由 `SUPPORT_USERNAME` 生成。机器人使用长轮询，不能与 webhook 同时使用；修改 Token 后服务会自动重启轮询。

### 1.2 自动注册 API 应用（可选）

Telegram 账号 Tab 下方的「Telegram API 应用」可以免去手动打开 my.telegram.org：

1. 填手机号，点「获取 / 注册 API 凭据」。
2. 如果该手机号在本站注册过，会直接返回已保存的 `api_id` / `api_hash`，不会再次登录 Telegram。
3. 否则 Telegram 会把验证码发到该账号已登录的客户端（不是短信）；输入验证码后，服务器用 **Playwright + Chromium 模拟浏览器点击**，自动登录 my.telegram.org、填写应用信息并点击创建。
4. 如果该账号在 Telegram 上已有应用，会直接读取并保存它的凭据，不再重复创建。
5. 结果里的「填入添加账号表单」可把凭据带回添加账号流程。

手机号、`api_hash` 加密保存在本机 SQLite 的 `telegram_api_apps` 表；自动生成的应用名称、短名、平台、描述等注册信息只保存下来，不在网页展示。自动注册依赖服务器能访问 `my.telegram.org`，服务器需安装 Playwright 的 Chromium（部署脚本会自动下载到 `data/playwright`）。如果 Telegram 对机房 IP 返回 `Too many attempts`，可配置 `TELEGRAM_APP_PROXY` 使用住宅出口，并等待 8–24 小时后再试一次；也可以改用手动注册。

### 2. 同步并查看全部频道

- 启动后自动连接已保存账号；点“同步频道”或“刷新 / 同步”触发一次全量同步。
- 工具会逐个账号拉取可管理频道，汇总到“全部频道”，按 channel_id 去重。
- 同一频道被多个账号管理时只显示一行，列出所有管理账号。
- 每行显示：频道名称、`@username` / ID、类型、创建者账号（推断的会标“（推断）”）、当前所有者、管理账号、转让状态。
- 支持按账号筛选。
- 同步失败的账号会单独提示，其他账号的数据仍然显示；失败的账号保留上次同步的数据。
- 同步时会把每个频道的简介和头像一并拉取并写入本地 SQLite；之后打开列表/详情不再请求 Telegram（旧数据第一次打开详情时会懒加载一次并入库）。
- 每行右侧的刷新按钮只刷新该频道：重新拉取名称、`@username`、类型、简介和头像并更新数据库与页面。
- 每行有“最近帖子”按钮：打开只读弹窗，按 Telegram 频道样式显示最近 10 条已发布帖子
  （相册合并为一条，支持文字格式、照片、视频封面、文件卡片；点击跳转 t.me 原帖）。
  读取使用该频道当前的创建者/管理员账号，创建者不可用时自动回退到管理员；只读、
  不写入数据库，不做后台抓取。

### 3. 创建频道

- 进入“创建频道”，选择**由哪个已连接账号创建**。
- 填写名称（1–128 字符）、简介（可选，≤255 字符）、类型（广播频道 / 超级群组）。
- 一次只创建一个频道。
- 创建成功后：当前选中账号自动成为频道所有者（最高权限管理员），无需再添加；数据库记录 `creator_session` 为该账号，来源标记 `tool`。
- 新频道会出现在全部频道列表，可直接进入详情页。

### 4. 频道详情与修改

- 在频道列表点“详情”进入详情页。
- 页面按 Telegram 频道编辑页的思路展示：顶部是大头像（右下角相机按钮），下面是名称、简介、公开链接、头像设置行。
- **名称、简介、公开链接、头像各有独立的“编辑”按钮**，每次只提交一个字段：
  - 名称/简介/链接使用小弹窗编辑，保存后立即生效
  - 链接编辑弹窗和链接行都有“检查”按钮，可先检查 username 是否可用
  - 头像弹窗支持预览：打开时显示当前频道头像；选择本地图片后先本地预览，点“保存头像”才上传
- 修改使用**当前所有者账号**；所有者未连接时，点击编辑会尝试自动连接。
- 简介不会通过留空来清空；链接留空不会移除现有公开链接。
- 没有已管理所有者时，修改/转让按钮不可用。

### 5. 转让频道

1. 在频道详情页点 **“转让频道”** 按钮，打开转让弹窗。
2. 输入目标用户的 `@username`。
3. 如果所有者账号开启了两步验证，填写**所有者账号**的 2FA 密码（不是目标用户的）。
4. 勾选不可撤销确认并提交。
5. 后端按顺序：
   - 确认当前账号仍是频道所有者
   - 用所有者账号解析目标用户
   - 用 `GetParticipantRequest` 检查目标是否已在频道
   - 不在：返回 `TARGET_NOT_IN_CHANNEL`，提示先让对方加入频道；**不会自动邀请**
   - 在：检查 2FA 是否必填；缺密码时不提权
   - 把目标提升为最高权限管理员（Telegram 转让要求）
   - 调用 `editChatCreator` / 旧版 `editCreator` 转让
6. 成功后数据库记录 `transferred_to_username`、`transferred_to_user_id`、`transferred_at`；如果目标是已管理账号，其成员关系会立即成为所有者。
7. **转让不可撤销**。如果已经提权但最后一步失败（例如 2FA 密码错误），会返回 `TRANSFER_PROMOTED_BUT_FAILED`，提示“目标已设为管理员但频道未转让”，不会自动降权，请核实后重试或手动处理。

### 6. 机器人管理

BotFather 没有官方 API。本工具用**机器人所有者的 Telethon 账号**驱动 BotFather 聊天来完成创建、重新生成 token 和转让；资料修改则走官方 Bot API。BotFather 的回复和按钮文案可能变化，这一步比普通 Bot API 操作更脆弱，超时或失败时会返回明确错误，可稍后重试。

#### 创建机器人

1. 左侧菜单进入 **“机器人”**，点 **“创建机器人”**。
2. 选择创建账号（必须是**已连接**的账号），填写机器人名称和 username。
3. username 必须以 `bot` 结尾，只能包含字母、数字和下划线，且全局唯一。
4. 工具依次发送 `/newbot`、名称、username，并从 BotFather 回复中提取 token；通常需要几秒到几十秒。
5. 创建成功后 token 会显示并保存在本地 SQLite；可立即复制，也可稍后在详情页查看。BotFather 的对话里也会保留 token 消息，建议之后在 Telegram 中删除该消息。
6. 如果提示等待 BotFather 超时，先到 BotFather 聊天确认机器人是否已经创建，再决定是否重试，避免重复占用 username。
7. 如果 BotFather 已创建但 Bot API `getMe` 暂时失败，机器人仍会保存，详情页会提示；稍后刷新即可。

#### 修改资料（Bot API）

机器人详情页把资料拆成独立设置行，每项单独保存：

- **机器人头像**：Bot API `setMyProfilePhoto` 静态图，**必须是 JPG、≤10 MB**；建议 512×512 正方形，显示为圆形裁剪。
- **名称**：1–64 字符，`setMyName`
- **落地页简介**：0–512 字符，`setMyDescription`，用户第一次打开机器人时看到
- **关于**：0–120 字符，`setMyShortDescription`，机器人资料页的 About
- **落地页图（Description Picture）**：显示在落地页简介上方（“What can this bot do?” 区块），由 BotFather 的 **Edit Bot → Edit Description Picture** 设置。BotFather 要求静态图**严格为 640×360**（也支持 320×180 / 640×360 / 960×540 的 GIF；本工具当前只支持静态 JPG/PNG，GIF 会在浏览器中取第一帧转成 640×360 JPG）。网页会自动居中裁剪为 640×360 JPG；也可以直接调用接口上传，但必须正好 640×360。可点“移除落地页图”使用 BotFather 的 `/empty` 删除。

名称/落地页简介/关于/头像只使用 bot token，**不需要所有者账号在线**；落地页图通过 BotFather 的聊天菜单设置，**需要所有者账号在线**。

#### 查看、复制和重新生成 token

- 详情页的 token 默认打码；点“显示”或“复制”会通过已登录的网页会话读取。
- **重新生成 token** 需要所有者账号在线，会走 BotFather 的 `/token` 流程并确认 revoke；旧 token 立即失效，使用旧 token 的程序（包括旧 Bot 运行时）会停止工作。
- token 存放在本地 SQLite（文件权限 `0600`），不会写入日志，也不会出现在机器人列表 API 响应中。bot token 与登录会话一样，使用 `TOKEN_ENCRYPTION_KEY`（或 `CLONE_TOKEN_KEY`）加密后落盘；它仍然是最敏感的凭据，请勿截图、提交或发送到公开聊天。

#### 转让机器人

1. 在机器人详情页点 **“转让机器人”**，输入目标用户 `@username` 和所有者账号的两步验证密码。
2. 前置条件（Telegram/BotFather 强制）：
   - 目标用户**必须先启动过该机器人**（不是仅添加到联系人）；
   - 所有者账号已开启两步验证，并且开启时间超过 7 天；
   - 所有者账号当前设备登录超过 24 小时；
   - 所有者提供正确的 2FA 密码。
3. 工具通过 BotFather 的 `/mybots` → 选择机器人 → `Transfer Bot` → 输入目标 → 确认完成转让。
4. 2FA 密码只在本次请求中传给 Telethon 的回调确认，**不会写入数据库或日志**。
5. **转让不可撤销**。成功后工具把机器人标记为“已转让”，锁定资料修改、token 查看/重新生成和再次转让，并停止读取头像/落地页图。如果 BotFather 已成功但本地记录更新失败，请手动核对；不要再按“未转让”处理。

## 克隆机器人（网页）

网页左侧菜单的 **“克隆”** 页面可以管理克隆机器人：

- 「机器人」列表每张卡片除“管理”外还有“克隆”按钮，会自动带入该机器人 token，选择主题即可创建；
- 一个机器人只能克隆一次；已克隆或已转让的机器人按钮会禁用；
- 机器人转让成功后，关联克隆会自动停止；
- 「同步机器人」按钮位于「同步频道」下方，会刷新已登记机器人的 Bot API 资料（名称、落地页简介、关于），并通过所有者账号把头像和落地页图缓存进本地 SQLite；每张卡片右侧的刷新按钮只刷新该机器人。缓存后打开列表/详情不再请求 Telegram，所有者账号离线时也能显示已缓存图片；
- 列出 PostgreSQL `clone_bots` 中所有克隆：机器人名称、`@username`、运行状态、主题、创建者、错误信息；
- 用 BotFather token 创建克隆，选择主题，可选创建后立即启动；
- 启动、停止、删除、修改主题；
- 网页进程通过 `CloneManager` 持有长轮询任务；正在运行的克隆会在网页进程重启后自动恢复；
- token 使用 `CLONE_TOKEN_KEY` 加密后存进 PostgreSQL，接口和页面都不会返回 token。

注意事项：

1. `CLONE_TOKEN_KEY` 必须和旧 Bot 使用的值保持一致，否则旧克隆 token 无法解密；
2. 同一个 Bot token **不能同时被旧 Bot 进程和网页进程轮询**，否则 Telegram 返回 `409 Conflict`。迁移到网页后不要再启动旧 Bot 的克隆任务；
3. 主题内容来自 `CLONE_CONTENT_DIR`（默认 `content/clone`）；缺失主题时创建页不会显示；
4. 网页是单密码控制台，所有克隆都可由网页管理员管理；通过网页创建的克隆记在“网页控制台”名下；
5. 克隆机器人只在私聊工作，用户拿到 `https://t.me/<username>` 后直接使用。

如果 PostgreSQL 不可用、缺少 `clone_bots` 表或 `CLONE_TOKEN_KEY` 未配置，克隆页面会显示对应提示；账号/频道等不依赖 PostgreSQL 的功能仍然可用。

账号页面顶部分成三块：

- **Telegram 账号**：登录/连接/删除 Telethon 会话；
- **投流账号**：管理 Telegram Ads API Token；
- **AI 生图服务**：管理智谱和 Seedream Token。

点击其中一块进入对应管理，其他配置不会在打开页面时一起加载。

## Telegram Ads 投流

用户订单列表读取本地记录，详情页显示最后同步时间，也可以单独刷新。后台按广告账号批量同步，预算用尽的订单仍会继续同步。

管理员可以在用户中心的「待核对订单」查看创建、追加预算和删除的未决操作。根据 Telegram Ads 的广告 ID、预算流水和实际退回金额填写核对依据后处理。创建失败无法确认时保留扣款，追加预算重试沿用原操作的幂等键。删除时已确认退回的预算会先记入订单，重试不会重复提款。

Telegram Ads 明确拒绝退回预算时可以重新删除。若请求结果不明，管理员可按上游预算流水确认上次退回是否执行，再继续相应的上游操作。后台只有在确认广告已经删除或不存在后才允许直接结算。

`PORTAL_ORDER_FACTOR` 默认是 `0.8`。用户预算为 1 TON 时，上游实际投放预算为 0.8 TON。如果广告一分未用，删除后退回 0.8 TON。部分消耗按 Telegram Ads 实际退回的余额入账。已确认未创建广告或未执行追加预算时，撤销该笔原始扣款。

USDT 充值按区块时间核对原订单有效期，过期订单仍可在 24 小时内自动补记。更早的充值可在管理员的用户订单窗口使用「补查链上记录」。

Telegram 有官方 Ads API（`https://promoteapi.telegram.org`），不需要用浏览器会话或扫码登录本工具。扫码/手机号确认只用于在 **ads.telegram.org** 创建 API token。

### 1. 获取 API token

1. 打开 <https://ads.telegram.org/account/api>。
2. 按页面提示用 Telegram 账号登录（页面会要求手机号或在 Telegram 内确认）。
3. 创建 API access token，并复制。
4. 回到本工具，左侧菜单进入 **“账号”**，进入 **“投流账号”** 后点 **“添加 API Token”**，粘贴 token 并保存。投放页面本身不管理 token。

token 会先用 `getCurrentAccount` 验证，验证通过后才保存到本地 SQLite。可以添加多个 token：

- 一个 token 对应一个主广告账号；
- 如果该账号是代理商主账号，API 还会返回它的**关联账号**，工具会自动一起汇总；
- 普通广告账号不是主账号时，`getRelatedAccountsList` 可能返回 `MAIN_ACCOUNT_REQUIRED`；这表示它没有关联账号，不影响主账号本身，工具不会把它当成错误；
- 多个 token 指向同一个账号时按 `account_id` 去重，优先使用该账号自己的主 token；
- 不相关的多个广告账号，请分别为它们创建 token 并添加。

### 2. 汇总面板

进入“投流”后有两个 Tab：

- **投流列表**（默认）：广告账号/状态筛选、广告表格；表格包含状态和“审核”列，未通过广告可直接点“查看原因”进入详情；
- **投流账号**：账号余额、花费、广告余额，以及每个广告账号的详细预算卡片；账户余额是各广告账号的可用余额（按币种汇总），广告余额是已划入广告的剩余预算。账号 Tab 也有账号/状态下拉框，筛选后指标和账号卡片同步重新统计。

广告详情直接在页面内展开，不再使用弹窗：

- 顶部按官方 API 返回的广告图片、文案、推广链接和推广频道信息还原 Telegram 广告卡片；
- 可查看完整文案、推广链接、时间、日预算/日花费和审核意见；
- 审核中/未通过/已停止的广告支持 **编辑广告**：修改标题、文案、推广链接和 CPM，保存后可重新提交审核；图片、目标频道等创建后不可修改的参数仍不支持编辑；
- 支持 **创建相似广告 / 删除广告**；创建相似广告会带入标题、文案、推广链接和 CPM，并默认设为 On Hold，目标频道和图片需要重新填写；
- **删除广告**会先通过官方 `decreaseAdBudget` 把广告剩余预算退回账号，再调用 `deleteAd` 从 Telegram Ads 服务器删除，随后从本工具列表移除。Telegram 要求广告处于非投放状态至少 10 分钟；删除不可恢复；
- 操作：**暂停投放 / 恢复投放 / 提交审核**；
- **投流列表** 卡片顶部有 **“创建投流”**，点击后在列表位置展开创建页面（不弹窗）。

数据按账号并发拉取，账号缓存 60 秒；点“刷新”会强制重新获取。每个账号最多读取 1000 条广告，超出会在接口结果里标记为截断。

### 3. 创建投流

点 **“广告汇总”** 卡片顶部的 **“创建投流”**，列表区域会切换成创建页面（不弹窗），表单支持：

- 选择广告账号、广告标题（内部名称）、广告文案（≤160 字符）；
- 推广链接（频道、帖子、bot 或网站，≤256 字符）。支持 `https://t.me/...`、`@username` 以及以 `bot` 结尾的机器人链接；工具通过已连接的 Telegram 账号解析推广对象的名称和头像（小频道也能解析），不依赖 Ads 目标频道的 1000 人门槛；
- 可选广告图片：不勾选任何开关也可以直接上传；网页自动居中裁剪为 **640×360 JPG** 并预览，服务端再次校验尺寸和格式；上传到 Telegram 后该素材不能再改；
- “未上传图片时显示推广频道/机器人头像”：对应官方 `createAd` 的 `show_userpic`。上传自定义图片后该选项不生效，图片优先；
- CPM、初始预算（同一行显示）、每日展示次数（1–4，可选）；
- **目标频道**：支持多个 `https://t.me/...` 公开链接、帖子链接或 `@username`，每行一个或用逗号分隔，最多 20 个；输入后会逐个通过 Ads API 解析并显示频道名和头像。目标频道是广告展示位置，Telegram 要求公开频道至少 **1000 订阅者**，不足时会返回 `CHANNEL_TOO_SMALL` 并明确提示；
- 初始状态：**Active**（创建并提交审核）或 **On Hold**（先创建不提交）。

广告预览放在 Telegram 风格的绿色聊天背景中，使用白色广告卡片，包含 `Ad` / `what's this?` 标记、推广频道或机器人名称、广告文案、分隔线和 `VIEW CHANNEL` / `VIEW BOT` 文字。整个预览只用于查看，`VIEW CHANNEL` / `VIEW BOT` 不可点击，右侧的关闭和更多按钮也只是装饰。预览标题使用推广对象的名称，不显示内部广告标题。

图片状态：

1. 已上传自定义图片：卡片顶部显示 640×360 图片；
2. 未上传图片且勾选“显示推广频道/机器人头像”：名称左侧显示推广对象的圆形头像；
3. 未上传图片且未勾选头像：只显示文字，卡片左侧仍有对应频道/机器人的强调色边线。

填写广告文案和推广链接后就会显示预览，不依赖目标频道是否解析完成；推广链接解析成功后补上名称和头像。目标频道解析失败（例如人数不足 1000）时仍可预览，但会阻止提交创建，因为该目标频道不符合 Telegram Ads 投放条件。

创建 Active 广告时，初始预算必须大于 0；工具会调用官方 `createAd`，预算会从账号余额划入广告，随后提交审核。审核通过后广告会自动开始投放。目标频道等定向参数创建后不能修改。创建前会二次确认，请核对账号、预算和频道。

用户中心「创建投流」的投放目标区域与官方界面类似，通过标签页切换 `Search / Bots / Users / Channels`，默认 `Channels`；目前 `Search` 暂未开放。`Users` 支持：目标国家/地区（必选，最多 8 个）、目标地区（需先选 1 个国家/地区，最多 20 个，使用 Ads API 搜索英文地名）、用户语言（最多 8 个）、兴趣主题与排除兴趣（合计最多 20 个）、频道受众与排除频道受众（合计最多 20 个）、设备类型（All / iOS / Android / Desktop / Mobile），以及仅展示或排除 Politics & Incidents 相关频道。国家、语言、主题和地区列表通过仓库内 Ads token 调用 `getTargetCountriesList` / `getTargetLanguagesList` / `getTargetTopicsList` / `getTargetLocationsList` 获取并缓存；创建订单时通过 `createAd` 的 `target.type = "users"` 提交。`Bots` 支持填写一个或多个 `t.me` 机器人链接或 `@username`（最多 20 个），使用官方 `getTargetBot` 解析机器人信息，并通过 `createAd` 的 `target.type = "bots"`、`placement = "bot_banner"` 提交。`Channels` 的目标频道也限制最多 20 个；`Users` 里的频道受众与排除频道受众合计最多 20 个。国家列表将 `China` 排第一，语言列表将 `Chinese (Simplified)` / `Chinese (Traditional)` 排在最前。投流列表按目标类型显示不同颜色标识：频道投放（蓝）、用户定向（紫）、机器人定向（青绿）。

### 4. 审核消息说明

官方 Ads API 返回广告的 `status` 和 `decline_reason`（含拒审说明 HTML/文本），但**没有提供 Telegram 通知消息/审核对话的读取接口**。因此本工具汇总的是“广告状态 + 官方拒审原因”，不是 Telegram 里的通知原文。状态包括：

- `active`：投放中
- `in_review`：审核中
- `ready_for_review`：待提交审核
- `declined`：审核未通过
- `on_hold`：已搁置
- `stopped`：已停止

### 5. 当前范围与安全

- 已实现多 token/多账号汇总、投放数据、审核状态、暂停/恢复/提交审核，以及创建频道广告（文案、640×360 图片、推广频道头像 `show_userpic`、CPM、初始预算、每日展示次数、多个目标频道）。
- 目标频道解析使用官方 `getTargetChannel`；`CHANNEL_TOO_SMALL` 表示目标频道少于 Telegram Ads 要求的 1000 订阅者，不能作为广告展示频道。推广链接另行通过已连接的 Telethon 账号解析，因此小频道和机器人也能显示名称/头像。目标频道头像通过本工具代理加载；推广链接头像以 data URL 仅供本地预览，不会把 Ads token 或远端图片地址暴露给前端。
- 尚未实现：正文/图片/出价/定向等完整编辑（目前只支持编辑标题）、视频素材、语言/主题/排除定向、预算划转、统计报表导出、按时间排期。官方 API 支持这些能力，可继续扩展。
- Ads API token 等同广告账号的投放控制权限。工具不会在日志或接口列表中返回 token；但当前和登录会话/机器人 token 一样，以 `0600` 文件权限保存在本地 SQLite 中，未额外加密。请保护数据库文件，不要提交或分享；不再使用的 token 请在 ads.telegram.org 撤销。
- 如果本机无法直连 `promoteapi.telegram.org`，可设置 `TELEGRAM_ADS_PROXY`（HTTP 代理）。广告详情预览中的图片来自 `ads.telegram.org`，同样通过本工具代理加载；未设置 `TELEGRAM_ADS_PROXY` 时会回退到 `TELEGRAM_PROXY`。

## 引流下单

左侧菜单 **“引流”** 用于向第三方 SMM/下单网站提交订单，只负责下单，不同步上游订单状态。

### 配置

1. **下单网站**：名称、Base URL、下单 Token、接口路径（默认 `/api/v2`）；
2. **下单服务**：所属网站、服务标题、服务 ID、最少数量；
3. 接口按常见 SMM 表单协议提交：

```text
POST {base_url}{api_path}
key=<token>&action=add&service=<服务ID>&link=<目标链接>&quantity=<数量>
```

返回 JSON 中的 `order` / `order_id` 会作为本地订单号保存。若你的上游站点协议不同，需要调整 `app/channel_tool/traffic.py` 的 `_submit()`。

### 下单

- 引流页默认显示 **下单记录** 列表，可用「一次性 / 周期下单」Tab 切换筛选；点 **下单** 按钮才进入下单表单；
- **一次性下单**：立即向上游提交，记录提交成功/失败；
- **周期下单**：设置下单天数和每天固定时间，网页进程内的调度器每天提交一次；
- 周期任务可以取消；取消只停止未来提交，不会撤销已经提交到上游的订单；
- 上游状态不同步，页面状态仅代表本地是否成功提交。

默认使用 `DEFAULT_TIMEZONE`（默认 `Asia/Shanghai`）计算每天的下单时间。

## AI 生图（智谱 CogView-4 / Seedream 5.5）

工具的四个图片入口都支持 AI 生成，可配置两个服务并在弹窗中切换：

- 机器人头像（最终 512×512 JPG，圆形显示）
- 机器人落地页图（最终 640×360 JPG）
- 频道头像（最终 512×512 JPG，圆形显示）
- Telegram Ads 推广图（最终 640×360 JPG）

生成时后端使用更高分辨率（头像 1024×1024，横图 1280×720），浏览器收到后自动按最终尺寸缩放/居中裁剪，最终上传文件固定为头像 512×512、落地页图和推广图 640×360。

用户中心生成广告图时，场景元素可选「自动搭配」「金融数据」「体育经济」，以及城市夜景、高端建筑、机械与精密结构、居家场景、SPA、舞台与现场。选择「自动搭配」会按标题/小标题关键词自动匹配最合适的场景，未命中时使用城市夜景。

### 1. 配置 Token

两个服务可以分别保存 Token：

1. **智谱 CogView-4**：到 <https://bigmodel.cn/usercenter/proj-mgmt/apikeys> 创建 API Key。
2. **Seedream 5.5（火山方舟）**：到 <https://console.volcengine.com/ark/> 创建 API Key，模型为 `doubao-seedream-5-5-261028`。
3. 进入本工具左侧菜单 **“账号”**，进入 **“AI 生图服务”** 后选择服务、粘贴 Token 并保存。
4. 保存后状态会显示“已配置”。生成失败时会给出明确错误（Token 失效、模型未开通、额度不足、审核不通过等）。

> **Seedream 5.5 需要单独开通模型。** API Key 有效不代表模型可用。请到火山方舟控制台
> 的“开通管理”（<https://console.volcengine.com/ark/region:ark+cn-beijing/openManagement?LLM=%7B%7D>），
> 在华北-北京（cn-beijing）开通 `doubao-seedream-5-5-261028`。未开通时接口返回
> `ModelNotOpen` / HTTP 404，工具会提示 `AI_MODEL_NOT_ACTIVATED`。开通后通常 1–10 分钟生效。
> 如果控制台提示仅限邀测，需要提交工单申请；如果提示余额不足，需要先充值或购买资源包。
>
> 截图里出现 **“已开通” + “服务暂停” + “安心体验”**，说明模型已开通，但安心体验模式的
> 免费/限额额度用完了。接口会返回 `SetLimitExceeded`（HTTP 429）。到开通管理页关闭
> “安心体验模式”或调整用量上限后即可恢复。**关闭后不能重新开启**，超出免费额度会按量计费。

Token 优先使用 SQLite 中保存的值；没有保存时回退到环境变量。Token 与登录会话、机器人 token、Ads token 一样保存在本地 `0600` SQLite 中，未额外加密，请保护数据库文件。接口和日志都不会返回 token。

可用环境变量：

```env
ZHIPU_API_TOKEN=
ZHIPU_API_BASE=https://open.bigmodel.cn/api/paas/v4
ZHIPU_IMAGE_MODEL=cogview-4
ZHIPU_API_PROXY=

SEEDREAM_API_TOKEN=
SEEDREAM_API_BASE=https://ark.cn-beijing.volces.com/api/v3
SEEDREAM_IMAGE_MODEL=doubao-seedream-5-5-261028
SEEDREAM_API_PROXY=
```

两个服务的文字策略不同：

- **CogView-4**：提示词要求画面中不要出现文字；大标题/小标题由浏览器用系统字体排版，中文笔画一定准确。
- **Seedream 5.5**：勾选“在图片中显示标题文字”后，提示词会把大标题/小标题交给 Seedream 直接绘制。Seedream 的中文能力更好，但仍可能需要多次生成；如果对笔画要求严格，可以切换到 CogView 用网页排版。

生成时，图片风格、主题色、布局、补充画面描述会写入提示词。CogView 不接收标题文字；Seedream 在需要文字时会接收标题文字。

### 2. 生成界面

在头像编辑、机器人落地页图编辑、投流创建页的图片区域点 **“AI 生图”** 打开弹窗；机器人详情页的落地页图卡片也直接提供 AI 生图按钮。弹窗顶部可以选择 **智谱 CogView-4** 或 **Seedream 5.5**，并根据入口切换成两套完全不同的选项。

**头像（机器人/频道）**

- 默认生成**纯图形 Logo，不显示任何文字**；
- 可选勾选“在头像中显示品牌文字”，勾选后才显示品牌文字输入框；文字仍由网页排版，不由 AI 绘制；
- 主题色；
- 头像风格：极简徽标、文字徽章、3D 图标、卡通 IP、几何抽象、国潮印章、霓虹符号、渐变徽章、单线极简、黏土质感、像素图标、水彩手绘、二次元、贴纸风、金属徽章；
- 构图：居中徽标、文字环绕、图形在上、单字徽章、徽章底板、星环环绕、对角错位、网格分区；
- 可选补充描述。

头像提示词强调“品牌 Logo/应用图标，而不是宣传海报”，要求主体居中、四周留白、适配圆形裁剪、小尺寸可辨认，并明确要求画面中不要出现任何文字。

**落地页图 / 推广图**

- 大标题、可选小标题；默认在图片上排版，可取消“在图片中排版大标题和小标题”；
- 主题色；
- 图片风格：科技未来、简约高级、3D 质感、霓虹赛博、国潮东方、写实摄影、手绘插画、扁平插画、渐变玻璃、水墨国风、复古海报、像素风、黏土 3D、黑金轻奢、二次元、水彩手绘、等距 3D；
- 布局：居中聚焦、左文右图、右文左图、上文下图、上图下文、对角动势、徽章居中、画框构图、左右分屏、底部横幅、角落标题；
- 可选补充描述。

CogView-4 无法可靠绘制中文，因此它的提示词会要求**画面中不要出现任何文字**，只生成无文字主视觉/纯图形，并按所选布局预留文字安全区；标题和小标题由浏览器 canvas 用系统字体绘制，笔画一定正确。Seedream 5.5 勾选“在图片中显示标题文字”时，标题会直接写进提示词由模型绘制；不勾选时同样生成无文字主视觉。生成结果会显示在弹窗右侧，可查看本次完整提示词。

由于 CogView 不接收标题，**请在“画面内容 / 元素”里描述主体、场景或图标元素**（例如“茶壶、茶叶、圆形徽章”“城市夜景、霓虹灯、人物剪影”），否则 AI 只能按风格和配色生成较抽象的背景或图形。Seedream 在生成文字的同时，也建议填写画面内容，避免只得到文字排版而缺少主体。

- 点 **“重新生成”** 会在提示词中加入构图变化，使用相同选项再次生成；
- 点 **“使用这张图”** 会把结果放入对应的头像/落地页图/推广图预览；
- 头像和落地页图仍需要点击原来的 **“保存头像” / “保存落地页图”** 按钮才会真正上传；推广图会直接填入创建投流表单。

AI 生成的图片会先在浏览器转换为 JPG 并居中裁剪，沿用现有的图片尺寸和格式校验。工具不保存生成历史，重新生成或关闭弹窗后只保留当前选中的结果。

## 定时内容

频道工具现在也承担原 Bot 的内容/排期/发送：

1. 准备 PostgreSQL，确认 `.env` 的 `DATABASE_URL` 可用。
2. 运行迁移：

   ```bash
   python scripts/apply_migrations.py
   ```

3. 已有主题/内容可以直接复用；新内容仍可用现有的导入脚本（后续会加到网页端）：
   ```bash
   python scripts/import_content.py --help
   ```
4. 启动工具，完成账号登录和频道同步。
5. 左侧菜单进入 **“定时内容”**，默认显示 **定时任务列表**：
   - 每个频道最多一个未归档的定时内容；
   - 列表显示频道、主题、状态、频率和下次发送时间；
   - 点“管理”进入频道工作区，点“删除”会暂停并归档该定时内容，历史发送记录保留；
   - 从 **频道列表** 点击某频道的“定时内容”：已有计划会直接进入工作区；没有计划会提示是否创建。

频道工作区包含：
   - **主题与内容**：查看全局/频道主题、版本、可用条数，点“查看内容”浏览前 20 条和缩略图。
   - **定时内容计划**：没有计划时选择主题、频率、时间窗、时区等并创建；已有计划时显示状态、下次发送、阻塞原因。
   - **预览下一条**：显示 caption、图片和按钮，不推进游标。
   - **立即发送**：二次确认后立刻发送下一条，并写发送历史。
   - **暂停/恢复**：暂停会删除未来计划；恢复会重新生成。
   - **删除定时内容**：归档计划并删除未来计划，历史记录保留；之后可为该频道重新创建。
   - 频道转让、从工具消失或同步后不再由工具管理时，该频道的定时任务会自动归档。
   - **发送历史**：最近 20 条成功/失败记录，含 message_id 和错误摘要。

### 发送账号与权限

- 每个频道从 SQLite 成员关系中解析候选账号：创建者优先，其后是其他 active 管理员。
- 发送前会检查该账号是否仍是管理员且拥有发帖权限；失败会尝试下一个管理员账号。
- 所有候选账号都不可用时，计划阻塞并记录原因，不会静默丢内容。
- 所有者转让后，不依赖 PostgreSQL 里的旧 owner 字段；下一次发送自动使用新的成员关系。

### 调度规则

- 间隔天数：`每隔 N 天`；每周/每月：`每周/每月 N 次`。
- 抖动天数 0–3；严格模式使用固定时间，不使用时间窗随机。
- 时区按计划保存，使用 IANA 名称（例如 `Asia/Shanghai`）。
- 补发窗口默认 2 小时；超过窗口的计划标记 `MISSED`，不会无限补发。
- 一个频道同时只能有一个未归档计划；已有计划时先暂停/恢复或使用现有计划。

### 从旧 Bot 迁移

1. 备份 PostgreSQL、`data/channel_tool/channel_tool.db`（含登录会话）、`data/images`；如果还有旧版 `.session` 文件一并备份。
2. 运行 `python scripts/apply_migrations.py`。
3. 建议停止旧 Bot 进程，再运行：
   ```bash
   python scripts/migrate_bot_to_admin.py
   ```
   该脚本暂停 `posting_transport='bot'` 的 active 计划，并报告只有 Bot API file_id、没有本地文件的图片。
4. 启动频道工具，同步频道，进入“定时内容”检查被暂停的计划；确认内容后再手动恢复。
5. 旧 Bot 和频道工具短暂并存时，两边只认领各自 `posting_transport` 的频道；但不要长期同时运行两个调度器。

> Telethon 不能复用 Bot API 的 `file_id`。内容图片必须保留 `data/images` 下的本地文件；缺失时该条内容会被隔离并在历史/日志中提示，需重新导入。

## 数据库与创建者/所有者语义

SQLite 表：

- `accounts`：会话名、Telegram ID、名称、用户名、手机号掩码、是否 active、登录/同步时间
- `channels`：频道 ID、名称、用户名、类型、历史创建者、创建者来源、最后转让信息
- `channel_accounts`：频道与账号的成员关系、是否创建者、是否管理员、是否可见、最后观测时间

规则：

- `creator_session` 是**历史创建者**，只写一次：
  - 工具创建时写入，`creator_source='tool'`
  - 首次同步发现某账号当前是创建者、且仍为空时写入，`creator_source='inferred'`
  - 转让不会覆盖创建者历史
- **当前所有者**不单独存字段，而是由 `channel_accounts.is_creator=1`、`is_visible=1` 且账号 active 推导，避免同步漂移。
- 同步是“先收集所有账号观测，再一次性事务写库”；本次没看到的成员关系只标记不可见，不硬删除。
- 账号删除是软删除：保留频道创建者/转让历史，列表显示 `(已移除)`；有频道由该账号创建时，删除会提示先转让或强制移除。

## 账号管理安全边界

- 登录会话现在保存在 SQLite 数据库 `telegram_sessions` 表；数据库文件和 WAL/SHM 都设为 `0600`，不要复制、分享或提交到 git。
- 旧版本 `.session` 文件仍等同账号权限；首次成功连接会被迁移进数据库并删除。迁移完成前目录保持 `0700`、文件 `0600`。
- 工具使用进程实例锁；不要用同一会话目录跑两个进程，也不要在多处同时登录同一账号。
- “断开连接”只断开当前进程，保留数据库会话；“删除会话”会调用 `log_out()` 并删除数据库中的会话（以及遗留的 `.session` 文件）。
- 网页访问密码使用 HttpOnly + SameSite=Strict cookie，带登录失败限流和安全响应头。
- 日志不记录手机号、验证码、两步验证密码或访问密码；Telethon 日志级别为 WARNING。
- 默认仅本机访问；远程使用请走 HTTPS 反向代理、SSH 隧道或 Tailscale，不要直接公开端口。
- 多账号同时操作会按账号独立遇到 Telegram FloodWait；工具显示等待秒数，不自动重试。

## 常见错误

| 提示 | 处理 |
|---|---|
| `CONFIG_MISSING` | 在 `.env` 配置 `TG_API_ID` / `TG_API_HASH` 并重启 |
| `API_ID_INVALID` | api_id/api_hash 不正确或应用被删除 |
| `NETWORK_ERROR` / `PROXY_INVALID` | 检查网络和 `TELEGRAM_PROXY`；确认代理端口（例如 `127.0.0.1:7897`）确实在监听，或把 `TELEGRAM_PROXY` 留空后重启 |
| `TELEGRAM_TEMPORARY` / `Request was unsuccessful` | Telegram 请求级临时失败（不是手机号/API 填错）；检查代理/网络，或等待 FloodWait 结束再试 |
| `SESSION_SAVE_FAILED` | 登录成功但写 SQLite 失败；检查数据库目录权限和磁盘空间后重新登录 |
| 登录失败后仍看到旧账号 | 新版本不会为失败登录创建会话；旧的 `.session` 文件会在启动时清理，已失效的数据库会话会在连接时删除 |
| `FLOOD_WAIT` | 按提示秒数等待后重试 |
| `PHONE_CODE_INVALID` / `PHONE_CODE_EXPIRED` | 验证码错误/过期，重发或重新输入 |
| `PASSWORD_INVALID` | Telegram 两步验证密码错误 |
| `SESSION_INVALID` / `SESSION_DUPLICATED` | 会话失效；重新登录，不要多开同一 session |
| `DUPLICATE_ACCOUNT` | 该 Telegram 账号已由另一个会话管理 |
| `ACCOUNT_NOT_AUTHORIZED` | 账号未登录/未连接，先在账号管理里连接 |
| `TARGET_NOT_IN_CHANNEL` | 目标用户不在频道里；先让对方加入，工具不会自动邀请 |
| `OWNER_NOT_MANAGED` | 没有已管理的账号是该频道所有者，无法修改/转让 |
| `OWNER_NOT_CONNECTED` | 所有者账号未连接；先连接该账号 |
| `ACCOUNT_OWNS_CHANNELS` | 删除账号前先转让频道，或确认强制移除 |
| `TRANSFER_PROMOTED_BUT_FAILED` | 目标已提权但频道未转让；核实目标账号，必要时重试/手动处理 |
| `PHOTO_TOO_LARGE` / `PHOTO_INVALID` | 头像 ≤10 MB，仅 JPEG/PNG/WebP |
| `AI_NOT_CONFIGURED` | 在“账号”页的 AI 生图卡片保存所选服务的 Token，或设置对应环境变量 |
| `AI_TOKEN_INVALID` | API Token 错误或过期，重新生成并保存 |
| `AI_MODEL_NOT_ACTIVATED` | Seedream 模型未在火山方舟开通；到控制台“开通管理”开通 `doubao-seedream-5-5-261028`，等待 1–10 分钟后重试 |
| `AI_MODEL_USAGE_LIMIT` | 已开通，但“安心体验模式”额度用完导致服务暂停；在开通管理页关闭安心体验或调高用量上限。关闭后不可重开，超出免费额度按量计费 |
| `AI_RATE_LIMITED` / `AI_BALANCE` | 接口限流或余额/额度不足，稍后重试或充值 |
| `AI_PROMPT_REJECTED` | 修改标题或补充描述，避免敏感内容后重试 |
| `AI_TIMEOUT` / `AI_NETWORK_ERROR` | 检查网络或 `ZHIPU_API_PROXY`，稍后重试 |
| `AI_IMAGE_DOWNLOAD_FAILED` | 生成成功但图片 CDN 下载失败；错误会显示主机和 403/超时/连接失败等原因。检查该主机是否被代理分流规则拦截，或稍后重试 |

## 测试与验证

离线单测（不需要真实 Telegram 账号）：

```bash
.venv/bin/pytest tests/test_channel_tool.py -q
.venv/bin/ruff check app/channel_tool tests/test_channel_tool.py
.venv/bin/mypy app/channel_tool
```

完整测试套件：

```bash
.venv/bin/pytest -q
```

真实端到端（需要 api_id/api_hash 和至少两个测试账号）：

1. 添加账号 A、B，分别完成验证码/2FA 登录，账号列表显示已连接
2. 同步频道，全部频道列表能看到 A、B 各自的可管理频道，同一频道只出现一次
3. 用 A 创建频道，创建者显示 A；数据库中 `creator_session=A`
4. 进入详情页修改名称/头像
5. 让目标用户加入频道；在详情页输入其 `@username`，完成转让
6. 转让后详情显示 `transferred_to`；如果目标是已管理账号，所有者更新为该账号
7. 重启工具，账号自动恢复连接，频道/创建者记录仍在
8. 第二个工具进程启动应被实例锁拒绝

## 已知限制

- 只管理**已有账号**，不做自动注册。
- 只汇总“账号是创建者或管理员”的频道；普通成员频道暂不纳入。
- 单进程单活动工具实例；支持约 10–20 个账号，更多账号后续增加空闲断开/连接池。
- 一次只创建一个频道；不做批量创建/批量转让。
- 本地 SQLite 只作为缓存/历史；Telegram 仍是频道状态的事实来源，点同步更新。
- 目标转让用户必须已经在频道里；工具只做提权，不自动邀请。
- 简介可以修改但不能通过本工具清空。
- 当前实测 Telethon 1.46.0（API layer 233），同时兼容旧版 `channels.EditCreatorRequest`。
- AI 生图目前支持智谱 CogView-4 和 Seedream 5.5，生成会消耗所选服务额度，不保存历史。CogView 的文字由网页排版；Seedream 直接绘制的文字仍可能需要多次重新生成。生成后仍需按原流程保存头像/落地页图或创建投流。
- AI 生图一次只生成一张图；不做批量生成、图生图、局部重绘或参考图上传。

### 6. 频道验证（批量解析）接口

用户中心批量验证频道 / 机器人链接的接口为 `POST /portal/api/targets/resolve`，需要用户中心登录 Cookie `tg_portal_session`。单次最多验证 **100 个频道**（`kind=channels`，受众与排除受众场景）或 20 个机器人（`kind=bots`），支持 `for_excluding=true` 排除受众校验；成功的频道与失败的条目分别放在 `channels`、`errors` 中。完整接口文档、请求 / 响应示例和错误码见 [`docs/CHANNEL_VERIFY_API.md`](CHANNEL_VERIFY_API.md)。
