# AGENTS.md

给 AI 编码代理的项目说明。动手前请完整读一遍，尤其是「禁区」一节。

## 这是什么

「Codex 学科问答」：Windows 桌面常驻服务。用户在平板或手机的云笔记里新建题目，
本机监听器轮询目标文件夹，调用 Codex 生成解答，渲染成 1920×1080 的横版讲义图片，
再上传回同一文件夹。

监听器仍只有两个：

- `app/codex_watch.py`：`Codex学科问答 → 控制` 的普通学科题，以及标题以 `/` 或 `／`
  开头的项目控制、截屏、点击、按键和窗口指令。
- `app/subject_watch.py`：`Codex学科问答 → 学科` 下六科，每科各自续接 Codex 会话。

`scripts/watch_guard.py` 守护两个监听器，`scripts/install_autostart.py` 管理登录启动项。

## 运行环境

- **仅 Windows 10/11**。文件锁（msvcrt）、登录启动项（VBScript）和进程管理是 Windows 专有。
- Python 3.13（`py -3.13` 或 `%LOCALAPPDATA%\Programs\Python\Python313\python.exe`）。
- 依赖见 `requirements.txt`。
- 渲染需要本机 Edge 或 Chrome；`app/lecture_render.py` 通过 CDP 驱动，不依赖 Playwright。
- 用户数据不在仓库里，在 `%LOCALAPPDATA%\ZhongYuToolBox\`。仓库内任何路径都不要指过去。

## 常用命令

```powershell
$env:PYTHONPATH = ''

# 完整离线回归（不登录、不发消息、不碰系统设置）
python -B test_profile_isolation.py
python -B test_watch_guard.py
python -B test_codex_watch.py
python -B test_control_commands.py
python -B test_subject_context.py
python -B test_archive.py
python -B test_listener_reload.py
python -B test_network_resilience.py
python -B test_note_pages.py
python -B test_note_upload.py
python -B test_note_recovery.py
python -B test_lecture_readability.py

# 真实巡检（会登录并写入云笔记，谨慎）
python -B app/codex_watch.py --once
python -B app/subject_watch.py --once

