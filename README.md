# Codex 学科问答使用说明

把云笔记当作提问和控制入口：在平板或手机上新建笔记，本机监听器调用 Codex 解题，把答案排版成
1920×1080 的横版讲义图片，再回传到同一文件夹。控制文件夹还支持以 `/` 开头的项目修改、
截屏、点击和按键指令。整个过程不需要安装手机 App，也不需要登录网页版。

## 云端目录

```
Codex学科问答/
  控制/       普通学科题、笔记电子化和控制指令
  学科/
    语文/     六科各自维护一条 Codex 对话
    数学/
    英语/
    物理/
    化学/
    生物/
```

`Codex学科问答` 及其子目录必须唯一。监听器首次运行会补建缺少的目录，并为已有笔记建立基线。

## 把手写笔记电子化

在 `控制` 或任一学科子目录中新建笔记，标题写 `/笔记电子化`，也可以加主题，例如 `／笔记电子化 牛顿运动定律`。
把要整理的手写页或照片放进同一本笔记，保存并同步全部页面。监听器按页序读取原稿，整理稿按正文长度分页，同一本回执可以超过八页。
Codex 逐页整理文字、公式、批注和图表，在难点处补充讲解或带标注的配图。可从上下文还原的内容标为「推定补全」，有歧义的数字或符号标为「待核对」并附页码。
整理稿作为一条新的讲义图片笔记回到原文件夹，原稿保留。在学科目录里，还可以新建笔记继续追问这份整理稿。

控制和六科学科目录中的新电子化请求都会先收到 `【电脑】笔记电子化请求已收到-…`。签收失败会重试；签收后请等待队列处理及本条笔记的全部页面同步。若在学科目录一直看不到签收，请核对所在目录及笔记标题；`资料 → 数学` 用于归档。控制目录中已经处理过或首次巡检时跳过的笔记不会因编辑而重跑，请把原稿放入新建的 `/笔记电子化` 笔记再同步；学科目录已处理笔记的 `updateTime` 改变后会作为新一轮请求处理。

## 在控制文件夹提问或控制项目

1. 在 `Codex学科问答 → 控制` 中直接新建笔记。
2. 题目可写在标题或正文中，跨页条件可放在同一本笔记里。
3. 保存并同步后，监听器按 `updateTime` 逐题作答。
4. 同目录会出现 `【电脑】Codex回复-自拟标题`，打开即可看到完整解答。

标题不以 `/` 或 `／` 开头的非 `【电脑】` 笔记，都只当普通题目处理。首轮会跳过已有存量笔记，
之后按笔记 ID 和更新时间去重。需要新答案或再次执行指令时请新建笔记，修改旧笔记不会重跑。

### 项目控制指令

标题以 `/` 或 `／` 开头时进入指令模式。标题后的文字和笔记页面图都会交给本机 Codex。

| 指令 | 作用 |
| --- | --- |
| `/帮助` | 回传指令说明 |
| `/搜索 [重点]` | 逐页读取本条笔记中的网址、语句或信息线索，联网查证后回传结论和来源网址 |
| `/项目 <要求>` | 在仓库和该账号配置的附加工作目录执行修改，也可把要求写进页面 |
| `/项目 打开程序 记事本` | 打开记事本、计算器或 Program Files 内指定绝对路径的 `.exe`，回传启动 PID |
| `/项目 建立六科资料目录` | 补齐当前云账号的资料目录，逐科读回并核对 ID |
| `/项目 归档笔记 数学 文件ID 完整标题` | 将 ID 与标题均匹配的一本笔记归档至已有的 `资料 → 数学` |
| `/窗口` | 列出可见窗口、短 ID 与尺寸 |
| `/截屏` | 截取全部屏幕，回传 1920×1080 的图片回执 |
| `/截屏 <窗口ID或标题>` | 激活并截取指定窗口 |
| `/点击 <x> <y>` | 按屏幕坐标左键单击 |
| `/点击 <窗口ID> <x> <y>` | 点击窗口截图内的相对坐标 |
| `/点击 ... 右键`、`/点击 ... 双击` | 右键或双击 |
| `/按键 <组合键>` | 发送按键，例如 `/按键 ctrl+s` |

`/项目` 使用可写沙箱。要处理仓库外文件，将 Windows 用户环境变量 `ZY_CONTROL_WORKSPACE_DEFAULT` 设为主账号专用的已有本机目录，重新登录 Windows 后生效。
在新笔记标题中写 `/项目` 和具体文件操作。目录管理、归档及打开程序使用上表中的完整标题格式。
项目模型可以运行项目内的测试，云笔记写入由控制监听器执行。提示词禁止
停止监听进程、改动登录启动项和提交 Git。项目控制相当于把本机仓库的写权限交给云笔记账号，
只应在账号和设备均可信时使用。截屏、点击和按键会真实操作当前 Windows 桌面，执行前请确认
坐标和窗口 ID。完整说明见 [控制文件夹项目控制说明](docs/控制文件夹项目控制说明.md)。

