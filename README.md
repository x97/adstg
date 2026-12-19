# adstg（AutoTgPost）

Telegram 增长工作台：本地 FastAPI + Telethon + PostgreSQL，用网页管理多个 Telegram 账号、频道、定时内容、BotFather 机器人、克隆机器人、Telegram Ads 投流和 AI 生图。

## 运行形态

只有一个运行时：

```bash
python -m app.channel_tool
```

旧的 aiogram 主 Bot 运行时已删除，不再需要 `BOT_TOKEN` 或 Webhook 配置。

## 功能

- 多账号同时登录，汇总所有可管理频道
- Telegram API 应用：用手机号自动登录 my.telegram.org 注册应用并保存 `api_id`/`api_hash`，同一手机号直接复用
- 创建频道、修改资料、转让频道
- 定时内容：每个频道最多一个任务，支持预览、立即发送、暂停/恢复、删除和历史
- BotFather 机器人：创建、资料、头像、落地页图、token、转让
- 克隆机器人：网页创建、启停、主题、删除；一个机器人只能克隆一次
- Telegram Ads：多账号汇总、账户余额、广告列表、审核、创建、编辑、删除和内嵌详情预览
- 引流下单：配置第三方 SMM 网站/Token/服务，支持一次性下单和按天周期下单；只负责下单，不同步上游状态
- AI 生图：智谱 CogView-4 / Seedream 5.5，生成头像、落地页图和推广图；用户中心只返回
  压缩后的成品图，原始图片、元数据和生成平台信息不会下发到浏览器
- 可选 Telegram 授权登录：用 BotFather 机器人和 `/setdomain` 校验
- 用户中心（TG流量引擎）：Telegram 授权登录、TON 余额与消费明细、推广链接选择、
  AI 广告图（按张扣费）、CPM/预算下单、智能分配投流账号（优先复用该频道已投放的账号，
  再按负载和余额分配）、订单暂停/恢复/删除同步
- 管理员用户管理：用户列表、余额调整、推广链接分配、把管理员投流共享给指定用户
- 落地页：`/`；管理员后台：`/tgadmin`、`/tgadmin/login`、`/tgadmin/passwd_login`
- 左侧菜单 + 按 Tab 懒加载，桌面和手机自适应
- 全部管理图标使用 SVG

## 快速启动

```bash
cp .env.example .env
# 填写 DATABASE_URL、CHANNEL_TOOL_PASSWORD；Telegram API ID/Hash
# 在网页“账号”页为每个账号单独填写
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
python scripts/apply_migrations.py
python -m app.channel_tool
```

访问 <http://127.0.0.1:8090> 查看落地页；用户中心在 `/portal`，管理员后台在
`/tgadmin`（登录页 `/tgadmin/login` 或 `/tgadmin/passwd_login`）。

本机没有 PostgreSQL 时，可用仓库自带的嵌入式开发库：

```bash
pip install -e ".[dev,embedded-db]"
python scripts/dev_postgres.py
```

按脚本输出设置 `DATABASE_URL`，再启动 `python -m app.channel_tool`。

## 必要配置

```env
DATABASE_URL=postgresql+asyncpg://...
CHANNEL_TOOL_PASSWORD=...
# SQLite 内的会话/Token 加密密钥；留空回退到 CLONE_TOKEN_KEY
TOKEN_ENCRYPTION_KEY=一个长期稳定的随机字符串
# Telegram 授权登录的公开 HTTPS 地址（可选）
CHANNEL_TOOL_PUBLIC_URL=https://adstg.example.com

# 克隆机器人
CLONE_TOKEN_KEY=一个长期稳定的随机字符串
CLONE_CONTENT_DIR=content/clone

# 网络代理（需要时）
TELEGRAM_PROXY=http://127.0.0.1:7897
TELEGRAM_ADS_PROXY=http://127.0.0.1:7897

# 用户中心（TG流量引擎）
PORTAL_ENABLED=true
PORTAL_AI_IMAGE_PRICE_TON=0.08   # AI 生图每张扣费
PORTAL_LINK_PRICE_TON=20         # 用户自行添加/开通推广链接每链接扣费
PORTAL_ORDER_FACTOR=0.8         # 实际下单按用户输入金额的 80%
PORTAL_MIN_CPM_GRAM=0.1
PORTAL_MIN_BUDGET_GRAM=1
SUPPORT_USERNAME=adstgkf   # 充值客服，不带 @
```

