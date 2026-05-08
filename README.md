# SuperFactory

Fluent-style FFmpeg format factory GUI built with PySide6 and QFluentWidgets.

## Features

- Video/audio format conversion using FFmpeg
- Document conversion using Pandoc
- File compression/decompression using 7-Zip
- Network video download using yt-dlp

## Requirements

- Python >= 3.10
- PySide6 >= 6.6
- PySide6-Fluent-Widgets >= 1.11.0
- yt-dlp (for video download feature)

## Installation

```bash
pip install -r requirements.txt
```

## Usage

```bash
python main.py
```

## Build

```bash
pyinstaller main.py --onefile --windowed
```
