import io
import json
import random
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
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

# QFluentWidgets imports - official components only
from qfluentwidgets import (
    Action,
    BodyLabel,
    CardWidget,
    ComboBox,
    CommandBar,
    FluentIcon,
    FluentWindow,
    IconWidget,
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
)
from qfluentwidgets import Action as QAction

from . import ffmpeg_support

try:
    from PIL import Image

    HAS_PIL = True
except ImportError:
    HAS_PIL = False

HAS_ANI = False

import os
import platform

import comtypes.client as cc
import comtypes.gen.TaskbarLib as tbl

TBPF_NOPROGRESS = 0
TBPF_INDETERMINATE = 1
TBPF_NORMAL = 2
TBPF_ERROR = 4
TBPF_PAUSED = 8
taskbar = cc.CreateObject(
    "{56FDF344-FD6D-11d0-958A-006097C9A090}", interface=tbl.ITaskbarList3
)
taskbar.HrInit()


# ========== 数据模型 ==========
def get_format_category(format_name: str) -> str:
    """根据格式名返回类别：'video', 'audio', 'image', 'subtitle', 'other'"""
    fmt = format_name.lower()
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
    image_exts = {"jpg", "png", "bmp", "gif", "webp", "tiff", "jpeg", "ico", "svg"}
    subtitle_exts = {"srt", "ass", "ssa", "sub", "vtt"}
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


class DragDropWidget(QWidget):
    file_dropped = Signal(list)  # 投递的 Path 列表

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.accept()

    def dropEvent(self, event: QDropEvent):
        paths = []
        for url in event.mimeData().urls():
            f = Path(url.toLocalFile())
            if f.is_file():
                paths.append(f)
        if paths:
            self.file_dropped.emit(paths)
        event.accept()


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
        # 格式项：只匹配显示文本
        typ = item.data(Qt.UserRole)
        data = item.data(Qt.UserRole + 1)
        if typ == "tutorial" and isinstance(data, dict):
            # 教程：匹配标题+内容
            search_in = (data.get("title", "") + " " + data.get("content", "")).lower()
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
        spacing = self._hspacing if self._hspacing >= 0 else self.spacing()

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


class SevenZipWorker(QObject):
    """7-Zip 压缩/解压工作器"""

    finished = Signal(bool, str)
    progress = Signal(int)  # 0-100
    output_line = Signal(str)  # 实时输出

    def __init__(self, seven_zip_path: str, task: ConversionTask):
        super().__init__()
        self.seven_zip_path = seven_zip_path
        self.task = task
        self._process: Optional[subprocess.Popen] = None
        self._is_running = True

    def stop(self):
        self._is_running = False
        if self._process:
            self._process.terminate()

    @Slot()
    def run(self):
        if not self._is_running:
            self.finished.emit(False, "操作被取消")
            return

        # 从 task 中获取参数
        op = self.task.parameters.get("operation", "a")  # a 压缩, x 解压
        output = str(self.task.output_file)
        input_files = self.task.parameters.get("input_files", [])
        password = self.task.parameters.get("password", None)
        volume = self.task.parameters.get("volume", None)  # 分卷大小，如 100M
        level = self.task.parameters.get("level", None)  # 0-9
        solid = self.task.parameters.get("solid", None)  # 固实

        cmd = [self.seven_zip_path, op, output] + [str(f) for f in input_files]

        # 通用参数
        if password:
            cmd.insert(1, f"-p{password}")
        if level is not None:
            cmd.insert(1, f"-mx={level}")
        if volume:
            cmd.insert(1, f"-v{volume}")
        if solid is not None and op == "a":
            cmd.insert(1, "-ms=on" if solid else "-ms=off")

        # 额外：设置工作目录为输出文件所在目录（解压时可能用到）
        if op == "x":
            cmd.insert(1, f"-o{output}")

        self._process = None
        try:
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
            )

            # 解析 7z 输出中的进度
            percent_pattern = re.compile(r"(\d+)%")
            for line in self._process.stdout:
                if not self._is_running:
                    self._process.terminate()
                    self._process.wait()
                    self.finished.emit(False, "操作被取消")
                    return
                line = line.strip()
                if line:
                    self.output_line.emit(line)
                    m = percent_pattern.search(line)
                    if m:
                        self.progress.emit(int(m.group(1)))

            return_code = self._process.wait()
            if return_code != 0:
                self.finished.emit(False, "7z 执行失败，请检查参数或文件")
            else:
                self.progress.emit(100)
                self.finished.emit(True, "操作成功完成")
        except Exception as e:
            self.finished.emit(False, str(e))
        finally:
            self._process = None


