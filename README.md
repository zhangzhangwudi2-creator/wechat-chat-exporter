<div align="center">

# WeChat Chat Exporter · 微信 4.x 离线聊天记录导出器

**100% 本地离线运行 · 零进程注入 · 自动还原单字/颜文字发送人 · 支持多层嵌套转发全自动连抓**

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6?logo=windows&logoColor=white)](#)
[![WeChat](https://img.shields.io/badge/Target-WeChat%204.x-07C160?logo=wechat&logoColor=white)](#)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

</div>

---

## 为什么做这个工具？

微信 Windows 4.x（Qt 架构）打开「合并转发聊天记录」后，如果只用普通 UIA 或全屏 OCR 导出，通常会踩到三个顽固问题：

1. **发送人全部丢失**：微信 4.x UIA 节点只暴露正文和右侧时间戳，不暴露左侧浅灰色发送人昵称；而全屏 RapidOCR 又很容易漏掉极细的单字昵称（如 `A`、`Y`）或特殊符号颜文字昵称（如 `✧'ω'✧`）。
2. **带动画表情抓不到底**：只要最后几条里有一个会动的 GIF 表情，纯像素比对就会认为画面一直在变，导致工具在底部空转。
3. **多层嵌套转发点到手酸**：聊天记录里经常套娃多层 `[聊天记录]` 卡片，手动一个个点开、滚到底、保存、关掉极其耗时。

**WeChat Chat Exporter** 专为解决以上痛点设计：**全程不读内存、不注入微信进程、不联网上传任何数据**，只通过合法的 Windows UI Automation 与屏幕局部像素分析完成离线导出。

---

## 核心特性

- **UIA + 视觉表头聚类（独创发送人还原）**
  - 按 UIA 行矩形与右侧时间戳锚定每一条消息的顶部表头区，自动剔除左侧头像框，提取昵称二值墨迹块。
  - 按字形 `IoU` 自动聚类：整段数百条对话通常只需对 **2 个聚类** 各执行 1 次放大白边局部 OCR，再结合窗口标题（`Alice与Bob的聊天记录`）做双方补集映射——**哪怕一方是颜文字或生僻符号也能 100% 精准区分**。
  - 跨屏重叠去重支持边界容错与双向缺失发送人回填。
- **F9 全自动嵌套卡片连抓**
  - 鼠标悬停在含 `[聊天记录]` 卡片的列表/外壳窗口按 **F9**，工具自动识别右侧聊天区卡片、视觉定位气泡中心点击弹出、递归钻入多层嵌套壳子、导出叶子正文并自动关闭临时弹窗。
  - 基于「卡片名 + 缩略图」序列重叠去重，多张同名卡片（如连续多张 `Bob: [聊天记录]`）既不漏抓也不重复。
  - 严格保护初始已打开窗口与微信主窗（绝不发送 `ESC` 误触，绝不关闭主窗口）。
- **抗干扰自动触底与断窗保护**
  - UIA 模式下独立追踪文本与坐标签名，彻底免疫动画表情与滚动条淡出动画干扰。
  - 遇到懒加载卡顿自动执行 3 级升级重试（双倍滚轮 → `PageDown/PageUp` 兜底 → 强力滚动）。
  - 即使抓取中途误关微信窗口，也会自动保存已抓到的全部页面，绝不丢数据。
- **多格式导出 & 现代桌面界面**
  - 支持导出 **TXT**、**Markdown**、**JSON**（单段独立文件 + 汇总文件自动追加），实时彩色日志并自动落盘至 `exporter_run.log`。

---

## 界面与导出效果

| 主界面（实时瞄准与 F8/F9 热键日志） | 发送人聚类还原与多格式导出对比 |
| :---: | :---: |
| ![WeChat Chat Exporter GUI](assets/gui-preview.png) | ![发送人还原与多格式导出对比](assets/export-comparison.png) |

---

## 工作原理

```mermaid
flowchart LR
    A["F8 单窗 / F9 列表"] --> B{"包含嵌套 [聊天记录] 卡片?"}
    B -- "是" --> C["视觉定位气泡并点击弹出"]
    C --> D["递归进入子窗口 (最多 3 层)"]
    D --> E["导出完成后安全关闭临时子窗"]
    B -- "否 (叶子正文窗)" --> F["UIA 读文本/时间/行框 + 截图"]
    F --> G["表头墨迹 Patch 聚类 + 标题补集映射"]
    G --> H["跨屏重叠去重 + 3 级卡顿重试至触底"]
    H --> I["输出 TXT / Markdown / JSON"]
```

---

## 快速开始

### 1. 安装依赖

```bash
git clone https://github.com/zhangzhangwudi2-creator/wechat-chat-exporter.git
cd wechat-chat-exporter
pip install -r requirements.txt
```

自检本地环境是否就绪：

```bash
python -m wechat_exporter --check-env
```

### 2. 启动工具

双击根目录下的 **`run.bat`**，或运行：

```bash
python -m wechat_exporter
```

### 3. 快捷键与操作方式

| 操作 / 热键 | 适用场景 | 效果 |
| :--- | :--- | :--- |
| **F8** | 鼠标悬停在单个【聊天记录】子窗口或普通聊天窗口 | 自动滚动到底并去重导出（合并转发向下滚，普通聊天向上滚） |
| **F9** | 鼠标悬停在包含多个 `[聊天记录]` 卡片的列表或嵌套外壳窗口 | 自动逐张点开、递归连抓子窗口、导出后安全关闭临时弹窗（若当前本身是正文窗，自动切换为单窗完整抓取） |
| **扫已开子窗** | 手动点开了多个聊天记录窗口 | 依次切到前台批量导出 |
| **ESC** | 任意抓取过程中 | 随时急停并完整保存已抓到的内容 |

---

## 输出格式示例

工具默认保存在项目目录下的 `exports/` 文件夹（可在界面点击「更改...」自定义），同时生成单段文件与汇总文件 `all_merged_exports.*`。

### TXT 示例

```text
[2026年1月15日 20:25] Alice: [图片/表情]
[2026年1月15日 20:25] Alice: 这张图也太像了
[2026年1月15日 20:26] Bob: 哈哈哈哈确实
```

### Markdown 示例

```markdown
# Alice与Bob的聊天记录

- 导出时间: 2026-01-15 21:00:00
- 消息条数: 3
- 发言人: Alice, Bob

- **[2026年1月15日 20:25] Alice**: [图片/表情]
- **[2026年1月15日 20:25] Alice**: 这张图也太像了
- **[2026年1月15日 20:26] Bob**: 哈哈哈哈确实
```

---

## 项目结构

```text
wechat-chat-exporter/
├── wechat_exporter/
│   ├── __init__.py          # 版本元数据
│   ├── __main__.py          # python -m wechat_exporter 入口
│   ├── cli.py               # CLI 参数解析与环境自检 (--check-env / --version)
│   ├── gui.py               # 现代浅色卡片风 GUI + 终端彩色日志 + 单实例锁
│   ├── uia_capture.py       # UIA 抓取、触底判停、3 级卡顿重试、断窗落盘保护
│   ├── sender_resolver.py   # 表头墨迹 Patch 提取、IoU 聚类、单字/颜文字映射
│   ├── ocr_parser.py        # RapidOCR 离线识别、帧判重、跨屏重叠去重与发送人回填
│   ├── batch_crawler.py     # F9 嵌套卡片自动点开、缩略图序列去重与安全关窗
│   └── formatters.py        # TXT / Markdown / JSON 多格式输出与汇总追加
├── assets/
│   ├── gui-preview.png          # 脱敏桌面主界面截图
│   └── export-comparison.png    # 发送人聚类还原与导出格式对比图
├── tests/
│   └── test_exporter.py         # 9 组全离线自包含单元测试与回归测试（覆盖 16+ 核心与反例场景）
├── run.bat                  # Windows 一键启动脚本
├── requirements.txt
├── pyproject.toml
└── LICENSE
```

---

## 运行测试

所有测试均为本地合成截图与全 mock 自动化验证，不依赖任何真实微信会话：

```bash
python tests/test_exporter.py
```

---

## 隐私与合规声明

- 本项目**仅用于个人合法备份自己的聊天记录**。
- 全程仅通过 Windows 辅助功能接口（UI Automation）与局部图像文字识别完成读取，**不包含任何 DLL 注入、内存 Hook、协议破解或数据库解密逻辑**。
- 所有识别与导出均在本地完成，不发起任何外部网络请求。
