# mail-cli

统一的只读邮件命令行工具，同时支持 **Microsoft Graph OAuth2**（Outlook.com / Hotmail / Microsoft 365）与 **标准 IMAP SSL**（内置 163、126、Gmail、QQ、北航邮箱预设及自定义服务器）。

默认输出适合终端阅读的表格与文本；所有命令均支持 `--json`，便于定时巡检脚本和 AI Agent 直接解析。

## 特性与设计边界

- **双引擎统一抽象**：
  - `msgraph`：走 Microsoft Graph OAuth2（支持 Device Code Flow 与 PKCE Flow），自动刷新 `refresh_token`，用于不支持传统密码登录的 `@outlook.com` / `@hotmail.com` / M365 邮箱。
  - `imap`：走标准 IMAP SSL，内置 `163`、`126`、`gmail`、`qq`、`buaa`、`custom` 预设；针对网易 163/126 自动发送 RFC 2971 `ID` 命令，支持 IMAP Modified UTF-7 中文文件夹名与 `GB18030`/`UTF-8` 邮件头和正文解码。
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

直接运行：

```bash
.venv/bin/mail-cli --help
```

如需全局安装为命令行工具：

```bash
uv tool install .
mail-cli --help
```

## 账号接入

### 1. 网易 163 / 126 邮箱（IMAP + 授权码）

先在邮箱网页端「设置 -> POP3/SMTP/IMAP」开启 IMAP 服务并生成授权码，然后添加并校验登录：

```bash
mail-cli account add 163 --provider imap --preset 163 --email you@163.com --default
mail-cli auth login 163
```

`auth login` 会通过终端隐藏输入提示录入授权码，以 `0600` 权限写入 `~/.config/mail-cli/credentials/163.json`，随后发起只读 IMAP 连通性检查。

### 2. Gmail（IMAP + 应用专用密码）

开启 Google 账号两步验证并生成 16 位应用专用密码（App Password）后：

```bash
mail-cli account add gmail --provider imap --preset gmail --email you@gmail.com
mail-cli auth login gmail
```

### 3. 北航邮箱 / 其他自建 IMAP 邮箱

```bash
mail-cli account add buaa --provider imap --preset buaa --email you@buaa.edu.cn
mail-cli auth login buaa
```

如果学校或机构 IMAP 地址不同，可用 `--imap-host` 和 `--imap-port` 覆盖：

```bash
mail-cli account add work --provider imap --preset custom \
  --imap-host imap.example.org --imap-port 993 --email alice@example.org
mail-cli auth login work
```

### 4. Outlook.com / Hotmail / Microsoft 365（Microsoft Graph OAuth2）

由于微软已对个人与组织邮箱停用传统密码 IMAP，需要使用 Microsoft Graph OAuth2：

1. 打开 [Microsoft Entra admin center](https://entra.microsoft.com/)（免费个人微软账号即可使用），进入 **App registrations -> New registration**：
   - 名称填 `mail-cli`；
   - Supported account types 选择 **Accounts in any organizational directory and personal Microsoft accounts**（支持 `common`）；
   - 注册完成后记录 **Application (client) ID**。
2. 进入该应用的 **Authentication**：
   - 开启 **Allow public client flows**（用于 Device Code Flow，无需 client secret）；
   - 如需使用 `--flow pkce`，额外添加 Mobile and desktop applications 平台重定向 URI `http://127.0.0.1`。
3. 在 **API permissions** 添加 Microsoft Graph Delegated 权限：`Mail.Read`、`User.Read`、`offline_access`。
4. 在本地添加账号并执行 Device Code 登录：

```bash
mail-cli account add outlook \
  --provider msgraph \
  --email you@outlook.com \
  --client-id 00000000-0000-0000-0000-000000000000

mail-cli auth login outlook
```

终端会打印验证码和登录链接，在浏览器完成授权后，access token 与 refresh token 会自动保存到 `~/.config/mail-cli/credentials/outlook.json`（`0600`）。后续请求在 token 临近过期时会自动静默刷新。

## 命令速查

所有命令均支持 `--json`（放在子命令前后均可）。

```bash
# 检查配置权限、账号凭证与连通性（加 --offline 可跳过联网检查）
mail-cli doctor
mail-cli doctor --json

# 账号管理
mail-cli account list
mail-cli account remove <name>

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

## JSON 输出示例

`mail-cli list --account 163 --limit 1 --json`：

```json
{
  "account": "163",
  "folder": "INBOX",
  "count": 1,
  "messages": [
    {
      "id": "INBOX:1042",
      "account": "163",
      "folder": "INBOX",
      "subject": "项目周报同步",
      "sender": {
        "name": "Alice",
        "address": "alice@example.com"
      },
      "to": [
        {
          "name": "",
          "address": "bob@example.com"
        }
      ],
      "date": "2026-12-26T06:30:00+00:00",
      "is_read": false,
      "has_attachments": true,
      "snippet": "附件是本周实验记录与下周排期..."
    }
  ]
}
```

## 开发与测试

```bash
uv sync --group dev
.venv/bin/pytest
.venv/bin/ruff check src tests
```

## License

MIT