class CompressParameterDialog(MessageBoxBase):
    def __init__(
        self, operation: str, format_name: str, seven_zip_path: str, parent=None
    ):
        """
        operation: "compress" 或 "extract"
        format_name: 显示名称，如 "ZIP"（内部使用 operation 区分）
        """
        super().__init__(parent)
        self.operation = operation
        self.format_name = format_name.upper()
        self.seven_zip_path = seven_zip_path
        self.input_files: List[Path] = []
        self.output_path: Optional[Path] = None
        self.password = ""
        self.volume = ""
        self.level = 5
        self.solid = True  # 固实，仅压缩时有效

        self.titleLabel = TitleLabel(
            f"{'压缩为' if operation == 'compress' else '解压'} {self.format_name}"
        )
        self._init_ui()
        self.widget.setMinimumWidth(720)
        self.yesButton.setText("添加到队列")
        self.cancelButton.setText("取消")
        self.yesButton.setIcon(FluentIcon.ADD)

    def _init_ui(self):
        # 清除原有内容
        while self.viewLayout.count():
            item = self.viewLayout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.viewLayout.setContentsMargins(24, 24, 24, 24)
        self.viewLayout.setSpacing(16)
        self.viewLayout.addWidget(self.titleLabel)

        # ===== 文件选择区域（与预设对话框一致）=====
        file_group = SettingCardGroup(
            "选择压缩包" if self.operation == "compress" else "选择压缩包"
        )
        file_card = CardWidget()
        file_layout = QVBoxLayout(file_card)
        file_layout.setContentsMargins(16, 16, 16, 16)
        file_layout.setSpacing(12)

        # 拖拽组件（使用 DragDropWidget）
        drag_container = DragDropWidget()
        drag_layout = QVBoxLayout(drag_container)
        drag_layout.setContentsMargins(0, 0, 0, 0)
        drag_layout.setSpacing(8)

        # 图标
        icon_label = QLabel()
        icon_path = Path(__file__).parent / "assets" / "drag.png"
        if icon_path.exists():
            pixmap = QPixmap(str(icon_path)).scaled(
                64, 64, Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
        else:
            pixmap = FluentIcon.DOCUMENT.icon().pixmap(48, 48)
        icon_label.setPixmap(pixmap)
        icon_label.setAlignment(Qt.AlignCenter)
        drag_layout.addWidget(icon_label)

        # 提示文字
        self.input_hint = BodyLabel("拖放文件或点击浏览")
        self.input_hint.setAlignment(Qt.AlignCenter)
        drag_layout.addWidget(self.input_hint)

        # 浏览按钮
        browse_btn = PushButton("浏览文件")
        browse_btn.setIcon(FluentIcon.FOLDER)
        browse_btn.clicked.connect(self._browse_input)
        drag_layout.addWidget(browse_btn, 0, Qt.AlignCenter)

        # 连接拖拽信号
        drag_container.file_dropped.connect(self._on_files_dropped)

        file_layout.addWidget(drag_container)

        # 文件列表
        self.input_list = ListWidget()
        self.input_list.setMaximumHeight(120)
        file_layout.addWidget(self.input_list)

        # 移除按钮
        remove_btn = PushButton("移除选中")
        remove_btn.setIcon(FluentIcon.DELETE)
        remove_btn.clicked.connect(self._remove_input_file)
        file_layout.addWidget(remove_btn, 0, Qt.AlignRight)

        file_group.addSettingCard(file_card)
        self.viewLayout.addWidget(file_group)

        # ===== 输出位置（与预设对话框相同的一行布局）=====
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
        self.custom_folder_btn.clicked.connect(self._browse_output_folder)
        self.custom_folder_btn.setVisible(False)
        output_layout.addWidget(self.custom_folder_btn)

        self.viewLayout.addWidget(output_widget)
        self.custom_folder_label = BodyLabel("未选择")
        self.custom_folder_label.setWordWrap(True)
        self.custom_folder_label.setVisible(False)
        self.viewLayout.addWidget(self.custom_folder_label)

        # ===== 参数区域（不再使用 SettingCardGroup）=====
        param_widget = QWidget()
        param_layout = QVBoxLayout(param_widget)
        param_layout.setContentsMargins(0, 8, 0, 0)
        param_layout.setSpacing(8)

        # 密码（源文件密码）
        pwd_layout = QHBoxLayout()
        pwd_layout.addWidget(BodyLabel("源文件密码:"))
        self.pwd_edit = LineEdit()
        self.pwd_edit.setPlaceholderText("如果源文件有密码，请输入")
        self.pwd_edit.setEchoMode(LineEdit.EchoMode.Password)
        pwd_layout.addWidget(self.pwd_edit)
        param_layout.addLayout(pwd_layout)

        if self.operation == "compress":
            # 压缩级别
            level_layout = QHBoxLayout()
            level_layout.addWidget(BodyLabel("压缩级别:"))
            self.level_spin = SpinBox()
            self.level_spin.setRange(0, 9)
            self.level_spin.setValue(5)
            self.level_spin.setSuffix(" 级")
            level_layout.addWidget(self.level_spin)
            level_layout.addStretch()
            param_layout.addLayout(level_layout)

            # 分卷大小
            vol_layout = QHBoxLayout()
            vol_layout.addWidget(BodyLabel("分卷大小:"))
            self.vol_edit = LineEdit()
            self.vol_edit.setPlaceholderText("例如 100M (留空不分卷)")
            vol_layout.addWidget(self.vol_edit)
            param_layout.addLayout(vol_layout)

            # 固实压缩
            solid_layout = QHBoxLayout()
            self.solid_switch = SwitchButton()
            self.solid_switch.setChecked(True)
            solid_layout.addWidget(BodyLabel("固实压缩"))
            solid_layout.addWidget(self.solid_switch)
            solid_layout.addStretch()
            param_layout.addLayout(solid_layout)

        self.viewLayout.addWidget(param_widget)
        self.viewLayout.addStretch()

    def _on_files_dropped(self, paths: List[Path]):
        for p in paths:
            self._add_file(p)

    def _remove_input_file(self):
        row = self.input_list.currentRow()
        if row >= 0:
            self.input_list.takeItem(row)
            del self.input_files[row]
            self.input_hint.setText(
                f"已添加 {len(self.input_files)} 个文件"
                if self.input_files
                else "拖放文件或点击浏览"
            )

    def _browse_input(self):
        if self.operation == "compress":
            files, _ = QFileDialog.getOpenFileNames(self, "选择要压缩的文件")
            for f in files:
                self._add_file(Path(f))
        else:
            file, _ = QFileDialog.getOpenFileName(self, "选择压缩包")
            if file:
                self._add_file(Path(file))

    def _add_file(self, path: Path):
        if path not in self.input_files:
            self.input_files.append(path)
            self.input_list.addItem(path.name)

    def _browse_output(self):
        if self.operation == "compress":
            ext = self.format_name.lower()
            file, _ = QFileDialog.getSaveFileName(
                self, "保存压缩包", filter=f"{self.format_name} (*.{ext})"
            )
            if file:
                self.output_path = Path(file)
                self.output_label.setText(str(self.output_path))
        else:
            folder = QFileDialog.getExistingDirectory(self, "选择解压目录")
            if folder:
                self.output_path = Path(folder)
                self.output_label.setText(str(self.output_path))

    def get_tasks(self) -> List[ConversionTask]:
        if not self.input_files or not self.output_path:
            return []
        params = {
            "operation": "a" if self.operation == "compress" else "x",
            "input_files": self.input_files,
        }
        if self.pwd_edit.text():
            params["password"] = self.pwd_edit.text()
        if self.operation == "compress":
            params["level"] = self.level_spin.value()
            vol = self.vol_edit.text().strip()
            if vol:
                params["volume"] = vol
            params["solid"] = self.solid_switch.isChecked()
        output_file = self.output_path
        if output_file.is_dir():
            # 取第一个输入文件的名字（去掉扩展名）加目标格式
            first_input = self.input_files[0]
            output_file = output_file / f"{first_input.stem}.{self.format_name.lower()}"
        task = ConversionTask(
            format_name=self.format_name,  # 用于显示
            input_file=self.input_files[0],  # 占位
            output_file=self.output_path,
            parameters=params,
        )
        return [task]


# ========== FFmpeg 工作线程（已修复线程安全问题） ==========
class FFmpegWorker(QObject):
    """FFmpeg 处理工作器，安全地运行在 QThread 中"""

    output = Signal(str)
    finished = Signal(bool, str)
    progress = Signal(int)  # 0-100

    def __init__(self, ffmpeg_path: str, task: ConversionTask):
        super().__init__()
        self.ffmpeg_path = ffmpeg_path
        self.task = task
        self._is_running = True
        self._process: Optional[subprocess.Popen] = None

    def stop(self):
        """请求停止工作"""
        self._is_running = False
        if self._process:
            self._process.terminate()

    def _get_duration(self, file_path: Path) -> float:
        """获取媒体文件时长（秒）"""
        try:
            cmd = [
                self.ffmpeg_path.replace("ffmpeg", "ffprobe")
                if "ffmpeg" in self.ffmpeg_path
                else "ffprobe",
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

        op = self.task.parameters.get("operation", "a")
        output = str(self.task.output_file)
        input_files = self.task.parameters.get("input_files", [])
        password = self.task.parameters.get("password", None)
        volume = self.task.parameters.get("volume", None)
        level = self.task.parameters.get("level", None)
        solid = self.task.parameters.get("solid", None)

        # ---------- 格式转换：解压 → 重打包 ----------
        if op == "convert":
            if not input_files:
                self.finished.emit(False, "没有输入文件")
                return
            src = str(input_files[0])
            import shutil
            import tempfile

            tmp_dir = tempfile.mkdtemp(prefix="sf_convert_")
            try:
                # 1. 解压到临时目录（使用密码）
                x_cmd = [self.seven_zip_path, "x", src, f"-o{tmp_dir}", "-y"]
                if password:
                    x_cmd.insert(1, f"-p{password}")
                self._run_command(x_cmd)

                # 2. 重新打包（临时目录下的所有内容）
                a_cmd = [self.seven_zip_path, "a", output, f"{tmp_dir}/*", "-y"]
                if level is not None:
                    a_cmd.insert(1, f"-mx={level}")
                if volume:
                    a_cmd.insert(1, f"-v{volume}")
                if solid:
                    a_cmd.insert(1, "-ms=on")
                else:
                    a_cmd.insert(1, "-ms=off")
                # 新包不设密码（若需要可在此增加 -pNEWPASS）
                self._run_command(a_cmd)

                self.progress.emit(100)
                self.finished.emit(True, "格式转换完成")
            except Exception as e:
                self.finished.emit(False, f"转换失败: {e}")
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            return

        # ---------- 普通压缩 / 解压 ----------
        cmd = [self.seven_zip_path, op, output] + [str(f) for f in input_files]
        if password:
            cmd.insert(1, f"-p{password}")
        if level is not None:
            cmd.insert(1, f"-mx={level}")
        if volume:
            cmd.insert(1, f"-v{volume}")
        if solid is not None and op == "a":
            cmd.insert(1, "-ms=on" if solid else "-ms=off")
        if op == "x":
            cmd.insert(1, f"-o{output}")

        self._process = None
        try:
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
            )
            percent_pattern = re.compile(r"(\d+)%")
            for line in self._process.stdout:
                if not self._is_running:
                    self._process.terminate()
                    self._process.wait()
                    self.finished.emit(False, "操作被取消")
                    return
                line = line.strip()
                if line:
                    self.output_line.emit(line)
                    m = percent_pattern.search(line)
                    if m:
                        self.progress.emit(int(m.group(1)))
            return_code = self._process.wait()
            if return_code != 0:
                self.finished.emit(False, "7z 执行失败，请检查参数或文件")
            else:
                self.progress.emit(100)
                self.finished.emit(True, "操作成功完成")
        except Exception as e:
            self.finished.emit(False, str(e))
        finally:
            self._process = None

    def _run_command(self, cmd: list):
        """执行命令，失败时抛出 RuntimeError"""
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW
            if platform.system() == "Windows"
            else 0,
        )
        out_lines = []
        for line in proc.stdout:
            line = line.strip()
            if line:
                self.output_line.emit(line)
                out_lines.append(line)
        ret = proc.wait()
        if ret != 0:
            raise RuntimeError("\n".join(out_lines[-5:]) or "返回码非0")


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


