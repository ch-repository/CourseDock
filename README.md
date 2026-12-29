# CourseDock · 个人学习坞

一个只给自己用的学习站：把课程视频按「系列 / 剧集」管理起来，在线播放并自动保存进度，用「学习计划 + 日历」安排每天看几集，每天固定时间通过飞书机器人提醒今天该学什么。项目里同时附带一个**可以在本地单独运行的 B 站下载脚本**（`downloader/`），先把合集 / 分 P / 系列下载到自己的电脑，再上传到学习站。

- 学习站就是学习站：网站本身**不包含**任何 B 站解析、下载逻辑，也**不保存** B 站 Cookie。
- 下载脚本和网站放在同一个项目目录里，但业务完全分开；不配置下载脚本时，网站照样可以手动上传视频使用。
- 面向单用户、单台服务器部署：只有 Caddy 的 80/443 对外，其余组件（Web、Worker、SQLite、媒体文件）都不直接对外暴露。

---

## 1. 技术栈与部署方式

| 部分 | 选型 | 说明 |
| --- | --- | --- |
| Web | Python 3.12 + Flask 3 + Gunicorn | 单用户，服务端渲染页面 + 少量原生 JS，没有前端构建步骤 |
| 数据库 | SQLite（WAL 模式） | 单文件，在线备份 API 生成一致性快照；配合 `BEGIN IMMEDIATE` 处理并发写入 |
| 后台任务 | 独立 Worker 进程（`python -m app.worker`） | 媒体处理队列（FFmpeg / ffprobe 转封装、转码、生成封面）+ 飞书每日提醒调度线程 |
| 媒体处理 | FFmpeg / ffprobe | H.264 + AAC 直接无损转封装（faststart）；其他编码离线转码为 H.264 + AAC（最高 1920×1080） |
| 反向代理 | Caddy 2（Docker 官方镜像） | 自动申请 / 续期 HTTPS 证书；只暴露 80/443；流式转发 Range 请求 |
| 部署 | Docker Compose | `web`、`worker`、`caddy` 三个服务，镜像内以非 root 用户（uid 10001）运行 |
| 下载脚本 | Python 3.11+（标准库 + yt-dlp + FFmpeg） | 位于 `downloader/`，本地运行，与服务器完全解耦 |
| 密码 / 令牌 | Argon2id 密码哈希；上传 Token 只存 SHA-256 哈希与前缀 | 会话签名 Cookie（HttpOnly / SameSite=Lax / HTTPS 下 Secure）+ CSRF 校验 |

**为什么这样选**：单用户场景下不需要 PostgreSQL、Redis、消息队列或前端框架；Flask + SQLite + 一个 Worker 足够稳、好备份、好迁移，出问题时用 `sqlite3` 和日志就能查清楚。媒体处理是最重的一步，放在 Worker 里串行执行，网页请求不会被转码卡住。

---

## 2. 目录结构

```text
CourseDock/
├── app/                        # 学习站后端与页面
│   ├── __init__.py             # Flask 应用工厂
│   ├── config.py               # 环境变量读取与默认值
│   ├── db.py / schema.sql      # SQLite 连接、事务、表结构
│   ├── security.py             # Argon2id、密码校验、Token 生成与哈希
│   ├── timeutil.py             # 时区、ISO 时间、星期格式化
│   ├── cli.py                  # init-db / create-user / set-password / purge-trash
│   ├── worker.py               # Worker：处理队列 + 提醒调度
│   ├── services/               # 业务逻辑（课程、上传、媒体处理、进度、计划、提醒）
│   ├── views/                  # 页面路由与 JSON API
│   ├── templates/              # Jinja2 模板
│   └── static/                 # CSS / JS（原生，无构建）
├── downloader/                 # B 站下载与上传脚本（可单独拷走运行）
│   ├── coursedock_dl/          # 脚本源码（CLI、解析、格式选择、下载、校验、上传）
│   ├── config.example.toml     # 下载器配置示例（复制为 config.toml）
│   ├── requirements.txt        # yt-dlp
│   └── README.md               # 下载脚本详细说明
├── deploy/
│   ├── entrypoint.sh           # 容器入口：init-db 后启动 web 或 worker
│   ├── backup.py               # SQLite 在线快照 + 校验文件 + 可选媒体校验清单
│   └── setup-server.sh         # 服务器目录准备（生成 .env、设置目录属主）
├── config/Caddyfile            # Caddy 反向代理配置
├── Dockerfile / compose.yaml   # 容器与编排
├── wsgi.py                     # Gunicorn 入口
├── requirements.txt            # 运行依赖；requirements-dev.txt 含测试工具
├── .env.example                # 服务器环境变量模板
├── tests/                      # pytest 测试套件
└── README.md
```

