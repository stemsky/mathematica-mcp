# Gemini Image Probe：MCP 图片载体盲测

用于测试原生 Gemini 自定义关联应用是否能从 MCP 工具结果读出图片像素。探针与 Mathematica 无关，不读笔记本、文件或屏幕，只生成小型合成 PNG。它既不替换也不扩展现有的 `Mathematica Mcp` 关联应用。

## 测试载体

| `format` | 此次工具返回的图片载体 |
| --- | --- |
| `image_png` | 标准 MCP `ImageContent`，另带文本回执 |
| `base64_text` | `TextContent` 中的原始 PNG Base64 |
| `json_base64_text` | 一条 JSON 文字中的 `mimeType` / `data`，仍是 `TextContent` |
| `data_uri_text` | `TextContent` 中的 `data:image/png;base64,…` |
| `markdown_data_uri` | Markdown 图片语法，地址为内嵌的 data URI |
| `embedded_png` | MCP `EmbeddedResource` 中的 PNG `blob`，另带文本回执 |
| `text_control` | 直接给出独立生成的数字，仅验证文字工具结果是否被传递 |

每次调用产生新的 `challenge_id` 和七位数字。只有文字对照直接包含这组数字；图片试验的答案存在于像素中，不写在图片元数据、文本摘要、链接或文件名里。图片载体不混发，避免读到另一种载体而给错结论。

## 本机验证

在仓库根目录用已安装 MCP SDK 的虚拟环境运行：

```powershell
& ./.venv/Scripts/python.exe -X utf8 experiments/gemini-image-probe/probe_server.py --port 18765 --log-receipts
```

探针只监听 `127.0.0.1:18765`，`GET /healthz` 只检查进程，MCP 入口为 `/mcp`。`--log-receipts` 在本机记录挑战编号、格式和判分答案，不记录 Base64。**不要把无认证的探针端口直接暴露到公网。**

```powershell
& ./.venv/Scripts/python.exe -X utf8 -B -m pytest -q -p no:cacheprovider experiments/gemini-image-probe/test_probe_server.py
```

协议回归覆盖 `2025-03-26`、`2025-06-18` 和 `2025-11-25`。用同一固定测试图分别解码六种图片载体，PNG 字节完全一致。另用独立 HTTP 客户端实际完成 `initialize`、`tools/list` 和 `tools/call`，收到可解码的 408 × 88 PNG；这不等于 Gemini 能读到它。

## Cloudflare 账号下的独立命名隧道

固定测试域名是 `gemini-image-probe.bitconcevol.online`，不复用 `mcp-mma.bitconcevol.online`。在 Cloudflare Zero Trust 控制台的 **Networking → Tunnels → Create a tunnel** 选择 **Cloudflared**，新建 `gemini-image-probe`。创建后的连接器安装页可能展示令牌；由账号持有人操作，不要复制到聊天、项目或日志。控制台列表里出现新名称即为账号侧已创建；`Inactive` 不代表入口已上线。

`cloudflared` 2026.12.2 的 `tunnel list/create/route dns` 控制面使用未配置环境代理的 HTTP Transport。必须经 `http://127.0.0.1:7897` 的环境下，不要只设置 `HTTPS_PROXY` 就运行这些带账号凭据的命令；改用已配置代理的浏览器进入控制台。命名隧道和 Quick Tunnel 的数据面都需要 Cloudflare 边缘端口 `7844`：HTTP/2 用 TCP，QUIC 用 UDP；Cloudflare 管理接口的 `443` 可达不表示连接器可用。

验证连接器与独立网关之后，再为新隧道添加唯一的 **Published application**：`gemini-image-probe.bitconcevol.online` → `http://127.0.0.1:18766`。不覆盖现有 DNS，不使用裸探针的 `18765`，不改生产隧道、OAuth 存储或自启动任务。准备网关示例（`$runtime` 是工作区之外、尚不存在的私有目录）：

```powershell
& ./.venv/Scripts/python.exe -I -B experiments/gemini-image-probe/prepare_gateway.py --source-dir ../gemini-mcp-bridge --runtime-dir $runtime --public-url https://gemini-image-probe.bitconcevol.online
& ./.venv/Scripts/python.exe -I -B (Join-Path $runtime server.py)
```

只有外部 HTTPS 下的 `/mcp` 匿名 `401`、OAuth 资源地址核对和已授权 MCP 调用分别通过，才在 Gemini 关联此入口。控制台创建、连接器在线、入口可用和客户端读图是四个独立验收项。

## 临时 Quick Tunnel 对照（不使用现有 Mathematica 凭据）

