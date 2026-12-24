# 听歌学日语 · 等宽递进实验版 v1.6.7-test.2

这是独立的 `japanese-song-study-test`。它以正式版 v1.6.6 为基础，保留原声音轨、歌词核对和教学表内容，试验固定表宽和双表递进；本次修订不再把一个词或它的读音折成两行：

- **整首歌的表格一样宽。** 先分句并测量全部教学表，取最宽那张实际需要的外宽。短句也用这个宽度；列宽按单词、假名和注释需要分配，格内文字居中，不把多出的空白留给最后一列。**每一列的假名和单词分别保持单行**，包括完整复合词；语法和词义允许换行。放不下时先重分列宽，不截断或压小文字。
- **双表逐句递进，没有动画。** 上面读当前句，下面预读下一句。从上 43／下 44 到上 44／下 45 是一次同步替换，不是交错刷新。等下一句首词开唱；如果先前的尾音仍在，则待核实的收音再换。

仍在出片前为全曲决定单表或双表。只在某个段落反复长短交替不等于整首都适合双表；静态海报适当提高双表权重。阅读位默认在左下，遮挡重要画面时再考虑其它位置。表内已有歌词与翻译，不加罗马字行或重复字幕。详见[预排与验收](references/visual-layout.md)。

## 试用

解压实验版 ZIP，将内层 `japanese-song-study-test` 文件夹放入 `$HOME/.codex/skills/`。目录下应直接看到 `SKILL.md`。不要将它复制进正式版的 `japanese-song-study` 文件夹；两个名字可并存。本地 ZIP 即可试用，不必克隆正式仓库。打开新会话，上传自己的音频、可选海报或 MV：

> 用 $japanese-song-study-test 处理这份素材，做一个等宽教学表的原声视频，先预排全曲，再确定单表或上下双表。

需要 Python 3、Pillow、FFmpeg、ffprobe 和可显示中日文字的字体。可选的本地听写依赖见 [requirements-asr.txt](scripts/requirements-asr.txt)。包内不含歌曲、海报、模型或私人课程。见[完整制作流程](SKILL.md)。

## 验证

在仓库根目录运行以下命令。集成测试使用临时生成的测试素材，无须下载商业歌曲。

```sh
python -m unittest discover -s tests
python scripts/render_video.py --help
```

## 协议

本仓库的原创代码及文档按 [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE) 提供，协议来自 [the-shop/mitnc](https://github.com/the-shop/mitnc)，并非标准 MIT License。该协议不授予任何第三方歌曲、歌词、海报、视频、模型或字体的使用权；使用这些素材须遵守各自的权利与条款。