# ========== 格式卡片组件 ==========
class FormatCard(CardWidget):
    clicked = Signal(str)

    def __init__(
        self,
        format_name: str,
        icon: Optional[FluentIcon] = None,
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
            icon_widget = IconWidget(icon or FluentIcon.DOCUMENT, self)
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
        self.input_files: List[Path] = []
        self.output_mode = "source"
        self.custom_output_folder: Optional[Path] = None

        self.titleLabel = TitleLabel(f"预设 - {self.display_name}")
        self._init_ui()
        self.widget.setMinimumWidth(600)
        self.yesButton.setText("添加到队列")
        self.cancelButton.setText("取消")
        self.yesButton.setIcon(FluentIcon.ADD)

    def _init_ui(self):
        # 清除默认内容
        while self.viewLayout.count():
            item = self.viewLayout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self.viewLayout.setContentsMargins(24, 24, 24, 24)
        self.viewLayout.setSpacing(16)
        self.viewLayout.addWidget(self.titleLabel)

        # 文件选择区域（直接使用 CardWidget，样式与 CompressParameterDialog 一致）
        file_group = SettingCardGroup("选择媒体文件")
        file_card = CardWidget()
        file_layout = QVBoxLayout(file_card)
        file_layout.setContentsMargins(16, 16, 16, 16)
        file_layout.setSpacing(12)

        # 拖拽提示（复用 ParameterDialog 的拖拽区域）
        drag_container = QWidget()
        drag_container.setAcceptDrops(True)
        drag_container.dragEnterEvent = self._drag_enter_event
        drag_container.dropEvent = self._drop_event
        drag_layout = QVBoxLayout(drag_container)
        drag_layout.setContentsMargins(0, 0, 0, 0)
        drag_layout.setSpacing(8)

        icon_label = QLabel()
        icon_path = Path(__file__).parent / "assets" / "drag.png"
        if icon_path.exists():
            pixmap = QPixmap(str(icon_path)).scaled(
                64, 64, Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
        else:
            pixmap = FluentIcon.DOCUMENT.icon().pixmap(48, 48)
        icon_label.setPixmap(pixmap)
        icon_label.setAlignment(Qt.AlignCenter)
        drag_layout.addWidget(icon_label)

        self.input_hint = BodyLabel("拖放文件或点击浏览")
        self.input_hint.setAlignment(Qt.AlignCenter)
        drag_layout.addWidget(self.input_hint)

        browse_btn = PushButton("浏览文件")
        browse_btn.setIcon(FluentIcon.FOLDER)
        browse_btn.clicked.connect(self._browse_files)
        drag_layout.addWidget(browse_btn, 0, Qt.AlignCenter)

        file_layout.addWidget(drag_container)

        self.input_list = ListWidget()
        self.input_list.setMaximumHeight(120)
        file_layout.addWidget(self.input_list)

        remove_btn = PushButton("移除选中")
        remove_btn.setIcon(FluentIcon.DELETE)
        remove_btn.clicked.connect(self._remove_input_file)
        file_layout.addWidget(remove_btn, 0, Qt.AlignRight)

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

        self.viewLayout.addStretch()

    def _drag_enter_event(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.accept()

    def _drop_event(self, event: QDropEvent):
        for url in event.mimeData().urls():
            f = Path(url.toLocalFile())
            if f.is_file():
                self._add_file(f)
        event.accept()

    def _browse_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "选择媒体文件")
        for f in files:
            self._add_file(Path(f))

    def _add_file(self, path: Path):
        if path not in self.input_files:
            self.input_files.append(path)
            self.input_list.addItem(path.name)
        self.input_hint.setText(f"已添加 {len(self.input_files)} 个文件")

    def _remove_input_file(self):
        row = self.input_list.currentRow()
        if row >= 0:
            self.input_list.takeItem(row)
            del self.input_files[row]
            self.input_hint.setText(
                f"已添加 {len(self.input_files)} 个文件"
                if self.input_files
                else "拖放文件或点击浏览"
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

    def get_tasks(self) -> List[ConversionTask]:
        if not self.input_files:
            return []
        tasks = []
        for f in self.input_files:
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
class ParameterDialog(MessageBoxBase):
    """使用 MessageBoxBase 构建的 Fluent 风格配置对话框"""

    def __init__(self, format_name: str, ffmpeg_path: str, parent=None):
        super().__init__(parent)
        self.category = get_format_category(format_name)
        self.format_name = format_name
        self.ffmpeg_path = ffmpeg_path
        self.input_files: List[Path] = []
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
        self.yesButton.setIcon(FluentIcon.ADD)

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

        # 拖拽区域（紧凑）
        drag_container = QWidget()
        drag_container.setAcceptDrops(True)
        drag_container.dragEnterEvent = self._drag_enter_event
        drag_container.dropEvent = self._drop_event
        drag_layout = QVBoxLayout(drag_container)
        drag_layout.setContentsMargins(0, 0, 0, 0)
        drag_layout.setSpacing(8)

        icon_label = QLabel()
        icon_path = Path(__file__).parent / "assets" / "drag.png"
        if icon_path.exists():
            pixmap = QPixmap(str(icon_path)).scaled(
                64, 64, Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
        else:
            pixmap = FluentIcon.DOCUMENT.icon().pixmap(48, 48)
        icon_label.setPixmap(pixmap)
        icon_label.setAlignment(Qt.AlignCenter)
        drag_layout.addWidget(icon_label)

        self.input_hint = BodyLabel("拖放文件或点击浏览")
        self.input_hint.setAlignment(Qt.AlignCenter)
        drag_layout.addWidget(self.input_hint)

        browse_btn = PushButton("浏览文件")
        browse_btn.setIcon(FluentIcon.FOLDER)
        browse_btn.clicked.connect(self._browse_input_files)
        drag_layout.addWidget(browse_btn, 0, Qt.AlignCenter)

        input_card_layout.addWidget(drag_container)

        # 文件列表（允许拉伸以占用更多空间）
        self.input_list = ListWidget()
        self.input_list.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.input_list.setMinimumHeight(120)
        input_card_layout.addWidget(self.input_list, 1)  # stretch factor = 1

        # 移除按钮
        remove_btn = PushButton("移除选中")
        remove_btn.setIcon(FluentIcon.DELETE)
        remove_btn.clicked.connect(self._remove_input_file)
        input_card_layout.addWidget(remove_btn, 0, Qt.AlignRight)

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

    def _update_param_pages(self):
        """根据已添加的输入文件类型和输出格式类别，动态构建参数配置页"""
        # 清空原有页面
        while self.param_stacked.count():
            widget = self.param_stacked.widget(0)
            self.param_stacked.removeWidget(widget)
            widget.deleteLater()
        self.param_pivot.clear()
        self.param_widgets.clear()

        # 分析已添加文件的类型
        has_video_input = any(self._is_video_file(f) for f in self.input_files)
        has_audio_input = any(self._is_audio_file(f) for f in self.input_files)

        # 根据输出格式类别决定是否需要显示相应页面（即使没有输入文件）
        output_is_video = self.category == "video"
        output_is_audio = self.category == "audio"
        output_is_image = self.category == "image"

        # 最终决定是否创建各页面
        show_video_page = has_video_input or output_is_video
        show_audio_page = (
            has_audio_input or has_video_input or output_is_video or output_is_audio
        )

        # 创建视频页
        if show_video_page:
            video_page = self._create_video_param_page()
            self.param_stacked.addWidget(video_page)
            self.param_pivot.addItem(
                routeKey="video_params",
                text="视频参数",
                onClick=lambda: self.param_stacked.setCurrentWidget(video_page),
            )

        # 创建音频页
        if show_audio_page:
            audio_page = self._create_audio_param_page()
            self.param_stacked.addWidget(audio_page)
            self.param_pivot.addItem(
                routeKey="audio_params",
                text="音频参数",
                onClick=lambda: self.param_stacked.setCurrentWidget(audio_page),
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

    def _create_video_param_page(self) -> QWidget:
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

        # ---- 基础编码参数（原有）----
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

        # 分辨率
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
        self.resolution_same.checkedChanged.connect(
            lambda c: (self.width_spin.setDisabled(c), self.height_spin.setDisabled(c))
        )
        resolution_layout.addWidget(BodyLabel("宽:"))
        resolution_layout.addWidget(self.width_spin)
        resolution_layout.addWidget(BodyLabel("高:"))
        resolution_layout.addWidget(self.height_spin)
        resolution_layout.addWidget(self.resolution_same)
        resolution_layout.addStretch()
        self._add_row_to_card(card_layout, "分辨率", resolution_layout)
        self.param_widgets["s"] = (
            (self.width_spin, self.height_spin),
            self.resolution_same,
        )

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
        self, parent_layout: QVBoxLayout, label_text: str, row_layout: QHBoxLayout
    ):
        row_widget = QWidget()
        row = QHBoxLayout(row_widget)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        label = BodyLabel(label_text)
        label.setFixedWidth(100)
        row.addWidget(label)
        row.addLayout(row_layout)
        parent_layout.addWidget(row_widget)

    def _create_audio_param_page(self) -> QWidget:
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

        # 音频编码器
        codec_layout = QHBoxLayout()
        self.audio_codec_combo = ComboBox()
        # 填充常见音频编码器（可从 ffmpeg_support.query_encoders 获取，这里先硬编码）
        self.audio_codec_combo.addItems(
            ["aac", "mp3", "flac", "opus", "vorbis", "pcm_s16le"]
        )
        self.audio_codec_combo.setCurrentText("aac")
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

    def _drag_enter_event(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.accept()

    def _drop_event(self, event: QDropEvent):
        for url in event.mimeData().urls():
            file_path = Path(url.toLocalFile())
            if file_path.is_file():
                self._add_input_file(file_path)
        event.accept()

    def _browse_input_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "选择输入媒体文件")
        for f in files:
            self._add_input_file(Path(f))

    def _add_input_file(self, file_path: Path):
        processed_files = self._preprocess_cursor_file(file_path)
        for pf in processed_files:
            if pf not in self.input_files:
                self.input_files.append(pf)
                self.input_list.addItem(pf.name)
        self.input_hint.setText(f"已添加 {len(self.input_files)} 个文件")
        self._update_param_pages()

    def _remove_input_file(self):
        row = self.input_list.currentRow()
        if row >= 0:
            self.input_list.takeItem(row)
            del self.input_files[row]
            self.input_hint.setText(
                f"已添加 {len(self.input_files)} 个文件"
                if self.input_files
                else "拖放文件或点击浏览"
            )
        self._update_param_pages()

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

    def get_tasks(self) -> List[ConversionTask]:
        if not self.input_files:
            return []

        params = {}
        for key, (widget, cb) in self.param_widgets.items():
            if cb and cb.isChecked():
                params[key] = "same_as_source"
            else:
                if key == "s":  # 分辨率
                    width_spin, height_spin = widget
                    params["s"] = f"{width_spin.value()}x{height_spin.value()}"
                elif key == "hflip" and isinstance(widget, SwitchButton):
                    if widget.isChecked():
                        params["vf"] = "hflip"
                elif key == "vflip" and isinstance(widget, SwitchButton):
                    if widget.isChecked():
                        # 如果有多个滤镜需要用逗号连接，这里简化处理
                        existing = params.get("vf", "")
                        params["vf"] = (
                            f"{existing},vflip".strip(",") if existing else "vflip"
                        )
                elif key == "transpose":
                    idx = widget.currentIndex()
                    if idx == 1:
                        params["vf"] = "transpose=1"
                    elif idx == 2:
                        params["vf"] = "transpose=2"
                    elif idx == 3:
                        params["vf"] = "transpose=2,transpose=2"  # 180度
                elif key == "ss":  # start_time_picker
                    t = widget.time  # widget 是 TimePicker
                    if t != QTime(0, 0, 0):  # 判断用户是否设置了时间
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
                    # 与源相同则不设置
                elif key == "volume" and isinstance(widget, SpinBox):
                    val = widget.value()
                    if val != 100:
                        params["af"] = f"volume={val / 100.0}"
                elif key.startswith("meta_"):
                    # 元数据单独处理
                    meta_key = key[5:]  # 去掉 "meta_" 前缀
                    if widget.text().strip():
                        params[f"metadata:{meta_key}"] = widget.text().strip()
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

        tasks = []
        for input_file in self.input_files:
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


# ========== 主窗口 ==========
class SuperFactoryWindow(FluentWindow):
    """超级工厂主窗口"""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("SuperFactory")
        # self.resize(1400, 900)

        self.ffmpeg_path = ffmpeg_support.find_ffmpeg()
        self.pandoc_path = ffmpeg_support.find_pandoc()
        self.seven_zip_path = ffmpeg_support.find_7z()
        self.formats: Dict[str, Dict[str, object]] = {}
        self.tasks: List[ConversionTask] = []
        self.current_conversions: Dict[int, Tuple[FFmpegWorker, QThread]] = {}
        self.task_counter = 0
        self.is_converting = False

        setTheme(Theme.LIGHT)
        self._filters_installed = False
        self._categorized_formats = {}
        self._init_navigation()
        self._load_formats()
        self.setAcceptDrops(True)
        self.search_edit = None
        self.search_completer = None

    def _center_search_edit(self):
        """将搜索框置于标题栏中央"""
        tb = self.titleBar
        if tb and self.search_edit:
            w = self.search_edit.width()
            h = self.search_edit.height()
            x = (tb.width() - w) // 2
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

        # 添加教程项
        json_path = Path(__file__).parent / "assets" / "tutorials.json"
        if json_path.exists():
            try:
                with open(json_path, "r", encoding="utf-8") as f:
                    tutorials = json.load(f)
                for tut in tutorials:
                    title = tut.get("title", "")
                    if not title:
                        continue
                    item = QStandardItem(title)
                    item.setData("tutorial", Qt.UserRole)
                    item.setData(tut, Qt.UserRole + 1)  # 整个教程字典
                    self.search_model.appendRow(item)
            except:
                pass

    def _on_completer_index_activated(self, idx: QModelIndex):
        if not idx.isValid():
            return
        # 直接从索引获取存储的数据，无需 mapToSource
        typ = idx.data(Qt.UserRole)
        data = idx.data(Qt.UserRole + 1)
        if typ == "format":
            self._open_format_dialog(data)
        elif typ == "tutorial":
            self._show_tutorial(data)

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
        else:
            dialog = ParameterDialog(internal_name, self.ffmpeg_path, self)

        dialog.setAttribute(Qt.WA_DeleteOnClose)  # 关闭时自动清理
        if dialog.exec():  # 模态执行，内部拖拽照常工作
            tasks = dialog.get_tasks()
            for task in tasks:
                self._add_task_to_list(task)
            self._sync_tasks_from_list()
        return

    def _dialog_add_tasks(self, dialog):
        """从对话框提取任务并加入队列"""
        tasks = dialog.get_tasks()
        for t in tasks:
            self._add_task_to_list(t)
        self._sync_tasks_from_list()
        dialog.close()

    def _show_tutorial(self, tut: dict):
        title = tut.get("title", "帮助")
        content = tut.get("content", "")
        image_path = tut.get("image", None)

        mb = MessageBoxBase(self)
        mb.yesButton.setText("知道了")
        mb.cancelButton.setVisible(False)
        mb.titleLabel.setText(title)

        layout = QVBoxLayout()
        text_label = BodyLabel(content)
        text_label.setWordWrap(True)
        layout.addWidget(text_label)

        if image_path:
            img = Path(__file__).parent / "assets" / image_path
            if img.exists():
                pix = QPixmap(str(img)).scaledToWidth(400, Qt.SmoothTransformation)
                lbl = QLabel()
                lbl.setPixmap(pix)
                layout.addWidget(lbl)

        mb.viewLayout.addLayout(layout)
        mb.exec()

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
            FluentIcon.HOME,
            "首页",
            position=NavigationItemPosition.TOP,
        )

        self.settingsInterface = QWidget()
        self.settingsInterface.setObjectName("settingsInterface")
        self._build_settings_ui()
        self.addSubInterface(
            self.settingsInterface,
            FluentIcon.SETTING,
            "设置",
            position=NavigationItemPosition.BOTTOM,
        )
        self.vampireInterface = VampireInterface(self)
        self.vampireInterface.setObjectName("vampireInterface")
        self.addSubInterface(
            self.vampireInterface,
            FluentIcon.LABEL,  # 可以换一个合适的图标，比如 FluentIcon.TILES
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
            Action(
                FluentIcon.FOLDER,
                "打开输出文件夹",
                triggered=lambda: self._open_file_location(task.output_file),
            )
        )
        # 如果输出文件存在，添加“打开输出文件”
        if task.output_file.exists():
            menu.addAction(
                Action(
                    FluentIcon.DOCUMENT,
                    "打开输出文件",
                    triggered=lambda: self._open_file(task.output_file),
                )
            )
        menu.addSeparator()

        # 打开源文件位置及源文件
        menu.addAction(
            Action(
                FluentIcon.FOLDER,
                "打开源文件位置",
                triggered=lambda: self._open_file_location(task.input_file),
            )
        )
        menu.addAction(
            Action(
                FluentIcon.DOCUMENT,
                "打开源文件",
                triggered=lambda: self._open_file(task.input_file),
            )
        )
        menu.addSeparator()

        # 重新转换（仅对已完成/失败的任务显示）
        if task.status in ("completed", "failed"):
            menu.addAction(
                Action(
                    FluentIcon.SYNC,
                    "重新转换",
                    triggered=lambda: item.setCheckState(Qt.CheckState.Checked),
                )
            )
        # 删除任务
        menu.addAction(
            Action(
                FluentIcon.DELETE,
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
        self.command_bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)

        self.command_bar.addAction(
            QAction(FluentIcon.PLAY, "开始转换", triggered=self._start_conversions)
        )
        self.command_bar.addAction(
            QAction(FluentIcon.PAUSE, "停止", triggered=self._stop_conversions)
        )
        self.command_bar.addSeparator()
        self.command_bar.addAction(
            QAction(FluentIcon.CHECKBOX, "全选", triggered=self._select_all_tasks)
        )
        self.command_bar.addAction(
            QAction(FluentIcon.REMOVE, "全不选", triggered=self._deselect_all_tasks)
        )
        self.command_bar.addAction(
            QAction(
                FluentIcon.DELETE, "删除已选", triggered=self._remove_selected_tasks
            )
        )
        self.command_bar.addAction(
            QAction(FluentIcon.DELETE, "清空队列", triggered=self._clear_queue)
        )
        self.command_bar.addSeparator()
        self.command_bar.addAction(
            QAction(FluentIcon.SYNC, "刷新格式", triggered=self._load_formats)
        )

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
        self.pivot.currentItemChanged.connect(
            lambda key: self.stacked.setCurrentWidget(self.findChild(QWidget, key))
        )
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

    def _build_settings_ui(self):
        layout = QVBoxLayout(self.settingsInterface)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        layout.addWidget(TitleLabel("设置"))

        theme_group = SettingCardGroup("外观", self.settingsInterface)
        theme_switch = SwitchButton()
        theme_switch.checkedChanged.connect(
            lambda checked: setTheme(Theme.DARK if checked else Theme.LIGHT)
        )

        theme_card = CardWidget()
        theme_card_layout = QHBoxLayout(theme_card)
        theme_card_layout.setContentsMargins(16, 12, 16, 12)
        theme_card_layout.addWidget(BodyLabel("深色模式"))
        theme_card_layout.addStretch()
        theme_card_layout.addWidget(theme_switch)
        theme_group.addSettingCard(theme_card)
        shutdown_group = SettingCardGroup("系统", self.settingsInterface)
        self.shutdown_switch = SwitchButton()
        self.shutdown_switch.setChecked(False)
        shutdown_card = CardWidget()
        shutdown_card_layout = QHBoxLayout(shutdown_card)
        shutdown_card_layout.setContentsMargins(16, 12, 16, 12)
        shutdown_card_layout.addWidget(BodyLabel("全部任务完成后自动关机"))
        shutdown_card_layout.addStretch()
        shutdown_card_layout.addWidget(self.shutdown_switch)
        shutdown_group.addSettingCard(shutdown_card)
        layout.addWidget(theme_group)
        layout.addWidget(shutdown_group)
        layout.addStretch()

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
            "webp",
            "tiff",
            "ico",
            "svg",
        }
        preferred_sub_exts = {"srt", "ass", "ssa", "sub", "vtt"}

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
                    "s": "-1:480",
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
                    "s": "-1:1080",
                    "r": "30",
                    "crf": "23",
                },
                "mp4.png",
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

        # 第二步：确保常见扩展名即使不在 self.formats 中也显示（但会标记为不可用？）
        # 这里可以选择不添加，以免误导用户。我们只显示 FFmpeg 实际支持的格式。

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
            card = FormatCard(display_name, FluentIcon.DOCUMENT, icon_path=icon_path)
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
            if hasattr(self, "presets_data") and format_name in self.presets_data:
                dialog = PresetParameterDialog(
                    format_name, self.presets_data[format_name], self
                )
                dialog.setAttribute(Qt.WA_DeleteOnClose)
                if dialog.exec():
                    tasks = dialog.get_tasks()
                    for task in tasks:
                        self._add_task_to_list(task)
                    self._sync_tasks_from_list()
        else:
            # 原有逻辑
            real_format = self.sender().format_name
            dialog = ParameterDialog(real_format, self.ffmpeg_path, self)
            if dialog.exec():
                tasks = dialog.get_tasks()
                for task in tasks:
                    self._add_task_to_list(task)
                self._sync_tasks_from_list()

    def _add_task_to_list(self, task: ConversionTask):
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

    def _update_queue_counter(self):
        checked = sum(1 for t in self.tasks if t.is_checked)
        self.queue_counter.setText(f"{len(self.tasks)} 个任务 ({checked} 已选中)")

    def _on_task_clicked(self, item: QListWidgetItem):
        item.setCheckState(
            Qt.CheckState.Unchecked
            if item.checkState() == Qt.CheckState.Checked
            else Qt.CheckState.Checked
        )
        self._sync_tasks_from_list()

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
        checked = [t for t in self.tasks if t.is_checked]
        if not checked:
            self._show_info("无任务", "请先选中要转换的任务")
            return

        if not self.ffmpeg_path:
            self._show_error("错误", "未找到 FFmpeg")
            return

        if self.is_converting:
            self._show_warning("少女祈祷中", "已有转换任务进行中")
            return

        self.is_converting = True
        self.global_progress.setVisible(True)
        self.global_progress.setRange(0, len(checked))
        self.global_progress.setValue(0)

        for task in checked:
            self.task_counter += 1
            task_id = self.task_counter
            task._task_id = task_id  # ← 为任务分配临时 ID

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
            elif task.parameters.get("operation") in (
                "a",
                "x",
            ) or task.format_name.startswith(("compress:", "extract:")):
                worker = SevenZipWorker(self.seven_zip_path, task)
            else:
                worker = FFmpegWorker(self.ffmpeg_path, task)

            thread = QThread()
            worker.moveToThread(thread)

            thread.started.connect(worker.run)
            worker.finished.connect(self._on_conversion_finished)
            worker.progress.connect(
                lambda p, tid=task_id: self._on_task_progress(tid, p)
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
            self._update_queue_counter()
            InfoBar.success(
                "完成", "所有选中任务已转换完成", duration=5000, parent=self
            ).show()
            self._play_completion_sound()
            if hasattr(self, "shutdown_switch") and self.shutdown_switch.isChecked():
                self._shutdown_system()

    def _play_completion_sound(self):
        """播放完成提示音"""
        system = platform.system().lower()
        try:
            if system == "windows":
                import winsound

                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
            else:
                print("\a")
        except Exception:
            pass

    def _on_task_progress(self, task_id: int, percent: int):
        completed = sum(
            1 for t in self.tasks if t.status == "completed"
        )  # 如果状态有跟踪
        # 简单起见，用已完成转换的任务计数（通过 current_conversions 的删除间接知道）
        # 但更准确的是维护一个完成计数器。这里提供一个临时方案：
        total_checked = sum(1 for t in self.tasks if t.is_checked)
        if total_checked == 0:
            return
        finished_count = total_checked - len(self.current_conversions)
        overall = (finished_count + percent / 100.0) / total_checked * 100
        self.global_progress.setValue(int(overall))
        if hasattr(self, "taskbar_progress"):
            self.taskbar_progress.set_value(int(overall))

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
        self._show_info("已停止", "所有转换任务已停止")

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

        self.global_progress.setValue(self.global_progress.value() + 1)

        if not success:
            InfoBar.error("转换失败", message, duration=5000, parent=self).show()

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


class ScanWorker(QThread):
    """后台扫描线程"""

    result_ffmpeg = Signal(list)
    result_pandoc = Signal(list)
    finished_scan = Signal()

    def run(self):
        ffmpeg_list = []
        pandoc_list = []
        try:
            from . import ffmpeg_support

            ffmpeg_list = ffmpeg_support.scan_system_for_ffmpeg()
            pandoc_list = ffmpeg_support.scan_system_for_pandoc()
        except Exception:
            pass
        finally:
            self.result_ffmpeg.emit(ffmpeg_list)
            self.result_pandoc.emit(pandoc_list)
            self.finished_scan.emit()


class VampireInterface(QWidget):
    def __init__(self, parent_window: "SuperFactoryWindow"):
        super().__init__()
        self.parent_win = parent_window
        self.setObjectName("vampireInterface")
        self.scan_worker = None
        self._ffmpeg_cache = []
        self._pandoc_cache = []
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(20)

        layout.addWidget(TitleLabel("ヴァンパイア 模式"))
        layout.addWidget(
            BodyLabel(
                "从其他已安装软件中借用 ffmpeg / pandoc，无需自带庞大二进制文件。"
            )
        )

        # ---- FFmpeg 管理区域 ----
        ffmpeg_title = SubtitleLabel("FFmpeg 路径管理")
        layout.addWidget(ffmpeg_title)

        self.ffmpeg_list = ListWidget()
        self.ffmpeg_list.setMaximumHeight(150)
        self.ffmpeg_list.setAlternatingRowColors(True)
        layout.addWidget(self.ffmpeg_list)

        btn_row = QHBoxLayout()
        btn_scan = PushButton("重新扫描")
        btn_scan.clicked.connect(self.start_scan)
        self.status_label = BodyLabel("扫描状态：未开始")
        btn_row.addWidget(btn_scan)
        btn_row.addStretch()
        btn_row.addWidget(self.status_label)
        layout.addLayout(btn_row)

        # ---- Pandoc 管理区域 ----
        pandoc_title = SubtitleLabel("Pandoc 路径管理")
        layout.addWidget(pandoc_title)
        self.pandoc_list = ListWidget()
        self.pandoc_list.setMaximumHeight(150)
        layout.addWidget(self.pandoc_list)
        layout.addStretch()

        # 所有控件创建完毕后，一次性填充当前路径
        self._refresh_lists_from_scan([], [])  # 初始只显示当前使用的路径

    def _refresh_lists_from_scan(self, ffmpeg_paths, pandoc_paths=None):
        if pandoc_paths is None:
            pandoc_paths = []
        self.ffmpeg_list.clear()
        self._add_paths_to_list(
            self.ffmpeg_list,
            [self.parent_win.ffmpeg_path] + ffmpeg_paths,
            is_current=self.parent_win.ffmpeg_path,
        )
        self.pandoc_list.clear()
        self._add_paths_to_list(
            self.pandoc_list,
            [self.parent_win.pandoc_path] + pandoc_paths,
            is_current=self.parent_win.pandoc_path,
        )
        # 重新绑定点击事件（避免重复绑定，这里先断开所有已连接信号）
        try:
            self.ffmpeg_list.itemClicked.disconnect()
        except Exception:
            pass
        try:
            self.pandoc_list.itemClicked.disconnect()
        except Exception:
            pass
        self.ffmpeg_list.itemClicked.connect(
            lambda item: self._select_path(item, self.ffmpeg_list)
        )
        self.pandoc_list.itemClicked.connect(
            lambda item: self._select_path(item, self.pandoc_list)
        )

    def _add_paths_to_list(
        self, list_widget: ListWidget, paths: List[str], is_current: str
    ):
        added = set()
        for p in paths:
            if not p or p in added:
                continue
            added.add(p)
            text = p
            if p == is_current:
                text = f"{text} (当前)"
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, p)
            list_widget.addItem(item)

    def _select_path(self, item: QListWidgetItem, list_widget: ListWidget):
        path = item.data(Qt.UserRole)
        if list_widget is self.ffmpeg_list:
            self.parent_win.ffmpeg_path = path
            InfoBar.success(
                "切换成功", "FFmpeg 路径已更新", parent=self.parent_win
            ).show()
            self.parent_win._load_formats()
        else:
            self.parent_win.pandoc_path = path
            InfoBar.success(
                "切换成功", "Pandoc 路径已更新", parent=self.parent_win
            ).show()
            self.parent_win._load_formats()
        # 重新显示当前路径状态
        self._refresh_lists_from_scan(self._ffmpeg_cache, self._pandoc_cache)

    def start_scan(self):
        self.status_label.setText("扫描中...")
        self.scan_worker = ScanWorker()
        self.scan_worker.result_ffmpeg.connect(self._on_ffmpeg_scan_result)
        self.scan_worker.result_pandoc.connect(self._on_pandoc_scan_result)
        self.scan_worker.finished_scan.connect(
            lambda: self.status_label.setText("扫描完成")
        )
        self.scan_worker.start()

    def _on_ffmpeg_scan_result(self, paths):
        self._ffmpeg_cache = paths

    def _on_pandoc_scan_result(self, paths):
        self._pandoc_cache = paths
        self._refresh_lists_from_scan(self._ffmpeg_cache, self._pandoc_cache)


def main():
    """应用程序主入口"""
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)

    window = SuperFactoryWindow()
    window.show()
    sys.exit(app.exec())
