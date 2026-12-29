> ⚠️ **Archived / 已迁移**：本仓库已合并入统一 Monorepo [**lidongjun2004/ldj-cli**](https://github.com/lidongjun2004/ldj-cli)（子目录 [`mail-cli/`](https://github.com/lidongjun2004/ldj-cli/tree/main/mail-cli)），后续维护、Bug 修复与新版本均在 `ldj-cli` 中进行。

# mail-cli

统一的只读邮件命令行工具，同时支持 **Microsoft Graph OAuth2**（Outlook.com / Hotmail / Microsoft 365）与 **标准 IMAP SSL**（内置 163、126、Gmail、QQ、北航邮箱预设及自定义服务器）。

默认输出适合终端阅读的表格与文本；所有命令均支持 `--json`，便于定时巡检脚本和 AI Agent 直接解析。

## 特性与设计边界

- **双引擎统一抽象**：
  - `msgraph`：走 Microsoft Graph OAuth2（支持 Device Code Flow 与 PKCE Flow），自动刷新 `refresh_token`，用于不支持传统密码登录的 `@outlook.com` / `@hotmail.com` / M365 邮箱。
  - `imap`：走标准 IMAP SSL，内置 `163`、`126`、`gmail`、`qq`、`buaa`、`custom` 预设；针对 Coremail / 网易 163 / 126 / 北航自动发送 RFC 2971 `ID` 握手，支持 IMAP Modified UTF-7 中文文件夹名与 `GB18030`/`UTF-8` 邮件头和正文解码。
- **友好登录引导与先验后存**：
  - `mail-cli auth login <account>` 支持 `--open-web` 一键在默认浏览器打开对应邮箱的授权码/客户端专用密码设置页（交互模式下也会展示 2 步获取路径并询问是否直接打开网页）。
  - IMAP 登录**先连真实服务器校验通过，再写入本地凭证文件**；验证失败不会残留错误凭据，并输出分类中文排错提示（区分网页密码误填、IMAP 未开启、网易安全拦截、非 ASCII 字符等）。
- **只读设计**：仅实现文件夹、列表、搜索、阅读与附件读取/下载，不提供发信、删信或改写远端状态操作；IMAP 读取全程使用 `SELECT ... READONLY` 与 `BODY.PEEK[]`，不改变未读标记。
- **零运行时外部依赖**：仅依赖 Python 3.11+ 标准库，安装快、易审计、易维护。
- **凭证隔离与权限检查**：所有账号元信息与凭证仅存放在 `~/.config/mail-cli/`（目录 `0700`、凭证文件 `0600`，可用 `MAIL_CLI_CONFIG_DIR` 覆盖），可通过 `mail-cli doctor` 检查权限与连通性。

## 安装

需要 Python 3.11+，推荐使用 [`uv`](https://docs.astral.sh/uv/)：

```bash
git clone https://github.com/lidongjun2004/mail-cli.git
cd mail-cli
uv sync
```

全局安装为命令行工具（推荐）：

```bash
uv tool install --editable .
mail-cli --help
```

## 账号接入

### 1. 北航邮箱（Coremail IMAP + 客户端专用密码）

北航邮箱启用两步验证后，原网页密码在第三方客户端中会失效，需使用客户端专用密码：

1. 登录网页版 `https://mail.buaa.edu.cn/`，点左下角 **设置（齿轮）→ 安全设置 → 客户端专用密码**；
2. 点击 **生成专用密码**，输入备注名（如 `mail-cli`），复制生成的 16 位专用密码（仅显示一次）。

添加到 `mail-cli` 并登录（加 `--open-web` 可直接打开网页）：

```bash
mail-cli account add buaa --provider imap --preset buaa --email you@buaa.edu.cn
mail-cli auth login buaa --open-web
```

### 2. 网易 163 / 126 邮箱（IMAP + 16 位授权密码）

1. 登录网页版 `https://mail.163.com/`，点顶部 **设置 → POP3/SMTP/IMAP**，开启 **IMAP/SMTP 服务**；
2. 点击 **新增授权密码** 完成短信验证，复制生成的 16 位授权密码（非网页登录密码）。

```bash
mail-cli account add 163 --provider imap --preset 163 --email you@163.com --default
mail-cli auth login 163 --open-web
```

### 3. Gmail（IMAP + 16 位应用专用密码）

1. 在常用浏览器打开 `https://myaccount.google.com/apppasswords`（需先开启 Google 两步验证）；
2. 输入应用名（如 `mail-cli`）生成 16 位应用专用密码，粘贴时带空格会自动忽略。

```bash
mail-cli account add gmail --provider imap --preset gmail --email you@gmail.com
mail-cli auth login gmail --open-web
```

### 4. 其他自建 IMAP 邮箱

```bash
mail-cli account add work --provider imap --preset custom \
  --imap-host imap.example.org --imap-port 993 --email alice@example.org
mail-cli auth login work
```

### 5. Outlook.com / Hotmail / Microsoft 365（Microsoft Graph OAuth2）

由于微软已对个人与组织邮箱停用传统密码 IMAP，需要使用 Microsoft Graph OAuth2：

1. 打开 [Microsoft Entra admin center](https://entra.microsoft.com/) 或 Azure Portal（学生可用高校邮箱免费开通 Azure for Students），进入 **App registrations -> New registration**：
   - 名称填 `mail-cli`；
   - Supported account types 选择 **Accounts in any organizational directory and personal Microsoft accounts**（支持 `common`）；
   - 注册完成后记录 **Application (client) ID**。
2. 进入该应用的 **Authentication**：
   - 开启 **Allow public client flows**（用于 Device Code Flow，无需 client secret）；
   - 如需使用 `--flow pkce`，额外添加 Mobile and desktop applications 平台重定向 URI `http://127.0.0.1`。
3. 在 **API permissions** 添加 Microsoft Graph Delegated 权限：`Mail.Read`、`User.Read`、`offline_access`。
4. 在本地添加账号并执行 Device Code 登录（加 `--open-web` 自动打开微软设备登录页）：

```bash
mail-cli account add outlook \
  --provider msgraph \
  --email you@outlook.com \
  --client-id 00000000-0000-0000-0000-000000000000

mail-cli auth login outlook --open-web
```

## 命令速查

所有命令均支持 `--json`（放在子命令前后均可）。

```bash
# 检查配置权限、账号凭证与连通性（加 --offline 可跳过联网检查）
mail-cli doctor
mail-cli doctor --json

# 账号管理与认证
mail-cli account list
mail-cli account remove <name>
mail-cli auth login <name> --open-web
mail-cli auth login <name> --check-only

# 查看文件夹
mail-cli folders --account 163

# 列出邮件（支持未读、时间窗口、条数限制）
mail-cli list --account outlook --folder INBOX --unread --since 7d --limit 20
mail-cli list --account 163 --since 2026-12-01 --json

# 搜索邮件
mail-cli search "面试通知" --account 163 --since 30d --limit 10

# 读取邮件正文（不改变未读状态；支持 text 或 markdown）
mail-cli read "INBOX:1042" --account 163 --body-format markdown

# 查看或下载附件
mail-cli attachments "INBOX:1042" --account 163
mail-cli attachments "INBOX:1042" --account 163 --save-dir ./downloads
```

## 开发与测试

```bash
uv sync --group dev
.venv/bin/pytest
.venv/bin/ruff check src tests
```

## License

MIT