运行时数据都在项目根目录下的几个目录里（Docker 部署时由 `compose.yaml` 挂载进容器）：

| 目录 | 内容 |
| --- | --- |
| `data/` | `study.sqlite3`（数据库）；未设置 `SECRET_KEY` 时自动生成的 `secret_key`（**不要**放进备份包或公开） |
| `uploads/` | 分块上传的临时分片与合并后的源文件；处理完成后自动清理 |
| `media/` | `ready/` 处理好的视频、`posters/` 视频封面、`covers/` 课程封面、`trash/` 回收站 |
| `backups/` | `deploy/backup.py` 生成的快照与校验文件 |

---

## 3. 服务器最低配置

- **CPU / 内存**：1 vCPU / 1 GB 内存可以跑起来；建议 **2 vCPU / 2 GB**。H.264 + AAC 的视频只做无损转封装（很快、几乎不吃 CPU）；其他编码会离线转码，CPU 占用高、速度取决于核数与视频长度，属于正常现象。
- **系统**：Ubuntu 22.04 / 24.04 LTS 或 Debian 12（其他能装 Docker 的 Linux 均可）。
- **硬盘**：系统与镜像约 6–10 GB，再加媒体文件。1080p 视频大致 **0.5–1.5 GB / 小时**，按预计总时长 × 1.5 GB 预留；上传中的源文件在 `uploads/` 会短暂再占一份空间，回收站默认保留 7 天。建议至少 40 GB 起步。
- **网络**：有公网 IP 和解析到服务器的域名（申请 HTTPS 证书需要 80/443 可达）。服务器需能访问 `open.feishu.cn`（如果启用飞书提醒）。
- **防火墙**：只放行 `22`（SSH）、`80`、`443`。**不要**开放 8000 端口。

---

## 4. 服务器部署（Docker Compose + Caddy）

### 4.1 准备

1. 域名添加 A/AAAA 记录解析到服务器公网 IP。
2. 安装 Docker Engine 与 Compose 插件（官方安装脚本或发行版仓库包均可），确认 `docker compose version` 可用。
3. 把整个项目目录上传到服务器，例如 `/opt/coursedock`。

### 4.2 初始化并启动

```bash
cd /opt/coursedock
bash deploy/setup-server.sh
nano .env
docker compose up -d --build
docker compose logs -f web worker caddy
```

`setup-server.sh` 会创建 `data/ uploads/ media/ backups/`、把 `.env.example` 复制成 `.env`（若不存在），并在以 root 执行时把这些目录的属主改为容器用户 `10001:10001`。

`.env` 至少修改这几项：

| 变量 | 示例 | 说明 |
| --- | --- | --- |
| `APP_DOMAIN` | `study.example.com` | 解析到本机的域名；Caddy 会据此申请 HTTPS 证书 |
| `APP_BASE_URL` | `https://study.example.com` | 对外访问地址，用于飞书提醒里的链接 |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | `admin` / 一段强密码 | 首次启动且数据库里没有用户时自动创建唯一管理员（至少 8 位，建议 10 位以上）。创建成功后建议从 `.env` 中清空 `ADMIN_PASSWORD` |
| `SECRET_KEY` | `openssl rand -hex 32` 的输出 | 会话签名密钥；留空会自动生成并保存在 `data/secret_key` |
| `SESSION_COOKIE_SECURE` | `1` | 生产环境保持 `1`（只在 HTTPS 下发送会话 Cookie） |
| `FEISHU_WEBHOOK_URL` / `FEISHU_WEBHOOK_SECRET` | 见第 7 节 | 不配置则不会发送提醒 |

也可以把 `ADMIN_PASSWORD` 留空，首次打开网站时在 `/setup` 页面创建管理员（若设置了 `SETUP_CODE`，需要填写该初始化口令）。

启动后访问 `https://你的域名`，用管理员登录即可。**首次登录后请在「设置 → 账号与安全」页签里修改密码**（修改密码会让其他设备上的旧会话失效）。

> 本地/内网体验：若把 `APP_DOMAIN` 设为 `localhost`，Caddy 会使用内部自签证书，访问 `https://localhost` 时浏览器提示证书不受信任，继续访问即可。不想折腾证书时请用下面的「本地开发运行」。

