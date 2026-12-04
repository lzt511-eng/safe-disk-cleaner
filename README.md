# safe-disk-cleaner

macOS / Windows / Linux 只读存储分析助手（agent 驱动的 skill，不是双击即用的独立 App）。

扫描整机磁盘占用，找出占空间大户，分成 🟢可自动清理 / 🟡需人工判断 / 🔴谨慎清理 三级并给出可执行处置方案，生成交互式 HTML 报告；本地服务模式下可在网页上一键移到废纸篓 / 直接删除。

## 来源

本仓库是 [KKKKhazix/khazix-skills](https://github.com/KKKKhazix/khazix-skills) 中 `storage-analyzer` 的改名 fork，原作者数字生命卡兹克，MIT 开源。

2026-12-04 同步到上游最新版（上游 commit `76fc0f8`，含 Linux 支持），并改名为 `safe-disk-cleaner`（`SKILL.md` 的 `name`、标题、报告页脚已改，`STORAGE_SKILL_DIR` 变量名未动）。除改名外，本仓库未改上游代码。

## 平台状态（上游说法 + 本机实测）

- **macOS**：完整实现并实测（扫描 / 报告 / 一键删除全验证过）。
- **Windows**：含社区 Windows 真机反馈对应的修复，自动化验证见上游 CI；回收站桌面交互仍需按当前机器核实。本机用户 2026-12-04 确认：扫描 + 报告 + 一键删除已在真实 Windows 上测过。
- **Linux**：新增适配（`scan_linux` + `gio trash` / `xdg-open`），仅在 Ubuntu 26.04.1 LTS + GNOME + ZFS 单机实测；KDE/XFCE、无桌面、Fedora/Arch/Alpine、非 ZFS 均未实机测过。

## 安全模型（上游）

- 扫描全程只读：只跑扫描 / 统计 / 列目录 / 读元信息。
- 清理必须有明确授权：只请求分析不等于授权删除；用户已批准具体对象时，Agent 可在相同边界内代为操作。网页按钮保留逐次确认。
- 网页一键删除是三套白名单：`rm` 只允许绿灯 `trash_paths`；`trash` 允许绿灯 + 橙灯 `trash_paths`（橙灯永远不能直接删）；`open` 允许上述全部 + 橙灯真实路径。删除请求校验整个批次，限制在用户目录内，拒绝主目录、数据根目录、链接和项目/worktree；应用安装目录仅允许打开。所有请求 Host 校验，操作请求还校验 token。
- 服务只绑 `127.0.0.1`，随机端口 + 随机 token，闲置 30 分钟自动退出。
- 被符号链接引用的目录用 `clear_contents: true`：只清内容、保留目录，链接不悬空。

## 已知未修项（2026-12-04 sol 审旧版后，上游新版仍未完全修好）

对旧版的 sol 评审（$0.1595）提了 7 项 must-fix，同步上游后复核：

- 已修：主目录/链接/git 工作区拒绝删除（`validate_path`）、GET 也校验 Host、JSON 的 `<` 转义、符号链接用 `clear_contents` 处理、Windows 取消操作会报错。
- 未修：`references/macos.md` 仍把整个 `~/.cargo` 和 `CoreSimulator` 标 🟢；macOS 回收站失败回退仍用 basename + 秒级时间戳拼目标，有撞名风险；POST 未校验 Origin / Content-Type；模板里“移到废纸篓可逆”仍是无条件说法。
- 这些未修项不在本次同步范围内，修不修由用户再定。

## 用法

```bash
# 1. 扫描（只读），先设 skill 目录
export STORAGE_SKILL_DIR=/path/to/safe-disk-cleaner
python3 "$STORAGE_SKILL_DIR/scripts/scan.py" > storage_scan.json

# 2. 由 agent 按 SKILL.md 做分级分析，写成 analysis JSON

# 3. 一键删除模式打开报告（默认，闲置 30 分钟自动退出）
python3 "$STORAGE_SKILL_DIR/scripts/server.py" storage_analysis.json

# 仅想要一份可分享/留存的只读文件时，才用静态模式（无删除按钮）
python3 "$STORAGE_SKILL_DIR/scripts/build_report.py" storage_analysis.json storage-report.html
```

Windows 上用 `py -3` 或 `python`，PowerShell 用 `Out-File -Encoding utf8` 保存 JSON。全部脚本是 Python 3 标准库，零第三方依赖；Linux 移废纸篓需 `gio` 或 `trash-cli`，打开文件夹需 `xdg-open`。

## 结构

```
SKILL.md                    # skill 说明与执行流程
scripts/scan.py             # 只读扫描（macOS du -x / Windows os.scandir / Linux du + GNU df）
scripts/server.py           # 本地报告服务 + 白名单一键删除
scripts/build_report.py     # 生成静态只读报告
assets/report_template.html # 交互式报告模板
references/macos.md         # macOS 数据布局与分级参考
references/windows.md       # Windows 数据布局与分级参考
references/linux.md         # Linux 数据布局与分级参考
```

## License

MIT，见 [LICENSE](LICENSE)，版权归原作者数字生命卡兹克所有。
