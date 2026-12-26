# CourseDock 下载脚本（coursedock_dl）

把 B 站的**单个视频、多 P 视频、合集、系列（含「TA 的合集 / 系列」）、收藏夹、稍后再看/播放列表（medialist）**下载到你的电脑，按集编号命名并校验，然后上传到同一项目里的 CourseDock 学习站。

- 完全在本机运行，可以单独把这个 `downloader/` 目录拷走使用；不需要网站源码，也不要求学习站部署在同一台机器。
- 脚本只负责「下载」和「上传到学习站」，不提供任何绕过 DRM、付费墙或地区限制的能力；只能访问你账号本身有权限观看的内容。
- 学习站永远不会接触你的 B 站 Cookie；Cookie 只在本机传给你自己安装的 yt-dlp / FFmpeg。

---

## 1. 环境要求

- **Python 3.11+**（使用了标准库 `tomllib`）。
- **yt-dlp**：`pip install -r requirements.txt`。
- **FFmpeg 与 ffprobe**（合并音视频、转封装、本地校验都要用）：
  - 推荐直接安装系统版 FFmpeg 并加入 `PATH`；
  - 或者 `pip install static-ffmpeg`，脚本在 PATH 找不到时会自动尝试使用当前 Python 环境里的 `static_ffmpeg`；
  - 或者在配置文件里设置 `[media] ffmpeg_dir = "D:/ffmpeg/bin"`（目录里要有 ffmpeg 与 ffprobe）。

```powershell
cd downloader
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
# 可选：没有系统 FFmpeg 时
# pip install static-ffmpeg
python -m coursedock_dl --version
```

也可以不激活虚拟环境，用 `python -m coursedock_dl ...` 时确保用的是装好依赖的那个 Python。

---

## 2. 配置（可选）

不写配置文件也能用；把 `config.example.toml` 复制为 `config.toml`（同目录，已被 `.gitignore` 排除）后可以省去重复参数：

```toml
[server]
url = "https://study.example.com"   # 学习站地址，也可用环境变量 COURSEDOCK_URL
token = ""                          # 上传 Token：网站「设置」页生成；推荐改用环境变量 COURSEDOCK_TOKEN

[download]
output_dir = "./downloads"          # 下载根目录（相对路径按运行命令时的当前目录解析）
max_height = 1080                   # 清晰度上限
min_height = 720                    # 最低可接受清晰度；低于它会报错而不是悄悄降级
retries = 3                         # 每集最多尝试次数（含首次）
cookies_from_browser = ""           # 例如 "edge"、"chrome"、"firefox"、"chrome:Default"
cookies_file = ""                   # 或 Netscape 格式 Cookie 文件；与上一项二选一
concurrent_fragments = 4            # yt-dlp 并发分片数

[media]
ffmpeg_dir = ""                     # 留空则依次尝试 PATH 和 static_ffmpeg

[upload]
wait_timeout = 300                  # upload 等待服务器处理（转码/封面）的最长秒数

[advanced]
yt_dlp_path = ""                    # 自定义 yt-dlp 可执行文件或 yt_dlp 模块路径
```

- 用 `--config 路径` 指定其他配置文件；默认读 `downloader/config.toml`。
- 环境变量覆盖：`COURSEDOCK_URL`、`COURSEDOCK_TOKEN`、`COURSEDOCK_OUTPUT_DIR`、`COURSEDOCK_COOKIES`、`COURSEDOCK_COOKIES_FROM_BROWSER`、`COURSEDOCK_FFMPEG_DIR`、`COURSEDOCK_MAX_HEIGHT`、`COURSEDOCK_MIN_HEIGHT`。
- 优先级：命令行参数 > 环境变量 > 配置文件 > 默认值。
- `config.toml` 里可能含有 Token 路径或 Cookie 路径，**不要提交到公开仓库、不要发给别人**。推荐 Token 通过环境变量 `COURSEDOCK_TOKEN` 传入：

```powershell
$env:COURSEDOCK_TOKEN = "cdl_你的Token"
```

---

## 3. 支持的链接

