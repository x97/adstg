# 本地内容导入与全局主题库

当前阶段采用 **本地预生成 → 导入数据库 → 服务器只读发送** 的模式：

1. 在本地用任意 AI 工具生成主题文案（可选配图），输出本页约定的 JSON。
2. 运行 `scripts/import_content.py` 把内容写入服务器的 PostgreSQL。
3. 频道管理员在机器人私聊里选择全局主题，设置发送频率。
4. 调度器按计划发送；服务器端**不调用任何 LLM**。

默认全局主题（由 `scripts/seed_themes.py` 创建）：

| 主题 | 内容方向 |
|---|---|
| 修车/汽车 | 汽车维修保养、最新汽车动态、车辆信息 |
| 茶艺 | 茶叶分类、如何品茶喝茶、茶具 |
| 花艺 | 如何插花、鲜花种类介绍 |
| 会所 | 高端场所/高端建筑，水疗 SPA、会所建筑与内部装修 |
| cosplay | 二次元角色扮演 |
| 国际象棋 | 国际象棋规则、开局、战术、残局、比赛与训练 |
| 虚拟货币 | 区块链与虚拟货币、钱包安全、交易所与风险防骗（不构成投资建议） |
| 游乐园 | 游乐园与主题公园科普：过山车、摩天轮、水上乐园、巡游演出与游玩攻略 |

导入到其他主题名时会自动创建新的全局主题。

---

## 1. 部署 / 升级步骤

### 已有数据库

```bash
# 1) 备份数据库和图片目录
# 2) 应用幂等迁移：topics.channel_id / image_assets.channel_id 允许 NULL
python scripts/apply_migrations.py

# 3) 创建 8 个默认主题和 V1 版本（可重复执行）
python scripts/seed_themes.py

# 4) 导入本地生成的内容
python scripts/import_content.py content/tea.json
```

### Docker

先重新构建镜像（Dockerfile 需要包含 `scripts/`）：

```bash
docker compose build bot
docker compose run --rm bot python scripts/apply_migrations.py
docker compose run --rm bot python scripts/seed_themes.py
docker compose run --rm -v "$PWD/content:/content:ro" bot \
  python scripts/import_content.py /content/tea.json
docker compose up -d bot
```

新库不需要手动迁移：容器首次初始化时会使用更新后的 `docs/schema.sql`。

---

## 2. JSON 格式

一个文件对应一个主题/版本，也允许顶层是对象数组（一次导入多个主题）。

```json
{
  "topic": "茶艺",
  "description": "茶叶分类、品茶方法、茶具知识",
  "version": "V1",
  "language": "zh-CN",
  "hashtags": ["#茶艺", "#茶文化"],
  "posts": [
    {
      "text": "绿茶是不发酵茶，冲泡水温建议 80–85℃。\n\n第二段会保留换行。",
      "hashtags": ["#绿茶"],
      "image": "./images/tea/green-tea.jpg"
    },
    {
      "text": "紫砂壶适合冲泡乌龙茶和普洱。",
      "button": {"label": "了解更多", "url": "https://example.com/tea"}
    },
    {
      "text": "一条多图帖子的正文。\n\n最多 10 张图，按 images 数组顺序发送。",
      "hashtags": ["#茶具"],
      "images": [
        {
          "path": "images/tea/teapot-1.jpg",
          "source": "stock",
          "source_url": "https://www.pexels.com/photo/example-123/",
          "author": "Example Photographer",
          "license": "Pexels License",
          "license_url": "https://www.pexels.com/license/"
        },
        {
          "path": "images/tea/teapot-2.jpg",
          "source": "stock",
          "source_url": "https://www.pexels.com/photo/example-456/",
          "author": "Example Photographer",
          "license": "Pexels License",
          "license_url": "https://www.pexels.com/license/"
        }
      ]
    }
  ]
}
```

### 字段