用户中心下单时，用户看到的 CPM 和初始预算保持其输入值；系统按
`PORTAL_ORDER_FACTOR` 折扣后调用 Telegram Ads 创建订单，并按用户输入的初始预算
预扣 TON 余额。删除订单后，上游未消耗预算会按比例退回用户余额。

创建投流时，用户可选择管理员分配的推广链接，也可点击「添加链接」自行输入公开
频道或机器人主页链接，解析后确认开通。开通费用由 `PORTAL_LINK_PRICE_TON` 配置
（默认 20 TON），确认后从用户 TON 余额扣费并记录到资金流水；频道帖子、群组、
私密链接和个人账号不支持开通。

在线充值支持 USDT（TRC20）自动到账：在 `.env` 配置
`RECHARGE_WALLET_ADDRESS`（可用逗号分隔多个 TRON 地址轮换）后，网站 `/portal`
和 portal 机器人里可选择 10/20/50/100/300 USDT 或整数自定义金额。系统每 5 分钟抓取
一次 USDT→TON/Gram 汇率，展示与下单使用的汇率已包含
`RECHARGE_RATE_MARKUP_PERCENT`（默认 0.5%）的点差；用户按订单显示的精确支付
金额转账到 TRC20 地址，后台轮询 TronGrid 确认到账后自动加 TON 余额；订单默认
15 分钟过期（`RECHARGE_ORDER_TTL_MINUTES`）。未配置钱包时「充值」仍引导用户到
`https://t.me/<SUPPORT_USERNAME>` 联系客服手动充值；网页和机器人充值页面都会提示
可以联系客服充值，客服支持虚拟货币、微信、支付宝充值。
服务器发往 tonapi.io / CoinGecko / TronGrid 的网络如需代理，可设置
`RECHARGE_API_PROXY`；`TRONGRID_API_KEY` 可选，用于提高 TronGrid 配额。

> 注意：Tron 地址只能使用 ASCII 字符，不要从网页复制到西里尔字母等相似字符。
> portal 机器人的 `/start` 会在 `portal_users.bot_started_at` 记录用户已与机器人
> 交互，充值到账后据此向用户发送 Telegram 通知。

在 Telegram 内以 Mini App（小程序）方式打开用户中心时，页面会用
Telegram WebApp 的 `initData` 自动验证并直接登录，无需再次点击授权；普通浏览器
仍使用 Telegram 授权登录。Mini App 入口必须由**后台配置的同一个登录机器人**提供：

1. 在 @BotFather 用 `/setmenubutton` 选择登录机器人，按钮文字例如「用户中心」，
   URL 可填 `https://www.adstg.org/`（首页）或 `https://www.adstg.org/portal`；
2. 或在 @BotFather 用 `/newapp` 创建 Mini App，Web App URL 同样可填
   `https://www.adstg.org/`，然后用 `t.me/<bot>/<shortname>` 打开；
3. 小程序打开时默认停留在官网首页；点击「开始投放」等进入用户中心的按钮时才显示
   专属登录动画、自动登录并进入用户中心；用户主动退出登录后会回到
   `https://www.adstg.org/`；
4. 必须通过机器人菜单按钮或小程序入口打开。聊天里的普通网页链接、外部浏览器不会
   注入 `initData`，会回退到授权登录；
5. 该机器人的 Token 必须与后台「授权登录」里保存的登录机器人 Token 一致。

管理员在「用户管理」中分配投流链接：输入频道/机器人链接 → 解析 → 确认添加。
链接以 Telegram 实体 ID 唯一标识，优先复用本地频道库和机器人库，本地不存在时再调用
Ads API 或已连接的 Telegram 账号解析并保存。用户可以同时拥有多个投流链接；管理员也可以
单独删除某个用户的链接。创建广告时，目标频道（广告展示位置）由用户填写并批量解析，
解析结果以可删除的气泡展示，避免频繁调用接口。

`BOT_TOKEN`、`WEBHOOK_*`、`SUPER_ADMIN_IDS` 等旧 Bot 配置不再需要。

## Docker

```bash
cp .env.example .env
docker compose up --build
```

只启动 PostgreSQL 和 `admin` 服务。网页端口只绑定 `127.0.0.1:8090`，
请在宿主机上用 Caddy/Nginx 终止 HTTPS。

## 部署

生产部署（HTTPS、systemd、备份、恢复、升级、监控）见
[`docs/DEPLOYMENT.md`](./docs/DEPLOYMENT.md)。

