# safe-disk-cleaner

macOS / Windows / Linux 只读存储分析助手（agent 驱动的 skill，不是双击即用的独立 App）。

扫描整机磁盘占用，找出占空间大户，分成 🟢可自动清理 / 🟡需人工判断 / 🔴谨慎清理 三级并给出可执行处置方案，生成交互式 HTML 报告；本地服务模式下可在网页上一键移到废纸篓 / 直接删除。

## 来源

本仓库是 [KKKKhazix/khazix-skills](https://github.com/KKKKhazix/khazix-skills) 中 `storage-analyzer` 的改名 fork，原作者数字生命卡兹克，MIT 开源。

2026-12-04 同步到上游最新版（上游 commit `76fc0f8`，含 Linux 支持），并改名为 `safe-disk-cleaner`（`SKILL.md` 的 `name`、标题、报告页脚已改，`STORAGE_SKILL_DIR` 变量名未动）。除改名外，本仓库未改上游代码。

## 平台状态（上游说法 + 本机实测）

- **macOS**：完整实现并实测（扫描 / 报告 / 一键删除全验证过）。
- **Windows**：含社区 Windows 真机反馈对应的修复；本仓库没有 CI，回归测试手动跑 `python -m unittest discover -s tests`。回收站链路已在本机实测（`SHFileOperationW` 入回收站、junction 不被跟随）。本机用户 2026-12-04 确认：扫描 + 报告 + 一键删除已在真实 Windows 上测过。
- **Linux**：新增适配（`scan_linux` + `gio trash` / `xdg-open`），仅在 Ubuntu 26.04.1 LTS + GNOME + ZFS 单机实测；KDE/XFCE、无桌面、Fedora/Arch/Alpine、非 ZFS 均未实机测过。

## 安全模型（上游）

- 扫描全程只读：只跑扫描 / 统计 / 列目录 / 读元信息。
- 清理必须有明确授权：只请求分析不等于授权删除；用户已批准具体对象时，Agent 可在相同边界内代为操作。网页按钮保留逐次确认。
- 网页一键删除是三套白名单：`rm` 只允许绿灯 `trash_paths`；`trash` 允许绿灯 + 橙灯 `trash_paths`（橙灯永远不能直接删）；`open` 允许上述全部 + 橙灯真实路径。删除请求校验整个批次，限制在用户目录内，拒绝主目录、数据根目录、项目/worktree，以及路径上任何一段是链接/junction 的目标（只有 `clear_contents` 目标自身是链接时例外）；应用安装目录仅允许打开。所有请求 Host 校验，操作请求还校验 token。
- 服务只绑 `127.0.0.1`，随机端口 + 随机 token，闲置 30 分钟自动退出。
- 被符号链接引用的目录用 `clear_contents: true`：只清内容、保留目录，链接不悬空。

## 修复记录

### 第一轮（2026-12-04，sol 审旧版提 7 项 must-fix）

- 主目录/链接/git 工作区拒绝删除（`validate_path`）
- GET 也校验 Host（防 DNS rebinding）
- 报告 JSON 的 `<` `>` `&` 转义，`</script>` 打不破脚本块
- 符号链接目录用 `clear_contents` 只清内容、保留目录
- Windows 回收站取消/失败会报错，不再静默成功
- `references/macos.md`、`linux.md` 的 `~/.cargo`、`CoreSimulator` 改 🟡，只留核实过的缓存子目录可 🟢
- macOS 回收站失败不再回退到 basename + 秒级时间戳拼路径（失败即失败）
- POST 要求 `Content-Type: application/json`，`Origin` 必须是本机同端口

### 第二轮（2026-12-05，sol 复审 2 项 must-fix）

- **链接祖先目录**：`validate_path` 现在检查 HOME→叶子整条路径的每一段，任一段是符号链接/junction 都拒绝（`~/cache-link/notes.txt` 不再能顺着 `cache-link -> ~/Documents` 删到 `~/Documents/notes.txt`）；只有「目标自身是链接 + 在 `clear_contents` 里 + 指向的不是文档/桌面/下载这类数据目录」才放行
- **`~/.gradle`、`~/.m2`**：三平台 references 一律 🟡，只有 `caches` / `repository` 子目录可 🟢；`scan.py` 的 dev_caches 也改成只扫这两个子目录
- 顺手修：Windows ≥260 字符长路径的「直接删除」假成功（`os.path.exists` 对长路径返回 False，被当成「已经没了」记成功），改用 `\\?\` 扩展长度路径
- 文档：`server.py` docstring 的 `reversible` 改为「通常可逆，移动盘/网络盘可能直接删除」，与报告页说法一致
- 测试：补链接祖先、三平台 gradle/m2、长路径用例；macOS 回收站测试改成真隔离 HOME；`Content-Type` 用例改名（`urllib` 会自动补 form 类型，原名不准）

回归测试（13 → 22 项）：`python -m unittest discover -s tests -v`

### 第三轮（2026-12-05，实测后补）

- 报告页关掉即退：模板在 `pagehide` 时向 `/bye` 发一个带 token 的 `sendBeacon`，`server.py` 收到就把主循环停掉。以前关标签页对服务端不算事件，进程会一直占着端口等空闲超时；`/bye` 仍校验 Host 与 token，任意其他页面关不掉它。
- 空闲超时 30 分钟 → **60 秒**。为了不误杀正在读报告的会话，页面开着时每 20 秒心跳一次 `/ping`；关掉页面心跳停止，即使 beacon 丢了也会在 60 秒内退出。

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