### 4.3 常用运维命令

```bash
docker compose ps
docker compose logs -f --tail=100 web worker caddy
docker compose up -d --build        # 更新代码或修改 .env 后重新部署
docker compose restart worker       # 只重启 Worker
docker compose down                 # 停止（数据都在宿主机目录里，不会丢）
```

- 修改了 `.env` 后需要 `docker compose up -d` 让 `web`、`worker`、`caddy` 重新创建容器才会生效。
- 重置管理员密码（交互输入新密码）：

```bash
docker compose exec web python -m app.cli set-password
```

- 立即清空媒体回收站：`docker compose exec web python -m app.cli purge-trash`（平时由 Worker 按 `TRASH_RETENTION_DAYS` 自动清理）。

### 4.4 升级

覆盖/拉取新代码后执行 `docker compose up -d --build`。数据库表结构在容器启动时由 `init-db` 幂等初始化；升级前建议先做一次备份（见第 8 节）。

---

## 5. 本地开发与运行（不用 Docker）

需要 Python 3.12+ 与 FFmpeg/ffprobe（Windows 可以直接用 `static-ffmpeg` 包自带的二进制，测试套件即如此使用）。

```powershell
cd D:\Desktop\CourseDock
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
```

在项目根目录创建 `.env`（已被 `.gitignore` 排除）：

```dotenv
APP_BASE_URL=http://127.0.0.1:8000
SESSION_COOKIE_SECURE=0
SECRET_KEY=随便一串足够长的随机字符
ADMIN_USERNAME=admin
ADMIN_PASSWORD=你的本地开发密码
REMINDER_ENABLED=0
# 仅当 ffmpeg / ffprobe 不在 PATH 时设置（示例为 static_ffmpeg 自带路径）
# FFMPEG_BIN=D:/Desktop/CourseDock/.venv/Lib/site-packages/static_ffmpeg/bin/win32/ffmpeg.exe
# FFPROBE_BIN=D:/Desktop/CourseDock/.venv/Lib/site-packages/static_ffmpeg/bin/win32/ffprobe.exe
```

```powershell
.venv\Scripts\python -m app.cli init-db
.venv\Scripts\python -m waitress --listen=127.0.0.1:8000 --threads=8 wsgi:app
# 另开一个终端启动 Worker（处理上传视频、发送提醒）
.venv\Scripts\python -m app.worker
```

浏览器打开 `http://127.0.0.1:8000`。`waitress` 只是本地开发用的 WSGI 服务器，生产环境请用 Docker Compose 里的 Gunicorn。

运行测试（会真实调用 FFmpeg 生成/处理样例视频，并启动临时本地 HTTP 服务测试上传脚本）：

```powershell
.venv\Scripts\python -m pytest -q
```

---

## 6. 功能与规则

### 6.1 登录与访问控制

- 单用户：系统里只有一个管理员账号，关闭注册；首次没有账号时才会出现 `/setup` 初始化页面（可配合 `SETUP_CODE`）。
- 登录失败限流：同一来源连续输错 5 次，限制登录 15 分钟。
- 可选「在此设备上保持登录 30 天」（`SESSION_DAYS`）；未勾选时使用浏览器会话 Cookie。
- 修改密码后递增 `auth_version`，其他设备上的旧会话立即失效。
- 全站页面、媒体文件、封面、上传接口都需要登录（上传接口也接受上传 Token）；响应头带 CSP、`X-Content-Type-Options`、`X-Frame-Options`、`Referrer-Policy`；CSRF 校验覆盖所有写操作。
- 视频文件不通过静态目录公开：`<video>` 通过受保护的 `/media/videos/<id>` 读取，支持 HTTP Range 拖动播放；源文件名从不直接用作服务器路径。

### 6.2 课程、上传与排序

