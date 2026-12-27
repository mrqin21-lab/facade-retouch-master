<p align="center">
  <img src="web/logo.png" width="88" alt="外墙精修大师" />
</p>

<h1 align="center">外墙精修大师（Facade Retouch Master）</h1>

一款专为**建筑外墙效果图设计师**打造的本地无损局部精修与 4K 画质增强工具，同时支持 **Windows** 与 **macOS**。

用 AI（如豆包等）渲染外墙白底素模时，光影氛围和庭院环境往往很真实，但浮雕、回字纹、窗框、福字、金属线条等细节容易被糊化或画歪。本工具让你把**酷家乐 / 建模 4K 原图**和 **AI 渲染图**一起拖进窗口，**拉个框就能把精准结构无损贴回去，同时自动融光影、去重影、保竖线笔直**。

---

## 核心亮点

- **双图智能识别**：一次拖入 2 张图（顺序随意），自动分辨哪张是白底原图、哪张是 AI 渲染图。
- **正立面 0° 保正对齐**：默认 `ortho_5dof` 算法从数学上锁定 `H[0, 1] === 0`，彻底杜绝罗马柱、窗框、回字纹被拉歪成梯形；同时保留「斜墙透视」模式应对斜拍侧墙。
- **2D 光照平面零重影融合**：采样选区外环干净墙面拟合光照与色度平面，彻底告别旧浮雕留下的淡灰重影；提供「融光影」与「保原色（适合金线、木柱）」双模式。
- **PS 式 60fps 半透明手动对齐**：遇到极端失真区域，可一键开启半透明对照（底层自动剔除旧补丁防重影），直接拖动位置、拉四边独立调宽调高，对边牢牢钉死。
- **4K GPU 超分 + 建筑通透度增强**：自动探测本机 [Upscayl](https://github.com/upscayl/upscayl)（Windows Vulkan / macOS Metal）实现 4K 超分；未安装 Upscayl 时自动回退高清放大算法，开箱即用。
- **极速工作流 & 跨平台**：
  - 4K 分层缓存 + OpenCV `libjpeg-turbo` 预览编码，调清晰度/微锐化丝滑不卡顿；
  - 一键复制到剪贴板，切去微信直接 `Ctrl+V` / `Cmd+V` 发送给客户；
  - 一键直存到记忆文件夹（支持 PNG 无损 / JPG 96%），自动按原图名命名；
  - 滑块、微移、重新对齐、切换对齐模式、整图清晰度全流程支持 `Ctrl+Z` / `Cmd+Z` 撤销。
- **100% 本地运行**：所有图片均在你的电脑本地处理，不上传任何云端服务器。

---

## 快速开始

### Windows

1. **安装 Python 3.10+**（如已安装可跳过）。
2. **创建虚拟环境并安装依赖**（在项目目录下打开命令行）：
   ```powershell
   python -m venv .venv
   .venv\Scripts\pip install -r requirements.txt
   ```
   > 如果你电脑里已有包含这些包的 Python 环境（例如某个 AI 工具的 `.venv`），也可以直接在项目根目录新建一个 `.python_path` 文件，里面写入 `pythonw.exe` 的完整路径即可复用。
3. **启动**：
   - 静默启动独立桌面窗口：双击 `launch.vbs`
   - 调试模式启动（查看控制台日志）：双击 `start.bat`

### macOS（支持 Apple Silicon M1–M4 与 Intel）

1. 确认已安装 Python 3.10+（可通过 [python.org](https://www.python.org/downloads/) 或 `brew install python` 安装）。
2. 首次使用给启动脚本加上执行权限并双击运行：
   ```bash
   chmod +x start_mac.command
   ```
   双击 `start_mac.command` 会自动创建 `.venv`、安装 `requirements.txt` 依赖，并自动拉起独立应用窗口（未安装 Chrome/Edge/Brave 时自动使用 Safari 打开）。

### 可选：启用 4K GPU 超分（Upscayl）

- 本工具支持自动探测默认安装位置的 **Upscayl**（Windows `Program Files` / `AppData`，macOS `/Applications/Upscayl.app`）。
- 如果你把 Upscayl 装在了自定义目录，复制 `config.example.json` 为 `config.json`，填入路径即可：
  ```json
  {
    "upscayl_bin": "你的 upscayl-bin 可执行文件完整路径",
    "upscayl_models_dir": "你的 models 文件夹完整路径"
  }
  ```

---

## 常用快捷键

| 操作 | Windows | macOS |
| :--- | :--- | :--- |
| 拖动画布 | 右键拖动 / 中键拖动 / `空格` + 左键 | 右键拖动 / `空格` + 左键 |
| 缩放画布 | 滚轮 | 滚轮 / 双指滑动 |
| 适合窗口 / 100% 原比例 | `0` / `1` | `0` / `1` |
| 抓手 / 矩形 / 多边形 / 画笔 | `V` / `R` / `P` / `B` | `V` / `R` / `P` / `B` |
| 按住看 AI 原图 | `\` | `\` |
| 按住半透明透视原图 | `Q` | `Q` |
| 选区微移（按住 Shift ×5） | `↑` `↓` `←` `→` | `↑` `↓` `←` `→` |
| 撤销 / 重做 | `Ctrl+Z` / `Ctrl+Y` | `Cmd+Z` / `Cmd+Shift+Z` |
| 复制成品到剪贴板（发微信） | `Ctrl+C` | `Cmd+C` |
| 一键保存到记忆目录 | `Ctrl+S` | `Cmd+S` |

---

## 目录结构

```text
├── app.py                # aiohttp 异步本地后端（跨平台 API 与缓存）
├── core/
│   ├── aligner.py        # 全局/局部正立面保正对齐引擎
│   ├── blender.py        # 2D 光照平面零重影融合引擎
│   └── upscaler.py       # 跨平台 Upscayl 4K 超分与建筑通透度增强
├── web/                  # 原生 HTML/CSS/JS 前端界面（无前端打包依赖）
├── launch.vbs            # Windows 静默启动脚本
├── start.bat             # Windows 调试启动脚本
├── start_mac.command     # macOS 一键启动脚本（自动建环境装依赖）
├── config.example.json   # 配置文件模板
└── requirements.txt      # Python 依赖清单
```

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源，欢迎自由使用、修改与分享。
