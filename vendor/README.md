# Bundled scrcpy / 内置 scrcpy

[`scrcpy-win64-v5.1.zip`](scrcpy-win64-v5.1.zip) is the unmodified [Genymobile scrcpy 5.1 release for Windows x64](https://github.com/Genymobile/scrcpy/releases/tag/v5.1). It includes ADB, scrcpy-server, FFmpeg, SDL and libusb. The [scrcpy Apache 2.0 license](LICENSE-scrcpy.txt) comes from the archive. The bundled components retain their respective licenses.

[`scrcpy-win64-v5.1.zip`](scrcpy-win64-v5.1.zip) 是 [Genymobile 官方发布的 scrcpy 5.1 Windows x64 原始压缩包](https://github.com/Genymobile/scrcpy/releases/tag/v5.1)，包含 ADB、scrcpy-server、FFmpeg、SDL 和 libusb 等组件。[scrcpy 的 Apache 2.0 许可证](LICENSE-scrcpy.txt)来自该压缩包，各组件保留各自的许可证。

## SHA-256

Compare with the [upstream checksums](https://github.com/Genymobile/scrcpy/releases/download/v5.1/SHA256SUMS.txt) or run the following command from the project root.

可对照[官方校验清单](https://github.com/Genymobile/scrcpy/releases/download/v5.1/SHA256SUMS.txt)，也可在项目根目录运行以下命令查看本地哈希。

```powershell
Get-FileHash -Algorithm SHA256 .\vendor\scrcpy-win64-v5.1.zip
```

```text
c605b06a5875f54dcceecc499dcee0eca0e3102ecfacf738660c12dbcbdc78d4
```

On Windows, [runtime.py](../runtime.py) verifies the archive and extracts it into `.runtime/`. Only the explicit `--download` option fetches a replacement. On other systems it uses native executables on `PATH`.

在 Windows 上，[runtime.py](../runtime.py) 会校验压缩包并解压到 `.runtime/`。仅显式传入 `--download` 时才会重新下载。其他系统会使用 `PATH` 中的原生可执行文件。