- 在「课程」页新建课程（名称、简介），进入「管理课程」页上传视频。
- **浏览器上传**：拖拽或点击选择，支持批量（mp4 / m4v / mkv / mov / webm / flv / ts / avi / wmv / mpg / mpeg，默认单文件上限 20 GiB）。文件按 8 MiB 分块上传；中断后回到管理页，在「继续上传」列表里点继续并重新选择同一文件，会从已上传的分块接着传；相同内容重复提交会自动去重。上传队列会显示每集进度，完成后页面自动刷新并显示新剧集。
- **处理流程**：`上传完成 → queued（等待处理）→ processing（处理中）→ ready（可播放）` 或 `failed（处理失败）`。只有 `ready` 的剧集才会出现在播放、学习计划、进度统计和提醒里。
- **兼容处理**：H.264 + AAC 的视频无损转封装为 faststart MP4；其他情况（如 HEVC、mpeg4、mp3 音轨等）离线转码为 H.264 + AAC，最高 1920×1080，并生成视频封面。处理失败会显示可读的原因，可在管理页点「重试」。
- 每集剧集有稳定的内部 ID；管理页可**编辑标题/简介、上移/下移/拖拽排序、删除**。排序只改变观看顺序，已记录的观看进度跟着剧集 ID 走，不会丢失或错位。
- 删除剧集或课程时，媒体文件进入 `media/trash/` 回收站，按 `TRASH_RETENTION_DAYS` 保留后由 Worker 清理；删除不可通过网页撤销。
- 课程封面可上传 JPG / PNG / WebP（最大 5 MB），不设置时使用第一集视频画面。

### 6.3 在线学习与进度

- 播放器支持播放/暂停、拖动进度、±10 秒、倍速、静音、全屏；快捷键：空格播放/暂停、←/→ 快退/快进 10 秒、F 全屏、M 静音。
- 进度自动保存：播放中定时心跳、暂停/拖动后保存、切换剧集或离开页面时用 `sendBeacon` 兜底。刷新页面、重新登录、换设备后都会回到上次位置并提示「已从 mm:ss 继续播放」。
- 完成规则：**观看到的最大位置 ≥ 时长 90%**，或**视频自然播完且最大位置 ≥ 80% 并距结尾 ≤ 60 秒**，自动标记完成；也可以随时「标记本集完成 / 取消完成标记」或「跳过本集 / 取消跳过」。完成的剧集再次播放不会降低完成度；完成度按最大位置单调递增。
- 课程完成百分比按**剧集时长加权**计算；顶部同时显示「已完成 x/y 集」。跳过的剧集不计入完成，也不计入计划待学，但仍保留在课程统计中（计入课程总时长，跳过前已看的进度照常计入）；取消跳过或标记完成前课程不会达到 100%。
- 多设备：取所有设备中最高的观看位置作为最大进度；上次观看位置以最近一次心跳为准。
- 「今日观看」：按当天实际播放用时累计（倍速播放按实际耗时计；暂停、拖动进度、缓冲不计），随进度保存一起上报，跨天按 `Asia/Shanghai` 零点清零；总览页显示今日观看时长。
- 「已看到第几集 / 继续学习」：优先回到上次观看且未完成的剧集；若上次那集已完成，则回到顺序中第一集未完成且未跳过的剧集。管理页排序后，这一规则依然成立。

### 6.4 学习计划与日历

- 在「新建学习计划」里选择课程、开始日期（今天或之后）、每个学习日看几集（1–50）、每周哪几天学习。**同一门课程最多一个进行中/暂停中的计划**；为已有计划的课程新建计划会自动结束旧计划并保留历史日历记录。全部剧集都已完成或跳过的课程不能再建计划。
- **排课规则**：
  - 每个学习日从顺序里最靠前的未完成、未跳过剧集开始，安排设定的集数；
  - **今天固定**：当天的任务在当天第一次打开学习页/总览/日历（或当天提醒发出）时固定成快照，之后即使改计划、排序、再加休息日，今天的任务都不变；
  - **未来动态**：今天之后的日历是按当前完成情况、计划设置、休息日实时预测的；今天没学完的内容明天会优先重复出现（顺延），直到完成；提前看完的剧集自动从未来安排里消失；后面的安排整体前移；
  - 过去没完成的日子在历史里保留为「未完成」，不会被改写；
  - 完成的判定按本地时区（`Asia/Shanghai`）的完成日期，和学习日对得上算按时，否则算补完。
- **休息日**：只能给今天之后的日期设置（或取消）休息日，对应课程当天不排新任务，预测自动顺延。
- **暂停 / 恢复 / 调整 / 结束**：
  - 暂停：从当天起暂停，历史保留，暂停期间不生成任务、不排预测（也不计入「未完成」）；
  - 恢复：从恢复当天重新生成当天任务并固定，暂停的日期不会被补排成「未完成」；
  - 调整（每周学习日、每天集数）：只影响今天之后的日历；
  - 结束：结束计划并保留之前的历史记录。