Ubuntu 24.04 服务器可以一条命令完成部署和后续更新：

```bash
git clone --depth=1 https://github.com/x97/adstg.git /opt/adstg-src
sudo bash /opt/adstg-src/deploy/deploy-server.sh
```

脚本会创建系统用户、PostgreSQL 数据库、venv、systemd 服务、Nginx
反向代理和 Let's Encrypt 证书；重复执行即更新。首次生成的网页密码在
`/root/adstg-credentials.txt`。退役旧项目的脚本见
`deploy/retire-telegram-review.sh`。

仓库内置：

- `deploy/systemd/adstg.service`：单进程 systemd 服务
- `deploy/caddy/Caddyfile`、`deploy/nginx/adstg.conf`：HTTPS 反向代理示例
- `deploy/backup.sh` 与 systemd timer：PostgreSQL/SQLite/会话/媒体备份
- `.github/workflows/ci.yml`：带 PostgreSQL 的 lint、类型检查和测试

## Telegram 授权登录

1. 在 BotFather 创建或选择登录机器人，执行 `/setdomain`，填写网页域名
   （不含协议）；
2. `.env` 设置 `CHANNEL_TOOL_PUBLIC_URL=https://你的域名` 并重启；
3. 左侧进入「授权登录」，直接粘贴 Bot Token，填写允许登录的 Telegram
   用户 ID（可用 `@userinfobot` 查询），保存。

未配置 Token 或允许用户 ID 时，`/tgadmin/login` 会跳转到密码登录页。
配置完成后，`/tgadmin/login` 默认显示 Telegram 授权登录；密码登录只保留在
`/tgadmin/passwd_login`，不会出现在默认登录页。列表外的用户即使完成 Telegram
授权也会被拒绝。用户中心 `/portal` 使用同一个 OAuth 机器人，但不限制允许
登录的 Telegram 用户 ID。

## 克隆机器人

- 在网页「克隆」页粘贴 BotFather token，选择主题并启动；
- 也可以在「机器人」列表点击「克隆」，自动带入该机器人的 token；
- 一个机器人只能克隆一次；
- 网页进程和旧 Bot 进程不能同时轮询同一个 token，否则 Telegram 返回 `409 Conflict`；
- 机器人转让成功后，关联克隆会自动停止；
- 克隆 token 使用 `CLONE_TOKEN_KEY` 加密保存。

## 定时内容

- 从「频道」列表点击「定时内容」：已有任务会直接进入工作区，没有任务会提示创建；
- 侧栏「定时内容」默认显示所有频道的定时任务列表；
- 每个频道最多一个未归档任务；
- 删除任务会归档并清除未来计划，历史发送记录保留；
- 频道转让、消失或不再由工具管理后，任务会自动归档。

## 数据与安全

- SQLite：账号会话、频道登记、机器人 token、Ads token、AI token、网页密码状态——
  `data/channel_tool/channel_tool.db`
- PostgreSQL：主题内容、频道桥接、定时任务、发送历史、克隆机器人
- 图片：`data/images`
- 默认只监听本机；SQLite 中的会话字符串、手机号、API Hash 和各类 token
  使用 AES-SIV 加密，密钥来自 `TOKEN_ENCRYPTION_KEY`（留空回退到
  `CLONE_TOKEN_KEY`）。密钥必须长期稳定，更换后旧数据无法解密。
- 数据库和 `.env` 均包含敏感信息，请勿提交或公开。

详细说明见 [`docs/CHANNEL_TOOL.md`](./docs/CHANNEL_TOOL.md)。

## 测试

```bash
ruff check app tests
mypy app
pytest -q
```

设置 `TEST_DATABASE_URL` 可运行 PostgreSQL 集成测试（测试会重建 schema，
必须使用一次性数据库）。CI 已自动提供该数据库。

## 健康检查

- `GET /healthz`：进程存活，无需登录
- `GET /readyz`：SQLite、数据目录与 PostgreSQL 均可用；否则返回 503
- `/`：公开落地页
- `/portal`：用户中心（未登录跳转 `/portal/login`）
- `/tgadmin`：管理后台（未登录跳转 `/tgadmin/login`）
- `/tgadmin/login`：管理员 Telegram 授权登录
- `/tgadmin/passwd_login`：管理员网页密码登录
- `/login`、`/passwd_login`：旧地址别名
