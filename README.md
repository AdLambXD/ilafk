# 星际猎人 PC 自动化助手

基于**屏幕识别 + 拟人键鼠**的 PC 客户端助手，模块化设计。

## 已实现

- 采集：`PrintWindow`（游戏在后台也能抓）→ `mss` 自动降级
- 输入：`SendInput` + 贝塞尔/最小 jerk 拟人轨迹 + 节奏模型（接口可换硬件 HID）
- 安全：真人输入监视（低级钩子区分注入）、前台校验、紧急停止、单实例锁
- 模块：自动升本（dry-run 默认）、找高矿（只读扫描）、键盘宏
- 工具：标定框选/裁模板、真实鼠标录制与参数拟合

## 环境

- Windows 10/11
- Python 3.12（由 uv 管理）
- uv：`winget install astral-sh.uv`

## 安装

```bash
uv sync
```

OCR（可选，找矿/升本识别文字时需要）：

```bash
uv sync --extra ocr
```

## 日常使用

```bash
uv run ilafk            # 启动（F8 暂停 / F9 紧急停止 / F10 HUD）
uv run ilafk probe      # 抓一帧检查采集
uv run ilafk calibrate  # 图形化标定区域与模板
uv run ilafk record 120 # 录 2 分钟真实鼠标
uv run ilafk fit        # 拟合拟人参数
```

## 目录

```
config/     配置（app / hotkeys / human / upgrade / profiles / mines / keymap）
assets/     区域坐标 + 模板图标
src/ilafk/  core 核心 / modules 功能 / tools 工具
reports/    扫描与调试图输出
```

## 新增功能

1. 在 `src/ilafk/modules/` 新建类，继承 `Module`
2. 在 `modules/__init__.py` 的 `MODULES` 里登记
3. 需要热键就在 `config/hotkeys.toml` 加一行

核心代码不需要改动。

## 免责声明

仅供学习研究 UI 自动化。使用自动化违反游戏用户协议，账号风险自负，请勿用于商业或破坏公平性用途。