- **再学几集**：今天任务已完成（或想加量）时，可以把接下来的未完成剧集手动加入今天；休息日也可以手动加餐。加餐只作额外记录，不参与当天「已完成 / 未完成」判定；没看完的加餐会顺延到之后。
- 总览页显示今日任务完成进度、全部课程统计、每门课程的计划状态；日历页展示月历、每日任务详情和当前计划卡片。

### 6.5 飞书每日提醒

在每个学习日（有计划且当天有任务的日子）的固定时间，Worker 的提醒线程会向飞书群自定义机器人发送一张卡片：今天的课程名称、第几集到第几集、每集标题与时长、预计学习时长，以及**可点击的直达链接**（第一集待学内容的深链 `/courses/<id>?ep=<episode_id>`，打开就是学习页并自动定位到该集）。链接是普通登录保护页面，不带任何长期 Token；未登录时先跳到登录页，登录后自动回到目标页。

配置步骤：

1. 在飞书群聊「设置 → 群机器人」添加自定义机器人，复制 Webhook 地址。
2. 安全设置勾选「签名校验」，复制签名密钥（不要开启需要公网回调的安全选项）。
3. 把配置写入服务器 `.env` 并 `docker compose up -d`：

```dotenv
FEISHU_WEBHOOK_URL=https://open.feishu.cn/open-apis/bot/v2/hook/…
FEISHU_WEBHOOK_SECRET=你的签名密钥
REMINDER_ENABLED=true
REMINDER_TIME=20:00              # 按 APP_TIMEZONE（默认 Asia/Shanghai）
REMINDER_GRACE_MINUTES=180       # 到点后 3 小时内仍会补发；超过则记为 missed
REMINDER_MAX_ATTEMPTS=4          # 失败重试间隔 30s / 120s / 300s
REMINDER_NOTIFY_EMPTY=false      # 当天没有任务时是否也发“今日无学习任务”
REMINDER_DONE_MODE=summary       # summary=发完成摘要；skip=不发只记录
```

4. 打开网站「设置」页（默认打开「学习提醒」页签）确认显示「已配置」，可点「发送测试提醒」立即验证（测试消息不影响当天正式提醒，也不会写入每日去重记录）。

规则与安全：

- 每个用户每天只会有**一条**提醒记录，数据库唯一约束 `(user_id, kind, remind_date)` 保证服务重启或重复调度也不会重复发送。
- 发送前先生成快照并落库；重试时复用同一份快照，不会因为期间计划变化而发两份不一致的内容。
- Webhook 与签名密钥**只从环境变量读取**，不进数据库、不出现在网页源码里、不写入备份快照；设置页只显示「已配置 / 未配置」。请求使用飞书要求的 HMAC-SHA256 时间戳签名。
- 提醒时间到达时如果当天还没有固定任务，会先生成/固定今天的任务，再生成提醒内容。
- 提醒记录在「设置 → 学习提醒」的「提醒记录」卡片中查看：已发送 / 发送失败 / 无需发送 / 已错过等，失败会带上最后一次错误。

---

## 7. 环境变量一览（服务器）

完整带注释的模板见 [.env.example](.env.example)。常用项：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `APP_BASE_URL` | `http://127.0.0.1:8000` | 对外地址，用于提醒链接等 |
| `APP_TIMEZONE` | `Asia/Shanghai` | 学习计划「今天」与提醒时间使用的时区 |
| `SECRET_KEY` | 自动生成到 `data/secret_key` | Flask 会话签名密钥 |
| `SESSION_COOKIE_SECURE` | 按 `APP_BASE_URL` 是否 https | 是否仅 HTTPS 发送会话 Cookie |
| `SESSION_DAYS` | `30` | 保持登录天数 |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` / `SETUP_CODE` | `admin` / 空 / 空 | 首次初始化管理员 |
| `UPLOAD_CHUNK_SIZE` | `8388608`（8 MiB） | 分块大小；修改后 Caddy 的 `request_body` 上限要同步放宽 |
| `MAX_UPLOAD_BYTES` | `21474836480`（20 GiB） | 单文件最大大小 |
| `TRANSCODE_MAX_WIDTH` / `TRANSCODE_MAX_HEIGHT` | `1920` / `1080` | 转码输出分辨率上限 |
| `TRANSCODE_CRF` / `TRANSCODE_PRESET` | `23` / `veryfast` | 转码质量与速度（preset 越慢文件越小、CPU 越久） |
| `FFMPEG_BIN` / `FFPROBE_BIN` | `ffmpeg` / `ffprobe` | 非 Docker 部署时可指定绝对路径 |
| `TRASH_RETENTION_DAYS` | `7` | 回收站保留天数 |
| `WORKER_POLL_SECONDS` | `2` | Worker 轮询间隔 |
| `FEISHU_*` / `REMINDER_*` | 见上节 | 飞书提醒配置 |
| `APP_DOMAIN` | `study.example.com` | 仅 Caddy 使用；需与 `APP_BASE_URL` 的域名一致 |

数据目录也可以用 `DATA_DIR`、`DATABASE_PATH`、`UPLOADS_DIR`、`MEDIA_DIR`、`BACKUP_DIR` 覆盖（Docker 中固定为 `/srv/study/...`，无需设置）。

---

## 8. 备份、恢复与演练

### 8.1 备份

`deploy/backup.py` 只依赖 Python 标准库，使用 SQLite 在线备份 API，可以在 Web/Worker 运行时安全执行：

- 生成 `backups/study-YYYYmmdd-HHMMSS.sqlite3` 一致性快照，并执行 `PRAGMA integrity_check`；
- 在快照旁边写入同名 `.sha256` 校验文件；
- 默认只保留最近 N 份（`--keep`），自动清理更早的快照；
- 可选 `--include-media media`：额外生成 `media-manifest-<时间>.json`（每个媒体文件的相对路径、大小、SHA-256），用来发现媒体文件丢失或损坏——它**不复制**媒体文件本身。

```bash
# 方式一：在宿主机执行（需要 python3，直接读写 bind mount 的目录）
cd /opt/coursedock
python3 deploy/backup.py --database data/study.sqlite3 --backup-dir backups --keep 14

