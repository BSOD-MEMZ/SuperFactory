"""
yt-dlp 视频下载示例 (独立脚本)
运行: python video_downloader.py
安装: pip install yt-dlp
需要 FFmpeg，请确保已安装并在 PATH 中（或与脚本同目录）
"""

import sys

import yt_dlp


def progress_hook(d):
    """
    进度回调函数
    d 是一个字典，包含当前下载的状态信息
    """
    if d["status"] == "downloading":
        # 获取百分比和速度
        percent = d.get("_percent_str", "N/A")
        speed = d.get("_speed_str", "N/A")
        eta = d.get("_eta_str", "N/A")
        # 通过回车符动态刷新同一行
        print(f"\r下载中: {percent} | 速度: {speed} | 剩余: {eta}", end="")
    elif d["status"] == "finished":
        print("\n下载完成，正在合并...")


def download_video(url: str, output_path: str = "./downloads/%(title)s.%(ext)s"):
    """
    下载指定URL的视频

    :param url: 视频网页链接
    :param output_path: 输出文件路径模板（支持占位符，如 %(title)s.%(ext)s）
    :return: 视频标题和时长（若获取成功）
    """
    ydl_opts = {
        "outtmpl": output_path,
        "progress_hooks": [progress_hook],
        # 格式选择：尝试 1080p mp4 + m4a 音频，合并为 mp4；否则选择最佳单个
        "format": "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080]/best",
        "merge_output_format": "mp4",  # 最终合并为 mp4 格式
        "quiet": True,  # 不输出 yt-dlp 自带的日志
        "no_warnings": True,
        # 如果需要登录某些网站（如B站高清），可取消注释并指定 cookie 文件
        # 'cookiefile': 'cookies.txt',
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            # extract_info 会返回视频元信息
            info = ydl.extract_info(url, download=True)
            title = info.get("title", "未知标题")
            duration = info.get("duration", 0)
            print(f"\n✓ 下载成功: {title}")
            print(f"  时长: {duration} 秒")
            return title, duration
    except yt_dlp.utils.DownloadError as e:
        print(f"\n✗ 下载错误: {e}")
    except Exception as e:
        print(f"\n✗ 未知错误: {e}")


if __name__ == "__main__":
    # 硬编码示例链接（替换成你需要的）
    # 例如: "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    video_url = "https://www.douyin.com/jingxuan?modal_id=7633651322524273947"

    # 若命令行传入了参数，使用参数作为 URL
    if len(sys.argv) > 1:
        video_url = sys.argv[1]

    # 调用下载函数
    download_video(video_url)
