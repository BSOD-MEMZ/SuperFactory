import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

VAMPIRE_SEARCH_ROOTS = [
    os.environ.get("ProgramFiles", "C:\\Program Files"),
    os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)"),
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"),
]

# 可能包含 ffmpeg 的软件目录关键词（不区分大小写）
FFMPEG_CANDIDATE_APPS = [
    "剪映",
    "Jianying",
    "CapCut",
    "希沃白板",
    "Seewo",
    "EasiNote",
    "OBS Studio",
    "OBS",
    "Shotcut",
    "Kdenlive",
    "HandBrake",
    "格式工厂",
    "FormatFactory",
    "FFmpeg",  # 如果用户自己安装了
]

PANDOC_CANDIDATE_APPS = [
    "Pandoc",
    "RStudio",
    "Anaconda",
    "MikTeX",
    "TexLive",
]


def scan_executable(
    candidate_dirs: List[Path], exe_name: str, max_depth: int = 3
) -> List[str]:
    """在给定目录列表中递归搜索 exe_name，深度 max_depth"""
    found = []
    for start_dir in candidate_dirs:
        if not start_dir.exists():
            continue
        for root, dirs, files in os.walk(start_dir):
            # 控制搜索深度
            depth = len(Path(root).relative_to(start_dir).parts)
            if depth > max_depth:
                dirs.clear()  # 不再向下遍历
                continue
            if exe_name in files:
                found.append(str(Path(root) / exe_name))
    return found


def scan_system_for_ffmpeg() -> List[str]:
    """吸血鬼模式：扫描常见软件目录寻找 ffmpeg.exe"""
    candidates = []
    for root in VAMPIRE_SEARCH_ROOTS:
        root_path = Path(root)
        if not root_path.exists():
            continue
        # 只搜索明确可能包含 ffmpeg 的软件目录
        for app_name in FFMPEG_CANDIDATE_APPS:
            # 尝试直接拼接常见子目录结构
            for sub in [app_name, app_name.lower(), app_name.capitalize()]:
                app_dir = root_path / sub
                if app_dir.exists():
                    candidates.append(app_dir)
                # 有时在 bin 或 tools 下
                for sub2 in ["bin", "tools", "ffmpeg", "ffmpeg/bin"]:
                    maybe = root_path / sub / sub2
                    if maybe.exists():
                        candidates.append(maybe)
    # 去重
    unique = list(set(candidates))
    return scan_executable(unique, "ffmpeg.exe", max_depth=2)


def scan_system_for_pandoc() -> List[str]:
    """吸血鬼模式：扫描常见软件目录寻找 pandoc.exe"""
    candidates = []
    for root in VAMPIRE_SEARCH_ROOTS:
        root_path = Path(root)
        if not root_path.exists():
            continue
        for app_name in PANDOC_CANDIDATE_APPS:
            for sub in [app_name, app_name.lower()]:
                app_dir = root_path / sub
                if app_dir.exists():
                    candidates.append(app_dir)
    unique = list(set(candidates))
    return scan_executable(unique, "pandoc.exe", max_depth=3)


def get_project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def find_pandoc() -> Optional[str]:
    """查找 pandoc 可执行文件"""
    return shutil.which("pandoc")


# 在 find_pandoc() 下方添加
def find_7z() -> Optional[str]:
    """查找 7z.exe，优先从项目目录，其次系统路径"""
    root = get_project_root()
    candidates = [
        root / "7z.exe",
        root / "bin" / "7z.exe",
        Path.cwd() / "7z.exe",
        Path.cwd() / "7z",
    ]
    for candidate in candidates:
        if candidate.exists() and candidate.is_file():
            return str(candidate)
    return shutil.which("7z") or shutil.which("7z.exe")


def find_ffmpeg() -> Optional[str]:
    root = get_project_root()
    candidates = [
        root / "ffmpeg.exe",
        root / "ffmpeg",
        root / "bin" / "ffmpeg.exe",
        root / "bin" / "ffmpeg",
        Path.cwd() / "ffmpeg.exe",
        Path.cwd() / "ffmpeg",
    ]
    for candidate in candidates:
        if candidate.exists() and candidate.is_file():
            return str(candidate)

    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg

    return None


def parse_formats(output: str) -> Dict[str, Dict[str, object]]:
    formats = {}
    pattern = re.compile(r"^\s*([ D\.])([ E\.])\s+(\S+)\s+(.*)$")
    for line in output.splitlines():
        match = pattern.match(line)
        if not match:
            continue

        demux_flag, mux_flag, name, desc = match.groups()
        if name == "D" or name.startswith("--"):
            continue

        formats[name] = {
            "input": demux_flag == "D",
            "output": mux_flag == "E",
            "desc": desc.strip(),
        }

    return formats


def query_formats(ffmpeg_path: str) -> Dict[str, Dict[str, object]]:
    if not ffmpeg_path:
        raise FileNotFoundError("ffmpeg executable not found.")

    result = subprocess.run(
        [ffmpeg_path, "-formats"],
        capture_output=True,
        text=True,
    )

    raw_output = result.stdout + "\n" + result.stderr
    formats = parse_formats(raw_output)
    if not formats:
        raise RuntimeError("No formats were parsed from ffmpeg output.")

    return formats