这是一次性测试部署，不是生产安装。使用单独的 OAuth 桥副本、独立存储和临时 HTTPS 地址；原 Mathematica 的 `8765`、OAuth 桥 `8766`、已有的命名隧道及 Gemini 关联均不需要重启或修改。公开入口只指向隔离的 `18766`，不能直接指向 `18765`。

1. 在本机运行探针。若外网必须经过 `http://127.0.0.1:7897`，分别运行 `quick_tunnel_register.py`（注册请求，`127.0.0.1:18768`）和 `quick_tunnel_edge.py`（HTTP/2 边缘 TLS 透传，`127.0.0.1:18767`）。两者的网络目的地固定，均经该代理；不关闭 TLS 校验。
2. 用单独的 `cloudflared` 进程和空白配置启动 Quick Tunnel，参数指定 `--quick-service http://127.0.0.1:18768 --edge 127.0.0.1:18767 --protocol http2 --ha-connections 1 --url http://127.0.0.1:18766 --metrics 127.0.0.1:28241 --no-autoupdate`。不要使用生产隧道的启动、停止或看门狗脚本。
3. 用 Quick Tunnel 实际分配的 HTTPS origin 生成 OAuth 网关。`--source-dir` 指向本机已有的 OAuth 桥源码目录，`--runtime-dir` 必须是工作区之外、当前用户可访问且尚不存在的目录。生成器只读取两个源码文件，不读取或复制生产配置和 OAuth 存储。

```powershell
& ./.venv/Scripts/python.exe -I -B experiments/gemini-image-probe/prepare_gateway.py --source-dir ../gemini-mcp-bridge --runtime-dir $runtime --public-url $quickOrigin
& ./.venv/Scripts/python.exe -I -B (Join-Path $runtime server.py)
```

4. 在 Gemini 中填写临时 HTTPS URL 加 `/mcp` 之前，验证匿名 `/mcp` 返回 `401`，并核对 OAuth discovery 的 issuer 和 resource 都属于同一临时 origin。如果匿名请求能通过、地址不一致，或域名/TLS 不可用，停止接入；不要复用原 Mathematica 的生产授权。
5. 用户亲自确认账号关联，只在此临时服务的 **Gemini Image Probe 本地授权审批** 页使用新生成的本机审批口令，不发到聊天，不复用生产口令。口令和 OAuth 状态不得进入版本库。

测试完成后，可在 Gemini 仅断开这一项测试应用，再停掉本次专用的隧道、网关和探针进程。不要删除或禁用原 `Mathematica MCP`。Quick Tunnel 地址可能随进程停止而失效，不能作为长期部署地址。

### 当前部署验证

- 2027-01-01：账号持有人在 Cloudflare 控制台确认已新建 `gemini-image-probe` 命名隧道。尚未启动新连接器或为测试域名添加 DNS 路由，也没有关联 Gemini；未采集连接器令牌。既有 Mathematica 隧道本机就绪检查仍为 4 条连接。
- 独立本机 MCP 工具发现与合成图片回包已通过。通过 `7897` 注册 Quick Tunnel 成功，但代理上的 CONNECT 返回 `200` 后，Cloudflare 两个边缘区域都在 TLS 握手完成前断开；改用官方解析出的边缘 IP 对照后仍断开。没有降低 TLS 校验、绕行代理或使用原 OAuth 配置。
- 临时地址未进入 Gemini，原应用未被替换或断开。本次的远端结果是**未测**，不是 Gemini 不支持这些载体的证据。若条件允许，换独立可达的 HTTPS 入口后，再按下节验收。

## 在 Gemini 中测试

在 `自定义 → 关联应用 → + 自定义` 中添加独立的 HTTPS MCP 入口。完成授权后，从测试应用详情选择 `立即使用`。保持同一个模型，每次只请求一种格式。示例：

> 请只调用 Gemini Image Probe 的 `image_format_probe` 一次，`format` 为 `image_png`。回复挑战编号和图中七位数字。如果只看到文字、Base64 或链接、没能读出图片像素，请回答“未读到”，并说明收到的是哪种载体；不要猜，不要输出 Base64，也不要调用其他工具。

分别记录：MCP 是否调用成功、Gemini 回答是否含匹配的挑战编号、七位数字是否与本机回执完全一致。能复述摘要、看到编码、渲染了占位符或收到 HTTP 200，均不能代替第三项。若 Base64 试验命中，只能确认通过这条路径从编码还原了答案，不单凭模型自述判断是连接器渲染还是模型侧解码。
