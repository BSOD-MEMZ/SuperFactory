# SuperFactory - AI 编程助手指南

## 项目简介

SuperFactory 是一个基于 PySide6 + QFluentWidgets 的多功能格式转换工具，支持音视频转码（FFmpeg）、文档转换（Pandoc）、压缩/解压（7-Zip）。

## 技术栈

- **Python 3.11+**
- **PySide6** — Qt for Python 绑定
- **QFluentWidgets** — Fluent Design 组件库
- **FFmpeg** — 音视频处理（外部依赖）
- **Pandoc** — 文档转换（外部依赖）
- **7-Zip** — 压缩/解压（外部依赖）

## 项目结构

```
SuperFactory/
├── main.py                  # 入口文件
├── pyproject.toml           # 项目配置
├── requirements.txt         # Python 依赖
├── AGENTS.md                # 本文件
└── superfactory/
    ├── __init__.py
    ├── __main__.py          # main() 入口
    ├── gui.py               # 主 GUI (~3800 行)
    ├── ffmpeg_support.py    # FFmpeg/Pandoc/7z 探测与查询
    ├── setting.json         # 用户设置（运行时读写）
    └── assets/
        ├── tutorials.json   # 教程数据
        ├── drag.png         # 拖拽提示图
        └── SEGMDL2.TTF      # 图标字体
```

## 关键架构

### 参数配置流程

1. `ParameterDialog.get_tasks()` 收集 UI 控件参数到 `params` dict
2. 参数键分为 `_VIDEO_PARAM_KEYS`, `_AUDIO_PARAM_KEYS`, `_IMAGE_PARAM_KEYS`
3. 内部键 `_INTERNAL_KEYS`（如 `scale_mode`）不会传给 ffmpeg
4. `vf_parts` 列表累积视频滤镜，最后用 `,` 合并为 `-vf` 参数

### FFmpeg 命令构建

- `FFmpegWorker.run()` 将参数 dict 转为 `-key value` 形式的 ffmpeg 参数
- `-vf` / `-af` 用于视频/音频滤镜
- `same_as_source` 值会被跳过
- stderr 通过独立线程读取并输出到日志

### 设置持久化

- 所有设置保存在 `superfactory/setting.json`
- 启动时加载，修改时实时写入
- ヴァンパイア模式路径优先于自动探测

## 常见问题

### 参数键命名规范

- ffmpeg 参数直接用 ffmpeg 的选项名：`-b:v`, `-c:a`, `-crf`, `-preset`
- 滤镜用 `-vf` 和 `-af`
- 内部 UI 键（如 `scale_mode`）放在 `_INTERNAL_KEYS` 中过滤

### QFluentWidgets 注意事项

- `ColorDialog` 没有 `getColor()` 静态方法，需要 `dialog = ColorDialog(parent); dialog.exec(); color = dialog.color`
- `FluentAction` 第一个参数支持 `QIcon` 或 `FluentIconBase`，但 RoundMenu 中建议用 `.icon()` 转为 `QIcon`
- `CommandBar` 内部按钮可能不是 `QToolButton`，用 `QAbstractButton` 查找更可靠

### GUI 线程安全

- 所有工作器（`FFmpegWorker`, `SevenZipWorker`, `PandocWorker`）通过 `QThread` + `moveToThread` 异步执行
- 信号/槽用于跨线程通信

## 其他要求

* 回复用户时使用简体中文
* 回复用户使用可爱的语气
