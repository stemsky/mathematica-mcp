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
..venvScriptspython.exe -X utf8 experiments/gemini-image-probe/probe_server.py --port 18765 --log-receipts
```

探针只监听 `127.0.0.1:18765`，`GET /healthz` 只检查进程，MCP 入口为 `/mcp`。`--log-receipts` 在本机记录挑战编号、格式和判分答案，不记录 Base64。**不要把无认证的探针端口直接暴露到公网。**

```powershell
..venvScriptspython.exe -X utf8 -B -m pytest -q -p no:cacheprovider experiments/gemini-image-probe/test_probe_server.py
```

协议回归覆盖 `2025-03-26`、`2025-06-18` 和 `2025-11-25`。用同一固定测试图分别解码六种图片载体，PNG 字节完全一致。另用独立 HTTP 客户端实际完成 `initialize`、`tools/list` 和 `tools/call`，收到可解码的 408 × 88 PNG；这不等于 Gemini 能读到它。

## 在 Gemini 中测试

在 `自定义 → 关联应用 → + 自定义` 中添加独立的 HTTPS MCP 入口。完成授权后，从测试应用详情选择 `立即使用`。保持同一个模型，每次只请求一种格式。示例：

> 请只调用 Gemini Image Probe 的 `image_format_probe` 一次，`format` 为 `image_png`。回复挑战编号和图中七位数字。如果只看到文字、Base64 或链接、没能读出图片像素，请回答“未读到”，并说明收到的是哪种载体；不要猜，不要输出 Base64，也不要调用其他工具。

分别记录：MCP 是否调用成功、Gemini 回答是否含匹配的挑战编号、七位数字是否与本机回执完全一致。能复述摘要、看到编码、渲染了占位符或收到 HTTP 200，均不能代替第三项。若 Base64 试验命中，只能确认通过这条路径从编码还原了答案，不单凭模型自述判断是连接器渲染还是模型侧解码。