# 方式二：在 web 容器内执行
docker compose exec -T web python /srv/study/deploy/backup.py \
  --database /srv/study/data/study.sqlite3 --backup-dir /srv/study/backups --keep 14
```

快照里包含：用户（只有 Argon2id 密码哈希）、课程、剧集、计划与日历快照、观看进度、上传 Token 的哈希与前缀、提醒记录。**不包含** `.env`、`data/secret_key`、B 站 Cookie（服务器本来就不保存）、飞书 Webhook/密钥、媒体文件。建议把 `backups/` 定期同步到另一台机器或对象存储，并用 `rsync` 等工具单独备份 `media/`（媒体文件较大，不需要每次跟数据库一起全量拷贝）。

cron 示例（每天 04:30 备份数据库并生成媒体校验清单，保留 14 份）：

```cron
30 4 * * * cd /opt/coursedock && python3 deploy/backup.py --database data/study.sqlite3 --backup-dir backups --keep 14 --include-media media >> backups/backup.log 2>&1
```

### 8.2 恢复

```bash
cd /opt/coursedock
docker compose stop web worker
cd backups && sha256sum -c study-20261226-073315.sqlite3.sha256 && cd ..
rm -f data/study.sqlite3-wal data/study.sqlite3-shm      # 清掉旧库残留的 WAL 文件
cp backups/study-20261226-073315.sqlite3 data/study.sqlite3
docker compose start web worker
```

恢复后登录网站检查课程、进度、计划是否正常。若媒体目录也损坏了，先恢复 `media/`（例如从 `rsync` 备份拷回），再用 `media-manifest-*.json` 核对文件数量和 SHA-256。

### 8.3 恢复演练（建议每月一次）

1. 任选最新快照，按 8.2 的方法恢复到一个**临时目录**而不是生产目录，例如 `/tmp/coursedock-drill/`：复制项目代码，把快照放到 `data/study.sqlite3`，设置 `DATA_DIR=/tmp/coursedock-drill/data` 等环境变量，用 `ADMIN_PASSWORD=` 空值启动一个临时实例（不同端口）或用 `sqlite3` / Python 打开快照核对 `users / courses / episodes / progress / plans` 行数与 `PRAGMA integrity_check`。
2. 在临时实例上尝试登录、打开一门课程播放几秒，确认数据库与媒体文件可用。
3. 记录耗时与发现的问题，然后删除临时目录。恢复演练不需要动生产数据。

---

## 9. 安全说明

- 只有 Caddy 监听公网 80/443；Web 只在 Compose 内网暴露 8000，Worker、SQLite、`uploads/`、`media/` 均不对公网开放。
- 媒体、封面都经过登录校验与权限检查后才返回，不支持路径穿越；数据库里的媒体路径是受控的相对路径，用户上传的原始文件名只用于展示标题。
- 视频上传必须通过 ffprobe 校验为含有效视频流的媒体文件，才进入处理队列；处理失败不会生成可播放条目。
- 密码使用 Argon2id；登录有失败限流；会话 Cookie 采用 HttpOnly / SameSite=Lax，HTTPS 部署下自动 Secure；所有写操作校验 CSRF。
- 上传 Token 以 `cdl_` 开头，只显示一次；服务器只保存 SHA-256 哈希与前缀，可随时在设置页撤销；Token 只能访问导入/上传相关接口，不能登录网站或修改设置。
- 飞书 Webhook 与签名密钥只存在服务器环境变量中，不写入数据库、备份快照、日志或任何前端页面；提醒链接只包含普通登录保护页面地址，不带长期令牌。
- 下载器只读取你本机浏览器或你指定的 Cookie 文件，用于访问你账号本来就有权限观看的内容；脚本不会绕过 DRM、付费墙或地区限制，也不会把 Cookie 上传到学习站。请勿使用来路不明的 Cookie，不要把 `downloader/config.toml`、Cookie 文件、`.env`、Token 提交到公开仓库或发给他人。
- `.env`、Cookie、Token、飞书密钥被 `.gitignore`、`.dockerignore` 和备份脚本排除在常规产物之外。
- Caddy 响应头附加 HSTS（`max-age=31536000`）、`X-Content-Type-Options: nosniff`、`Referrer-Policy: strict-origin-when-cross-origin`、`Permissions-Policy`；应用自身再附加 CSP 等安全响应头。

---

## 10. B 站下载脚本（`downloader/`）

下载脚本就在本项目 `downloader/` 目录里，**不需要部署到服务器**，在你自己的电脑上单独运行即可：

```powershell
cd downloader
pip install -r requirements.txt          # 安装 yt-dlp；需要 Python 3.11+
# 另需 FFmpeg/ffprobe：已在 PATH 中即可；否则装 FFmpeg，或 pip install static-ffmpeg 并设置 ffmpeg_dir
```

最典型的用法：先下载到本地，再上传到学习站。

```powershell
# 1) 预览链接里有哪些剧集（不下载）
python -m coursedock_dl list "https://www.bilibili.com/list/2142762?sid=3662502"