## 六科追问与上下文

在 `Codex学科问答 → 学科` 下选择对应科目发题。每科有独立的 Codex 会话：

- 每科按电脑本地日期建会话，当天用 `codex exec resume` 续接。跨日首题新开会话，带入本科最近最多八条摘要。需要旧图时请随题附上。
- 追问直接新建笔记，例如“把上一题的定义域改为……”“沿用它提到的受力方向再分析”。
- 六科上下文互不串用；跨科提问时请在新科目里补齐必要条件。
- 已处理笔记的 `updateTime` 变化后会作为本科追问再处理一次；同一版本不会重复作答。若更新多次，监听器读取巡检时可见的最新内容。
- 会话文件损坏或失效时，监听器只会用该科最近的审计摘要恢复，不会读取其他科目的内容。

## 回执标题与页脚

Codex 根据题干和实际答案自拟 8～24 个汉字的标题，概括学科、考点和题型。追问标题还会点明
承接对象与新角度。六科学科回执命名为 `【电脑】自拟标题`，控制文件夹的普通回执命名为 `【电脑】Codex回复-自拟标题`。学科答案每页左下角印有作答模型名，`Codex` 标识移至左侧页眉区域。
`/项目` 支持跨笔记追问。监听器在对应学科投递一条 `【测试】` 题，读取实际回执并核对预期。
项目回执使用 Codex 自拟标题，正文列出改动和验收结果，末页附项目执行后的桌面截图。截屏回执命名为
`【电脑】Codex截屏-…`，图片页眉、页脚均标明 `Codex`。

如果自拟标题缺失、过长、含公式或 Markdown 标记，回执回退到原题名。上传失败时保留已生成的
标题和正文，使用同一个投递 ID 补发，不会重新问一次。

## 渲染规范

回执统一使用 `app/lecture_assets/` 的讲义模板，按真实 DOM 高度分页：

- 控制与六科默认使用「砚白」纯净阅读版，页面固定 1920×1080。正文思源宋体 470、14px，行距 1.6、
  行宽约 66 字；标题、加粗、表格和标签用思源黑体。双栏只在 `REPLY_LAYOUT=columns` 时启用。
- 默认不显示 Codex 标识和「AI 生成 · 请核对」，保留学科作答模型名。若要切回 18px 原版，
  可设置 `REPLY_DENSITY=normal`，或单次调用 `lecture_render.render()` 时传入 `density='normal'`。
- 只用一套固定配色：暖白纸面、墨蓝表示结构与导航、朱砂只用于答案、结论和易错。图中指定的线条颜色不变。
- 左侧页边栏显示页码、本讲大纲（当前小节高亮），原版另有 Codex 标识；续页的边栏显示标题。
- 独立一行的 `**一、…**` 会升为小节标题，段首加粗成为引导语；以“第一步”“例：”“答：”“易错：”
  开头的段落分别排成步骤、例题、答案框和易错提示。
- 英文句段用 Source Serif 4（与思源宋体同源）排版，避免中文字体把 `’` 排成全角。
  “标签 + `*英文例句*` + 中文释义”拆成三层；整段 `*英文*` 作为范文段落，紧随其后的纯中文段落作为译文；
  行内 `*英文短语*` 用真斜体。
- 数学、物理公式用 KaTeX；化学方程式用 mhchem；化学结构式用 RDKit。
- 几何、受力、函数曲线用 D3 的 `figure` 围栏生成彩色示意图。
- 正文用 Markdown 渲染，表格按目标栏宽重算列宽，英文按词边界换行。
- 每页都会检查 `mathErrors` 和 `overflow`，异常页不会上传。

## 环境与配置

- Windows 10/11，Python 3.13。
- 本机需安装 Microsoft Edge 或 Google Chrome，渲染通过 CDP 驱动，不需要 Playwright。
- 当前主账号的云笔记凭据放在 `%LOCALAPPDATA%\ZhongYuToolBox\zy_credentials.json`；可从
  `zy_credentials.example.json` 复制后填写。
