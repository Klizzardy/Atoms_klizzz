# Atoms 工作台

用一句自然语言描述需求，云端 Agent 生成一个可以直接运行的单页应用；在工作台里预览、继续修改、回滚到任意历史版本，并下载源码。

**在线体验：<https://klizzz.com/atoms/>**

> 匿名访问有少量生成额度；如果额度用完，可以通过飞书联系我开通邀请码。

| 浅色 | 深色 |
| --- | --- |
| ![浅色主题](docs/screenshot-light.png) | ![深色主题](docs/screenshot-dark.png) |

*截图中的预览内容是一个用于界面演示的静态页面。*

## 功能

- **一句话生成**：描述想要的应用，Agent 在云端沙箱里写出一份完整 HTML，生成完成后自动出现在预览区。
- **连续修改**：在当前版本或任意历史版本的基础上继续提需求，新版本不会丢掉旧版本。
- **版本管理**：版本历史、版本对比、收藏、备注、复制为新应用、回滚到任意版本。
- **预览与源码**：预览和源码双标签；支持复制源码、下载 HTML、新标签页打开、手机尺寸预览。
- **生成过程可见**：展示排队、准备基线、生成中、写入版本等阶段；可以看到本轮 Agent 的工具活动和文本片段，并支持停止任务。
- **匿名归属**：不需要注册。首次访问下发匿名 cookie，项目按 cookie 隔离，两个浏览器互相看不到对方的项目。
- **配额与邀请码**：匿名体验有 hourly / daily / 全站三层额度；邀请码可解除匿名限制，支持单独限额和吊销。
- **主题与响应式**：浅色 / 深色主题，桌面双栏可拖拽，窄屏自动切换为单栏。

## 架构

```text
┌──────────────────────────────┐
│ 浏览器：对话 / 预览 / 版本历史 │
└──────────────┬───────────────┘
               │ 同源 fetch（匿名 cookie）
┌──────────────▼───────────────┐
│ Flask API（gunicorn）         │
│ 项目、任务、版本、下载、恢复   │
└──────────────┬───────────────┘
               │ 入队 / 查询
┌──────────────▼───────────────┐
│ MySQL                         │
│ projects / jobs / versions    │
└──────────────┬───────────────┘
               │ 原子领取 / 事务写入
┌──────────────▼───────────────┐
│ Worker（单进程、单并发）       │
│ 建会话、挂基线、发消息、收产物  │
└──────────────┬───────────────┘
               │ AgentStudio 原生 API
┌──────────────▼───────────────┐
│ 阿里云百炼 Managed Agents      │
│ DeepSeek 推理 + 沙箱 + 文件工具 │
└──────────────────────────────┘
```

模型推理和代码执行都在云端完成，服务器只需要跑 Flask、worker 和 MySQL，2 核 2G 的小机器也能承载。

## 一次生成是怎么走的

1. 前端 `POST /api/projects` 或 `POST /api/projects/<id>/jobs`，后端只写入一条 `queued` 任务，立即返回 **202 + job_id**。
2. worker 用一条带条件的 `UPDATE` 原子领取任务，避免重复消费。
3. worker 规划会话：首版、基于历史版本修改、旧会话失效时新建会话；普通修改优先复用当前会话。
4. 如果指定了基线版本，worker 把该版本 HTML 上传到百炼文件区，挂载为 `/mnt/session/uploads/baseline/index.html`，要求 Agent 先读它再改。
5. 发送本轮 prompt，轮询会话事件，直到 `idle + end_turn`；`requires_action`、`retries_exhausted` 或超时都按失败处理。
6. 从本轮 `mark_artifacts` 结果或新增文件里找到 HTML，下载原始字节并做基本校验。
7. 在一个事务里写入 `project_versions`、切换 `current_version_id`、结束任务。任一步失败都只标记任务失败，旧版本和当前版指针保持不变。

前端轮询任务和事件接口，生成期间旧版本仍然可以预览、回滚和下载。

## 技术栈

