\[build-system\] requires = \["setuptools\>=61", "wheel"\] build-backend
= "setuptools.build_meta"

\[project\] name = "superfactory" version = "0.1.0" description =
"Fluent-style FFmpeg format factory GUI built with PySide6 and
QFluentWidgets." readme = "README.md" requires-python = "\>=3.10"
dependencies = \[ "PySide6\>=6.6", "uv\>=0.11",
"PySide6-Fluent-Widgets\>=1.11.0",
"PySideSix-Frameless-Window\>=0.8.0"\]

\[project.scripts\] superfactory = "superfactory.\_\_main\_\_:main"

\[tool.uv\] package = "superfactory" scripts = { superfactory =
"superfactory.\_\_main\_\_:main" }
