# 抠图工具 · 视频序列帧输出

Windows 桌面工具：可输入视频或由多张图片组成的序列，按背景色抠图、裁剪及缩放，并导出图像序列或 GIF 预览。抠图不需要下载 AI 模型，纯色背景通常更好处理。

## Windows x64 下载

[下载 v2.5.1 便携版](https://github.com/catxuan-design/Video-Matting-Frame-Exporter/releases/tag/v2.5.1-windows)

1. 完整解压，双击「抠图工具_视频序列帧输出.exe」；不要移走 `program` 目录。
2. 选择视频或图片序列，调整背景色／透明边缘、范围、尺寸等参数，再选择输出位置。
3. 本包不含 FFmpeg DLL。视频解码依赖 Windows 上可用的编解码器；打不开的视频可以先转成常见格式，或输入图片序列。界面需要 Microsoft Edge WebView2 Runtime。

使用合成素材验证：颜色抠图（背景透明且前景不透明）、同版 OpenCV 在禁用 FFmpeg 后用 Windows Media Foundation 解码测试 MP4。未重新运行生产 GUI。附件附 SHA-256，第三方许可见 [THIRD-PARTY.md](THIRD-PARTY.md)。

## 从源码开发

在 Windows x64 上使用 Python 3.11，安装 `requirements-lock.txt`，运行 `start.bat`；运行 `build.bat` 会在源码目录生成独立目录型构建。默认构建环境的 OpenCV wheel 含有独立 FFmpeg 插件，本页发布包保留 Windows 编解码路径、不附该插件。可在 PowerShell 中先设 `$env:OPENCV_VIDEOIO_PRIORITY_FFMPEG='0'`，再运行 `python -m unittest test_release_smoke -v` 检查相同的解码路径；测试先用独立的开发环境进程生成合成 MP4。