| 字段 | 必填 | 说明 |
|---|---|---|
| `topic` | 是 | 主题名，1–80 字符；作为全局主题的幂等键（大小写不敏感） |
| `description` | 否 | 主题简介；主题已存在时会更新简介 |
| `version` | 否 | 版本名，默认 `V1`；已存在时向该版本追加 |
| `language` | 否 | 默认 `zh-CN` |
| `hashtags` | 否 | 主题级默认标签；帖子自己的标签会合并去重 |
| `posts` | 是 | 1–500 条 |
| `posts[].text` | 是 | 纯文本，1–1024 字符；保留换行 |
| `posts[].hashtags` | 否 | 最多 64 字符/个 |
| `posts[].image` | 否 | 单图帖的本地图片路径（相对 JSON 文件目录）；支持 JPEG/PNG，≤10 MB |
| `posts[].images` | 否 | 多图帖图片数组，1–10 项；与 `image` 不能同时使用 |
| `posts[].images[].path` | 是 | 本地图片路径（相对 JSON 文件目录）；支持 JPEG/PNG，≤10 MB |
| `posts[].images[].source` | 否 | `ai` / `stock` / `upload`，默认 `stock` |
| `posts[].images[].source_url` | 否 | 图片原始页面/来源 URL，记录到 `image_assets.source_url` |
| `posts[].images[].author` | 否 | 图片作者，记录到 `image_assets.author` |
| `posts[].images[].license` | 否 | 许可证名称，例如 `Pexels License`、`CC BY-SA 4.0` |
| `posts[].images[].license_url` | 否 | 许可证 URL，记录到 `image_assets.license_url` |
| `posts[].image_source` | 否 | 单图帖的 `ai` / `stock` / `upload`，默认 `ai`；第三方图库图片用 `stock` |
| `posts[].image_source_url` | 否 | 单图帖的图片原始页面/来源 URL |
| `posts[].image_author` | 否 | 单图帖的图片作者 |
| `posts[].image_license` | 否 | 单图帖的许可证名称 |
| `posts[].image_license_url` | 否 | 单图帖的许可证 URL |
| `posts[].button` | 否 | `{label, url}`；URL 必须是 http/https；2 张以上图片的相册不支持按钮 |

说明：

- **图片必须是本地文件**，不支持远程 URL；导入时会复制到图片存储目录（默认 `data/images/`），数据库存储键为 `images/themes/{version_id}/...`。
- 第三方图片请填写来源/作者/许可证等元数据；使用 CC BY / CC BY-SA 等需要署名的素材时，应在文案或按钮中保留作者和许可证信息。
- Pexels 图片使用 `Pexels License`：可免费用于商业项目，不强制署名，但不得转售未修改的原图。抓取脚本会记录每张图的 Pexels 相片页 `source_url` 和许可证 URL；作者字段留空，可在相片页查看。
- 没有 `image` / `images` 的帖子会作为纯文本消息发送。
- 1 张图使用 `sendPhoto`，caption 上限 1024 字符；2–10 张图使用 `sendMediaGroup` 相册，caption 同样放在第一张图上，上限 1024 字符。相册不支持按钮。
- 同一个帖子内不能重复使用同一张图片（按文件内容哈希判断），否则导入失败。
- 文案按纯文本处理，HTML 标签会被转义，不会被解释。
- 同一版本内文案完全相同的条目会被跳过（按归一化文本哈希判断）。
- 导入是**追加式**的：不会修改或删除已有内容。需要更换内容时请使用新的 `version` 名称。
- 帖子的最终发送长度也会校验：图文 ≤1024 字符（含标签），纯文本 ≤4096 字符。

---

## 3. 命令

```bash
# 校验但不写库
python scripts/import_content.py content/tea.json --dry-run

# 导入单个文件
python scripts/import_content.py content/tea.json

# 递归导入目录下所有 *.json
python scripts/import_content.py content/

# 覆盖数据库连接
python scripts/import_content.py content/tea.json --database-url postgresql+asyncpg://...
```

退出码：`0` 成功；非 0 表示校验或写入失败。重复导入同一文件会显示“跳过 N”。

---

## 4. 版本与多频道