| 层 | 选型 |
| --- | --- |
| Web | Python 3.10+、Flask 3、gunicorn |
| 数据 | MySQL 5.7+ / 8.x，InnoDB，PyMySQL |
| Agent | 阿里云百炼 AgentStudio 原生 API（Managed Agents） |
| 模型 | DeepSeek（在百炼控制台配置） |
| 前端 | 原生 HTML / CSS / JavaScript，无构建步骤 |
| 部署 | Linux + supervisor/systemd + nginx 反向代理 + HTTPS |

## 实现思路与关键取舍

整体思路是：**把不确定的生成过程关进云端，把确定的状态和版本留在自己手里。**

- 生成、沙箱和文件工具交给百炼 Managed Agents，后端不自己维护 Agent 循环，也不在 2C2G 服务器上跑浏览器或代码执行环境。
- Flask 只做业务 API，worker 只做生成任务，MySQL 保存项目、任务和完整版本快照；三者职责分开，单台小机器也能稳定跑。
- 每次生成都落成一个不可变版本，回滚只是切指针；云端会话丢了也不影响历史版本。
- 匿名 cookie 解决“无需注册”的归属问题，代价是换设备/清 cookie 后找不回项目；这是为题目场景做的取舍。
- 先保证核心链路真实可用，再做视觉和扩展；不追求多文件构建、多 Agent 编排这些更靠后的能力。

**托管 Agent，而不是自己维护 Agent 循环。** 会话、沙箱、文件读写和工具调用都交给百炼；后端只负责业务状态和版本。这样 2C2G 服务器不用装浏览器、Node 或代码执行环境，评审期间也不依赖某台个人电脑开机。代价是生成依赖云端可用性和网络延迟。

**一个项目一个会话，历史版本修改时新建会话。** 复用会话能保留上下文、减少重复描述；但基于旧版本修改时，云端旧上下文可能把后来删掉的功能带回来。因此基线修改会新开会话，并显式挂载选中的版本 HTML，让 Agent 从数据库里的真实基线开始。

**数据库是唯一事实来源。** 每个版本保存完整 HTML 快照，而不是补丁链；回滚只是切换 `current_version_id`，不依赖云端会话是否还活着。单文件上限 12 MB，足够单页应用。

**失败不动旧版。** 云端失败、超时、等待人工处理、产物缺失，都只把任务标为失败。不会自动重发，避免重复计费和重复版本。

**重放保护。** `project_versions.job_id` 唯一，同一任务最多产生一个版本；任务 id 和版本号也有唯一约束。

**匿名归属。** 首次请求下发 64 位随机 hex 的 `wb_uid`（HttpOnly、SameSite=Lax、HTTPS 下 Secure），项目表保存这个随机值，所有项目、版本、下载接口都按它过滤。没有账号体系，代价是清 cookie 或换设备后无法找回项目。

**预览隔离。** 生成的页面放在 `sandbox="allow-scripts allow-forms allow-modals allow-popups allow-downloads"` 的 iframe 里，没有 `allow-same-origin`，拿不到父页面和 cookie；`/raw` 响应再加一层 CSP sandbox。百炼 Key 只存在于服务端环境变量。

**单 worker、原子领取。** 首版够用，也不会和 Web 进程抢资源。扩展到多 worker 前，需要把启动时的 stale 回收改成心跳/租约，否则新 worker 可能误伤其他 worker 正在跑的任务。

**配额。** 匿名和邀请码分开计数；匿名有每浏览器每小时、每浏览器每天、每 IP 每天和全站每日四层限制；邀请码可以单独设每日上限，也可以吊销。全站还有一层每日保险丝，持码用户也不能突破。

## 数据模型

| 表 | 作用 | 关键约束 |
| --- | --- | --- |
| `projects` | 应用归属、当前版本、云端会话 | `public_id` 唯一；按 `owner_token` 过滤 |
| `generation_jobs` | 每次生成/修改：prompt、基线、状态、错误 | `public_id` 唯一；状态五态；记录配额来源 |
| `project_versions` | 每个版本的完整 HTML 快照 | `(project_id, version_no)` 唯一；`job_id` 唯一 |
| `invite_codes` | 邀请码哈希、标签、每日上限、吊销状态 | `code_hash` 唯一；只存 SHA-256 |

