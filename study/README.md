# 学习资料

这里放教材、讲义、真题原文。**桌宠不会自动读取它们**，而是需要时用
`search_study` 按相关度检索，再用 `read_file` 续读原文，所以可以放很多，
不占对话预算。

## 和 pack 的分工

| | 放什么 | 什么时候被读到 |
|---|---|---|
| `.personai/packs/learning/` | 考纲要点、答题策略、易错清单 | 聊到相关话题自动注入，**每篇只读前两千字** |
| `study/`（这里） | 教材、讲义、真题原文 | 桌宠按需检索，不占预算 |

判断标准：**短而精、每轮都该知道的放 pack；又长又细、用到才查的放这里。**

## 桌宠怎么查

- `search_study`：把每篇按段落切成几百字的块，用 BM25 打分（中文按二字滑窗分词），
  返回最相关的几块，带 `路径:行号` 和 ingest 写入的来源页码。可按科目目录名过滤。
- 结果不够就 `read_file` 从那一行往后读。
- 索引在内存里按文件 mtime 缓存，改了资料下一次查询自动重建，不需要重启。
- pack 里的 `skills/answer-from-textbook.md` 告诉桌宠这套流程：先查、换词再查、
  注明来源、教材没有就直说。

## 怎么把 PDF 转进来

三种方式，效果一样：

**拖进去（最省事）**：把 PDF 或整个文件夹拖到桌宠或聊天框上，输入框会预填
「把这些资料导入学习库，科目是 ？」，问号已选中，敲科目名回车。桌宠会问你
确认一次，然后转换。

**跟它说**：直接说「把 D:\资料\高数 导入学习库，科目数学」。

**命令行**（批量或想看详细输出）：

```
uv run --locked python tools\study_ingest.py "你的资料目录" --subject 数学
```

- `--subject` 决定落到哪个子目录：数学 / 英语 / 计算机基础 / 英语阅读
- 一个 PDF 会按长度切成多篇，每篇标注来源和页码，方便引用
- 支持 `.pdf` 和 `.md`
- 加 `--dry-run` 只看计划不写盘

转换后桌宠就能搜到里面的内容了，不需要重启。

未指定集合时，新资料默认存入 `study/学习/<科目>/`；`--out` 可指定其他集合目录。
已有集合保持原名和位置，检索会遍历 `study/` 下的所有集合。个人教材和学习目标留在本地，
仓库只维护通用示例。自定义学习包请复制到新的本地目录，并修改 `pack.json` 的 id；
不要把个人内容写进版本控制中的示例包。

## 默认导入目录

```
study/学习/
  数学/
  英语/
  计算机基础/
  英语阅读/
```

## 注意

扫描版 PDF 抽不出文字，需要先 OCR。转换时如果报「没抽出任何文字」就是这种，
用别的工具先 OCR 一遍再转。

## PDF 引擎：数学资料装 MinerU

默认的 pypdf 只抽文字层，公式、上下标、双栏排版会乱成一团（实测高数真题
`f(x)=x²−3x+3` 抽成 `33 2 xxy`，选项 `A. −1` 抽成 `.A 1`）。数学、物理这类
带公式的资料要装 MinerU：它做版面分析和公式识别，公式转成 LaTeX，双栏按阅读
顺序输出，扫描版也能 OCR。

```powershell
powershell -ExecutionPolicy Bypass -File tools\setup_mineru.ps1          # CPU 版
powershell -ExecutionPolicy Bypass -File tools\setup_mineru.ps1 -Gpu     # 有 NVIDIA 显卡装这个，快很多
```

- 装进独立的 `venv-mineru/`（MinerU 在 Windows 只支持 Python 3.10-3.12，和主环境的 3.13 不兼容）。
- 首次转换会从 modelscope 下载约 1-2GB 模型，之后不再下载。
- 装好后不用改配置：导入时自动检测到就用它，每篇笔记的来源行会标「引擎：MinerU」或「引擎：pypdf」。
- MinerU 失败（超时、显存不够）会自动回退 pypdf 并在导入结果里提示，这时公式可能不对。

`app-config.json` 的 `study` 段可调：

```json
{
  "study": {
    "pdfEngine": "auto",            // auto / mineru / pypdf
    "mineruCommand": "",            // 留空自动找 venv-mineru；也可填别处安装的 mineru.exe
    "mineruBackend": "pipeline",    // pipeline 最稳（CPU 可跑）；hybrid-engine 更准但要 8GB 显存
    "mineruTimeoutSeconds": 1800
  }
}
```