- 多个频道可以同时使用同一个全局版本；每个频道有自己的投放游标，互不影响。
- 新频道选择主题时，会自动使用该主题下**最新的、有内容的版本**。
- 已创建的投放计划固定使用创建时的版本；导入新版本不会自动切换。
- 想给已有主题追加内容：继续使用相同的 `version`（例如 `V1`）。
- 想发布一批全新内容：使用新的 `version`（例如 `V2`），新频道会优先选择 V2。
- 某条共享内容被禁用/隔离后，所有使用该版本的频道都会跳过它。

---

## 5. 本地生成与图片池打包（推荐流程）

多图内容用两步流水线，文案和图片分开准备：

```bash
# 1) 抓 Pexels 图片池（默认走 Jina Reader，不需要 API Key）
python scripts/fetch_pexels_images.py --per-theme 300 --pages 2 \
  --proxy http://127.0.0.1:7897

# 2) 把 100 篇草稿 + 图片池打包成可导入 JSON
python scripts/build_content_package.py

# 3) 校验（不写库）
python scripts/import_content.py \
  content/v2/car/car.json content/v2/tea/tea.json content/v2/flowers/flowers.json \
  content/v2/clubs/clubs.json content/v2/cosplay/cosplay.json \
  content/v2/chess/chess.json content/v2/crypto/crypto.json \
  content/v2/amusement/amusement.json --dry-run

# 4) 正式导入
python scripts/import_content.py \
  content/v2/car/car.json content/v2/tea/tea.json content/v2/flowers/flowers.json \
  content/v2/clubs/clubs.json content/v2/cosplay/cosplay.json \
  content/v2/chess/chess.json content/v2/crypto/crypto.json \
  content/v2/amusement/amusement.json
```

> 不要直接对 `content/v2/` 目录运行导入：目录里还有 `manifest.json`、`draft.json`
> 和 `parts/` 分片，它们不是导入格式。请按上面的方式显式列出最终 JSON。

目录结构：

```text
content/v2/{theme}/
  parts/part1.json ... part5.json   文案草稿（每片 20 篇）
  manifest.json                     Pexels 图片池元数据
  images/pexels-*.jpg               图片文件
  draft.json                        合并后的草稿（审计用）
  {theme}.json                      最终可导入 JSON
```

文案草稿的每篇结构（由 AI 生成，**不含图片路径**）：

```json
{
  "text": "300–600 字的正文",
  "hashtags": ["#子话题"],
  "image_count": 6,
  "subtopic": "发动机/机油"
}
```

约束：

- 每个主题 100 篇，`image_count` 按顺序严格循环 `[1, 6, 4, 6, 6, 4, 6, 6, 4, 6]`，
  即 10 篇单图 + 30 篇四图 + 60 篇六图。
- `subtopic` 必须等于 `fetch_pexels_images.py --dry-run` 打印的某个图片池标签，
  打包脚本会优先用同标签图片，再回退到主题图片池。
- `build_content_package.py` 会校验篇数、比例、文案 300–600 字、标签数量、正文去重、
  caption ≤1024 字符；任何一项不合格都会拒绝生成最终 JSON。

如果要手写最终导入 JSON，也可以直接使用上面的 `images` 数组结构，不经过草稿流水线。

---

## 6. 排错

| 现象 | 处理 |
|---|---|
| `topics.channel_id 仍为 NOT NULL` | 先运行 `python scripts/apply_migrations.py` |
| `图片不存在` / `不支持的图片格式` | 检查相对路径是否在 JSON 目录内，格式是否为 JPEG/PNG |
| `一个帖子最多 10 张图片` | Telegram 相册上限 10 张，拆成多条帖子 |
| `多图相册帖子不支持 button` | 相册不能带按钮；把按钮移到文案链接或改为单图帖 |
| `同一个帖子不能重复使用同一张图片` | 多图帖里去重；不同路径但内容相同的图片也会被判重 |
| `图片说明超过 1024 个字符` | 图片帖文案 + 标签过长，缩短文案或去掉标签 |
| 重复导入全部“跳过” | 正常幂等行为；要新增内容请修改文案或使用新版本 |
| `目标版本已归档` | 使用新的 `version` 名称 |
| 主题选择列表为空 | 先运行 seed 和 import；确认对应版本有 `approved` 内容 |