## API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/me` | 当前身份与匿名剩余额度 |
| POST / DELETE | `/api/invite` | 兑换 / 退出邀请码 |
| GET / POST | `/api/projects` | 我的应用列表 / 新建应用并生成首版 |
| GET / DELETE | `/api/projects/<pid>` | 项目详情 / 删除项目 |
| POST | `/api/projects/<pid>/jobs` | 提交修改，可指定 `base_version_id` |
| GET | `/api/jobs/<jid>` | 任务状态 |
| GET | `/api/jobs/<jid>/events?after=<id>` | 按游标读取本轮生成过程 |
| POST | `/api/jobs/<jid>/stop` | 停止任务；可附带替换需求，停止后重新入队 |
| GET | `/api/projects/<pid>/versions/<vid>` | 版本详情（含 HTML） |
| PATCH | `/api/projects/<pid>/versions/<vid>` | 修改版本备注 / 收藏状态 |
| GET | `/api/projects/<pid>/versions/<vid>/raw` | 原始 HTML，供 iframe 预览 |
| GET | `/api/projects/<pid>/versions/<vid>/diff?base=<vid>` | 与指定版本做行级对比 |
| GET | `/api/projects/<pid>/versions/<vid>/download` | 下载 HTML |
| POST | `/api/projects/<pid>/versions/<vid>/restore` | 设为当前版本 |
| POST | `/api/projects/<pid>/versions/<vid>/copy` | 以该版本为 v1 复制成新应用 |

创建项目和提交修改都返回 **202**，真正的执行在 worker 里。所有项目相关接口都会校验匿名 cookie 归属，读不到别人的项目统一返回 404。

## 本地运行

依赖：Python 3.10+、MySQL 5.7+ / 8.x，以及一个可用的百炼 AgentStudio 工作空间（Agent、Environment 和 DeepSeek 模型已在控制台配好）。

1. 建库和账号：

   ```sql
   CREATE DATABASE IF NOT EXISTS atmos
     DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
   CREATE USER IF NOT EXISTS 'atmos_user'@'127.0.0.1' IDENTIFIED BY 'your-password';
   GRANT ALL ON atmos.* TO 'atmos_user'@'127.0.0.1';
   ```

   ```bash
   mysql -u atmos_user -p atmos < app/schema.sql
   ```

2. 安装依赖：

   ```bash
   python -m venv .venv
   source .venv/bin/activate        # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   ```

3. 配置：

   ```bash
   cp .env.example .env
   ```

   至少填写：

   ```ini
   DASHSCOPE_API_KEY=你的百炼工作空间 Key
   AGENTSTUDIO_BASE=https://<workspace-id>.cn-beijing.maas.aliyuncs.com/api/v1/agentstudio
   AGENT_ID=agent_xxx
   ENVIRONMENT_ID=env_xxx
   SECRET_KEY=换成长随机串

   DB_HOST=127.0.0.1
   DB_PORT=3306
   DB_USER=atmos_user
   DB_PASSWORD=你的数据库密码
   DB_NAME=atmos

   PUBLIC_BASE_URL=http://127.0.0.1:5000/
   COOKIE_SECURE=0
   SESSION_COOKIE_PATH=/
   ```

4. 开两个终端，分别启动 Web 和 worker：

   ```bash
   python run.py
   ```

   ```bash
   python worker/worker.py
   ```

5. 打开 <http://127.0.0.1:5000>。健康检查是 `GET /healthz`。

## 配置项