| 链接形式 | 例子 | 行为 |
| --- | --- | --- |
| 单个视频 / 多 P 视频 | `https://www.bilibili.com/video/BV1xx...` 或直接粘贴 `BV1xx...` | 多 P 视频默认下载全部分 P（按 P1、P2… 顺序）；链接带 `?p=3` 时只处理 P3；也可用 `--part N` 指定单个分 P（两者同时出现且不一致时会报错，一致则等价） |
| 合集 / 系列（推荐） | `https://www.bilibili.com/list/<mid>?sid=<sid>`、`https://space.bilibili.com/<mid>/lists/<sid>?type=season`（合集）或 `?type=series`（系列） | 按播放列表顺序展开整个合集/系列；合集里有多 P 的视频也会展开成多集 |
| 频道合集 / 系列 | `https://space.bilibili.com/<mid>/channel/collectiondetail?sid=<sid>` 或 `.../seriesdetail?sid=<sid>` | 同上，自动识别类型 |
| 收藏夹 | `https://space.bilibili.com/<mid>/favlist?fid=<fid>` | 按收藏夹顺序展开 |
| 播放列表（medialist） | `https://www.bilibili.com/medialist/detail/ml<id>` / `.../play/ml<id>` | 按列表顺序展开 |
| 短链 | `https://b23.tv/xxxx`、`bili2233.cn` 等 | 先解析跳转目标，再按上面的规则识别 |

- 页面里「合集·xxx」的「合集」列表链接就是支持的 `/list/<mid>?sid=<sid>` 形式；列表里无法识别出 BV 号的条目会被跳过并给出提示。
- 剧集顺序严格按照**播放列表顺序 / 分 P 顺序**，不按标题排序。
- 只想看有哪些剧集时用 `list`，不会下载任何文件：

```powershell
python -m coursedock_dl list "https://www.bilibili.com/list/2142762?sid=3662502"
python -m coursedock_dl list "https://www.bilibili.com/video/BV1xx..." --part 2
python -m coursedock_dl list "<链接>" --json > episodes.json
```

---

## 4. 命令速查

```text
python -m coursedock_dl [--config 文件] <命令> ...

list    URL [--part N] [--json] [Cookie 参数]
download URL [--part N] [--output-dir DIR] [--max-height N] [--min-height N]
              [--allow-low-quality] [--retries N] [--dry-run] [--force] [Cookie 参数]
upload  PATH [--url URL] [--token TOKEN] [--no-wait] [--wait-timeout 秒] [--force]
status  PATH
```

Cookie 参数（`list` 与 `download` 可用，二选一）：`--cookies-from-browser edge|chrome|firefox[:配置目录]` 或 `--cookies <Netscape 格式 Cookie 文件>`。

### 4.1 下载到本地

```powershell
# 整个合集/系列，下载到 D:\Videos\CourseDock
python -m coursedock_dl download "https://www.bilibili.com/list/2142762?sid=3662502" --output-dir D:\Videos\CourseDock

# 多 P 视频只下载其中一集
python -m coursedock_dl download "https://www.bilibili.com/video/BV1xx...?p=3" --output-dir D:\Videos\CourseDock

# 先预览哪些会下载/跳过（不下载、不改文件）
python -m coursedock_dl download "<链接>" --output-dir D:\Videos\CourseDock --dry-run

# 需要登录才能看 1080p / 会员清晰度时，从本机 Edge 读取 Cookie
python -m coursedock_dl download "<链接>" --output-dir D:\Videos\CourseDock --cookies-from-browser edge

# 或使用导出的 Cookie 文件
python -m coursedock_dl download "<链接>" --output-dir D:\Videos\CourseDock --cookies D:\private\bilibili-cookies.txt

# 视频本身只有 480p 等低清时，显式允许低清（平时不建议省掉最低清晰度要求）
python -m coursedock_dl download "<链接>" --output-dir D:\Videos\CourseDock --allow-low-quality

# 已下载且校验通过的默认跳过；强制重下某一门课
python -m coursedock_dl download "<链接>" --output-dir D:\Videos\CourseDock --force
```

**清晰度策略**

