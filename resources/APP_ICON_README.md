# 桌面端图标

把自定义图标放在本目录，并命名为下面任意一种：

- `app_icon.ico`
- `app_icon.png`
- `app_icon.webp`

程序启动时会按上述顺序自动读取。没有自定义图标时，会继续使用原来的 `qgis.ico`。

说明：

- `webp` 可以作为 Qt 窗口图标使用，当前 PyQt 环境已支持。
- 如果后续要打包成 Windows 桌面快捷方式或 exe，建议同时准备 `app_icon.ico`，因为 Windows 外壳对 `.ico` 的兼容性最好。