| 变量 | 说明 |
| --- | --- |
| `DASHSCOPE_API_KEY` | 百炼工作空间 API Key，只在服务端使用 |
| `AGENTSTUDIO_BASE` | AgentStudio 原生 API 根地址 |
| `AGENT_ID` / `ENVIRONMENT_ID` | 已配置好的 Agent 和运行环境 |
| `SECRET_KEY` | Flask session 签名密钥，上线必须换成长随机串 |
| `DB_*` | MySQL 连接 |
| `COOKIE_SECURE` | HTTPS 部署设为 `1`；本机 http 调试设为 `0` |
| `SESSION_COOKIE_PATH` | 部署在 `/atoms/` 子路径时设为 `/atoms` |
| `PUBLIC_BASE_URL` | 对外访问地址，用于拼接预览链接 |
| `JOB_TIMEOUT_SECONDS` | 持码用户单轮生成超时，默认 1800 秒 |
| `ANON_*` | 匿名开关、每小时/每天/IP/全站额度和单轮超时 |
| `GLOBAL_DAILY_LIMIT` | 全站每日任务保险丝，`0` 表示关闭 |
| `INVITE_SESSION_DAYS` | 邀请码通行证有效期，默认 90 天 |

## 部署

`deploy/` 里提供了参考配置：

- `atoms-web.service` / `supervisor-atoms-web.conf`：gunicorn 跑 Flask，监听 `127.0.0.1:5002` 或 `:8000`。
- `atoms-worker.service` / `supervisor-atoms-worker.conf`：worker 单独一个进程，单并发。
- `nginx.conf.example`：反向代理到工作台；如果部署在子路径 `/atoms/`，`proxy_pass` 末尾加 `/` 剥掉前缀。
- `bootstrap.sh`：个人服务器上的初始化示例，包含建库、装依赖、写 `.env`、注册 supervisor。路径、包名和服务名需要按实际环境修改。
- `smoke_test.sh`：真实跑一遍“创建 → 首版 → 修改 → 回滚后再改”的冒烟脚本。

生产环境建议：

- Flask 用 gunicorn 多 worker，worker 进程保持单实例。
- nginx 负责 HTTPS、静态资源和 `/atoms/` 子路径转发。
- `.env` 只放在服务器上，不提交；`SECRET_KEY` 使用随机长串。
- 数据库只监听本机或内网，账号只授权 `atmos` 库。

## 目录结构

```text
app/
  api.py            JSON API：项目、任务、版本、下载、恢复、对比
  db.py             MySQL 连接、事务和幂等迁移
  intent.py         明显的非生成输入拦截
  invite.py         邀请码生成、哈希和格式化
  schema.sql        建表脚本
  templates/        工作台页面
  static/           样式、前端逻辑、玻璃折射脚本
worker/
  worker.py         生成 worker：领取任务、会话、基线、产物、事务写入
scripts/
  bailian_client.py AgentStudio 原生 API 客户端
  invite.py         邀请码 CLI
  e2e_local.py      本地真实链路测试
  verify_baseline_mount.py  基线挂载验证
deploy/             systemd / supervisor / nginx / bootstrap / smoke test
docs/               截图
config.py           环境变量配置
run.py              开发入口
```

## 完成程度

**已完成并真实跑通：**

| 模块 | 状态 |
| --- | --- |
| 自然语言生成 | 已接入百炼 AgentStudio 原生 API，真实生成并下载 HTML |
| 二次修改 | 支持当前版和历史版基线；历史版会新开会话并挂载 HTML |
| 版本管理 | 列表、对比、收藏、备注、复制为新应用、回滚、下载 |
| 任务体验 | 202 + job_id、阶段事件、工具活动、停止任务、停止后替换需求 |
| 失败处理 | 超时、产物缺失、`requires_action` 等只失败任务，不动旧版；不自动重发 |
| 匿名归属 | 匿名 cookie 隔离项目；另一个浏览器访问一律 404 |
| 配额 | 匿名 hourly / daily / IP / 全站额度，邀请码解除限制并支持吊销 |
| 预览安全 | iframe sandbox + `/raw` CSP，无 `allow-same-origin`，Key 只在服务端 |
| 前端 | 双栏拖拽、侧栏收缩、源码/预览、手机预览、深浅主题、移动端适配 |
| 部署 | gunicorn + 单 worker + supervisor + nginx 子路径 + HTTPS；公网全链路已验证 |
| 工程保障 | 任务原子领取、`job_id` 唯一、基线检查、冒烟脚本、健康检查 |