# 自启状态
python -B scripts/install_autostart.py --status
```

跑 `--once` 前先确认用户是否允许动真实账号。当前三个监听进程可能正在运行，不要同时启动同名实例。

## 架构约定

1. **`app/remote_profile.py` 必须在任何业务模块之前导入。**
   它在业务模块前校验启动参数，并固定使用主账号数据目录。保留导入顺序以确保路径初始化完成。

2. **保留原有 `LOCALAPPDATA`。** 主账号路径统一走 `remote_profile.base_dir()`、
   `output_dir()` 和 `scoped_name()`。

3. **主账号数据兼容**：继续使用主账号原有的 `%LOCALAPPDATA%\ZhongYuToolBox`、登录启动项、锁、SQLite 状态和审计目录。SQLite 中保留既有 `default` 键，确保原会话和回执可续接。

4. **控制文件夹按标题分流。** 标题以 `/` 或 `／` 开头进入
   `app/control_commands.py` 指令模式；其余非 `【电脑】` 笔记作为独立普通题，没有上下文承接。
   两条分支都在首轮跳过存量，之后按笔记 ID 去重，最多 3 次尝试，审计写入
   `_out/codex-watch/answers/`。`/项目` 使用 `workspace-write`，可写仓库及本机按主账号配置的附加工作目录。打开已安装应用、资料目录、归档和重做由监听器按标题处理。项目模型不得自行操作云端、
   登录启动项或停止监听器；截屏、点击、按键由 `app/desktop_control.py` 直接操作本机桌面。
   指令回执成功生成后立即记入已见状态，上传失败只补发，不重复执行点击等副作用。
   项目会话按云笔记账号和控制目录续接。项目执行器提供学科验收题与预期，由监听器在对应学科投递单条 `【测试】项目验收-…`，读取关联回执并复核。项目回执末页附修改后的桌面截图。

5. **六科必须隔离且可续接。** 首题从 `codex exec --json` 的 `thread.started` 取会话 ID，
   同一自然日用 `codex exec resume` 指定同一 ID。按电脑本地日期，跨日首题新开会话；跨日或会话失效时只用该科最近八条审计摘要衔接，
   绝不能串到其他科目。首次巡检跳过已有题目；之后同一笔记的云端 `updateTime` 变化视为新一轮题目，沿用本科会话且仅处理该版本一次。

6. **回执只使用 Codex 自拟标题。** 六科学科回执使用 `【习题】自拟标题` 等分类前缀，错题显示错因或待重做题数，重做提醒使用 `【重做】`。控制文件夹的普通和项目回执命名为 `【电脑】Codex回复-自拟标题`。
   讲义保留 `Codex` 标识于左侧页眉区域，学科答案每页左下角显示生成时记录的模型名。上传失败时保留同一投递 ID 补发，不要重新问模型。

7. **网络证书兜底不能拆。** `app/zy_client.py` 只对主机匹配且底层明确是证书错误的
   云笔记 API 请求启用独立降级 opener。不要改成全局关闭证书校验，也不要影响 OSS。

8. **输出排版是共享的。** `app/lecture_assets/` 的 `lecture.css`、`lecture.js`、
   `figure.js` 同时影响控制与六科：
   - 「砚白」设计语言：正文思源宋体 470、18px，标题、加粗、表格和标签用思源黑体；公式沿用 KaTeX 字体。
   - 固定一套配色，不按笔记随机换色；朱砂只留给答案、结论和易错。左侧页边栏放页码、大纲和 Codex 标识。
   - 默认单栏；双栏只在 `REPLY_LAYOUT=columns` 时启用。伪标题、引导语与步骤/例/答/易错在 `structure()` 中识别。
   - 长短讲义统一使用正常模板，保留完整侧栏，不再按页数切换窄页码栏或右侧批注区。引出公式的短句与完整公式同页，避免“代入得”孤悬页末。
   - 英文句段包成 `.en` 交给 Source Serif 4（`fonts-latin/`），不要让中文字体排英文撇号；
     例句/释义/范文/译文在 `bilingual()` 中识别。
   - 公式 KaTeX + mhchem；结构式 RDKit；几何/受力/曲线 D3；正文 Markdown-it。
   - 表格按目标栏重算列宽；禁止 `word-break: keep-all`；英文按词边界换行。

9. **渲染管线**：`send_text.py` 准备数据 → `lecture_render.py` 启动无头浏览器 →
   页面内 `composeLecture()` 分页 → 截图 → `zy_upload.py` 上传。
   分页必须依赖真实 DOM 高度，不能用固定字数估算。
   页面规格为 1920×1080（16:9，与平板屏幕同比例）：版面固定 1100×618.75 CSS 像素，
   `lecture_render.py` 按 1920/1100 的设备缩放截图；上传时 `zy_upload.py` 经 `page_geom.py`
   按图片真实尺寸改写模板画布与图片框，不要手改模板 bin。

## 禁区

- 不要读写或复制 `%LOCALAPPDATA%\ZhongYuToolBox\` 下的真实凭据、token 或聊天记录；
  除非用户明确要求完成云端验收。
- 不要创建或删除计划任务、注册表 Run 项、开机启动项；只使用
  `scripts/install_autostart.py`。
- 不要停掉用户正在运行的 guard、control、subject 进程。必须操作时先核对 PID、
  创建时间、可执行路径和命令行。
- 不要按进程名批量结束进程。
- 不要对用户的云端笔记做批量删除、改名或覆盖。只动用户明确指定的单条笔记，
  操作前先核对 fileId 与标题。
- 归档仅按 `/归档 确认 批次号` 执行已读回的冻结清单，24 小时过期。首批最多 5 本，逐本核验并读回。完成撤销验收后用户需显式开放批量。具体规则见 `docs/学科笔记归档设计.md`。
- 不要在 `_out/` 之外生成临时图片；`zy_upload.recycle_paths()` 只回收 `_out/` 内文件。
- 不要在个人目录（桌面、下载、文档）做递归删除或整理。
- 不要恢复旧版控制入口或旧指令语义。

## 提交前

- 跑上面列出的全部离线测试，必须全绿。
- 修改讲义排版后，用新的离线渲染进程重新生成代表性页面，并核对实际换行和分页。每次回执都会启动渲染进程读取当前排版资源。
- 本机维护时，每次完成一轮改动并验证通过后，主动重启当前运行的控制和学科监听器各一次。等在办任务完成，按「禁区」核对进程身份，保留运行中的 guard，由它拉起监听器。核实新 PID 和对应的监听锁后再报告完成。云端 `/项目` 执行器仍须遵守其权限边界。
- 改了渲染相关文件，控制与学科各做一次真机回执，确认自拟标题、Codex 页脚、
  `mathErrors=[]`、`overflow=0`。
- 全仓扫描活动文件，不得出现旧版控制入口或它们的说明。
- 不要把 `build/`、`dist/`、`_out/`、`__pycache__/` 带进提交。
