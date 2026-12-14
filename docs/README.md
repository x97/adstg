# AutoTgPost 文档索引

| 文档 | 内容 |
|---|---|
| [PRD](./PRD.md) | 产品需求、范围、流程、状态机、验收标准、已确认决策 |
| [TECH_DESIGN](./TECH_DESIGN.md) | 架构、进程划分、调度/发送/生成管线、配额、安全、部署、测试 |
| [schema.sql](./schema.sql) | PostgreSQL 初始 DDL、枚举、索引、约束、触发器、种子配置 |
| [CONTENT_IMPORT](./CONTENT_IMPORT.md) | 本地预生成内容 JSON 格式、导入脚本、默认全局主题、部署步骤 |
| [INTERFACES](./INTERFACES.md) | Python 领域类型、Provider/Repository/Service Protocol、Worker 契约、错误分类 |
| [CHANNEL_TOOL](./CHANNEL_TOOL.md) | 独立多账号网页工具：多账号登录、汇总频道、创建/修改、详情页转让、2FA |

## M1 代码

- 应用入口：`app/main.py`（FastAPI + aiogram）
- 应用工厂：`app/factory.py`
- 数据库模型：`app/db/models.py`
- 频道接入/权限/条款：`app/bot/handlers/`、`app/services/`
- 启动说明：根目录 [`README.md`](../README.md)
- 依赖与测试：`pyproject.toml`、`tests/`

## 已确认的核心决策

- 公开机器人，任意频道可添加；首次使用确认条款。
- 配置只走 Telegram Bot 私聊；频道内仅保留可关闭的引导消息。
- 当前阶段内容由本地 AI 预生成，通过 JSON 导入 PostgreSQL；服务器端不调用 LLM。
- 8 个全局主题（修车/汽车、茶艺、花艺、会所、cosplay、国际象棋、虚拟货币、游乐园）所有频道共用，各频道游标独立。
- 支持图文与纯文本帖子；全自动发布，管理员可暂停。
- 每频道固定一个内容版本，第 100 条后回到第 1 条循环。
- 服务器端 DeepSeek 生成管线保留为后续 M3 方案，当前不启用。

## 下一步

1. 确认 AI 生图供应商、图库供应商、DeepSeek 默认模型、公开配额、本地存储方式。
2. 按 `TECH_DESIGN.md` 的 M1–M5 搭建骨架。
3. 先做 M1：Bot/Webhook/DB/频道接入/深链/权限/条款。
