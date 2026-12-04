# safe-disk-cleaner

macOS / Windows 只读存储分析助手（agent 驱动的 skill，不是双击即用的独立 App）。

扫描整机磁盘占用，找出占空间大户，分成 🟢可自动清理 / 🟡需人工判断 / 🔴谨慎清理 三级并给出可执行处置方案，生成交互式 HTML 报告；本地服务模式下可在网页上一键移到废纸篓 / 直接删除。

原名 `storage-analyzer`，2026-12-04 改名为 `safe-disk-cleaner`。

## 平台状态

- **macOS**：完整实现并实测（扫描 / 报告 / 一键删除全验证过）。
- **Windows**：代码已写（`scan.py` 的 `scan_windows`、`server.py` 的 `SHFileOperationW` 回收站），但**未在真实 Windows 上实测**。首次在 Windows 跑要核对目标目录路径、`os.scandir` 大小、回收站删除是否正常。多盘符已支持。

## 安全模型

- 扫描全程只读：只跑扫描 / 统计 / 列目录 / 读元信息，禁止 `rm`、`mv`、清空回收站等写操作。
- 删除只展示、不代跑：报告里的清理命令由用户自己在终端确认后运行；对话里说“帮我删”也要先停下确认。
- 网页一键删除是三套白名单：`rm` 只允许绿灯 `trash_paths`；`trash` 允许绿灯 + 橙灯 `trash_paths`（橙灯永远不能直接删）；`open` 允许上述全部 + 橙灯真实路径。每次请求 realpath 校验 + 必须在 `$HOME` 内 + 随机 token + Host 校验，浏览器先 confirm。
- 服务只绑 `127.0.0.1`，随机端口 + 随机 token，Ctrl+C 停。

## 用法

```bash
# 1. 扫描（只读）
python3 scripts/scan.py > /tmp/storage_scan.json

# 2. 由 agent 按 SKILL.md 做分级分析，写成 analysis JSON

# 3. 一键删除模式打开报告（默认）
python3 scripts/server.py /tmp/storage_analysis.json

# 仅想要一份可分享/留存的只读文件时，才用静态模式（无删除按钮）
python3 scripts/build_report.py /tmp/storage_analysis.json ~/Desktop/storage-report.html
```

Windows 上 Python 命令多为 `python` 或 `py -3`（不是 `python3`），且需先装 Python 3。全部脚本是 Python 3 标准库，零第三方依赖。

## 结构

```
SKILL.md                    # skill 说明与执行流程
scripts/scan.py             # 只读扫描（macOS du / Windows os.scandir）
scripts/server.py           # 本地报告服务 + 白名单一键删除
scripts/build_report.py     # 生成静态只读报告
scripts/../assets/report_template.html
references/macos.md         # macOS 数据布局与分级参考
references/windows.md       # Windows 数据布局与分级参考
```

## License

MIT，见 [LICENSE](LICENSE)。