# 2) 下载整个合集 / 系列 / 分 P 视频到本地目录（按集编号命名，自动校验）
python -m coursedock_dl download "https://www.bilibili.com/list/2142762?sid=3662502" --output-dir D:\Videos\CourseDock

# 3) 把下载好的课程目录上传到学习站（分块、可断点续传、按 BVID+CID 去重）
python -m coursedock_dl upload "D:\Videos\CourseDock\某门课 [bilibili_season_2142762_3662502]" `
  --url https://study.example.com --token cdl_你的上传Token

# 4) 查看本地目录的下载/上传状态
python -m coursedock_dl status "D:\Videos\CourseDock\某门课 [bilibili_season_2142762_3662502]"
```

- 上传 Token 在网站「设置」页生成（只显示一次），也可以把 `url` 与 `token` 写进 `downloader/config.toml`（参考 `config.example.toml`）或环境变量 `COURSEDOCK_URL` / `COURSEDOCK_TOKEN`，之后命令里不必重复传。
- 下载使用默认清晰度策略：上限 1080p，最低要求 720p；如果未登录 / Cookie 无效导致最高只有 480p，会**明确报错**并提示登录或提供 Cookie，而不会悄悄降级；确实只有低清的视频可以显式加 `--allow-low-quality`。
- 下载过程支持断点续传、失败重试与退避、已下载跳过、校验失败自动隔离（`.coursedock/quarantine/`）、按 `BVID+CID` 识别剧集、最终只报告成功与明确的失败清单。
- 详细的链接类型、清晰度规则、Cookie 获取方式、断点续传与去重规则、退出码与常见问题见 [downloader/README.md](downloader/README.md)。
- 不想用脚本上传时，也可以直接把下载到本地的 `001 - 标题.mp4` 等文件在学习站课程管理页通过浏览器上传（此时按文件名标题生成剧集，不再有 B 站去重能力）。

---

## 11. 测试

```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
```

测试覆盖：登录与 CSRF / 限流 / 会话失效；分块上传断点续传、校验与去重、浏览器与 Token 两条上传路径；FFmpeg 转封装 / 转码 / 海报 / 失败重试 / 删除回收站；Range 播放与访问控制；完成度与多设备进度合并、刷新恢复；计划快照、顺延、提前完成、休息日、暂停恢复、结束、再学几集；飞书卡片内容、签名、重试、宽限补发、去重与配置脱敏；下载器 URL 解析、合集排序、格式选择、命名、Cookie 参数、断点续传、隔离与重试、上传脚本与真实本地服务的联调。