def query_encoders(
    ffmpeg_path: str, codec_type: str = "video"
) -> Dict[str, Dict[str, object]]:
    """Query available encoders (video or audio)."""
    if not ffmpeg_path:
        raise FileNotFoundError("ffmpeg executable not found.")

    result = subprocess.run(
        [ffmpeg_path, "-encoders"],
        capture_output=True,
        text=True,
    )

    raw_output = result.stdout + "\n" + result.stderr
    encoders = {}

    pattern = re.compile(r"^\s+E+\S*\s+(\S+)\s+(.*)$")

    for line in raw_output.splitlines():
        match = pattern.match(line)
        if not match:
            continue

        codec_name, desc = match.groups()
        if codec_type == "video" and any(
            kw in desc.lower()
            for kw in ["video", "h.264", "h265", "hevc", "vp", "mpeg"]
        ):
            encoders[codec_name] = {
                "name": codec_name,
                "desc": desc.strip(),
                "type": "video",
            }
        elif codec_type == "audio" and any(
            kw in desc.lower()
            for kw in ["audio", "aac", "mp3", "opus", "vorbis", "flac"]
        ):
            encoders[codec_name] = {
                "name": codec_name,
                "desc": desc.strip(),
                "type": "audio",
            }

    return encoders


def get_encoder_options(ffmpeg_path: str, encoder_name: str) -> Dict[str, str]:
    """Get common encoding options for an encoder."""
    if not ffmpeg_path:
        raise FileNotFoundError("ffmpeg executable not found.")

    result = subprocess.run(
        [ffmpeg_path, "-h", f"encoder={encoder_name}"],
        capture_output=True,
        text=True,
    )

    raw_output = result.stdout + "\n" + result.stderr
    options = {}

    pattern = re.compile(r"^\s+-([\w:]+)\s+(.*)$")

    for line in raw_output.splitlines():
        match = pattern.match(line)
        if not match:
            continue

        option_name, desc = match.groups()
        if any(
            kw in option_name.lower()
            for kw in [
                "b",
                "bitrate",
                "q",
                "quality",
                "r",
                "rate",
                "fps",
                "preset",
                "crf",
            ]
        ):
            options[option_name] = desc.strip()

    return options


def detect_hardware_encoders(ffmpeg_path: str) -> Dict[str, str]:
    """返回可用的硬件加速视频编码器，格式：{编码器名: 描述}"""
    if not ffmpeg_path:
        return {}
    try:
        result = subprocess.run(
            [ffmpeg_path, "-encoders"],
            capture_output=True,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        output = result.stdout + "\n" + result.stderr
        hw_encoders = {}
        # 匹配 ffmpeg -encoders 的输出行：前置空格，然后两个标志位，编码器名，描述
        pattern = re.compile(r"^\s+([ .])([ .])\s+(\S+)\s+(.*)$")
        for line in output.splitlines():
            match = pattern.match(line)
            if not match:
                continue
            type_flag, frame_flag, name, desc = match.groups()
            if type_flag == "V":  # V 表示视频编码器
                hw_patterns = [
                    "nvenc",
                    "amf",
                    "qsv",
                    "vaapi",
                    "videotoolbox",
                    "mfx",
                    "cuda",
                ]
                if any(p in name.lower() for p in hw_patterns):
                    hw_encoders[name] = desc.strip()
        return hw_encoders
    except Exception:
        return {}


# 硬件厂商优先级（数字越小越优先）
HW_PRIORITY = {
    "nvenc": 1,  # NVIDIA NVENC
    "videotoolbox": 2,  # macOS VideoToolbox
    "qsv": 3,  # Intel QuickSync
    "vaapi": 4,  # VAAPI (Linux)
    "amf": 5,  # AMD AMF
    "mfx": 6,  # Media SDK (oneVPL)
    "cuda": 7,  # CUDA (一般由 NVENC 覆盖)
}


def get_hw_encoder_info(encoder_name: str) -> tuple[str, int]:
    """
    返回 (友好名称, 优先级)
    未知硬件编码器返回原始名称+优先级 99
    """
    lower = encoder_name.lower()
    if "nvenc" in lower:
        return ("NVIDIA NVENC", 1)
    if "videotoolbox" in lower:
        return ("Apple VideoToolbox", 1)
    if "qsv" in lower:
        return ("Intel QuickSync", 3)
    if "vaapi" in lower:
        return ("VAAPI", 4)
    if "amf" in lower:
        return ("AMD AMF", 5)
    if "mfx" in lower:
        return ("Intel Media SDK", 6)
    if "cuda" in lower:
        return ("NVIDIA CUDA", 7)
    return (encoder_name, 99)


def select_best_hardware_encoder(hw_encoders: Dict[str, str]) -> Optional[str]:
    """
    从检测到的硬件编码器列表中选出最佳的一个。
    返回编码器原始名称 (如 'h264_nvenc')，如果没有则返回 None。
    """
    best = None
    best_priority = 999
    for enc in hw_encoders:
        _, priority = get_hw_encoder_info(enc)
        if priority < best_priority:
            best = enc
            best_priority = priority
    return best