- 默认上限 1080p（`--max-height`），最低要求 720p（`--min-height`）；清晰的判定按视频短边高度（竖屏视频按宽度）。
- 在每个可用清晰度里选不超过上限的最高一档；同一档位优先 `AVC(H.264) + mp4a/AAC`（兼容性最好），没有 AVC 时使用该档位可用的最佳编码；不会为了编码而降低清晰度。
- 最高可用清晰度低于最低要求时，**直接报错并说明原因**（例如提示登录 / 提供 Cookie 可能获得更高清晰度，或提示可以用 `--min-height` / `--allow-low-quality`），**不会静默下载 480p 充数**。
- 下载完成后用 ffprobe 校验：存在视频流、分辨率、时长与预期一致（容差 ±max(3 秒, 3%)）、短边不低于最低要求、文件非空，并记录 SHA-256。

**目录与命名规则**

```text
D:\Videos\CourseDock\
└── 课程标题 [上游标识标签]\          # 例如：Flask 全栈小课 [bilibili_season_demo_1001]
    ├── 001 - 第一集标题.mp4
    ├── 002 - 第二集标题.mp4
    └── .coursedock\
        ├── manifest.json           # 课程/剧集清单：顺序、BVID、CID、状态、校验值、上传标记
        ├── tmp\                    # 下载中的临时文件（成功后清理）
        └── quarantine\             # 校验失败的坏文件隔离区
```

- 每门课一个独立子目录，名字末尾带 `[标识标签]`；同一门课换机器/改名后仍按 `series_key` 与标签找回原目录。
- 文件名形如 `001 - 标题.mp4`，编号宽度按总集数自动补齐，标题中的 Windows 非法字符会被替换成安全字符；**剧集身份以 BVID+CID 为准**，不依赖文件名。
- 不要手动删除 `.coursedock/`；非 CourseDock 目录（没有清单的非空目录）会被拒绝写入，避免误覆盖你的其他文件。

**断点续传、重试与跳过**

- 每集在独立临时目录里用 yt-dlp 的 `--continue` 下载，中断后重新运行同一条命令即可续传；合并后校验通过才原子地移动到最终文件名。
- 临时性错误（网络中断、超时、429、412/403、分片失败等）自动重试并退避；权限/登录/清晰度不可用、视频不存在等错误不重试，直接记录失败原因。
- 再次运行时：清单里已下载且文件大小、SHA-256 校验一致的剧集直接跳过；文件缺失会重新下载；文件被改动或损坏会先隔离并重新获取；最终文件名还没入库但已存在的“未登记文件”会校验后收养或隔离。
- 每集的结果只有两种：**成功**或**出现在最终失败清单里（带原因）**；存在失败时退出码为 1，重新运行 `download` 只会重试未完成的部分。`--force` 即使已下载也会重下，但会**保留之前的上传标记**，旧文件在重新下载成功前不会被删除。

---

## 5. 上传到学习站

先在网站「设置 → 下载器上传 Token」生成一个上传 Token（只显示一次）。然后：

```powershell
# 上传整个课程目录；uploads 结束后等待服务器处理完成（默认最多 300 秒）
python -m coursedock_dl upload "D:\Videos\CourseDock\课程标题 [bilibili_season_2142762_3662502]" `
  --url https://study.example.com --token cdl_你的Token

# 只上传、不等待服务器转码/生成封面（可以之后到网站查看处理状态）
python -m coursedock_dl upload "<课程目录>" --url https://study.example.com --token cdl_你的Token --no-wait

