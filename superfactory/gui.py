import io
import json
import logging
import os
import platform
import random
import re
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import (
    QEvent,
    QModelIndex,
    QObject,
    QPoint,
    QRect,
    QSize,
    Qt,
    QThread,
    QTime,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtGui import QAction as QAction
from PySide6.QtGui import (
    QDragEnterEvent,
    QDropEvent,
    QPixmap,
    QStandardItem,
    QStandardItemModel,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCompleter,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QListWidgetItem,
    QMessageBox,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

# 文件顶部导入部分，改为：
from qfluentwidgets import Action as FluentAction  # 不再覆盖 PySide6 的 QAction

# QFluentWidgets imports - official components only
from qfluentwidgets import (
    BodyLabel,
    CardWidget,
    ColorDialog,
    ComboBox,
    CommandBar,
    ExpandGroupSettingCard,
    FluentFontIconBase,
    FluentWindow,
    IconWidget,
    InfoBadge,
    InfoBadgePosition,
    InfoBar,
    LineEdit,
    ListWidget,
    MessageBoxBase,
    NavigationItemPosition,
    Pivot,
    ProgressBar,
    PushButton,
    RoundMenu,
    SearchLineEdit,
    SettingCardGroup,
    SmoothScrollArea,
    SpinBox,
    SubtitleLabel,
    SwitchButton,
    Theme,
    TimePicker,
    TitleLabel,
    qrouter,
    setTheme,
    setThemeColor,
)

from . import ffmpeg_support

setting_data = {}
try:
    from PIL import Image

    HAS_PIL = True
except ImportError:
    HAS_PIL = False

HAS_ANI = False


class PhotoFontIcon(FluentFontIconBase):
    def __init__(self, char: str):
        super().__init__(char)  # 基类可能已保存为 name
        self._char = char

    def iconName(self):
        return self._char  # 返回图标字符

    def path(self, theme=Theme.AUTO):
        # 使用绝对路径确保字体加载
        return str(Path(__file__).parent / "assets" / "SEGMDL2.TTF")


# ========== 数据模型 ==========
def get_format_category(format_name: str) -> str:
    """根据格式名返回类别：'video', 'audio', 'image', 'subtitle', 'other'"""
    fmt = format_name.lower()
    # 去除 _pipe 后缀（ffmpeg 图片格式内部名常用）
    if fmt.endswith("_pipe"):
        fmt = fmt[:-5]
    # ffmpeg 内部名 → 常用名 的额外映射
    _internal_aliases = {
        "matroska": "mkv",
        "mpegts": "ts",
        "hevc": "h265",
        "vvc": "h266",
        "mpeg1video": "m1v",
        "mpeg2video": "m2v",
        "apng": "apng",
    }
    fmt = _internal_aliases.get(fmt, fmt)
    video_exts = {
        "mp4",
        "mkv",
        "avi",
        "mov",
        "flv",
        "webm",
        "m4v",
        "3gp",
        "ogv",
        "ts",
        "m3u8",
        "wmv",
        "mpg",
        "mpeg",
        "h264",
        "h265",
        "m1v",
        "m2v",
    }
    audio_exts = {
        "mp3",
        "aac",
        "wav",
        "flac",
        "m4a",
        "opus",
        "ogg",
        "ac3",
        "wma",
        "dts",
        "m4b",
    }
    image_exts = {
        "jpg",
        "jpeg",
        "png",
        "bmp",
        "gif",
        "webp",
        "tiff",
        "tif",
        "ico",
        "svg",
        "tga",
        "dpx",
        "exr",
        "jls",
        "jxl",
        "hdr",
        "apng",
        "image2",
        "mjpeg",
    }
    subtitle_exts = {"srt", "ass", "ssa", "sub", "vtt", "lrc"}
    if fmt in video_exts:
        return "video"
    elif fmt in audio_exts:
        return "audio"
    elif fmt in image_exts:
        return "image"
    elif fmt in subtitle_exts:
        return "subtitle"
    else:
        return "other"


from PySide6.QtCore import QSortFilterProxyModel


class DragDropFileWidget(QWidget):
    """拖拽文件 + 列表 + 浏览/移除按钮 一体化组件

    file_filter: 可选回调，签名 (Path) -> List[Path]，用于在添加文件前进行预处理
                 （例如将 .ani 文件展开为多个 .png 帧）
    """

    file_added = Signal(Path)  # 单个文件添加时发出
    files_changed = Signal()  # 文件列表变化时发出（可用于更新提示等）

    def __init__(
        self,
        parent=None,
        browse_text="浏览文件",
        filter_str="所有文件 (*)",
        file_filter=None,
    ):
        super().__init__(parent)
        self._files: List[Path] = []
        self._browse_text = browse_text
        self._filter_str = filter_str
        self._file_filter = file_filter  # Callable[[Path], List[Path]] | None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # 拖拽区
        drag_container = QWidget()
        drag_container.setAcceptDrops(True)
        drag_container.dragEnterEvent = self._drag_enter_event
        drag_container.dropEvent = self._drop_event

        drag_layout = QVBoxLayout(drag_container)
        drag_layout.setContentsMargins(0, 0, 0, 0)
        drag_layout.setSpacing(8)

        # 图标
        icon_label = QLabel()
        icon_path = Path(__file__).parent / "assets" / "drag.png"
        pixmap = QPixmap(str(icon_path)).scaled(
            64, 64, Qt.KeepAspectRatio, Qt.SmoothTransformation
        )
        icon_label.setPixmap(pixmap)
        icon_label.setAlignment(Qt.AlignCenter)
        drag_layout.addWidget(icon_label)

        # 提示文本
        self._hint_label = BodyLabel("拖放文件或点击浏览")
        self._hint_label.setAlignment(Qt.AlignCenter)
        drag_layout.addWidget(self._hint_label)

        # 浏览按钮
        browse_btn = PushButton(self._browse_text)
        browse_btn.setIcon(PhotoFontIcon("\ue838"))
        browse_btn.clicked.connect(self._browse_files)
        drag_layout.addWidget(browse_btn, 0, Qt.AlignCenter)

        layout.addWidget(drag_container)

        # 文件列表
        self._list_widget = ListWidget()
        self._list_widget.setMinimumHeight(80)
        layout.addWidget(self._list_widget)

        # 移除按钮
        remove_btn = PushButton("移除选中")
        remove_btn.setIcon(PhotoFontIcon("\ue74d"))
        remove_btn.clicked.connect(self._remove_selected)
        layout.addWidget(remove_btn, 0, Qt.AlignRight)

        self._update_hint()

    # --- 公开接口 ---
    def files(self) -> List[Path]:
        """返回当前文件列表的副本"""
        return list(self._files)

    def set_files(self, paths: List[Path]):
        """重置文件列表（谨慎使用，会触发信号）"""
        self._files.clear()
        self._list_widget.clear()
        for p in paths:
            self._add_file(p, emit=False)
        self._update_hint()
        self.files_changed.emit()

    def clear(self):
        self.set_files([])

    # --- 内部实现 ---
    def _add_file(self, path: Path, emit: bool = True):
        if self._file_filter:
            expanded = self._file_filter(path)
        else:
            expanded = [path]
        for p in expanded:
            if p not in self._files:
                self._files.append(p)
                self._list_widget.addItem(p.name)
            if emit:
                self.file_added.emit(p)
        if emit:
            self.files_changed.emit()
        self._update_hint()

    def _remove_selected(self):
        row = self._list_widget.currentRow()
        if row >= 0:
            self._list_widget.takeItem(row)
            del self._files[row]
            self._update_hint()
            self.files_changed.emit()

    def _drag_enter_event(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.accept()

    def _drop_event(self, event: QDropEvent):
        for url in event.mimeData().urls():
            file_path = Path(url.toLocalFile())
            if file_path.is_file():
                self._add_file(file_path)
        event.accept()

    def _browse_files(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择文件", filter=self._filter_str
        )
        for f in files:
            self._add_file(Path(f))

    def _update_hint(self):
        if self._files:
            self._hint_label.setText(f"已添加 {len(self._files)} 个文件")
        else:
            self._hint_label.setText("拖放文件或点击浏览")


class SearchProxyModel(QSortFilterProxyModel):
    """允许教程 item 按照标题+内容进行子串匹配"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._filter_text = ""

    def setFilterText(self, text):
        self._filter_text = text.lower()
        self.invalidateFilter()

    def filterAcceptsRow(self, source_row, source_parent):
        if not self._filter_text:
            return True
        model = self.sourceModel()
        idx = model.index(source_row, 0, source_parent)
        item = model.itemFromIndex(idx)
        if not item:
            return False
        typ = item.data(Qt.UserRole)
        data = item.data(Qt.UserRole + 1)
        if typ == "tutorial" and isinstance(data, dict):
            # 只匹配标题
            search_in = data.get("title", "").lower()
        else:
            search_in = item.text().lower()
        return self._filter_text in search_in


class TitleBarResizeFilter(QObject):
    """监视标题栏尺寸变化，将搜索框居中"""

    def __init__(self, search_edit, title_bar):
        super().__init__()
        self.search_edit = search_edit
        self.title_bar = title_bar
        # 初始居中一次
        self._center()

    def _center(self):
        if self.search_edit and self.title_bar:
            w = self.search_edit.width()
            h = self.search_edit.height()
            x = (self.title_bar.width() - w) // 2
            y = (self.title_bar.height() - h) // 2
            self.search_edit.setGeometry(x, y, w, h)
            self.search_edit.show()  # 确保可见
            self.search_edit.raise_()

    def eventFilter(self, obj, event):
        if obj is self.title_bar and event.type() == QEvent.Resize:
            self._center()
        return False


@dataclass
class FlowLayout(QLayout):
    def __init__(self, parent=None, margin=0, spacing=-1):
        super().__init__(parent)
        self._items = []
        self._hspacing = spacing
        self._vspacing = spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._doLayout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._doLayout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margin = self.contentsMargins()
        size += QSize(margin.left() + margin.right(), margin.top() + margin.bottom())
        return size

    def _doLayout(self, rect, testOnly):
        x = rect.x()
        y = rect.y()
        line_height = 0
        # QLayout.spacing() 在某些 Qt 版本/环境下可能不可用，使用 -1 时回退到 widget style 默认间距
        if self._hspacing >= 0:
            spacing = self._hspacing
        else:
            spacing = -1  # 将在循环中通过 style.layoutSpacing 获取

        for item in self._items:
            style = item.widget().style()
            layout_spacing = style.layoutSpacing(
                QSizePolicy.ControlType.PushButton,
                QSizePolicy.ControlType.PushButton,
                Qt.Orientation.Horizontal,
            )
            space = spacing if spacing >= 0 else layout_spacing

            next_x = x + item.sizeHint().width() + space
            if next_x - space > rect.right() and line_height > 0:
                x = rect.x()
                y = y + line_height + self._vspacing
                next_x = x + item.sizeHint().width() + space
                line_height = 0

            if not testOnly:
                item.setGeometry(QRect(QPoint(x, y), item.sizeHint()))

            x = next_x
            line_height = max(line_height, item.sizeHint().height())

        return y + line_height - rect.y()


@dataclass
class ConversionTask:
    """转换任务数据模型"""

    format_name: str
    input_file: Path
    output_file: Path
    parameters: Dict[str, Any] = field(default_factory=dict)
    status: str = "pending"
    is_checked: bool = field(default=True)
    total_duration: float = 0.0

    def get_display_name(self) -> str:
        return f"{self.input_file.name} → {self.output_file.name}"


# ========== FFmpeg 工作线程（已修复线程安全问题） ==========
class FFmpegWorker(QObject):
    output = Signal(str)
    finished = Signal(bool, str)
    progress = Signal(int, str)  # (百分比, 剩余时间)

    def __init__(self, ffmpeg_path: str, task: ConversionTask):
        super().__init__()
        self.ffmpeg_path = ffmpeg_path
        self.task = task
        self._is_running = True
        self._process: Optional[subprocess.Popen] = None

    def stop(self):
        self._is_running = False
        if self._process:
            self._process.terminate()

    @staticmethod
    def _get_duration(ffprobe_path: str, file_path: Path) -> float:
        try:
            cmd = [
                ffprobe_path,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(file_path),
            ]
            result = subprocess.run(cmd, capture_output=True, text=True)
            return float(result.stdout.strip())
        except:
            return 0.0

    @Slot()
    def run(self):
        if not self._is_running:
            self.finished.emit(False, "操作被取消")
            return

        input_file = str(self.task.input_file)
        output_file = str(self.task.output_file)
        params = self.task.parameters.copy()

        # 获取总时长以便计算进度
        ffprobe_path = (
            self.ffmpeg_path.replace("ffmpeg", "ffprobe")
            if "ffmpeg" in self.ffmpeg_path
            else "ffprobe"
        )
        total_duration = self._get_duration(ffprobe_path, self.task.input_file)

        # 已知的内部/非 ffmpeg 键（防御性过滤）
        _NON_FFMPEG_KEYS = {
            "scale_mode",
            "img_scale_mode",
            "img_width",
            "img_height",
            "img_size_same",
            "img_hflip",
            "img_vflip",
            "img_transpose",
        }

        # 构建命令
        cmd = [self.ffmpeg_path, "-i", input_file]

        # 解析参数，跳过 "same_as_source" 和非 ffmpeg 键
        extra_args = []
        for key, value in params.items():
            if value == "same_as_source":
                continue
            if key in _NON_FFMPEG_KEYS:
                continue
            if key.startswith("metadata:"):
                extra_args += ["-metadata", f"{key[9:]}={value}"]
            else:
                extra_args += [f"-{key}", str(value)]

        # 添加进度输出和覆盖
        cmd += extra_args
        cmd += ["-progress", "pipe:1", "-nostats", "-y", output_file]

        # 输出完整命令行，便于调试
        self.output.emit(f"[CMD] {' '.join(cmd)}")

        self._process = None
        try:
            self._process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,  # 分开捕获 stderr 以便输出日志
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW
                if platform.system() == "Win32"
                else 0,
            )

            # 记录开始时间，用于计算剩余时间
            start_time = datetime.now()

            # 用独立线程读取 stderr，避免缓冲区满导致死锁
            stderr_lines: List[str] = []

            def _read_stderr():
                if self._process and self._process.stderr:
                    for err_line in self._process.stderr:
                        stderr_lines.append(err_line.rstrip())

            stderr_thread = threading.Thread(target=_read_stderr, daemon=True)
            stderr_thread.start()

            time_pattern = re.compile(r"out_time=(\d+):(\d+):([0-9.]+)")
            line_count = 0
            for line in self._process.stdout:
                line_count += 1
                if not self._is_running:
                    self._process.terminate()
                    self._process.wait()
                    stderr_thread.join(timeout=2)
                    self.finished.emit(False, "操作被取消")
                    return

                line = line.strip()
                self.output.emit(line)

                match = time_pattern.search(line)
                if match and total_duration > 0:
                    h, m, s = match.groups()
                    elapsed = int(h) * 3600 + int(m) * 60 + float(s)
                    percent = min(int(elapsed / total_duration * 100), 100)

                    # 计算剩余时间
                    remaining_time = "--:--"
                    if percent > 0:
                        elapsed_time = (datetime.now() - start_time).total_seconds()
                        estimated_total = elapsed_time / (percent / 100.0)
                        remaining_seconds = max(0, estimated_total - elapsed_time)

                        hours = int(remaining_seconds // 3600)
                        minutes = int((remaining_seconds % 3600) // 60)
                        seconds = int(remaining_seconds % 60)

                        if hours > 0:
                            remaining_time = f"{hours}:{minutes:02d}:{seconds:02d}"
                        else:
                            remaining_time = f"{minutes}:{seconds:02d}"
                    self.progress.emit(percent, remaining_time)

            stderr_thread.join(timeout=2)  # 缩短超时，daemon线程无需等待过久
            return_code = self._process.wait()

            # 输出 ffmpeg stderr 日志（包含错误/警告信息）
            if stderr_lines:
                self.output.emit("[FFmpeg 日志] " + " | ".join(stderr_lines))

            if return_code != 0:
                error_detail = (
                    "\n".join(stderr_lines) if stderr_lines else "无详细错误输出"
                )
                logging.error(
                    "FFmpeg 转换失败，命令：%s\n错误详情：\n%s",
                    " ".join(cmd),
                    error_detail,
                )
                short_msg = "ffmpeg 执行失败"
                if stderr_lines:
                    last_lines = stderr_lines[-3:]
                    short_msg = " ".join(last_lines).strip()
                    if len(short_msg) > 200:
                        short_msg = short_msg[:200] + "..."
                self.finished.emit(False, short_msg)
            else:
                self.progress.emit(100, "")
                self.finished.emit(True, "转换成功完成")
        except Exception as e:
            self.finished.emit(False, str(e))
        finally:
            self._process = None


# ========== Pandoc 工作线程 ==========
class PandocWorker(QObject):
    """Pandoc 文档转换工作器"""

    finished = Signal(bool, str)
    progress = Signal(int)

    def __init__(self, pandoc_path: str, task: ConversionTask):
        super().__init__()
        self.pandoc_path = pandoc_path
        self.task = task
        self._is_running = True
        self._process: Optional[subprocess.Popen] = None

    def stop(self):
        self._is_running = False
        if self._process:
            self._process.terminate()

    @Slot()
    def run(self):
        if not self._is_running:
            self.finished.emit(False, "转换被取消")
            return

        # 检查 pandoc 路径有效性
        if not self.pandoc_path or not Path(self.pandoc_path).exists():
            self.finished.emit(
                False, f"Pandoc 可执行文件未找到: {self.pandoc_path or '(空)'}"
            )
            return

        input_path = self.task.input_file
        output_path = self.task.output_file

        # 如果是 PDF 转 DOCX，使用 pdf2docx 库
        if (
            input_path.suffix.lower() == ".pdf"
            and output_path.suffix.lower() == ".docx"
        ):
            try:
                from pdf2docx import Converter

                cv = Converter(str(input_path))
                cv.convert(str(output_path))
                cv.close()
                self.progress.emit(100)
                self.finished.emit(True, "转换成功完成")
                return
            except ImportError:
                self.finished.emit(False, "需要安装 pdf2docx 库：pip install pdf2docx")
                return
            except Exception as e:
                self.finished.emit(False, f"PDF 转换失败: {str(e)}")
                return

        # 其他情况使用 Pandoc
        command = [
            self.pandoc_path,
            str(input_path),
            "-o",
            str(output_path),
            "--standalone",
        ]
        # 可根据 task.parameters 添加额外参数

        try:
            self._process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            return_code = self._process.wait()
            if return_code != 0:
                error_msg = self._process.stderr.read().strip() or "Pandoc 执行错误"
                self.finished.emit(False, error_msg)
            else:
                self.progress.emit(100)
                self.finished.emit(True, "转换成功完成")
        except Exception as e:
            self.finished.emit(False, str(e))
        finally:
            self._process = None


# ========== 数据格式转换工作线程 ==========
class DataConvertWorker(QObject):
    """JSON/YAML/TOML/INI/XML 互转工作器"""

    finished = Signal(bool, str)
    progress = Signal(int)

    def __init__(self, task: "ConversionTask"):
        super().__init__()
        self.task = task
        self._is_running = True

    def stop(self):
        self._is_running = False

    @Slot()
    def run(self):
        if not self._is_running:
            self.finished.emit(False, "转换被取消")
            return

        input_file = self.task.input_file
        output_file = self.task.output_file
        output_fmt = self.task.format_name
        input_fmt = input_file.suffix.lstrip(".").lower()

        try:
            data = self._read_file(input_file, input_fmt)
            self.progress.emit(50)
            self._write_file(data, output_file, output_fmt)
            self.progress.emit(100)
            self.finished.emit(True, "转换成功完成")
        except Exception as e:
            self.finished.emit(False, f"转换失败: {str(e)}")

    @staticmethod
    def _read_file(filepath: Path, fmt: str):
        import configparser

        import tomllib  # Python 3.11+
        import xmltodict
        import yaml

        with open(filepath, "r", encoding="utf-8") as f:
            if fmt == "json":
                return json.load(f)
            elif fmt in ("yaml", "yml"):
                return yaml.safe_load(f)
            elif fmt in ("ini", "cfg"):
                cp = configparser.ConfigParser()
                cp.read(filepath, encoding="utf-8")
                result = {}
                if cp.defaults():
                    result["DEFAULT"] = dict(cp.defaults())
                for section in cp.sections():
                    result[section] = dict(cp.items(section))
                return result
            elif fmt == "xml":
                return xmltodict.parse(f.read())
            elif fmt == "toml":
                pass  # tomllib 需要二进制模式，跳转到下方
            else:
                raise ValueError(f"不支持的输入格式: {fmt}")

        # TOML 需要二进制模式读取
        if fmt == "toml":
            with open(filepath, "rb") as fb:
                return tomllib.load(fb)

    @staticmethod
    def _write_file(data, filepath: Path, fmt: str):
        import configparser

        import tomli_w
        import xmltodict
        import yaml

        with open(filepath, "w", encoding="utf-8") as f:
            if fmt == "json":
                json.dump(data, f, indent=2, ensure_ascii=False)
            elif fmt in ("yaml", "yml"):
                yaml.dump(
                    data,
                    f,
                    allow_unicode=True,
                    default_flow_style=False,
                    sort_keys=False,
                )
            elif fmt == "toml":
                tomli_w.dump(data, f)
            elif fmt in ("ini", "cfg"):
                cp = configparser.ConfigParser()
                if isinstance(data, dict):
                    for section, items in data.items():
                        if isinstance(items, dict):
                            cp[section] = {}
                            for k, v in items.items():
                                cp[section][k] = str(v) if not isinstance(v, str) else v
                cp.write(f)
            elif fmt == "xml":
                f.write(xmltodict.unparse(data, pretty=True))
            else:
                raise ValueError(f"不支持的输出格式: {fmt}")


# ========== 7-Zip 压缩/解压工作线程 ==========
class SevenZipWorker(QObject):
    """7-Zip 压缩/解压工作器"""

    finished = Signal(bool, str)
    progress = Signal(int)

    def __init__(self, seven_zip_path: str, task: ConversionTask):
        super().__init__()
        self.seven_zip_path = seven_zip_path
        self.task = task
        self._is_running = True
        self._process: Optional[subprocess.Popen] = None

    def stop(self):
        self._is_running = False
        if self._process:
            self._process.terminate()

    @Slot()
    def run(self):
        if not self._is_running:
            self.finished.emit(False, "操作被取消")
            return

        input_path = str(self.task.input_file)
        output_path = str(self.task.output_file)
        op = self.task.parameters.get("operation", "a")

        try:
            if op == "a":
                # 压缩操作: 7z a <archive> <files>
                cmd = [self.seven_zip_path, "a", output_path, input_path]
                # 根据输出格式添加额外参数
                fmt = self.task.format_name
                if fmt == "zip":
                    cmd.insert(2, "-tzip")
                elif fmt == "7z":
                    cmd.insert(2, "-t7z")
                elif fmt == "tar":
                    cmd.insert(2, "-ttar")
                elif fmt == "gz" or fmt == "gzip":
                    cmd.insert(2, "-tgzip")
                elif fmt == "bzip2":
                    cmd.insert(2, "-tbzip2")
                elif fmt == "xz":
                    cmd.insert(2, "-txz")
            else:
                # 解压操作: 7z x <archive> -o<output_dir>
                out_dir = str(self.task.output_file.parent)
                cmd = [self.seven_zip_path, "x", input_path, f"-o{out_dir}", "-y"]

            self._process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW
                if platform.system() == "Windows"
                else 0,
            )

            return_code = self._process.wait()
            if return_code != 0:
                error_msg = self._process.stderr.read().strip() or "7-Zip 执行错误"
                self.finished.emit(False, error_msg)
            else:
                self.progress.emit(100)
                self.finished.emit(True, "操作成功完成")
        except FileNotFoundError:
            self.finished.emit(False, f"找不到 7-Zip 可执行文件: {self.seven_zip_path}")
        except Exception as e:
            self.finished.emit(False, str(e))
        finally:
            self._process = None


# ========== 格式卡片组件 ==========
class FormatCard(CardWidget):
    clicked = Signal(str)

    def __init__(
        self,
        format_name: str,
        icon: Optional[FluentFontIconBase] = None,
        icon_path: str = None,
        parent=None,
    ):
        super().__init__(parent)
        self.format_name = format_name
        self.setFixedSize(100, 100)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        if icon_path and Path(icon_path).exists():
            # 使用 QLabel 显示自定义图标
            icon_label = QLabel(self)
            pixmap = QPixmap(icon_path).scaled(
                48, 48, Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
            icon_label.setPixmap(pixmap)
            icon_label.setFixedSize(48, 48)
            icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(icon_label, 0, Qt.AlignmentFlag.AlignCenter)
        else:
            icon_widget = IconWidget(icon or PhotoFontIcon("\ue7c3"), self)
            icon_widget.setFixedSize(48, 48)
            layout.addWidget(icon_widget, 0, Qt.AlignmentFlag.AlignCenter)

        label = BodyLabel(format_name, self)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(True)
        layout.addWidget(label)

    def mouseReleaseEvent(self, event):
        self.clicked.emit(self.format_name)


class PresetParameterDialog(MessageBoxBase):
    def __init__(self, preset_name: str, preset_info: dict, parent=None):
        super().__init__(parent)
        self.preset_name = preset_name
        self.display_name = preset_info["display"]
        self.params = preset_info["params"]
        self.output_format = preset_info.get("output_format", "mp4")
        self.output_mode = "source"
        self.custom_output_folder: Optional[Path] = None

        self.titleLabel = TitleLabel(f"预设 - {self.display_name}")
        self._init_ui()
        self.widget.setMinimumWidth(600)
        self.yesButton.setText("添加到队列")
        self.cancelButton.setText("取消")
        self.yesButton.setIcon(PhotoFontIcon("\ue710"))
        self._collected_tasks = []

    def _init_ui(self):
        # 清除默认内容
        while self.viewLayout.count():
            item = self.viewLayout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self.viewLayout.setContentsMargins(24, 24, 24, 24)
        self.viewLayout.setSpacing(16)
        self.viewLayout.addWidget(self.titleLabel)

        # 文件选择区域
        file_group = SettingCardGroup("选择媒体文件")
        file_card = CardWidget()
        file_layout = QVBoxLayout(file_card)
        file_layout.setContentsMargins(16, 16, 16, 16)
        file_layout.setSpacing(12)

        self._drag_widget = DragDropFileWidget(
            browse_text="浏览文件", filter_str="所有文件 (*)"
        )
        file_layout.addWidget(self._drag_widget)

        file_group.addSettingCard(file_card)
        self.viewLayout.addWidget(file_group)

        # 输出位置（极简一行，与 ParameterDialog 完全相同）
        output_widget = QWidget()
        output_layout = QHBoxLayout(output_widget)
        output_layout.setContentsMargins(0, 0, 0, 0)
        output_layout.setSpacing(8)

        output_label = BodyLabel("输出位置:")
        output_label.setFixedWidth(70)
        output_layout.addWidget(output_label)

        self.output_mode_combo = ComboBox()
        self.output_mode_combo.addItems(["源文件目录", "自定义文件夹"])
        self.output_mode_combo.currentIndexChanged.connect(self._on_output_mode_changed)
        output_layout.addWidget(self.output_mode_combo, 1)

        self.custom_folder_btn = PushButton("浏览")
        self.custom_folder_btn.setVisible(False)
        self.custom_folder_btn.clicked.connect(self._browse_output_folder)
        output_layout.addWidget(self.custom_folder_btn)

        self.viewLayout.addWidget(output_widget)

        # 自定义文件夹路径显示
        self.custom_folder_label = BodyLabel("未选择")
        self.custom_folder_label.setWordWrap(True)
        self.custom_folder_label.setVisible(False)
        self.viewLayout.addWidget(self.custom_folder_label)
        self._drag_widget.files_changed.connect(
            lambda: print(
                f"[DEBUG] 预设对话框文件列表变化，当前文件数 = {len(self._drag_widget.files())}"
            )
        )
        self.viewLayout.addStretch()
        print(
            f"[DEBUG] 预设对话框初始化完成，_drag_widget 地址: {id(self._drag_widget)}"
        )

    def _on_output_mode_changed(self, idx):
        self.output_mode = "source" if idx == 0 else "custom"
        is_custom = idx == 1
        self.custom_folder_btn.setVisible(is_custom)
        self.custom_folder_label.setVisible(is_custom)
        if not is_custom:
            self.custom_folder_label.setText("未选择")
            self.custom_output_folder = None

    def _browse_output_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择输出文件夹")
        if folder:
            self.custom_output_folder = Path(folder)
            self.custom_folder_label.setText(str(self.custom_output_folder))

    def accept(self):
        self._collect_tasks()
        super().accept()

    def _collect_tasks(self):
        files = self._drag_widget.files() if self._drag_widget else []
        if not files:
            self._collected_tasks = []
            return
        # 以下逻辑与原来 get_tasks 生成任务部分完全相同
        tasks = []
        for f in files:
            out_dir = (
                f.parent
                if self.output_mode == "source"
                else (self.custom_output_folder or Path.cwd())
            )
            ext = self.output_format
            out_file = out_dir / f"{f.stem}.{ext}"
            tasks.append(
                ConversionTask(
                    format_name=self.output_format,
                    input_file=f,
                    output_file=out_file,
                    parameters=self.params.copy(),
                )
            )
        self._collected_tasks = tasks

    def get_tasks(self) -> List[ConversionTask]:
        return self._collected_tasks
        files = self._drag_widget.files()
        print(f"[DEBUG] get_tasks 调用，_drag_widget.files() = {files}")
        if not files:
            print("[WARNING] 文件列表为空！")
            return []
        tasks = []
        for f in files:
            out_dir = (
                f.parent
                if self.output_mode == "source"
                else (self.custom_output_folder or Path.cwd())
            )
            ext = self.output_format
            out_file = out_dir / f"{f.stem}.{ext}"
            tasks.append(
                ConversionTask(
                    format_name=self.output_format,
                    input_file=f,
                    output_file=out_file,
                    parameters=self.params.copy(),
                )
            )
        return tasks


# ========== 参数配置对话框（完全 QFluentWidgets 风格） ==========

# ── 编码器智能映射 ────────────────────────────────────────────
# 键为输出格式名，值为 (推荐编码器, [兼容编码器列表])
_AUDIO_CODEC_MAP = {
    "mp3": ("libmp3lame", ["libmp3lame"]),
    "wav": ("pcm_s16le", ["pcm_s16le", "pcm_s24le", "pcm_f32le"]),
    "aac": ("aac", ["aac", "libfdk_aac"]),
    "m4a": ("aac", ["aac", "libfdk_aac", "alac"]),
    "flac": ("flac", ["flac"]),
    "ogg": ("libvorbis", ["libvorbis", "libopus"]),
    "opus": ("libopus", ["libopus"]),
    "mp2": ("mp2", ["mp2"]),
    "ac3": ("ac3", ["ac3", "eac3"]),
    "dts": ("dca", ["dca"]),
    "amr": ("libopencore_amrnb", ["libopencore_amrnb", "libvo_amrwbenc"]),
    "wma": ("wmav2", ["wmav2"]),
}

_VIDEO_CODEC_MAP = {
    "mp4": ("libx264", ["libx264", "libx265", "mpeg4"]),
    "mkv": ("libx264", ["libx264", "libx265", "libvpx-vp9", "libaom-av1", "mpeg4"]),
    "webm": ("libvpx-vp9", ["libvpx-vp9", "libaom-av1"]),
    "avi": ("mpeg4", ["mpeg4", "libx264"]),
    "mov": ("libx264", ["libx264", "libx265", "mpeg4"]),
    "flv": ("libx264", ["libx264"]),
    "wmv": ("wmav2", ["wmav2"]),
    "m4v": ("libx264", ["libx264"]),
    "3gp": ("mpeg4", ["mpeg4", "libx264"]),
    "ogv": ("libtheora", ["libtheora"]),
    "ts": ("libx264", ["libx264", "libx265", "mpeg2video"]),
    "mpg": ("mpeg2video", ["mpeg2video", "mpeg4"]),
    "mpeg": ("mpeg2video", ["mpeg2video", "mpeg4"]),
    "h264": ("libx264", ["libx264"]),
    "h265": ("libx265", ["libx265"]),
}


class CompressParameterDialog(MessageBoxBase):
    """压缩/解压参数对话框"""

    def __init__(self, op: str, fmt: str, seven_zip_path: str, parent=None):
        super().__init__(parent)
        self.op = op  # "compress" 或 "extract"
        self.fmt = fmt  # "zip", "7z", "tar" 等 或 "*" 表示解压
        self.seven_zip_path = seven_zip_path
        self.output_mode = "source"
        self.custom_output_folder: Optional[Path] = None

        is_extract = op == "extract"
        title = "解压文件" if is_extract else f"压缩为 {fmt.upper()}"
        self.titleLabel = TitleLabel(title)
        self._init_ui(is_extract)
        self.widget.setMinimumWidth(600)
        self.yesButton.setText("添加到队列")
        self.cancelButton.setText("取消")
        self.yesButton.setIcon(PhotoFontIcon("\ue710"))

    def _init_ui(self, is_extract: bool):
        while self.viewLayout.count():
            item = self.viewLayout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self.viewLayout.setContentsMargins(24, 24, 24, 24)
        self.viewLayout.setSpacing(16)
        self.viewLayout.addWidget(self.titleLabel)

        # 文件选择区域
        file_group = SettingCardGroup("选择文件")
        file_card = CardWidget()
        file_layout = QVBoxLayout(file_card)
        file_layout.setContentsMargins(16, 16, 16, 16)
        file_layout.setSpacing(12)

        if is_extract:
            filter_str = "压缩文件 (*.zip *.7z *.tar *.gz *.bz2 *.xz);;所有文件 (*)"
        else:
            filter_str = "所有文件 (*)"
        self._drag_widget = DragDropFileWidget(
            browse_text="浏览文件", filter_str=filter_str
        )
        file_layout.addWidget(self._drag_widget)

        file_group.addSettingCard(file_card)
        self.viewLayout.addWidget(file_group)

        # 输出位置
        output_widget = QWidget()
        output_layout = QHBoxLayout(output_widget)
        output_layout.setContentsMargins(0, 0, 0, 0)
        output_layout.setSpacing(8)

        output_label = BodyLabel("输出位置:")
        output_label.setFixedWidth(70)
        output_layout.addWidget(output_label)

        self.output_mode_combo = ComboBox()
        self.output_mode_combo.addItems(["源文件目录", "自定义文件夹"])
        self.output_mode_combo.currentIndexChanged.connect(self._on_output_mode_changed)
        output_layout.addWidget(self.output_mode_combo, 1)

        self.custom_folder_btn = PushButton("浏览")
        self.custom_folder_btn.setVisible(False)
        self.custom_folder_btn.clicked.connect(self._browse_output_folder)
        output_layout.addWidget(self.custom_folder_btn)

        self.viewLayout.addWidget(output_widget)

        self.custom_folder_label = BodyLabel("未选择")
        self.custom_folder_label.setWordWrap(True)
        self.custom_folder_label.setVisible(False)
        self.viewLayout.addWidget(self.custom_folder_label)

        self.viewLayout.addStretch()

    def _on_output_mode_changed(self, idx):
        is_custom = idx == 1
        self.custom_folder_btn.setVisible(is_custom)
        self.custom_folder_label.setVisible(is_custom)
        if not is_custom:
            self.custom_folder_label.setText("未选择")

    def _browse_output_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择输出文件夹")
        if folder:
            self.custom_output_folder = Path(folder)
            self.custom_folder_label.setText(str(self.custom_output_folder))

    def get_tasks(self) -> List[ConversionTask]:
        files = self._drag_widget.files()
        if not files:
            return []
        tasks = []
        if self.op == "extract":
            for f in files:
                out_dir = (
                    f.parent
                    if self.output_mode_combo.currentIndex() == 0
                    else (self.custom_output_folder or Path.cwd())
                )
                tasks.append(
                    ConversionTask(
                        format_name="extract",
                        input_file=f,
                        output_file=out_dir / f"{f.stem}_extracted",
                        parameters={"operation": "x"},
                    )
                )
        else:
            ext = self.fmt
            for f in files:
                out_dir = (
                    f.parent
                    if self.output_mode_combo.currentIndex() == 0
                    else (self.custom_output_folder or Path.cwd())
                )
                tasks.append(
                    ConversionTask(
                        format_name=self.fmt,
                        input_file=f,
                        output_file=out_dir / f"{f.stem}.{ext}",
                        parameters={"operation": "a"},
                    )
                )
        return tasks


# ========== 参数配置对话框（完全 QFluentWidgets 风格） ==========


class ParameterDialog(MessageBoxBase):
    """使用 MessageBoxBase 构建的 Fluent 风格配置对话框"""

    def __init__(self, format_name: str, ffmpeg_path: str, parent=None):
        super().__init__(parent)
        self.category = get_format_category(format_name)
        self.format_name = format_name
        self.ffmpeg_path = ffmpeg_path
        self.parameters: Dict[str, Any] = {}
        self.output_mode = "source"
        self.custom_output_folder: Optional[Path] = None

        self.titleLabel = TitleLabel(f"配置输出格式 - {format_name.upper()}")
        self.subtitleLabel = BodyLabel("设置输入文件、输出位置和编码参数")
        self.widget.setStyleSheet("""
            CardWidget {
                border: none;
                background-color: transparent;
            }
            SettingCardGroup {
                border: none;
                background-color: transparent;
            }
        """)
        self._init_ui()
        self.widget.setMinimumHeight(400)
        self.widget.setMinimumWidth(1000)
        self.yesButton.setText("添加到队列")
        self.cancelButton.setText("取消")
        self.yesButton.setIcon(PhotoFontIcon("\ue710"))

    def _init_ui(self):
        # 清空 viewLayout 原有内容
        while self.viewLayout.count():
            item = self.viewLayout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self.viewLayout.setContentsMargins(24, 24, 24, 24)
        self.viewLayout.setSpacing(16)

        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.subtitleLabel)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setStyleSheet("""
            QSplitter::handle {
                background-color: transparent;  /* 背景透明，与界面融合 */
            }
            QSplitter::handle:horizontal {
                width: 2px;                     /* 宽度仅为2px，极细的视觉分割 */
            }
            QSplitter::handle:vertical {
                height: 2px;
            }
            /* 鼠标悬停时，给予微弱的视觉反馈 */
            QSplitter::handle:hover {
                background-color: rgba(128, 128, 128, 0.3);
            }
        """)
        splitter.setChildrenCollapsible(False)

        # --- 左侧：输入文件 & 输出设置 (重构版) ---
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 12, 0)
        left_layout.setSpacing(16)

        # ===== 1. 输入文件卡片（占据大部分空间） =====
        input_card = CardWidget(self)
        input_card.setSizePolicy(
            QSizePolicy.Expanding, QSizePolicy.Expanding
        )  # 允许垂直扩展
        input_card_layout = QVBoxLayout(input_card)
        input_card_layout.setContentsMargins(16, 16, 16, 16)
        input_card_layout.setSpacing(12)

        self._drag_widget = DragDropFileWidget(
            browse_text="浏览文件",
            filter_str="所有文件 (*)",
            file_filter=self._preprocess_cursor_file,
        )
        self._drag_widget.files_changed.connect(self._update_param_pages)
        input_card_layout.addWidget(self._drag_widget)

        left_layout.addWidget(input_card, 3)  # 权重 3（输入区域占大头）

        # ===== 2. 输出位置（极简一行） =====
        output_widget = QWidget()
        output_layout = QHBoxLayout(output_widget)
        output_layout.setContentsMargins(0, 0, 0, 0)
        output_layout.setSpacing(8)

        output_label = BodyLabel("输出位置:")
        output_label.setFixedWidth(70)
        output_layout.addWidget(output_label)

        self.output_mode_combo = ComboBox()
        self.output_mode_combo.addItems(["源文件目录", "自定义文件夹"])
        self.output_mode_combo.currentIndexChanged.connect(self._on_output_mode_changed)
        output_layout.addWidget(self.output_mode_combo, 1)  # 占据剩余宽度

        self.custom_folder_btn = PushButton("浏览")
        self.custom_folder_btn.clicked.connect(self._browse_output_folder)
        self.custom_folder_btn.setVisible(False)  # 初始隐藏
        output_layout.addWidget(self.custom_folder_btn)

        left_layout.addWidget(output_widget, 0)  # 权重 0（固定高度，不拉伸）

        # ===== 3. 自定义文件夹路径显示（选中时显示） =====
        self.custom_folder_label = BodyLabel("未选择")
        self.custom_folder_label.setWordWrap(True)
        self.custom_folder_label.setVisible(False)
        left_layout.addWidget(self.custom_folder_label, 0)

        left_layout.addStretch(0)  # 不拉伸的弹簧，用于底部留白
        splitter.addWidget(left_widget)

        # --- 右侧：编码参数 ---
        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(12, 0, 0, 0)
        right_layout.setSpacing(12)
        self.param_pivot = Pivot()
        self.param_stacked = QStackedWidget()
        right_layout.addWidget(self.param_pivot)
        right_layout.addWidget(self.param_stacked, 1)
        # 初始化参数控件存储字典
        self.param_widgets: Dict[str, Tuple[QWidget, Optional[SwitchButton]]] = {}

        # 根据已添加的文件类型动态构建页面（初始无文件，先创建空页或默认页）
        self._update_param_pages()
        splitter.addWidget(right_widget)
        splitter.setSizes([400, 500])
        self.viewLayout.addWidget(splitter, 1)

    def _create_image_param_page(self, format_name: str = "") -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(16)

        scroll = SmoothScrollArea()
        scroll.setStyleSheet("border: none; background: transparent;")
        scroll.viewport().setStyleSheet("background: transparent;")
        scroll.setWidgetResizable(True)
        container = QWidget()
        container_layout = QVBoxLayout(container)
        container_layout.setSpacing(12)

        # 尺寸组
        group_size = SettingCardGroup("图像尺寸", container)
        card_size = CardWidget()
        size_layout = QVBoxLayout(card_size)
        size_layout.setContentsMargins(16, 16, 16, 16)
        size_layout.setSpacing(12)

        # 与源相同开关
        self.img_size_same = SwitchButton()
        self.img_size_same.setOnText("与源相同")
        self.img_size_same.setOffText("自定义")
        self.img_size_same.setChecked(True)

        # 自定义尺寸控件（初始隐藏）
        self.img_width_spin = SpinBox()
        self.img_width_spin.setRange(1, 7680)
        self.img_width_spin.setValue(1920)
        self.img_height_spin = SpinBox()
        self.img_height_spin.setRange(1, 4320)
        self.img_height_spin.setValue(1080)
        self.img_scale_mode_combo = ComboBox()
        self.img_scale_mode_combo.addItems(["固定像素", "固定宽度", "固定高度"])
        self.img_scale_mode_combo.setCurrentIndex(0)

        # 信号连接
        def on_img_custom_changed(checked):
            custom = not checked
            self.img_scale_mode_combo.setVisible(custom)
            self.img_width_spin.setVisible(custom)
            self.img_height_spin.setVisible(custom)
            if custom:
                self._on_img_scale_changed(self.img_scale_mode_combo.currentIndex())
            else:
                self.img_width_spin.setEnabled(False)
                self.img_height_spin.setEnabled(False)

        def on_img_scale_changed(idx):
            if idx == 0:  # 固定像素
                self.img_width_spin.setEnabled(True)
                self.img_height_spin.setEnabled(True)
            elif idx == 1:  # 固定宽度
                self.img_width_spin.setEnabled(True)
                self.img_height_spin.setEnabled(False)
            else:  # 固定高度
                self.img_width_spin.setEnabled(False)
                self.img_height_spin.setEnabled(True)

        self.img_size_same.checkedChanged.connect(on_img_custom_changed)
        self.img_scale_mode_combo.currentIndexChanged.connect(on_img_scale_changed)

        # 初始状态：开关默认"与源相同"，隐藏自定义控件
        self.img_scale_mode_combo.setVisible(False)
        self.img_width_spin.setVisible(False)
        self.img_height_spin.setVisible(False)

        # 布局
        row1 = QHBoxLayout()
        row1.addWidget(BodyLabel("宽:"))
        row1.addWidget(self.img_width_spin)
        row1.addWidget(BodyLabel("高:"))
        row1.addWidget(self.img_height_spin)
        row1.addWidget(self.img_scale_mode_combo)
        row1.addWidget(self.img_size_same)
        row1.addStretch()
        self._add_row_to_card(size_layout, "输出尺寸", row1)

        group_size.addSettingCard(card_size)
        container_layout.addWidget(group_size)

        # 翻转/旋转组
        group_filter = SettingCardGroup("变换", container)
        card_filter = CardWidget()
        filter_layout = QVBoxLayout(card_filter)
        filter_layout.setContentsMargins(16, 16, 16, 16)
        filter_layout.setSpacing(12)

        self.img_hflip_switch = SwitchButton()
        self.img_hflip_switch.setOffText("正常")
        self.img_hflip_switch.setOnText("水平翻转")
        self._add_row_to_card(filter_layout, "水平翻转", self.img_hflip_switch)

        self.img_vflip_switch = SwitchButton()
        self.img_vflip_switch.setOffText("正常")
        self.img_vflip_switch.setOnText("垂直翻转")
        self._add_row_to_card(filter_layout, "垂直翻转", self.img_vflip_switch)

        self.img_transpose_combo = ComboBox()
        self.img_transpose_combo.addItems(["无", "顺时针90°", "逆时针90°", "180°"])
        self._add_row_to_card(filter_layout, "旋转", self.img_transpose_combo)

        group_filter.addSettingCard(card_filter)
        container_layout.addWidget(group_filter)

        # ---- 图像质量（仅对有损格式生效） ----
        group_quality = SettingCardGroup("图像质量", container)
        card_quality = CardWidget()
        quality_layout = QVBoxLayout(card_quality)
        quality_layout.setContentsMargins(16, 16, 16, 16)
        quality_layout.setSpacing(12)

        quality_row = QHBoxLayout()
        self.img_quality_spin = SpinBox()
        self.img_quality_spin.setRange(1, 31)
        self.img_quality_spin.setValue(5)
        quality_row.addWidget(self.img_quality_spin)
        quality_row.addWidget(BodyLabel("仅 JPEG/WebP 等有损格式生效"))
        quality_row.addStretch()
        quality_layout.addLayout(quality_row)

        group_quality.addSettingCard(card_quality)
        container_layout.addWidget(group_quality)
        # 根据输出格式禁用有损质量控件
        lossy_formats = {"jpg", "jpeg", "webp", "mjpeg", "avif", "heic"}
        img_fmt_lower = format_name.lower() if format_name else ""
        # 去除 _pipe 后缀以准确判断
        if img_fmt_lower.endswith("_pipe"):
            img_fmt_lower = img_fmt_lower[:-5]
        if img_fmt_lower not in lossy_formats:
            self.img_quality_spin.setEnabled(False)
        else:
            self.img_quality_spin.setEnabled(True)
        # ---- 动画设置（仅 GIF / APNG 可见） ----
        is_anim = format_name.lower() in ("gif", "apng") if format_name else False
        self.img_fps_spin = None
        self.img_colors_spin = None
        if is_anim:
            group_anim = SettingCardGroup("动画参数", container)
            card_anim = CardWidget()
            anim_layout = QVBoxLayout(card_anim)
            anim_layout.setContentsMargins(16, 16, 16, 16)
            anim_layout.setSpacing(12)

            fps_row = QHBoxLayout()
            self.img_fps_spin = SpinBox()
            self.img_fps_spin.setRange(1, 60)
            self.img_fps_spin.setValue(10)
            self.img_fps_spin.setSuffix(" fps")
            fps_row.addWidget(self.img_fps_spin)
            fps_row.addStretch()
            self._add_row_to_card(anim_layout, "帧率", fps_row)
            self.param_widgets["img_fps"] = (self.img_fps_spin, None)

            if format_name.lower() == "gif":
                color_row = QHBoxLayout()
                self.img_colors_spin = SpinBox()
                self.img_colors_spin.setRange(2, 256)
                self.img_colors_spin.setValue(256)
                self.img_colors_spin.setSuffix(" 色")
                color_row.addWidget(self.img_colors_spin)
                color_row.addStretch()
                self._add_row_to_card(anim_layout, "调色板颜色", color_row)
                self.param_widgets["img_colors"] = (self.img_colors_spin, None)

            group_anim.addSettingCard(card_anim)
            container_layout.addWidget(group_anim)

        container_layout.addStretch()
        scroll.setWidget(container)
        layout.addWidget(scroll)
        container.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        # 存储控件
        self.param_widgets["img_size_same"] = (self.img_size_same, None)
        self.param_widgets["img_scale_mode"] = (self.img_scale_mode_combo, None)
        self.param_widgets["img_width"] = (self.img_width_spin, None)
        self.param_widgets["img_height"] = (self.img_height_spin, None)
        self.param_widgets["img_hflip"] = (self.img_hflip_switch, None)
        self.param_widgets["img_vflip"] = (self.img_vflip_switch, None)
        self.param_widgets["img_transpose"] = (self.img_transpose_combo, None)
        self.param_widgets["img_quality"] = (self.img_quality_spin, None)
        # img_fps 和 img_colors 已在动画参数块内设置，避免重复
        if not is_anim:
            pass  # 非动画格式不需要这些键

        return page

    def _update_param_pages(self):
        """根据已添加的输入文件类型和输出格式类别，动态构建参数配置页"""
        # 保存当前参数值以便重建后恢复
        saved_values = self._collect_param_values()

        # 清空原有页面
        while self.param_stacked.count():
            widget = self.param_stacked.widget(0)
            self.param_stacked.removeWidget(widget)
            widget.deleteLater()
        self.param_pivot.clear()
        self.param_widgets.clear()

        # 分析已添加文件的类型
        input_files = self._drag_widget.files()
        has_video_input = any(self._is_video_file(f) for f in input_files)
        has_audio_input = any(self._is_audio_file(f) for f in input_files)

        # 根据输出格式类别决定是否需要显示相应页面（即使没有输入文件）
        output_is_video = self.category == "video"
        output_is_audio = self.category == "audio"
        output_is_image = self.category == "image"

        # 最终决定是否创建各页面 — 图片输出只看图片页
        if output_is_image:
            show_video_page = False
            show_audio_page = False
        else:
            show_video_page = has_video_input or output_is_video
            show_audio_page = (
                has_audio_input or has_video_input or output_is_video or output_is_audio
            )

        # 创建视频页
        if show_video_page:
            video_page = self._create_video_param_page(self.format_name)
            self.param_stacked.addWidget(video_page)
            self.param_pivot.addItem(
                routeKey="video_params",
                text="视频参数",
                onClick=lambda: self.param_stacked.setCurrentWidget(video_page),
            )

        # 创建音频页
        if show_audio_page:
            audio_page = self._create_audio_param_page(self.format_name)
            self.param_stacked.addWidget(audio_page)
            self.param_pivot.addItem(
                routeKey="audio_params",
                text="音频参数",
                onClick=lambda: self.param_stacked.setCurrentWidget(audio_page),
            )
        show_image_page = output_is_image  # 只要输出是图片就显示

        if show_image_page:
            image_page = self._create_image_param_page(self.format_name)
            self.param_stacked.addWidget(image_page)
            self.param_pivot.addItem(
                routeKey="image_params",
                text="图片参数",
                onClick=lambda: self.param_stacked.setCurrentWidget(image_page),
            )
        # 创建元数据页（总是显示）
        meta_page = self._create_metadata_param_page()
        self.param_stacked.addWidget(meta_page)
        self.param_pivot.addItem(
            routeKey="meta_params",
            text="元数据",
            onClick=lambda: self.param_stacked.setCurrentWidget(meta_page),
        )

        # 默认选中第一个
        if self.param_pivot.items:
            first_key = next(iter(self.param_pivot.items))
            self.param_pivot.setCurrentItem(self.param_pivot.items[first_key])
            self.param_stacked.setCurrentIndex(0)

        # 恢复之前保存的参数值
        self._restore_param_values(saved_values)

    def _collect_param_values(self) -> Dict[str, Any]:
        """收集当前所有参数控件的值"""
        values = {}
        for key, (widget, cb) in self.param_widgets.items():
            try:
                if isinstance(widget, SwitchButton):
                    values[key] = widget.isChecked()
                elif isinstance(widget, SpinBox):
                    values[key] = widget.value()
                elif isinstance(widget, ComboBox):
                    values[key] = widget.currentIndex()
                elif isinstance(widget, LineEdit):
                    values[key] = widget.text()
                elif isinstance(widget, tuple) and len(widget) == 2:
                    # 分辨率控件：(width_spin, height_spin)
                    w_val = widget[0].value() if widget[0] else None
                    h_val = widget[1].value() if widget[1] else None
                    values[key] = (w_val, h_val)
            except Exception:
                pass
        return values

    def _restore_param_values(self, saved: Dict[str, Any]):
        """恢复之前保存的参数控件值"""
        for key, value in saved.items():
            if key not in self.param_widgets:
                continue
            widget, cb = self.param_widgets[key]
            try:
                if isinstance(widget, SwitchButton):
                    widget.setChecked(value)
                elif isinstance(widget, SpinBox):
                    widget.setValue(value)
                elif isinstance(widget, ComboBox):
                    widget.setCurrentIndex(value)
                elif isinstance(widget, LineEdit):
                    widget.setText(value)
                elif isinstance(widget, tuple) and len(widget) == 2:
                    if widget[0] and value[0] is not None:
                        widget[0].setValue(value[0])
                    if widget[1] and value[1] is not None:
                        widget[1].setValue(value[1])
            except Exception:
                pass

    def _is_video_file(self, file_path: Path) -> bool:
        """简单判断是否为视频文件（可根据需要扩展）"""
        video_exts = {
            ".mp4",
            ".mkv",
            ".avi",
            ".mov",
            ".flv",
            ".webm",
            ".m4v",
            ".3gp",
            ".ogv",
            ".ts",
            ".m3u8",
            ".wmv",
            ".mpg",
            ".mpeg",
        }
        return file_path.suffix.lower() in video_exts

    def _is_audio_file(self, file_path: Path) -> bool:
        audio_exts = {
            ".mp3",
            ".aac",
            ".wav",
            ".flac",
            ".m4a",
            ".opus",
            ".ogg",
            ".ac3",
            ".wma",
            ".dts",
            ".m4b",
        }
        return file_path.suffix.lower() in audio_exts

    def _create_video_param_page(self, format_name: str = "") -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(16)

        scroll = SmoothScrollArea()
        scroll.setStyleSheet("border: none; background: transparent;")
        scroll.viewport().setStyleSheet("background: transparent;")
        scroll.setWidgetResizable(True)
        container = QWidget()
        container_layout = QVBoxLayout(container)
        container_layout.setSpacing(12)

        # ---- 视频编码器（根据输出格式智能选择）----
        fmt_key = format_name.lower() if format_name else ""
        if fmt_key in _VIDEO_CODEC_MAP:
            default_vcodec, compat_vcodecs = _VIDEO_CODEC_MAP[fmt_key]
        else:
            default_vcodec, compat_vcodecs = "libx264", ["libx264", "libx265", "mpeg4"]

        group_codec = SettingCardGroup("视频编码", container)
        card_codec = CardWidget()
        codec_card_layout = QVBoxLayout(card_codec)
        codec_card_layout.setContentsMargins(16, 16, 16, 16)
        codec_card_layout.setSpacing(8)
        card_codec.setMaximumHeight(64)
        vcodec_row = QHBoxLayout()
        self.video_codec_combo = ComboBox()
        self.video_codec_combo.addItems(compat_vcodecs)
        self.video_codec_combo.setCurrentText(default_vcodec)
        vcodec_row.addWidget(self.video_codec_combo)
        vcodec_row.addStretch()
        self._add_row_to_card(codec_card_layout, "编码器", vcodec_row)
        self.param_widgets["c:v"] = (self.video_codec_combo, None)
        group_codec.addSettingCard(card_codec)
        container_layout.addWidget(group_codec)

        # ---- 基础编码参数 ----
        group_basic = SettingCardGroup("基本编码", container)
        card_basic = CardWidget()
        card_layout = QVBoxLayout(card_basic)
        card_layout.setContentsMargins(16, 16, 16, 16)
        card_layout.setSpacing(12)

        # 视频比特率
        video_bitrate_layout = QHBoxLayout()
        self.video_bitrate_spin = SpinBox()
        self.video_bitrate_spin.setRange(128, 20000)
        self.video_bitrate_spin.setValue(2000)
        self.video_bitrate_spin.setSuffix(" kbps")
        self.video_bitrate_same = SwitchButton()
        self.video_bitrate_same.setOnText("与源相同")
        self.video_bitrate_same.setOffText("自定义")
        self.video_bitrate_same.setChecked(True)  # ← 改这里
        self.video_bitrate_spin.setDisabled(True)
        self.video_bitrate_same.checkedChanged.connect(
            lambda c: self.video_bitrate_spin.setDisabled(c)
        )
        video_bitrate_layout.addWidget(self.video_bitrate_spin)
        video_bitrate_layout.addWidget(self.video_bitrate_same)
        video_bitrate_layout.addStretch()
        self._add_row_to_card(card_layout, "视频比特率", video_bitrate_layout)
        self.param_widgets["b:v"] = (self.video_bitrate_spin, self.video_bitrate_same)

        # 帧率
        framerate_layout = QHBoxLayout()
        self.framerate_spin = SpinBox()
        self.framerate_spin.setRange(1, 120)
        self.framerate_spin.setValue(30)
        self.framerate_spin.setSuffix(" fps")
        self.framerate_same = SwitchButton()
        self.framerate_same.setOnText("与源相同")
        self.framerate_same.setOffText("自定义")
        self.framerate_same.setChecked(True)
        self.framerate_spin.setDisabled(True)
        self.framerate_same.checkedChanged.connect(
            lambda c: self.framerate_spin.setDisabled(c)
        )
        framerate_layout.addWidget(self.framerate_spin)
        framerate_layout.addWidget(self.framerate_same)
        framerate_layout.addStretch()
        self._add_row_to_card(card_layout, "帧率", framerate_layout)
        self.param_widgets["r"] = (self.framerate_spin, self.framerate_same)

        # 分辨率区域，在 _create_video_param_page 中替换原有 resolution_layout 代码块

        resolution_layout = QHBoxLayout()
        self.width_spin = SpinBox()
        self.width_spin.setRange(1, 7680)
        self.width_spin.setValue(1920)
        self.height_spin = SpinBox()
        self.height_spin.setRange(1, 4320)
        self.height_spin.setValue(1080)

        self.resolution_same = SwitchButton()
        self.resolution_same.setOnText("与源相同")
        self.resolution_same.setOffText("自定义")
        self.resolution_same.setChecked(True)
        self.width_spin.setDisabled(True)
        self.height_spin.setDisabled(True)

        # 新增：自定义时的缩放模式
        self.scale_mode_combo = ComboBox()
        self.scale_mode_combo.addItems(["固定像素", "固定宽度", "固定高度"])
        self.scale_mode_combo.setCurrentIndex(0)
        self.scale_mode_combo.setVisible(False)  # 默认隐藏，当“自定义”开启时显示

        def on_resolution_custom_changed(checked):
            is_custom = not checked  # SwitchButton: checked=True 表示“与源相同”，所以自定义模式是 checked=False
            self.width_spin.setDisabled(not is_custom)
            self.height_spin.setDisabled(not is_custom)
            self.scale_mode_combo.setVisible(is_custom)
            if is_custom:
                # 根据当前缩放模式调整可用性
                on_scale_mode_changed(self.scale_mode_combo.currentIndex())
            else:
                self.width_spin.setDisabled(True)
                self.height_spin.setDisabled(True)

        def on_scale_mode_changed(index):
            if index == 0:  # 固定像素
                self.width_spin.setEnabled(True)
                self.height_spin.setEnabled(True)
            elif index == 1:  # 固定宽度
                self.width_spin.setEnabled(True)
                self.height_spin.setEnabled(False)
            else:  # 固定高度
                self.width_spin.setEnabled(False)
                self.height_spin.setEnabled(True)

        self.resolution_same.checkedChanged.connect(on_resolution_custom_changed)
        self.scale_mode_combo.currentIndexChanged.connect(on_scale_mode_changed)

        resolution_layout.addWidget(BodyLabel("宽:"))
        resolution_layout.addWidget(self.width_spin)
        resolution_layout.addWidget(BodyLabel("高:"))
        resolution_layout.addWidget(self.height_spin)
        resolution_layout.addWidget(self.scale_mode_combo)  # 插入下拉框
        resolution_layout.addWidget(self.resolution_same)
        resolution_layout.addStretch()

        self._add_row_to_card(card_layout, "分辨率", resolution_layout)

        # 存储控件，注意 key 不变，但我们需要根据缩放模式生成不同的 ffmpeg 参数
        self.param_widgets["s"] = (
            (self.width_spin, self.height_spin),
            self.resolution_same,
        )
        self.param_widgets["scale_mode"] = (self.scale_mode_combo, None)  # 额外存储

        # CRF
        crf_layout = QHBoxLayout()
        self.crf_spin = SpinBox()
        self.crf_spin.setRange(0, 51)
        self.crf_spin.setValue(23)
        crf_layout.addWidget(self.crf_spin)
        crf_layout.addWidget(BodyLabel("(0=最高, 51=最低)"))
        crf_layout.addStretch()
        self._add_row_to_card(card_layout, "CRF 质量", crf_layout)
        self.param_widgets["crf"] = (self.crf_spin, None)

        # 编码预设
        preset_layout = QHBoxLayout()
        self.preset_combo = ComboBox()
        self.preset_combo.addItems(
            [
                "ultrafast",
                "superfast",
                "veryfast",
                "faster",
                "fast",
                "medium",
                "slow",
                "slower",
                "veryslow",
            ]
        )
        self.preset_combo.setCurrentText("medium")
        preset_layout.addWidget(self.preset_combo)
        preset_layout.addStretch()
        self._add_row_to_card(card_layout, "编码预设", preset_layout)
        self.param_widgets["preset"] = (self.preset_combo, None)

        group_basic.addSettingCard(card_basic)
        container_layout.addWidget(group_basic)

        # ---- 变换/滤镜参数 ----
        group_filter = SettingCardGroup("视频滤镜", container)
        card_filter = CardWidget()
        card_filter.setFixedHeight(200)
        filter_layout = QVBoxLayout(card_filter)
        filter_layout.setContentsMargins(16, 16, 16, 16)
        filter_layout.setSpacing(12)

        # 水平翻转
        hflip_layout = QHBoxLayout()
        self.hflip_switch = SwitchButton()
        self.hflip_switch.setOffText("正常")
        self.hflip_switch.setOnText("水平翻转")
        hflip_layout.addWidget(self.hflip_switch)
        hflip_layout.addStretch()
        self._add_row_to_card(filter_layout, "水平翻转", hflip_layout)
        self.param_widgets["hflip"] = (self.hflip_switch, None)

        # 垂直翻转
        vflip_layout = QHBoxLayout()
        self.vflip_switch = SwitchButton()
        self.vflip_switch.setOffText("正常")
        self.vflip_switch.setOnText("垂直翻转")
        vflip_layout.addWidget(self.vflip_switch)
        vflip_layout.addStretch()
        self._add_row_to_card(filter_layout, "垂直翻转", vflip_layout)
        self.param_widgets["vflip"] = (self.vflip_switch, None)

        # 旋转/转置
        transpose_layout = QHBoxLayout()
        self.transpose_combo = ComboBox()
        self.transpose_combo.addItems(["无", "顺时针90°", "逆时针90°", "180°"])
        transpose_layout.addWidget(self.transpose_combo)
        transpose_layout.addStretch()
        self._add_row_to_card(filter_layout, "旋转", transpose_layout)
        self.param_widgets["transpose"] = (self.transpose_combo, None)

        group_filter.addSettingCard(card_filter)
        container_layout.addWidget(group_filter)

        # ---- 时间裁剪 ----
        group_trim = SettingCardGroup("时间裁剪", container)
        card_trim = CardWidget()
        card_trim.setFixedHeight(200)
        trim_layout = QVBoxLayout(card_trim)
        trim_layout.setContentsMargins(16, 16, 16, 16)
        trim_layout.setSpacing(12)

        # 开始时间
        start_layout = QHBoxLayout()
        self.start_time_picker = TimePicker()
        self.start_time_picker.setTime(QTime(0, 0, 0))
        start_layout.addWidget(BodyLabel("开始:"))
        start_layout.addWidget(self.start_time_picker)
        start_layout.addStretch()
        trim_layout.addLayout(start_layout)

        # 结束时间
        end_layout = QHBoxLayout()
        self.end_time_picker = TimePicker()
        self.end_time_picker.setTime(QTime(0, 0, 0))
        end_layout.addWidget(BodyLabel("结束:"))  # 原来写的是“开始:”，已修正
        end_layout.addWidget(self.end_time_picker)
        end_layout.addStretch()
        trim_layout.addLayout(end_layout)

        group_trim.addSettingCard(card_trim)  # 这行之前漏掉了
        container_layout.addWidget(group_trim)

        # 存储裁剪控件
        self.param_widgets["ss"] = (self.start_time_picker, None)
        self.param_widgets["to"] = (self.end_time_picker, None)

        container_layout.addStretch()
        scroll.setWidget(container)
        layout.addWidget(scroll)
        container.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        return page

    def _add_row_to_card(
        self, parent_layout: QVBoxLayout, label_text: str, widget_or_layout
    ):
        if isinstance(widget_or_layout, QLayout):
            row_layout = widget_or_layout
        else:
            # 单个控件，包装一个 QHBoxLayout
            row_layout = QHBoxLayout()
            row_layout.addWidget(widget_or_layout)
            row_layout.addStretch()

        row_widget = QWidget()
        row = QHBoxLayout(row_widget)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        label = BodyLabel(label_text)
        label.setFixedWidth(100)
        row.addWidget(label)
        row.addLayout(row_layout)  # 这里 row_layout 一定是 QLayout
        parent_layout.addWidget(row_widget)

    def _create_audio_param_page(self, format_name: str = "") -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(16)

        scroll = SmoothScrollArea()
        scroll.setStyleSheet("border: none; background: transparent;")
        scroll.viewport().setStyleSheet("background: transparent;")
        scroll.setWidgetResizable(True)
        container = QWidget()
        container_layout = QVBoxLayout(container)
        container_layout.setSpacing(12)

        group = SettingCardGroup("音频编码", container)
        card = CardWidget()
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 16, 16, 16)
        card_layout.setSpacing(12)

        # 音频编码器 —— 根据输出格式智能选择
        fmt_key = format_name.lower() if format_name else ""
        if fmt_key in _AUDIO_CODEC_MAP:
            default_codec, compat_codecs = _AUDIO_CODEC_MAP[fmt_key]
        else:
            default_codec, compat_codecs = (
                "aac",
                ["aac", "libmp3lame", "flac", "opus", "libvorbis", "pcm_s16le"],
            )

        codec_layout = QHBoxLayout()
        self.audio_codec_combo = ComboBox()
        self.audio_codec_combo.addItems(compat_codecs)
        self.audio_codec_combo.setCurrentText(default_codec)
        codec_layout.addWidget(self.audio_codec_combo)
        codec_layout.addStretch()
        self._add_row_to_card(card_layout, "编码器", codec_layout)
        self.param_widgets["c:a"] = (self.audio_codec_combo, None)

        # 音频比特率
        abitrate_layout = QHBoxLayout()
        self.audio_bitrate_spin = SpinBox()
        self.audio_bitrate_spin.setRange(32, 320)
        self.audio_bitrate_spin.setValue(128)
        self.audio_bitrate_spin.setSuffix(" kbps")
        self.audio_bitrate_same = SwitchButton()
        self.audio_bitrate_same.setOnText("与源相同")
        self.audio_bitrate_same.setOffText("自定义")
        self.audio_bitrate_same.setChecked(True)
        self.audio_bitrate_spin.setDisabled(True)
        self.audio_bitrate_same.checkedChanged.connect(
            lambda c: self.audio_bitrate_spin.setDisabled(c)
        )
        abitrate_layout.addWidget(self.audio_bitrate_spin)
        abitrate_layout.addWidget(self.audio_bitrate_same)
        abitrate_layout.addStretch()
        self._add_row_to_card(card_layout, "音频比特率", abitrate_layout)
        self.param_widgets["b:a"] = (self.audio_bitrate_spin, self.audio_bitrate_same)

        # 采样率
        samplerate_layout = QHBoxLayout()
        self.samplerate_combo = ComboBox()
        self.samplerate_combo.addItems(["44100", "48000", "96000", "192000"])
        self.samplerate_combo.setCurrentText("48000")
        self.samplerate_same = SwitchButton()
        self.samplerate_same.setOnText("与源相同")
        self.samplerate_same.setOffText("自定义")
        self.samplerate_same.setChecked(True)
        self.samplerate_combo.setDisabled(True)
        self.samplerate_same.checkedChanged.connect(
            lambda c: self.samplerate_combo.setDisabled(c)
        )
        samplerate_layout.addWidget(self.samplerate_combo)
        samplerate_layout.addWidget(BodyLabel("Hz"))
        samplerate_layout.addWidget(self.samplerate_same)
        samplerate_layout.addStretch()
        self._add_row_to_card(card_layout, "采样率", samplerate_layout)
        self.param_widgets["ar"] = (self.samplerate_combo, self.samplerate_same)

        # 声道
        channel_layout = QHBoxLayout()
        self.channel_combo = ComboBox()
        self.channel_combo.addItems(["与源相同", "单声道", "立体声"])
        channel_layout.addWidget(self.channel_combo)
        channel_layout.addStretch()
        self._add_row_to_card(card_layout, "声道", channel_layout)
        self.param_widgets["ac"] = (self.channel_combo, None)

        # 音量
        volume_layout = QHBoxLayout()
        self.volume_spin = SpinBox()
        self.volume_spin.setRange(0, 500)
        self.volume_spin.setValue(100)
        self.volume_spin.setSuffix(" %")
        volume_layout.addWidget(self.volume_spin)
        volume_layout.addWidget(BodyLabel("(100% = 原始音量)"))
        volume_layout.addStretch()
        self._add_row_to_card(card_layout, "音量", volume_layout)
        self.param_widgets["volume"] = (self.volume_spin, None)

        group.addSettingCard(card)
        container_layout.addWidget(group)
        container_layout.addStretch()

        scroll.setWidget(container)
        layout.addWidget(scroll)
        container.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        return page

    def _create_metadata_param_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(16)

        scroll = SmoothScrollArea()
        scroll.setStyleSheet("border: none; background: transparent;")
        scroll.viewport().setStyleSheet("background: transparent;")
        scroll.setWidgetResizable(True)
        container = QWidget()
        container_layout = QVBoxLayout(container)
        container_layout.setSpacing(12)

        group = SettingCardGroup("文件元数据", container)
        card = CardWidget()
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 16, 16, 16)
        card_layout.setSpacing(12)

        # 标题
        title_layout = QHBoxLayout()
        self.meta_title_edit = LineEdit()
        title_layout.addWidget(BodyLabel("标题:"))
        title_layout.addWidget(self.meta_title_edit)
        card_layout.addLayout(title_layout)

        # 作者
        author_layout = QHBoxLayout()
        self.meta_author_edit = LineEdit()
        author_layout.addWidget(BodyLabel("作者:"))
        author_layout.addWidget(self.meta_author_edit)
        card_layout.addLayout(author_layout)

        # 版权
        copyright_layout = QHBoxLayout()
        self.meta_copyright_edit = LineEdit()
        copyright_layout.addWidget(BodyLabel("版权:"))
        copyright_layout.addWidget(self.meta_copyright_edit)
        card_layout.addLayout(copyright_layout)

        # 注释
        comment_layout = QHBoxLayout()
        self.meta_comment_edit = LineEdit()
        comment_layout.addWidget(BodyLabel("注释:"))
        comment_layout.addWidget(self.meta_comment_edit)
        card_layout.addLayout(comment_layout)

        group.addSettingCard(card)
        container_layout.addWidget(group)
        container_layout.addStretch()

        scroll.setWidget(container)
        layout.addWidget(scroll)
        return page

    def _preprocess_cursor_file(self, file_path: Path) -> List[Path]:
        """将 .cur 或 .ani 文件转换为 PNG 临时文件，返回文件路径列表"""
        if not HAS_PIL:
            self._show_error(
                "缺少依赖", "请安装 Pillow 库以支持光标文件: pip install Pillow"
            )
            return [file_path]

        temp_dir = Path(tempfile.gettempdir()) / "superfactory_temp"
        temp_dir.mkdir(exist_ok=True)

        ext = file_path.suffix.lower()
        if ext == ".cur":
            try:
                img = Image.open(file_path)
                png_path = temp_dir / f"{file_path.stem}.png"
                img.save(png_path, "PNG")
                return [png_path]
            except Exception as e:
                InfoBar.error("CUR 转换失败", str(e), duration=3000, parent=self).show()
                return [file_path]
        elif ext == ".ani":
            # 动态导入 ani_file，避免启动时因兼容性问题崩溃
            try:
                from ani_file import Reader

                global HAS_ANI
                HAS_ANI = True
            except ImportError:
                self._show_error(
                    "缺少依赖",
                    "请安装 ani-file 库以支持 ANI 文件: pip install ani-file",
                )
                return [file_path]
            except AttributeError as e:
                # 尝试临时修复 Pillow 兼容性问题
                if "ANTIALIAS" in str(e):
                    import PIL.Image

                    if not hasattr(PIL.Image, "ANTIALIAS"):
                        PIL.Image.ANTIALIAS = PIL.Image.Resampling.LANCZOS
                    from ani_file import Reader

                    HAS_ANI = True
                else:
                    raise

            try:
                reader = Reader()
                with open(file_path, "rb") as f:
                    reader.read(f)
                frames = []
                for i, frame_data in enumerate(reader.frames):
                    img = Image.open(io.BytesIO(frame_data))
                    frame_path = temp_dir / f"{file_path.stem}_{i:03d}.png"
                    img.save(frame_path, "PNG")
                    frames.append(frame_path)
                return frames if frames else [file_path]
            except Exception as e:
                InfoBar.error("ANI 转换失败", str(e), duration=3000, parent=self).show()
                return [file_path]
        else:
            return [file_path]

    def _on_output_mode_changed(self, index: int):
        self.output_mode = "source" if index == 0 else "custom"
        is_custom = index == 1
        self.custom_folder_btn.setVisible(is_custom)
        self.custom_folder_label.setVisible(is_custom)
        if not is_custom:
            self.custom_folder_label.setText("未选择")
            self.custom_output_folder = None

    def _update_output_folder_visibility(self):
        visible = self.output_mode == "custom"
        self.custom_folder_label.setVisible(visible)
        self.custom_folder_btn.setVisible(visible)

    def _browse_output_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择输出文件夹")
        if folder:
            self.custom_output_folder = Path(folder)
            self.custom_folder_label.setText(str(self.custom_output_folder))

    # ---- 参数键分类（用于按输出格式过滤） ----
    _VIDEO_PARAM_KEYS = {
        "c:v",
        "b:v",
        "r",
        "s",
        "crf",
        "preset",
        "hflip",
        "vflip",
        "transpose",
        "ss",
        "to",
    }
    _AUDIO_PARAM_KEYS = {"c:a", "b:a", "ar", "ac", "volume"}
    _IMAGE_PARAM_KEYS = {
        "img_size_same",
        "img_quality",
        "img_fps",
        "img_colors",
        "img_hflip",
        "img_vflip",
        "img_transpose",
    }
    _INTERNAL_KEYS = {"scale_mode", "img_scale_mode", "img_width", "img_height"}

    def get_tasks(self) -> List[ConversionTask]:
        files = self._drag_widget.files()
        if not files:
            return []

        # 根据输出格式类别决定收集哪些参数
        include_video = self.category == "video"
        include_audio = self.category in ("video", "audio")
        include_image = self.category == "image"

        params = {}
        # 使用列表存储 vf/af 片段，最后再合并，避免覆盖问题
        vf_parts: List[str] = []
        af_parts: List[str] = []

        for key, (widget, cb) in self.param_widgets.items():
            # ---- 跳过内部 UI 键，它们不应该传给 ffmpeg ----
            if key in self._INTERNAL_KEYS:
                continue
            # ---- 按输出格式过滤 ----
            if key in self._VIDEO_PARAM_KEYS and not include_video:
                continue
            if key in self._AUDIO_PARAM_KEYS and not include_audio:
                continue
            if key in self._IMAGE_PARAM_KEYS and not include_image:
                continue

            if cb and cb.isChecked():
                params[key] = "same_as_source"
            else:
                if key == "s":  # 分辨率
                    width_spin, height_spin = widget
                    scale_mode = self.param_widgets["scale_mode"][0].currentIndex()
                    if scale_mode == 0:  # 固定像素
                        params["s"] = f"{width_spin.value()}x{height_spin.value()}"
                    elif scale_mode == 1:  # 固定宽度，等比缩放
                        vf_parts.append(f"scale={width_spin.value()}:-1")
                    else:  # 固定高度
                        vf_parts.append(f"scale=-1:{height_spin.value()}")
                elif key == "hflip" and isinstance(widget, SwitchButton):
                    if widget.isChecked():
                        vf_parts.append("hflip")
                elif key == "vflip" and isinstance(widget, SwitchButton):
                    if widget.isChecked():
                        vf_parts.append("vflip")
                elif key == "transpose":
                    idx = widget.currentIndex()
                    if idx == 1:
                        vf_parts.append("transpose=1")
                    elif idx == 2:
                        vf_parts.append("transpose=2")
                    elif idx == 3:
                        vf_parts.append("transpose=2,transpose=2")  # 180度
                elif key == "ss":  # start_time_picker
                    t = widget.time
                    if t != QTime(0, 0, 0):
                        params["ss"] = t.toString("hh:mm:ss")
                elif key == "to":  # end_time_picker
                    t = widget.time
                    if t != QTime(0, 0, 0):
                        params["to"] = t.toString("hh:mm:ss")
                elif key == "ac" and isinstance(widget, ComboBox):
                    sel = widget.currentText()
                    if sel == "单声道":
                        params["ac"] = "1"
                    elif sel == "立体声":
                        params["ac"] = "2"
                elif key == "volume" and isinstance(widget, SpinBox):
                    val = widget.value()
                    if val != 100:
                        af_parts.append(f"volume={val / 100.0}")
                elif key == "img_size_same":
                    if isinstance(widget, SwitchButton):
                        if widget.isChecked():
                            params["s"] = "same_as_source"
                        else:
                            scale_mode = self.img_scale_mode_combo.currentIndex()
                            w = self.img_width_spin.value()
                            h = self.img_height_spin.value()
                            if scale_mode == 0:
                                params["s"] = f"{w}x{h}"
                            elif scale_mode == 1:
                                vf_parts.append(f"scale={w}:-1")
                            else:
                                vf_parts.append(f"scale=-1:{h}")
                elif (
                    key == "img_hflip"
                    and isinstance(widget, SwitchButton)
                    and widget.isChecked()
                ):
                    vf_parts.append("hflip")
                elif (
                    key == "img_vflip"
                    and isinstance(widget, SwitchButton)
                    and widget.isChecked()
                ):
                    vf_parts.append("vflip")
                elif key == "img_transpose" and isinstance(widget, ComboBox):
                    idx = widget.currentIndex()
                    if idx == 1:
                        vf_parts.append("transpose=1")
                    elif idx == 2:
                        vf_parts.append("transpose=2")
                    elif idx == 3:
                        vf_parts.append("transpose=2,transpose=2")
                elif key.startswith("meta_"):
                    meta_key = key[5:]
                    if widget.text().strip():
                        params[f"metadata:{meta_key}"] = widget.text().strip()
                elif key == "img_quality" and isinstance(widget, SpinBox):
                    params["q:v"] = str(widget.value())
                elif key == "img_fps" and isinstance(widget, SpinBox):
                    vf_parts.append(f"fps={widget.value()}")
                elif key == "img_colors" and isinstance(widget, SpinBox):
                    pass  # 在下方 GIF 特殊处理中统一使用
                elif isinstance(widget, SpinBox):
                    val = str(widget.value())
                    if key in ("b:v", "b:a"):
                        val += "k"
                    params[key] = val
                elif isinstance(widget, ComboBox):
                    params[key] = widget.currentText()
                elif isinstance(widget, QLineEdit):
                    if widget.text().strip():
                        params[key] = widget.text().strip()

        # ---- 合并 vf 滤镜链 ----
        if vf_parts:
            params["vf"] = ",".join(vf_parts)

        # ---- 合并 af 滤镜链 ----
        if af_parts:
            params["af"] = ",".join(af_parts)

        # ---- GIF 调色板处理 ----
        if self.format_name.lower() == "gif" and "img_colors" in self.param_widgets:
            colors_widget, _ = self.param_widgets["img_colors"]
            if colors_widget and isinstance(colors_widget, SpinBox):
                n_colors = colors_widget.value()
                gif_chain = f"split[s0][s1];[s0]palettegen=max_colors={n_colors}[p];[s1][p]paletteuse=dither=bayer"
                if params.get("vf"):
                    params["vf"] = params["vf"] + "," + gif_chain
                else:
                    params["vf"] = gif_chain

        tasks = []
        for input_file in files:
            # 确定输出文件夹
            if self.output_mode == "source":
                output_folder = input_file.parent
            else:
                output_folder = self.custom_output_folder or Path.cwd()
            # 生成输出文件名
            output_file = output_folder / f"{input_file.stem}.{self.format_name}"
            # ... 输出路径处理保持不变 ...
            task = ConversionTask(
                format_name=self.format_name,
                input_file=input_file,
                output_file=output_file,
                parameters=params.copy(),
            )
            tasks.append(task)
        return tasks


# ========== 数据格式转换对话框 ==========
class DataConvertDialog(MessageBoxBase):
    """JSON / YAML / TOML / INI / XML 互转对话框"""

    OUTPUT_FORMATS = ["json", "yaml", "toml", "ini", "xml"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.output_fmt = "json"
        self.output_mode = "source"  # "source" 或 "custom"
        self.custom_output_folder: Optional[Path] = None

        # 检查必要的第三方库
        self._check_dependencies()

        self.titleLabel = TitleLabel("数据格式转换")
        self._init_ui()
        self.widget.setMinimumWidth(640)
        self.yesButton.setText("添加到队列")
        self.cancelButton.setText("取消")
        self.yesButton.setIcon(PhotoFontIcon("\ue710"))

    @staticmethod
    def _check_dependencies():
        """检查数据转换所需的第三方库，缺失时给出警告"""
        missing = []
        for lib in ["yaml", "tomli_w", "xmltodict"]:
            try:
                __import__(lib)
            except ImportError:
                missing.append(lib)
        if missing:
            InfoBar.warning(
                "缺少依赖库",
                f"部分格式转换需要: {', '.join(missing)}。请运行 pip install {' '.join(missing)}",
                duration=5000,
            ).show()

    def _init_ui(self):
        while self.viewLayout.count():
            item = self.viewLayout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self.viewLayout.setContentsMargins(24, 24, 24, 24)
        self.viewLayout.setSpacing(16)
        self.viewLayout.addWidget(self.titleLabel)

        # ==== 输入文件 ===#
        file_group = SettingCardGroup("选择数据文件")
        file_card = CardWidget()
        file_layout = QVBoxLayout(file_card)
        file_layout.setContentsMargins(16, 16, 16, 16)
        file_layout.setSpacing(12)

        self._drag_widget = DragDropFileWidget(
            browse_text="浏览文件",
            filter_str="数据文件 (*.json *.yaml *.yml *.toml *.ini *.cfg *.xml);;所有文件 (*)",
        )
        file_layout.addWidget(self._drag_widget)

        file_group.addSettingCard(file_card)
        self.viewLayout.addWidget(file_group)

        # ==== 输出格式 ===#
        fmt_widget = QWidget()
        fmt_layout = QHBoxLayout(fmt_widget)
        fmt_layout.setContentsMargins(0, 0, 0, 0)
        fmt_layout.setSpacing(8)

        fmt_layout.addWidget(BodyLabel("输出格式:"))
        self.fmt_combo = ComboBox()
        self.fmt_combo.addItems(self.OUTPUT_FORMATS)
        self.fmt_combo.setCurrentText("json")
        fmt_layout.addWidget(self.fmt_combo, 1)
        self.viewLayout.addWidget(fmt_widget)

        # ==== 输出位置 ===#
        output_widget = QWidget()
        output_layout = QHBoxLayout(output_widget)
        output_layout.setContentsMargins(0, 0, 0, 0)
        output_layout.setSpacing(8)

        output_label = BodyLabel("输出位置:")
        output_label.setFixedWidth(70)
        output_layout.addWidget(output_label)

        self.output_mode_combo = ComboBox()
        self.output_mode_combo.addItems(["源文件目录", "自定义文件夹"])
        self.output_mode_combo.currentIndexChanged.connect(self._on_output_mode_changed)
        output_layout.addWidget(self.output_mode_combo, 1)

        self.custom_folder_btn = PushButton("浏览")
        self.custom_folder_btn.setVisible(False)
        self.custom_folder_btn.clicked.connect(self._browse_output_folder)
        output_layout.addWidget(self.custom_folder_btn)

        self.viewLayout.addWidget(output_widget)

        self.custom_folder_label = BodyLabel("未选择")
        self.custom_folder_label.setWordWrap(True)
        self.custom_folder_label.setVisible(False)
        self.viewLayout.addWidget(self.custom_folder_label)

        self.viewLayout.addStretch()

    def _on_output_mode_changed(self, idx):
        is_custom = idx == 1
        self.custom_folder_btn.setVisible(is_custom)
        self.custom_folder_label.setVisible(is_custom)
        if not is_custom:
            self.custom_folder_label.setText("未选择")

    def _browse_output_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择输出文件夹")
        if folder:
            self.custom_output_folder = Path(folder)
            self.custom_folder_label.setText(str(self.custom_output_folder))

    def get_tasks(self) -> List[ConversionTask]:
        files = self._drag_widget.files()
        if not files:
            return []

        output_fmt = self.fmt_combo.currentText()
        tasks = []
        for f in files:
            out_dir = (
                f.parent
                if self.output_mode_combo.currentIndex() == 0
                else (self.custom_output_folder or Path.cwd())
            )
            out_file = out_dir / f"{f.stem}.{output_fmt}"
            tasks.append(
                ConversionTask(
                    format_name=output_fmt,
                    input_file=f,
                    output_file=out_file,
                )
            )
        return tasks


class WinTaskbarProgress:
    """Windows 任务栏进度条（使用 PySide6 的 QWinTaskbarButton）"""

    def __init__(self, window_id):
        self._button = None
        self._progress = None
        self._hwnd = int(window_id)

        if sys.platform != "win32":
            print("[Taskbar] Not Windows platform, skipping")
            return

        try:
            # 获取主窗口
            from PySide6.QtWidgets import QWidget
            from PySide6.QtWinExtras import QWinTaskbarButton, QWinTaskbarProgress

            window = QWidget.find(self._hwnd)

            if window:
                self._button = QWinTaskbarButton(window)
                self._button.setWindow(window)
                self._progress = self._button.progress()
                print(
                    f"[Taskbar] QWinTaskbarButton initialized successfully, hwnd={self._hwnd}"
                )
            else:
                print(f"[Taskbar] Could not find window with hwnd={self._hwnd}")

        except ImportError as e:
            print(f"[Taskbar] QWinExtras not available: {e}")
        except Exception as e:
            print(f"[Taskbar] Initialization failed: {e}")

    def set_state(self, flags):
        print(f"[Taskbar] set_state called, flags={flags}, _progress={self._progress}")
        if self._progress:
            try:
                # flags: 0=TBPF_NOPROGRESS, 2=TBPF_NORMAL, 3=TBPF_INDETERMINATE
                if flags == 0:
                    self._progress.hide()
                elif flags == 3:  # TBPF_INDETERMINATE
                    self._progress.setRange(0, 0)
                    self._progress.show()
                else:  # TBPF_NORMAL
                    self._progress.setRange(0, 100)
                    self._progress.show()
                print("[Taskbar] set_state succeeded")
            except Exception as e:
                print(f"[Taskbar] set_state error: {e}")

    def set_value(self, completed, total):
        print(
            f"[Taskbar] set_value called, completed={completed}, total={total}, _progress={self._progress}"
        )
        if self._progress:
            try:
                if total == 0:
                    # 不确定模式
                    self._progress.setRange(0, 0)
                else:
                    self._progress.setRange(0, total)
                    self._progress.setValue(completed)
                self._progress.show()
                print("[Taskbar] set_value succeeded")
            except Exception as e:
                print(f"[Taskbar] set_value error: {e}")

    def reset(self):
        print("[Taskbar] reset called")
        if self._progress:
            try:
                self._progress.hide()
                self._progress.reset()
                print("[Taskbar] reset succeeded")
            except Exception as e:
                print(f"[Taskbar] reset error: {e}")


# ========== 主窗口 ==========
class SuperFactoryWindow(FluentWindow):
    """超级工厂主窗口"""

    def __init__(self):
        super().__init__()
        global setting_data
        self.setWindowTitle("SuperFactory")
        # self.resize(1400, 900)

        self.ffmpeg_path = ffmpeg_support.find_ffmpeg()
        self.pandoc_path = ffmpeg_support.find_pandoc()
        self.seven_zip_path = ffmpeg_support.find_7z()
        # ヴァンパイア模式保存的路径优先
        if setting_data.get("vampire_ffmpeg"):
            vamp = setting_data["vampire_ffmpeg"]
            if Path(vamp).exists():
                self.ffmpeg_path = vamp
        if setting_data.get("vampire_pandoc"):
            vamp = setting_data["vampire_pandoc"]
            if Path(vamp).exists():
                self.pandoc_path = vamp
        if setting_data.get("vampire_7z"):
            vamp = setting_data["vampire_7z"]
            if Path(vamp).exists():
                self.seven_zip_path = vamp
        self.hw_encoders = {}
        if self.ffmpeg_path:
            try:
                self.hw_encoders = ffmpeg_support.detect_hardware_encoders(
                    self.ffmpeg_path
                )
                logging.info(f"检测到 {len(self.hw_encoders)} 个硬件编码器")
            except Exception as e:
                logging.warning(f"硬件编码器检测失败: {e}")
        self.formats: Dict[str, Dict[str, object]] = {}
        self.tasks: List[ConversionTask] = []
        self.current_conversions: Dict[int, Tuple[FFmpegWorker, QThread]] = {}
        self.task_counter = 0
        self.is_converting = False
        # 应用保存的主题
        theme_val = setting_data.get("global_theme", "auto")
        if theme_val == "light":
            setTheme(Theme.LIGHT)
        elif theme_val == "dark":
            setTheme(Theme.DARK)
        else:
            setTheme(Theme.AUTO)
        # 应用主题色（仅自定义模式）
        if setting_data.get("color_mode") == "custom":
            setThemeColor(setting_data.get("theme_color", "#0078d4"))
        self._filters_installed = False
        self._categorized_formats = {}
        self._init_navigation()
        self._load_formats()
        if sys.platform == "win32":
            self.taskbar_progress = WinTaskbarProgress(self.winId())
        else:
            self.taskbar_progress = None
        self.setAcceptDrops(True)
        self.search_edit = None
        self.search_completer = None

    def _center_search_edit(self):
        """将搜索框置于标题栏中央，考虑标题栏按钮占用的空间"""
        tb = self.titleBar
        if tb and self.search_edit:
            w = self.search_edit.width()
            h = self.search_edit.height()
            # 估算标题栏按钮区域宽度（最小/最大/关闭按钮约 140px）
            btn_reserved = 140
            # 可用宽度去掉两侧按钮区域
            avail_width = tb.width() - btn_reserved * 2
            x = btn_reserved + max(0, (avail_width - w) // 2)
            y = (tb.height() - h) // 2
            self.search_edit.setGeometry(x, y, w, h)

    def _has_active_parameter_dialog(self) -> bool:
        for w in QApplication.topLevelWidgets():
            if (
                isinstance(w, (ParameterDialog, CompressParameterDialog))
                and w.isVisible()
            ):
                return True
        return False

    def random_search_placeholder(self) -> str:
        placeholders = [
            "搜索格式或帮助...",
            "你今天在想什么呀？",
            "试试搜索 “新手教程”",
            "试试搜索 “PDF 转 Word”",
            "你好呀( •̀ ω •́ )✧",
            "有什么需要我帮忙的吗？",
        ]

        QTimer.singleShot(10000, self._update_search_placeholder)
        return random.choice(placeholders)

    def _update_search_placeholder(self):
        if self.search_edit:
            self.search_edit.setPlaceholderText(self.random_search_placeholder())

    def showEvent(self, event):
        super().showEvent(event)
        if not self._filters_installed:
            self._filters_installed = True
            # 创建搜索框
            self.search_edit = SearchLineEdit(self.titleBar)
            self.search_edit.setPlaceholderText(self.random_search_placeholder())
            self.search_edit.setClearButtonEnabled(True)
            self.search_edit.setFixedWidth(300)
            self.search_edit.setFixedHeight(36)

            # 创建 QStandardItemModel（源模型）
            self.search_model = QStandardItemModel()
            # 创建代理模型（用于扩展搜索到教程内容）
            self.search_proxy = SearchProxyModel(self)
            self.search_proxy.setSourceModel(self.search_model)

            # 创建补全器，使用代理模型
            self.search_completer = QCompleter(self)
            self.search_completer.setCaseSensitivity(Qt.CaseInsensitive)
            self.search_completer.setModel(self.search_proxy)
            self.search_completer.setCompletionMode(
                QCompleter.CompletionMode.UnfilteredPopupCompletion
            )
            self.search_edit.setCompleter(self.search_completer)

            # 填充数据
            self._build_search_data()

            # 连接信号
            self.search_edit.textChanged.connect(self._on_search_filter_changed)
            self.search_completer.activated[QModelIndex].connect(
                self._on_completer_index_activated
            )
            self.search_edit.show()
            self.search_edit.raise_()

            # 居中搜索框
            self.title_resize_filter = TitleBarResizeFilter(
                self.search_edit, self.titleBar
            )
            self.titleBar.installEventFilter(self.title_resize_filter)
            QTimer.singleShot(100, self._center_search_edit)

    def _on_search_filter_changed(self, text):
        if hasattr(self, "search_proxy"):
            self.search_proxy.setFilterText(text)

    def _build_search_data(self):
        if not self.search_model:
            return
        self.search_model.clear()
        # 添加格式项
        for cat, items in self._categorized_formats.items():
            for internal, display in items:
                item = QStandardItem(f"{display.upper()} ({cat})")
                item.setData("format", Qt.UserRole)  # 类型标记
                item.setData(internal, Qt.UserRole + 1)  # 内部格式名
                self.search_model.appendRow(item)

    def _on_completer_index_activated(self, idx: QModelIndex):
        if not idx.isValid():
            return
        # QCompleter 将我们设置的 proxy 模型包裹在自己的 completionModel 里
        # 直接尝试从 idx 取数据（可能是源模型或代理模型的索引）
        typ = idx.data(Qt.UserRole)
        data = idx.data(Qt.UserRole + 1)
        # 如果取不到，尝试通过 completionModel().mapToSource() 映射
        if not typ:
            completion_model = self.search_completer.completionModel()
            if completion_model:
                proxy_idx = completion_model.mapToSource(idx)
                typ = proxy_idx.data(Qt.UserRole)
                data = proxy_idx.data(Qt.UserRole + 1)
        if not typ:
            return
        if typ == "format":
            self._open_format_dialog(data)

    def _open_format_dialog(self, internal_name: str):
        """根据 internal_name 创建并显示非模态配置对话框"""
        if internal_name.startswith("preset:"):
            info = self.presets_data.get(internal_name)
            if info:
                dialog = PresetParameterDialog(internal_name, info, self)
                dialog.setAttribute(Qt.WA_DeleteOnClose)
                if dialog.exec():
                    tasks = dialog.get_tasks()
                    for task in tasks:
                        self._add_task_to_list(task)
                    self._sync_tasks_from_list()
            return
        if internal_name.startswith("compress:") or internal_name.startswith(
            "extract:"
        ):
            op, fmt = internal_name.split(":", 1)
            dialog = CompressParameterDialog(op, fmt, self.seven_zip_path, self)
        elif internal_name.startswith("data:"):
            dialog = DataConvertDialog(self)
        else:
            dialog = ParameterDialog(internal_name, self.ffmpeg_path, self)

        dialog.setAttribute(Qt.WA_DeleteOnClose)  # 关闭时自动清理
        if dialog.exec():  # 模态执行，内部拖拽照常工作
            tasks = dialog.get_tasks()
            for task in tasks:
                self._add_task_to_list(task)
            self._sync_tasks_from_list()
        return

    def _open_file_location(self, file_path: Path):
        """在资源管理器中打开文件所在目录并选中文件"""
        path = file_path.resolve()
        if not path.parent.exists():
            InfoBar.warning(
                "路径不存在", f"文件夹不存在: {path.parent}", duration=2000, parent=self
            ).show()
            return

        system = platform.system().lower()
        try:
            if system == "windows":
                subprocess.run(["explorer", "/select,", str(path)])
            elif system == "darwin":
                subprocess.run(["open", "-R", str(path)])
            else:  # Linux
                subprocess.run(["xdg-open", str(path.parent)])
        except Exception as e:
            InfoBar.error("打开失败", str(e), duration=2000, parent=self).show()

    def _open_file(self, file_path: Path):
        """使用系统默认程序打开文件"""
        if not file_path.exists():
            InfoBar.warning(
                "文件不存在", f"文件不存在: {file_path}", duration=2000, parent=self
            ).show()
            return

        system = platform.system().lower()
        try:
            if system == "windows":
                os.startfile(file_path)
            elif system == "darwin":
                subprocess.run(["open", str(file_path)])
            else:
                subprocess.run(["xdg-open", str(file_path)])
        except Exception as e:
            InfoBar.error("打开失败", str(e), duration=2000, parent=self).show()

    def _delete_task_item(self, item: QListWidgetItem):
        """从列表中删除指定任务项"""
        row = self.task_list.row(item)
        self.task_list.takeItem(row)
        self._sync_tasks_from_list()

    def _init_navigation(self):
        self.homeInterface = QWidget()
        self.homeInterface.setObjectName("homeInterface")
        self._build_home_ui()
        self.addSubInterface(
            self.homeInterface,
            PhotoFontIcon("\ue80f"),
            "首页",
            position=NavigationItemPosition.TOP,
        )

        self.settingsInterface = QWidget()
        self.settingsInterface.setObjectName("settingsInterface")
        self._build_settings_ui()
        self.addSubInterface(
            self.settingsInterface,
            PhotoFontIcon("\ue713"),
            "设置",
            position=NavigationItemPosition.BOTTOM,
        )
        self.vampireInterface = VampireInterface(self)
        self.vampireInterface.setObjectName("vampireInterface")
        self.addSubInterface(
            self.vampireInterface,
            PhotoFontIcon("\ue822"),
            "ヴァンパイア",
            position=NavigationItemPosition.TOP,
        )
        self.shellExtensionInterface = ShellExtensionInterface(self)
        self.shellExtensionInterface.setObjectName("shellExtensionInterface")
        self.addSubInterface(
            self.shellExtensionInterface,
            PhotoFontIcon("\ue8d3"),
            "右键菜单",
            position=NavigationItemPosition.TOP,
        )
        self.toolboxInterface = ToolboxInterface(self)
        self.toolboxInterface.setObjectName("toolboxInterface")
        self.addSubInterface(
            self.toolboxInterface,
            PhotoFontIcon("\uf133"),
            "工具箱",
            position=NavigationItemPosition.TOP,
        )
        qrouter.setDefaultRouteKey(self.stackedWidget, "homeInterface")

    def _show_task_context_menu(self, pos: QPoint):
        item = self.task_list.itemAt(pos)
        if not item:
            return

        task = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(task, ConversionTask):
            return

        menu = RoundMenu(parent=self)

        # 打开输出文件夹
        menu.addAction(
            FluentAction(
                PhotoFontIcon("\ue8da").icon(),
                "打开输出文件夹",
                triggered=lambda: self._open_file_location(task.output_file),
            )
        )
        # 如果输出文件存在，添加“打开输出文件”
        if task.output_file.exists():
            menu.addAction(
                FluentAction(
                    PhotoFontIcon("\ue8e5").icon(),
                    "打开输出文件",
                    triggered=lambda: self._open_file(task.output_file),
                )
            )
        menu.addSeparator()

        # 打开源文件位置及源文件
        menu.addAction(
            FluentAction(
                PhotoFontIcon("\ue8b7").icon(),
                "打开源文件位置",
                triggered=lambda: self._open_file_location(task.input_file),
            )
        )
        menu.addAction(
            FluentAction(
                PhotoFontIcon("\ue7c3").icon(),
                "打开源文件",
                triggered=lambda: self._open_file(task.input_file),
            )
        )
        menu.addSeparator()

        # 重新转换（仅对已完成/失败的任务显示）
        if task.status in ("completed", "failed"):
            menu.addAction(
                FluentAction(
                    PhotoFontIcon("\ue72c").icon(),
                    "重新转换",
                    triggered=lambda: item.setCheckState(Qt.CheckState.Checked),
                )
            )
        # 删除任务
        menu.addAction(
            FluentAction(
                PhotoFontIcon("\ue74d").icon(),
                "删除任务",
                triggered=lambda: self._delete_task_item(item),
            )
        )

        menu.exec(self.task_list.mapToGlobal(pos))

    def _build_home_ui(self):
        layout = QVBoxLayout(self.homeInterface)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        self.command_bar = CommandBar()
        self.command_bar.setIconSize(QSize(20, 20))
        self.command_bar.addAction(
            FluentAction(
                PhotoFontIcon("\ue768"), "开始", triggered=self._start_conversions
            )
        )
        # 找到开始按钮并添加 InfoBadge
        self.start_badge = None
        from PySide6.QtWidgets import QAbstractButton

        buttons = self.command_bar.findChildren(QAbstractButton)
        for btn in buttons:
            if btn.text() == "开始":
                self.start_badge = InfoBadge.info(
                    0,
                    parent=self.command_bar,
                    target=btn,
                    position=InfoBadgePosition.TOP_RIGHT,
                )
                if self.start_badge:
                    # 将 badge 置顶显示，防止被窗口边框挡住
                    self.start_badge.raise_()
                break
        self.command_bar.addAction(
            FluentAction(
                PhotoFontIcon("\ue71a"), "停止", triggered=self._stop_conversions
            )
        )
        self.command_bar.addSeparator()
        self.command_bar.addAction(
            FluentAction(
                PhotoFontIcon("\ue8b3"), "全选", triggered=self._select_all_tasks
            )
        )
        self.command_bar.addAction(
            FluentAction(
                PhotoFontIcon("\ue8e6"), "全不选", triggered=self._deselect_all_tasks
            )
        )
        self.command_bar.addAction(
            FluentAction(
                PhotoFontIcon("\ue738"),
                "删除已选",
                triggered=self._remove_selected_tasks,
            )
        )
        self.command_bar.addAction(
            FluentAction(
                PhotoFontIcon("\ue74d"), "清空队列", triggered=self._clear_queue
            )
        )
        self.command_bar.addSeparator()
        self.command_bar.addAction(
            FluentAction(
                PhotoFontIcon("\ue72c"), "刷新格式", triggered=self._load_formats
            )
        )
        # 确保所有按钮显示图标+文字
        if hasattr(self.command_bar, "setToolButtonStyle"):
            self.command_bar.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        else:
            from PySide6.QtWidgets import QAbstractButton

            for btn in self.command_bar.findChildren(QAbstractButton):
                if hasattr(btn, "setToolButtonStyle"):
                    btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.command_bar.updateGeometry()

        layout.addWidget(self.command_bar)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setStyleSheet("""
            QSplitter::handle {
                background-color: transparent;  /* 背景透明，与界面融合 */
            }
            QSplitter::handle:horizontal {
                width: 2px;                     /* 宽度仅为2px，极细的视觉分割 */
            }
            QSplitter::handle:vertical {
                height: 2px;
            }
            /* 鼠标悬停时，给予微弱的视觉反馈 */
            QSplitter::handle:hover {
                background-color: rgba(128, 128, 128, 0.3);
            }
        """)
        splitter.setChildrenCollapsible(False)

        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 8, 0)
        left_layout.setSpacing(8)

        self.pivot = Pivot()
        self.stacked = QStackedWidget()
        left_layout.addWidget(self.pivot)
        left_layout.addWidget(self.stacked, 1)
        # 使用索引而非 findChild 切换页面，避免重名 widget 导致错乱
        self.pivot.currentItemChanged.connect(lambda key: self._on_pivot_changed(key))
        splitter.addWidget(left_widget)

        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(8, 0, 0, 0)
        right_layout.setSpacing(8)

        right_layout.addWidget(SubtitleLabel("转换队列"))

        self.queue_counter = BodyLabel("0 个任务")
        right_layout.addWidget(self.queue_counter)

        self.global_progress = ProgressBar()
        self.global_progress.setVisible(False)
        right_layout.addWidget(self.global_progress)

        # 剩余时间显示标签
        self.remaining_time_label = BodyLabel("剩余时间: --:--")
        self.remaining_time_label.setVisible(False)
        right_layout.addWidget(self.remaining_time_label)

        self.task_list = ListWidget()
        self.task_list.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.task_list.itemChanged.connect(self._on_task_check_changed)
        self.task_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.task_list.customContextMenuRequested.connect(self._show_task_context_menu)
        right_layout.addWidget(self.task_list, 1)

        splitter.addWidget(right_widget)
        splitter.setSizes([300, 1100])

        layout.addWidget(splitter, 1)

    def _on_task_check_changed(self, item: QListWidgetItem):
        task = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(task, ConversionTask):
            task.is_checked = item.checkState() == Qt.CheckState.Checked
        self._update_queue_counter()

    def _on_pivot_changed(self, key: str):
        """通过 Pivot 的 routeKey 找到对应 stacked 页面索引并切换"""
        items = self.pivot.items
        for idx, route_key in enumerate(items.keys()):
            if route_key == key:
                self.stacked.setCurrentIndex(idx)
                return

    def _build_settings_ui(self):
        layout = QVBoxLayout(self.settingsInterface)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.settings_page = SettingsPage(self)
        layout.addWidget(self.settings_page)

    def _load_formats(self):
        if not self.ffmpeg_path:
            self._show_error("未找到 FFmpeg", "请安装 FFmpeg 并添加到 PATH")
            return

        try:
            self.formats = ffmpeg_support.query_formats(self.ffmpeg_path)
        except Exception as e:
            self._show_error("格式加载失败", str(e))
            return

        # 定义用户友好的扩展名映射
        display_name_map = {
            "matroska": "mkv",
            "mpegts": "ts",
            "hevc": "h265",
            "vvc": "h266",
            "mpeg1video": "m1v",
            "mpeg2video": "m2v",
            "h264": "h264",
            "aac": "aac",
            "mp3": "mp3",
            "flac": "flac",
            "opus": "opus",
            "ogg": "ogg",
            "wav": "wav",
            "jpeg_pipe": "jpg",
            "jpegls_pipe": "jls",
            "jpegxl_pipe": "jxl",
            "png_pipe": "png",
            "bmp_pipe": "bmp",
            "tiff_pipe": "tiff",
            "webp_pipe": "webp",
            "gif_pipe": "gif",
            "dpx_pipe": "dpx",
            "exr_pipe": "exr",
            "hdr_pipe": "hdr",
            "tga_pipe": "tga",
            "targa_pipe": "tga",
            "ico_pipe": "ico",
            "apng_pipe": "apng",
            "apng": "apng",
            "image2pipe": "jpg",
            "image2": "jpg",
            "jpeg": "jpg",
            "mjpeg": "jpg",
            "png": "png",
            "bmp": "bmp",
            "tiff": "tiff",
            "tga": "tga",
            "dpx": "dpx",
            "exr": "exr",
            "webp": "webp",
            "gif": "gif",
            "ico": "ico",
            "svg": "svg",  # 如果 ffmpeg 支持输出 svg
            "jpegls": "jls",
            "jpegxl": "jxl",
            # 管道映射已有部分，确保下面这些也有
            # 可根据需要继续补充
        }

        # 分类常用格式（扩展名形式）
        preferred_video_exts = {
            "mp4",
            "mkv",
            "avi",
            "mov",
            "flv",
            "webm",
            "m4v",
            "3gp",
            "ogv",
            "ts",
            "m3u8",
            "wmv",
            "mpg",
            "mpeg",
            "h264",
            "h265",
        }
        preferred_audio_exts = {
            "mp3",
            "aac",
            "wav",
            "flac",
            "m4a",
            "opus",
            "ogg",
            "ac3",
            "wma",
            "dts",
            "m4b",
        }
        preferred_image_exts = {
            "jpg",
            "jpeg",
            "png",
            "bmp",
            "gif",
            "apng",
            "webp",
            "tiff",
            "tif",
            "ico",
            "svg",
            "tga",
            "dpx",
            "exr",
            "jls",
            "jxl",
            "hdr",
        }
        preferred_sub_exts = {"srt", "ass", "ssa", "sub", "vtt", "lrc"}

        categorized = {"视频": [], "音频": [], "图片": [], "字幕": [], "其他": []}
        # 预设设备
        preset_items = [
            (
                "preset:mp4_cheap",
                "垃圾山寨MP4",
                {
                    "c:v": "amv",
                    "c:a": "adpcm_ima_amv",
                    "pix_fmt": "yuvj420p",
                    "ar": "22050",
                    "ac": "1",
                    "s": "320x240",
                    "r": "15",
                    "block_size": "1470",
                    "vstrict": "-1",
                },
                "mp4.png",
                "amv",
            ),
            (
                "preset:ipod_video",
                "iPod Video",
                {
                    "vcodec": "libx264",
                    "acodec": "aac",
                    "ar": "44100",
                    "ac": "2",
                    "s": "320x240",
                    "r": "30",
                    "crf": "23",
                },
                "ipod.png",
                "mp4",
            ),
            (
                "preset:wmp9",
                "WMP 9",
                {
                    "vcodec": "wmv2",
                    "acodec": "wmav2",
                    "ar": "44100",
                    "ac": "2",
                    "vf": "scale=-2:480",
                    "r": "30",
                    "b:v": "1500k",
                },
                "wmp9.png",
                "wmv",
            ),
            (
                "preset:old_phone",
                "老旧手机",
                {
                    "vcodec": "mpeg4",
                    "acodec": "libfaac",
                    "ar": "22050",
                    "ac": "1",
                    "s": "176x144",
                    "r": "15",
                    "b:v": "128k",
                },
                "nokia.png",
                "3gp",
            ),
            (
                "preset:dvd_pal",
                "DVD PAL",
                {
                    "vcodec": "mpeg2video",
                    "acodec": "ac3",
                    "ar": "48000",
                    "ac": "2",
                    "s": "720x576",
                    "r": "25",
                    "b:v": "6000k",
                },
                "dvd.png",
                "vob",
            ),
            (
                "preset:full_hd",
                "Full HD (MP4)",
                {
                    "vcodec": "libx264",
                    "acodec": "aac",
                    "ar": "44100",
                    "ac": "2",
                    "vf": "scale=-2:480",
                    "r": "30",
                    "crf": "23",
                },
                "fullhd.png",
                "mp4",
            ),
            (
                "preset:quickfix",
                "视频快速修复",
                {
                    "fflags": "+genpts",
                    "map": "0",
                    "vf": "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                    "c:v": "libx264",
                    "c:a": "aac",
                    "movflags": "+faststart",
                },
                "fix.png",
                "mp4",
            ),
        ]
        categorized["预设"] = [(item[0], item[1]) for item in preset_items]

        # 将预设详细信息保存到字典，供后续对话框使用
        if not hasattr(self, "presets_data"):
            self.presets_data = {}
        for name, display, params, icon_file, out_fmt in preset_items:
            self.presets_data[name] = {
                "display": display,
                "params": params,
                "icon": str(Path(__file__).parent / "assets" / icon_file),
                "output_format": out_fmt,
            }
        # 第一步：将 self.formats 中的输出格式分类
        for fmt, info in self.formats.items():
            if not info["output"]:
                continue
            if fmt.lower() in ["null", "data", "rawvideo"]:
                continue

            # 获取显示名称
            display = display_name_map.get(fmt, fmt.replace("_pipe", ""))
            # 判断分类
            cat = "其他"
            if display in preferred_video_exts or any(
                kw in fmt.lower() for kw in ["video", "mpeg", "h26", "vp", "av1"]
            ):
                cat = "视频"
            elif display in preferred_audio_exts or any(
                kw in fmt.lower()
                for kw in ["audio", "aac", "mp3", "opus", "flac", "vorbis"]
            ):
                cat = "音频"
            elif display in preferred_image_exts or any(
                kw in fmt.lower() for kw in ["image", "jpg", "png", "bmp", "gif"]
            ):
                cat = "图片"
            elif display in preferred_sub_exts or "sub" in fmt.lower():
                cat = "字幕"

            # 保存 (内部名, 显示名)
            categorized[cat].append((fmt, display))

        # 第二步：去重 —— 同一显示名称保留最佳内部格式
        # 优先保留不带 _pipe 后缀的版本，其次 image2 > jpeg > mjpeg 等
        _PREFERRED_FORMAT_PRIORITY = {
            "jpg": ["image2", "jpeg_pipe", "jpeg", "mjpeg"],
            "png": ["png", "png_pipe"],
            "bmp": ["bmp", "bmp_pipe"],
            "gif": ["gif", "gif_pipe"],
            "webp": ["webp", "webp_pipe"],
            "tiff": ["tiff", "tiff_pipe"],
            "tga": ["tga", "tga_pipe", "targa_pipe"],
            "dpx": ["dpx", "dpx_pipe"],
            "exr": ["exr", "exr_pipe"],
        }

        for cat in list(categorized.keys()):
            seen: Dict[str, Tuple[str, str]] = {}
            for fmt, display in categorized[cat]:
                if display not in seen:
                    seen[display] = (fmt, display)
                else:
                    # 按优先级选择更好的
                    priorities = _PREFERRED_FORMAT_PRIORITY.get(display, [])
                    old_fmt = seen[display][0]
                    old_rank = (
                        priorities.index(old_fmt) if old_fmt in priorities else 999
                    )
                    new_rank = priorities.index(fmt) if fmt in priorities else 999
                    if new_rank < old_rank:
                        seen[display] = (fmt, display)
            categorized[cat] = list(seen.values())

        # 第三步：对每个分类按常用顺序排序
        for cat in categorized:
            # 排序：优先显示 preferred 集合中的
            def sort_key(item):
                fmt, disp = item
                if cat == "视频":
                    return (0 if disp in preferred_video_exts else 1, disp)
                elif cat == "音频":
                    return (0 if disp in preferred_audio_exts else 1, disp)
                elif cat == "图片":
                    return (0 if disp in preferred_image_exts else 1, disp)
                elif cat == "字幕":
                    return (0 if disp in preferred_sub_exts else 1, disp)
                else:
                    return (1, disp)

            categorized[cat].sort(key=sort_key)

        # 额外补充通过 image2 编码器支持的常用图片格式
        # （某些 ffmpeg 构建不报告这些为独立输出格式，但实际支持）
        if "image2" in self.formats and self.formats["image2"].get("output"):
            _extra_image_fmts = [
                ("png", "png"),
                ("bmp", "bmp"),
                ("tiff", "tiff"),
                ("tga", "tga"),
                ("dpx", "dpx"),
                ("jpg", "jpg"),
                ("jpeg", "jpg"),
            ]
            _existing_displays = {d for _, d in categorized.get("图片", [])}
            for fmt, display in _extra_image_fmts:
                if display not in _existing_displays:
                    categorized.setdefault("图片", []).append((fmt, display))
                    _existing_displays.add(display)

        # 添加文档格式（如果 pandoc 可用）
        if self.pandoc_path:
            doc_formats = [
                ("pdf", "pdf"),
                ("docx", "docx"),
                ("html", "html"),
                ("epub", "epub"),
                ("odt", "odt"),
                ("markdown", "md"),
                ("plain", "txt"),
            ]
            categorized["文档"] = doc_formats
        if self.seven_zip_path:
            compress_items = [
                ("compress:zip", "ZIP"),
                ("compress:7z", "7z"),
                ("compress:tar", "TAR"),
                ("compress:gz", "GZIP"),
                ("compress:bzip2", "BZIP2"),
                ("compress:xz", "XZ"),
            ]
            extract_item = [("extract:*", "解压文件")]
            categorized["压缩"] = compress_items + extract_item
        # 添加数据格式转换
        data_formats = [
            ("data:json", "JSON"),
            ("data:yaml", "YAML"),
            ("data:toml", "TOML"),
            ("data:ini", "INI"),
            ("data:xml", "XML"),
        ]
        categorized["数据"] = data_formats
        # 重建界面
        self.stacked.blockSignals(True)
        for i in reversed(range(self.stacked.count())):
            widget = self.stacked.widget(i)
            self.stacked.removeWidget(widget)
            widget.deleteLater()
        self.pivot.clear()

        for cat_name in [
            "预设",
            "视频",
            "音频",
            "图片",
            "字幕",
            "文档",
            "压缩",
            "数据",
            "其他",
        ]:
            items = categorized.get(cat_name, [])
            if not items:
                continue
            page = self._create_format_page(items)
            self.stacked.addWidget(page)
            self.pivot.addItem(
                routeKey=page.objectName(), text=f"{cat_name} ({len(items)})"
            )

        self.stacked.blockSignals(False)
        if self.pivot.items:
            first_key = next(iter(self.pivot.items))
            self.pivot.setCurrentItem(self.pivot.items[first_key])
            self.stacked.setCurrentIndex(0)
        self._categorized_formats = categorized
        if self._filters_installed:
            self._build_search_data()

    def _create_format_page(self, format_items: List[Tuple[str, str]]) -> QWidget:
        """创建格式卡片页面，format_items 为 (internal_name, display_name) 列表"""
        page = QWidget()
        page.setObjectName(f"page_{self.stacked.count()}")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)

        scroll = SmoothScrollArea()
        scroll.setStyleSheet("border: none; background: transparent;")
        scroll.viewport().setStyleSheet("background: transparent;")
        scroll.setWidgetResizable(True)
        container = QWidget()
        flow_layout = FlowLayout(container, margin=12, spacing=12)
        container.setAttribute(Qt.WA_StyledBackground, True)
        container.setStyleSheet("background: transparent;")
        for internal_name, display_name in format_items:
            # 尝试获取预设图标
            icon_path = None
            if hasattr(self, "presets_data") and internal_name in self.presets_data:
                icon_path = self.presets_data[internal_name].get("icon")
            card = FormatCard(
                display_name, PhotoFontIcon("\ue7c3"), icon_path=icon_path
            )
            card.format_name = internal_name  # 保存原始格式名供转换使用
            card.clicked.connect(self._on_format_selected)
            flow_layout.addWidget(card)
        container.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        scroll.setWidget(container)
        layout.addWidget(scroll)
        return page

    def _on_search_text_changed(self, text: str):
        """根据搜索文本显示/隐藏格式卡片"""
        search = text.strip().lower()
        for i in range(self.stacked.count()):
            page = self.stacked.widget(i)
            container = page.findChild(QWidget, "cards_container")
            if container is None:
                continue
            for child in container.children():
                if isinstance(child, FormatCard):
                    card = child
                    match = (
                        search == ""
                        or search in card.format_name.lower()
                        or search in card.objectName().lower()
                    )
                    card.setVisible(match)

    def _on_format_selected(self, format_name: str):
        if format_name.startswith("compress:") or format_name.startswith("extract:"):
            # 提取操作类型和格式
            parts = format_name.split(":", 1)
            if len(parts) == 2:
                op, fmt = parts
                dialog = CompressParameterDialog(op, fmt, self.seven_zip_path, self)
                if dialog.exec():
                    tasks = dialog.get_tasks()
                    for task in tasks:
                        self._add_task_to_list(task)
                    self._sync_tasks_from_list()
        elif format_name.startswith("preset:"):
            print(f"[DEBUG] 进入预设分支, format_name={format_name}")
            if hasattr(self, "presets_data") and format_name in self.presets_data:
                dialog = PresetParameterDialog(
                    format_name, self.presets_data[format_name], self
                )
                dialog.setAttribute(Qt.WA_DeleteOnClose)
                result = dialog.exec()
                print(f"[DEBUG] 对话框执行结果: {result}")  # QDialog.Accepted = 1
                if result:
                    tasks = dialog.get_tasks()
                    print(f"[DEBUG] 获取到任务数: {len(tasks)}")
                    for task in tasks:
                        self._add_task_to_list(task)
                    self._sync_tasks_from_list()
        elif format_name.startswith("data:"):
            dialog = DataConvertDialog(self)
            dialog.setAttribute(Qt.WA_DeleteOnClose)
            if dialog.exec():
                tasks = dialog.get_tasks()
                for task in tasks:
                    self._add_task_to_list(task)
                self._sync_tasks_from_list()
        else:
            # 判断是否为文档格式（PDF/DOCX等），使用简化流程
            doc_formats = {"pdf", "docx", "html", "epub", "odt", "markdown", "plain"}
            real_format = self.sender().format_name
            if real_format.lower() in doc_formats:
                # 文档格式直接选择文件加入队列，无需参数配置
                files, _ = QFileDialog.getOpenFileNames(
                    self, f"选择要转换为 {real_format.upper()} 的文件"
                )
                if files:
                    for f in files:
                        input_path = Path(f)
                        output_path = input_path.with_suffix(f".{real_format}")
                        task = ConversionTask(
                            format_name=real_format,
                            input_file=input_path,
                            output_file=output_path,
                        )
                        self._add_task_to_list(task)
                    self._sync_tasks_from_list()
            else:
                dialog = ParameterDialog(real_format, self.ffmpeg_path, self)
                if dialog.exec():
                    tasks = dialog.get_tasks()
                    for task in tasks:
                        self._add_task_to_list(task)
                    self._sync_tasks_from_list()

    def _add_task_to_list(self, task: ConversionTask):
        print(
            f"[DEBUG] _add_task_to_list 被调用, task: {task.input_file.name} -> {task.output_file.name}"
        )
        base_display = f"[{task.format_name.upper()}] {task.input_file.name} → {task.output_file.name}"
        if task.parameters:
            params_str = ", ".join(f"{k}={v}" for k, v in task.parameters.items())
            base_display += f"\n参数: {params_str}"

        item = QListWidgetItem(base_display)
        item.setData(Qt.ItemDataRole.UserRole, task)
        item.setData(Qt.ItemDataRole.UserRole + 1, base_display)  # 保存原始文本
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked)
        self.task_list.addItem(item)

    def _sync_tasks_from_list(self):
        tasks = []
        for i in range(self.task_list.count()):
            item = self.task_list.item(i)
            if item:
                task = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(task, ConversionTask):
                    task.is_checked = item.checkState() == Qt.CheckState.Checked
                    tasks.append(task)
        self.tasks = tasks
        self._update_queue_counter()
        print(f"[DEBUG] 同步后任务总数: {len(self.tasks)}")

    def _update_queue_counter(self):
        total = len(self.tasks)
        checked = sum(1 for t in self.tasks if t.is_checked)
        print(f"[DEBUG] _update_queue_counter: 总任务数={total}, 已选中={checked}")
        self.queue_counter.setText(f"{total} 个任务 ({checked} 已选中)")
        # 更新开始按钮的 badge
        print(f"[DEBUG] _update_queue_counter: self.start_badge = {self.start_badge}")
        if self.start_badge:
            print(f"[DEBUG] _update_queue_counter: 设置 badge 数字为 {checked}")
            self.start_badge.setNum(checked)  # 使用 setNum 而不是 setNumber
            print("[DEBUG] _update_queue_counter: badge 数字设置完成")
        else:
            print("[WARNING] _update_queue_counter: self.start_badge 为 None，无法更新")

    def _select_all_tasks(self):
        for i in range(self.task_list.count()):
            self.task_list.item(i).setCheckState(Qt.CheckState.Checked)
        self._sync_tasks_from_list()

    def _deselect_all_tasks(self):
        for i in range(self.task_list.count()):
            self.task_list.item(i).setCheckState(Qt.CheckState.Unchecked)
        self._sync_tasks_from_list()

    def _remove_selected_tasks(self):
        for i in reversed(range(self.task_list.count())):
            if self.task_list.item(i).checkState() == Qt.CheckState.Checked:
                self.task_list.takeItem(i)
        self._sync_tasks_from_list()

    def _clear_queue(self):
        if self.task_list.count() > 0:
            reply = QMessageBox.question(self, "清空队列", "确认清空所有任务？")
            if reply == QMessageBox.StandardButton.Yes:
                self.task_list.clear()
                self._sync_tasks_from_list()

    def _start_conversions(self):
        print("[Conversion] ========== _start_conversions 被调用 ==========")

        checked = [t for t in self.tasks if t.is_checked]
        print(f"[Conversion] 已选中任务列表: {checked}")
        print(f"[Conversion] 已选中任务数量: {len(checked)}")

        if not checked:
            print("[Conversion] 未选中任何任务，显示提示")
            self._show_info("无任务", "请先选中要转换的任务")
            return

        print(f"[Conversion] ffmpeg_path: {self.ffmpeg_path}")
        if not self.ffmpeg_path:
            print("[Conversion] 未找到 FFmpeg，显示错误")
            self._show_error("错误", "未找到 FFmpeg")
            return

        print(f"[Conversion] is_converting: {self.is_converting}")
        if self.is_converting:
            print("[Conversion] 已有转换任务进行中，显示警告")
            self._show_warning("正在转换", "已有转换任务进行中")
            return

        print("[Conversion] 设置 is_converting = True")
        self.is_converting = True

        print("[Conversion] 设置全局进度条可见")
        self.global_progress.setVisible(True)
        print(f"[Conversion] 进度条可见性: {self.global_progress.isVisible()}")

        # 检查是否有视频下载任务
        has_video_download = any(
            task.format_name == "video_download" for task in checked
        )
        print(f"[Conversion] has_video_download: {has_video_download}")

        if has_video_download:
            # 视频下载使用不确定进度条
            print("[Conversion] 视频下载任务，设置进度条为不确定模式")
            self.global_progress.setRange(0, 0)
            print(
                f"[Conversion] 进度条范围: {self.global_progress.minimum()} - {self.global_progress.maximum()}"
            )
            if self.taskbar_progress:
                self.taskbar_progress.set_state(3)  # TBPF_INDETERMINATE
                print("[Conversion] 设置任务栏进度为不确定模式")
        else:
            # 正常转换使用确定进度条
            print("[Conversion] 正常转换任务，设置进度条为确定模式")
            self.global_progress.setRange(0, 100)
            self.global_progress.setValue(0)
            print(
                f"[Conversion] 进度条范围: {self.global_progress.minimum()} - {self.global_progress.maximum()}"
            )
            print(f"[Conversion] 进度条初始值: {self.global_progress.value()}")
            if self.taskbar_progress:
                self.taskbar_progress.set_state(2)  # TBPF_NORMAL
                self.taskbar_progress.set_value(0, 100)
                print("[Conversion] 设置任务栏进度为正常模式")

        self._batch_total = len(checked)  # 记录批次总量，用于任务栏进度计算
        self._batch_done = 0  # 已完成任务计数
        print(
            f"[Conversion] _batch_total = {self._batch_total}, _batch_done = {self._batch_done}"
        )

        print("[Conversion] 开始遍历任务...")
        for idx, task in enumerate(checked):
            self.task_counter += 1
            task_id = self.task_counter
            task._task_id = task_id  # ← 为任务分配临时 ID
            print(
                f"[Conversion] 任务 {idx + 1}/{len(checked)}: task_id={task_id}, format_name={task.format_name}"
            )

            if task.format_name in {
                "pdf",
                "docx",
                "html",
                "epub",
                "odt",
                "markdown",
                "plain",
            }:
                worker = PandocWorker(self.pandoc_path, task)
            elif task.format_name == "video_frames":
                worker = VideoFrameExportWorker(self.ffmpeg_path, task)
            elif task.format_name in ("json", "yaml", "toml", "ini", "xml"):
                worker = DataConvertWorker(task)
            elif task.parameters.get("operation") in (
                "a",
                "x",
            ) or task.format_name.startswith(("compress:", "extract:")):
                worker = SevenZipWorker(self.seven_zip_path, task)
            elif task.format_name == "ncm_decode":
                worker = NcmDecodeWorker(task)
            elif task.format_name == "media_info":
                # ffprobe 路径逻辑与 ffmpeg 相同
                ffprobe = (
                    self.ffmpeg_path.replace("ffmpeg", "ffprobe")
                    if "ffmpeg" in self.ffmpeg_path
                    else "ffprobe"
                )
                worker = MediaInfoWorker(ffprobe, task)
            elif task.format_name == "video_download":
                worker = VideoDownloadWorker(task)
            else:
                worker = FFmpegWorker(self.ffmpeg_path, task)

            thread = QThread()
            worker.moveToThread(thread)

            thread.started.connect(worker.run)
            worker.finished.connect(self._on_conversion_finished)
            if task.format_name == "video_download":
                worker.progress.connect(
                    lambda p, s, tid=task_id: self._on_task_progress(tid, p, s)
                )
            else:
                worker.progress.connect(
                    lambda p, rt, tid=task_id: self._on_task_progress(tid, p, rt)
                )

            worker.finished.connect(thread.quit)
            thread.finished.connect(worker.deleteLater)
            thread.finished.connect(thread.deleteLater)
            thread.finished.connect(
                lambda tid=task_id: self._cleanup_thread(tid)
            )  # ← 连接清理函数

            self.current_conversions[task_id] = (worker, thread)
            thread.start()

    def _cleanup_thread(self, task_id: int):
        """在线程彻底退出后，从管理字典中移除，并检查是否全部完成"""
        if task_id in self.current_conversions:
            del self.current_conversions[task_id]
        self._sync_tasks_from_list()
        # 如果没有正在进行的转换任务了
        if not self.current_conversions:
            self.is_converting = False
            self.global_progress.setVisible(False)
            self.remaining_time_label.setVisible(False)
            self._update_queue_counter()

            # 根据任务类型显示不同的完成消息
            has_video_download = any(
                t.format_name == "video_download" for t in self.tasks if t.is_checked
            )
            if has_video_download:
                InfoBar.success(
                    "完成", "所有选中视频已下载完成", duration=5000, parent=self
                ).show()
            else:
                InfoBar.success(
                    "完成", "所有选中任务已转换完成", duration=5000, parent=self
                ).show()

            self._play_completion_sound()
            # 从 setting_data 读取关机设置，避免依赖 UI 控件是否已创建
            if setting_data.get("shutdown_after_done", False):
                self._shutdown_system()
            if self.taskbar_progress:
                self.taskbar_progress.reset()

    def _play_completion_sound(self):
        if not setting_data.get("enable_sound", True):
            return
        import winsound

        try:
            winsound.PlaySound(
                str(Path(__file__).parent / "assets" / "complete.wav"),
                winsound.SND_FILENAME | winsound.SND_ASYNC,
            )
        except Exception as e:
            print(f"Error playing sound: {e}")

    def _on_task_progress(self, task_id: int, percent: int, remaining_time: str = None):
        print("[Progress] ========== _on_task_progress 被调用 ==========")

        batch_total = getattr(self, "_batch_total", 1)

        if batch_total <= 0:
            return
        self.remaining_time_label.setVisible(True)
        if percent < 0:
            # 视频下载模式 - 无法估计剩余时间
            self.global_progress.setRange(0, 0)
            self.remaining_time_label.setText("剩余时间: 无法估计")
            print(f"[Progress] 剩余时间标签文本: {self.remaining_time_label.text()}")
            if self.taskbar_progress:
                self.taskbar_progress.set_value(0, 0)
        else:
            self.global_progress.setRange(0, 100)

            finished_count = getattr(self, "_batch_done", 0)

            # 计算总体进度
            if batch_total > 0:
                overall = int((finished_count + percent / 100.0) / batch_total * 100)

                clamped_overall = min(overall, 100)

                self.global_progress.setValue(clamped_overall)

            if remaining_time:
                self.remaining_time_label.setText(f"剩余时间: {remaining_time}")

            if self.taskbar_progress:
                self.taskbar_progress.set_value(min(overall, 100), 100)

        print("[Progress] ========== _on_task_progress 结束 ==========")

    def _stop_conversions(self):
        if not self.is_converting:
            return

        # 请求所有 worker 停止
        for worker, thread in self.current_conversions.values():
            worker.stop()

        # 等待所有线程退出（最多 5 秒）
        for worker, thread in self.current_conversions.values():
            thread.quit()
            if not thread.wait(5000):
                thread.terminate()  # 强制终止
                thread.wait()

        self.current_conversions.clear()
        self.is_converting = False
        self.global_progress.setVisible(False)
        self.remaining_time_label.setVisible(False)
        self._show_info("已停止", "所有转换任务已停止")
        if self.taskbar_progress:
            self.taskbar_progress.reset()

    def _on_conversion_finished(self, success: bool, message: str):
        worker = self.sender()
        task_id = None
        for tid, (w, t) in list(self.current_conversions.items()):
            if w is worker:
                task_id = tid
                break

        if task_id is not None:
            for idx in range(self.task_list.count()):
                item = self.task_list.item(idx)
                task = item.data(Qt.ItemDataRole.UserRole)
                if getattr(task, "_task_id", None) == task_id:
                    task.status = "completed" if success else "failed"
                    item.setCheckState(Qt.CheckState.Unchecked)
                    status_text = "[成功]" if success else "[失败]"
                    base_display = item.data(Qt.ItemDataRole.UserRole + 1)
                    item.setText(f"{status_text} {base_display}")
                    break

        self._batch_done += 1
        batch_total = getattr(self, "_batch_total", 1)
        if batch_total > 0:
            pct = int(self._batch_done / batch_total * 100)
            self.global_progress.setValue(pct)
            if self.taskbar_progress:
                self.taskbar_progress.set_value(pct, 100)

        if not success:
            InfoBar.error("转换失败", message, duration=5000, parent=self).show()
        elif message == "视频已下载过":
            InfoBar.warning(
                "提示", "视频已下载过，跳过", duration=5000, parent=self
            ).show()

    def _shutdown_system(self):
        """执行系统关机（跨平台）"""
        import platform

        system = platform.system().lower()
        try:
            if system == "windows":
                subprocess.run(["shutdown", "/s", "/t", "60"], check=False)
                InfoBar.info(
                    "即将关机",
                    "系统将在 60 秒后关机，请保存工作。",
                    duration=5000,
                    parent=self,
                ).show()
            elif system == "linux":
                subprocess.run(["shutdown", "-h", "+1"], check=False)
                InfoBar.info(
                    "即将关机", "系统将在 1 分钟后关机。", duration=5000, parent=self
                ).show()
            elif system == "darwin":
                subprocess.run(["sudo", "shutdown", "-h", "+1"], check=False)
                InfoBar.info(
                    "即将关机", "系统将在 1 分钟后关机。", duration=5000, parent=self
                ).show()
        except Exception as e:
            InfoBar.error("关机失败", str(e), duration=5000, parent=self).show()

    def _show_info(self, title: str, content: str):
        InfoBar.info(title, content, duration=2000, parent=self).show()

    def _show_warning(self, title: str, content: str):
        InfoBar.warning(title, content, duration=2000, parent=self).show()

    def _show_error(self, title: str, content: str):
        InfoBar.error(title, content, duration=3000, parent=self).show()

    def closeEvent(self, event):
        if self.is_converting:
            self._stop_conversions()
        if hasattr(self, "title_resize_filter") and self.titleBar:
            self.titleBar.removeEventFilter(self.title_resize_filter)
        super().closeEvent(event)


class SettingsPage(SmoothScrollArea):
    def __init__(self, parent_window: "SuperFactoryWindow"):
        super().__init__()
        self.parent_win = parent_window
        self.settings = setting_data  # 引用全局设置
        self.setObjectName("settingsPage")
        self.init_ui()

    def init_ui(self):
        self.setStyleSheet("border: none; background: transparent;")
        self.setWidgetResizable(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)

        content = QWidget(self)
        self.setWidget(content)
        main_layout = QVBoxLayout(content)
        main_layout.setContentsMargins(40, 20, 40, 20)
        main_layout.setSpacing(32)

        title_label = TitleLabel("设置")
        main_layout.addWidget(title_label)

        # ---- 外观 ----
        appearance_card = ExpandGroupSettingCard(
            icon=PhotoFontIcon("\ue771"), title="外观", content="调整程序的视觉风格"
        )
        self._setup_appearance(appearance_card)
        main_layout.addWidget(appearance_card)

        # ---- 系统 ----
        system_card = ExpandGroupSettingCard(
            icon=PhotoFontIcon("\ue7e8"), title="系统", content="自动化与音效"
        )
        self._setup_system(system_card)
        main_layout.addWidget(system_card)

        main_layout.addStretch()

    def _setup_appearance(self, card: ExpandGroupSettingCard):
        # 主题模式
        theme_combo = ComboBox()
        theme_combo.addItems(["浅色", "深色", "跟随系统"])
        theme_map = {"浅色": "light", "深色": "dark", "跟随系统": "auto"}
        cur = self.settings.get("global_theme", "auto")
        for text, val in theme_map.items():
            if val == cur:
                theme_combo.setCurrentText(text)
        theme_combo.currentTextChanged.connect(
            lambda text: self._update_theme(theme_map[text])
        )
        card.addGroup(
            icon=PhotoFontIcon("\ue706"),
            title="全局主题模式",
            content="切换浅色/深色/自动",
            widget=theme_combo,
        )

        # 主题色模式
        color_mode_combo = ComboBox()
        color_mode_combo.addItems(["跟随系统取色", "自定义颜色"])
        cur_mode = self.settings.get("color_mode", "follow_system")
        if cur_mode == "custom":
            color_mode_combo.setCurrentText("自定义颜色")
        else:
            color_mode_combo.setCurrentText("跟随系统取色")
        color_mode_combo.currentTextChanged.connect(self._on_color_mode_changed)
        card.addGroup(
            icon=PhotoFontIcon("\ue790"),
            title="主题色",
            content="跟随系统或自定义强调色",
            widget=color_mode_combo,
        )

        # 自定义颜色选择器
        self.color_picker_row = QWidget()
        color_row_layout = QHBoxLayout(self.color_picker_row)
        color_row_layout.setContentsMargins(0, 0, 0, 0)
        color_row_layout.setSpacing(8)
        self.color_preview = QWidget()
        self.color_preview.setFixedSize(24, 24)
        self._update_color_preview()
        color_btn = PushButton("选择颜色")
        color_btn.clicked.connect(self._pick_color)
        color_row_layout.addWidget(self.color_preview)
        color_row_layout.addWidget(color_btn)
        color_row_layout.addStretch()
        card.addGroup(
            icon=PhotoFontIcon("\ue791"),
            title="自定义主题色",
            content="点击按钮选取颜色",
            widget=self.color_picker_row,
        )
        # 初始可见性
        self.color_picker_row.setVisible(cur_mode == "custom")

    def _update_color_preview(self):
        color = self.settings.get("theme_color", "#0078d4")
        self.color_preview.setStyleSheet(f"background: {color}; border-radius: 4px;")

    def _on_color_mode_changed(self, text: str):
        if text == "自定义颜色":
            self.settings["color_mode"] = "custom"
            self.color_picker_row.setVisible(True)
        else:
            self.settings["color_mode"] = "follow_system"
            self.color_picker_row.setVisible(False)
            # 跟随系统时尝试获取系统强调色，失败则用默认蓝色
            try:
                import ctypes

                advapi = ctypes.windll.advapi32
                # 读取 DWM 颜色设置（HKCU\\Software\\Microsoft\\Windows\\DWM）
                import winreg

                key = winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\DWM"
                )
                color_val, _ = winreg.QueryValueEx(key, "AccentColor")
                winreg.CloseKey(key)
                # AccentColor 是 ABGR 格式
                r = color_val & 0xFF
                g = (color_val >> 8) & 0xFF
                b = (color_val >> 16) & 0xFF
                sys_color = f"#{r:02x}{g:02x}{b:02x}"
                setThemeColor(sys_color)
            except Exception:
                setThemeColor("#0078d4")
        self._save_settings()

    def _pick_color(self):
        dialog = ColorDialog(self.parent_win)
        if dialog.exec():
            color = dialog.color
            if color.isValid():
                hex_color = color.name()
                self.settings["theme_color"] = hex_color
                self.settings["color_mode"] = "custom"
                self._update_color_preview()
                self._save_settings()
                setThemeColor(hex_color)

    def _update_theme(self, value: str):
        self.settings["global_theme"] = value
        self._save_settings()
        if value == "light":
            setTheme(Theme.LIGHT)
        elif value == "dark":
            setTheme(Theme.DARK)
        else:
            setTheme(Theme.AUTO)

    def _setup_system(self, card: ExpandGroupSettingCard):
        # 关机开关
        shutdown_switch = SwitchButton()
        shutdown_switch.setChecked(self.settings.get("shutdown_after_done", False))
        shutdown_switch.checkedChanged.connect(
            lambda v: self._update_bool("shutdown_after_done", v)
        )
        # 保存引用，保持原有变量名
        self.parent_win.shutdown_switch = shutdown_switch
        card.addGroup(
            icon=PhotoFontIcon("\ue7e8"),
            title="任务完成后自动关机",
            content="所有转换结束后执行关机",
            widget=shutdown_switch,
        )

        # 音效开关
        sound_switch = SwitchButton()
        sound_switch.setChecked(self.settings.get("enable_sound", True))
        sound_switch.checkedChanged.connect(
            lambda v: self._update_bool("enable_sound", v)
        )
        card.addGroup(
            icon=PhotoFontIcon("\ue767"),
            title="转换完成提示音",
            content="结束时播放音效",
            widget=sound_switch,
        )

    def _update_bool(self, key, value):
        self.settings[key] = value
        self._save_settings()

    def _save_settings(self):
        with open(Path(__file__).parent / "setting.json", "w", encoding="utf-8") as f:
            json.dump(self.settings, f, indent=4, ensure_ascii=False)


# ========== 右键菜单扩展功能 ==========
def register_shell_extension(
    ffmpeg_path: str,
    pandoc_path: str,
    enabled_features: dict,
):
    """注册右键菜单扩展到 Windows 注册表"""
    import winreg

    base_key = winreg.HKEY_CLASSES_ROOT

    try:
        # 确保路径中的反斜杠正确处理（注册表中不需要额外转义）
        # 使用原始路径，让注册表直接存储

        # 定义所有功能（使用 start cmd /k 打开可见窗口以便调试）
        features = [
            ("jpg_to_png", "转 PNG", f'start cmd /k "{ffmpeg_path}" -i "%1" "%~dpn1.png"'),
            ("png_to_jpg", "转 JPG", f'start cmd /k "{ffmpeg_path}" -i "%1" "%~dpn1.jpg"'),
            ("webp_to_png", "WebP 转 PNG", f'start cmd /k "{ffmpeg_path}" -i "%1" "%~dpn1.png"'),
            ("markdown_to_docx", "转 DOCX", f'start cmd /k "{pandoc_path}" "%1" -o "%~dpn1.docx"'),
            ("markdown_to_pdf", "转 PDF", f'start cmd /k "{pandoc_path}" "%1" -o "%~dpn1.pdf"'),
            ("gif_to_mp4", "GIF 转 MP4", f'start cmd /k "{ffmpeg_path}" -i "%1" "%~dpn1.mp4"'),
        ]

        # 先删除所有旧的键
        for key_name, display_name, cmd in features:
            shell_path = rf"*\shell\SuperFactory_{key_name}"
            try:
                winreg.DeleteKey(base_key, shell_path + r"\command")
                winreg.DeleteKey(base_key, shell_path)
            except FileNotFoundError:
                pass

        # 创建启用的菜单项
        for key_name, display_name, cmd in features:
            # 检查是否启用，以及 pandoc 相关功能需要 pandoc_path
            if key_name.startswith("markdown_"):
                if not enabled_features.get(key_name, False) or not pandoc_path:
                    continue
            else:
                if not enabled_features.get(key_name, False):
                    continue

            # 创建菜单项
            shell_path = rf"*\shell\SuperFactory_{key_name}"
            shell_key = winreg.CreateKey(base_key, shell_path)
            winreg.SetValueEx(shell_key, "", 0, winreg.REG_SZ, display_name)
            winreg.SetValueEx(shell_key, "Icon", 0, winreg.REG_SZ, ffmpeg_path)
            winreg.CloseKey(shell_key)

            # 创建命令
            cmd_path = shell_path + r"\command"
            cmd_key = winreg.CreateKey(base_key, cmd_path)
            winreg.SetValueEx(cmd_key, "", 0, winreg.REG_SZ, cmd)
            winreg.CloseKey(cmd_key)

        return True, "右键菜单注册成功"
    except Exception as e:
        return False, str(e)


def unregister_shell_extension():
    """从 Windows 注册表移除右键菜单扩展"""
    import winreg

    base_key = winreg.HKEY_CLASSES_ROOT
    feature_keys = [
        "SuperFactory_jpg_to_png",
        "SuperFactory_png_to_jpg",
        "SuperFactory_webp_to_png",
        "SuperFactory_markdown_to_docx",
        "SuperFactory_markdown_to_pdf",
        "SuperFactory_gif_to_mp4",
        "SuperFactory",  # 旧格式的主键
    ]

    try:
        deleted_count = 0
        for key_name in feature_keys:
            shell_path = rf"*\shell\{key_name}"
            try:
                winreg.DeleteKey(base_key, shell_path + r"\command")
                winreg.DeleteKey(base_key, shell_path)
                deleted_count += 1
            except FileNotFoundError:
                pass

        if deleted_count > 0:
            return True, f"已移除 {deleted_count} 个右键菜单项"
        else:
            return True, "未找到已注册的右键菜单"
    except Exception as e:
        return False, str(e)


class ShellExtensionInterface(QWidget):
    """右键菜单集成设置界面"""

    def __init__(self, parent_window: "SuperFactoryWindow"):
        super().__init__()
        self.parent_win = parent_window
        self.setObjectName("shellExtensionInterface")
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(20)

        layout.addWidget(TitleLabel("右键菜单集成"))
        layout.addWidget(
            BodyLabel(
                "配置 Windows 文件资源管理器右键菜单，快速转换文件格式。"
            )
        )

        # ---- 注册按钮 ----
        register_group = SettingCardGroup("FFmpeg 路径注册")
        register_card = CardWidget()
        register_layout = QVBoxLayout(register_card)
        register_layout.setContentsMargins(16, 16, 16, 16)
        register_layout.setSpacing(12)

        self.register_btn = PushButton("注册当前 FFmpeg 路径到右键菜单")
        self.register_btn.setIcon(PhotoFontIcon("\ue72c"))
        self.register_btn.clicked.connect(self._register_extension)
        register_layout.addWidget(self.register_btn)

        self.unregister_btn = PushButton("移除右键菜单")
        self.unregister_btn.setIcon(PhotoFontIcon("\ue74d"))
        self.unregister_btn.clicked.connect(self._unregister_extension)
        register_layout.addWidget(self.unregister_btn)

        register_group.addSettingCard(register_card)
        layout.addWidget(register_group)

        # ---- 功能开关 ----
        features_group = SettingCardGroup("右键菜单功能")
        features_card = CardWidget()
        features_layout = QVBoxLayout(features_card)
        features_layout.setContentsMargins(16, 16, 16, 16)
        features_layout.setSpacing(16)

        # 从设置加载状态
        self.feature_switches = {}
        self.feature_config = setting_data.get("shell_extension_features", {})

        # 图片转换
        img_section = QWidget()
        img_layout = QVBoxLayout(img_section)
        img_layout.setSpacing(12)
        img_layout.addWidget(SubtitleLabel("图片转换"))

        self._add_feature_switch(img_layout, "jpg_to_png", "JPG 转 PNG")
        self._add_feature_switch(img_layout, "png_to_jpg", "PNG 转 JPG")
        self._add_feature_switch(img_layout, "webp_to_png", "WebP 转 PNG")
        features_layout.addWidget(img_section)

        # 文档转换
        doc_section = QWidget()
        doc_layout = QVBoxLayout(doc_section)
        doc_layout.setSpacing(12)
        doc_layout.addWidget(SubtitleLabel("文档转换"))

        self._add_feature_switch(doc_layout, "markdown_to_docx", "Markdown 转 DOCX")
        self._add_feature_switch(doc_layout, "markdown_to_pdf", "Markdown 转 PDF")
        features_layout.addWidget(doc_section)

        # 视频转换
        video_section = QWidget()
        video_layout = QVBoxLayout(video_section)
        video_layout.setSpacing(12)
        video_layout.addWidget(SubtitleLabel("视频转换"))

        self._add_feature_switch(video_layout, "gif_to_mp4", "GIF 转 MP4")
        features_layout.addWidget(video_section)

        features_group.addSettingCard(features_card)
        layout.addWidget(features_group)

        # ---- 保存按钮 ----
        self.save_btn = PushButton("保存设置")
        self.save_btn.setIcon(PhotoFontIcon("\ue74e"))
        self.save_btn.clicked.connect(self._save_settings)
        layout.addWidget(self.save_btn, 0, Qt.AlignLeft)

        layout.addStretch()

    def _add_feature_switch(self, layout, key, label):
        """添加功能开关"""
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(12)

        label_widget = BodyLabel(label)
        switch = SwitchButton()
        switch.setChecked(self.feature_config.get(key, False))
        switch.checkedChanged.connect(lambda v, k=key: self._on_feature_changed(k, v))
        self.feature_switches[key] = switch

        row_layout.addWidget(label_widget)
        row_layout.addStretch()
        row_layout.addWidget(switch)
        layout.addWidget(row)

    def _on_feature_changed(self, key, value):
        """功能开关状态变化"""
        self.feature_config[key] = value

    def _register_extension(self):
        """注册右键菜单扩展"""
        ffmpeg = self.parent_win.ffmpeg_path
        pandoc = self.parent_win.pandoc_path

        if not ffmpeg:
            InfoBar.error("错误", "请先设置 FFmpeg 路径", parent=self.parent_win).show()
            return

        success, msg = register_shell_extension(ffmpeg, pandoc, self.feature_config)
        if success:
            InfoBar.success("成功", msg, parent=self.parent_win).show()
        else:
            InfoBar.error("失败", msg, parent=self.parent_win).show()

    def _unregister_extension(self):
        """移除右键菜单扩展"""
        success, msg = unregister_shell_extension()
        if success:
            InfoBar.success("成功", msg, parent=self.parent_win).show()
        else:
            InfoBar.error("失败", msg, parent=self.parent_win).show()

    def _save_settings(self):
        """保存设置到 JSON"""
        global setting_data
        setting_data["shell_extension_features"] = self.feature_config

        # 同时注册扩展
        ffmpeg = self.parent_win.ffmpeg_path
        pandoc = self.parent_win.pandoc_path

        if ffmpeg:
            success, msg = register_shell_extension(ffmpeg, pandoc, self.feature_config)
            if success:
                InfoBar.success("已保存", "设置已保存并应用到右键菜单", parent=self.parent_win).show()
            else:
                InfoBar.warning("部分成功", f"设置已保存，但注册失败: {msg}", parent=self.parent_win).show()
        else:
            # 只保存设置，不注册
            sett_path = Path(__file__).parent / "setting.json"
            with open(sett_path, "w", encoding="utf-8") as f:
                json.dump(setting_data, f, indent=4, ensure_ascii=False)
            InfoBar.success("已保存", "设置已保存，请先设置 FFmpeg 路径后再注册右键菜单", parent=self.parent_win).show()


class VampireInterface(QWidget):
    def __init__(self, parent_window: "SuperFactoryWindow"):
        super().__init__()
        self.parent_win = parent_window
        self.setObjectName("vampireInterface")
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(20)

        layout.addWidget(TitleLabel("ヴァンパイア 模式"))
        layout.addWidget(
            BodyLabel(
                "手动指定已安装软件中的 ffmpeg / pandoc / 7z 路径，无需自带二进制文件。"
            )
        )

        # ---- FFmpeg 路径 ----
        ffmpeg_title = SubtitleLabel("FFmpeg 路径")
        layout.addWidget(ffmpeg_title)

        self.ffmpeg_edit = LineEdit()
        self.ffmpeg_edit.setPlaceholderText("选择 ffmpeg.exe 或 ffmpeg 的完整路径")
        self.ffmpeg_edit.setText(self.parent_win.ffmpeg_path or "")
        layout.addWidget(self.ffmpeg_edit)

        ffmpeg_btn = PushButton("浏览")
        ffmpeg_btn.clicked.connect(self._browse_ffmpeg)
        layout.addWidget(ffmpeg_btn, 0, Qt.AlignLeft)

        # ---- Pandoc 路径 ----
        pandoc_title = SubtitleLabel("Pandoc 路径")
        layout.addWidget(pandoc_title)

        self.pandoc_edit = LineEdit()
        self.pandoc_edit.setPlaceholderText("选择 pandoc.exe 或 pandoc 的完整路径")
        self.pandoc_edit.setText(self.parent_win.pandoc_path or "")
        layout.addWidget(self.pandoc_edit)

        pandoc_btn = PushButton("浏览")
        pandoc_btn.clicked.connect(self._browse_pandoc)
        layout.addWidget(pandoc_btn, 0, Qt.AlignLeft)

        # ---- 7-Zip 路径 ----
        seven_zip_title = SubtitleLabel("7-Zip 路径")
        layout.addWidget(seven_zip_title)

        self.seven_zip_edit = LineEdit()
        self.seven_zip_edit.setPlaceholderText("选择 7z.exe 或 7z 的完整路径")
        self.seven_zip_edit.setText(self.parent_win.seven_zip_path or "")
        layout.addWidget(self.seven_zip_edit)

        seven_zip_btn = PushButton("浏览")
        seven_zip_btn.clicked.connect(self._browse_seven_zip)
        layout.addWidget(seven_zip_btn, 0, Qt.AlignLeft)

        # ---- 应用按钮 ----
        apply_btn = PushButton("应用路径并刷新格式")
        apply_btn.setIcon(PhotoFontIcon("\ue72c"))
        apply_btn.clicked.connect(self._apply_paths)
        layout.addWidget(apply_btn, 0, Qt.AlignLeft)

        layout.addStretch()

    def _browse_ffmpeg(self):
        file, _ = QFileDialog.getOpenFileName(self, "选择 ffmpeg 可执行文件")
        if file:
            self.ffmpeg_edit.setText(file)

    def _browse_pandoc(self):
        file, _ = QFileDialog.getOpenFileName(self, "选择 pandoc 可执行文件")
        if file:
            self.pandoc_edit.setText(file)

    def _browse_seven_zip(self):
        file, _ = QFileDialog.getOpenFileName(self, "选择 7z 可执行文件")
        if file:
            self.seven_zip_edit.setText(file)

    def _apply_paths(self):
        ffmpeg = self.ffmpeg_edit.text().strip()
        pandoc = self.pandoc_edit.text().strip()
        seven_zip = self.seven_zip_edit.text().strip()
        if ffmpeg:
            self.parent_win.ffmpeg_path = ffmpeg
        if pandoc:
            self.parent_win.pandoc_path = pandoc
        if seven_zip:
            self.parent_win.seven_zip_path = seven_zip
        # 保存路径到 setting.json
        global setting_data
        setting_data["vampire_ffmpeg"] = ffmpeg
        setting_data["vampire_pandoc"] = pandoc
        setting_data["vampire_7z"] = seven_zip
        sett_path = Path(__file__).parent / "setting.json"
        with open(sett_path, "w", encoding="utf-8") as f:
            json.dump(setting_data, f, indent=4, ensure_ascii=False)
        self.parent_win._load_formats()  # 刷新格式与界面
        InfoBar.success(
            "已更新", "FFmpeg / Pandoc / 7z 路径已保存并生效", parent=self.parent_win
        ).show()


# ========== 视频帧导出对话框 ==========
class VideoFrameExportDialog(MessageBoxBase):
    """视频抽帧配置对话框（统一风格）"""

    def __init__(self, ffmpeg_path: str, parent=None):
        super().__init__(parent)
        self.ffmpeg_path = ffmpeg_path
        self.output_mode = "source"
        self.custom_output_folder: Optional[Path] = None

        self.titleLabel = TitleLabel("导出视频帧")
        self._init_ui()
        self.widget.setMinimumWidth(650)
        self.yesButton.setText("添加到队列")
        self.cancelButton.setText("取消")
        self.yesButton.setIcon(PhotoFontIcon("\ue710"))
        self._collected_tasks = []

    def _init_ui(self):
        while self.viewLayout.count():
            item = self.viewLayout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self.viewLayout.setContentsMargins(24, 24, 24, 24)
        self.viewLayout.setSpacing(16)
        self.viewLayout.addWidget(self.titleLabel)

        # ---- 输入文件组 ----
        file_group = SettingCardGroup("选择视频文件")
        file_card = CardWidget()
        file_layout = QVBoxLayout(file_card)
        file_layout.setContentsMargins(16, 16, 16, 16)
        file_layout.setSpacing(12)

        self._drag_widget = DragDropFileWidget(
            browse_text="浏览视频",
            filter_str="视频文件 (*.mp4 *.mkv *.avi *.mov *.flv *.webm *.wmv *.ts);;所有文件 (*)",
        )
        file_layout.addWidget(self._drag_widget)

        file_group.addSettingCard(file_card)
        self.viewLayout.addWidget(file_group)

        # ---- 输出设置组 ----
        output_group = SettingCardGroup("输出设置")
        output_card = CardWidget()
        output_layout = QVBoxLayout(output_card)
        output_layout.setContentsMargins(16, 16, 16, 16)
        output_layout.setSpacing(12)

        # 图片格式
        fmt_row = QHBoxLayout()
        fmt_row.addWidget(BodyLabel("图片格式"))
        self.fmt_combo = ComboBox()
        self.fmt_combo.addItems(["jpg", "png", "bmp", "webp", "tiff"])
        self.fmt_combo.setCurrentText("jpg")
        fmt_row.addWidget(self.fmt_combo, 1)
        output_layout.addLayout(fmt_row)

        # 帧率模式
        mode_row = QHBoxLayout()
        mode_row.addWidget(BodyLabel("导出模式"))
        self.mode_combo = ComboBox()
        self.mode_combo.addItems(["自定义帧率", "仅关键帧(I帧)"])
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        mode_row.addWidget(self.mode_combo, 1)
        output_layout.addLayout(mode_row)

        # 自定义帧率值
        self.fps_row = QWidget()
        fps_layout = QHBoxLayout(self.fps_row)
        fps_layout.setContentsMargins(0, 0, 0, 0)
        fps_layout.addWidget(BodyLabel("帧率"))
        self.fps_spin = SpinBox()
        self.fps_spin.setRange(0.1, 60.0)
        self.fps_spin.setValue(1.0)
        self.fps_spin.setSingleStep(0.5)
        self.fps_spin.setSuffix(" 帧/秒")
        fps_layout.addWidget(self.fps_spin, 1)
        output_layout.addWidget(self.fps_row)

        # 输出位置
        pos_row = QHBoxLayout()
        pos_row.addWidget(BodyLabel("输出位置"))
        self.output_mode_combo = ComboBox()
        self.output_mode_combo.addItems(["源文件目录", "自定义文件夹"])
        self.output_mode_combo.currentIndexChanged.connect(self._on_output_mode_changed)
        pos_row.addWidget(self.output_mode_combo, 1)
        self.custom_folder_btn = PushButton("浏览")
        self.custom_folder_btn.setVisible(False)
        self.custom_folder_btn.clicked.connect(self._browse_output_folder)
        pos_row.addWidget(self.custom_folder_btn)
        output_layout.addLayout(pos_row)

        self.custom_folder_label = BodyLabel("未选择")
        self.custom_folder_label.setWordWrap(True)
        self.custom_folder_label.setVisible(False)
        output_layout.addWidget(self.custom_folder_label)

        output_group.addSettingCard(output_card)
        self.viewLayout.addWidget(output_group)

        self.viewLayout.addStretch()

    def _on_mode_changed(self, idx):
        self.fps_row.setVisible(idx == 0)  # 仅自定义帧率时显示

    def _on_output_mode_changed(self, idx):
        is_custom = idx == 1
        self.custom_folder_btn.setVisible(is_custom)
        self.custom_folder_label.setVisible(is_custom)
        if not is_custom:
            self.custom_folder_label.setText("未选择")
            self.custom_output_folder = None

    def _browse_output_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择输出文件夹")
        if folder:
            self.custom_output_folder = Path(folder)
            self.custom_folder_label.setText(str(self.custom_output_folder))

    def accept(self):
        self._collect_tasks()  # 新增
        super().accept()

    def _collect_tasks(self):  # 新增
        files = self._drag_widget.files() if self._drag_widget else []
        if not files:
            self._collected_tasks = []
            return
        img_fmt = self.fmt_combo.currentText()
        use_keyframe = self.mode_combo.currentIndex() == 1
        fps = self.fps_spin.value() if not use_keyframe else None
        params = {"image_format": img_fmt, "keyframe_only": use_keyframe}
        if fps is not None:
            params["fps"] = fps
        tasks = []
        for f in files:
            out_dir = (
                f.parent
                if self.output_mode_combo.currentIndex() == 0
                else (self.custom_output_folder or Path.cwd())
            )
            base = f.stem
            out_pattern = out_dir / base / f"{base}_%05d.{img_fmt}"
            tasks.append(
                ConversionTask(
                    format_name="video_frames",
                    input_file=f,
                    output_file=out_pattern,
                    parameters=params,
                )
            )
        self._collected_tasks = tasks

    def get_tasks(self) -> List[ConversionTask]:
        return self._collected_tasks


# ========== 视频帧导出 Worker ==========
class VideoFrameExportWorker(QObject):
    finished = Signal(bool, str)
    progress = Signal(int)

    def __init__(self, ffmpeg_path: str, task: ConversionTask):
        super().__init__()
        self.ffmpeg_path = ffmpeg_path
        self.task = task
        self._is_running = True
        self._process: Optional[subprocess.Popen] = None

    def stop(self):
        self._is_running = False
        if self._process:
            self._process.terminate()

    @Slot()
    def run(self):
        if not self._is_running:
            self.finished.emit(False, "操作被取消")
            return

        input_path = str(self.task.input_file)
        output_pattern = str(self.task.output_file)
        params = self.task.parameters
        img_fmt = params.get("image_format", "jpg")
        use_keyframe = params.get("keyframe_only", False)
        fps = params.get("fps", None)

        # 确保输出目录存在
        out_dir = Path(output_pattern).parent
        out_dir.mkdir(parents=True, exist_ok=True)

        cmd = [self.ffmpeg_path, "-i", input_path]

        # 如果只需要关键帧
        if use_keyframe:
            cmd += ["-vf", "select='eq(pict_type,I)'", "-vsync", "vfr"]
        else:
            # 使用 fps 滤镜控制帧率
            if fps:
                cmd += ["-vf", f"fps={fps}"]

        # 输出设置
        cmd += ["-q:v", "2", "-y", str(out_dir / Path(output_pattern).name)]
        # 确保输出文件名正确包含占位符

        try:
            self._process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW
                if platform.system() == "Windows"
                else 0,
            )
            return_code = self._process.wait()
            if return_code != 0:
                error_msg = self._process.stderr.read().strip() or "ffmpeg 执行错误"
                self.finished.emit(False, error_msg)
            else:
                self.progress.emit(100)
                self.finished.emit(True, "帧导出成功完成")
        except Exception as e:
            self.finished.emit(False, str(e))
        finally:
            self._process = None


class NcmDecodeDialog(MessageBoxBase):
    """NCM 文件解码对话框"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.output_mode = "source"
        self.custom_output_folder: Optional[Path] = None

        self.titleLabel = TitleLabel("NCM 解码")
        self._init_ui()
        self.widget.setMinimumWidth(600)
        self.yesButton.setText("添加到队列")
        self.cancelButton.setText("取消")
        self.yesButton.setIcon(PhotoFontIcon("\ue710"))

    def _init_ui(self):
        while self.viewLayout.count():
            item = self.viewLayout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self.viewLayout.setContentsMargins(24, 24, 24, 24)
        self.viewLayout.setSpacing(16)
        self.viewLayout.addWidget(self.titleLabel)

        # 输入文件组
        file_group = SettingCardGroup("选择 NCM 文件")
        file_card = CardWidget()
        file_layout = QVBoxLayout(file_card)
        file_layout.setContentsMargins(16, 16, 16, 16)
        file_layout.setSpacing(12)

        self._drag_widget = DragDropFileWidget(
            browse_text="浏览文件", filter_str="NCM 文件 (*.ncm);;所有文件 (*)"
        )
        file_layout.addWidget(self._drag_widget)

        file_group.addSettingCard(file_card)
        self.viewLayout.addWidget(file_group)

        # 输出位置组
        output_group = SettingCardGroup("输出设置")
        output_card = CardWidget()
        output_layout = QVBoxLayout(output_card)
        output_layout.setContentsMargins(16, 16, 16, 16)
        output_layout.setSpacing(12)

        pos_row = QHBoxLayout()
        pos_row.addWidget(BodyLabel("输出位置"))
        self.output_mode_combo = ComboBox()
        self.output_mode_combo.addItems(["源文件目录", "自定义文件夹"])
        self.output_mode_combo.currentIndexChanged.connect(self._on_output_mode_changed)
        pos_row.addWidget(self.output_mode_combo, 1)
        self.custom_folder_btn = PushButton("浏览")
        self.custom_folder_btn.setVisible(False)
        self.custom_folder_btn.clicked.connect(self._browse_output_folder)
        pos_row.addWidget(self.custom_folder_btn)
        output_layout.addLayout(pos_row)

        self.custom_folder_label = BodyLabel("未选择")
        self.custom_folder_label.setWordWrap(True)
        self.custom_folder_label.setVisible(False)
        output_layout.addWidget(self.custom_folder_label)

        output_group.addSettingCard(output_card)
        self.viewLayout.addWidget(output_group)

        self.viewLayout.addStretch()

    def _on_output_mode_changed(self, idx):
        is_custom = idx == 1
        self.custom_folder_btn.setVisible(is_custom)
        self.custom_folder_label.setVisible(is_custom)
        if not is_custom:
            self.custom_folder_label.setText("未选择")
            self.custom_output_folder = None

    def _browse_output_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择输出文件夹")
        if folder:
            self.custom_output_folder = Path(folder)
            self.custom_folder_label.setText(str(self.custom_output_folder))

    def get_tasks(self) -> List[ConversionTask]:
        files = self._drag_widget.files()
        if not files:
            return []

        tasks = []
        for f in files:
            out_dir = (
                f.parent
                if self.output_mode_combo.currentIndex() == 0
                else (self.custom_output_folder or Path.cwd())
            )
            # 输出路径暂用空，由 Worker 根据实际解码结果设置
            out_file = out_dir / f.stem  # 实际扩展名由 Worker 确定
            tasks.append(
                ConversionTask(
                    format_name="ncm_decode",
                    input_file=f,
                    output_file=out_file,
                    parameters={},
                )
            )
        return tasks


class MediaInfoExportDialog(MessageBoxBase):
    """媒体信息导出对话框"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.output_mode = "source"
        self.custom_output_folder: Optional[Path] = None

        self.titleLabel = TitleLabel("媒体信息导出")
        self._init_ui()
        self.widget.setMinimumWidth(600)
        self.yesButton.setText("添加到队列")
        self.cancelButton.setText("取消")
        self.yesButton.setIcon(PhotoFontIcon("\ue710"))
        self._collected_tasks = []

    def _init_ui(self):
        while self.viewLayout.count():
            item = self.viewLayout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self.viewLayout.setContentsMargins(24, 24, 24, 24)
        self.viewLayout.setSpacing(16)
        self.viewLayout.addWidget(self.titleLabel)

        # 文件选择
        file_group = SettingCardGroup("选择媒体文件")
        file_card = CardWidget()
        file_layout = QVBoxLayout(file_card)
        file_layout.setContentsMargins(16, 16, 16, 16)
        file_layout.setSpacing(12)

        self._drag_widget = DragDropFileWidget(
            browse_text="浏览文件",
            filter_str="媒体文件 (*.mp4 *.mkv *.avi *.mov *.flv *.webm *.wmv *.ts *.mp3 *.aac *.wav *.flac *.m4a *.ogg *.opus);;所有文件 (*)",
        )
        file_layout.addWidget(self._drag_widget)

        file_group.addSettingCard(file_card)
        self.viewLayout.addWidget(file_group)

        # 输出位置
        output_group = SettingCardGroup("输出设置")
        output_card = CardWidget()
        output_layout = QVBoxLayout(output_card)
        output_layout.setContentsMargins(16, 16, 16, 16)
        output_layout.setSpacing(12)

        pos_row = QHBoxLayout()
        pos_row.addWidget(BodyLabel("输出位置"))
        self.output_mode_combo = ComboBox()
        self.output_mode_combo.addItems(["源文件目录", "自定义文件夹"])
        self.output_mode_combo.currentIndexChanged.connect(self._on_output_mode_changed)
        pos_row.addWidget(self.output_mode_combo, 1)
        self.custom_folder_btn = PushButton("浏览")
        self.custom_folder_btn.setVisible(False)
        self.custom_folder_btn.clicked.connect(self._browse_output_folder)
        pos_row.addWidget(self.custom_folder_btn)
        output_layout.addLayout(pos_row)

        self.custom_folder_label = BodyLabel("未选择")
        self.custom_folder_label.setWordWrap(True)
        self.custom_folder_label.setVisible(False)
        output_layout.addWidget(self.custom_folder_label)

        output_group.addSettingCard(output_card)
        self.viewLayout.addWidget(output_group)

        self.viewLayout.addStretch()

    def _on_output_mode_changed(self, idx):
        is_custom = idx == 1
        self.custom_folder_btn.setVisible(is_custom)
        self.custom_folder_label.setVisible(is_custom)
        if not is_custom:
            self.custom_folder_label.setText("未选择")
            self.custom_output_folder = None

    def _browse_output_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择输出文件夹")
        if folder:
            self.custom_output_folder = Path(folder)
            self.custom_folder_label.setText(str(self.custom_output_folder))

    def accept(self):
        self._collect_tasks()
        super().accept()

    def _collect_tasks(self):
        files = self._drag_widget.files() if self._drag_widget else []
        if not files:
            self._collected_tasks = []
            return
        tasks = []
        for f in files:
            out_dir = (
                f.parent
                if self.output_mode_combo.currentIndex() == 0
                else (self.custom_output_folder or Path.cwd())
            )
            # 输出 txt 文件路径
            out_file = out_dir / f"{f.stem}_info.txt"
            tasks.append(
                ConversionTask(
                    format_name="media_info",
                    input_file=f,
                    output_file=out_file,
                    parameters={},
                )
            )
        self._collected_tasks = tasks

    def get_tasks(self) -> List[ConversionTask]:
        return self._collected_tasks


class NcmDecodeWorker(QObject):
    """NCM 文件解码工作器"""

    finished = Signal(bool, str)
    progress = Signal(int)

    def __init__(self, task: ConversionTask):
        super().__init__()
        self.task = task
        self._is_running = True

    def stop(self):
        self._is_running = False

    @Slot()
    def run(self):
        if not self._is_running:
            self.finished.emit(False, "操作被取消")
            return

        input_path = self.task.input_file
        desired_dir = self.task.output_file.parent  # 目标输出文件夹
        desired_dir.mkdir(parents=True, exist_ok=True)

        try:
            from ncmdump import dump

            # 不传 output_path，让 ncmdump 在原文件旁生成默认文件名（自动判断 .mp3/.flac）
            dump(str(input_path))

            # 查找解码出的实际文件（排除 .ncm 自身）
            stem = input_path.stem
            actual_file = None
            for ext in (".mp3", ".flac"):
                candidate = input_path.parent / (stem + ext)
                if candidate.exists() and candidate != input_path:
                    actual_file = candidate
                    break

            if actual_file is None:
                self.finished.emit(False, "解码完成但未找到输出文件")
                return

            # 移动到目标文件夹并重命名（去重处理）
            final_output = desired_dir / actual_file.name
            if final_output.exists():
                final_output = desired_dir / f"{stem}_decoded{actual_file.suffix}"
            actual_file.rename(final_output)

            # 更新任务中的输出文件路径，方便后续“打开”操作
            self.task.output_file = final_output

            self.progress.emit(100)
            self.finished.emit(True, f"解码完成: {final_output.name}")
        except ImportError:
            self.finished.emit(False, "缺少 ncmdump 库。请运行: pip install ncmdump")
        except Exception as e:
            self.finished.emit(False, f"NCM 解码错误: {str(e)}")


class MediaInfoWorker(QObject):
    """媒体信息导出工作器（使用 ffprobe 生成易读 TXT）"""

    finished = Signal(bool, str)
    progress = Signal(int)

    def __init__(self, ffprobe_path: str, task: ConversionTask):
        super().__init__()
        self.ffprobe_path = ffprobe_path
        self.task = task
        self._is_running = True
        self._process: Optional[subprocess.Popen] = None

    def stop(self):
        self._is_running = False
        if self._process:
            self._process.terminate()

    @Slot()
    def run(self):
        if not self._is_running:
            self.finished.emit(False, "操作被取消")
            return

        input_path = str(self.task.input_file)
        output_path = str(self.task.output_file)

        # 1. 获取 JSON 格式的探测信息
        try:
            cmd = [
                self.ffprobe_path,
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                input_path,
            ]
            self.progress.emit(10)
            result = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8", errors="replace"
            )
            if result.returncode != 0:
                self.finished.emit(False, f"ffprobe 执行失败: {result.stderr}")
                return

            probe = json.loads(result.stdout)
            self.progress.emit(50)

            # 2. 翻译成人话
            info_text = self._humanize(probe, self.task.input_file)
            self.progress.emit(80)

            # 3. 写入文件
            with open(output_path, "w", encoding="utf-8") as f:
                f.write(info_text)

            self.progress.emit(100)
            self.finished.emit(True, f"媒体信息已保存至 {Path(output_path).name}")

        except Exception as e:
            self.finished.emit(False, f"导出信息失败: {str(e)}")

    def _humanize(self, probe: dict, file_path: Path) -> str:
        """将 ffprobe json 结果翻译成易读文本"""
        lines = []
        lines.append(f"文件: {file_path.name}")
        lines.append("=" * 50)

        fmt = probe.get("format", {})
        duration = float(fmt.get("duration", 0))
        size_bytes = int(fmt.get("size", 0))
        bit_rate = int(fmt.get("bit_rate", 0))

        lines.append(f"时长: {self._format_duration(duration)}")
        lines.append(f"文件大小: {self._format_size(size_bytes)}")
        lines.append(f"总码率: {self._format_bitrate(bit_rate)}")
        lines.append(f"容器格式: {fmt.get('format_name', '未知')}")
        lines.append("")

        streams = probe.get("streams", [])
        video_idx = 1
        audio_idx = 1
        sub_idx = 1

        for stream in streams:
            codec_type = stream.get("codec_type", "")
            if codec_type == "video":
                lines.append(f"[视频流 #{video_idx}]")
                video_idx += 1
                lines.append(
                    f"  编码: {stream.get('codec_long_name', stream.get('codec_name', '未知'))}"
                )
                width = stream.get("width", "?")
                height = stream.get("height", "?")
                lines.append(f"  分辨率: {width}×{height}")
                # 帧率
                r_frame_rate = stream.get("r_frame_rate", "")
                if r_frame_rate:
                    try:
                        num, den = r_frame_rate.split("/")
                        fps = round(float(num) / float(den), 2)
                    except:
                        fps = r_frame_rate
                    lines.append(f"  帧率: {fps} fps")
                # 像素格式
                pix_fmt = stream.get("pix_fmt", "")
                if pix_fmt:
                    lines.append(f"  像素格式: {pix_fmt}")
                # 视频码率（流中可能没有，使用 format 中的总码率参考）
                if "bit_rate" in stream:
                    lines.append(
                        f"  码率: {self._format_bitrate(int(stream['bit_rate']))}"
                    )
                lines.append("")

            elif codec_type == "audio":
                lines.append(f"[音频流 #{audio_idx}]")
                audio_idx += 1
                lines.append(
                    f"  编码: {stream.get('codec_long_name', stream.get('codec_name', '未知'))}"
                )
                sample_rate = stream.get("sample_rate", "?")
                channels = stream.get("channels", "?")
                lines.append(f"  采样率: {sample_rate} Hz")
                lines.append(f"  声道数: {channels}")
                if "bit_rate" in stream:
                    lines.append(
                        f"  码率: {self._format_bitrate(int(stream['bit_rate']))}"
                    )
                lines.append("")

            elif codec_type == "subtitle":
                lines.append(f"[字幕流 #{sub_idx}]")
                sub_idx += 1
                lines.append(
                    f"  格式: {stream.get('codec_long_name', stream.get('codec_name', '未知'))}"
                )
                lang = stream.get("tags", {}).get("language", "")
                if lang:
                    lines.append(f"  语言: {lang}")
                lines.append("")

        if not streams:
            lines.append("(未检测到任何媒体流)")

        return "\n".join(lines)

    @staticmethod
    def _format_duration(seconds: float) -> str:
        if seconds <= 0:
            return "未知"
        h = int(seconds // 3600)
        m = int((seconds % 3600) // 60)
        s = int(seconds % 60)
        return f"{h}小时{m}分钟{s}秒"

    @staticmethod
    def _format_size(size_bytes: int) -> str:
        if size_bytes <= 0:
            return "未知"
        for unit in ["B", "KB", "MB", "GB", "TB"]:
            if size_bytes < 1024.0:
                return f"{size_bytes:.2f} {unit}"
            size_bytes /= 1024.0
        return f"{size_bytes:.2f} PB"

    @staticmethod
    def _format_bitrate(bps: int) -> str:
        if bps <= 0:
            return "未知"
        if bps >= 1000000:
            return f"{bps / 1000000:.2f} Mbps"
        elif bps >= 1000:
            return f"{bps / 1000:.0f} kbps"
        else:
            return f"{bps} bps"


# ========== 网络视频下载工作线程 ==========
class VideoDownloadWorker(QObject):
    """使用 yt-dlp 子进程下载网络视频，支持停止"""

    finished = Signal(bool, str)
    progress = Signal(int, str)
    output = Signal(str)

    def __init__(self, task: ConversionTask):
        super().__init__()
        self.task = task
        self._is_running = True
        self._stop_requested = False
        self._process: Optional[subprocess.Popen] = None
        self._already_downloaded = False
        self._error_message = None

    def stop(self):
        self._stop_requested = True
        self._is_running = False
        if self._process:
            try:
                self._process.terminate()
                self._process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._process.kill()
            except Exception:
                pass

    def _parse_progress(self, line: str):
        print(f"[VideoDownload] _parse_progress 被调用，行内容: {line[:200]}")
        try:
            import json

            print("[VideoDownload] 尝试解析 JSON...")
            data = json.loads(line)
            print(f"[VideoDownload] JSON 解析成功: {data}")

            status = data.get("status")
            print(f"[VideoDownload] status = {status}")

            if status == "downloading":
                speed = data.get("speed_str", "N/A")
                eta = data.get("eta_str", "N/A")
                progress_str = data.get("progress", 0)
                progress_val = int(float(progress_str) * 100) if progress_str else 0
                print(
                    f"[VideoDownload] 下载进度: {progress_val}%, 速度: {speed}, ETA: {eta}"
                )
                self.progress.emit(progress_val, speed)
                self.output.emit(
                    f"下载中: {progress_val}% | 速度: {speed} | 剩余: {eta}"
                )
            elif status == "finished":
                print("[VideoDownload] 下载完成，正在处理...")
                self.output.emit("下载完成，正在处理...")
                self.progress.emit(95, "N/A")
            else:
                print(f"[VideoDownload] 未知状态: {status}")

        except json.JSONDecodeError as e:
            print(f"[VideoDownload] JSON 解析失败: {e}")
            # 如果不是JSON格式，检查是否是"already been downloaded"消息
            if "has already been downloaded" in line:
                print("[VideoDownload] 视频已下载过")
                self._already_downloaded = True
                self.output.emit("视频已下载过，跳过...")
            # 检查常见的错误类型
            elif "ERROR:" in line:
                print(f"[VideoDownload] 检测到错误: {line}")
                # 提取错误信息
                if "需要登录" in line or "login" in line.lower():
                    self._error_message = "该视频需要登录账号才能下载"
                elif "-3007" in line:
                    self._error_message = "优酷视频需要登录账号，请先在浏览器登录"
                elif "geo-blocked" in line.lower() or "地区限制" in line:
                    self._error_message = "该视频受地区限制，无法下载"
                elif "copyright" in line.lower() or "版权" in line:
                    self._error_message = "该视频受版权保护，无法下载"
                elif "unavailable" in line.lower() or "不存在" in line:
                    self._error_message = "视频不存在或已被删除"
                else:
                    # 提取具体错误信息
                    error_start = line.find("ERROR:") + 7
                    self._error_message = line[error_start:].strip()
                print(f"[VideoDownload] 错误信息: {self._error_message}")
            else:
                print("[VideoDownload] 无法解析的输出，发送不确定进度")
            # 对于无法解析的输出，发送不确定进度
            self.progress.emit(-1, "N/A")
        except Exception as e:
            print(f"[VideoDownload] _parse_progress 异常: {type(e).__name__}: {e}")
            self.progress.emit(-1, "N/A")

    @Slot()
    def run(self):
        if not self._is_running:
            print("[VideoDownload] 操作被取消（运行标志已关闭）")
            self.finished.emit(False, "操作被取消")
            return

        url = self.task.parameters.get("url", str(self.task.input_file))
        if url.startswith("url://"):
            url = url[6:]
        output_template = str(self.task.output_file)
        output_dir = str(Path(output_template).parent)

        print("[VideoDownload] 开始下载:")
        print(f"[VideoDownload]   URL: {url}")
        print(f"[VideoDownload]   输出模板: {output_template}")
        print(f"[VideoDownload]   输出目录: {output_dir}")

        python_exec = sys.executable
        cmd = [
            python_exec,
            "-m",
            "yt_dlp",
            "-f",
            self.task.parameters.get(
                "format",
                "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080]/best",
            ),
            "--merge-output-format",
            "mp4",
            "-o",
            output_template,
            "--newline",
            "--progress-template",
            "%(progress_json)s",
            url,
        ]

        print(f"[VideoDownload] 命令: {' '.join(cmd)}")

        try:
            print("[VideoDownload] 启动子进程...")
            self._process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW
                if platform.system() == "Windows"
                else 0,
                cwd=output_dir,
            )
            print(f"[VideoDownload] 进程ID: {self._process.pid}")

            import threading

            def read_output():
                print("[VideoDownload] 开始读取输出...")
                line_count = 0
                for line in iter(self._process.stdout.readline, ""):
                    if not line:
                        print("[VideoDownload] 输出流结束")
                        break
                    if self._stop_requested:
                        print("[VideoDownload] 检测到停止请求，停止读取")
                        break
                    line_count += 1
                    print(f"[VideoDownload] 输出行 {line_count}: {line.strip()[:200]}")
                    self._parse_progress(line.strip())
                print(f"[VideoDownload] 读取结束，共 {line_count} 行")

            reader_thread = threading.Thread(target=read_output, daemon=True)
            reader_thread.start()

            print("[VideoDownload] 等待进程完成...")
            return_code = self._process.wait()
            print(f"[VideoDownload] 进程返回码: {return_code}")

            if self._stop_requested:
                print("[VideoDownload] 下载已取消")
                self.finished.emit(False, "下载已取消")
            elif return_code == 0:
                if self._already_downloaded:
                    print("[VideoDownload] 视频已下载过")
                    self.progress.emit(100, "N/A")
                    self.finished.emit(True, "视频已下载过")
                else:
                    print("[VideoDownload] 下载成功")
                    self.progress.emit(100, "N/A")
                    self.finished.emit(True, "下载成功")
            else:
                print(f"[VideoDownload] 下载失败，返回码: {return_code}")
                # 使用提取的友好错误消息
                if self._error_message:
                    self.finished.emit(False, self._error_message)
                else:
                    self.finished.emit(False, f"下载失败 (代码: {return_code})")

        except Exception as e:
            print(f"[VideoDownload] 异常: {type(e).__name__}: {str(e)}")
            if self._stop_requested:
                self.finished.emit(False, "下载已取消")
            else:
                self.finished.emit(False, f"未知错误: {str(e)}")


# ========== 网络视频下载对话框 ==========
class VideoDownloadDialog(MessageBoxBase):
    """网络视频下载配置对话框"""

    def __init__(self, parent=None):
        # 先初始化 url_list，避免事件过滤器出错
        self.url_list = None

        super().__init__(parent)
        self.urls: List[str] = []
        self.custom_output_folder: Optional[Path] = None
        self.output_mode = "default"

        self.titleLabel = TitleLabel("网络视频下载")
        self.subtitleLabel = BodyLabel(
            '直接添加视频链接，支持B站、CCTV等<a href="https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md">上千种</a>视频平台'
        )
        self.widget.setStyleSheet("""
            CardWidget {
                border: none;
                background-color: transparent;
            }
            SettingCardGroup {
                border: none;
                background-color: transparent;
            }
        """)
        self._init_ui()
        self.widget.setMinimumHeight(400)
        self.widget.setMinimumWidth(700)
        self.yesButton.setText("添加到队列")
        self.cancelButton.setText("取消")
        self.yesButton.setIcon(PhotoFontIcon("\ue710"))

    def _init_ui(self):
        while self.viewLayout.count():
            item = self.viewLayout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self.viewLayout.setContentsMargins(24, 24, 24, 24)
        self.viewLayout.setSpacing(16)

        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.subtitleLabel)

        # 链接列表卡片
        url_card = CardWidget(self)
        url_card_layout = QVBoxLayout(url_card)
        url_card_layout.setContentsMargins(16, 16, 16, 16)
        url_card_layout.setSpacing(12)

        # 列表标题和操作按钮
        header_layout = QHBoxLayout()
        header_layout.setSpacing(8)
        header_layout.addWidget(BodyLabel("视频链接"))

        # 添加按钮
        add_btn = PushButton("添加")
        add_btn.setIcon(PhotoFontIcon("\ue710"))
        add_btn.clicked.connect(self._add_url)
        header_layout.addWidget(add_btn)

        # 删除按钮
        del_btn = PushButton("删除选中")
        del_btn.setIcon(PhotoFontIcon("\ue74d"))
        del_btn.clicked.connect(self._delete_selected)
        header_layout.addWidget(del_btn)

        # 清空按钮
        clear_btn = PushButton("清空")
        clear_btn.setIcon(PhotoFontIcon("\ue74d"))
        clear_btn.clicked.connect(self._clear_all)
        header_layout.addWidget(clear_btn)

        header_layout.addStretch()
        url_card_layout.addLayout(header_layout)

        # 链接列表
        self.url_list = ListWidget()
        self.url_list.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.url_list.setAlternatingRowColors(True)
        # 支持粘贴
        self.url_list.installEventFilter(self)
        url_card_layout.addWidget(self.url_list, 1)

        # 输入框（用于粘贴）
        self.url_input = LineEdit()
        self.url_input.setPlaceholderText("粘贴视频链接后按 Enter 或点击添加按钮")
        self.url_input.returnPressed.connect(self._add_url_from_input)
        url_card_layout.addWidget(self.url_input)

        self.viewLayout.addWidget(url_card, 1)

        # 输出位置设置
        output_widget = QWidget()
        output_layout = QHBoxLayout(output_widget)
        output_layout.setContentsMargins(0, 0, 0, 0)
        output_layout.setSpacing(8)

        output_label = BodyLabel("输出位置:")
        output_label.setFixedWidth(70)
        output_layout.addWidget(output_label)

        self.output_mode_combo = ComboBox()
        self.output_mode_combo.addItems(["默认下载目录", "自定义文件夹"])
        self.output_mode_combo.currentIndexChanged.connect(self._on_output_mode_changed)
        output_layout.addWidget(self.output_mode_combo, 1)

        self.custom_folder_btn = PushButton("浏览")
        self.custom_folder_btn.clicked.connect(self._browse_output_folder)
        self.custom_folder_btn.setVisible(False)
        output_layout.addWidget(self.custom_folder_btn)

        self.viewLayout.addWidget(output_widget)

        # 自定义文件夹路径显示
        self.custom_folder_label = BodyLabel("未选择")
        self.custom_folder_label.setWordWrap(True)
        self.custom_folder_label.setVisible(False)
        self.viewLayout.addWidget(self.custom_folder_label)

    def eventFilter(self, obj, event):
        if self.url_list is None:
            return super().eventFilter(obj, event)
        if obj == self.url_list and event.type() == QEvent.Type.KeyPress:
            if event.matches(QKeySequence.StandardKey.Paste):
                clipboard = QApplication.clipboard()
                text = clipboard.text()
                if text:
                    urls = [line.strip() for line in text.split("\n") if line.strip()]
                    for url in urls:
                        self._add_url_item(url)
                return True
            elif event.key() == Qt.Key.Key_Delete:
                self._delete_selected()
                return True
        return super().eventFilter(obj, event)

    def _add_url(self):
        url = self.url_input.text().strip()
        if url:
            self._add_url_item(url)
            self.url_input.clear()

    def _add_url_from_input(self):
        self._add_url()

    def _add_url_item(self, url):
        if url and url not in self.urls:
            self.urls.append(url)
            item = QListWidgetItem(url)
            self.url_list.addItem(item)

    def _delete_selected(self):
        selected = self.url_list.selectedItems()
        for item in selected:
            url = item.text()
            if url in self.urls:
                self.urls.remove(url)
            self.url_list.takeItem(self.url_list.row(item))

    def _clear_all(self):
        self.urls.clear()
        self.url_list.clear()

    def _on_output_mode_changed(self, index):
        self.output_mode = "default" if index == 0 else "custom"
        self.custom_folder_btn.setVisible(index == 1)
        self.custom_folder_label.setVisible(index == 1)

    def _browse_output_folder(self):
        folder = QFileDialog.getExistingDirectory(
            self, "选择输出文件夹", str(Path.home())
        )
        if folder:
            self.custom_output_folder = Path(folder)
            self.custom_folder_label.setText(str(self.custom_output_folder))

    def get_tasks(self) -> List[ConversionTask]:
        if not self.urls:
            InfoBar.warning("警告", "请至少添加一个视频链接", parent=self).show()
            return []

        if self.output_mode == "default":
            output_folder = Path(__file__).parent.parent / "downloads"
        else:
            output_folder = self.custom_output_folder or Path.cwd()

        output_folder.mkdir(parents=True, exist_ok=True)

        tasks = []
        for url in self.urls:
            out_file = output_folder / "%(title)s.%(ext)s"
            tasks.append(
                ConversionTask(
                    format_name="video_download",
                    input_file=Path("url://" + url),
                    output_file=out_file,
                    parameters={"url": url},
                )
            )
        return tasks


# ========== 工具箱页面 ==========
class ToolboxInterface(QWidget):
    """工具箱：视频帧导出、NCM解码等"""

    def __init__(self, parent_window: "SuperFactoryWindow"):
        super().__init__()
        self.parent_win = parent_window
        self.setObjectName("toolboxInterface")
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        layout.addWidget(TitleLabel("工具箱"))
        layout.addWidget(BodyLabel("选择工具开始处理"))

        scroll = SmoothScrollArea()
        scroll.setStyleSheet("border: none; background: transparent;")
        scroll.viewport().setStyleSheet("background: transparent;")
        scroll.setWidgetResizable(True)

        container = QWidget()
        flow = FlowLayout(container, margin=12, spacing=12)

        # 视频帧导出卡片
        frame_card = FormatCard(
            "导出视频帧", icon_path=str(Path(__file__).parent / "assets" / "frames.png")
        )
        # 如果没有专门图标，可以用 SEGMDL2.TTF 字符
        frame_card.clicked.connect(self._on_frame_export)
        flow.addWidget(frame_card)

        ncm_card = FormatCard(
            "NCM 解码", icon_path=str(Path(__file__).parent / "assets" / "ncm.png")
        )
        ncm_card.clicked.connect(self._on_ncm_decode)
        flow.addWidget(ncm_card)
        info_card = FormatCard(
            "媒体信息", icon_path=str(Path(__file__).parent / "assets" / "info.png")
        )
        info_card.clicked.connect(self._on_media_info)
        flow.addWidget(info_card)
        sound_card = FormatCard(
            "播放完成音效",
            icon_path=str(Path(__file__).parent / "assets" / "sound.png"),
        )
        sound_card.clicked.connect(lambda _: self.parent_win._play_completion_sound())
        flow.addWidget(sound_card)

        # 网络视频下载卡片
        video_download_card = FormatCard(
            "网络视频下载", icon_path=str(Path(__file__).parent / "assets" / "down.png")
        )
        video_download_card.clicked.connect(self._on_video_download)
        flow.addWidget(video_download_card)

        container.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        scroll.setWidget(container)
        layout.addWidget(scroll, 1)

    def _on_video_download(self):
        dialog = VideoDownloadDialog(self)
        tasks = []
        if dialog.exec():
            tasks = dialog.get_tasks()
        dialog.deleteLater()
        for task in tasks:
            self.parent_win._add_task_to_list(task)
        self.parent_win._sync_tasks_from_list()

    def _on_frame_export(self):
        dialog = VideoFrameExportDialog(self.parent_win.ffmpeg_path, self)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        if dialog.exec():
            tasks = dialog.get_tasks()
            for task in tasks:
                self.parent_win._add_task_to_list(task)
            self.parent_win._sync_tasks_from_list()

    def _on_ncm_decode(self):
        dialog = NcmDecodeDialog(self)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        if dialog.exec():
            tasks = dialog.get_tasks()
            for task in tasks:
                self.parent_win._add_task_to_list(task)
            self.parent_win._sync_tasks_from_list()

    def _on_media_info(self):
        dialog = MediaInfoExportDialog(self)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        if dialog.exec():
            tasks = dialog.get_tasks()
            for task in tasks:
                self.parent_win._add_task_to_list(task)
            self.parent_win._sync_tasks_from_list()


def main():
    """应用程序主入口"""
    global setting_data
    log_dir = Path(tempfile.gettempdir()) / "SuperFactory" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f"superfactory_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

    logging.basicConfig(
        level=logging.ERROR,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        handlers=[
            logging.FileHandler(log_file, encoding="utf-8"),
        ],
    )
    logging.info("日志系统初始化完成，日志文件：%s", log_file)
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    sett_path = Path(__file__).parent / "setting.json"
    if sett_path.exists():
        try:
            with open(sett_path, "r", encoding="utf-8") as f:
                setting_data = json.load(f)
        except Exception:
            setting_data = {}
    else:
        setting_data = {}

    # 确保必要的键存在
    setting_data.setdefault("global_theme", "auto")
    setting_data.setdefault("theme_color", "#0078d4")
    setting_data.setdefault("shutdown_after_done", False)
    setting_data.setdefault("enable_sound", True)
    window = SuperFactoryWindow()
    window.show()
    sys.exit(app.exec())
