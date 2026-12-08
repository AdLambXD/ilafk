# 星际猎人 PC 自动化助手

基于**屏幕识别 + 拟人键鼠**的 PC 客户端助手（不是模拟器脚本），模块化设计。
现在只支持 PC 原生客户端 `infinite_lagrange_cn.exe`。

## 现在能做到什么

| 功能 | 状态 | 说明 |
| --- | --- | --- |
| 自动升本 | 可用 | 自动进基地建设页 → 一键升级 → 勾选「基地升级优先」→ 点升级；队列满自动退避 |
| 找高矿 | 骨架 | 能识别/出清单，模板还没按真实星图标定 |
| 键盘宏 | 可用 | `ctrl+alt+1/2/3`，只在游戏前台生效 |
| 拟人鼠标 | 可用 | 贝塞尔 + 最小 jerk 轨迹、节奏模型，落点误差 0px |
| HUD | 可用 | F10 切换，显示窗口状态和每个模块在干什么 |

## 界面链路（真机实测，2560×1600）

```
基地主界面（3D 基地 + 底部页签）
   └─ 点底部「基地建设」
        └─ 基地建设页（右上「一键升级」）
             └─ 点「一键升级」
                  └─ 面板：候选列表 + 消耗资源 + 基地升级优先 + 橙色「升级」
```

关键判定全部看画面，不读内存：

- **在哪个页面**：模板匹配（页签 / 左上标题 / 面板标记），17~180ms
- **建造队列满没满**：点「一键升级」后面板不出现 = 没得升（真机验证过）
- **升级按钮能不能点**：按钮区域橙色像素占比；灰掉就是队列满或资源不足
- **勾没勾「基地升级优先」**：勾选框里橙色方块占比

## 热键

| 键 | 作用 |
| --- | --- |
| F6 | 自动升本 开/关 |
| F7 | 找高矿 扫描当前视野 |
| F8 | 全局暂停 / 恢复 |
| F9 | 紧急停止（所有动作立刻停） |
| F10 | HUD 显示 / 隐藏 |
| F11 | 抓一帧存到 `reports/` |
| Ctrl+Alt+Q | 退出 |
| Ctrl+Alt+1/2/3 | 宏：回基地 / 星图 / 舰队 |

热键用 `GetAsyncKeyState` 轮询实现。这台机器上装不了全局低级钩子
（`SetWindowsHookExW` 返回 0，错误 1426/1428），所以不用 `keyboard` 库，
也不依赖任何第三方热键库，游戏全屏时照样能收到。

## 安全护栏

- 动作前要求游戏在前台，且检测不到真人操作（`GetLastInputInfo` 轮询）
- 自己注入的输入有 2 秒窗口自我豁免，不会把自己当成真人
- 禁点区域黑名单（归一化坐标）：加速按钮、直播挂件等付费入口，点了一律抛异常
- 禁止按 Esc（游戏里 Esc 会弹退出确认框）
- 认不出的页面只等不动；客户端掉回选服界面时只报警，不瞎点
- 单实例锁：同目录只允许一个进程操作游戏

## 环境

- Windows 10/11，Python 3.12（uv 管理）
- uv：`winget install astral-sh.uv`

```bash
uv sync
```

## 日常使用

两个双击入口：

| 文件 | 作用 |
| --- | --- |
| `start.bat` | 挂机主程序（F6 开升本 / F10 HUD / Ctrl+Alt+Q 退出） |
| `校准中心.bat` | 校准中心（F5 抓图 / F2 切换框选方式） |

两个不要同时开——主程序会抢前台和点击，校准会被打断。**先退主程序再校准。**

```bash
uv run ilafk            # 启动（F6 开升本 / F10 HUD / Ctrl+Alt+Q 退出）
uv run ilafk probe      # 抓一帧检查采集是否正常
uv run ilafk selftest   # 窗口/抓帧/坐标自检
uv run ilafk replay reports/xxx.png --ocr --annotate   # 离线验证识别，不碰游戏
uv run ilafk calibrate  # 校准中心（等同双击 校准中心.bat）
uv run ilafk record 120 # 录 2 分钟你自己的鼠标轨迹
uv run ilafk fit        # 用录到的轨迹拟合拟人参数
```

## 校准中心（界面知识全部来自这里）

双击 `校准中心.bat`（或 `uv run ilafk calibrate`）。

**F5 只是校准窗口里的抓图键**，不是主程序的热键，也不是启动方式。

四个页签：

| 页签 | 做什么 |
| --- | --- |
| 页面 / 区域 | 框选识别基准、数据区、列表区、按钮、返回；写 `assets/ui_map.toml` |
| 按键 | 点动作 → 按一下键 → 写 `config/hotkeys.toml` |
| 诊断 | 「当前是哪页」给所有页面打分；「验证本页」逐区域判定并出标注图 |
| 自检 | 窗口 / 抓帧后端 / 分辨率 / DPI / OCR / 热键 |

操作流程：

1. 游戏切到目标页面 → 按 **F5** 抓图
2. 点「框选新元素」→ 在**游戏画面上直接拖框**（半透明层 + 8 倍放大镜）；
   叠层异常就按 **F2** 切到「截图上框」
3. 右侧选类型、起名、（按钮）填目标页面 → 「保存元素」
4. `anchor` / `image` 会自动裁模板并立刻算分，**低于 0.95 会提示换一块**
5. 全部框完 `Ctrl+S` 存盘；点「验证本页」出 `reports/calib_<页面>.png`

命令行也能验，不开 GUI：

```bash
uv run ilafk uimap list
uv run ilafk uimap verify                       # 抓当前画面，给每个页面打分
uv run ilafk uimap verify --image reports/x.png # 离线验一张图
```

## 配置

| 文件 | 内容 |
| --- | --- |
| `config/app.toml` | 进程名、抓帧后端、安全参数、禁点区域 |
| `config/hotkeys.toml` | 全局热键 |
| `config/upgrade.toml` | `enabled` / `dry_run` / 检查间隔 / 每小时上限 |
| `config/human.toml` | 拟人轨迹参数（可被 `fit` 覆盖） |
| `config/keymap.toml` | 键盘宏 |
| `config/mines.toml` | 找矿权重与过滤 |
| `assets/ui_map.toml` | **界面地图**（校准中心生成：页面 / 区域 / 按钮跳转） |
| `assets/regions.toml` | 旧版归一化界面坐标（逐步迁到 ui_map） |
| `assets/pages.toml` | 旧版页面识别规则 |
| `assets/templates/` | 锚点模板（`cal_*` 是校准中心裁的） |

`upgrade.toml` 默认 `enabled = false`、`dry_run = false`：启动后要按 F6 才开始，
开始后是真点。想只看不点就把 `dry_run` 改成 `true`。

## 目录

```
config/     配置
assets/     区域坐标 + 页面规则 + 模板
src/ilafk/  core 核心 / modules 功能 / tools 工具
reports/    截图与扫描结果（不进 git）
logs/       按天切割的日志（不进 git）
```

## 新增功能

1. 在 `src/ilafk/modules/` 新建类，继承 `Module`
2. 在 `modules/__init__.py` 的 `MODULES` 里登记
3. 需要热键就在 `config/hotkeys.toml` 加一行

核心代码不用改。

## 免责声明

仅供学习研究 UI 自动化。使用自动化违反游戏用户协议，账号风险自负，
请勿用于商业用途或破坏公平性。