---

## 12. 故障排查

| 现象 | 排查 / 解决 |
| --- | --- |
| 上传后显示「处理失败」 | 展开剧集下方错误信息：常见原因是文件损坏、编码/容器异常、磁盘空间不足。修复源文件后可重新上传；临时性问题可在管理页点「重试」 |
| 浏览器上传到一半刷新/断网 | 回到课程管理页，「继续上传」列表里点「继续」并选择**同一个文件**，会从已上传的分块续传 |
| 手机/电脑播放卡顿或不能拖动 | 确认通过 Caddy 的 HTTPS 地址访问且浏览器支持 H.264/AAC；查看 Caddy 日志是否有证书或超时错误 |
| 飞书提醒没收到 | 先在「设置」页确认显示「已配置」且「定时任务：已启用」；看「提醒记录」里的状态与错误：当天无任务默认记为「无需发送」（可设 `REMINDER_NOTIFY_EMPTY=true`）；超过宽限期会记为「已错过」；签名密钥错误会显示飞书返回的错误 |
| 测试提醒按钮是灰的 | `FEISHU_WEBHOOK_URL` 为空或 `REMINDER_ENABLED=false`；修改 `.env` 后需 `docker compose up -d` |
| 忘记管理员密码 | `docker compose exec web python -m app.cli set-password` |
| 容器报目录权限错误 / 无法写入 | 在项目根目录执行 `sudo chown -R 10001:10001 data uploads media backups` |
| Caddy 申请证书失败 | 检查域名 A/AAAA 解析是否指向本机、安全组/防火墙是否放行 80 和 443；`docker compose logs caddy` 查看详细原因 |
| 下载器提示没有找到 ffmpeg | 安装 FFmpeg 并把 ffmpeg 与 ffprobe 加入 PATH；或在 `config.toml` 设置 `[media] ffmpeg_dir`，或 `pip install static-ffmpeg` |
| 下载器提示清晰度低于 720p | 视频需要登录或更高权限：使用 `--cookies-from-browser edge` / `--cookies <文件>`；确实只有低清时显式加 `--allow-low-quality` |
| 下载器提示“不是 CourseDock 课程目录” | `download` / `upload` / `status` 需要传入带有 `.coursedock/manifest.json` 的课程目录（`download` 在输出根目录下按「课程名 [标识]」创建）；不要手动删除 `.coursedock` 目录 |
| 删除课程后空间没立刻释放 | 媒体先进入 `media/trash/`，默认保留 7 天；可在设置里调小 `TRASH_RETENTION_DAYS` 或执行 `purge-trash` |

---

## 13. 验收对照

- 单用户登录、无注册、限流、修改密码使旧会话失效 —— 已实现并测试。
- 课程 / 剧集管理：新建课程、浏览器分块上传与断点续传、脚本上传、删除（回收站）、拖拽 / 上下移动排序、在线播放、Range 拖动 —— 已实现并测试。
- 自动记录进度：当前集、每集位置与最大位置、加权完成率、90% / 近结尾完成规则、手动完成 / 跳过、刷新与重新登录后恢复、看板与课程卡片展示 —— 已实现并测试。
- 学习计划：开始日期、每周学习日、每天集数、今天固定、未来动态预测、顺延、提前完成消失、历史未完成保留、休息日、暂停 / 恢复 / 调整 / 结束、再学几集、单课程单当前计划 —— 已实现并测试。
- 飞书每日提醒：固定时间、课程与剧集清单、预计时长、可点击直达链接、签名校验、每日去重、失败重试、宽限补发、测试消息、配置只存 env —— 已实现并测试（真实飞书群发送需填入你自己的 Webhook 后用测试按钮验证）。
- B 站下载脚本：视频 / 多 P / 合集 / 系列 / 收藏夹、列表预览、按集编号命名、清晰度上限与最低要求（不静默降级）、Cookie 登录、断点续传、重试、跳过已下载、校验与隔离、上传到网站按上游标识解析课程并按 BVID+CID 去重、分块断点续传上传 —— 已实现并测试（含真实 B 站链接的列表与下载验证）。
- 运维与安全：Docker Compose + Caddy 自动 HTTPS、只有 80/443 对外、SQLite 在线快照备份与校验、恢复演练步骤、媒体不公开、敏感配置不进前端 / 日志 / 备份 —— 已实现。