**明确没做或只做到一半：**

| 项 | 现状 |
| --- | --- |
| 多文件 / 全栈应用生成 | 只生成单文件 HTML（内联 CSS/JS），没有构建步骤和后端产物 |
| 注册登录 / 跨设备 | 只有匿名 cookie，清 cookie 或换设备无法找回项目 |
| 多 worker 水平扩展 | 领取是原子的，但 stale 回收还不是心跳/租约，暂不适合直接多开 |
| 生成后自动回归 | 只做基本 HTML 校验，没有自动打开页面检查 console 错误 |
| 多 Agent 选择 | `AGENT_ID` / `ENVIRONMENT_ID` 是全局配置，所有项目共用一个 Agent |
| 语义级意图识别 | 关键词/短语规则，不是模型判断，边界输入可能误判 |
| 公开分享 / 团队协作 | 项目只对创建它的匿名 cookie 可见，没有只读分享链接 |
| 成本与用量看板 | 有配额限制和 CLI 用量查询，没有面向用户的可视化账单 |

## 已知限制

- **单文件应用**：当前生成一个 HTML（内联 CSS/JS），不做多文件构建、包管理或后端服务。
- **单 worker**：领取是原子的，但 stale 回收还不是租约模型，暂时不适合直接水平扩 worker。
- **匿名 cookie**：清 cookie、换设备或换域名就找不回项目；没有注册和跨设备同步。
- **意图拦截是规则匹配**：明显的寒暄、帮助、翻译等输入会在入口被拦下，不调用模型；但它不是语义理解，边界情况可能误判。
- **依赖云端 Agent**：生成延迟、成功率和费用取决于百炼和模型；模型输出被 max_tokens 截断时，本轮会失败，需要重试或调整提示词。
- **没有自动回归**：生成结果只做基本 HTML 校验，没有自动打开页面检查运行时错误。

## 如果继续投入时间

优先级判断的标准是：**先提高核心链路的成功率和可验证性，再补扩展性，最后做功能广度。** 生成类产品的第一体验是“能不能稳定生成出来”，界面和扩展都排在后面。

**P0：直接提升生成可靠性**

1. **生成后自检**：新版本写入后，用无头浏览器打开，收集 `pageerror` / console 错误、截图，并做一次简单 DOM 冒烟。失败时把错误回传给 Agent 自动重试一次，仍然失败才标失败。这能直接减少“生成了但打不开”的情况。
2. **真实回归用例**：固定 3–5 个需求（计算器、表单、小游戏、响应式页面），每次改 prompt 或换模型后跑一遍，记录成功率、耗时和产物大小。

**P1：解决当前架构的明显瓶颈**

3. **多 worker 租约**：把 `worker_token` 改成心跳 + 超时回收，替代启动时“把所有 running 判失败”的做法，才能安全水平扩展。
4. **版本分叉**：从任意历史版本开分支，支持“保留当前版，同时试另一个方向”，比线性回滚更符合真实修改习惯。
5. **只读分享链接**：给项目或单个版本生成带签名的临时链接，评审/同事不用拿到 owner cookie 也能看预览和源码。

**P2：扩展产品边界**

6. **多 Agent 注册表**：`agents` 表 + 项目绑定 Agent，支持不同模型、提示词和额度，从“一个生成器”变成“多个可选生成器”。
7. **多文件应用**：从单 HTML 扩展到多文件产物和构建步骤，支持真正的前后端应用。
8. **注册登录 / 跨设备**：在匿名 cookie 之上增加可选账号，解决换设备丢失项目的问题。

## 说明

这是一个简版 Atoms 工作台的个人实现：Flask + MySQL + 独立 worker，Agent 使用阿里云百炼 Managed Agents 和 DeepSeek。生成的应用是单页 HTML，预览在隔离 iframe 中运行。