- 控制目录普通题及 `/项目`（新建和续接）使用 `app/codex_common.py` 的 `CONTROL_MODEL`（`kedaya-ai/gpt-6.3-astra`）。
- 六科答题使用 `QA_MODEL`（默认 `kedaya-ai/claude-sonnet-5-5`，可由 `ZY_QA_MODEL` 覆盖）。推理强度由 `~/.codex/config.toml` 决定。本机使用 `magpie.exe` 网关，
  不需要执行 `codex login`，但需要网关保持运行。
  六科默认模型 10 分钟内没有答复时，本轮临时改用 `kedaya-ai/gpt-6.3-astra`（`ZY_QA_FALLBACK_MODEL`、`ZY_QA_FALLBACK_AFTER` 可调），下一轮恢复默认模型。
  控制普通题默认与备用模型相同，不重复调用同一模型，单次超时上限为 60 分钟。
- 监听器优先使用原生 `codex.exe`；可通过 `CODEX_EXE` 指定完整路径。

安装依赖：

```powershell
python -m pip install -r requirements.txt
```

## 启动与自启保活

在项目根目录打开 PowerShell。监听器固定使用当前主账号。

```powershell
$env:PYTHONPATH = ''
$py = "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe"

# 安装或更新当前用户登录启动项
& $py -B scripts/install_autostart.py --install

# 立即启动守护进程
& $py -B scripts/watch_guard.py --detach

# 查看启动项和三把锁
& $py -B scripts/install_autostart.py --status
```

守护进程每 30 秒检查一次：

- `guard`：`scripts/watch_guard.py`
- `control`：`app/codex_watch.py`
- `subject`：`app/subject_watch.py`

`--status` 显示三把锁是否被持有。锁文件位于当前 profile 的 `_out/codex-watch/`。
守护日志为同目录的 `guard.log`，约 2 MiB 轮转一次。

主账号的登录启动项为 `ZhongYu-Codex-Watch.vbs`。移动项目目录后请重新执行安装。

## 单次检查

已有监听器持锁时，不要强行启动第二个实例。需要单独排查时可先停止对应监听器，再执行：

```powershell
& $py -B app/codex_watch.py --once
& $py -B app/subject_watch.py --once
```

这两条会真实登录、读取题目并上传回执。

## 日志、审计与网络兜底

- 控制问答正文：`_out/codex-watch/answers/<题目 fileId>.md`
- 控制问答失败：同目录 `.err`
- 六科正文：`_out/subject-watch/<科目>/<账号与目录摘要>/answers/<题目 fileId>.md`
- 每条笔记最多尝试 3 次；题图未同步时最多等待 10 分钟。
- 控制与学科监听器分别维护连续失败计数，网络恢复后自动继续。
- 云笔记 API 仅在主机匹配且底层明确为证书错误时，对该请求临时启用独立降级 opener；
  不修改系统信任，不影响 OSS 或其他第三方地址。恢复后会先回到正常证书校验。

## 停用

只取消下次登录自启：

```powershell
& $py -B scripts/install_autostart.py --uninstall
```

当前进程仍会继续运行。要立即停止，请先核对 PID、创建时间、可执行路径和项目内脚本绝对路径，
再依次结束守护进程、控制监听器和学科监听器；不要按进程名批量结束。停止后用
`--status` 确认三把锁均空闲。

## 测试

离线回归不会登录或上传：

```powershell
$env:PYTHONPATH = ''
python -B test_profile_isolation.py
python -B test_watch_guard.py
python -B test_codex_watch.py
python -B test_control_commands.py
python -B test_subject_context.py
python -B test_network_resilience.py
python -B test_note_pages.py
python -B test_note_upload.py
python -B test_note_recovery.py
python -B test_lecture_readability.py
```

## 活动代码

```
app/
  codex_common.py      Codex CLI、提示词、题图下载、自拟标题解析
  codex_watch.py       控制文件夹监听器：普通题、项目控制和桌面指令
  control_commands.py  斜杠指令解析、项目执行、截屏回执与帮助
  desktop_control.py   Win32 截屏、点击和按键
  subject_watch.py     六科独立会话监听器
  subject_folders.py   六科目录初始化
  note_pages.py        页面资源排序
  send_text.py         渲染、分页、回传入口
  lecture_render.py    Edge/Chrome + CDP 渲染
  lecture_assets/      字体、KaTeX、mhchem、D3、Markdown-it 与讲义模板
  zy_client.py         登录、加密、证书兜底、连接重建
  zy_upload.py         页面图与云笔记模板上传
  remote_profile.py    主账号启动参数与数据目录
scripts/
  watch_guard.py       监听器守护
  install_autostart.py 登录启动项安装、卸载和状态查询
```

`docs/archive/` 只保存历史材料，不参与运行。

## License

MIT