# 查看本地目录状态（哪些已下载、已上传、校验是否一致）
python -m coursedock_dl status "<课程目录>"
```

行为说明：

- **课程归属**：按上游标识（`series_key`，例如 `bilibili:season:<mid>:<sid>`、`bilibili:video:<BV号>`）在服务器上解析/创建课程，**不按标题匹配**；同一个合集重复上传始终进入同一门课程，改了课程名也不会重复建课。
- **去重**：服务器按 `(课程, BVID, CID)` 唯一去重。已存在（或已上传过）的剧集返回 `exists`，不会重复占空间；本地清单会记下 `uploaded_at` 等标记，之后再次 `upload` 直接跳过。`--force` 会忽略本地标记重新提交，但服务器仍会去重。
- **断点续传**：每个文件按服务器给出的分块大小（默认 8 MiB）分块上传。上传中断后重新执行 `upload`，会查询服务器已收到哪些分块并从缺少的分块继续；同一份文件在浏览器上传到一半中断，也可以用脚本上传同一文件（服务器按文件身份与校验值识别）。
- **本地校验**：上传前重新计算本地文件 SHA-256，与下载时记录的值、文件大小比对；不一致（文件被改动/损坏/缺失）会在本地直接报失败，不上传。
- **等待处理**：`upload` 默认轮询服务器的处理状态直到 `ready`（或失败/超时）。如果服务器处理失败，会明确列入失败清单并提示可以在网站课程管理页重试处理；超时仍未处理完不算失败，只是提示稍后到网站查看。清单里的 `uploaded_at` 只表示“服务器已接收”，处理状态以服务器为准。
- 上传 Token 只能调用导入/上传接口，不能登录网站或修改设置；在设置页撤销后立即失效。
- 如果网络请求失败会有限重试；Token 缺失/无效（401）会直接报错并提示到设置页检查 Token。

---

## 6. Cookie 与清晰度

- 需要登录或更高权限的清晰度时，提供 Cookie：
  - 从浏览器读取：`--cookies-from-browser edge`（也支持 `chrome`、`firefox`，可写 `chrome:Default` 指定配置目录）。Windows 上部分 Chromium 浏览器在运行时会锁定 Cookie 数据库，读取失败时请先关闭浏览器再试。
  - 或使用导出的 Netscape 格式 Cookie 文件：`--cookies D:\private\bilibili-cookies.txt`。
- 只使用**你自己账号**的 Cookie；Cookie 仅在本机传给 yt-dlp，不会写入课程目录、不会上传到学习站。请把 Cookie 文件放在私有目录，不要提交到仓库或发给他人。
- 默认规则下「未登录时最高 480p」会触发最低清晰度报错，这是有意设计：请提供 Cookie，或在确实只有低清时显式加 `--allow-low-quality` 或 `--min-height 480`。

---

## 7. 退出码

| 退出码 | 含义 |
| --- | --- |
| `0` | 成功（`download` / `upload` 所有剧集成功或合理跳过；`list` / `status` 正常） |
| `1` | 下载或上传已完成但存在失败项（看输出末尾的失败列表；重跑只会补失败/未完成部分） |
| `2` | 参数、配置、链接解析、Cookie、权限或整体错误（错误信息输出到 stderr，以「错误：」开头） |
| `130` | 用户按 Ctrl+C 取消 |

---

## 8. 常见问题

- **提示清晰度低于最低要求**：使用 `--cookies-from-browser <浏览器>` 或 `--cookies <文件>`；如果视频本身只有低清，加 `--allow-low-quality`。
- **报错 `Netscape 格式` / Cookie 读取失败**：确认导出的是 Netscape 格式的 cookies.txt；使用 `--cookies-from-browser` 时尝试先关闭浏览器。
- **下载很慢或频繁 429 / 412**：B 站对未登录/高频请求有限制。稍后重试、降低 `concurrent_fragments`（如 2）、确认 Cookie 有效；脚本本身对临时错误会退避重试。
- **上传失败 401**：Token 错误或已被撤销，请到网站「设置」重新生成；URL 是否填成了 `http://` 或少了端口。
- **上传提示“不是 CourseDock 课程目录”**：请传入 `download` 在输出根目录下生成的「课程名 [标识]」子目录，而不是输出根目录本身。
- **服务器上已有同一门课，想重新上传修改过的视频**：直接 `upload --force <课程目录>`；服务器仍按 BVID+CID 判断，不会重复创建剧集（若服务器端已存在，需要先在网站删除对应剧集再上传，或直接覆盖处理后的视频版本）。
- **想手动上传**：在网站课程管理页把 `001 - 标题.mp4` 等文件拖进去即可，不需要脚本；此时没有 B 站去重与断点续传（大文件仍会分块上传，中断后可在页面里选择同一文件续传）。
