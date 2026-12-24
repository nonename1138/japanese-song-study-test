# 用包内工具交付一次完整视频

以下从实验版 Skill 的根目录运行，Python 3、Pillow、FFmpeg、ffprobe 和中日文字体须已可用。示例文件名可替换；用户给定输出目录就使用那个目录。音频加海报时将 `song.mp4` 换为原音频，并在两次渲染命令中都加 `--background-image poster.jpg`。只有预览意图才止步于预览，不把草稿叫成片。

1. **建立输入。** 按[录音核对](lyric-sources.md)用 `inspect` 定位实际媒体、先从同一录音做好逐次独立复核，再用 `checklist` 生成 `lyric-checklist.json`。按[教学卡](teaching.md)写出对应 `lesson.json`。每次实唱需要已核起止，每次要换的卡需要可追溯起音；只有顺序、文本或自填的“verified”不足以正式出片。不要每次重新发明预排、配音、拼图或验证脚本。
2. **全曲预排，输出计划和样张，不编码。** 用新的样张目录。没有用户指定的布局就保持自动选型、原画叠表。需要小范围遮盖源字幕时，先实际检查有字帧和无字帧，再将同一遮盖参数用于两个阶段。若需重新预排，**计划文件与样张目录都换新名字**，避免覆写上次审核。

```sh
python scripts/render_video.py lesson.json song.mp4 --lyric-checklist lyric-checklist.json --preflight-only --save-layout-plan plan.json --sample-dir samples
```

3. **审阅，不是点通过。** 对比 `samples` 中编号对应的 `source-*.png`／`preview-*.png`，并对照清单回放这份原录音。保持原图构图和固定阅读区；检查最长、最高和最短卡、主角、残留字幕，重点听重复／尾段、长音和换句。看 `layoutPlan.timingEvidence` 的 `deliveryReady`、`timingAssurance` 和缺证据项：`layout-preview-only` 只可看样；`reviewed-cue-fallback` 不是逐词精度；`first-word-verified` 仍取决于所提供的听证真实。工具不能发现被两份同源草稿同时漏掉的句子。

   `samples/review.json` 是**画面和交接的审阅表**，与第 1 步的歌词复核 `review.json` 是两个文件，不能互相替换。初始为 `decision: "pending"`。在 `checks` 中分项写**实际看到／听到的观察**：`songAndRepeatedSections`（重复、应答、结尾是否逐次对应）、`cardAndSourcePlacement`（原画、锚点、最高卡和遮脸）、`burnedSubtitles`（字幕出现范围、是否仍重复）、`cueTransitions`（时点、前后卡号、首词或区段证据）。不要为四项复制同一句“通过”。样张不能代替回听；抽查不是全片逐帧目检。看不到／听不到所需内容就如实留待核查，不写 `accept`。需要修改时修清单／卡片／局部遮罩，换新样张目录重复第 2 步。四项实际审阅通过后才填 `decision: "accept"`；不修改样张、计划或绑定值。

4. **用已审计划正式编码。** 保留与预排相同的源、课程、清单、画幅、字体、海报、遮盖等选项；输出用新文件名。

```sh
python scripts/render_video.py lesson.json song.mp4 --lyric-checklist lyric-checklist.json --use-layout-plan plan.json --review-file samples/review.json --output study.mp4
```

5. **交付实际文件。** 检查实际返回路径和伴随的 `.receipt.json`，在目标目录打开成片，对照样张及数处带声交接。若发生封装回退，以渲染器返回的扩展名为准，不把 MKV 改名成 MP4。若用户要求另记歌名，在第 4 步命令末尾同时加 `--produced-list "目标目录/produced.txt" --song-name "已核歌名"`。由包内工具在成片通过核验后登记，保留已有记录且不重复追加；复读核实；不从样张或计划报告提前登记。若成片已有回执、唯独登记被中断，用 `python scripts/release_delivery.py --resume "成片.mp4"` 核验原成片并补登记，不重复编码。不要把媒体、歌词、课程、截图、监听记录或私人路径上传到公开仓库。

**失败时从哪一步重来？** 身份／歌词冲突 → 回到录音复核；缺实际时点 → 补清单，不改布局；长注释把表撑高 → 先精简注释或有依据地合列，再测全曲；重要画面被挡 → 看同帧原画、重挑固定阅读区／最小遮盖并重新出样；计划或样张与视频不一致 → 不交付，不复用旧确认，以当前输入重跑。说明检查对象、失败位置和下一步，不只报“未通过”。
